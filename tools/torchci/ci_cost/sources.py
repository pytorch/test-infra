"""What the CLI reads from ClickHouse: one function per input, one query each
(ci.test_cost, ci.owners, ci.environments, default.push), and the client,
which sync also inserts with (mirror.py). Each query's first line names it
(-- ci_cost:<name>), for query_log and test fakes. A test, or a later source,
swaps the client or one function.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import os
import re
from typing import Any, Dict, Iterator, List, Optional, Protocol, Sequence, Tuple
from urllib.parse import urlsplit

from torchci.ci_cost import settings
from torchci.ci_cost.compute import Day, Usage


class Client(Protocol):
    def query(self, sql: str, params: Dict[str, Any]) -> List[Dict[str, Any]]: ...


class Writer(Client, Protocol):
    """sync's client: it also inserts."""

    def insert(
        self,
        database: str,
        table: str,
        columns: Sequence[str],
        rows: Sequence[Sequence[Any]],
        settings: Dict[str, Any],
    ) -> None: ...


CREDENTIALS = ("CLICKHOUSE_ENDPOINT", "CLICKHOUSE_USERNAME", "CLICKHOUSE_PASSWORD")
# ClickHouse's HTTPS port, when CLICKHOUSE_ENDPOINT names none.
DEFAULT_PORT = 8443


