"""The growth alert rules' SQL on a throwaway ClickHouse.

test_ci_cost_alerts.py pins the text of rules.RULE_SQL; this runs it. The rule
query (A) and the detail query (D) are rules.rule_sql(owner[, detail=True]) as
Grafana runs them, but for their four table references (fortesting.cost_config,
ci.test_cost, ci.owners, default.push), which name a fresh database here, and
today(), pinned to TODAY: see rewrite. They run through alerts.growth_used, the
CLI's own read (sources.ClickHouse's query, alerts.reading_problem), and every
answer is also held to what Grafana reads (contract): D the same rows and
growth used as A, its data JSON with every key, its detail without the
characters alerting-infra strips.

Each test class gets its own database, named ci_cost_e2e_<hex>, dropped
afterwards. It holds cost_config, test_cost and owners as the ci migrations
create and alter them (only those tables' statements, read with migrate.py),
and push: default.push's columns the rule reads, with production's types.
Merges are stopped, so a replaced test_cost computation or owners row stays
until a query sees past it. Syncs are written as sync writes them (mirror.Sync,
mirror.insert), each a millisecond after the last.

The fixtures are fake: owners fixture-*, files test/fixture/*.py, runner
labels *fixture-*, and round numbers. TODAY is 2026-12-20; the window is the 5
whole days Dec 14-18 with 10 main pushes; fixture-owner's push:main h/commit
is 3.24 elastic CPU and 1.20 elastic GPU under occupancy (2.00 and 1.50 under
test_ratio), against baselines 2.40 and 1.60 with 25% growth: growth used 1.4
and -1.0. Every distractor (standard_costs, PUSHES) would change those numbers
if the rule counted it.

Skipped unless CLICKHOUSE_E2E_HOST is set, as .github/workflows/ci-cost-e2e.yml
does. Locally, from tools/:

    docker run -d --rm --name ci-cost-e2e -p 127.0.0.1:18124:8123 \\
        -e CLICKHOUSE_USER=e2e -e CLICKHOUSE_PASSWORD=e2e \\
        -e CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT=1 clickhouse/clickhouse-server:26.6
    CLICKHOUSE_E2E_HOST=127.0.0.1 CLICKHOUSE_E2E_PORT=18124 \\
        python3 -m pytest -v torchci/tests/test_ci_cost_rules_e2e.py

CLICKHOUSE_E2E_USER and CLICKHOUSE_E2E_PASSWORD default to e2e. The test
creates and drops databases, so it refuses a server that is not local
(CLICKHOUSE_E2E_ALLOW_REMOTE=1 allows a remote sandbox), one that has a ci
database, which a real server has, or one whose time zone isn't UTC (the
rule's days are UTC, as production's server is).
"""

import dataclasses
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import sys
import uuid
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from unittest import main, skipUnless, TestCase

from torchci.ci_cost import alerts, buckets, config, mirror, rules, settings, sources
from torchci.ci_cost.config import OwnerEntry, OwnerGrowth


HOST = os.environ.get("CLICKHOUSE_E2E_HOST", "")
PORT = int(os.environ.get("CLICKHOUSE_E2E_PORT", "8123"))
USER = os.environ.get("CLICKHOUSE_E2E_USER", "e2e")
PASSWORD = os.environ.get("CLICKHOUSE_E2E_PASSWORD", "e2e")


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


SCHEMA = settings.REPO_ROOT / "clickhouse_db_schema"
migrate = _load("clickhouse_db_schema_migrate_ci_cost_e2e", SCHEMA / "migrate.py")

# What the rule reads -> the table here, and how often the rule's text names
# it (test_ci_cost_alerts.test_sql).
TABLES = {
    f"{settings.ALERT_DATABASE}.cost_config": ("cost_config", 2),
    "ci.test_cost": ("test_cost", 2),
    "ci.owners": ("owners", 1),
    "default.push": ("push", 1),
}
TABLE_REF = re.compile(r"\b(FROM|JOIN)(\s+)(\w+\.\w+)\b")
# The ci tables the rule reads, created and altered as the ci migrations do.
CI_TABLES = ("cost_config", "test_cost", "owners")
# default.push's columns the rule reads, with production's types (its
# system.columns, 2026-12-30: head_commit and repository are wider Tuples
# there, with these elements' types). A MergeTree, as the rule reads it with
# PREWHERE; not Replacing, so duplicate pushes stay for uniqExact to count once.
PUSH_TABLE = """CREATE TABLE push
(
    head_commit Tuple(id String, timestamp DateTime64(9)),
    repository Tuple(full_name String),
    ref String,
    deleted Bool
)
ENGINE = MergeTree
ORDER BY (head_commit.timestamp, head_commit.id)"""

H = 3_600_000  # ms per hour
TODAY = dt.date(2026, 12, 20)
DEC = {d: dt.date(2026, 12, d) for d in range(10, 23)}
# The 5 whole days the rule reads at TODAY: Dec 14-18.
WINDOW = [DEC[d] for d in range(14, 19)]
SPAN = "Dec 14-18"
REPO = settings.REPO
OTHER_REPO = "fixture-org/fixture-repo"
MAIN, MASTER = "refs/heads/main", "refs/heads/master"
WORKFLOW = ".github/workflows/fixture.yml"
GIT_SHA, OTHER_SHA = "f" * 40, "e" * 40
SYNC_BASE = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.timezone.utc)

OWNER, SHARER, ABSENT = "fixture-owner", "fixture-sharer", "fixture-absent"
PROBE, EDGE, IDLE = "fixture-labels", "fixture-edge", "fixture-idle"
CPU_FILE, GPU_FILE = "test/fixture/test_cpu.py", "test/fixture/test_gpu.py"
SHARED_FILE, OTHER_FILE = "test/fixture/test_shared.py", "test/fixture/test_other.py"
RETIRED_FILE = "test/fixture/test_retired.py"
PROBE_FILE, EDGE_FILE = "test/fixture/test_labels.py", "test/fixture/test_edge.py"
IDLE_FILE = "test/fixture/test_idle.py"
FILE_OWNERS = {
    CPU_FILE: [OWNER],
    GPU_FILE: [OWNER],
    SHARED_FILE: [OWNER, SHARER],
    # Owned by an owner the sync lacks: never anyone else's.
    OTHER_FILE: ["fixture-other"],
    # Only in older computations (standard_costs).
    RETIRED_FILE: [OWNER],
    PROBE_FILE: [PROBE],
    EDGE_FILE: [EDGE],
    # Only pull_request rows: no push:main hours.
    IDLE_FILE: [IDLE],
}

# ---------------------------------------------------------------- the map

CPU_OSDC, CPU_SC, GPU_OSDC = "fixture-cpu-osdc", "fixture-cpu-sc", "fixture-gpu-osdc"
FIXED_MAC, UNMAPPED = "fixture-fixed-mac", "fixture-unmapped"
SELF = "self-hosted"
# label -> (bucket, source). lf-c- overlaps lf-: lf-c-fixture-ovl is
# fixture-ovl (longest prefix first), never c-fixture-ovl.
LABELS = {
    CPU_OSDC: ("elastic_cpu", "osdc"),
    CPU_SC: ("elastic_cpu", "scale_config"),
    GPU_OSDC: ("elastic_gpu", "osdc"),
    FIXED_MAC: ("fixed", "default"),
    "fixture-ovl": ("elastic_gpu", "scale_config"),
    "c-fixture-ovl": ("elastic_cpu", "scale_config"),
    "c-fixture-only-c": ("elastic_cpu", "scale_config"),
}
SCALE_PREFIXES = ("lf-", "lf-c-", "mt-")


def map_file(
    labels: Optional[Dict[str, Tuple[str, str]]] = None,
    scale_config: Sequence[str] = SCALE_PREFIXES,
) -> bytes:
    """runner-label-buckets.json as buckets update writes it; valid per check."""
    data = {
        "version": buckets.VERSION,
        "source": {"ci_infra_sha": "0" * 40},
        "prefixes": {"osdc": ["lf-", "mt-"], "scale_config": list(scale_config)},
        "labels": {
            label: {"bucket": b, "source": s, "reason": "fixture"}
            for label, (b, s) in (LABELS if labels is None else labels).items()
        },
    }
    raw = buckets.render(buckets.canonical(data)).encode()
    assert buckets.problems(raw) == [], buckets.problems(raw)
    return raw


MAP = map_file()

# ------------------------------------------------------------- the owners


