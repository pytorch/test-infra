"""Checks on what the DynamoDB replicator hands to ClickHouse.

`default.workflow_job` and `default.workflow_run` are sorted by `id`. A stream
record whose item has no `id` (a key-only item a partial writer created, such
as an early log classification) would land as an `id = 0` row that the full
row never replaces, so the replicator skips those records.

Lives here rather than beside the lambda so the existing "Test aws lambda" job
in tests.yml picks it up on every pull request. The lambda's own directory name
is hyphenated and so cannot be imported as a package; hence the path load below.
"""

import importlib.util
import json
import pathlib
import sys
import types
from unittest import mock

import pytest


LAMBDA_DIR = (
    pathlib.Path(__file__).resolve().parents[1] / "clickhouse-replicator-dynamo"
)

try:  # pragma: no cover - present in CI via test_requirements.txt
    import clickhouse_connect  # noqa: F401
except ImportError:
    # Only stub when the real package is absent, so this file can run outside
    # CI without shadowing the module other tests in the session may need.
    sys.modules["clickhouse_connect"] = types.SimpleNamespace(
        get_client=lambda **kwargs: None
    )


def _load():
    spec = importlib.util.spec_from_file_location(
        "clickhouse_replicator_dynamo_lambda", LAMBDA_DIR / "lambda_function.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


lambda_function = _load()

ARN = "arn:aws:dynamodb:us-east-1:123456789012:table/{table}/stream/2026-12-02T00:00:00.000"


def record(table, key, new_image, event_id="ev-1", event_name="INSERT"):
    rec = {
        "eventID": event_id,
        "eventName": event_name,
        "eventSourceARN": ARN.format(table=table),
        "dynamodb": {"NewImage": new_image},
    }
    if key is not None:
        rec["dynamodb"]["Keys"] = {"dynamoKey": {"S": key}}
    return rec


def ghost_job(job_id=143671251365, **extra):
    """The shape the log classifier left behind before the job item existed."""
    image = {
        "dynamoKey": {"S": f"pytorch/pytorch/{job_id}"},
        "torchci_classification_temp": {
            "M": {"line": {"S": "ModuleNotFoundError: No module named 'triton'"}}
        },
    }
    image.update(extra)
    return record("torchci-workflow-job", f"pytorch/pytorch/{job_id}", image)


def full_job(job_id=143671251366):
    return record(
        "torchci-workflow-job",
        f"pytorch/pytorch/{job_id}",
        {
            "dynamoKey": {"S": f"pytorch/pytorch/{job_id}"},
            "id": {"N": str(job_id)},
            "run_id": {"N": "1"},
            "status": {"S": "completed"},
        },
        event_id="ev-full",
    )


def run(records):
    """Run the handler for real, ClickHouse stubbed; return the SQL it sent."""
    queries = []
    client = mock.Mock()
    client.query.side_effect = lambda sql, **kwargs: queries.append(sql)
    with mock.patch.object(lambda_function, "get_clickhouse_client", lambda: client):
        lambda_function.handle_event({"Records": records}, dry_run=False)
    return queries


def inserted_rows(query):
    return [
        json.loads(line)
        for line in query.split("FORMAT JSONEachRow ")[1].splitlines()
        if line
    ]


@pytest.mark.parametrize(
    "rec",
    [
        ghost_job(),
        ghost_job(id={"NULL": True}),
        ghost_job(id={"N": "0"}),
        record(
            "torchci-workflow-run",
            "pytorch/pytorch/19950000000",
            {"dynamoKey": {"S": "pytorch/pytorch/19950000000"}, "status": {"S": "x"}},
        ),
    ],
    ids=["job-key-only", "job-null-id", "job-zero-id", "run-key-only"],
)
def test_partial_job_and_run_items_are_skipped(rec):
    with pytest.warns(UserWarning, match=r"no id, partial item") as warned:
        queries = run([rec])

    assert queries == []
    assert rec["dynamodb"]["Keys"]["dynamoKey"]["S"] in str(warned[0].message)
    assert "ev-1" in str(warned[0].message)


def test_a_mixed_batch_inserts_only_the_full_job():
    with pytest.warns(UserWarning, match=r"no id, partial item"):
        queries = run([ghost_job(), full_job()])

    assert len(queries) == 1
    assert queries[0].startswith("INSERT INTO default.workflow_job ")
    rows = inserted_rows(queries[0])
    assert [row["id"] for row in rows] == [143671251366]


def test_tables_without_an_id_column_are_untouched():
    push = record(
        "torchci-push",
        "pytorch/pytorch/refs/heads/main/abc",
        {
            "dynamoKey": {"S": "pytorch/pytorch/refs/heads/main/abc"},
            "ref": {"S": "main"},
        },
    )

    queries = run([push])

    assert len(queries) == 1
    assert queries[0].startswith("INSERT INTO default.push ")
    assert inserted_rows(queries[0])[0]["ref"] == "main"


def test_an_empty_new_image_warns_and_inserts_nothing():
    rec = record("torchci-workflow-job", "pytorch/pytorch/1", {}, event_id="ev-empty")

    with pytest.warns(UserWarning, match=r"ev-empty .*no NewImage") as warned:
        queries = run([rec])

    assert queries == []
    assert "pytorch/pytorch/1" in str(warned[0].message)


def test_missing_keys_warn_and_insert_nothing():
    rec = record(
        "torchci-workflow-job",
        None,
        {"id": {"N": "5"}, "dynamoKey": {"S": "pytorch/pytorch/5"}},
        event_id="ev-nokey",
    )

    with pytest.warns(UserWarning, match=r"ev-nokey: no dynamoKey"):
        queries = run([rec])

    assert queries == []


def test_sample_event_still_matches_expected_query(capsys):
    event = json.loads((LAMBDA_DIR / "sample_workflow_job.json").read_text())

    lambda_function.handle_event(event, dry_run=True)

    printed = capsys.readouterr().out.splitlines()
    query = [line for line in printed if line.startswith("INSERT INTO")][0]
    assert query == (LAMBDA_DIR / "expected_query.sql").read_text().strip()
