"""Async inserts into tests.all_test_runs (handle_test_run_s3_small).

For sampled jobs the lambda reads each test_jsons_while_running object, turns
its lines into the rows the s3() INSERT ... SELECT would write, and sends them
as one async insert. Anything it cannot read or mirror exactly takes the s3()
insert instead. S3 and ClickHouse are mocked; the files are small examples.
"""

import gzip
import importlib.util
import io
import json
import pathlib
import sys
import tracemalloc
import types
import urllib.error
from datetime import datetime
from unittest import mock

import pytest


LAMBDA_DIR = pathlib.Path(__file__).resolve().parents[1] / "clickhouse-replicator-s3"

try:  # pragma: no cover - present in CI via test_requirements.txt
    import clickhouse_connect  # noqa: F401
except ImportError:
    sys.modules["clickhouse_connect"] = types.SimpleNamespace(
        get_client=lambda **kwargs: None
    )


def _load():
    spec = importlib.util.spec_from_file_location(
        "clickhouse_replicator_s3_async_lambda", LAMBDA_DIR / "lambda_function.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


lf = _load()

TABLE, BUCKET = "tests.all_test_runs", "gha-artifacts"
RUN, JOB = 45641272770, 139314771653
KEY = f"test_jsons_while_running/{RUN}/{JOB}/python-pytest_test_binary_ufuncs-0123456789abcdef.json"
NOW = "2026-11-28 12:00:00"
META = {"bucket": BUCKET, "key": KEY}
NO_TUPLES = {"error": [], "failure": [], "rerun": [], "skipped": []}
COLUMNS = """classname duration error failure file invoking_file job_id line name rerun
    result skipped status time time_inserted workflow_id workflow_run_attempt meta""".split()


def entry(message="", text="", type=""):
    return {"message": message, "text": text, "type": type}


# A small file: a pass, a skip, a blank line, and a flaky failure.
SAMPLE_FILE = """\
{"classname": "TestBinaryUfuncsCPU", "name": "test_add_cpu_float32", "file": "test_binary_ufuncs.py", "invoking_file": "test_binary_ufuncs", "time": 0.012, "line": 1520, "job_id": 139314771653, "system-out": {"text": "..."}}
{"classname": "TestBinaryUfuncsCPU", "name": "test_add_cpu_complex32", "file": "test_binary_ufuncs.py", "line": "1520", "skipped": {"type": "pytest.skip", "message": "not implemented for 'ComplexHalf'"}, "properties": {}}

{"classname": "TestBinaryUfuncsCPU", "name": "test_div_cpu_float16", "time": 1.5, "failure": {"message": "AssertionError: Tensor-likes are not close!"}, "rerun": [{"message": "AssertionError: Tensor-likes are not close!", "text": "Traceback ..."}, {"message": "AssertionError: Tensor-likes are not close!"}]}
"""
SAMPLE_ROWS = [
    {
        **NO_TUPLES,
        "classname": "TestBinaryUfuncsCPU",
        "name": "test_add_cpu_float32",
        "file": "test_binary_ufuncs.py",
        "invoking_file": "test_binary_ufuncs",
        "time": 0.012,
        "line": 1520,
        "job_id": JOB,
        "time_inserted": NOW,
        "meta": META,
    },
    {
        **NO_TUPLES,
        "classname": "TestBinaryUfuncsCPU",
        "name": "test_add_cpu_complex32",
        "file": "test_binary_ufuncs.py",
        "line": 1520,
        "skipped": [entry("not implemented for 'ComplexHalf'", type="pytest.skip")],
        "time_inserted": NOW,
        "meta": META,
    },
    {
        **NO_TUPLES,
        "classname": "TestBinaryUfuncsCPU",
        "name": "test_div_cpu_float16",
        "time": 1.5,
        "failure": [entry("AssertionError: Tensor-likes are not close!")],
        "rerun": [
            {
                "message": "AssertionError: Tensor-likes are not close!",
                "text": "Traceback ...",
            },
            {"message": "AssertionError: Tensor-likes are not close!", "text": ""},
        ],
        "time_inserted": NOW,
        "meta": META,
    },
]


def gz(text):
    return gzip.compress(text.encode())


def ch_error(code):
    return Exception(f"ClickHouse error code {code}\n Code: {code}. DB::Exception")


def run(body=gz(SAMPLE_FILE), headers=None, percent="100", error=None, key=KEY):
    """Route one object with S3 and ClickHouse mocked; return the mocks.

    headers=None sends the real Content-Length; body may be an exception for
    urlopen to raise; error is raised by raw_insert.
    """
    if isinstance(body, bytes):
        sizes = {"Content-Length": str(len(body))}
        body = io.BytesIO(body)
        body.headers = sizes if headers is None else headers

    def raw_insert(insert_block, **kwargs):
        if error:
            raise error
        # Real raw_insert prepends the query, copying the body; the memory
        # test should count that copy.
        return b"INSERT ...\n" + insert_block

    ch = mock.Mock()
    ch.raw_insert.side_effect = raw_insert
    clock = mock.Mock(now=lambda tz: datetime(2026, 11, 28, 12, tzinfo=tz))
    with (
        mock.patch.object(lf, "get_clickhouse_client", lambda: ch),
        mock.patch("urllib.request.urlopen", side_effect=[body]) as urlopen,
        mock.patch.object(lf, "datetime", clock),
        mock.patch.dict("os.environ", {"ALL_TEST_RUNS_ASYNC_PERCENT": percent}),
    ):
        lf.handle_test_run_s3_small(TABLE, BUCKET, key)
    return types.SimpleNamespace(ch=ch, urlopen=urlopen)


def queries(lam, marker):
    return [c.args[0] for c in lam.ch.query.call_args_list if marker in c.args[0]]


def test_a_file_becomes_one_insert_of_exact_rows():
    lam = run()
    (call,) = lam.ch.raw_insert.call_args_list
    rows = [json.loads(line) for line in call.kwargs["insert_block"].split(b"\n")]
    assert call.kwargs["table"] == TABLE and rows == SAMPLE_ROWS
    assert not lam.ch.query.called


@pytest.mark.parametrize(
    "src,expected",
    [
        pytest.param(
            {"skipped": {"message": "m", "type": "t"}},
            {"skipped": [entry("m", type="t")]},
            id="object with message -> one entry",
        ),
        pytest.param(
            {"skipped": {"type": "t", "text": "x"}},
            {},
            id="object without message -> no entries",
        ),
        pytest.param(
            {"error": [{"message": "a"}, {"text": "b"}]},
            {"error": [entry("a"), entry(text="b")]},
            id="list -> every element",
        ),
        pytest.param(
            {"failure": None, "error": "flaky"},
            {},
            id="null or plain string -> no entries",
        ),
        pytest.param(
            {"skipped": {"message": None}},
            {"skipped": [entry()]},
            id="null field -> empty string",
        ),
        pytest.param(
            {"rerun": {"message": "m", "type": "t"}},
            {"rerun": [{"message": "m", "text": ""}]},
            id="rerun has no type",
        ),
        pytest.param({"line": 12.0}, {"line": 12}, id="line float -> int"),
        pytest.param({"line": "12"}, {"line": 12}, id="line numeric string -> int"),
        pytest.param({"line": None}, {}, id="line null -> omitted"),
        pytest.param(
            {"time": 0.1, "job_id": JOB, "classname": 7},
            {"time": 0.1, "job_id": JOB, "classname": 7},
            id="scalars copied unchanged",
        ),
        pytest.param(
            {"system-err": {"text": "x"}, "type_param": "a", "unknown": 1},
            {},
            id="other fields dropped",
        ),
    ],
)
def test_normalize(src, expected):
    row = lf.normalize_all_test_run(src, BUCKET, KEY, NOW)
    assert row == {**NO_TUPLES, **expected, "time_inserted": NOW, "meta": META}
    assert set(row) <= set(COLUMNS)


@pytest.mark.parametrize(
    "src",
    [
        pytest.param({"failure": '[{"message": "m"}]'}, id="JSON list in a string"),
        pytest.param({"failure": ' {"message": "m"}'}, id="JSON object in a string"),
        pytest.param({"error": 5}, id="number for a tuple column"),
        pytest.param({"error": ["m"]}, id="list element not an object"),
        pytest.param({"error": {"message": 5}}, id="tuple field not a string"),
        pytest.param({"line": "abc"}, id="line not a number"),
        pytest.param({"line": 12.5}, id="line not an integer"),
        pytest.param({"name": {"a": 1}}, id="object for a scalar"),
        pytest.param({"classname": 1.5}, id="float for a String column"),
        pytest.param(["a", "list"], id="JSONL row not an object"),
    ],
)
def test_normalize_refuses_what_it_cannot_mirror(src):
    with pytest.raises(ValueError):
        lf.normalize_all_test_run(src, BUCKET, KEY, NOW)


def sampled(key, percent):
    with mock.patch.dict("os.environ", {"ALL_TEST_RUNS_ASYNC_PERCENT": percent}):
        return lf.all_test_runs_async_sampled(key)


@pytest.mark.parametrize(
    "job,percent,expected",
    [
        pytest.param(139314771604, "5", True, id="job ...04 at 5% -> async (4 < 5)"),
        pytest.param(139314771605, "5", False, id="job ...05 at 5% -> s3()"),
        pytest.param(139314771605, "100", True, id="100% -> async"),
        pytest.param(139314771604, "0", False, id="0% -> s3()"),
        pytest.param("x", "100", False, id="malformed key -> s3()"),
    ],
)
def test_jobs_are_sampled_by_id(job, percent, expected):
    assert sampled(f"test_jsons_while_running/{RUN}/{job}/a.json", percent) is expected


def test_the_default_percent_applies_without_the_environment_variable():
    with mock.patch.dict("os.environ", clear=True):
        assert lf.all_test_runs_async_sampled(
            f"test_jsons_while_running/{RUN}/139314771624/a.json"
        )
        assert not lf.all_test_runs_async_sampled(
            f"test_jsons_while_running/{RUN}/139314771625/a.json"
        )


def test_an_unsampled_job_takes_the_s3_insert_without_reading_s3():
    lam = run(percent="0")
    assert len(queries(lam, "from s3(")) == 1
    assert not lam.urlopen.called and not lam.ch.raw_insert.called


def test_every_insert_shares_one_buffer_key():
    # ClickHouse buffers inserts by query text and settings: anything per key
    # in either would give every file a part of its own again.
    other = f"test_jsons_while_running/{RUN}/{JOB + 1}/python-pytest_test_torch-fedcba9876543210.json"
    calls = [run(key=k).ch.raw_insert.call_args for k in (KEY, other)]
    assert [c.args for c in calls] == [(), ()]
    first, second = (
        {name: v for name, v in c.kwargs.items() if name != "insert_block"}
        for c in calls
    )
    assert (
        first
        == second
        == {
            "table": TABLE,
            "column_names": COLUMNS,
            "settings": {
                "async_insert": 1,
                "wait_for_async_insert": 1,
                "async_insert_use_adaptive_busy_timeout": 0,
                "async_insert_busy_timeout_ms": 1000,
                "materialized_views_ignore_errors": 1,
                "input_format_json_named_tuples_as_objects": 1,
            },
            "fmt": "JSONEachRow",
        }
    )


@pytest.mark.filterwarnings("ignore:Taking the s3")
@pytest.mark.parametrize(
    "body,headers",
    [
        pytest.param(
            gz(SAMPLE_FILE),
            {"Content-Length": str(lf.ALL_TEST_RUNS_ASYNC_MAX_COMPRESSED_BYTES + 1)},
            id="Content-Length over the cap",
        ),
        pytest.param(gz(SAMPLE_FILE), {}, id="no Content-Length"),
        pytest.param(
            gz(" " * (lf.ALL_TEST_RUNS_ASYNC_MAX_DECOMPRESSED_BYTES + 1)),
            None,
            id="decompresses past the cap",
        ),
        pytest.param(
            urllib.error.HTTPError(KEY, 403, "", {}, None), None, id="HTTP 403"
        ),
        pytest.param(b"not gzip", None, id="not gzip"),
        pytest.param(gz(SAMPLE_FILE)[:-8], None, id="truncated gzip"),
        pytest.param(gz(SAMPLE_FILE) + gz(SAMPLE_FILE), None, id="two gzip members"),
        pytest.param(gz("{not json}\n"), None, id="bad JSON"),
        pytest.param(gz('{"line": "abc"}\n'), None, id="row the normalizer refuses"),
    ],
)
def test_anything_it_cannot_read_takes_the_s3_insert(body, headers):
    lam = run(body, headers)
    assert not lam.ch.raw_insert.called
    assert len(queries(lam, "from s3(")) == 1
    assert not queries(lam, "errors.gen_errors")


@pytest.mark.parametrize(
    "error",
    [ch_error(252), TimeoutError()],
    ids=["TOO_MANY_PARTS", "timeout"],
)
def test_an_insert_error_is_logged_once_as_today(error):
    # No retry and no s3() insert: the file is logged like a failed s3() insert.
    lam = run(error=error)
    assert lam.ch.raw_insert.call_count == 1
    (logged,) = queries(lam, "errors.gen_errors")
    assert f'"key": "{KEY}"' in logged
    assert not queries(lam, "from s3(")


@pytest.mark.parametrize("text", ["", "\n\n \n"], ids=["empty", "blank lines"])
def test_an_empty_file_inserts_nothing(text):
    lam = run(gz(text))
    assert not lam.ch.raw_insert.called and not lam.ch.query.called


def test_an_object_at_the_size_cap_fits_in_lambda_memory():
    # The lambda has 128 MB and idles at ~65. An object at the cap adds ~20 MiB
    # of RSS in the Lambda image; 6.7 MB ones added 59-78 MiB, enough to run
    # out of memory. tracemalloc sees less than RSS.
    row = (
        '{"classname": "TestUnaryUfuncsCPU", "name": "test_reference_%05d",'
        ' "file": "test_unary_ufuncs.py", "invoking_file": "test_unary_ufuncs",'
        ' "line": 1234, "time": 0.004, "job_id": 139314771653, "workflow_id": 45641272770,'
        ' "workflow_run_attempt": 1,'
        ' "skipped": {"message": "not on CPU", "type": "pytest.skip"}}\n'
    )
    cap = lf.ALL_TEST_RUNS_ASYNC_MAX_DECOMPRESSED_BYTES
    text = "".join(row % i for i in range(cap // len(row % 0)))
    body = gz(text + "\n" * (cap - len(text)))  # exactly at the cap
    tracemalloc.start()
    try:
        lam = run(body)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert lam.ch.raw_insert.called
    assert peak < 32 * 2**20, f"peak {peak / 2**20:.1f} MiB"