def entry(
    cpu: Optional[int] = 25,
    gpu: Optional[int] = 25,
    occupancy: Tuple[float, float] = (0.0, 0.0),
    test_ratio: Tuple[float, float] = (0.0, 0.0),
) -> OwnerEntry:
    """An owner's entry: growths, and (elastic CPU, GPU) baselines per attribution."""
    return OwnerEntry(
        window=("2026-11-01", "2026-11-14"),
        days=14,
        excluded_days=[],
        main_pushes=140,
        runner_label_buckets=hashlib.sha256(MAP).hexdigest(),
        growth_pct={"elastic_cpu": cpu, "elastic_gpu": gpu, "fixed": None},
        baseline={
            a: {"elastic_cpu": c, "elastic_gpu": g, "fixed": 0.0}
            for a, (c, g) in (("occupancy", occupancy), ("test_ratio", test_ratio))
        },
        note="fixture",
    )


OWNERS = {
    OWNER: entry(occupancy=(2.4, 1.6), test_ratio=(3.2, 0.75)),
    SHARER: entry(occupancy=(0.8, 0.45), test_ratio=(0.5, 0.5)),
    # Zero baselines: the floors are the whole allowance.
    PROBE: entry(),
    EDGE: entry(gpu=50, occupancy=(2.4, 1.0), test_ratio=(2.4, 1.0)),
    IDLE: entry(occupancy=(4.0, 2.0), test_ratio=(4.0, 2.0)),
}


def with_growth(owner: str, cpu: Optional[int], gpu: Optional[int]) -> OwnerEntry:
    e = OWNERS[owner]
    return dataclasses.replace(
        e, growth_pct={**e.growth_pct, "elastic_cpu": cpu, "elastic_gpu": gpu}
    )


def with_baseline(owner: str, attribution: str, cpu: float, gpu: float) -> OwnerEntry:
    e = OWNERS[owner]
    b = {a: dict(v) for a, v in e.baseline.items()}
    b[attribution].update(elastic_cpu=cpu, elastic_gpu=gpu)
    return dataclasses.replace(e, baseline=b)


def owner_file(
    changes: Optional[Dict[str, Optional[OwnerEntry]]] = None,
    attribution: str = "occupancy",
) -> bytes:
    """owner-growth.json as the CLI renders it, OWNERS with changes (None
    removes an owner); valid per check."""
    owners = {**OWNERS, **(changes or {})}
    entries = {o: e for o, e in owners.items() if e is not None}
    raw = config.render(OwnerGrowth(attribution, entries)).encode()
    assert config.problems(raw) == [], config.problems(raw)
    return raw


OG = owner_file()

# ----------------------------------------------------------- test_cost rows


def ms(hours: float) -> int:
    out = round(hours * H)
    assert abs(out - hours * H) < 1e-6, hours
    return out


@dataclasses.dataclass
class Cost:
    """A test_cost row: occupancy and test_ratio runner ms. computed is the
    computation's start, its day + 28h (whole) unless given."""

    day: dt.date
    file: str
    labels: Tuple[str, ...]
    occupancy: int
    test_ratio: int
    computed: Optional[dt.datetime] = None
    trigger: str = settings.MAIN
    repo: str = REPO
    env: int = 1

    @property
    def computed_at(self) -> dt.datetime:
        return self.computed or at(self.day, 28)


def at(day: dt.date, hours: float) -> dt.datetime:
    """day's midnight UTC plus hours."""
    start = dt.datetime.combine(day, dt.time(), dt.timezone.utc)
    return start + dt.timedelta(hours=hours)


def cost(
    day: dt.date,
    file: str,
    labels: Sequence[str],
    occ: float,
    tr: Optional[float] = None,
    **kw: Any,
) -> Cost:
    """A row in hours (test_ratio defaults to occupancy)."""
    return Cost(day, file, tuple(labels), ms(occ), ms(occ if tr is None else tr), **kw)


# Per window day (h): fixture-owner's elastic CPU, occupancy 2.48 + 2 + 4/2 =
# 6.48 (32.4 h, 3.24 h/commit) and test_ratio 1 + 2 + 2/2 = 4 (2.00); elastic
# GPU 1.4 + 2/2 = 2.4 (1.20) and 2 + 2/2 = 3 (1.50). fixture-sharer has half
# of test_shared.py: CPU 2 (1.00), GPU 1 (0.50).
OWNED = [
    (CPU_FILE, (CPU_OSDC, SELF), 2.48, 1.0),
    # Prefixed: its base fixture-cpu-sc is a scale_config entry.
    (CPU_FILE, ("lf-" + CPU_SC, SELF), 2.0, 2.0),
    (SHARED_FILE, (CPU_OSDC,), 4.0, 2.0),
    (GPU_FILE, (GPU_OSDC, SELF), 1.4, 2.0),
    (SHARED_FILE, (GPU_OSDC,), 2.0, 2.0),
    # Fixed: mapped fixed, unmapped, and two labels besides self-hosted.
    (CPU_FILE, (FIXED_MAC,), 1.0, 1.0),
    (CPU_FILE, (UNMAPPED, SELF), 1.0, 1.0),
    (CPU_FILE, (CPU_OSDC, GPU_OSDC), 1.0, 1.0),
    # Another owner's file.
    (OTHER_FILE, (CPU_OSDC,), 5.0, 5.0),
]
# fixture-labels' runner labels, 2**i hours each on Dec 16: each bucket's sum
# names the labels in it. (labels, bucket under MAP)
PROBES = [
    ((CPU_OSDC, SELF), "elastic_cpu"),
    (("lf-" + CPU_SC,), "elastic_cpu"),
    ((GPU_OSDC,), "elastic_gpu"),
    ((FIXED_MAC,), "fixed"),
    ((UNMAPPED,), "fixed"),
    ((CPU_OSDC, GPU_OSDC), "fixed"),
    # A prefix on an OSDC entry: no scale_config base, so fixed.
    (("lf-" + CPU_OSDC,), "fixed"),
    # Longest prefix (lf-c-): fixture-ovl, not c-fixture-ovl (elastic CPU).
    (("lf-c-fixture-ovl",), "elastic_gpu"),
    (("mt-" + CPU_SC, SELF), "elastic_cpu"),
    ((SELF,), "fixed"),
    # Longest prefix only: fixture-only-c isn't mapped; c-fixture-only-c is.
    (("lf-c-fixture-only-c",), "fixed"),
]
# fixture-edge on Dec 15: 30.00006 h elastic CPU (3.000006 h/commit) and
# 13.99995 h elastic GPU (1.399995): growth used 1.00001 and 0.79999.
EDGE_CPU_MS, EDGE_GPU_MS = 108_000_216, 50_399_820


def standard_costs() -> List[Cost]:
    rows = []
    for day in WINDOW:
        rows += [cost(day, f, ls, occ, tr) for f, ls, occ, tr in OWNED]
        # Other triggers, an owner without push:main rows, an older
        # computation (one of its files absent from the newer one), and
        # another repo's rows: in the same computation (as production's hold
        # several repos), and in a later one.
        rows += [
            cost(day, CPU_FILE, (CPU_OSDC, SELF), 50, trigger=t)
            for t in ("pull_request", "ciflow", "other")
        ]
        rows.append(cost(day, IDLE_FILE, (CPU_OSDC,), 10, trigger="pull_request"))
        rows.append(cost(day, CPU_FILE, (CPU_OSDC, SELF), 50, computed=at(day, 20)))
        rows.append(cost(day, RETIRED_FILE, (CPU_OSDC,), 30, computed=at(day, 20)))
        rows.append(cost(day, CPU_FILE, (CPU_OSDC, SELF), 100, repo=OTHER_REPO))
        rows.append(
            cost(
                day,
                CPU_FILE,
                (CPU_OSDC, SELF),
                100,
                repo=OTHER_REPO,
                computed=at(day, 30),
            )
        )
    rows += [
        Cost(DEC[15], EDGE_FILE, (CPU_OSDC,), EDGE_CPU_MS, EDGE_CPU_MS),
        Cost(DEC[15], EDGE_FILE, (GPU_OSDC,), EDGE_GPU_MS, EDGE_GPU_MS),
    ]
    rows += [
        cost(DEC[16], PROBE_FILE, ls, 2**i, env=100 + i)
        for i, (ls, _) in enumerate(PROBES)
    ]
    # Dec 13: whole, a day before the window (in it once Dec 18 isn't whole):
    # CPU 4 x 6.48 + 5.28 = 31.2 h (3.12 h/commit), GPU 4 x 2.4 + 4.4 = 14 (1.40).
    rows += [
        cost(DEC[13], CPU_FILE, (CPU_OSDC, SELF), 5.28),
        cost(DEC[13], GPU_FILE, (GPU_OSDC, SELF), 4.4),
    ]
    # Dec 19: filling, its latest computation before Dec 19 + 27h.
    rows.append(
        cost(DEC[19], CPU_FILE, (CPU_OSDC, SELF), 100, computed=at(DEC[19], 26))
    )
    return rows


