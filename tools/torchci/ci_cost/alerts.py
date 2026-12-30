"""ci_cost alerts: the growth alert rules in Grafana.

One rule per alerted owner, all in one group (settings ALERT_*). The owners
alerted are those of the latest sync in ALERT_DATABASE.cost_config with an
elastic growth (not null): what the rules read, not the checkout's file. Each
rule reads that sync at every evaluation, so a sync needs no Grafana write;
an owner joining or leaving the alerted owners does.

  plan [OWNER...]                         what apply would change, each bucket's growth used now, and a plan hash
  apply [OWNER...] [--execute]            create and delete rules to match the sync; keeps every paused flag
  pause OWNER... [--execute]              pause rules: open alerts resolve, and nothing evaluates
  resume OWNER... [--execute]             resume them: each starts fresh, and a bucket still above 100% fires anew
  teardown --all [--execute]              delete the whole group

Without owners, plan and apply cover every rule, deletes included; with
owners, only theirs, and the other rules are sent back as read. A change is
labelled SAFE (the alert keeps its state) or RESETS STATE (open alerts
resolve, then fire anew if still high). Nothing but reads reaches Grafana
without --execute, and --execute needs the plan hash the dry run printed
(--expect-plan): the command plans again and refuses if anything changed.
A write is read back and must match. Grafana: GRAFANA_URL
(settings.GRAFANA_URL by default) and GRAFANA_TOKEN; ClickHouse (reads only):
CLICKHOUSE_ENDPOINT, CLICKHOUSE_USERNAME, CLICKHOUSE_PASSWORD.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import shlex
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from torchci.ci_cost import config, grafana, mirror, rules, settings, sources
from torchci.ci_cost.cli import _n, _table, CliError, Context


WHERE = f"group {settings.ALERT_GROUP} in folder {settings.ALERT_FOLDER_UID}"
FILES = (mirror.OWNER_GROWTH, mirror.RUNNER_LABEL_BUCKETS)
# The checkout's commit whose files the synced ones are compared with: run
# apply from a main checkout.
COMMITTED_REF = "HEAD"
# Databases whose sync may differ from the committed files: fortesting takes
# syncs of any copy, for drills. Any other database's apply refuses until its
# sync matches.
LAG_ALLOWED = ("fortesting",)


@dataclass
class Change:
    """What a write does to one owner's rule: create, delete, SAFE update,
    RESETS STATE, pause, resume or unchanged."""

    owner: str
    uid: str
    kind: str
    paused: bool
    fields: List[str] = field(default_factory=list)


@dataclass
class Plan:
    """A write to plan: the group read, what to send (None for teardown's
    DELETE), the owners' changes, and what the hash covers besides."""

    action: str
    live: Optional[Dict[str, Any]]
    payload: Optional[Dict[str, Any]]
    changes: List[Change]
    # The synced files' sha256, and for apply the UIDs to create found absent.
    inputs: Dict[str, Any] = field(default_factory=dict)
    # Rules of owners not named, sent back as read.
    carried: int = 0

    @property
    def interval(self) -> Tuple[Optional[int], Optional[int]]:
        """The live group's interval (None without one) and the new one."""
        old = None if self.live is None else self.live.get("interval")
        return old, None if self.payload is None else self.payload["interval"]

    @property
    def writes(self) -> bool:
        if self.payload is None:
            return self.live is not None
        old, new = self.interval
        return old != new or any(c.kind != "unchanged" for c in self.changes)

    def digest(self) -> str:
        """The plan hash: the action, the group read, what to send, and the
        inputs (the synced files; for apply, the creates found absent)."""
        text = json.dumps(
            {
                "action": self.action,
                "live": self.live,
                "payload": self.payload,
                "inputs": self.inputs,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(text.encode()).hexdigest()[:16]


def interval_arg(text: str) -> int:
    """--interval: a duration (5m, 1h) in whole seconds, a multiple of 10s and
    at least 1m (Grafana's limits on this stack)."""
    try:
        s = rules.seconds(text)
    except ValueError:
        s = -1
    if s < 60 or s % 10:
        raise argparse.ArgumentTypeError(
            f"expected a duration of at least 1m in steps of 10s, like 5m or 1h; not {text!r}"
        )
    return int(s)


def default_interval() -> int:
    return int(rules.seconds(settings.ALERT_INTERVAL))


def _duration(s: int) -> str:
    for unit, n in (("h", 3600), ("m", 60)):
        if s % n == 0:
            return f"{s // n}{unit}"
    return f"{s}s"


def _uid(owner: str) -> Optional[str]:
    try:
        return rules.uid(owner)
    except ValueError:
        return None


# ------------------------------------------------------------- reading


def _foreign(ctx: Context, r: Dict[str, Any], seen: Dict[str, Any]) -> List[str]:
    """Why a live rule isn't one alerts wrote, as it wrote it: its UID the
    owner label's, exactly the allowed labels and receiver, and (from the
    single-rule GET, as the group GET leaves provenance out) this folder and
    group, with provenance api. Empty when it is."""
    uid = r["uid"]
    owner = (r.get("labels") or {}).get("owner")
    if uid in seen:
        return ["the UID twice"]
    if not isinstance(owner, str) or _uid(owner) != uid:
        return [f"a UID other than {settings.ALERT_UID_PREFIX}<owner label>"]
    # Grafana always writes isPaused; a write carries the read's flag over.
    if not isinstance(r.get("isPaused"), bool):
        return ["isPaused not true or false in the group GET"]
    found = rules.routing_problems(r)
    if found:
        return found
    got = ctx.grafana.get_rule(uid)
    if got is None:
        return ["missing from the single-rule GET"]
    if not isinstance(got.get("isPaused"), bool):
        return ["isPaused not true or false in the single-rule GET"]
    # Both reads must be the same rule: a write built from one must not undo
    # what the other shows (a pause, say).
    differ = rules.differences(r, got)
    if differ:
        return [f"the group and single-rule GETs differ on {', '.join(differ)}"]
    where = (got.get("folderUID"), got.get("ruleGroup"))
    if where != (settings.ALERT_FOLDER_UID, settings.ALERT_GROUP):
        found.append(f"in folder {where[0]!r}, group {where[1]!r}")
    if got.get("provenance") != "api":
        found.append(f"provenance {got.get('provenance')!r}, not 'api'")
    return found


def _live(ctx: Context) -> Tuple[Optional[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """The group as Grafana has it (None if missing: only a 404) and its rules
    by UID. Refuses an incomplete read, and a group with any rule alerts
    didn't write as it is (_foreign): a write replaces or deletes every rule
    in the group."""
    live = ctx.grafana.get_group(settings.ALERT_FOLDER_UID, settings.ALERT_GROUP)
    if live is None:
        return None, {}
    problem = grafana.group_problem(live)
    if problem:
        raise CliError(
            f"reading {WHERE} gave {problem}: an incomplete read. Nothing is planned."
        )
    out: Dict[str, Dict[str, Any]] = {}
    foreign = []
    for r in live["rules"]:
        why = _foreign(ctx, r, out)
        if why:
            foreign.append(f"{r['uid'] or '(no UID)'} ({'; '.join(why)})")
        out[r["uid"]] = r
    if foreign:
        raise CliError(
            f"{WHERE} has rules alerts didn't write, or not as they are now:"
            f" {', '.join(sorted(foreign))}. A write replaces or deletes every rule"
            " in the group, so nothing is planned."
        )
    return live, out


def _owner(r: Dict[str, Any]) -> str:
    return r["labels"]["owner"]


def read_synced(ctx: Context) -> Tuple[mirror.Synced, config.OwnerGrowth]:
    """The latest sync the rules read, refused unless it is whole and valid:
    planning from a failed, empty or incomplete read could delete every rule,
    and the rules read such a sync as no data anyway."""
    where = f"{settings.ALERT_DATABASE}.{mirror.TABLE}"
    try:
        found = mirror.synced(ctx.client, settings.ALERT_DATABASE)
    except Exception as e:  # refused below, whatever the client raises
        raise CliError(f"reading {where} failed ({e}); nothing planned") from None
    if not found.rows:
        raise CliError(
            f"no sync in {where}: the rules would read no data. Sync first:"
            f" python3 -m torchci.ci_cost sync --database {settings.ALERT_DATABASE}"
        )
    problems = found.problems()
    if problems:
        raise CliError(
            f"the latest sync in {where}, at {found.synced_at}, isn't whole and valid"
            f" ({'; '.join(problems)}), so every rule reads it as no data. Sync again;"
            " nothing planned."
        )
    return found, found.owner_growth()


def committed(ref: str = COMMITTED_REF) -> Dict[str, Optional[str]]:
    """Each config file's sha256 at ref in the checkout; None where it lacks
    the file."""
    paths = {
        mirror.OWNER_GROWTH: settings.OWNER_GROWTH,
        mirror.RUNNER_LABEL_BUCKETS: settings.RUNNER_LABEL_BUCKETS,
    }
    out: Dict[str, Optional[str]] = {}
    for name, path in paths.items():
        raw = config.at_rev(path, ref, path)
        out[name] = None if raw is None else hashlib.sha256(raw).hexdigest()
    return out


def lag(synced: Dict[str, str], committed: Dict[str, Optional[str]]) -> List[str]:
    """The config files whose synced bytes aren't the committed ones."""
    return [name for name in FILES if synced.get(name) != committed.get(name)]


def lag_refusal(database: str, lagging: Sequence[str]) -> Optional[str]:
    """Why apply refuses a sync that lags the committed files; None when it
    doesn't lag, or when the database takes syncs of any copy."""
    if not lagging or database in LAG_ALLOWED:
        return None
    return (
        f"the files synced to {database} aren't the ones committed at"
        f" {COMMITTED_REF} ({', '.join(lagging)}): sync them first, or run from"
        " the commit they were synced from"
    )


def _check_uids(owners: Sequence[str]) -> None:
    by_uid: Dict[str, List[str]] = {}
    for o in sorted(set(owners)):
        by_uid.setdefault(rules.uid(o), []).append(o)
    shared = {u: os for u, os in by_uid.items() if len(os) > 1}
    if shared:
        raise CliError(
            "owners share a rule UID: "
            + "; ".join(f"{u} ({', '.join(os)})" for u, os in sorted(shared.items()))
        )


def _routing(payload: Dict[str, Any]) -> List[str]:
    return [
        f"{r.get('uid')}: {p}"
        for r in payload["rules"]
        for p in rules.routing_problems(r)
    ]


@dataclass
class Reading:
    """An owner's rule now: each elastic bucket's growth used (A), and the
    detail query's (D) words for it and data (both buckets, parsed)."""

    growth_used: Dict[str, float]
    detail: Dict[str, str]
    data: Dict[str, Any]


# Each bucket's numbers in D's data.
STATS = (
    "growth_pct",
    "baseline",
    "allowance",
    "floor",
    "open_above",
    "close_below",
    "current",
    "growth_used",
)


def _keys(rows: Sequence[Dict[str, Any]]) -> List[Tuple[Any, Any]]:
    return sorted(((r.get("owner"), r.get("bucket")) for r in rows), key=str)


def _shown(rows: Sequence[Dict[str, Any]]) -> str:
    return ", ".join(f"{o}/{b}" for o, b in _keys(rows)) or "none"


def _number(v: Any) -> Optional[float]:
    """v as a finite float; None if it isn't one."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if math.isfinite(v) else None


def _stats_problem(stats: Any) -> Optional[str]:
    """Why a bucket in D's data isn't one: its numbers, null where unset."""
    if not isinstance(stats, dict) or not set(STATS) <= set(stats):
        return f"lacks {', '.join(STATS)}"
    bad = [
        k
        for k in STATS
        if stats[k] is not None
        and (
            not isinstance(stats[k], bool)
            if k == "floor"
            else _number(stats[k]) is None
        )
    ]
    return f"has {', '.join(bad)} of the wrong type" if bad else None


def _bucket_problem(used: float, stats: Dict[str, Any]) -> Optional[str]:
    """Why a bucket's numbers in D's data aren't the ones behind the rule
    query's (A) growth used: an alerted bucket (a growth) has every number and
    its lines; one not alerted reads 0 and has no lines."""
    num = {k: _number(stats[k]) for k in STATS if k != "floor"}
    g = num["growth_used"]
    # D rounds to 4 decimals; A keeps full precision.
    if g is None or abs(g - used) > 5e-5 + 1e-9:
        return f"has growth_used {stats['growth_used']!r}, the rule query (A) {used!r}"
    if stats["growth_pct"] is None:
        if used != 0:
            return f"reads not alerted, but the rule query (A) has {used!r}"
        set_ = [
            k
            for k in ("allowance", "floor", "open_above", "close_below")
            if stats[k] is not None
        ]
        return f"reads not alerted, but has {', '.join(set_)}" if set_ else None
    lacking = [k for k in STATS if stats[k] is None]
    if lacking:
        return f"is alerted, but lacks {', '.join(lacking)}"
    base, allowance, cur = num["baseline"], num["allowance"], num["current"]
    assert base is not None and allowance is not None and cur is not None
    if allowance <= 0:
        return f"has allowance {stats['allowance']!r}"
    lines = (
        ("open_above", base + rules.OPEN_ABOVE * allowance),
        ("close_below", base + rules.CLOSE_BELOW * allowance),
        ("growth_used", (cur - base) / allowance),
    )
    for k, want in lines:
        got = num[k]
        # Each number is rounded to 4 decimals: allow for that, and no more.
        if got is None or abs(got - want) > 1e-3 * (1 + abs(want)):
            return f"has {k} {stats[k]!r}, not {want:.4f} from its other numbers"
    return None


def reading_problem(
    owner: str, rows: Sequence[Dict[str, Any]], details: Sequence[Dict[str, Any]]
) -> Optional[str]:
    """Why the rule query's (A) rows and the detail query's (D) don't make a
    rule Grafana reads as meant; None when they do. A returns no rows, or one
    per elastic bucket; D the same rows, the same growth used, words and data
    for both buckets. A D without rows, or failing, holds every alert."""
    want = sorted(((owner, b) for b in settings.ELASTIC), key=str)
    if not rows:
        if details:
            return (
                "the rule query (A) returned no rows, but the detail query (D)"
                f" {_n(len(details), 'row')}"
            )
        return None
    if _keys(rows) != want:
        return (
            f"the rule query (A) returned {_n(len(rows), 'row')} ({_shown(rows)}),"
            " not one per elastic bucket"
        )
    if _keys(details) != want:
        return (
            f"the detail query (D) returned {_n(len(details), 'row')}"
            f" ({_shown(details)}), not the rule query's (A) two"
        )
    used = {r["bucket"]: r.get("growth_used") for r in rows}
    for r in details:
        b = r["bucket"]
        a, d = _number(used[b]), _number(r.get("growth_used"))
        if a is None or d is None or abs(a - d) > 1e-9:
            return (
                f"{b}'s growth_used is {r.get('growth_used')!r} in the detail query"
                f" (D), {used[b]!r} in the rule query (A)"
            )
        for col in ("detail", "data"):
            if not isinstance(r.get(col), str) or not r[col]:
                return f"the detail query (D) gave {b} an empty {col}"
    texts = {r["data"] for r in details}
    if len(texts) != 1:
        return "the detail query (D) gave each bucket other data"
    try:
        data = json.loads(texts.pop())
    except ValueError as e:
        return f"the detail query's (D) data isn't JSON ({e})"
    for b in settings.ELASTIC:
        stats = data.get(b) if isinstance(data, dict) else None
        a = _number(used[b])
        assert a is not None  # checked against D above
        problem = _stats_problem(stats) or _bucket_problem(a, stats)
        if problem:
            return f"the detail query's (D) data for {b} {problem}"
    return None


def growth_used(client: sources.Client, owner: str) -> Optional[Reading]:
    """The owner's rule query (A) and detail query (D), run once each: what
    each bucket's alert reads now, or None when they return no rows (the
    alerts keep their state). A CliError when they don't agree."""
    try:
        rows = client.query(rules.rule_sql(owner), {})
        details = client.query(rules.rule_sql(owner, detail=True), {})
    except Exception as e:  # the rule's SQL fails: refuse to deploy it
        raise CliError(f"{owner}: the rule's SQL failed ({e})") from None
    problem = reading_problem(owner, rows, details)
    if problem:
        raise CliError(
            f"{owner}: {problem}. Grafana would hold or misreport its alerts,"
            " so nothing is planned."
        )
    if not rows:
        return None
    return Reading(
        {r["bucket"]: float(r["growth_used"]) for r in rows},
        {r["bucket"]: r["detail"] for r in details},
        json.loads(details[0]["data"]),
    )


# ------------------------------------------------------------ planning


@dataclass
class ApplyInputs:
    synced: mirror.Synced
    cfg: config.OwnerGrowth
    alerted: List[str]


def plan_apply(
    ctx: Context, owners: Sequence[str], interval: int
) -> Tuple[Plan, ApplyInputs]:
    """The group that matches the sync: rendered rules for the alerted owners
    planned (each keeping its live paused flag), none for the others, and every
    other rule as read."""
    found, cfg = read_synced(ctx)
    alerted = mirror.alerted(cfg)
    live, live_rules = _live(ctx)
    live_owners = {_owner(r) for r in live_rules.values()}
    named = sorted(set(owners))
    _check_uids(list(alerted) + list(live_owners) + named)
    unknown = [o for o in named if o not in alerted and o not in live_owners]
    if unknown:
        raise CliError(
            f"not alerted in the latest sync (no elastic growth) and without a rule:"
            f" {', '.join(unknown)}"
        )
    targets = named or sorted(set(alerted) | live_owners)
    desired = {u: r for u, r in live_rules.items() if _owner(r) not in targets}
    carried = len(desired)
    changes = []
    for owner in targets:
        uid = rules.uid(owner)
        old = live_rules.get(uid)
        paused = bool(old and old.get("isPaused"))
        if owner not in alerted:
            changes.append(Change(owner, uid, "delete", paused))
            continue
        new = rules.rule(owner, paused)
        desired[uid] = new
        if old is None:
            changes.append(Change(owner, uid, "create", paused))
        else:
            kind = rules.change(old, new) or "unchanged"
            changes.append(
                Change(owner, uid, kind, paused, rules.differences(old, new))
            )
    payload = rules.group(list(desired.values()), interval)
    if not payload["rules"]:
        raise CliError(
            "no owner is alerted in the latest sync: refusing to send a group"
            " without rules, which deletes them all (teardown --all deletes the group)"
        )
    problems = _routing(payload)
    if problems:
        raise CliError(
            "rules would notify outside the allowed receiver and labels: "
            + "; ".join(problems)
        )
    creates = [c.uid for c in changes if c.kind == "create"]
    plan = Plan(
        "apply",
        live,
        payload,
        changes,
        # absent: each UID to create was a 404 (_check_absent).
        {"synced": found.sha256s(), "absent": _check_absent(ctx, creates)},
        carried,
    )
    return plan, ApplyInputs(found, cfg, alerted)


def _check_absent(ctx: Context, uids: Sequence[str]) -> List[str]:
    """The UIDs to create, refused unless the single-rule GET finds none of
    them anywhere: a group PUT with another group's UID moves that rule here
    and overwrites it."""
    taken = []
    for uid in uids:
        got = ctx.grafana.get_rule(uid)
        if got is not None:
            taken.append(
                f"{uid} (in folder {got.get('folderUID')!r}, group {got.get('ruleGroup')!r})"
            )
    if taken:
        raise CliError(
            "rules to create already exist elsewhere, and writing the group would"
            f" move them here and overwrite them: {', '.join(taken)}. Nothing is planned."
        )
    return sorted(uids)


def delete_refusals(p: Plan) -> List[str]:
    """Why apply needs --allow-delete: more deletes than ALERT_MAX_DELETES."""
    deletes = [c.owner for c in p.changes if c.kind == "delete"]
    if len(deletes) > settings.ALERT_MAX_DELETES:
        return [
            f"it deletes {len(deletes)} rules, more than {settings.ALERT_MAX_DELETES}"
        ]
    return []


# ------------------------------------------------------------- writing


def _read_back(payload: Dict[str, Any], back: Optional[Dict[str, Any]]) -> List[str]:
    """How the group read back differs from the one sent, Grafana's defaults
    aside."""
    if back is None:
        return ["the group is missing"]
    out = []
    if back.get("interval") != payload["interval"]:
        out.append(f"interval {back.get('interval')}, not {payload['interval']}")
    sent = {r["uid"]: r for r in payload["rules"]}
    got = {r.get("uid"): r for r in back.get("rules") or []}
    for uid in sorted(set(sent) | set(got), key=str):
        if uid not in got:
            out.append(f"{uid} is missing")
        elif uid not in sent:
            out.append(f"{uid} wasn't sent")
        else:
            fields = rules.differences(sent[uid], got[uid])
            if fields:
                out.append(f"{uid}: {', '.join(fields)} differ")
            out += [f"{uid}: {p}" for p in rules.routing_problems(got[uid])]
    return out


def _provenance(ctx: Context, uids: Sequence[str]) -> List[str]:
    """The rules whose provenance isn't api, from the single-rule GET: the
    group GET leaves provenance out."""
    out = []
    for uid in uids:
        got = (ctx.grafana.get_rule(uid) or {}).get("provenance")
        if got != "api":
            out.append(f"{uid}: provenance {got!r}, not 'api'")
    return out


def _write(ctx: Context, payload: Dict[str, Any]) -> None:
    """PUT the group, read it back, and require what was sent."""
    if not payload["rules"]:
        raise CliError(
            "refusing to send a group without rules: Grafana deletes them all"
        )
    problems = _routing(payload)
    if problems:
        raise CliError(
            "refusing to send rules outside the allowed receiver and labels: "
            + "; ".join(problems)
        )
    ctx.grafana.put_group(settings.ALERT_FOLDER_UID, settings.ALERT_GROUP, payload)
    try:
        problems = _read_back(
            payload,
            ctx.grafana.get_group(settings.ALERT_FOLDER_UID, settings.ALERT_GROUP),
        ) + _provenance(ctx, [r["uid"] for r in payload["rules"]])
    except Exception as e:  # reported with the write below
        problems = [f"reading it back failed ({e})"]
    if problems:
        raise CliError(
            f"wrote {WHERE}, but it reads back otherwise: {'; '.join(problems)}."
            " Check alerts plan."
        )


def _check_plan(args: argparse.Namespace, p: Plan) -> None:
    """--execute needs --expect-plan, the hash of the plan it carries out."""
    digest = p.digest()
    if args.expect_plan is None:
        raise CliError(
            f"--execute needs --expect-plan {digest}, the hash of the plan shown"
            " above: review it, then run the command again with both"
        )
    if args.expect_plan != digest:
        raise CliError(
            f"the plan is now {digest}, not {args.expect_plan}: the live group or the"
            " synced config changed since. Plan again."
        )


# ------------------------------------------------------------- output


def _header(ctx: Context) -> None:
    route = ", ".join(f"{k}={v}" for k, v in settings.ALERT_LABELS.items())
    ctx.print(
        f"Growth alert rules: {WHERE} at {grafana.url()}; receiver"
        f" {settings.ALERT_RECEIVER}, labels {route}."
    )


def _print_synced(ctx: Context, inputs: ApplyInputs) -> List[str]:
    """The sync the rules read, and the files that lag the checkout's
    committed ones (returned)."""
    s, cfg = inputs.synced, inputs.cfg
    pr = "local" if s.pull_request is None else f"#{s.pull_request}"
    shas = s.sha256s()
    ctx.print(
        f"Synced config: {settings.ALERT_DATABASE}.{mirror.TABLE} at {s.synced_at}"
        f" UTC, git_sha {s.git_sha[:8]} ({pr}): {mirror.OWNER_GROWTH}"
        f" {shas[mirror.OWNER_GROWTH][:12]} ({_n(len(cfg.owners), 'owner')},"
        f" alerts.attribution {cfg.alert_attribution}), {mirror.RUNNER_LABEL_BUCKETS}"
        f" {shas[mirror.RUNNER_LABEL_BUCKETS][:12]}."
    )
    try:
        have = committed()
    except config.ConfigError as e:
        ctx.print(f"Lag: unknown ({e}).")
        return list(FILES)
    lagging = lag(shas, have)
    if not lagging:
        ctx.print(f"Lag: none; the synced files are {COMMITTED_REF}'s.")
        return lagging
    ctx.print(
        f"Lag: {COMMITTED_REF} has other bytes for "
        + ", ".join(f"{name} ({(have[name] or 'missing')[:12]})" for name in lagging)
        + "."
    )
    if settings.ALERT_DATABASE in LAG_ALLOWED:
        ctx.print(
            f"  {settings.ALERT_DATABASE} takes syncs of any copy (drills), so apply"
            " goes ahead; any other database's apply would refuse."
        )
    return lagging


def _h(v: Any) -> str:
    """h/commit as shown; - for none."""
    return "-" if v is None else f"{v:.2f}"


def _numbers(owner: str, r: Optional[Reading]) -> List[List[str]]:
    """The owner's rows in the numbers table: one per elastic bucket, from
    D's data (growth used from A)."""
    if r is None:
        return [[owner, "both", "no rows (keeps state)", "", "", "", "", ""]]
    out = []
    for b in settings.ELASTIC:
        s = r.data[b]
        row = [owner, b]
        if s["growth_pct"] is None:
            row += ["not alerted", _h(s["current"]), _h(s["baseline"]), "-", "-", "-"]
        else:
            why = "floor" if s["floor"] else f"{s['growth_pct']:.0f}%"
            row += [
                f"{r.growth_used[b] * 100:.1f}%",
                _h(s["current"]),
                _h(s["baseline"]),
                f"{_h(s['allowance'])} ({why})",
                _h(s["open_above"]),
                _h(s["close_below"]),
            ]
        out.append(row)
    return out


def _print_apply(ctx: Context, p: Plan, inputs: ApplyInputs) -> List[str]:
    _header(ctx)
    lagging = _print_synced(ctx, inputs)
    stopped = sorted(set(inputs.cfg.owners) - set(inputs.alerted))
    ctx.print(
        f"Alerted (an elastic growth not null): {_n(len(inputs.alerted), 'owner')}"
        + (f"; growth none: {', '.join(stopped)}." if stopped else ".")
    )
    fixed = sorted(
        o for o, e in inputs.cfg.owners.items() if e.growth_pct["fixed"] is not None
    )
    if fixed:
        ctx.print(
            f"Note: fixed growth is set for {', '.join(fixed)}, but the rules alert on"
            " elastic CPU and GPU only; fixed is ignored."
        )
    if p.live is None:
        ctx.print(f"No {WHERE} yet.")
    readings = {
        c.owner: growth_used(ctx.client, c.owner)
        for c in p.changes
        if c.owner in inputs.alerted
    }
    lines = [
        [c.owner, c.uid, c.kind, ", ".join(c.fields), "yes" if c.paused else "no"]
        for c in p.changes
    ]
    ctx.print()
    ctx.print(_table(["owner", "rule", "change", "fields", "paused"], lines))
    if p.carried:
        ctx.print(f"Other owners' rules, sent back as read: {p.carried}.")
    old, new = p.interval
    assert new is not None
    if old is None:
        ctx.print(f"Interval: {_duration(new)} (a new group).")
    elif old == new:
        ctx.print(f"Interval: {_duration(new)}.")
    else:
        ctx.print(f"Interval: {_duration(old)} -> {_duration(new)} (SAFE).")
        if new > old:
            ctx.print(
                "If a drill is firing, resolve or tear it down first: Alertmanager"
                " can expire its alerts before the next evaluation."
            )
    if readings:
        ctx.print()
        ctx.print(
            _table(
                [
                    "owner",
                    "bucket",
                    "growth used",
                    "now",
                    "baseline",
                    "allowed rise",
                    "opens above",
                    "closes below",
                ],
                [row for o, r in readings.items() for row in _numbers(o, r)],
            )
        )
        window = next((r.data.get("window") for r in readings.values() if r), None)
        ctx.print(
            "Growth used: what each bucket's alert reads now, (now - baseline) /"
            f" allowed rise; it opens above {rules.OPEN_ABOVE:.0%} and closes below"
            f" {rules.CLOSE_BELOW:.0%}, each bucket on its own. No rows keeps every"
            f" alert's state. h/commit: push:main, over the last {settings.RECENT_DAYS}"
            " whole days"
            + (
                f" ({window[0]}..{window[-1]})."
                if isinstance(window, list) and window
                else "."
            )
        )
    counts: Dict[str, int] = {}
    for c in p.changes:
        if c.kind != "unchanged":
            counts[c.kind] = counts.get(c.kind, 0) + 1
    summary = ", ".join(f"{n} {k}" for k, n in counts.items())
    ctx.print(
        f"\nPlan {p.digest()}: "
        + (summary or ("the interval only" if p.writes else "nothing to change"))
        + "."
    )
    return lagging


def _command(args: argparse.Namespace, digest: str, *extra: str) -> str:
    words = ["python3 -m torchci.ci_cost alerts", args.alerts_command]
    words += [shlex.quote(o) for o in sorted(set(getattr(args, "owners", [])))]
    words += extra
    interval = getattr(args, "interval", None)
    if interval is not None and interval != default_interval():
        words.append(f"--interval {_duration(interval)}")
    if getattr(args, "allow_delete", False):
        words.append("--allow-delete")
    words.append(f"--execute --expect-plan {digest}")
    return " ".join(words)


def _rows(ctx: Context, changes: Sequence[Change]) -> None:
    ctx.print(
        _table(
            ["owner", "rule", "change", "paused"],
            [[c.owner, c.uid, c.kind, "yes" if c.paused else "no"] for c in changes],
        )
    )


def _dry_run(ctx: Context, args: argparse.Namespace, p: Plan, *extra: str) -> None:
    ctx.print(
        f"\nDry run: nothing sent to Grafana. To carry out exactly this plan ({p.digest()}):\n  "
        + _command(args, p.digest(), *extra)
    )


# ---------------------------------------------------------------- commands


def cmd_plan(args: argparse.Namespace, ctx: Context) -> int:
    p, inputs = plan_apply(ctx, args.owners, args.interval)
    lagging = _print_apply(ctx, p, inputs)
    refusals = delete_refusals(p)
    refusal = lag_refusal(settings.ALERT_DATABASE, lagging)
    if refusal:
        refusals.append(refusal)
    if refusals:
        ctx.print(f"apply refuses this: {'; '.join(refusals)}.")
    if p.writes:
        args.alerts_command = "apply"
        _dry_run(ctx, args, p)
    return 0


def cmd_apply(args: argparse.Namespace, ctx: Context) -> int:
    p, inputs = plan_apply(ctx, args.owners, args.interval)
    lagging = _print_apply(ctx, p, inputs)
    refusal = lag_refusal(settings.ALERT_DATABASE, lagging)
    if refusal:
        raise CliError(refusal)
    refusals = [] if args.allow_delete else delete_refusals(p)
    if refusals:
        raise CliError(f"{'; '.join(refusals)}. Pass --allow-delete if that is meant")
    if not p.writes:
        return 0
    if not args.execute:
        _dry_run(ctx, args, p)
        return 0
    _check_plan(args, p)
    assert p.payload is not None
    _write(ctx, p.payload)
    ctx.print(f"\nWrote {WHERE}; read back as planned.")
    return 0


def _set_paused(args: argparse.Namespace, ctx: Context, paused: bool) -> int:
    # Only while the sync the rules read is whole and valid, as apply.
    found, _ = read_synced(ctx)
    live, live_rules = _live(ctx)
    if live is None:
        raise CliError(f"no {WHERE} yet: alerts apply creates it")
    owners = sorted(set(args.owners))
    missing = [
        o
        for o in owners
        if _uid(o) not in live_rules or _owner(live_rules[rules.uid(o)]) != o
    ]
    if missing:
        raise CliError(f"no rule in {WHERE} for {', '.join(missing)}")
    # Every rule as read: only the named owners' paused flags change.
    desired = {u: copy.deepcopy(r) for u, r in live_rules.items()}
    changes = []
    for owner in owners:
        r = desired[rules.uid(owner)]
        kind = "unchanged"
        if bool(r.get("isPaused")) != paused:
            r["isPaused"] = paused
            kind = "pause" if paused else "resume"
        changes.append(Change(owner, r["uid"], kind, paused))
    payload = rules.group(list(desired.values()), live["interval"])
    problems = _routing(payload)
    if problems:
        raise CliError(
            "refusing to send rules outside the allowed receiver and labels: "
            + "; ".join(problems)
        )
    p = Plan(args.alerts_command, live, payload, changes, {"synced": found.sha256s()})
    _header(ctx)
    ctx.print()
    _rows(ctx, changes)
    if not p.writes:
        ctx.print(f"\nNothing to change: already {'paused' if paused else 'running'}.")
        return 0
    ctx.print(
        "\nPausing resolves open alerts and stops evaluating (a reset); resuming"
        f" starts fresh, so a bucket still above {rules.OPEN_ABOVE:.0%} fires as a new"
        " alert. A silence mutes without either."
    )
    if not args.execute:
        _dry_run(ctx, args, p)
        return 0
    _check_plan(args, p)
    _write(ctx, payload)
    ctx.print(f"Wrote {WHERE}; read back as planned.")
    return 0


def cmd_pause(args: argparse.Namespace, ctx: Context) -> int:
    return _set_paused(args, ctx, True)


def cmd_resume(args: argparse.Namespace, ctx: Context) -> int:
    return _set_paused(args, ctx, False)


def cmd_teardown(args: argparse.Namespace, ctx: Context) -> int:
    # Only while the sync the rules read is whole and valid, as apply.
    found, _ = read_synced(ctx)
    live, live_rules = _live(ctx)
    _header(ctx)
    if live is None:
        ctx.print(f"No {WHERE}: nothing to delete.")
        return 0
    changes = [
        Change(_owner(r), u, "delete", bool(r.get("isPaused")))
        for u, r in sorted(live_rules.items())
    ]
    p = Plan("teardown", live, None, changes, {"synced": found.sha256s()})
    ctx.print()
    _rows(ctx, changes)
    ctx.print(
        f"\nDeleting {WHERE} resolves open alerts, with no state-history entry;"
        " Grafana keeps deleted rules for 30 days."
    )
    if not args.execute:
        _dry_run(ctx, args, p, "--all")
        return 0
    _check_plan(args, p)
    ctx.grafana.delete_group(settings.ALERT_FOLDER_UID, settings.ALERT_GROUP)
    try:
        back = ctx.grafana.get_group(settings.ALERT_FOLDER_UID, settings.ALERT_GROUP)
    except grafana.GrafanaError as e:
        raise CliError(f"deleted {WHERE}, but reading it back failed ({e})") from None
    if back is not None:
        raise CliError(
            f"deleted {WHERE}, but it still reads back with"
            f" {_n(len(back.get('rules') or []), 'rule')}"
        )
    ctx.print(f"Deleted {WHERE}; it no longer reads back.")
    return 0
