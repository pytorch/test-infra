"""Test run reports for backfill_test_cost.py: list them in S3, keep those of
given jobs, and load them into a scratch table through ClickHouse's s3() with
the replicator's SQL (aws/lambda/clickhouse-replicator-s3/lambda_function.py),
so the rows match what ci.runs and ci.tests got from the same reports.
"""

import http.client
import importlib.util
import re
import sys
import time
import types
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple, TypeVar


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import migrate  # noqa: E402


REPLICATOR = HERE.parents[1] / "aws/lambda/clickhouse-replicator-s3/lambda_function.py"
T = TypeVar("T")


def load_replicator() -> types.ModuleType:
    """The replicator's module. It imports clickhouse_connect for its own
    client, which nothing here calls, so a bare stand-in serves when the
    package is not installed."""
    if "clickhouse_connect" not in sys.modules:
        try:
            import clickhouse_connect  # noqa: F401
        except ImportError:
            sys.modules["clickhouse_connect"] = types.ModuleType("clickhouse_connect")
    spec = importlib.util.spec_from_file_location("replicator_s3_lambda", REPLICATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lam = load_replicator()
CI = lam.TEST_RUN_REPORTS_DATABASE
# One report per file when a batch reads many: the replicator reads one file
# per statement, so its files CTE aggregates the whole input.
FILES_FILTER = "WHERE isValidJSON(line)\n"
if lam.TEST_RUN_REPORTS_ROWS.count(FILES_FILTER) != 1:
    raise AssertionError("TEST_RUN_REPORTS_ROWS changed: update FILES_FILTER")
ROWS_PER_FILE = lam.TEST_RUN_REPORTS_ROWS.replace(
    FILES_FILTER, FILES_FILTER + "        GROUP BY _path\n"
)
RUNS_COLUMNS = {t: c for t, c, _ in lam.TEST_RUN_REPORTS_STATEMENTS}["runs"]
# Each run row also keeps what the view reads of its test in ci.tests.
COLUMNS = RUNS_COLUMNS.split(", ") + ["file", "suite", "language"]
ENVIRONMENT = ",\n            ".join(
    f"JSONExtractString(report_line, 'environment', '{name}') AS {name}"
    for name in lam.TEST_RUN_REPORTS_ENVIRONMENT
)
# Keys per s3() call: ClickHouse reads a URL of {a,b,...} alternatives key by
# key, without listing.
BATCH = 300
# max_execution_time is under migrate.Http's 600 s timeout, so a slow load
# ends with ClickHouse's TIMEOUT_EXCEEDED rather than a dropped connection
# that leaves it running. ClickHouse's own retries of a failing S3
# (s3_retry_attempts, a server setting) ignore it and end at those 600 s.
# One block per load, written only once the whole SELECT has run: a load a
# report's content fails stores none of the batch, as the replicator stored
# none of that report.
LOAD_SETTINGS = (
    "max_memory_usage = 8000000000, max_execution_time = 540, max_insert_threads = 1, "
    "min_insert_block_size_rows = 1000000000, min_insert_block_size_bytes = 1000000000000, "
    "max_insert_block_size = 1000000000"
)
# Errors a report's own content raises in the replicator's SQL (an invalid run
# id, a language the catalog lacks): the replicator failed on that report the
# same way and stored none of it, so the backfill skips it too.
CONTENT_ERRORS = {376: "CANNOT_PARSE_UUID", 691: "UNKNOWN_ELEMENT_OF_ENUM"}
# Errors that may pass when tried again; so may a failure without a ClickHouse
# code (a dropped connection, a proxy's 502, 503 or 429).
TRANSIENT_ERRORS = {
    86: "RECEIVED_ERROR_FROM_REMOTE_IO_SERVER",
    159: "TIMEOUT_EXCEEDED",
    202: "TOO_MANY_SIMULTANEOUS_QUERIES",
    209: "SOCKET_TIMEOUT",
    210: "NETWORK_ERROR",
    241: "MEMORY_LIMIT_EXCEEDED",
    499: "S3_ERROR",
}
ATTEMPTS = 4  # tries of a request that fails transiently
BACKOFF = 2.0  # seconds before the first retry, doubled before each next one
# The bucket URL goes into a SQL string and an s3() URL: no quotes, braces,
# commas or glob characters; brackets only around an IPv6 host.
BASE_URL_RE = re.compile(
    r"https?://(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]+)?(?:/[\w.-]+)*",
    re.ASCII,
)
REPO_RE = re.compile(r"[\w.-]+/[\w.-]+", re.ASCII)
# torchci-reports/ objects expire 90 days after they are written: a day older
# than this, with a margin, may have lost some of its reports already.
MAX_AGE_DAYS = 90 - 5
# A report uploaded this close to a computation may be missing from it.
SNAPSHOT_MARGIN = timedelta(minutes=5)
RUNS_SOURCE = """SELECT github_workflow_job_id, report_uuid, tests_id, environments_id,
    outcome, started_at, ended_at FROM {} FINAL"""
TESTS_SOURCE = """SELECT tests_id AS id, any(file) AS file, any(suite) AS suite,
    any(language) AS language FROM {} GROUP BY tests_id"""


def valid_repo(repo: str) -> bool:
    """owner/name in ASCII word characters, '.' and '-'; '.' and '..' would
    name other S3 paths."""
    parts = repo.split("/")
    return bool(REPO_RE.fullmatch(repo)) and "." not in parts and ".." not in parts


def retried(
    call: Callable[[], T], transient: Callable[[Exception], bool], what: str
) -> T:
    """call(), tried again after an error transient() accepts, up to ATTEMPTS
    times in all, waiting BACKOFF seconds and twice as long each time after;
    the last error, or any other, is raised."""
    for attempt in range(ATTEMPTS):
        try:
            return call()
        except Exception as error:
            if attempt + 1 == ATTEMPTS or not transient(error):
                raise
            wait = BACKOFF * 2**attempt
            print(f"   retrying {what} in {wait:g} s: {error}", file=sys.stderr)
            time.sleep(wait)
    raise AssertionError("unreachable")


def parse_listing(body: bytes) -> Tuple[List[Tuple[str, datetime]], Optional[str]]:
    """(key, LastModified) of a ListObjectsV2 page, and the continuation
    token when the listing is truncated. Anything else answered with 200 (an
    S3 or proxy error document, another listing, a page without IsTruncated)
    raises ValueError: read as an empty page, it would drop reports."""
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError as error:
        raise ValueError(f"not a ListObjectsV2 page: {error}") from error
    tag = root.tag.rsplit("}", 1)[-1]
    if tag != "ListBucketResult":
        raise ValueError(f"not a ListObjectsV2 page: <{tag}>")
    objects, fields = [], {}
    for element in root:
        name = element.tag.rsplit("}", 1)[-1]
        fields[name] = (element.text or "").strip()
        if name == "Contents":
            parts = {c.tag.rsplit("}", 1)[-1]: c.text or "" for c in element}
            if not parts.get("Key") or not parts.get("LastModified"):
                raise ValueError(
                    f"a listed object without Key or LastModified: {parts}"
                )
            stamp = datetime.fromisoformat(parts["LastModified"].replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError(f"a LastModified without a time zone: {parts}")
            objects.append((parts["Key"], stamp))
    truncated = fields.get("IsTruncated")
    if truncated not in ("true", "false"):
        raise ValueError(f"a listing page with IsTruncated {truncated!r}")
    if truncated == "false":
        return objects, None
    if not fields.get("NextContinuationToken"):
        raise ValueError("a truncated listing without NextContinuationToken")
    return objects, fields["NextContinuationToken"]


def transient_get(error: Exception) -> bool:
    """A failed GET worth trying again: a timeout, throttling (408, 429), an
    S3 server error (5xx) or a network error."""
    if isinstance(error, urllib.error.HTTPError):
        return error.code in (408, 429) or error.code >= 500
    return isinstance(error, (OSError, http.client.HTTPException))


def fetch(url: str) -> bytes:
    """GET url; transient failures are retried."""

    def get() -> bytes:
        with urllib.request.urlopen(url, timeout=60) as response:
            return response.read()

    return retried(get, transient_get, url)


def list_prefix(
    base_url: str, prefix: str, get: Optional[Callable[[str], bytes]] = None
) -> List[Tuple[str, datetime]]:
    """Every (key, LastModified) under prefix, all pages, read with get
    (default fetch). A continuation token seen before raises ValueError."""
    get, found, seen = get or fetch, [], set()
    params = {"list-type": "2", "prefix": prefix}
    while True:
        objects, token = parse_listing(
            get(f"{base_url}/?{urllib.parse.urlencode(params)}")
        )
        found += objects
        if token is None:
            return found
        if token in seen:
            raise ValueError(f"the listing of {prefix} repeats a continuation token")
        seen.add(token)
        params["continuation-token"] = token


def kept_reports(
    listing: Sequence[Tuple[str, datetime]], repo: str, run_id: int, job_ids
) -> List[Tuple[str, datetime]]:
    """The listed reports of repo's run run_id by the jobs job_ids. Other
    keys are dropped, and so is any key TEST_RUN_REPORTS_KEY does not match
    in full (its $ also matches before a final newline): it admits only word
    characters, '.' and '-' in names (no quotes, braces, commas or extra
    segments); non-ASCII word characters are refused too."""
    kept = []
    for key, modified in listing:
        if not lam.TEST_RUN_REPORTS_KEY.fullmatch(key) or not key.isascii():
            continue
        _, org, name, run, job, _ = key.split("/")
        if f"{org}/{name}" == repo and int(run) == run_id and int(job) in job_ids:
            kept.append((key, modified))
    return kept


def reports_of(
    base_url: str, repo: str, jobs: Dict[int, int]
) -> List[Tuple[str, datetime]]:
    """The reports of jobs (job id -> run id), listed run by run."""
    by_run: Dict[int, set] = {}
    for job, run in jobs.items():
        by_run.setdefault(run, set()).add(job)
    found = []
    for run, job_ids in sorted(by_run.items()):
        listing = list_prefix(base_url, f"torchci-reports/{repo}/{run}/")
        found += kept_reports(listing, repo, run, job_ids)
    return found


def late(found: Sequence[Tuple[str, datetime]], base_at: str) -> bool:
    """Whether a report may postdate the computation at base_at (UTC)."""
    cutoff = datetime.fromisoformat(base_at).replace(tzinfo=timezone.utc)
    return any(modified >= cutoff - SNAPSHOT_MARGIN for _, modified in found)


def batch_url(base_url: str, keys: Sequence[str]) -> str:
    """One s3() URL reading exactly keys."""
    quoted = [lam.encode_url_component(key) for key in keys]
    return f"{base_url}/" + (
        quoted[0] if len(quoted) == 1 else f"{{{','.join(quoted)}}}"
    )


def id_defaults(db) -> Dict[str, str]:
    """The catalogs' id DEFAULT expressions, keyed by the runs column each
    fills, as the replicator reads them."""
    found = db.rows(
        "SELECT table, default_expression FROM system.columns "
        f"WHERE database = {migrate.literal(CI)} AND name = 'id' AND default_kind = 'DEFAULT'"
    )
    defaults = {row["table"]: row["default_expression"] for row in found}
    missing = [t for t in lam.TEST_RUN_REPORTS_IDS if t not in defaults]
    if missing:
        raise migrate.Failed(f"no id DEFAULT in {CI}: {', '.join(missing)}")
    return {column: defaults[t] for t, column in lam.TEST_RUN_REPORTS_IDS.items()}


def insert_sql(table: str, url: str, ids: Dict[str, str]) -> str:
    """INSERT the run rows of the reports at url into table."""
    rows = ROWS_PER_FILE.format(
        source=migrate.literal(url)[1:-1],  # inside the template's quotes
        environment=ENVIRONMENT,
        outcomes=lam.TEST_RUN_REPORTS_OUTCOMES,
        versions=lam.TEST_RUN_REPORTS_SCHEMA_VERSIONS,
        **ids,
    )
    columns = ", ".join(COLUMNS)
    return (
        f"INSERT INTO {table} ({columns})\n{rows}\n"
        f"SELECT {columns} FROM report_rows SETTINGS {LOAD_SETTINGS}"
    )


def create_scratch(db, table: str) -> None:
    """A table for loaded run rows, with ci.runs' and ci.tests' column types
    (a report the replicator could not store fails here too), deduplicated on
    ci.runs' sorting key when read with FINAL, as ci.runs FINAL is. No TTL."""
    database = migrate.literal(CI)
    found = db.rows(
        "SELECT table, name, type FROM system.columns "
        f"WHERE database = {database} AND table IN ('runs', 'tests')"
    )
    types_of = {(row["table"], row["name"]): row["type"] for row in found}
    key = db.rows(
        f"SELECT sorting_key FROM system.tables WHERE database = {database} AND name = 'runs'"
    )[0]["sorting_key"]
    tables = ["runs"] * (len(COLUMNS) - 3) + ["tests"] * 3
    columns = ", ".join(
        f"{migrate.quoted(name)} {types_of[t, name]}"
        for t, name in zip(tables, COLUMNS)
    )
    db.write(
        f"CREATE TABLE {table} ({columns}) ENGINE = ReplacingMergeTree ORDER BY ({key})"
    )


def transient_load(error: Exception) -> bool:
    return isinstance(error, migrate.Failed) and (
        error.code is None or error.code in TRANSIENT_ERRORS
    )


def load(db, table: str, base_url: str, keys: Sequence[str]) -> List[str]:
    """Load keys into table in batches, retrying transient failures; a batch
    a report's content fails (CONTENT_ERRORS) is loaded key by key. Returns
    the keys skipped for their content. Any other failure is raised, so the
    day is left as it is rather than computed from some of its reports. A
    failed load stores nothing (LOAD_SETTINGS); a load the client gave up on
    that the server still finished is loaded again, and table's FINAL drops
    the repeats."""
    ids = id_defaults(db)

    def loaded(some: Sequence[str]) -> bool:
        """Whether some loaded; False when a report's content fails them."""
        sql = insert_sql(table, batch_url(base_url, some), ids)
        what = some[0] if len(some) == 1 else f"{len(some)} reports"
        try:
            retried(lambda: db.write(sql), transient_load, f"loading {what}")
            return True
        except migrate.Failed as error:
            if error.code not in CONTENT_ERRORS:
                raise
            print(
                f"   not loaded, as the replicator could not: {what}: {error}",
                file=sys.stderr,
            )
            return False

    skipped: List[str] = []
    for start in range(0, len(keys), BATCH):
        batch = keys[start : start + BATCH]
        if len(batch) == 1 or not loaded(batch):
            skipped += [key for key in batch if not loaded([key])]
    return skipped