@dataclasses.dataclass
class Push:
    id: str
    at: str  # UTC, to the nanosecond
    ref: str = MAIN
    repo: str = REPO
    deleted: bool = False


# 2 main pushes a day; the window's 10 include both of its edges (Dec 14
# 00:00 and Dec 18 23:59:59.999999999) and one push to master; the pushes
# just outside it don't count, nor do the duplicate, the deleted one and the
# other refs and repos.
PUSHES = [
    Push("fixture-push-13a", "2026-12-13 08:00:00"),
    Push("fixture-push-13b", "2026-12-13 23:59:59.999999999"),
    Push("fixture-push-14a", "2026-12-14 00:00:00"),
    Push("fixture-push-14b", "2026-12-14 12:00:00"),
    Push("fixture-push-15a", "2026-12-15 08:00:00"),
    Push("fixture-push-15b", "2026-12-15 16:00:00", ref=MASTER),
    Push("fixture-push-16a", "2026-12-16 08:00:00"),
    Push("fixture-push-16a", "2026-12-16 08:00:00"),
    Push("fixture-push-16b", "2026-12-16 16:00:00"),
    Push("fixture-push-16c", "2026-12-16 09:00:00", ref="refs/heads/fixture-branch"),
    Push("fixture-push-16d", "2026-12-16 10:00:00", ref="refs/tags/ciflow/trunk/1"),
    Push("fixture-push-16e", "2026-12-16 11:00:00", deleted=True),
    Push("fixture-push-16f", "2026-12-16 12:00:00", repo=OTHER_REPO),
    Push("fixture-push-17a", "2026-12-17 08:00:00"),
    Push("fixture-push-17b", "2026-12-17 16:00:00"),
    Push("fixture-push-18a", "2026-12-18 08:00:00"),
    Push("fixture-push-18b", "2026-12-18 23:59:59.999999999"),
    Push("fixture-push-19a", "2026-12-19 00:00:00"),
    Push("fixture-push-19b", "2026-12-19 12:00:00"),
]

# ------------------------------------------------------------ the server


def connect(database: str = "default", **options: Any) -> Any:
    import clickhouse_connect

    return clickhouse_connect.get_client(
        host=HOST,
        port=PORT,
        username=USER,
        password=PASSWORD,
        database=database,
        settings=options,
    )


def refuse_a_real_server() -> None:
    """Raise unless the server is a local throwaway one: a loopback host (or
    CLICKHOUSE_E2E_ALLOW_REMOTE=1 for a remote sandbox), no ci database, which
    a real server, or a tunnel to one, has, and UTC."""
    allowed = os.environ.get("CLICKHOUSE_E2E_ALLOW_REMOTE") == "1"
    if HOST not in ("127.0.0.1", "localhost", "::1") and not allowed:
        raise RuntimeError(
            f"CLICKHOUSE_E2E_HOST={HOST} is not local; this test creates and drops"
            " databases. Set CLICKHOUSE_E2E_ALLOW_REMOTE=1 for a sandbox."
        )
    server = connect()
    if server.command("EXISTS DATABASE ci"):
        raise RuntimeError("the server has a ci database: refusing a real server")
    if server.command("SELECT timezone()") != "UTC":
        raise RuntimeError("the server's time zone isn't UTC, as production's is")


def drop_database(database: str) -> None:
    connect().command(f"DROP DATABASE IF EXISTS {database} SYNC")


def schema_statements() -> List[str]:
    """The CREATE and ALTER TABLE statements of CI_TABLES, in migration
    order, as migrate.py reads the ci folder; nothing else (000001's
    server-wide CREATE OR REPLACE FUNCTION, say)."""
    out, created = [], []
    for migration in migrate.migrations(SCHEMA / "ci"):
        for sql in migration.statements:
            found = re.match(r"(CREATE|ALTER) TABLE (\w+)\b", " ".join(sql.split()))
            if found and found.group(2) in CI_TABLES:
                out.append(sql)
                created += [found.group(2)] if found.group(1) == "CREATE" else []
    assert sorted(created) == sorted(CI_TABLES), created
    return out


def rewrite(sql: str, database: str, today: dt.date) -> str:
    """The rule's SQL with its four table references naming database's
    tables, and today() today; every other byte as is."""
    found = Counter(m.group(3) for m in TABLE_REF.finditer(sql))
    assert found == {name: n for name, (_, n) in TABLES.items()}, found
    sql = TABLE_REF.sub(
        lambda m: f"{m.group(1)}{m.group(2)}{database}.{TABLES[m.group(3)][0]}", sql
    )
    assert {m.group(3).split(".")[0] for m in TABLE_REF.finditer(sql)} == {database}
    assert sql.count("today()") == 2
    return sql.replace("today()", f"toDate('{today.isoformat()}')")


class Local(sources.ClickHouse):
    """sources.ClickHouse (the client sync and alerts use) on the throwaway
    server: the rule's queries (ci_cost:growth_rule) are rewritten, and each
    answer kept."""

    def __init__(self, database: str) -> None:
        super().__init__()
        self._client = connect()
        self._host = f"{HOST}:{PORT}"
        self.database = database
        self.today = TODAY
        self.answers: List[List[Dict[str, Any]]] = []

    def query(self, sql: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        if sql.startswith("-- ci_cost:growth_rule\n"):
            sql = rewrite(sql, self.database, self.today)
        rows = super().query(sql, params)
        self.answers.append(rows)
        return rows


# ------------------------------------------------------------ expectations


def stats(
    g: Optional[int],
    base: Optional[float],
    allowance: Optional[float],
    floor: Optional[bool],
    open_above: Optional[float],
    close_below: Optional[float],
    current: Optional[float],
    used: float,
) -> Dict[str, Any]:
    """A bucket in D's data, as written (4 decimals)."""
    return dict(
        zip(
            alerts.STATS,
            (g, base, allowance, floor, open_above, close_below, current, used),
        )
    )


def alerted(g: int, base: float, current: float, fl: float) -> Dict[str, Any]:
    """An alerted bucket's numbers by the rule's formula, rounded as D's data."""
    allowance = max(g / 100 * base, fl)
    return {
        k: round(v, 4) if isinstance(v, float) else v
        for k, v in stats(
            g,
            base,
            allowance,
            g / 100 * base < fl,
            base + allowance,
            base + 0.8 * allowance,
            current,
            (current - base) / allowance,
        ).items()
    }


CPU_FLOOR, GPU_FLOOR = (settings.ALERT_FLOORS[b] for b in settings.ELASTIC)
# fixture-owner at TODAY, under OG (occupancy, 25%).
OWNER_CPU = stats(25, 2.4, 0.6, False, 3.0, 2.88, 3.24, 1.4)
OWNER_GPU = stats(25, 1.6, 0.4, False, 2.0, 1.92, 1.2, -1.0)
OWNER_DETAIL = {
    "elastic_cpu": f"3.24 h/commit over {SPAN} vs open line 3.00"
    " (baseline 2.40 + 0.60 = 25%), closes below 2.88",
    "elastic_gpu": f"1.20 h/commit over {SPAN} vs open line 2.00"
    " (baseline 1.60 + 0.40 = 25%), closes below 1.92",
}
OWNER_NUMBERS = [
    [OWNER, "elastic_cpu", "140.0%", "3.24", "2.40", "0.60 (25%)", "3.00", "2.88"],
    [OWNER, "elastic_gpu", "-100.0%", "1.20", "1.60", "0.40 (25%)", "2.00", "1.92"],
]


def iso(t: dt.datetime) -> str:
    """synced_at as D's data writes it."""
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}000Z"


# --------------------------------------------------------------- the cases


