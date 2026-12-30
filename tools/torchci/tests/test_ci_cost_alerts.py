"""ci_cost alerts: the growth alert rules rendered, planned and written
against a fake ClickHouse and a fake Grafana, offline.

FakeClickHouse stands in for fortesting.cost_config: it answers alerts' read
of the latest sync as SYNCED_SQL would (hashing json in Python as
SHA256(json) does in ClickHouse), and each rule's queries with a growth used
set per owner and bucket. The fake Grafana keeps rule groups as its provisioning API does
(Grafana 13.4): a PUT replaces the group by rule UID (rules missing from the
body are deleted, unchanged ones aren't rewritten), takes isPaused as sent
(missing is false), fails on a receiver that doesn't exist, and a GET
returns what was stored with the server's fields and defaults filled in (ids,
keep_firing_for, the models' intervalMs and maxDataPoints, durations as
Prometheus prints them: 24h reads back as 1d). Provenance (api) comes only
with the single-rule GET, left out when empty; the group GET never has it.
The checkout is a temporary git repository with ci_cost/'s two files
committed.
"""

import contextlib
import copy
import dataclasses
import datetime as dt
import hashlib
import io
import json
import re
import subprocess
import tempfile
import urllib.error
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from unittest import main, mock, TestCase

from torchci.ci_cost import alerts, config, grafana, mirror, rules, settings
from torchci.ci_cost.cli import main as cli
from torchci.ci_cost.config import OwnerEntry, OwnerGrowth


# The real checkout's map, read before any test points settings elsewhere.
MAP = settings.RUNNER_LABEL_BUCKETS.read_bytes()
MAP_SHA = hashlib.sha256(MAP).hexdigest()
NOW = dt.datetime(2026, 12, 30, 20, 0, tzinfo=dt.timezone.utc)
KEY = (settings.ALERT_FOLDER_UID, settings.ALERT_GROUP)
SERVER_FIELDS = ("id", "orgID", "folderUID", "ruleGroup", "updated", "provenance")
GIT_SHA = "a" * 40


def entry(cpu: Optional[int] = 25, gpu: Optional[int] = 25, **kw: Any) -> OwnerEntry:
    values: Dict[str, Any] = dict(
        window=("2026-11-10", "2026-11-23"),
        days=14,
        excluded_days=[],
        main_pushes=765,
        runner_label_buckets=MAP_SHA,
        growth_pct={"elastic_cpu": cpu, "elastic_gpu": gpu, "fixed": None},
        baseline={
            "occupancy": {"elastic_cpu": 1.5, "elastic_gpu": 0.25, "fixed": 0.0},
            "test_ratio": {"elastic_cpu": 1.25, "elastic_gpu": 0.5, "fixed": 0.125},
        },
        note="",
    )
    values.update(kw)
    return OwnerEntry(**values)


def owners_file(entries: Dict[str, OwnerEntry], attribution: str = "test_ratio") -> str:
    return config.render(OwnerGrowth(attribution, entries))


THREE = {o: entry() for o in ("dataloader", "inductor", "optimizer")}
OWNERS = owners_file(THREE)


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def stats(bucket: str, used: Optional[float]) -> Dict[str, Any]:
    """A bucket in the detail query's data, for entry()'s test_ratio baseline
    at 25% (the floor applies): None for not alerted."""
    base = entry().baseline["test_ratio"][bucket]
    if used is None:
        return {
            **dict.fromkeys(alerts.STATS),
            **dict(baseline=base, current=base, growth_used=0.0),
        }
    allowance = max(0.25 * base, settings.ALERT_FLOORS[bucket])
    return dict(
        growth_pct=25,
        baseline=base,
        allowance=allowance,
        floor=0.25 * base < settings.ALERT_FLOORS[bucket],
        open_above=base + allowance,
        close_below=base + 0.8 * allowance,
        current=round(base + used * allowance, 4),
        growth_used=round(used, 4),
    )


# Each bucket's growth used, None for not alerted (0); None for no rows.
Used = Optional[Tuple[Optional[float], Optional[float]]]


def rule_rows(owner: str, used: Used, detail: bool) -> List[Dict[str, Any]]:
    """What an owner's rule query (A), or detail query (D), returns."""
    if used is None:
        return []
    data = json.dumps(
        {
            "v": 1,
            "owner": owner,
            "attribution": "test_ratio",
            "window": ["2026-12-25", "2026-12-29"],
            "baseline_window": ["2026-11-10", "2026-11-23"],
            "sync": {"synced_at": "2026-12-30T12:00:01.000Z", "git_sha": GIT_SHA},
            **{b: stats(b, v) for b, v in zip(settings.ELASTIC, used)},
        }
    )
    rows = []
    for b, v in zip(settings.ELASTIC, used):
        row: Dict[str, Any] = {"owner": owner, "bucket": b, "growth_used": v or 0.0}
        if detail:
            row.update(detail=f"{b} in words", data=data)
        rows.append(row)
    return rows