class ClickHouse:
    """A clickhouse_connect client over HTTPS to CLICKHOUSE_ENDPOINT's host and
    port (8443 by default), as CLICKHOUSE_USERNAME, connected on first use."""

    def __init__(self) -> None:
        self._client: Any = None
        self._host = ""

    def _connected(self) -> Any:
        if self._client is None:
            missing = [v for v in CREDENTIALS if v not in os.environ]
            if missing:
                raise ValueError(
                    f"set {', '.join(missing)} (ClickHouse credentials: read-only,"
                    " or a writer's for sync --execute)"
                )
            host, port = endpoint_address(os.environ["CLICKHOUSE_ENDPOINT"])
            self._host = f"{host}:{port}" if port else host
            import clickhouse_connect

            with _reported(self._host):
                self._client = clickhouse_connect.get_client(
                    host=host,
                    port=port or DEFAULT_PORT,
                    username=os.environ["CLICKHOUSE_USERNAME"],
                    password=os.environ["CLICKHOUSE_PASSWORD"],
                    secure=True,
                    interface="https",
                )
        return self._client

    def query(self, sql: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        client = self._connected()
        with _reported(self._host):
            res = client.raw_query(sql, params, fmt="JSONEachRow")
        return [json.loads(line) for line in res.decode().splitlines() if line]

    def insert(
        self,
        database: str,
        table: str,
        columns: Sequence[str],
        rows: Sequence[Sequence[Any]],
        settings: Dict[str, Any],
    ) -> None:
        """The rows in one INSERT of one native block: the block size is
        pinned to the row count, and checked before anything is sent."""
        client = self._connected()
        with _reported(self._host):
            context = client.create_insert_context(
                table, list(columns), database, settings=settings
            )
            # The driver sizes blocks by bytes otherwise (InsertContext's
            # block_size; mirror.MAX_SYNC_BYTES keeps under its limit anyway).
            context.req_block_size = len(rows)
            context.data = rows
            if context.block_row_count < len(rows):
                raise ValueError(
                    f"the driver would split {len(rows)} rows into blocks of"
                    f" {context.block_row_count}: refusing an insert that isn't one block"
                )
            client.insert(context=context)


def endpoint_address(endpoint: str) -> Tuple[str, Optional[int]]:
    """CLICKHOUSE_ENDPOINT's host and port (None when it names none). Anything
    else in it (a user, password, path, query or fragment) is refused before
    connecting, so no credential can reach a URL the driver quotes; the value
    is never echoed."""
    refused = ValueError(
        "CLICKHOUSE_ENDPOINT must be just https://<host>[:port], with no"
        " credentials, path or query (set CLICKHOUSE_USERNAME and"
        " CLICKHOUSE_PASSWORD)"
    )
    text = endpoint.strip()
    if "://" not in text:
        text = "https://" + text
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise refused from None
    if (
        parts.scheme != "https"
        or "@" in endpoint
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or not re.fullmatch(r"[a-z0-9.-]+", parts.hostname or "")
    ):
        raise refused
    return str(parts.hostname), port


def endpoint_host(endpoint: str) -> str:
    """CLICKHOUSE_ENDPOINT's host[:port], as errors name it."""
    host, port = endpoint_address(endpoint)
    return f"{host}:{port}" if port else host


@contextlib.contextmanager
def _reported(host: str) -> Iterator[None]:
    """A failed connection or query as one line (the CLI prints a ValueError
    as `error: ...`), built from the host, an error code or a cause type
    only: never the driver's text, which quotes URLs and server messages."""
    from clickhouse_connect.driver.exceptions import ClickHouseError

    log = logging.getLogger("clickhouse_connect")
    level = log.level
    log.setLevel(logging.CRITICAL)
    try:
        yield
    except ClickHouseError as e:
        raise ValueError(_failure(host, e)) from None
    finally:
        log.setLevel(level)


def _failure(host: str, e: BaseException) -> str:
    text = str(e)
    code = re.search(r"received ClickHouse error code (\d+)", text)
    if code:
        return f"ClickHouse at {host} rejected the request (error code {code[1]})"
    status = re.search(r"returned response code (\d+)", text)
    if status:
        return f"ClickHouse at {host} rejected the request (HTTP {status[1]})"
    root, seen = e, {id(e)}
    while root.__cause__ is not None and id(root.__cause__) not in seen:
        root = root.__cause__
        seen.add(id(root))
    if root is not e:
        why = _reason(e)
        return (
            f"couldn't connect to ClickHouse at {host}"
            f" ({type(root).__name__}{': ' + why if why else ''})"
        )
    return f"ClickHouse at {host} failed ({type(e).__name__})"


def _reason(e: BaseException) -> str:
    """The first reason code anywhere in e's causes (an SSL library's
    CERTIFICATE_VERIFY_FAILED, say): a fixed upper-case token, never text that
    could hold a URL or a credential; '' when there is none."""
    seen, todo = set(), [e]
    while todo:
        x = todo.pop(0)
        if id(x) in seen:
            continue
        seen.add(id(x))
        reason = getattr(x, "reason", None)
        if isinstance(reason, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{2,63}", reason):
            return reason
        nexts = (x.__cause__, x.__context__, reason, *getattr(x, "args", ()))
        todo += [n for n in nexts if isinstance(n, BaseException)]
    return ""


COMPUTED_SQL = """-- ci_cost:computed
SELECT
    toString(day) AS day_text,
    max(computed_at) >= toDateTime(day, 'UTC') + toIntervalHour({filling:UInt32}) AS whole
FROM ci.test_cost
WHERE repo = {repo:String} AND day BETWEEN {start:Date} AND {end:Date}
GROUP BY day
ORDER BY day
"""

# As the cost page counts them (growth.ts reads query.ts's pushes).
PUSHES_SQL = """-- ci_cost:pushes
SELECT toString(toDate(head_commit.timestamp)) AS day_text, uniqExact(head_commit.id) AS pushes
FROM default.push
PREWHERE head_commit.timestamp >= {start:Date} AND head_commit.timestamp < {end:Date} + 1
WHERE repository.full_name = {repo:String}
    AND ref IN ('refs/heads/main', 'refs/heads/master') AND NOT deleted
GROUP BY day_text
ORDER BY day_text
"""


def calendar(client: Client, start: dt.date, end: dt.date) -> List[Day]:
    """Each day start..end: whether it's whole (its latest computation started
    at least FILLING_HOURS after it began) and its main pushes."""
    params = {"repo": settings.REPO, "start": start.isoformat(), "end": end.isoformat()}
    whole = {
        r["day_text"]: bool(int(r["whole"]))
        for r in client.query(
            COMPUTED_SQL, {**params, "filling": settings.FILLING_HOURS}
        )
    }
    pushes = {r["day_text"]: int(r["pushes"]) for r in client.query(PUSHES_SQL, params)}
    days = []
    d = start
    while d <= end:
        key = d.isoformat()
        days.append(Day(d, whole.get(key, False), pushes.get(key, 0)))
        d += dt.timedelta(days=1)
    return days


USAGE_SQL = """-- ci_cost:usage
SELECT
    test_file AS file,
    toString(environments_id) AS environment,
    arrayStringConcat(runner_labels, ',') AS labels,
    toString(trigger) AS trigger_name,
    sum(occupancy_runner_milliseconds) AS occupancy_ms,
    sum(test_ratio_runner_milliseconds) AS test_ratio_ms
FROM ci.test_cost
WHERE repo = {repo:String}
    AND day BETWEEN {first:Date} AND {last:Date} AND has({days:Array(Date)}, day)
    AND (day, computed_at) IN (
        SELECT day, max(computed_at)
        FROM ci.test_cost
        WHERE repo = {repo:String}
            AND day BETWEEN {first:Date} AND {last:Date} AND has({days:Array(Date)}, day)
        GROUP BY day
    )
    AND test_file != ''
    AND has({triggers:Array(String)}, toString(trigger))
    OWNERS_FILTER
GROUP BY file, environment, labels, trigger_name
HAVING occupancy_ms > 0 OR test_ratio_ms > 0
"""


def usage(
    client: Client,
    days: Sequence[dt.date],
    owners: Optional[Sequence[str]] = None,
    triggers: Sequence[str] = settings.TRIGGERS,
) -> List[Usage]:
    """Runner-hours on the days (each from its latest computation) by file,
    environment, runner labels and trigger, under both attributions; only the
    files of the owners given, if any (filtered in ClickHouse: a file list
    would make the request too long for large owners)."""
    if not days:
        return []
    params: Dict[str, Any] = {
        "repo": settings.REPO,
        "first": min(days).isoformat(),
        "last": max(days).isoformat(),
        "days": [d.isoformat() for d in sorted(days)],
        "triggers": list(triggers),
    }
    sql = USAGE_SQL.replace("OWNERS_FILTER", "")
    if owners is not None:
        if not owners:
            return []
        params["owners"] = sorted(owners)
        sql = USAGE_SQL.replace(
            "OWNERS_FILTER",
            "AND test_file IN (SELECT file FROM ci.owners FINAL"
            " WHERE repo = {repo:String} AND hasAny(owners, {owners:Array(String)}))",
        )
    return [
        Usage(
            r["file"],
            r["environment"],
            r["labels"],
            r["trigger_name"],
            {
                attribution: int(r[f"{attribution}_ms"])
                for attribution in settings.ATTRIBUTIONS
            },
        )
        for r in client.query(sql, params)
    ]


OWNERS_SQL = """-- ci_cost:owners
SELECT file, owners
FROM ci.owners FINAL
WHERE repo = {repo:String} AND notEmpty(owners)
"""


def file_owners(client: Client) -> Dict[str, List[str]]:
    """Each test file's owners now (ci.owners keeps no history)."""
    return {
        r["file"]: list(r["owners"])
        for r in client.query(OWNERS_SQL, {"repo": settings.REPO})
    }


ENVIRONMENTS_SQL = """-- ci_cost:environments
SELECT
    toString(id) AS id,
    any(os) AS os,
    any(cpu_architecture) AS cpu_architecture,
    any(cpu_capability) AS cpu_capability,
    any(python_version) AS python_version,
    any(cc_compiler) AS cc_compiler,
    any(accelerator) AS accelerator,
    any(accelerator_version) AS accelerator_version,
    any(device_name) AS device_name,
    any(device_count) AS device_count
FROM ci.environments
WHERE has({ids:Array(String)}, toString(id))
GROUP BY id
"""


def environment_names(client: Client, ids: Sequence[str]) -> Dict[str, str]:
    """A readable name for each environment id: linux x86_64 avx512 py3.12 clang cpu."""
    if not ids:
        return {}
    names = {}
    for r in client.query(ENVIRONMENTS_SQL, {"ids": sorted(set(ids))}):
        device = r["device_name"]
        if device and int(r["device_count"] or 0) > 1:
            device = f"{r['device_count']}x{device}"
        parts = [
            r["os"],
            r["cpu_architecture"],
            r["cpu_capability"],
            f"py{r['python_version']}" if r["python_version"] else "",
            r["cc_compiler"],
            f"{r['accelerator']}{r['accelerator_version']}",
            device,
        ]
        names[r["id"]] = " ".join(p for p in parts if p) or "(no environment)"
    return names