@skipUnless(HOST, "CLICKHOUSE_E2E_HOST is not set")
class RuleCase(TestCase):
    """A fresh database per class; each test starts from the standard
    fixtures and one sync of OG and MAP."""

    database = ""

    @classmethod
    def setUpClass(cls) -> None:
        refuse_a_real_server()
        cls.database = f"ci_cost_e2e_{uuid.uuid4().hex[:12]}"
        connect().command(f"CREATE DATABASE {cls.database}")
        # A class cleanup, not tearDownClass: it also runs when the rest of
        # setUpClass fails.
        cls.addClassCleanup(drop_database, cls.database)
        db = connect(cls.database)
        for sql in schema_statements() + [PUSH_TABLE]:
            db.command(sql)
        for table in CI_TABLES + ("push",):
            db.command(f"SYSTEM STOP MERGES {table}")

    def setUp(self) -> None:
        # Fixtures are written synchronously, as test_cost_mv and the owners
        # job write them (the server's default is async_insert = 1).
        self.db = connect(self.database, async_insert=0)
        for table in CI_TABLES + ("push",):
            self.db.command(f"TRUNCATE TABLE {table}")
        self.client = Local(self.database)
        self.syncs = 0
        self.insert_costs(standard_costs())
        self.insert_owners(FILE_OWNERS)
        self.insert_pushes(PUSHES)
        self.synced_at = self.sync(OG, MAP)

    # --------------------------------------------------------- writing

    def insert_costs(self, rows: Sequence[Cost]) -> None:
        """One insert per computation, every repo's rows in it, as
        test_cost_mv writes them."""
        columns = [
            "day",
            "repo",
            "workflow_path",
            "test_file",
            "test_module",
            "environments_id",
            "runner_labels",
            "trigger",
            "owners",
            "executed_test_milliseconds",
            "skipped_test_milliseconds",
            "held_milliseconds",
            "occupancy_runner_milliseconds",
            "test_ratio_runner_milliseconds",
            "computed_at",
        ]
        by_computation: Dict[dt.datetime, List[List[Any]]] = {}
        for r in rows:
            by_computation.setdefault(r.computed_at, []).append(
                [
                    r.day,
                    r.repo,
                    WORKFLOW,
                    r.file,
                    "",
                    r.env,
                    sorted(r.labels),
                    r.trigger,
                    FILE_OWNERS.get(r.file, []),
                    r.test_ratio,
                    0,
                    r.occupancy,
                    r.occupancy,
                    r.test_ratio,
                    r.computed_at,
                ]
            )
        for block in by_computation.values():
            self.db.insert("test_cost", block, column_names=columns)

    def insert_owners(self, owners: Dict[str, List[str]]) -> None:
        rows = [[REPO, f, o] for f, o in owners.items()]
        # Another repo's owners never count.
        rows.append([OTHER_REPO, OTHER_FILE, [OWNER]])
        self.db.insert("owners", rows, column_names=["repo", "file", "owners"])

    def insert_pushes(self, pushes: Sequence[Push]) -> None:
        values = ", ".join(
            f"({rules.literal(p.id)}, {rules.literal(p.at)}, {rules.literal(p.repo)},"
            f" {rules.literal(p.ref)}, {str(p.deleted).lower()})"
            for p in pushes
        )
        self.db.command(
            "INSERT INTO push SELECT tuple(id, toDateTime64(at, 9)), tuple(repo), ref,"
            " deleted FROM values('id String, at String, repo String, ref String,"
            f" deleted Bool', {values})"
        )

    def files(self, og: bytes, rlb: bytes) -> List[mirror.File]:
        return [
            mirror.File(mirror.OWNER_GROWTH, Path("fixture/og.json"), og, "fixture"),
            mirror.File(mirror.RUNNER_LABEL_BUCKETS, Path("fixture/rlb.json"), rlb, ""),
        ]

    def next_sync(self) -> dt.datetime:
        """A millisecond after the last sync."""
        self.syncs += 1
        return SYNC_BASE + dt.timedelta(milliseconds=self.syncs)

    def sync(
        self,
        og: Optional[bytes] = OG,
        rlb: Optional[bytes] = MAP,
        git_sha: str = GIT_SHA,
        synced_at: Optional[dt.datetime] = None,
    ) -> dt.datetime:
        """A sync of the files given (None leaves one out), as sync writes it."""
        files = [
            f
            for f in self.files(og or b"", rlb or b"")
            if (og if f.name == mirror.OWNER_GROWTH else rlb) is not None
        ]
        synced_at = synced_at or self.next_sync()
        mirror.insert(
            self.client, mirror.Sync(self.database, git_sha, None, files), synced_at
        )
        return synced_at

    # --------------------------------------------------------- reading

    def read(
        self, owner: str = OWNER, today: dt.date = TODAY
    ) -> Optional[alerts.Reading]:
        """alerts.growth_used: A and D run once each, held to what Grafana
        reads (contract); None when they return no rows."""
        self.client.today = today
        self.client.answers = []
        reading = alerts.growth_used(self.client, owner)
        a, d = self.client.answers
        self.contract(owner, a, d)
        return reading

    def contract(
        self, owner: str, a: List[Dict[str, Any]], d: List[Dict[str, Any]]
    ) -> None:
        """No rows from both, or one per elastic bucket from both: the same
        owner, bucket and growth used; D's detail without the characters
        alerting-infra strips, and its data the same JSON on both rows, with
        every key and type."""
        if not a:
            self.assertEqual(d, [])
            return
        keys = [(owner, b) for b in settings.ELASTIC]
        self.assertEqual([(r["owner"], r["bucket"]) for r in a], keys)
        self.assertEqual([(r["owner"], r["bucket"]) for r in d], keys)
        self.assertEqual([list(r) for r in a], [["owner", "bucket", "growth_used"]] * 2)
        self.assertEqual(
            [list(r) for r in d],
            [["owner", "bucket", "growth_used", "detail", "data"]] * 2,
        )
        self.assertEqual([r["growth_used"] for r in d], [r["growth_used"] for r in a])
        for r in d:
            self.assertTrue(r["detail"].isascii(), r["detail"])
            self.assertFalse(set(r["detail"]) & rules.STRIPPED, r["detail"])
        self.assertEqual(d[0]["data"], d[1]["data"])
        data = json.loads(d[0]["data"])
        self.assertEqual(
            list(data),
            ["v", "owner", "attribution", "window", "baseline_window", "sync"]
            + list(settings.ELASTIC),
        )
        self.assertEqual((data["v"], data["owner"]), (rules.DATA_VERSION, owner))
        self.assertIn(data["attribution"], settings.ATTRIBUTIONS)
        self.assertEqual(len(data["window"]), 2)
        for day in data["window"]:
            dt.date.fromisoformat(day)
        self.assertTrue(all(isinstance(x, str) for x in data["baseline_window"]))
        self.assertEqual(list(data["sync"]), ["synced_at", "git_sha"])
        for r in a:
            s = data[r["bucket"]]
            self.assertEqual(list(s), list(alerts.STATS))
            self.assertIsNone(alerts._stats_problem(s))
            self.assertIsInstance(s["growth_used"], (int, float))
            self.assertAlmostEqual(s["growth_used"], r["growth_used"], delta=5e-5)

    def assertRead(
        self,
        r: Optional[alerts.Reading],
        cpu: Dict[str, Any],
        gpu: Dict[str, Any],
        window: Tuple[str, str] = ("2026-12-14", "2026-12-18"),
        attribution: str = "occupancy",
    ) -> None:
        """Each bucket's numbers in D's data, and A's growth used (rounded
        as data writes it; test_precision_at_the_lines checks it unrounded)."""
        assert r is not None, "no rows"
        for b, want in (("elastic_cpu", cpu), ("elastic_gpu", gpu)):
            self.assertEqual(r.data[b], want, b)
            self.assertEqual(round(r.growth_used[b], 4), want["growth_used"], b)
        self.assertEqual(r.data["window"], list(window))
        self.assertEqual(r.data["attribution"], attribution)

    def assertNoRows(self, owner: str = OWNER, today: dt.date = TODAY) -> None:
        self.assertIsNone(self.read(owner, today))

    def assertZeros(self, r: Optional[alerts.Reading], why: str) -> None:
        """Two rows of 0 (closing the alerts), not alerted for why."""
        assert r is not None, "no rows"
        self.assertEqual(r.growth_used, {"elastic_cpu": 0.0, "elastic_gpu": 0.0})
        for b in settings.ELASTIC:
            self.assertTrue(r.detail[b].startswith(f"not alerted ({why}); "), r.detail)