class FakeClickHouse:
    """fortesting.cost_config in memory; each rule's queries answer their
    owner's growth used per bucket ((0.5, 0.25) unless set in used), the
    detail query with words and data to match; answers replaces an owner's
    rows from one query, by (owner, "A" or "D")."""

    def __init__(self) -> None:
        self.rows: List[Dict[str, Any]] = []
        self.used: Dict[str, Used] = {}
        self.answers: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        self.fail: Set[str] = set()
        self.queries: List[Tuple[str, str]] = []
        self._at = dt.datetime(2026, 12, 30, 12, 0, tzinfo=dt.timezone.utc)

    def sync(
        self,
        owners: str = OWNERS,
        buckets: bytes = MAP,
        git_sha: str = GIT_SHA,
        tamper: Optional[Callable[[List[Dict[str, Any]]], None]] = None,
    ) -> None:
        """A sync, a second after the last one."""
        self._at += dt.timedelta(seconds=1)
        rows = [
            dict(
                synced_at=self._at,
                git_sha=git_sha,
                pull_request=None,
                file=name,
                sha256=sha(raw),
                json=raw.decode(),
            )
            for name, raw in (
                (mirror.OWNER_GROWTH, owners.encode()),
                (mirror.RUNNER_LABEL_BUCKETS, buckets),
            )
        ]
        if tamper:
            tamper(rows)
        self.rows += rows

    def query(self, sql: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        name = sql.split("\n", 1)[0].split(":", 1)[1]
        self.queries.append((name, sql))
        if name in self.fail:
            raise ValueError(f"{name} failed")
        return getattr(self, "_" + name)(sql, params)

    def insert(self, *args: Any) -> None:
        raise AssertionError("the alerts commands never insert")

    def _synced(self, sql: str, p: Dict[str, Any]) -> List[Dict[str, Any]]:
        assert f"FROM {settings.ALERT_DATABASE}.cost_config" in sql, sql
        assert "SETTINGS" not in sql
        if not self.rows:
            return []
        top = max(r["synced_at"] for r in self.rows)
        return [
            {
                "synced_text": mirror.stamp(r["synced_at"]),
                "git_sha": r["git_sha"],
                "pull_request": r["pull_request"],
                "file": r["file"],
                "sha256": r["sha256"],
                "json_sha256": sha(r["json"].encode()),
                "json": r["json"],
            }
            for r in sorted(self.rows, key=lambda r: r["file"])
            if r["synced_at"] == top
        ]

    def _growth_rule(self, sql: str, p: Dict[str, Any]) -> List[Dict[str, Any]]:
        who = re.search(r"^  '((?:[^'\\]|\\.)*)' AS who,$", sql, re.M)
        assert who, "no owner in the rule's SQL"
        owner = re.sub(r"\\(.)", r"\1", who.group(1))
        final = sql[sql.rindex("\nSELECT ") :].split("\n")[1]
        ref = {f"SELECT {rules.COLUMNS}": "A", f"SELECT {rules.DETAIL_COLUMNS}": "D"}[
            final
        ]
        if (owner, ref) in self.answers:
            return copy.deepcopy(self.answers[(owner, ref)])
        return rule_rows(owner, self.used.get(owner, (0.5, 0.25)), ref == "D")


_PROM = (("y", 365 * 86400), ("w", 7 * 86400), ("d", 86400), ("h", 3600), ("m", 60))


def prom(text: Optional[str]) -> str:
    """A duration as Prometheus' model.Duration prints it (24h is 1d)."""
    left = int(rules.seconds(text))
    out = ""
    for unit, n in _PROM:
        if left >= n:
            out += f"{left // n}{unit}"
            left %= n
    return out + (f"{left}s" if left or not out else "")


class FakeGrafana:
    """Rule groups as the provisioning API keeps them (see the module doc)."""

    def __init__(self) -> None:
        self.groups: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self.receivers = {"growth-canary-george", "[PROD] AWS webhook alerting system"}
        self.calls: List[Tuple[str, str, str]] = []
        self.sent: List[Dict[str, Any]] = []
        # (uid, created|updated|deleted) for each rule a PUT rewrote.
        self.written: List[Tuple[str, str]] = []
        # Changes the stored group after a PUT (a read-back that differs).
        self.tamper: Optional[Callable[[Dict[str, Any]], None]] = None
        # Edits the single-rule GET's answer only: reads that disagree.
        self.skew: Optional[Callable[[Dict[str, Any]], None]] = None
        self._ids = 100
        self._ticks = 0

    def get_group(self, folder_uid: str, group: str) -> Optional[Dict[str, Any]]:
        self.calls.append(("GET", folder_uid, group))
        out = copy.deepcopy(self.groups.get((folder_uid, group)))
        for r in (out or {}).get("rules") or []:
            if isinstance(r, dict):
                r.pop("provenance", None)
        return out

    def get_rule(self, uid: str) -> Optional[Dict[str, Any]]:
        self.calls.append(("GET", "alert-rules", uid))
        for g in self.groups.values():
            for r in g.get("rules") or []:
                if isinstance(r, dict) and r.get("uid") == uid:
                    out = copy.deepcopy(r)
                    if not out.get("provenance"):  # omitempty
                        out.pop("provenance", None)
                    if self.skew:
                        self.skew(out)
                    return out
        return None

    def put_group(self, folder_uid: str, group: str, body: Dict[str, Any]) -> None:
        self.calls.append(("PUT", folder_uid, group))
        body = json.loads(json.dumps(body))  # what goes over the wire
        self.sent.append(body)
        for r in body["rules"]:
            receiver = (r.get("notification_settings") or {}).get("receiver")
            if receiver is not None and receiver not in self.receivers:
                raise grafana.GrafanaError(
                    f"PUT: HTTP 400: receiver {receiver} does not exist", 400
                )
        old = {
            r["uid"]: r
            for r in (self.groups.get((folder_uid, group)) or {}).get("rules", [])
        }
        stored = [
            self._store(r, folder_uid, group, old.get(r["uid"])) for r in body["rules"]
        ]
        sent = {r["uid"] for r in body["rules"]}
        self.written += [(u, "deleted") for u in old if u not in sent]
        self.groups[(folder_uid, group)] = {
            "title": group,
            "folderUid": folder_uid,
            "interval": body["interval"],
            "rules": stored,
        }
        if self.tamper:
            self.tamper(self.groups[(folder_uid, group)])

    def _store(
        self,
        r: Dict[str, Any],
        folder_uid: str,
        group: str,
        old: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        out = {k: v for k, v in r.items() if k not in SERVER_FIELDS}
        out["isPaused"] = bool(r.get("isPaused", False))
        out["for"] = prom(r.get("for"))
        out["keep_firing_for"] = prom(r.get("keep_firing_for"))
        ns = r.get("notification_settings")
        out["notification_settings"] = (
            None
            if ns is None
            else {
                k: prom(v)
                if k in ("group_wait", "group_interval", "repeat_interval")
                else v
                for k, v in ns.items()
            }
        )
        for q in out["data"]:
            q["model"] = {
                "intervalMs": 1000,
                "maxDataPoints": 43200,
                **q["model"],
                "refId": q["refId"],
            }
        out["record"] = None
        same = (
            old is not None
            and {k: v for k, v in old.items() if k not in SERVER_FIELDS} == out
        )
        if old is None:
            self._ids += 1
        self._ticks += 1
        out.update(
            id=old["id"] if old else self._ids,
            orgID=1,
            folderUID=folder_uid,
            ruleGroup=group,
            provenance="api",
            updated=old["updated"]
            if same and old
            else f"2026-12-30T20:00:{self._ticks:02d}Z",
        )
        if not same:
            self.written.append((r["uid"], "created" if old is None else "updated"))
        return out

    def delete_group(self, folder_uid: str, group: str) -> None:
        self.calls.append(("DELETE", folder_uid, group))
        if (folder_uid, group) not in self.groups:
            raise grafana.GrafanaError("DELETE: HTTP 404", 404)
        del self.groups[(folder_uid, group)]


class Run(TestCase):
    """The CLI against the fakes, in a temporary checkout whose committed
    files are the synced ones: dataloader, inductor and optimizer alerted."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "repo"
        (self.repo / "ci_cost").mkdir(parents=True)
        self.owners = self.repo / "ci_cost" / "owner-growth.json"
        self.map = self.repo / "ci_cost" / "runner-label-buckets.json"
        self.owners.write_text(OWNERS)
        self.map.write_bytes(MAP)
        git(self.repo, "init", "-q")
        self.commit()
        for name, value in (
            ("REPO_ROOT", self.repo),
            ("OWNER_GROWTH", self.owners),
            ("RUNNER_LABEL_BUCKETS", self.map),
        ):
            patcher = mock.patch.object(settings, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.ch = FakeClickHouse()
        self.ch.sync()
        self.gr = FakeGrafana()

    def commit(self) -> str:
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "--no-verify", "--allow-empty", "-m", "c")
        return git(self.repo, "rev-parse", "HEAD")

    def run_cli(self, *args: str) -> Tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                code = cli(
                    list(args), client=self.ch, now=NOW, out=out, grafana_api=self.gr
                )
            except SystemExit as e:  # argparse rejected the arguments
                code = int(e.code or 0)
        return code, out.getvalue(), err.getvalue()

    def ok(self, *args: str) -> str:
        code, text, err = self.run_cli(*args)
        self.assertEqual(code, 0, err)
        return text

    def refused(self, *args: str, want: str) -> str:
        code, _, err = self.run_cli(*args)
        self.assertEqual(code, 1, err)
        self.assertIn(want, err)
        self.assertTrue(err.startswith("error: "), err)
        return err

    def digest(self, text: str) -> str:
        found = re.search(r"--expect-plan ([0-9a-f]{16})$", text, re.M)
        assert found, text
        return found.group(1)

    def execute(self, command: str, *args: str) -> str:
        """The dry run, then exactly its plan."""
        digest = self.digest(self.ok("alerts", command, *args))
        return self.ok("alerts", command, *args, "--execute", "--expect-plan", digest)

    def apply(self, *args: str) -> str:
        return self.execute("apply", *args)

    def live(self) -> Dict[str, Dict[str, Any]]:
        return {r["uid"]: r for r in self.gr.groups[KEY]["rules"]}

    def writes(self) -> List[Tuple[str, str, str]]:
        return [c for c in self.gr.calls if c[0] != "GET"]

    def change(self, text: str, owner: str) -> List[str]:
        """The owner's row in the change table."""
        rows = [
            line.split("  ")
            for line in text.splitlines()
            if line.startswith(owner + " ") and f" {rules.uid(owner)} " in line
        ]
        self.assertEqual(len(rows), 1, text)
        return [c.strip() for c in rows[0] if c.strip()]

    def numbers(self, text: str, owner: str) -> List[List[str]]:
        """The owner's rows in the numbers table: one per bucket."""
        return [
            re.split(r"\s{2,}", line.strip())
            for line in text.splitlines()
            if line.startswith(owner + " ") and rules.uid(owner) not in line
        ]

    def stale(self, uid: str, change: Callable[[Dict[str, Any]], None]) -> None:
        """Edit a live rule in place, as if an older version had written it."""
        change(self.live()[uid])

    def resync(self, entries: Dict[str, OwnerEntry], **kw: Any) -> None:
        """A sync of other owners, committed too (no lag)."""
        text = owners_file(entries, **kw)
        self.owners.write_text(text)
        self.commit()
        self.ch.sync(text)


# ----------------------------------------------------------------- rules


class TestRules(TestCase):
    def test_payload_shape_and_determinism(self):
        r = rules.rule("optimizer")
        self.assertEqual(
            json.dumps(r, sort_keys=True),
            json.dumps(rules.rule("optimizer"), sort_keys=True),
        )
        self.assertEqual(r["uid"], "growth-optimizer")
        self.assertEqual(
            r["title"], "Growth: optimizer push:main h/commit above baseline"
        )
        self.assertEqual(r["condition"], "C")
        self.assertEqual([q["refId"] for q in r["data"]], ["A", "B", "C", "D"])
        query, value, condition, detail = r["data"]
        self.assertEqual(
            {k: v for k, v in query["model"].items() if k != "rawSql"},
            {
                "datasource": {
                    "type": "grafana-clickhouse-datasource",
                    "uid": "ceczcsck1b20wb",
                },
                "editorType": "sql",
                "format": 1,
                "intervalMs": 1000,
                "maxDataPoints": 43200,
                "queryType": "table",
                "refId": "A",
            },
        )
        self.assertEqual(
            (query["refId"], query["datasourceUid"], query["relativeTimeRange"]),
            ("A", "ceczcsck1b20wb", {"from": 600, "to": 0}),
        )
        self.assertEqual(query["model"]["rawSql"], rules.rule_sql("optimizer"))
        # D: A's shape, with the detail query.
        self.assertEqual(
            detail,
            {
                **query,
                "refId": "D",
                "model": {
                    **query["model"],
                    "refId": "D",
                    "rawSql": rules.rule_sql("optimizer", detail=True),
                },
            },
        )
        self.assertEqual(
            (
                value["model"]["type"],
                value["model"]["expression"],
                value["model"]["reducer"],
            ),
            ("reduce", "A", "last"),
        )
        self.assertEqual(condition["model"]["type"], "threshold")
        self.assertEqual(condition["model"]["expression"], "B")
        self.assertEqual(
            condition["model"]["conditions"],
            [
                {
                    "evaluator": {"params": [1], "type": "gt"},
                    "unloadEvaluator": {"params": [0.8], "type": "lt"},
                }
            ],
        )
        self.assertEqual(
            (r["noDataState"], r["execErrState"], r["for"]),
            ("KeepLast", "KeepLast", "0s"),
        )
        self.assertEqual(
            r["labels"], {"owner": "optimizer", "family": "ci-growth", "type": "test"}
        )
        self.assertEqual(
            r["notification_settings"],
            {
                "receiver": "growth-canary-george",
                # One notification per owner, with each firing (or just
                # resolved) bucket.
                "group_by": ["grafana_folder", "alertname"],
                "repeat_interval": "24h",
            },
        )
        self.assertIs(r["isPaused"], False)
        self.assertIs(rules.rule("optimizer", paused=True)["isPaused"], True)
        a = r["annotations"]
        self.assertEqual(
            list(a),
            [
                "Team",
                "Priority",
                "summary",
                "description",
                "runbook_url",
                "ci_cost_data",
            ],
        )
        self.assertEqual((a["Team"], a["Priority"]), ("pytorch-dev-infra", "P3"))
        self.assertTrue(
            a["summary"].startswith(
                "{{ $labels.owner }} {{ if eq $labels.bucket `elastic_cpu` }}elastic CPU"
            ),
            a["summary"],
        )
        for part in (
            ": growth used {{ humanizePercentage $values.B.Value }}; ",
            "{{ with $values.D }}{{ if eq (printf `%.4f` .Value)"
            " (printf `%.4f` $values.B.Value) }}{{ .Labels.detail }}"
            "{{ else }}details changed during evaluation{{ end }}"
            "{{ else }}details unavailable{{ end }}",
        ):
            self.assertIn(part, a["summary"])
        for part in (
            "opening above 100% and closing below 80% on its own",
            "one alert per owner and elastic bucket",
            "python3 -m torchci.ci_cost show {{ $labels.owner }}",
            "fortesting.cost_config",
        ):
            self.assertIn(part, a["description"])
        self.assertEqual(a["runbook_url"], f"{settings.HUD_GROWTH_URL}?owner=optimizer")
        self.assertEqual(
            a["ci_cost_data"], "{{ with $values.D }}{{ .Labels.data }}{{ end }}"
        )
        # Every block closed (Go templates; else if opens none).
        for text in a.values():
            self.assertEqual(text.count("{{"), text.count("}}"))
            self.assertEqual(
                text.count("{{ end }}"),
                text.count("{{ if ") + text.count("{{ with "),
            )

    def test_group_is_sorted_by_uid(self):
        g = rules.group([rules.rule("optimizer"), rules.rule("autograd")], 3600)
        self.assertEqual(
            [r["uid"] for r in g["rules"]], ["growth-autograd", "growth-optimizer"]
        )
        self.assertEqual(
            {k: v for k, v in g.items() if k != "rules"},
            {"title": "growth", "folderUid": "ftpx6r", "interval": 3600},
        )

    def test_sql(self):
        sql = rules.rule_sql("it's")
        self.assertTrue(sql.startswith("-- ci_cost:growth_rule\n"))
        self.assertIn("\n  'it\\'s' AS who,\n", sql)
        self.assertIn("  0.5 AS cpu_floor,\n  0.25 AS gpu_floor,", sql)
        self.assertEqual(
            set(re.findall(r"\b(?:FROM|JOIN)\s+([a-z_]+\.[a-z_]+)", sql)),
            {"fortesting.cost_config", "ci.test_cost", "ci.owners", "default.push"},
        )
        # The single latest synced_at, read once.
        self.assertEqual(sql.count("FROM fortesting.cost_config"), 2)
        self.assertIn(
            "WHERE synced_at = (SELECT max(synced_at) FROM fortesting.cost_config)) AS synced",
            sql,
        )
        # The guards sit on the final output, and nothing is left unfilled.
        self.assertIn(
            "\nWHERE config_ok AND (NOT present OR entry_ok) AND (NOT alerted OR data_ok)"
            "\nORDER BY bucket\nSETTINGS enable_analyzer = 1,",
            sql,
        )
        # Two rows, one per elastic bucket: 0 where growth is null.
        self.assertIn(
            "\nSELECT who AS owner, bucket, growth_used\nFROM (\n", sql[-6000:]
        )
        self.assertIn(
            "arrayJoin([\n          ('elastic_cpu', cpu_growth, b.elastic_cpu,"
            " cpu_floor, ifNull(hp.cpu, nan)),\n          ('elastic_gpu', gpu_growth,"
            " b.elastic_gpu, gpu_floor, ifNull(hp.gpu, nan))]) AS k",
            sql,
        )
        self.assertIn(
            "toFloat64(ifNull(if(isNull(g), 0, (cur - base) / allowance), 0))"
            " AS growth_used",
            sql,
        )
        self.assertIn("greatest(g / 100 * base, fl)) AS allowance", sql)
        self.assertIn("base + 1 * allowance AS open_above", sql)
        self.assertIn("base + 0.8 * allowance AS close_below", sql)
        self.assertNotIn("rise_ratio", sql)
        for guard in (
            "lower(hex(SHA256(json))) = sha256",
            "uniqExact(git_sha)",
            "og.version = 1 AND rlb.version = 2",
            "attr IN ('occupancy', 'test_ratio')",
            "length(entries) > 0 AND",
            "length(m) > 0 AND",
            "mapContains(growth, 'elastic_cpu') AND mapContains(growth, 'elastic_gpu')",
            "isNull(cpu_growth) OR isNotNull(b.elastic_cpu)",
            "mapContains(m, key)",
        ):
            self.assertIn(guard, sql)
        for text in (sql, rules.rule_sql("it's", detail=True)):
            self.assertNotRegex(re.sub(r"'(?:[^'\\]|\\.)*'", "", text), r"[{}]")
        self.assertEqual(rules.rule_sql("it's"), sql)

    def test_detail_query_is_the_rule_query_but_for_its_final_select(self):
        for owner in ("inductor", "it's"):
            a, d = rules.rule_sql(owner), rules.rule_sql(owner, detail=True)
            final = a.rindex("\nSELECT ")
            self.assertEqual(a.index(f"\nSELECT {rules.COLUMNS}\nFROM"), final)
            # Every WITH entry, subquery and guard the same: only the columns differ.
            self.assertEqual(d[:final], a[:final])
            self.assertEqual(
                d,
                a[:final]
                + f"\nSELECT {rules.DETAIL_COLUMNS}\n"
                + a[final:].split("\n", 2)[2],
            )
        self.assertEqual(rules.DETAIL_COLUMNS, rules.COLUMNS + ", detail, data")
        d = rules.rule_sql("inductor", detail=True)
        # detail: words without what alerting-infra strips; data: JSON.
        words = d[d.index("    -- In words") : d.index(" AS detail\n")]
        self.assertFalse(
            set("".join(re.findall(r"'((?:[^'\\]|\\.)*)'", words))) & rules.STRIPPED
        )
        self.assertIn("toJSONString(CAST((1, who, attr,", d)
        self.assertIn(
            "anyIf(stats, bucket = 'elastic_cpu') OVER (), anyIf(stats, bucket ="
            " 'elastic_gpu') OVER ()",
            d,
        )
        self.assertEqual(d.count(rules.STATS_TYPE), 3)
        for k in alerts.STATS:
            self.assertIn(f" {k} ", rules.STATS_TYPE.replace("(", " "))

    def test_sql_refuses_what_check_refuses(self):
        """Config that config.parse or buckets.schema_problems refuses, in
        what the rules read, gives no rows: never a growth used, and never 0
        (which would close the alerts)."""
        sql = rules.rule_sql("inductor")
        guards = sql[sql.index("AS prefixes,") : sql.index("AS config_ok,")]
        for guard in (
            # The repo.
            "JSONExtractString(og_json, 'repo') = 'pytorch/pytorch'",
            # Owner names: unique, without outer spaces (else a renamed owner reads as gone: 0).
            "length(arrayDistinct(mapKeys(entries))) = length(entries)",
            "arrayAll(k -> k != '' AND NOT match(k, '^[[:space:]]|[[:space:]]$'), mapKeys(entries))",
            # Every owner's growth keys, growths (whole, 0..300) and elastic baselines (>= 0).
            "arraySort(mapKeys(e.growth_pct)) = ['elastic_cpu', 'elastic_gpu', 'fixed']",
            "ifNull(g >= 0 AND g <= 300 AND g = floor(g), true), mapValues(e.growth_pct)",
            "ifNull(isFinite(x) AND x >= 0, true)",
            # ...as JSON numbers (JSONExtract reads "25" as 25, "abc" as NULL), every owner's.
            "arrayAll(o -> arrayAll(k -> JSONType(og_json, 'owners', o, 'growth_pct', k)"
            " IN ('Int64', 'UInt64', 'Null'), ['elastic_cpu', 'elastic_gpu', 'fixed'])",
            "arrayAll(a -> arrayAll(k -> JSONType(og_json, 'owners', o, 'baseline', a, k)"
            " IN ('Int64', 'UInt64', 'Double'), ['elastic_cpu', 'elastic_gpu']),"
            " ['occupancy', 'test_ratio']), mapKeys(entries))",
            # No map entry dropped: unique runner labels, known buckets and sources.
            "length(arrayDistinct(mapKeys(m))) = length(m)",
            "arrayAll(k -> k NOT IN ('', 'self-hosted') AND position(k, ',') = 0, mapKeys(m))",
            "arrayAll(v -> v.bucket IN ('elastic_cpu', 'elastic_gpu', 'fixed')"
            " AND v.source IN ('osdc', 'osdc_reserved', 'scale_config', 'default'), mapValues(m))",
            # Prefixes: an array of non-empty JSON strings.
            "JSONType(rlb_json, 'prefixes', 'scale_config') = 'Array'",
            "arrayAll(p -> startsWith(p, '\"') AND p != '\"\"',",
        ):
            with self.subTest(guard=guard):
                self.assertIn(guard, " ".join(guards.split()))
        # Entries are refused, never filtered out; prefixes aren't either.
        self.assertNotIn("mapFilter", sql)
        self.assertIn("rlb.labels AS m,", sql)
        self.assertIn(
            "arraySort(p -> -length(p), rlb.prefixes.scale_config) AS prefixes", sql
        )
        # The owner's growths are whole JSON numbers or null, never doubles.
        for b in ("elastic_cpu", "elastic_gpu"):
            self.assertIn(
                f"JSONType(og_json, 'owners', who, 'growth_pct', '{b}')"
                " IN ('Int64', 'UInt64', 'Null')",
                sql,
            )
        self.assertEqual(settings.MAX_GROWTH_PCT, 300)

    def test_sql_has_no_config_values(self):
        """Only the owner's literal differs between rules, and nothing in the
        config reaches the text: baselines, growth, the map and the
        attribution are read at evaluation."""

        def neutral(owner: str) -> str:
            return rules.rule_sql(owner).replace(rules.literal(owner), "'OWNER'")

        self.assertEqual(neutral("inductor"), neutral("it's"))
        sql = rules.rule_sql("inductor")
        cmap = json.loads(MAP)
        for value in [MAP_SHA, cmap["source"]["ci_infra_sha"], "1.25", "linux."]:
            self.assertNotIn(value, sql)
        self.assertFalse(any(f"'{label}'" in sql for label in cmap["labels"]))
        # Rendering reads no file: with the config files gone, the same bytes.
        with mock.patch.object(
            settings, "OWNER_GROWTH", Path("/nonexistent/o.json")
        ), mock.patch.object(
            settings, "RUNNER_LABEL_BUCKETS", Path("/nonexistent/m.json")
        ):
            self.assertEqual(rules.rule_sql("inductor"), sql)

    def test_uids(self):
        cases = {
            "optimizer": "growth-optimizer",
            "scatter & gather ops": "growth-scatter-gather-ops",
            "package/deploy": "growth-package-deploy",
            "fx.passes": "growth-fx-passes",
            "Higher Order_Ops": "growth-higher-order_ops",
            "x" * 60: "growth-" + "x" * 33,
            "a" * 32 + " b": "growth-" + "a" * 32,
        }
        for owner, want in cases.items():
            with self.subTest(owner=owner):
                self.assertEqual(rules.uid(owner), want)
                self.assertLessEqual(len(rules.uid(owner)), 40)
                self.assertRegex(rules.uid(owner), r"^[A-Za-z0-9_-]+$")
        for owner in ("", " & ", "///"):
            with self.subTest(owner=owner), self.assertRaises(ValueError):
                rules.uid(owner)

    def test_annotations_have_no_stripped_characters(self):
        for owner in ("optimizer", "scatter & gather ops", "it's", "a<b>", 'say "x"'):
            with self.subTest(owner=owner):
                a = rules.rule(owner)["annotations"]
                for key, text in a.items():
                    self.assertFalse(set(text) & rules.STRIPPED, (key, text))
                # Owners reach the text only through their label.
                self.assertNotIn(owner, a["summary"] + a["description"])

    def test_durations(self):
        self.assertEqual(
            [rules.seconds(t) for t in ("0s", "24h", "1d", "1h30m", "5m", None, "0")],
            [0, 86400, 86400, 5400, 300, 0, 0],
        )
        for bad in ("5", "1x", "h", "5m "):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rules.seconds(bad)

    def test_changes_are_labelled_by_what_grafana_hashes(self):
        old = rules.rule("optimizer")

        def edited(change: Callable[[Dict[str, Any]], None]) -> Dict[str, Any]:
            new = copy.deepcopy(old)
            change(new)
            return new

        cases = [
            (lambda r: None, None),
            (lambda r: r.update(FakeGrafana()._store(r, "f", "g", None)), None),
            (lambda r: r["annotations"].update(summary="other"), "SAFE update"),
            (lambda r: r["data"][0]["model"].update(rawSql="SELECT 1"), "RESETS STATE"),
            (lambda r: r["labels"].update(type="alerting-infra"), "RESETS STATE"),
            (lambda r: r.update(title="Growth: other"), "RESETS STATE"),
            (lambda r: r.update(noDataState="OK"), "RESETS STATE"),
            (lambda r: r["notification_settings"].update(receiver="x"), "RESETS STATE"),
            (lambda r: r.update(isPaused=True), "pause"),
        ]
        for change, want in cases:
            with self.subTest(want=want):
                self.assertEqual(rules.change(old, edited(change)), want)
        self.assertEqual(rules.change(rules.rule("optimizer", True), old), "resume")

    def test_routing_allowlist(self):
        r = rules.rule("optimizer")
        self.assertEqual(rules.routing_problems(r), [])
        bad = copy.deepcopy(r)
        bad["notification_settings"]["receiver"] = "other"
        bad["labels"].update(type="alerting-infra", team="x")
        self.assertEqual(
            rules.routing_problems(bad),
            [
                "receiver 'other', not 'growth-canary-george'",
                "label type='alerting-infra', not 'test'",
                "labels team aren't allowed",
            ],
        )
        self.assertEqual(
            rules.routing_problems({}),
            [
                "receiver None, not 'growth-canary-george'",
                "label family=None, not 'ci-growth'",
                "label type=None, not 'test'",
            ],
        )


# ----------------------------------------------------------- plan, apply


class TestPlan(Run):
    def test_membership_from_the_latest_sync(self):
        self.resync(
            {
                "dataloader": entry(gpu=None),
                "optimizer": entry(None, None),  # growth none: not alerted
                # Fixed growth alone isn't alerted.
                "functorch": entry(
                    growth_pct={"elastic_cpu": None, "elastic_gpu": None, "fixed": 10}
                ),
                "autograd": entry(cpu=None, gpu=30),
            }
        )
        text = self.ok("alerts", "plan")
        self.assertIn(
            "Alerted (an elastic growth not null): 2 owners; growth none: functorch, optimizer.",
            text,
        )
        self.assertIn(
            "Note: fixed growth is set for functorch, but the rules alert on elastic CPU"
            " and GPU only; fixed is ignored.",
            text,
        )
        self.assertEqual(
            [
                line.split()[0]
                for line in text.splitlines()
                if "growth-" in line and " create " in line
            ],
            ["autograd", "dataloader"],
        )
        self.assertEqual(self.writes(), [])

    def test_plan_shows_growth_used_per_bucket_and_a_hash_and_writes_nothing(self):
        self.ch.used.update(optimizer=(1.234, None), inductor=None)
        text = self.ok("alerts", "plan")
        self.assertIn(
            "Synced config: fortesting.cost_config at 2026-12-30 12:00:01.000 UTC,"
            f" git_sha aaaaaaaa (local): owner-growth.json {sha(OWNERS.encode())[:12]}"
            " (3 owners, alerts.attribution test_ratio), runner-label-buckets.json"
            f" {MAP_SHA[:12]}.",
            text,
        )
        self.assertIn("Lag: none; the synced files are HEAD's.", text)
        self.assertIn("No group growth in folder ftpx6r yet.", text)
        self.assertEqual(
            self.change(text, "optimizer"),
            ["optimizer", "growth-optimizer", "create", "no"],
        )
        self.assertEqual(
            self.change(text, "inductor"),
            ["inductor", "growth-inductor", "create", "no"],
        )
        self.assertIn("Interval: 6h (a new group).", text)
        # The numbers, apart from the changes: per owner and bucket, from D's data.
        self.assertIn(
            "\nowner       bucket       growth used            now   baseline"
            "  allowed rise  opens above  closes below\n",
            text,
        )
        self.assertEqual(
            self.numbers(text, "optimizer"),
            [
                [
                    "optimizer",
                    "elastic_cpu",
                    "123.4%",
                    "1.87",
                    "1.25",
                    "0.50 (floor)",
                    "1.75",
                    "1.65",
                ],
                [
                    "optimizer",
                    "elastic_gpu",
                    "not alerted",
                    "0.50",
                    "0.50",
                    "-",
                    "-",
                    "-",
                ],
            ],
        )
        self.assertEqual(
            self.numbers(text, "inductor"),
            [["inductor", "both", "no rows (keeps state)"]],
        )
        self.assertEqual(
            self.numbers(text, "dataloader")[1],
            [
                "dataloader",
                "elastic_gpu",
                "25.0%",
                "0.56",
                "0.50",
                "0.25 (floor)",
                "0.75",
                "0.70",
            ],
        )
        self.assertIn(
            "Growth used: what each bucket's alert reads now, (now - baseline) /"
            " allowed rise; it opens above 100% and closes below 80%, each bucket on"
            " its own. No rows keeps every alert's state. h/commit: push:main, over"
            " the last 5 whole days (2026-12-25..2026-12-29).",
            text,
        )
        digest = re.search(r"^Plan ([0-9a-f]{16}): 3 create\.$", text, re.M).group(1)
        self.assertIn(
            f"  python3 -m torchci.ci_cost alerts apply --execute --expect-plan {digest}",
            text,
        )
        self.assertEqual(self.writes(), [])
        # The same inputs plan the same.
        self.assertIn(f"Plan {digest}:", self.ok("alerts", "plan"))
        # Only reads reach Grafana without --execute.
        self.assertIn("Dry run: nothing sent to Grafana.", self.ok("alerts", "apply"))
        self.assertEqual(self.writes(), [])
        # A and D per owner, once per command.
        self.assertEqual(
            [n for n, _ in self.ch.queries if n == "growth_rule"],
            ["growth_rule"] * 18,
        )

    def test_config_changes_leave_every_rule_byte_identical(self):
        self.apply()
        before = json.dumps(self.gr.groups[KEY], sort_keys=True)
        baselines = {
            "occupancy": {"elastic_cpu": 9.0, "elastic_gpu": 9.0, "fixed": 9.0},
            "test_ratio": {"elastic_cpu": 7.0, "elastic_gpu": 7.0, "fixed": 7.0},
        }
        changed = {o: entry(40, 80, baseline=baselines) for o in THREE}
        label = next(iter(json.loads(MAP)["labels"]))
        moved = MAP.replace(
            f'"{label}": {{"bucket": "fixed"'.encode(),
            f'"{label}": {{"bucket": "elastic_cpu"'.encode(),
            1,
        )
        self.assertNotEqual(moved, MAP)
        for owners, buckets in (
            (owners_file(changed), MAP),  # baselines and growth
            (owners_file(changed, attribution="occupancy"), MAP),  # attribution
            (OWNERS, moved),  # the map
        ):
            self.ch.sync(owners, buckets)
            text = self.ok("alerts", "plan")
            self.assertIn("nothing to change.", text)
            for o in THREE:
                self.assertEqual(self.change(text, o)[2], "unchanged")
            self.assertEqual(json.dumps(self.gr.groups[KEY], sort_keys=True), before)
        self.assertEqual(self.writes(), [("PUT", *KEY)])

    def test_lag(self):
        # A sync of an uncommitted copy: fortesting takes it, shown as lag.
        copy_text = owners_file({**THREE, "autograd": entry()})
        self.ch.sync(copy_text)
        text = self.ok("alerts", "plan")
        self.assertIn(
            f"Lag: HEAD has other bytes for owner-growth.json ({sha(OWNERS.encode())[:12]}).",
            text,
        )
        self.assertIn(
            "fortesting takes syncs of any copy (drills), so apply goes ahead", text
        )
        self.assertNotIn("apply refuses", text)
        self.apply("autograd")
        self.assertIn("growth-autograd", self.live())

    def test_apply_refuses_lag_outside_fortesting(self):
        self.ch.sync(owners_file({**THREE, "autograd": entry()}))
        with mock.patch.object(settings, "ALERT_DATABASE", "ci"):
            text = self.ok("alerts", "plan")
            self.assertIn(
                "apply refuses this: the files synced to ci aren't the ones committed"
                " at HEAD (owner-growth.json)",
                text,
            )
            for args in (("apply",), ("apply", "--execute", "--expect-plan", "x")):
                with self.subTest(args=args):
                    self.refused(
                        "alerts", *args, want="the files synced to ci aren't the ones"
                    )
            # Synced from the committed files: no lag, so it goes ahead.
            self.ch.sync()
            self.apply()
        self.assertEqual(self.writes(), [("PUT", *KEY)])

    def test_lag_checks(self):
        same = {"owner-growth.json": "1", "runner-label-buckets.json": "2"}
        self.assertEqual(alerts.lag(same, dict(same)), [])
        self.assertEqual(
            alerts.lag(same, {**same, "runner-label-buckets.json": None}),
            ["runner-label-buckets.json"],
        )
        self.assertIsNone(alerts.lag_refusal("ci", []))
        self.assertIsNone(alerts.lag_refusal("fortesting", ["owner-growth.json"]))
        self.assertIn(
            "aren't the ones committed at HEAD (owner-growth.json)",
            alerts.lag_refusal("ci", ["owner-growth.json"]) or "",
        )
        self.assertEqual(
            alerts.committed(),
            {
                "owner-growth.json": sha(OWNERS.encode()),
                "runner-label-buckets.json": MAP_SHA,
            },
        )


class TestApply(Run):
    def test_creates_reads_back_then_has_nothing_to_change(self):
        text = self.apply()
        self.assertIn(
            "Wrote group growth in folder ftpx6r; read back as planned.", text
        )
        self.assertEqual(self.writes(), [("PUT", *KEY)])
        live = self.live()
        self.assertEqual(
            sorted(live), ["growth-dataloader", "growth-inductor", "growth-optimizer"]
        )
        self.assertEqual(
            {self.gr.get_rule(u)["provenance"] for u in live},
            {"api"},  # type: ignore[index]
        )
        self.assertNotIn("provenance", self.gr.get_group(*KEY)["rules"][0])  # type: ignore[index]
        # Grafana prints 24h as 1d: the read-back compares durations.
        self.assertEqual(
            live["growth-optimizer"]["notification_settings"]["repeat_interval"], "1d"
        )
        self.assertEqual(self.gr.sent[0]["interval"], 21600)
        # The rule sent is exactly the rendered one.
        self.assertEqual(
            {r["uid"]: r for r in self.gr.sent[0]["rules"]}["growth-inductor"],
            json.loads(json.dumps(rules.rule("inductor"))),
        )

        text = self.ok("alerts", "apply", "--execute")
        self.assertIn("nothing to change.", text)
        self.assertNotIn("Dry run", text)
        self.assertEqual(self.writes(), [("PUT", *KEY)])
        self.assertEqual(self.change(text, "optimizer")[2], "unchanged")

    def test_full_reconcile_deletes(self):
        self.apply()
        self.resync({**THREE, "optimizer": entry(None, None)})
        text = self.apply()
        self.assertEqual(
            self.change(text, "optimizer")[:3],
            ["optimizer", "growth-optimizer", "delete"],
        )
        self.assertEqual(sorted(self.live()), ["growth-dataloader", "growth-inductor"])
        self.assertEqual(self.gr.written[-1], ("growth-optimizer", "deleted"))
        # Removed from the file altogether: deleted the same way.
        self.resync({"inductor": entry(), "optimizer": entry(None, None)})
        self.apply()
        self.assertEqual(sorted(self.live()), ["growth-inductor"])

    def test_owners_named_touch_only_theirs(self):
        self.apply()
        # Older versions of the other two rules, and a new owner not named.
        self.stale(
            "growth-inductor", lambda r: r["data"][0]["model"].update(rawSql="SELECT 1")
        )
        self.stale(
            "growth-dataloader", lambda r: r["annotations"].update(summary="old")
        )
        self.resync({**THREE, "autograd": entry()})
        # As the group GET reads them.
        before = {r["uid"]: r for r in self.gr.get_group(*KEY)["rules"]}  # type: ignore[index]
        self.stale("growth-optimizer", lambda r: r["annotations"].update(summary="old"))
        text = self.apply("optimizer")
        self.assertEqual(
            self.change(text, "optimizer")[:4],
            ["optimizer", "growth-optimizer", "SAFE update", "annotations"],
        )
        self.assertIn("Other owners' rules, sent back as read: 2.", text)
        self.assertNotIn("autograd ", text)
        sent = {r["uid"]: r for r in self.gr.sent[-1]["rules"]}
        self.assertEqual(
            sorted(sent), ["growth-dataloader", "growth-inductor", "growth-optimizer"]
        )
        for uid in ("growth-dataloader", "growth-inductor"):
            self.assertEqual(json.dumps(sent[uid]), json.dumps(before[uid]))
        self.assertEqual(self.gr.written[-1:], [("growth-optimizer", "updated")])
        # Unnamed, the stale ones are labelled by what they reset.
        text = self.ok("alerts", "plan")
        self.assertEqual(self.change(text, "inductor")[2:4], ["RESETS STATE", "data"])
        self.assertEqual(
            self.change(text, "dataloader")[2:4], ["SAFE update", "annotations"]
        )
        self.assertEqual(self.change(text, "autograd")[2], "create")

    def test_keeps_paused(self):
        self.apply()
        self.execute("pause", "optimizer")
        self.stale("growth-optimizer", lambda r: r["annotations"].update(summary="old"))
        text = self.apply()
        self.assertEqual(
            self.change(text, "optimizer")[2:5], ["SAFE update", "annotations", "yes"]
        )
        self.assertIs(self.live()["growth-optimizer"]["isPaused"], True)
        self.assertIs(self.live()["growth-inductor"]["isPaused"], False)
        self.assertEqual(
            self.change(self.ok("alerts", "plan"), "optimizer")[2:4],
            ["unchanged", "yes"],
        )

    def test_interval_is_safe_and_shown(self):
        self.apply()
        rewritten = len(self.gr.written)
        text = self.apply("--interval", "5m")
        self.assertIn("Interval: 6h -> 5m (SAFE).", text)
        self.assertNotIn("If a drill is firing", text)
        self.assertRegex(text, r"Plan [0-9a-f]{16}: the interval only\.")
        self.assertEqual(self.gr.groups[KEY]["interval"], 300)
        # No rule rewritten.
        self.assertEqual(self.gr.written[rewritten:], [])
        text = self.ok("alerts", "plan", "--interval", "5m")
        self.assertIn("Interval: 5m.", text)
        self.assertIn("nothing to change.", text)
        # Without --interval, back to settings' 6h, with the drill caveat.
        text = self.ok("alerts", "plan")
        self.assertIn("Interval: 5m -> 6h (SAFE).", text)
        self.assertIn("If a drill is firing, resolve or tear it down first", text)

    def test_a_settings_change_resets_state(self):
        self.apply()
        with mock.patch.object(settings, "ALERT_MAX_LAG_DAYS", 4):
            text = self.ok("alerts", "plan")
        self.assertEqual(self.change(text, "optimizer")[2:4], ["RESETS STATE", "data"])
        # Other labels make every live rule foreign: refused, not replaced.
        with mock.patch.dict(settings.ALERT_LABELS, {"family": "ci-growth-2"}):
            self.refused(
                "alerts",
                "plan",
                want="growth-dataloader (label family='ci-growth', not 'ci-growth-2')",
            )

    def test_a_read_back_that_differs_is_reported(self):
        cases = [
            (
                lambda g: g["rules"][0]["labels"].update(type="alerting-infra"),
                "growth-dataloader: labels differ",
            ),
            (lambda g: g["rules"].pop(), "growth-optimizer is missing"),
            (lambda g: g.update(interval=60), "interval 60, not 21600"),
            (
                lambda g: g["rules"][1].update(provenance=""),
                "growth-inductor: provenance None, not 'api'",
            ),
            (
                lambda g: g["rules"][1]["notification_settings"].update(
                    receiver="[PROD] AWS webhook alerting system"
                ),
                "growth-inductor: receiver '[PROD] AWS webhook alerting system',"
                " not 'growth-canary-george'",
            ),
        ]
        for tamper, want in cases:
            with self.subTest(want=want):
                self.gr = FakeGrafana()
                digest = self.digest(self.ok("alerts", "apply"))
                self.gr.tamper = tamper
                err = self.refused(
                    "alerts", "apply", "--execute", "--expect-plan", digest, want=want
                )
                self.assertIn(
                    "wrote group growth in folder ftpx6r, but it reads back otherwise",
                    err,
                )

    def test_grafana_errors_are_reported(self):
        digest = self.digest(self.ok("alerts", "apply"))
        self.gr.receivers.clear()
        self.refused(
            "alerts",
            "apply",
            "--execute",
            "--expect-plan",
            digest,
            want="HTTP 400: receiver growth-canary-george does not exist",
        )


class TestExpectPlan(Run):
    def test_execute_needs_the_plan_hash(self):
        digest = self.digest(self.ok("alerts", "apply"))
        self.refused(
            "alerts",
            "apply",
            "--execute",
            want=f"--execute needs --expect-plan {digest}",
        )
        self.assertEqual(self.writes(), [])

    def test_a_changed_sync_or_group_is_refused(self):
        digest = self.digest(self.ok("alerts", "plan"))
        # The sync changed since: refused, nothing sent.
        self.resync({**THREE, "autograd": entry()})
        self.refused(
            "alerts",
            "apply",
            "--execute",
            "--expect-plan",
            digest,
            want=f"not {digest}: the live group or the synced config changed since. Plan again.",
        )
        self.assertEqual(self.writes(), [])
        # A sync of other baselines only also changes the hash (the plan covers it).
        digest = self.digest(self.ok("alerts", "plan"))
        self.resync({**THREE, "autograd": entry(note="x")})
        self.refused(
            "alerts", "apply", "--execute", "--expect-plan", digest, want="Plan again"
        )
        self.apply()
        # The live group changed since (a pause): refused.
        self.resync({**THREE, "autograd": entry(note="x"), "sparse": entry()})
        digest = self.digest(self.ok("alerts", "plan"))
        self.execute("pause", "inductor")
        self.refused(
            "alerts", "apply", "--execute", "--expect-plan", digest, want="Plan again"
        )
        self.assertEqual(len(self.writes()), 2)


class TestGuards(Run):
    def test_the_sync_read_must_work(self):
        self.ch.fail.add("synced")
        self.refused(
            "alerts",
            "plan",
            want="reading fortesting.cost_config failed (synced failed); nothing planned",
        )
        self.ch.fail.clear()
        self.ch.rows = []
        for command in ("plan", "apply"):
            with self.subTest(command=command):
                self.refused(
                    "alerts", command, want="no sync in fortesting.cost_config"
                )
        self.assertEqual(self.gr.calls, [])

    def test_a_bad_latest_sync_is_refused(self):
        def drop_map(rows):
            rows.pop()

        def twice(rows):
            rows.append(dict(rows[0]))

        def other_commit(rows):
            rows[0]["git_sha"] = "b" * 40

        def broken_hash(rows):
            rows[1]["sha256"] = "0" * 64

        def json_edit(rows):
            rows[0]["json"] += " "

        no_labels = json.loads(MAP)
        no_labels["labels"] = {}
        cases = [
            ({"tamper": drop_map}, "runner-label-buckets.json in 0 rows, not 1"),
            ({"tamper": twice}, "owner-growth.json in 2 rows, not 1"),
            ({"tamper": other_commit}, "rows from more than one commit"),
            (
                {"tamper": broken_hash},
                "runner-label-buckets.json doesn't hash to its sha256",
            ),
            ({"tamper": json_edit}, "owner-growth.json doesn't hash to its sha256"),
            (
                {"owners": OWNERS.replace('"version": 1', '"version": 2')},
                "owner-growth.json: version 2 is not 1",
            ),
            (
                {"owners": OWNERS.replace('"test_ratio"}', '"bogus"}', 1)},
                "alerts.attribution: must be one of occupancy, test_ratio, not 'bogus'",
            ),
            ({"owners": owners_file({})}, "owner-growth.json has no owners"),
            (
                {"buckets": MAP.replace(b'"version": 2', b'"version": 3', 1)},
                "runner-label-buckets.json: version 3 is not 2",
            ),
            (
                {"buckets": json.dumps(no_labels).encode()},
                "runner-label-buckets.json: labels must be a non-empty object",
            ),
            (
                {
                    "buckets": MAP.replace(
                        b'"scale_config": [', b'"scale_config": ["", ', 1
                    )
                },
                "runner-label-buckets.json: prefixes must be lists of non-empty strings",
            ),
        ]
        for kw, want in cases:
            with self.subTest(want=want):
                self.ch = FakeClickHouse()
                self.ch.sync()  # an older good sync is never fallen back to
                self.ch.sync(**kw)
                for args in (("plan",), ("apply", "--execute", "--expect-plan", "x")):
                    err = self.refused("alerts", *args, want=want)
                    self.assertIn("isn't whole and valid", err)
                    self.assertIn("so every rule reads it as no data", err)
        self.assertEqual(self.gr.calls, [])

    def test_never_sends_a_group_without_rules(self):
        self.apply()
        self.resync({o: entry(None, None) for o in THREE})
        for args in (("plan",), ("apply", "--execute", "--allow-delete")):
            with self.subTest(args=args):
                self.refused(
                    "alerts",
                    *args,
                    want="no owner is alerted in the latest sync: refusing",
                )
        self.assertEqual(self.writes(), [("PUT", *KEY)])

    def test_deletes_need_allow_delete(self):
        self.resync({**THREE, "autograd": entry(), "functorch": entry()})
        self.apply()
        # Two owners stopped: more than ALERT_MAX_DELETES.
        self.resync(
            {**THREE, "autograd": entry(None, None), "functorch": entry(None, None)}
        )
        text = self.ok("alerts", "plan")
        self.assertIn("apply refuses this: it deletes 2 rules, more than 1.", text)
        self.refused(
            "alerts",
            "apply",
            "--execute",
            "--expect-plan",
            self.digest(text),
            want="it deletes 2 rules, more than 1. Pass --allow-delete",
        )
        self.assertEqual(len(self.writes()), 1)
        # One at a time is fine.
        self.apply("autograd")
        self.assertNotIn("growth-autograd", self.live())
        self.resync({"sparse": entry()})
        self.refused("alerts", "apply", want="it deletes 4 rules, more than 1")
        self.assertIn(
            "alerts apply --allow-delete --execute --expect-plan",
            self.ok("alerts", "apply", "--allow-delete"),
        )
        self.apply("--allow-delete")
        self.assertEqual(sorted(self.live()), ["growth-sparse"])

    def test_refuses_rules_it_did_not_write(self):
        self.apply()
        foreign = copy.deepcopy(self.live()["growth-optimizer"])
        other_uid = "a UID other than growth-<owner label>"

        def labelled(**labels: str) -> Dict[str, Any]:
            return dict(foreign, labels={**foreign["labels"], **labels})

        cases = [
            (dict(foreign, uid="manual-rule"), f"manual-rule ({other_uid})"),
            (dict(foreign, uid="growth-other"), f"growth-other ({other_uid})"),
            (
                dict(foreign, uid="growth-nolabel", labels={"family": "ci-growth"}),
                f"growth-nolabel ({other_uid})",
            ),
            (foreign, "growth-optimizer (the UID twice)"),
        ]
        # A rule with our UID and owner label, but not as alerts writes it:
        # each is someone else's, so the group is refused as a whole.
        mine = [
            (
                lambda r: r["labels"].update(team="x"),
                "growth-optimizer (labels team aren't allowed)",
            ),
            (
                lambda r: r["labels"].update(type="alerting-infra"),
                "growth-optimizer (label type='alerting-infra', not 'test')",
            ),
            (
                lambda r: r["notification_settings"].update(receiver="other"),
                "growth-optimizer (receiver 'other', not 'growth-canary-george')",
            ),
            # The group GET has no provenance: the single-rule GET's is checked.
            (
                lambda r: r.update(provenance="file"),
                "growth-optimizer (provenance 'file', not 'api')",
            ),
            (
                lambda r: r.update(provenance=""),
                "growth-optimizer (provenance None, not 'api')",
            ),
            (
                lambda r: r.update(folderUID="other", ruleGroup="g"),
                "growth-optimizer (in folder 'other', group 'g')",
            ),
        ]
        commands = (
            ("plan",),
            ("apply", "--execute", "--expect-plan", "x"),
            ("apply", "inductor"),
            ("pause", "inductor"),
            ("resume", "inductor"),
            ("teardown", "--all"),
            ("teardown", "--all", "--execute", "--expect-plan", "x"),
        )
        added = [
            (lambda r, rule=rule: self.gr.groups[KEY]["rules"].append(rule), want)
            for rule, want in cases
        ]
        for edit, want in added + mine:
            with self.subTest(want=want):
                saved = copy.deepcopy(self.gr.groups[KEY])
                edit(self.live()["growth-optimizer"])
                for args in commands:
                    err = self.refused(
                        "alerts",
                        *args,
                        want=f"group growth in folder ftpx6r has rules alerts didn't"
                        f" write, or not as they are now: {want}.",
                    )
                    self.assertIn("so nothing is planned", err)
                self.gr.groups[KEY] = saved
        self.assertEqual(self.writes(), [("PUT", *KEY)])

    def test_refuses_reads_that_disagree(self):
        self.apply()
        commands = (
            ("plan",),
            ("apply", "inductor"),
            ("apply", "inductor", "--execute", "--expect-plan", "x"),
            ("pause", "inductor"),
            ("resume", "inductor"),
            ("teardown", "--all"),
        )
        stored = [
            (
                lambda r: r.pop("isPaused"),
                "isPaused not true or false in the group GET",
            ),
            (
                lambda r: r.update(isPaused="no"),
                "isPaused not true or false in the group GET",
            ),
        ]
        single = [
            # The group GET shows optimizer running, the single-rule GET paused:
            # an apply built from the group GET would silently resume it.
            (
                lambda r: r.update(isPaused=True),
                "the group and single-rule GETs differ on isPaused",
            ),
            (
                lambda r: r["notification_settings"].update(group_wait="1m"),
                "the group and single-rule GETs differ on notification_settings",
            ),
            (
                lambda r: r.pop("isPaused"),
                "isPaused not true or false in the single-rule GET",
            ),
        ]
        cases = [(edit, want, False) for edit, want in stored]
        cases += [(edit, want, True) for edit, want in single]
        for edit, want, skew in cases:
            with self.subTest(want=want):
                saved = copy.deepcopy(self.gr.groups[KEY])
                if skew:
                    self.gr.skew = lambda r, edit=edit: (
                        edit(r) if r.get("uid") == "growth-optimizer" else None
                    )
                else:
                    edit(self.live()["growth-optimizer"])
                for args in commands:
                    self.refused(
                        "alerts",
                        *args,
                        want=f"group growth in folder ftpx6r has rules alerts didn't"
                        f" write, or not as they are now: growth-optimizer ({want}).",
                    )
                self.gr.skew = None
                self.gr.groups[KEY] = saved
        self.assertEqual(self.writes(), [("PUT", *KEY)])

    def test_refuses_shared_uids(self):
        self.resync({**THREE, "Data Loader": entry(), "data-loader": entry()})
        self.refused(
            "alerts",
            "plan",
            want="owners share a rule UID: growth-data-loader (Data Loader, data-loader)",
        )
        self.resync({"optimizer": entry()})
        self.apply()
        self.refused(
            "alerts",
            "plan",
            "Optimizer",
            want="owners share a rule UID: growth-optimizer (Optimizer, optimizer)",
        )

    def test_owners_named_must_be_alerted_or_have_a_rule(self):
        self.refused("alerts", "plan", "nosuch", want="without a rule: nosuch")
        self.refused(
            "alerts",
            "pause",
            "optimizer",
            want="no group growth in folder ftpx6r yet",
        )
        self.apply()
        self.refused(
            "alerts",
            "pause",
            "nosuch",
            want="no rule in group growth in folder ftpx6r for nosuch",
        )

    def test_routing_is_checked_before_writing(self):
        self.apply()
        self.stale(
            "growth-inductor",
            lambda r: r["notification_settings"].update(
                receiver="[PROD] AWS webhook alerting system"
            ),
        )
        self.stale("growth-dataloader", lambda r: r["labels"].pop("type"))
        # Live rules outside the allowlist aren't alerts' own: never carried
        # over, replaced or deleted.
        want = (
            "growth-dataloader (label type=None, not 'test'), growth-inductor"
            " (receiver '[PROD] AWS webhook alerting system', not 'growth-canary-george')"
        )
        for args in (("apply", "optimizer"), ("apply",), ("pause", "optimizer")):
            with self.subTest(args=args):
                self.refused("alerts", *args, want=want)
        self.assertEqual(len(self.writes()), 1)
        # What a write sends is checked too.
        bad = rules.rule("optimizer")
        bad["notification_settings"]["receiver"] = "other"
        with self.assertRaisesRegex(
            Exception,
            "refusing to send rules outside the allowed receiver and labels:"
            " growth-optimizer: receiver 'other'",
        ):
            alerts._write(mock.Mock(grafana=self.gr), rules.group([bad], 3600))
        self.assertEqual(len(self.writes()), 1)

    def test_creates_must_not_exist_anywhere(self):
        """A group PUT with a UID another group has moves that rule here and
        overwrites it, even into an empty group: every create must be a 404."""
        elsewhere = (settings.ALERT_FOLDER_UID, "other")
        rule = dict(rules.rule("inductor"), uid="growth-inductor")
        self.gr.put_group(*elsewhere, rules.group([rule], 3600))
        self.gr.calls.clear()
        want = (
            "rules to create already exist elsewhere, and writing the group would move"
            " them here and overwrite them: growth-inductor (in folder 'ftpx6r', group"
            " 'other'). Nothing is planned."
        )
        for args in (
            ("plan",),
            ("apply",),
            ("apply", "inductor"),
            ("apply", "--execute", "--expect-plan", "x"),
        ):
            with self.subTest(args=args):
                self.refused("alerts", *args, want=want)
        self.assertEqual(self.writes(), [])
        # Planned while absent, then created elsewhere: execute checks again.
        del self.gr.groups[elsewhere]
        text = self.ok("alerts", "plan")
        self.assertIn("Plan ", text)
        self.assertIn(("GET", "alert-rules", "growth-inductor"), self.gr.calls)
        self.gr.put_group(*elsewhere, rules.group([rule], 3600))
        self.refused(
            "alerts",
            "apply",
            "--execute",
            "--expect-plan",
            self.digest(text),
            want="growth-inductor (in folder 'ftpx6r', group 'other')",
        )
        self.assertEqual([c for c in self.writes() if c[2] == "growth"], [])
        # The hash covers the creates found absent.
        del self.gr.groups[elsewhere]
        p, _ = alerts.plan_apply(mock.Mock(grafana=self.gr, client=self.ch), [], 3600)
        self.assertEqual(
            p.inputs["absent"],
            ["growth-dataloader", "growth-inductor", "growth-optimizer"],
        )

    def test_an_incomplete_group_read_is_refused(self):
        """Only a 404 reads as no group: a 200 without rules is refused (Grafana
        has no empty groups: GetRuleGroup answers 404)."""
        self.apply()
        good = self.gr.groups[KEY]
        for got, want in (
            ({"title": "growth"}, "no rules list"),
            ({"title": "growth", "rules": None}, "no rules list"),
            ({"title": "growth", "rules": []}, "an empty rules list"),
            (
                {"title": "growth", "rules": [1]},
                "a rule that isn't an object with a UID",
            ),
        ):
            with self.subTest(want=want):
                self.gr.groups[KEY] = got
                for args in (
                    ("plan",),
                    ("apply", "--execute", "--expect-plan", "x"),
                    ("pause", "inductor"),
                    ("teardown", "--all", "--execute", "--expect-plan", "x"),
                ):
                    self.refused(
                        "alerts",
                        *args,
                        want=f"reading group growth in folder ftpx6r gave {want}:"
                        " an incomplete read. Nothing is planned.",
                    )
        self.gr.groups[KEY] = good
        self.assertEqual(self.writes(), [("PUT", *KEY)])

    def test_pause_resume_and_teardown_need_a_valid_sync(self):
        self.apply()
        commands = (
            ("pause", "inductor"),
            ("resume", "inductor"),
            ("teardown", "--all"),
        )
        for name, edit, want in (
            ("empty", lambda: setattr(self.ch, "rows", []), "no sync in fortesting"),
            (
                "broken",
                lambda: self.ch.sync(
                    tamper=lambda rows: rows[0].update(sha256="0" * 64)
                ),
                "owner-growth.json doesn't hash to its sha256",
            ),
        ):
            with self.subTest(name=name):
                saved = list(self.ch.rows)
                edit()
                self.gr.calls.clear()
                for args in commands:
                    for extra in ((), ("--execute", "--expect-plan", "x")):
                        self.refused("alerts", *args, *extra, want=want)
                # Refused before reading Grafana.
                self.assertEqual(self.gr.calls, [])
                self.ch.rows = saved
        # The plan hash covers the sync: a new one since the dry run refuses.
        for args in commands:
            with self.subTest(args=args):
                if args[0] == "resume":
                    self.execute("pause", "inductor")
                digest = self.digest(self.ok("alerts", *args))
                self.resync({**THREE, "autograd": entry(note=args[0])})
                self.refused(
                    "alerts",
                    *args,
                    "--execute",
                    "--expect-plan",
                    digest,
                    want="Plan again",
                )
        # Since the calls were cleared, only the pause that resume needed wrote.
        self.assertEqual(self.writes(), [("PUT", *KEY)])
        self.assertIn(KEY, self.gr.groups)

    def test_a_failing_rule_query_is_refused(self):
        self.ch.fail.add("growth_rule")
        self.refused(
            "alerts",
            "apply",
            want="dataloader: the rule's SQL failed (growth_rule failed)",
        )
        self.assertEqual(self.writes(), [])

    def test_write_never_sends_an_empty_group(self):
        ctx = mock.Mock(grafana=self.gr)
        with self.assertRaisesRegex(
            Exception, "without rules: Grafana deletes them all"
        ):
            alerts._write(ctx, rules.group([], 3600))
        self.assertEqual(self.gr.calls, [])

    def test_teardown_is_the_only_delete(self):
        self.apply()
        self.resync({"optimizer": entry()})
        self.apply("--allow-delete")
        self.execute("pause", "optimizer")
        self.execute("resume", "optimizer")
        self.assertNotIn("DELETE", [c[0] for c in self.gr.calls])
        self.execute("teardown", "--all")
        self.assertEqual([c[0] for c in self.writes()].count("DELETE"), 1)


class TestReader(Run):
    """The rule's queries as alerts reads them: refused, naming the owner and
    the problem, unless the rule query (A) returns no rows or one per elastic
    bucket and the detail query (D) matches it."""

    def answers(self, used: Used = (0.5, 0.25)) -> Tuple[List[Any], List[Any]]:
        return rule_rows("inductor", used, False), rule_rows("inductor", used, True)

    def test_a_reading(self):
        a, d = self.answers((1.25, None))
        self.ch.used["inductor"] = (1.25, None)
        got = alerts.growth_used(self.ch, "inductor")
        assert got is not None
        self.assertEqual(got.growth_used, {"elastic_cpu": 1.25, "elastic_gpu": 0.0})
        self.assertEqual(got.detail["elastic_gpu"], "elastic_gpu in words")
        self.assertEqual(got.data, json.loads(d[0]["data"]))
        self.assertIsNone(got.data["elastic_gpu"]["growth_pct"])
        self.ch.used["inductor"] = None
        self.assertIsNone(alerts.growth_used(self.ch, "inductor"))
        self.assertIsNone(alerts.reading_problem("inductor", a, d))
        self.assertIsNone(alerts.reading_problem("inductor", [], []))

    def test_refusals(self):
        a, d = self.answers()
        data = json.loads(d[0]["data"])

        def with_data(**kw: Any) -> List[Dict[str, Any]]:
            text = json.dumps({**data, **kw})
            return [{**r, "data": text} for r in d]

        cases = {
            "1 row": (
                {"A": a[:1]},
                "the rule query (A) returned 1 row (inductor/elastic_cpu),"
                " not one per elastic bucket",
            ),
            "3 rows": ({"A": a + a[1:]}, "the rule query (A) returned 3 rows"),
            "a duplicate bucket": (
                {"A": [a[0], dict(a[0])], "D": [d[0], dict(d[0])]},
                "the rule query (A) returned 2 rows (inductor/elastic_cpu,"
                " inductor/elastic_cpu)",
            ),
            "another owner's rows": (
                {"A": [{**r, "owner": "dynamo"} for r in a]},
                "(dynamo/elastic_cpu, dynamo/elastic_gpu), not one per elastic bucket",
            ),
            "A with rows, D none": (
                {"D": []},
                "the detail query (D) returned 0 rows (none), not the rule query's"
                " (A) two",
            ),
            "D with rows, A none": (
                {"A": []},
                "the rule query (A) returned no rows, but the detail query (D) 2 rows",
            ),
            "D one row": ({"D": d[:1]}, "the detail query (D) returned 1 row"),
            "D disagreeing with A": (
                {"D": [d[0], {**d[1], "growth_used": 0.2500001}]},
                "elastic_gpu's growth_used is 0.2500001 in the detail query (D), 0.25"
                " in the rule query (A)",
            ),
            "A not a number": (
                {"A": [a[0], {**a[1], "growth_used": float("nan")}]},
                "elastic_gpu's growth_used is 0.25 in the detail query (D), nan in the"
                " rule query (A)",
            ),
            "empty detail": (
                {"D": [{**d[0], "detail": ""}, d[1]]},
                "the detail query (D) gave elastic_cpu an empty detail",
            ),
            "null data": (
                {"D": [d[0], {**d[1], "data": None}]},
                "the detail query (D) gave elastic_gpu an empty data",
            ),
            "bad JSON": (
                {"D": [{**r, "data": "{not json"} for r in d]},
                "the detail query's (D) data isn't JSON",
            ),
            "other data per bucket": (
                {
                    "D": [
                        d[0],
                        {**d[1], "data": d[1]["data"].replace('"v": 1', '"v": 2')},
                    ]
                },
                "the detail query (D) gave each bucket other data",
            ),
            "data without a bucket": (
                {"D": with_data(elastic_gpu=None)},
                "the detail query's (D) data for elastic_gpu lacks growth_pct,",
            ),
            "data of the wrong type": (
                {"D": with_data(elastic_cpu={**data["elastic_cpu"], "current": "1.5"})},
                "the detail query's (D) data for elastic_cpu has current of the wrong"
                " type",
            ),
            "data reading not alerted while A alerts": (
                {
                    "D": with_data(
                        elastic_cpu={
                            **data["elastic_cpu"],
                            **dict.fromkeys(
                                (
                                    "growth_pct",
                                    "allowance",
                                    "floor",
                                    "open_above",
                                    "close_below",
                                )
                            ),
                        }
                    )
                },
                "the detail query's (D) data for elastic_cpu reads not alerted, but"
                " the rule query (A) has 0.5",
            ),
            "an alerted bucket without a line": (
                {
                    "D": with_data(
                        elastic_gpu={**data["elastic_gpu"], "open_above": None}
                    )
                },
                "the detail query's (D) data for elastic_gpu is alerted, but lacks"
                " open_above",
            ),
            "data's growth used not A's": (
                {
                    "D": with_data(
                        elastic_cpu={**data["elastic_cpu"], "growth_used": 0.6}
                    )
                },
                "the detail query's (D) data for elastic_cpu has growth_used 0.6, the"
                " rule query (A) 0.5",
            ),
            "a line not from the baseline and allowance": (
                {
                    "D": with_data(
                        elastic_cpu={
                            **data["elastic_cpu"],
                            "open_above": data["elastic_cpu"]["open_above"] + 1,
                        }
                    )
                },
                "the detail query's (D) data for elastic_cpu has open_above",
            ),
            "current not behind the growth used": (
                {
                    "D": with_data(
                        elastic_cpu={
                            **data["elastic_cpu"],
                            "current": data["elastic_cpu"]["current"] + 1,
                        }
                    )
                },
                "the detail query's (D) data for elastic_cpu has growth_used 0.5, not",
            ),
        }
        for name, (answers, want) in cases.items():
            with self.subTest(name):
                self.ch.answers = {("inductor", k): v for k, v in answers.items()}
                for command in ("plan", "apply"):
                    err = self.refused("alerts", command, "inductor", want=want)
                    self.assertTrue(err.startswith("error: inductor: "), err)
                    self.assertIn("so nothing is planned", err)
        self.assertEqual(self.writes(), [])
        # A bucket not alerted that still has lines is refused.
        a, d = self.answers((0.5, None))
        text = json.loads(d[0]["data"])
        text["elastic_gpu"]["allowance"] = 1.0
        self.assertEqual(
            alerts.reading_problem(
                "inductor", a, [{**r, "data": json.dumps(text)} for r in d]
            ),
            "the detail query's (D) data for elastic_gpu reads not alerted, but has"
            " allowance",
        )
        # D failing alone is refused too.
        self.ch.answers = {}
        self.ch.query = self.fail_detail(self.ch.query)  # type: ignore[method-assign]
        self.refused(
            "alerts", "apply", want="inductor: the rule's SQL failed (D failed)"
        )

    @staticmethod
    def fail_detail(query: Callable[..., Any]) -> Callable[..., Any]:
        def wrapped(sql: str, params: Dict[str, Any]) -> Any:
            if (
                f"\nSELECT {rules.DETAIL_COLUMNS}\n" in sql
                and "'inductor' AS who" in sql
            ):
                raise ValueError("D failed")
            return query(sql, params)

        return wrapped

    def test_numbers_name_the_growth_or_the_floor(self):
        _, d = self.answers()
        data = json.loads(d[0]["data"])
        data["elastic_cpu"] = dict(
            growth_pct=25,
            baseline=34.0194,
            allowance=8.5048,
            floor=False,
            open_above=42.5242,
            close_below=40.8233,
            current=33.8567,
            growth_used=-0.0191,
        )
        r = alerts.Reading({"elastic_cpu": -0.01913, "elastic_gpu": 0.25}, {}, data)
        self.assertEqual(
            alerts._numbers("inductor", r),
            [
                ["inductor", "elastic_cpu", "-1.9%", "33.86", "34.02", "8.50 (25%)"]
                + ["42.52", "40.82"],
                ["inductor", "elastic_gpu", "25.0%", "0.56", "0.50", "0.25 (floor)"]
                + ["0.75", "0.70"],
            ],
        )


class TestPauseResume(Run):
    def test_pause_and_resume(self):
        self.apply()
        text = self.ok("alerts", "pause", "optimizer")
        self.assertEqual(
            self.change(text, "optimizer"),
            ["optimizer", "growth-optimizer", "pause", "yes"],
        )
        self.assertIn("Dry run: nothing sent to Grafana.", text)
        self.assertIn("alerts pause optimizer --execute --expect-plan", text)
        self.assertEqual(len(self.writes()), 1)

        before = self.live()
        self.gr.written.clear()
        self.execute("pause", "optimizer")
        after = self.live()
        self.assertIs(after["growth-optimizer"]["isPaused"], True)
        # Only optimizer's rule was rewritten; the others are as they were.
        self.assertEqual(self.gr.written, [("growth-optimizer", "updated")])
        for uid in ("growth-dataloader", "growth-inductor"):
            self.assertEqual(after[uid], before[uid])
        self.assertEqual(
            rules.differences(before["growth-optimizer"], after["growth-optimizer"]),
            ["isPaused"],
        )

        text = self.ok("alerts", "pause", "optimizer", "--execute")
        self.assertIn("Nothing to change: already paused.", text)
        self.assertEqual(len(self.writes()), 2)

        self.execute("resume", "optimizer")
        self.assertIs(self.live()["growth-optimizer"]["isPaused"], False)
        self.assertEqual(len(self.writes()), 3)

    def test_pause_needs_its_plan(self):
        self.apply()
        digest = self.digest(self.ok("alerts", "pause", "optimizer"))
        self.refused(
            "alerts",
            "pause",
            "optimizer",
            "--execute",
            want="--execute needs --expect-plan",
        )
        self.execute("pause", "inductor")
        self.refused(
            "alerts",
            "pause",
            "optimizer",
            "--execute",
            "--expect-plan",
            digest,
            want="Plan again",
        )
        self.assertIs(self.live()["growth-optimizer"]["isPaused"], False)

    def test_pause_keeps_a_stale_rule_as_it_is(self):
        self.apply()
        self.stale(
            "growth-optimizer",
            lambda r: r["data"][0]["model"].update(rawSql="SELECT 1"),
        )
        self.execute("pause", "optimizer")
        self.assertEqual(
            self.live()["growth-optimizer"]["data"][0]["model"]["rawSql"], "SELECT 1"
        )


class TestTeardown(Run):
    def test_teardown_needs_all(self):
        code, _, err = self.run_cli("alerts", "teardown", "--execute")
        self.assertEqual(code, 2)
        self.assertIn("the following arguments are required: --all", err)

    def test_teardown(self):
        text = self.ok("alerts", "teardown", "--all", "--execute")
        self.assertIn("No group growth in folder ftpx6r: nothing to delete.", text)
        self.apply()
        text = self.ok("alerts", "teardown", "--all")
        self.assertEqual(
            self.change(text, "inductor"),
            ["inductor", "growth-inductor", "delete", "no"],
        )
        self.assertIn("Dry run: nothing sent to Grafana.", text)
        self.assertIn("alerts teardown --all --execute --expect-plan", text)
        self.assertEqual(len(self.writes()), 1)
        self.refused(
            "alerts",
            "teardown",
            "--all",
            "--execute",
            want="--execute needs --expect-plan",
        )
        text = self.execute("teardown", "--all")
        self.assertIn(
            "Deleted group growth in folder ftpx6r; it no longer reads back.",
            text,
        )
        self.assertEqual(self.writes()[-1], ("DELETE", *KEY))
        self.assertNotIn(KEY, self.gr.groups)

    def test_a_group_that_survives_delete_is_reported(self):
        self.apply()
        self.gr.delete_group = lambda *key: self.gr.calls.append(("DELETE", *key))  # type: ignore[method-assign]
        digest = self.digest(self.ok("alerts", "teardown", "--all"))
        self.refused(
            "alerts",
            "teardown",
            "--all",
            "--execute",
            "--expect-plan",
            digest,
            want="it still reads back with 3 rules",
        )


class TestFlags(Run):
    def test_flags_are_never_abbreviated(self):
        for args in (
            ("alerts", "apply", "--exec"),
            ("alerts", "apply", "--allow"),
            ("alerts", "apply", "--expect", "x"),
            ("alerts", "plan", "--int", "5m"),
            ("alerts", "plan", "--execute"),
            ("alerts", "teardown", "--al", "--execute"),
            ("alerts", "pause", "optimizer", "--exec"),
            ("alerts", "pause"),
            ("alerts", "plan", "--database", "ci"),
        ):
            with self.subTest(args=args):
                code, _, err = self.run_cli(*args)
                self.assertEqual(code, 2, err)
        code, _, err = self.run_cli("alerts", "pla")
        self.assertEqual(code, 2)
        self.assertIn("invalid choice", err)
        self.assertEqual(self.gr.calls, [])

    def test_interval(self):
        for text, want in (("5m", 300), ("1h", 3600), ("90s", 90), ("1h30m", 5400)):
            self.assertEqual(alerts.interval_arg(text), want)
        self.assertEqual(settings.ALERT_INTERVAL, "6h")
        self.assertEqual(alerts.default_interval(), 21600)
        for text in ("30s", "65s", "5", "soon", "0"):
            with self.subTest(text=text):
                code, _, err = self.run_cli("alerts", "plan", "--interval", text)
                self.assertEqual(code, 2)
                self.assertIn("at least 1m in steps of 10s", err)
        self.assertIn(
            "alerts apply --interval 90s --execute",
            self.ok("alerts", "plan", "--interval", "90s"),
        )

    def test_other_commands_never_reach_grafana(self):
        self.ok("show")
        self.ok("check")
        self.assertEqual(self.gr.calls, [])


# ------------------------------------------------------------ the client


class TestHttp(TestCase):
    def setUp(self) -> None:
        self.requests: List[Tuple[Any, float]] = []
        self.answer: Any = b'{"title": "growth", "rules": [{"uid": "growth-x"}]}'
        env = mock.patch.dict(
            "os.environ", {"GRAFANA_TOKEN": "secret-token", "GRAFANA_URL": ""}
        )
        env.start()
        self.addCleanup(env.stop)

    def urlopen(self, req: Any, timeout: float) -> io.BytesIO:
        self.requests.append((req, timeout))
        if isinstance(self.answer, Exception):
            raise self.answer
        return io.BytesIO(self.answer)

    def call(self, name: str, *args: Any) -> Any:
        client = grafana.Http()
        client.opener = mock.Mock(open=self.urlopen)
        return getattr(client, name)(*args)

    def test_requests(self):
        self.assertEqual(
            self.call("get_group", "ci-growth-alerts", "growth"),
            {"title": "growth", "rules": [{"uid": "growth-x"}]},
        )
        self.answer = b""
        self.call("put_group", "ci-growth-alerts", "my group", {"rules": [1]})
        self.call("delete_group", "ci-growth-alerts", "growth")
        self.answer = b'{"uid": "growth-x", "provenance": "api"}'
        self.assertEqual(self.call("get_rule", "growth-x")["provenance"], "api")
        (get, t1), (put, t2), (delete, _), (rule, _) = self.requests
        self.assertEqual(
            [r.get_method() for r, _ in self.requests], ["GET", "PUT", "DELETE", "GET"]
        )
        self.assertEqual(
            rule.full_url,
            "https://pytorchci.grafana.net/api/v1/provisioning/alert-rules/growth-x",
        )
        self.assertEqual(
            get.full_url,
            "https://pytorchci.grafana.net/api/v1/provisioning/folder/ci-growth-alerts/rule-groups/growth",
        )
        self.assertTrue(put.full_url.endswith("/rule-groups/my%20group"))
        self.assertEqual(json.loads(put.data), {"rules": [1]})
        self.assertEqual(put.get_header("Authorization"), "Bearer secret-token")
        self.assertEqual(put.get_header("Content-type"), "application/json")
        # Provenance api: no X-Disable-Provenance.
        self.assertFalse(any("provenance" in h.lower() for h in put.headers))
        self.assertEqual(
            (t1, t2), (settings.GRAFANA_TIMEOUT_S, settings.GRAFANA_TIMEOUT_S)
        )

    def test_url_from_the_environment(self):
        with mock.patch.dict("os.environ", {"GRAFANA_URL": "https://other.example/"}):
            self.call("get_group", "f", "g")
        self.assertEqual(
            self.requests[0][0].full_url,
            "https://other.example/api/v1/provisioning/folder/f/rule-groups/g",
        )
        for bad in (
            "http://other.example",
            "https://user:secret@other.example",
            "https://other.example/api",
            "https://other.example?x=1",
            "other.example",
        ):
            with self.subTest(bad=bad), mock.patch.dict(
                "os.environ", {"GRAFANA_URL": bad}
            ):
                with self.assertRaises(grafana.GrafanaError) as e:
                    self.call("get_group", "f", "g")
                self.assertNotIn("secret", str(e.exception))
        self.assertEqual(len(self.requests), 1)

    def http_error(self, code: int, body: bytes) -> urllib.error.HTTPError:
        return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(body))  # type: ignore[arg-type]

    def test_errors_are_one_line_without_bodies_or_the_token(self):
        self.answer = self.http_error(404, b'{"message": "Resource not found"}')
        self.assertIsNone(self.call("get_group", "f", "g"))
        self.answer = self.http_error(404, b"")
        self.assertIsNone(self.call("get_rule", "growth-x"))
        self.answer = self.http_error(404, b'{"message": "Resource not found"}')
        with self.assertRaises(grafana.GrafanaError) as e:
            self.call("delete_group", "f", "g")
        self.assertEqual(e.exception.status, 404)
        self.assertEqual(
            str(e.exception),
            "DELETE /api/v1/provisioning/folder/f/rule-groups/g: HTTP 404: Resource not found",
        )
        self.answer = self.http_error(403, b'{"message": "denied"}')
        with self.assertRaisesRegex(grafana.GrafanaError, r"GET .*: HTTP 403: denied$"):
            self.call("get_group", "f", "g")
        # Only the message field, one line, cut short, and never the token.
        long = {"message": "x  \n  y secret-token " + "z" * 500, "token": "leak"}
        self.answer = self.http_error(500, json.dumps(long).encode())
        with self.assertRaises(grafana.GrafanaError) as e:
            self.call("put_group", "f", "g", {})
        msg = str(e.exception)
        self.assertTrue(
            msg.startswith(
                "PUT /api/v1/provisioning/folder/f/rule-groups/g: HTTP 500: x y *** z"
            ),
            msg,
        )
        self.assertTrue(msg.endswith("..."))
        self.assertNotIn("secret-token", msg)
        self.assertNotIn("leak", msg)
        self.assertNotIn("\n", msg)
        # A body that isn't Grafana's JSON is left out.
        self.answer = self.http_error(502, b"<html>secret-token</html>")
        with self.assertRaises(grafana.GrafanaError) as e:
            self.call("get_group", "f", "g")
        self.assertEqual(
            str(e.exception),
            "GET /api/v1/provisioning/folder/f/rule-groups/g: HTTP 502",
        )
        self.answer = urllib.error.URLError("timed out")
        with self.assertRaisesRegex(
            grafana.GrafanaError, "GET https://pytorchci.grafana.net/api/.*: timed out"
        ):
            self.call("get_group", "f", "g")

    def test_only_a_404_reads_as_absent(self):
        """An empty 200, a JSON null, or an answer without the group's rules
        (or the rule asked for) is an incomplete read, never "absent"."""
        self.answer = self.http_error(404, b"")
        self.assertIsNone(self.call("get_group", "f", "g"))
        self.assertIsNone(self.call("get_rule", "growth-x"))
        for answer, want in (
            (b"", "no rules list"),
            (b"null", "no rules list"),
            (b"{}", "no rules list"),
            (b'{"rules": null}', "no rules list"),
            (b'{"title": "g", "rules": []}', "an empty rules list"),
            (b'{"rules": [1]}', "a rule that isn't an object with a UID"),
            (b'{"rules": [{"title": "x"}]}', "a rule that isn't an object with a UID"),
        ):
            with self.subTest(answer=answer):
                self.answer = answer
                with self.assertRaises(grafana.GrafanaError) as e:
                    self.call("get_group", "f", "g")
                self.assertEqual(
                    str(e.exception),
                    f"GET /api/v1/provisioning/folder/f/rule-groups/g: HTTP 200 with {want}:"
                    " an incomplete read",
                )
        for answer in (b"", b"null", b"{}", b"[]", b'{"uid": "growth-y"}'):
            with self.subTest(answer=answer):
                self.answer = answer
                with self.assertRaisesRegex(
                    grafana.GrafanaError,
                    r"^GET /api/v1/provisioning/alert-rules/growth-x: HTTP 200, not rule"
                    r" growth-x: an incomplete read$",
                ):
                    self.call("get_rule", "growth-x")

    def test_redirects_are_never_followed(self):
        """urllib sends a GET's Authorization header on to wherever a redirect
        points; the client refuses every redirect instead."""
        import email.message
        import urllib.response

        class Server(urllib.request.BaseHandler):
            handler_order = 100  # before the real HTTPS handler

            def __init__(self, code: int) -> None:
                self.code = code
                self.seen: List[Tuple[str, Optional[str]]] = []

            def https_open(self, req: Any) -> Any:
                self.seen.append((req.full_url, req.get_header("Authorization")))
                headers = email.message.Message()
                if len(self.seen) == 1:
                    headers["Location"] = "https://elsewhere.example/steal"
                    res = urllib.response.addinfourl(
                        io.BytesIO(b""), headers, req.full_url, self.code
                    )
                else:
                    res = urllib.response.addinfourl(
                        io.BytesIO(b'{"rules": [{"uid": "x"}]}'),
                        headers,
                        req.full_url,
                        200,
                    )
                res.msg = "Found" if len(self.seen) == 1 else "OK"  # type: ignore[attr-defined]
                return res

        for code in (301, 302, 303, 307, 308):
            with self.subTest(code=code):
                server = Server(code)
                client = grafana.Http()
                client.opener.add_handler(server)
                with self.assertRaises(grafana.GrafanaError) as e:
                    client.get_group("f", "g")
                self.assertEqual(e.exception.status, code)
                self.assertEqual(
                    str(e.exception),
                    f"GET /api/v1/provisioning/folder/f/rule-groups/g: HTTP {code}, a"
                    " redirect: not followed; GRAFANA_URL must be Grafana itself",
                )
                # One request, to Grafana: nothing reached the redirect's host.
                self.assertEqual(
                    server.seen,
                    [
                        (
                            "https://pytorchci.grafana.net/api/v1/provisioning/folder/f/rule-groups/g",
                            "Bearer secret-token",
                        )
                    ],
                )
                self.assertNotIn("elsewhere", str(e.exception))
        # Python's own opener follows it, token and all: what the client avoids.
        server = Server(302)
        opener = urllib.request.build_opener(server)
        opener.open(
            urllib.request.Request(
                "https://h.example/x", headers={"Authorization": "t"}
            )
        )
        self.assertEqual(server.seen[1], ("https://elsewhere.example/steal", "t"))

    def test_needs_a_token(self):
        with mock.patch.dict("os.environ", {"GRAFANA_TOKEN": ""}):
            with self.assertRaisesRegex(
                grafana.GrafanaError, "GRAFANA_TOKEN is not set"
            ):
                self.call("get_group", "f", "g")
        self.assertEqual(self.requests, [])

    def test_a_token_a_header_cant_carry_is_never_shown(self):
        for bad in ("glsa_secret\nx", "glsa secret", "glsa_sécret"):
            with self.subTest(bad=bad), mock.patch.dict(
                "os.environ", {"GRAFANA_TOKEN": bad}
            ):
                with self.assertRaisesRegex(
                    grafana.GrafanaError, "GRAFANA_TOKEN has characters"
                ) as e:
                    self.call("get_group", "f", "g")
                self.assertNotIn("secret", str(e.exception))
        self.assertEqual(self.requests, [])
        # Python's own refusal of a request is never quoted.
        self.answer = ValueError("Invalid header value b'Bearer secret-token'")
        with self.assertRaises(grafana.GrafanaError) as e:
            self.call("get_group", "f", "g")
        self.assertEqual(
            str(e.exception),
            "GET https://pytorchci.grafana.net/api/v1/provisioning/folder/f/rule-groups/g:"
            " the request couldn't be built",
        )


class TestSynced(TestCase):
    """mirror.Synced, alerts' read of the latest sync."""

    def rows(self, owners: str = OWNERS) -> List[Dict[str, Any]]:
        fake = FakeClickHouse()
        fake.sync(owners)
        return fake._synced("FROM fortesting.cost_config", {})

    def test_a_good_sync(self):
        s = mirror.Synced("fortesting", self.rows())
        self.assertEqual(s.problems(), [])
        self.assertEqual(s.git_sha, GIT_SHA)
        self.assertIsNone(s.pull_request)
        self.assertEqual(sorted(s.owner_growth().owners), sorted(THREE))
        self.assertEqual(mirror.alerted(s.owner_growth()), sorted(THREE))

    def test_extra_files_are_ignored(self):
        rows = self.rows()
        rows.append(dict(rows[0], file="owner-teams.json"))
        self.assertEqual(mirror.Synced("fortesting", rows).problems(), [])

    def test_alerted_needs_an_elastic_growth(self):
        cfg = config.parse(
            owners_file(
                {
                    "a": entry(25, None),
                    "b": entry(None, 25),
                    "c": entry(None, None),
                    "d": dataclasses.replace(
                        entry(None, None),
                        growth_pct={
                            "elastic_cpu": None,
                            "elastic_gpu": None,
                            "fixed": 5,
                        },
                    ),
                }
            )
        )
        self.assertEqual(mirror.alerted(cfg), ["a", "b"])


if __name__ == "__main__":
    main()