class TestBaselineReflected(RuleCase):
    """growth_used = (current - baseline) / max(growth x baseline, floor),
    opening above baseline + allowance and closing below baseline + 0.8
    allowance; a sync with new baselines changes only those."""

    def test_standard(self):
        r = self.read()
        self.assertRead(r, OWNER_CPU, OWNER_GPU)
        self.assertEqual(r.detail, OWNER_DETAIL)
        self.assertEqual(alerts._numbers(OWNER, r), OWNER_NUMBERS)
        self.assertEqual(r.data["baseline_window"], ["2026-11-01", "2026-11-14"])
        self.assertEqual(
            r.data["sync"], {"synced_at": iso(self.synced_at), "git_sha": GIT_SHA}
        )

    def test_new_baselines_with_floors(self):
        # 25% of 1.6 (0.4) and of 0.8 (0.2) are under the floors 0.5 and 0.25.
        self.sync(owner_file({OWNER: with_baseline(OWNER, "occupancy", 1.6, 0.8)}))
        r = self.read()
        self.assertRead(
            r,
            stats(25, 1.6, 0.5, True, 2.1, 2.0, 3.24, 3.28),
            stats(25, 0.8, 0.25, True, 1.05, 1.0, 1.2, 1.6),
        )
        self.assertEqual(
            r.detail,
            {
                "elastic_cpu": f"3.24 h/commit over {SPAN} vs open line 2.10"
                " (baseline 1.60 + 0.50 floor), closes below 2.00",
                "elastic_gpu": f"1.20 h/commit over {SPAN} vs open line 1.05"
                " (baseline 0.80 + 0.25 floor), closes below 1.00",
            },
        )
        self.assertEqual(
            alerts._numbers(OWNER, r),
            [
                [
                    OWNER,
                    "elastic_cpu",
                    "328.0%",
                    "3.24",
                    "1.60",
                    "0.50 (floor)",
                    "2.10",
                    "2.00",
                ],
                [
                    OWNER,
                    "elastic_gpu",
                    "160.0%",
                    "1.20",
                    "0.80",
                    "0.25 (floor)",
                    "1.05",
                    "1.00",
                ],
            ],
        )
        # Back to the old bytes: the old numbers.
        self.sync()
        self.assertRead(self.read(), OWNER_CPU, OWNER_GPU)

    def test_growth_at_the_floor(self):
        # 25% of 2.0 (0.5) and of 1.0 (0.25) are the floors exactly: not
        # "floor", which is only below them.
        self.sync(owner_file({OWNER: with_baseline(OWNER, "occupancy", 2.0, 1.0)}))
        r = self.read()
        self.assertRead(
            r,
            stats(25, 2.0, 0.5, False, 2.5, 2.4, 3.24, 2.48),
            stats(25, 1.0, 0.25, False, 1.25, 1.2, 1.2, 0.8),
        )
        self.assertEqual(
            r.detail,
            {
                "elastic_cpu": f"3.24 h/commit over {SPAN} vs open line 2.50"
                " (baseline 2.00 + 0.50 = 25%), closes below 2.40",
                "elastic_gpu": f"1.20 h/commit over {SPAN} vs open line 1.25"
                " (baseline 1.00 + 0.25 = 25%), closes below 1.20",
            },
        )
        self.assertEqual(
            [row[5] for row in alerts._numbers(OWNER, r)], ["0.50 (25%)", "0.25 (25%)"]
        )

    def test_zero_baseline_and_no_hours(self):
        # fixture-labels' baselines are 0: the floors are the allowance.
        r = self.read(PROBE)
        self.assertEqual(
            (r.data["elastic_cpu"]["allowance"], r.data["elastic_cpu"]["floor"]),
            (CPU_FLOOR, True),
        )
        self.assertAlmostEqual(r.growth_used["elastic_cpu"], 25.9 / 0.5, places=9)
        self.assertAlmostEqual(r.growth_used["elastic_gpu"], 13.2 / 0.25, places=9)
        # Fresh data, but no push:main hours for fixture-idle's file.
        r = self.read(IDLE)
        self.assertRead(
            r,
            stats(25, 4.0, 1.0, False, 5.0, 4.8, 0.0, -4.0),
            stats(25, 2.0, 0.5, False, 2.5, 2.4, 0.0, -4.0),
        )
        self.assertEqual(
            r.detail["elastic_cpu"],
            f"0.00 h/commit over {SPAN} vs open line 5.00 (baseline 4.00 + 1.00 = 25%),"
            " closes below 4.80",
        )

    def test_precision_at_the_lines(self):
        """A keeps full precision just past each line, where D's data rounds
        to it: 1.00001 opens, 0.79999 closes."""
        r = self.read(EDGE)
        self.assertGreater(r.growth_used["elastic_cpu"], rules.OPEN_ABOVE)
        self.assertLess(r.growth_used["elastic_gpu"], rules.CLOSE_BELOW)
        self.assertAlmostEqual(r.growth_used["elastic_cpu"], 1.00001, places=9)
        self.assertAlmostEqual(r.growth_used["elastic_gpu"], 0.79999, places=9)
        self.assertEqual(r.data["elastic_cpu"]["growth_used"], 1.0)
        self.assertEqual(r.data["elastic_gpu"]["growth_used"], 0.8)
        self.assertEqual(r.data["elastic_cpu"]["current"], 3.0)
        self.assertEqual(
            r.detail,
            {
                "elastic_cpu": f"3.00 h/commit over {SPAN} vs open line 3.00"
                " (baseline 2.40 + 0.60 = 25%), closes below 2.88",
                "elastic_gpu": f"1.40 h/commit over {SPAN} vs open line 1.50"
                " (baseline 1.00 + 0.50 = 50%), closes below 1.40",
            },
        )


class TestBucketsReflected(RuleCase):
    """The map's buckets, read at each evaluation, as capacity.ts reads them."""

    def currents(self, owner: str = OWNER) -> Tuple[float, float]:
        r = self.read(owner)
        assert r is not None
        return r.data["elastic_cpu"]["current"], r.data["elastic_gpu"]["current"]

    def test_moves(self):
        moved = {
            # fixture-cpu-osdc's 2.24 h/commit move to GPU; the sum stays 4.44.
            "to GPU": ({CPU_OSDC: ("elastic_gpu", "osdc")}, (1.0, 3.44)),
            "to fixed": ({CPU_OSDC: ("fixed", "default")}, (1.0, 1.2)),
            # lf-fixture-cpu-sc follows its base entry.
            "base to GPU": ({CPU_SC: ("elastic_gpu", "scale_config")}, (2.24, 2.2)),
        }
        self.assertEqual(self.currents(), (3.24, 1.2))
        for name, (change, (cpu, gpu)) in moved.items():
            with self.subTest(name):
                self.sync(rlb=map_file({**LABELS, **change}))
                r = self.read()
                self.assertRead(
                    r,
                    alerted(25, 2.4, cpu, CPU_FLOOR),
                    alerted(25, 1.6, gpu, GPU_FLOOR),
                )
                self.assertEqual(
                    alerts._numbers(OWNER, r)[0][3:5], [f"{cpu:.2f}", "2.40"]
                )
        self.sync()
        self.assertEqual(self.currents(), (3.24, 1.2))

    def probe(
        self,
        labels: Dict[str, Tuple[str, str]],
        prefixes: Sequence[str] = SCALE_PREFIXES,
    ) -> Dict[str, int]:
        """fixture-labels' buckets under a map: each label's 2**i hours land
        as the rule reads them, and as buckets.CapacityMap (capacity.ts's
        reader) does."""
        raw = map_file(labels, prefixes)
        cmap = buckets.parse_map(json.loads(raw))
        self.sync(rlb=raw)
        want = dict.fromkeys(buckets.BUCKETS, 0)
        for i, (ls, _) in enumerate(PROBES):
            want[cmap.lookup(",".join(sorted(ls)))[0]] += 2**i
        got = self.currents(PROBE)
        self.assertEqual(got, (want["elastic_cpu"] / 10, want["elastic_gpu"] / 10))
        return want

    def test_label_reading(self):
        want = self.probe(LABELS)
        self.assertEqual(
            want,
            {
                b: sum(2**i for i, (_, bucket) in enumerate(PROBES) if bucket == b)
                for b in buckets.BUCKETS
            },
        )
        self.assertEqual(self.currents(PROBE), (25.9, 13.2))

    def test_label_precedence(self):
        # An exact prefixed entry beats its base (lf-fixture-cpu-sc, 2 h).
        want = self.probe({**LABELS, "lf-" + CPU_SC: ("elastic_gpu", "osdc")})
        self.assertEqual((want["elastic_cpu"], want["elastic_gpu"]), (257, 134))
        # Only the longest prefix: without fixture-ovl, lf-c-fixture-ovl
        # (128 h) is fixed, not c-fixture-ovl's elastic CPU.
        labels = {k: v for k, v in LABELS.items() if k != "fixture-ovl"}
        want = self.probe(labels)
        self.assertEqual((want["elastic_cpu"], want["elastic_gpu"]), (259, 4))
        # A prefixed label reads its base only when that base is a
        # scale_config entry: lf-fixture-cpu-osdc (64 h) once it is.
        want = self.probe({**LABELS, CPU_OSDC: ("elastic_cpu", "scale_config")})
        self.assertEqual((want["elastic_cpu"], want["elastic_gpu"]), (323, 132))
        # Without the prefix list, no prefixed label reads its base.
        want = self.probe(LABELS, prefixes=())
        self.assertEqual((want["elastic_cpu"], want["elastic_gpu"]), (1, 4))


class TestGrowthReflected(RuleCase):
    """Growth changes the allowance and the lines; null reads 0."""

    def test_growths(self):
        cases = [
            # CPU at 25% fires (1.4), at 40% holds (0.875), at 50% closes (0.7).
            (
                25,
                stats(25, 2.4, 0.6, False, 3.0, 2.88, 3.24, 1.4),
                "140.0%",
                "0.60 (25%)",
                "3.00",
                "2.88",
            ),
            (
                40,
                stats(40, 2.4, 0.96, False, 3.36, 3.168, 3.24, 0.875),
                "87.5%",
                "0.96 (40%)",
                "3.36",
                "3.17",
            ),
            (
                50,
                stats(50, 2.4, 1.2, False, 3.6, 3.36, 3.24, 0.7),
                "70.0%",
                "1.20 (50%)",
                "3.60",
                "3.36",
            ),
            # 0 stays alerted: the floor is the allowance.
            (
                0,
                stats(0, 2.4, 0.5, True, 2.9, 2.8, 3.24, 1.68),
                "168.0%",
                "0.50 (floor)",
                "2.90",
                "2.80",
            ),
        ]
        for g, cpu, used, allowance, open_above, close_below in cases:
            with self.subTest(growth=g):
                self.sync(owner_file({OWNER: with_growth(OWNER, g, 25)}))
                r = self.read()
                self.assertRead(r, cpu, OWNER_GPU)
                self.assertEqual(
                    alerts._numbers(OWNER, r)[0],
                    [
                        OWNER,
                        "elastic_cpu",
                        used,
                        "3.24",
                        "2.40",
                        allowance,
                        open_above,
                        close_below,
                    ],
                )
                self.assertEqual(alerts._numbers(OWNER, r)[1], OWNER_NUMBERS[1])
        self.assertEqual(
            r.detail["elastic_cpu"],
            f"3.24 h/commit over {SPAN} vs open line 2.90 (baseline 2.40 + 0.50 floor),"
            " closes below 2.80",
        )

    def test_null_growth(self):
        self.sync(owner_file({OWNER: with_growth(OWNER, None, 25)}))
        r = self.read()
        self.assertRead(
            r, stats(None, 2.4, None, None, None, None, 3.24, 0.0), OWNER_GPU
        )
        self.assertEqual(
            r.detail,
            {
                "elastic_cpu": f"not alerted (growth null); 3.24 h/commit over {SPAN},"
                " baseline 2.40",
                "elastic_gpu": OWNER_DETAIL["elastic_gpu"],
            },
        )
        self.assertEqual(
            alerts._numbers(OWNER, r),
            [
                [OWNER, "elastic_cpu", "not alerted", "3.24", "2.40", "-", "-", "-"],
                OWNER_NUMBERS[1],
            ],
        )
        self.sync(owner_file({OWNER: with_growth(OWNER, None, None)}))
        r = self.read()
        self.assertZeros(r, "growth null")
        self.assertRead(
            r,
            stats(None, 2.4, None, None, None, None, 3.24, 0.0),
            stats(None, 1.6, None, None, None, None, 1.2, 0.0),
        )

    def test_owner_not_in_the_sync(self):
        r = self.read(ABSENT)
        self.assertZeros(r, "owner not in the sync")
        nothing = stats(None, None, None, None, None, None, 0.0, 0.0)
        self.assertRead(r, nothing, nothing)
        self.assertEqual(
            r.detail["elastic_cpu"],
            f"not alerted (owner not in the sync); 0.00 h/commit over {SPAN}",
        )
        self.assertEqual(r.data["baseline_window"], [])


class TestAttribution(RuleCase):
    """alerts.attribution picks the ms column and the baselines; a file's
    hours split evenly among its current owners."""

    def test_test_ratio(self):
        self.sync(owner_file(attribution="test_ratio"))
        r = self.read()
        self.assertRead(
            r,
            stats(25, 3.2, 0.8, False, 4.0, 3.84, 2.0, -1.5),
            stats(25, 0.75, 0.25, True, 1.0, 0.95, 1.5, 3.0),
            attribution="test_ratio",
        )
        self.assertEqual(
            alerts._numbers(OWNER, r),
            [
                [
                    OWNER,
                    "elastic_cpu",
                    "-150.0%",
                    "2.00",
                    "3.20",
                    "0.80 (25%)",
                    "4.00",
                    "3.84",
                ],
                [
                    OWNER,
                    "elastic_gpu",
                    "300.0%",
                    "1.50",
                    "0.75",
                    "0.25 (floor)",
                    "1.00",
                    "0.95",
                ],
            ],
        )

    def test_shared_file(self):
        # Half of test_shared.py: CPU 2 h a day, GPU 1 h.
        self.assertRead(
            self.read(SHARER),
            stats(25, 0.8, 0.5, True, 1.3, 1.2, 1.0, 0.4),
            stats(25, 0.45, 0.25, True, 0.7, 0.65, 0.5, 0.2),
        )

    def test_current_owners(self):
        """ci.owners FINAL: a newer row gives test_shared.py to fixture-owner
        alone; test_cost's owners (as computed) aren't read."""
        self.insert_owners({SHARED_FILE: [OWNER]})
        self.assertEqual(
            self.db.command(
                f"SELECT count() FROM owners WHERE file = '{SHARED_FILE}' AND repo = '{REPO}'"
            ),
            2,
        )
        self.assertEqual(
            self.db.query(
                f"SELECT DISTINCT owners FROM test_cost WHERE test_file = '{SHARED_FILE}'"
            ).result_rows,
            [([OWNER, SHARER],)],
        )
        self.assertRead(
            self.read(),
            alerted(25, 2.4, 4.24, CPU_FLOOR),
            alerted(25, 1.6, 1.7, GPU_FLOOR),
        )
        self.assertRead(
            self.read(SHARER),
            alerted(25, 0.8, 0.0, CPU_FLOOR),
            alerted(25, 0.45, 0.0, GPU_FLOOR),
        )


class TestWindow(RuleCase):
    """The last 5 days ending at the last whole day, all whole, at most 3
    days old, with main pushes; otherwise no rows."""

    def costs(self, rows: Sequence[Cost]) -> None:
        self.db.command("TRUNCATE TABLE test_cost")
        self.insert_costs(rows)

    def recompute(self, day: dt.date, computed: dt.datetime) -> None:
        """The standard rows, day's latest computation at computed."""
        self.costs(
            [
                dataclasses.replace(r, computed=computed)
                if r.day == day and r.computed is None
                else r
                for r in standard_costs()
            ]
        )

    def test_whole_at_exactly_27_hours(self):
        self.recompute(DEC[18], at(DEC[18], 27))
        self.assertRead(self.read(), OWNER_CPU, OWNER_GPU)

    def test_not_whole_a_millisecond_before(self):
        # Dec 18 isn't whole: the window is Dec 13-17, Dec 17 is 3 days old.
        self.recompute(DEC[18], at(DEC[18], 27) - dt.timedelta(milliseconds=1))
        r = self.read()
        self.assertRead(
            r,
            stats(25, 2.4, 0.6, False, 3.0, 2.88, 3.12, 1.2),
            stats(25, 1.6, 0.4, False, 2.0, 1.92, 1.4, -0.5),
            window=("2026-12-13", "2026-12-17"),
        )
        self.assertTrue(
            r.detail["elastic_cpu"].startswith("3.12 h/commit over Dec 13-17")
        )

    def test_lag(self):
        self.assertRead(self.read(today=DEC[21]), OWNER_CPU, OWNER_GPU)
        self.assertNoRows(today=DEC[22])

    def test_window_across_months(self):
        # The standard fixtures 16 days earlier, read on Dec 4: Nov 28-Dec 2.
        back = dt.timedelta(days=16)
        self.costs(
            [
                dataclasses.replace(
                    r,
                    day=r.day - back,
                    computed=None if r.computed is None else r.computed - back,
                )
                for r in standard_costs()
            ]
        )
        self.db.command("TRUNCATE TABLE push")
        self.insert_pushes(
            [
                dataclasses.replace(
                    p, at=f"{dt.date.fromisoformat(p.at[:10]) - back}{p.at[10:]}"
                )
                for p in PUSHES
            ]
        )
        r = self.read(today=TODAY - back)
        self.assertRead(r, OWNER_CPU, OWNER_GPU, window=("2026-11-28", "2026-12-02"))
        self.assertEqual(
            r.detail,
            {b: d.replace(SPAN, "Nov 28-Dec 2") for b, d in OWNER_DETAIL.items()},
        )

    def test_missing_interior_day(self):
        # Dec 13 is whole, but the window is Dec 14-18, which lacks Dec 16.
        self.costs([r for r in standard_costs() if r.day != DEC[16]])
        self.assertNoRows()

    def test_interior_day_not_whole(self):
        self.recompute(DEC[16], at(DEC[16], 26))
        self.assertNoRows()

    def test_no_main_pushes(self):
        self.db.command("TRUNCATE TABLE push")
        self.insert_pushes([p for p in PUSHES if p.ref not in (MAIN, MASTER)])
        self.assertNoRows()

    def test_push_edges(self):
        # The standard numbers count both of the window's edges (Dec 14
        # 00:00, Dec 18 23:59:59.999999999) and neither instant next to them;
        # moving either edge push out of the window leaves 9 pushes.
        for edge, change, current in (
            ("fixture-push-18b", "2026-12-19 00:00:00", 3.6),
            ("fixture-push-14a", "2026-12-13 23:59:59.999999999", 3.6),
        ):
            with self.subTest(edge):
                self.db.command("TRUNCATE TABLE push")
                self.insert_pushes(
                    [
                        dataclasses.replace(p, at=change) if p.id == edge else p
                        for p in PUSHES
                    ]
                )
                r = self.read()
                self.assertEqual(r.data["elastic_cpu"]["current"], current)


class TestRecovery(RuleCase):
    """An owner no longer alerted reads 0 on both buckets (the alerts
    close), whatever the data; an alerted one reads no rows (the alerts keep
    their state) when the data is stale or main had no pushes."""

    def no_pushes(self) -> None:
        self.db.command("TRUNCATE TABLE push")

    def test_removed_owner(self):
        self.assertRead(self.read(), OWNER_CPU, OWNER_GPU)
        self.sync(owner_file({OWNER: None}))
        self.assertZeros(self.read(), "owner not in the sync")
        self.assertZeros(self.read(today=DEC[22]), "owner not in the sync")
        self.no_pushes()
        r = self.read()
        self.assertZeros(r, "owner not in the sync")
        self.assertIsNone(r.data["elastic_cpu"]["current"])
        self.assertIn("; n/a h/commit over", r.detail["elastic_cpu"])

    def test_both_growths_null(self):
        self.sync(owner_file({OWNER: with_growth(OWNER, None, None)}))
        self.assertZeros(self.read(today=DEC[22]), "growth null")
        self.no_pushes()
        self.assertZeros(self.read(), "growth null")

    def test_one_bucket_alerted(self):
        self.sync(owner_file({OWNER: with_growth(OWNER, None, 25)}))
        self.assertIsNotNone(self.read())
        self.assertNoRows(today=DEC[22])
        self.no_pushes()
        self.assertNoRows()

    def test_growth_zero_is_alerted(self):
        self.sync(owner_file({OWNER: with_growth(OWNER, 0, None)}))
        self.assertIsNotNone(self.read())
        self.assertNoRows(today=DEC[22])


class TestSyncs(RuleCase):
    """Only the single latest synced_at is read, never an older sync;
    anything but one whole, intact sync there reads no rows."""

    def assertRefused(self, *owners: str) -> None:
        for owner in owners or (OWNER, ABSENT):
            self.assertNoRows(owner)
        self.assertNotEqual(mirror.synced(self.client, self.database).problems(), [])

    def test_latest_wins(self):
        self.sync(owner_file({OWNER: with_growth(OWNER, 50, 25)}))
        self.sync(owner_file({OWNER: with_growth(OWNER, 40, 25)}))
        self.assertEqual(self.read().data["elastic_cpu"]["growth_pct"], 40)

    def test_empty_mirror(self):
        self.db.command("TRUNCATE TABLE cost_config")
        self.assertRefused()
        self.assertEqual(
            mirror.synced(self.client, self.database).problems(), ["there is no sync"]
        )

    def test_newer_incomplete_sync(self):
        for og, rlb in ((OG, None), (None, MAP)):
            with self.subTest(og=og is not None):
                self.sync(og, rlb)
                self.assertRefused()
                self.sync()
                self.assertIsNotNone(self.read())

    def test_duplicate_files(self):
        # Two syncs within one millisecond share a synced_at: two rows a file.
        t = self.next_sync()
        self.sync(synced_at=t)
        self.sync(synced_at=t + dt.timedelta(microseconds=400))
        self.assertRefused()
        # Then one file twice, in two inserts.
        t = self.next_sync()
        self.sync(synced_at=t)
        self.sync(rlb=None, synced_at=t)
        self.assertRefused()

    def test_two_commits(self):
        t = self.next_sync()
        self.sync(rlb=None, synced_at=t)
        self.sync(og=None, git_sha=OTHER_SHA, synced_at=t)
        self.assertRefused()

    def test_sha256_mismatch(self):
        for name in (mirror.OWNER_GROWTH, mirror.RUNNER_LABEL_BUCKETS):
            with self.subTest(name):
                t = self.next_sync()
                sync = mirror.Sync(self.database, GIT_SHA, None, self.files(OG, MAP))
                rows = sync.rows(t)
                for row in rows:
                    if row[mirror.COLUMNS.index("file")] == name:
                        row[mirror.COLUMNS.index("sha256")] = hashlib.sha256(
                            b""
                        ).hexdigest()
                self.client.insert(
                    self.database,
                    mirror.TABLE,
                    mirror.COLUMNS,
                    rows,
                    mirror.INSERT_SETTINGS,
                )
                self.assertRefused()
                self.sync()
                self.assertIsNotNone(self.read())

    def test_older_invalid_sync(self):
        self.sync(OG[:-3])
        self.assertRefused()
        self.sync()
        self.assertRead(self.read(), OWNER_CPU, OWNER_GPU)


# A defect in a synced file: (file, the owner or label whose entry to edit,
# or None for anywhere, the text there, what replaces it).
OG_NAME, MAP_NAME = mirror.OWNER_GROWTH, mirror.RUNNER_LABEL_BUCKETS
GROWTH = '"elastic_cpu": 25,'
FIXED_GROWTH = '"fixed": null}'
BASE_CPU = '"elastic_cpu": 2.4000'  # fixture-owner's, occupancy
SHARER_BASE = '"elastic_cpu": 0.8000'  # fixture-sharer's, occupancy
VERSION = '{\n  "version": 1,'
MAP_VERSION = '{\n  "version": 2,'
PREFIXES = '"scale_config": ["lf-", "lf-c-", "mt-"]'
LABELS_START = '"labels": {\n'
LABEL = (
    '    "{}": {{"bucket": "elastic_cpu", "source": "osdc", "reason": "fixture"}},\n'
)
GUARDS = {
    # The queried owner's growths: JSON numbers, whole, 0..300; all three keys.
    'growth "abc"': (OG_NAME, OWNER, GROWTH, '"elastic_cpu": "abc",'),
    'growth "25" (a string)': (OG_NAME, OWNER, GROWTH, '"elastic_cpu": "25",'),
    "growth true": (OG_NAME, OWNER, GROWTH, '"elastic_cpu": true,'),
    "growth 301": (OG_NAME, OWNER, GROWTH, '"elastic_cpu": 301,'),
    "growth 999": (OG_NAME, OWNER, GROWTH, '"elastic_cpu": 999,'),
    "growth -5": (OG_NAME, OWNER, GROWTH, '"elastic_cpu": -5,'),
    "growth 25.0": (OG_NAME, OWNER, GROWTH, '"elastic_cpu": 25.0,'),
    "growth 25.5": (OG_NAME, OWNER, GROWTH, '"elastic_cpu": 25.5,'),
    "growth key missing": (OG_NAME, OWNER, '"elastic_gpu": 25, ', ""),
    "growth key extra": (OG_NAME, OWNER, FIXED_GROWTH, '"fixed": null, "tpu": 25}'),
    # Its baselines: JSON numbers, finite, >= 0, present for a growth.
    'baseline "2.4000" (a string)': (
        OG_NAME,
        OWNER,
        BASE_CPU,
        '"elastic_cpu": "2.4000"',
    ),
    "baseline -2.4": (OG_NAME, OWNER, BASE_CPU, '"elastic_cpu": -2.4000'),
    "baseline 1e999 (infinite)": (OG_NAME, OWNER, BASE_CPU, '"elastic_cpu": 1e999'),
    "baseline null": (OG_NAME, OWNER, BASE_CPU, '"elastic_cpu": null'),
    "baseline missing": (OG_NAME, OWNER, BASE_CPU + ", ", ""),
    "test_ratio baseline -3.2 (not the attribution used)": (
        OG_NAME,
        OWNER,
        '"elastic_cpu": 3.2000',
        '"elastic_cpu": -3.2000',
    ),
    # Another owner's entry: the queried owner's is valid.
    "another owner's growth 999": (OG_NAME, SHARER, GROWTH, '"elastic_cpu": 999,'),
    "another owner's growth 25.0": (OG_NAME, SHARER, GROWTH, '"elastic_cpu": 25.0,'),
    'another owner\'s growth "25"': (OG_NAME, SHARER, GROWTH, '"elastic_cpu": "25",'),
    'another owner\'s growth "abc"': (OG_NAME, SHARER, GROWTH, '"elastic_cpu": "abc",'),
    "another owner's fixed growth true": (
        OG_NAME,
        SHARER,
        FIXED_GROWTH,
        '"fixed": true}',
    ),
    "another owner's baseline null": (
        OG_NAME,
        SHARER,
        SHARER_BASE,
        '"elastic_cpu": null',
    ),
    'another owner\'s baseline "0.8"': (
        OG_NAME,
        SHARER,
        SHARER_BASE,
        '"elastic_cpu": "0.8"',
    ),
    "another owner's baseline -0.8": (
        OG_NAME,
        SHARER,
        SHARER_BASE,
        '"elastic_cpu": -0.8',
    ),
    # Owner names: unique, not empty, no outer spaces.
    'owner "fixture-owner " (an outer space)': (
        OG_NAME,
        None,
        f'"{OWNER}": {{',
        f'"{OWNER} ": {{',
    ),
    'owner ""': (OG_NAME, None, f'"{SHARER}": {{', '"": {'),
    "owner twice": (OG_NAME, None, f'"{IDLE}": {{', f'"{SHARER}": {{'),
    # The file: version, repo, attribution, JSON.
    'version "1"': (OG_NAME, None, VERSION, '{\n  "version": "1",'),
    "version 1.0": (OG_NAME, None, VERSION, '{\n  "version": 1.0,'),
    "version 2": (OG_NAME, None, VERSION, '{\n  "version": 2,'),
    "version 4294967297 (2**32 + 1)": (
        OG_NAME,
        None,
        VERSION,
        '{\n  "version": 4294967297,',
    ),
    "another repo": (OG_NAME, None, f'"repo": "{REPO}"', f'"repo": "{OTHER_REPO}"'),
    "attribution unknown": (OG_NAME, None, '"occupancy"}', '"fixture-attribution"}'),
    "attribution missing": (OG_NAME, None, '{"attribution": "occupancy"}', "{}"),
    "not JSON": (OG_NAME, None, "\n  }\n}\n", "\n  }\n"),
    # The map's entries: known buckets and sources, one runner label each, unique.
    'bucket "spot"': (MAP_NAME, FIXED_MAC, '"bucket": "fixed"', '"bucket": "spot"'),
    'source "bogus"': (MAP_NAME, FIXED_MAC, '"source": "default"', '"source": "bogus"'),
    'label ""': (MAP_NAME, None, LABELS_START, LABELS_START + LABEL.format("")),
    'label "self-hosted"': (
        MAP_NAME,
        None,
        LABELS_START,
        LABELS_START + LABEL.format(SELF),
    ),
    "label with a comma": (
        MAP_NAME,
        None,
        LABELS_START,
        LABELS_START + LABEL.format(f"{GPU_OSDC},{SELF}"),
    ),
    "label twice": (MAP_NAME, None, f'"{FIXED_MAC}": {{', f'"{CPU_OSDC}": {{'),
    "no labels": (
        MAP_NAME,
        None,
        MAP.decode()[MAP.decode().index(LABELS_START) :],
        '"labels": {}\n}\n',
    ),
    # Its scale-config prefixes: an array of non-empty strings.
    'prefix ""': (MAP_NAME, None, PREFIXES, '"scale_config": ["", "lf-", "mt-"]'),
    "prefix 1 (a number)": (
        MAP_NAME,
        None,
        PREFIXES,
        '"scale_config": [1, "lf-", "mt-"]',
    ),
    "prefixes a string": (MAP_NAME, None, PREFIXES, '"scale_config": "lf-"'),
    "prefixes null": (MAP_NAME, None, PREFIXES, '"scale_config": null'),
    # Its version and JSON.
    "map version 3": (MAP_NAME, None, MAP_VERSION, '{\n  "version": 3,'),
    'map version "2"': (MAP_NAME, None, MAP_VERSION, '{\n  "version": "2",'),
    "map version 2.0": (MAP_NAME, None, MAP_VERSION, '{\n  "version": 2.0,'),
    "map not JSON": (MAP_NAME, None, "\n  }\n}\n", "\n  }\n"),
}
# Refused by the rule, but not by buckets check, which reads 2.0 as 2 (as
# capacity.ts does): no rows keeps the alerts' state.
CHECK_ACCEPTS = {"map version 2.0"}


def edited(raw: bytes, within: Optional[str], old: str, new: str) -> bytes:
    """raw with old, which occurs once (in within's entry, if given),
    replaced by new."""
    text = raw.decode()
    start, end = 0, len(text)
    if within is not None:
        start = text.index(f'\n    "{within}": {{')
        end = text.index("\n", start + 1)
        if text[start:end].endswith("{"):  # an owner's block, not a label's line
            end = text.index("\n    }", start + 1)
    part = text[start:end]
    assert part.count(old) == 1, (within, old)
    return (text[:start] + part.replace(old, new) + text[end:]).encode()


class TestGuards(RuleCase):
    """Every invalid latest sync reads no rows from A and D, for
    the owner and for one the sync lacks (both or none). Each case follows a
    valid sync of the same files but for its one defect, which reads two rows,
    so the case is known to isolate it, and the newer sync never falls back."""

    def test_invalid(self):
        for name, (file, within, old, new) in GUARDS.items():
            with self.subTest(name):
                base = OG if file == OG_NAME else MAP
                raw = edited(base, within, old, new)
                self.assertNotEqual(raw, base)
                check = config.problems if file == OG_NAME else buckets.problems
                self.assertEqual(check(raw) == [], name in CHECK_ACCEPTS, check(raw))
                self.sync()
                self.assertRead(self.read(), OWNER_CPU, OWNER_GPU)
                self.assertZeros(self.read(ABSENT), "owner not in the sync")
                self.sync(*((raw, MAP) if file == OG_NAME else (OG, raw)))
                self.assertNoRows()
                self.assertNoRows(ABSENT)

    def test_no_owners(self):
        self.sync(config.render(OwnerGrowth("occupancy", {})).encode())
        self.assertNoRows()
        self.assertNoRows(ABSENT)

    def test_valid(self):
        """Valid changes: the numbers they make, or the same ones."""
        cases = {
            "growth 300": (
                owner_file({OWNER: with_growth(OWNER, 300, 25)}),
                MAP,
                alerted(300, 2.4, 3.24, CPU_FLOOR),
            ),
            "another owner's growths null": (
                owner_file({SHARER: with_growth(SHARER, None, None)}),
                MAP,
                OWNER_CPU,
            ),
            "another owner's note": (
                owner_file(
                    {SHARER: dataclasses.replace(OWNERS[SHARER], note="edited")}
                ),
                MAP,
                OWNER_CPU,
            ),
            "a label's reason": (
                OG,
                edited(MAP, FIXED_MAC, '"fixture"', '"edited"'),
                OWNER_CPU,
            ),
            "an extra label": (
                OG,
                map_file({**LABELS, "fixture-extra": ("fixed", "default")}),
                OWNER_CPU,
            ),
        }
        for name, (og, rlb, cpu) in cases.items():
            with self.subTest(name):
                self.sync(og, rlb)
                self.assertRead(self.read(), cpu, OWNER_GPU)


class TestContract(RuleCase):
    """Grafana reads the one Float64 column as each row's value and the
    String columns as its labels (D's detail and data feed annotations)."""

    def columns(self, owner: str, detail: bool) -> Tuple[List[Any], int]:
        """The query's (name, type) columns, as the server describes its
        result (with or without rows), and how many rows it has."""
        sql = rewrite(rules.rule_sql(owner, detail=detail), self.database, TODAY)
        raw = self.db.raw_query(sql, fmt="JSONCompactEachRowWithNamesAndTypes")
        names, types, *rows = [json.loads(x) for x in raw.decode().splitlines()]
        return list(zip(names, types)), len(rows)

    def test_column_types(self):
        a = [("owner", "String"), ("bucket", "String"), ("growth_used", "Float64")]
        d = a + [("detail", "String"), ("data", "String")]
        for owner, n in ((OWNER, 2), (ABSENT, 2), (OWNER, 0)):
            with self.subTest(owner=owner, rows=n):
                if n == 0:
                    self.db.command("TRUNCATE TABLE cost_config")
                self.assertEqual(self.columns(owner, False), (a, n))
                self.assertEqual(self.columns(owner, True), (d, n))


if __name__ == "__main__":
    main()
