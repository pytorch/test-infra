"""The growth alert rules: one Grafana rule per alerted owner, rendered from
settings alone, so the same settings give the same bytes.

Each rule's SQL is fixed text: the owner's name is its only per-owner part,
and it reads every config value (baselines, growth, alerts.attribution, the
runner-label buckets) from the latest sync of ALERT_DATABASE.cost_config at
each evaluation. A sync never changes a rule, so it never resets an alert.
What Grafana hashes into a rule's state (the SQL, title, labels, receiver,
noData and execErr states, paused flag) resets it when it changes;
annotations and the group's interval don't.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from torchci.ci_cost import buckets, mirror, settings


# Grafana's limit on rule UIDs.
MAX_UID = 40
# alerting-infra strips these from summaries and descriptions.
STRIPPED = set("<>\"'&")
# The query, its last value, the condition on it, and the detail query.
QUERY, VALUE, CONDITION, DETAIL = "A", "B", "C", "D"
# Opens above, closes below (the condition's unloadEvaluator).
OPEN_ABOVE, CLOSE_BELOW = 1, 0.8
# What Grafana adds to every query model it stores.
MODEL_DEFAULTS = {"intervalMs": 1000, "maxDataPoints": 43200}
# The final SELECT's columns: the rule query's (A), and the detail query's (D).
COLUMNS = "who AS owner, bucket, growth_used"
DETAIL_COLUMNS = COLUMNS + ", detail, data"
# data's version ("v").
DATA_VERSION = 1
# One bucket in data.
STATS_TYPE = (
    "Tuple(growth_pct Nullable(Float64), baseline Nullable(Float64),"
    " allowance Nullable(Float64), floor Nullable(Bool),"
    " open_above Nullable(Float64), close_below Nullable(Float64),"
    " current Nullable(Float64), growth_used Float64)"
)

# Two rows (owner, bucket, growth_used), one per elastic bucket, or none; the
# detail query adds detail and data. Rendered with str.format (the SQL has no
# braces of its own); its first line names it, as sources' queries are named.
# Only {who} differs between owners, and {columns} between A and D.
RULE_SQL = """-- ci_cost:growth_rule
-- A growth alert rule's queries, written by python3 -m torchci.ci_cost alerts apply (test-infra tools/torchci/ci_cost/rules.py).
-- Any edit to this text resets the rule's state.
-- Two rows, one per elastic bucket, or none. The rule query (A) returns owner, bucket (elastic_cpu or elastic_gpu) and
--   growth_used = (current - baseline) / max(growth x baseline, floor), current being push:main runner-hours per main
--   push over the {days} whole days ending at the last whole day. The detail query (D), the same text but for its final
--   SELECT, adds detail (the bucket's numbers in words) and data (both buckets' as JSON).
-- Every config value is data: baselines, growth, alerts.attribution and the runner-label buckets come from the
--   latest sync in {db}.cost_config (python3 -m torchci.ci_cost sync), so a sync never changes this text.
-- No rows (NoData: the alerts keep their state) unless that sync is whole and valid: exactly one {og} and one {rlb}
--   at the single latest synced_at, one git_sha, json hashing to its sha256, versions {og_version} and {rlb_version}, the repo, a
--   known attribution, owners and labels, and nothing check refuses in what the rules read (owner names, growths,
--   elastic baselines, label entries, scale-config prefixes). A bucket whose growth is null, or both of an owner the sync
--   lacks, then return 0, which closes that alert. Otherwise also no rows unless the owner's entry names both elastic
--   growths (whole JSON numbers or null) and a baseline (a JSON number) for each one not null, ci.test_cost is fresh
--   with {days} whole days, and main had pushes. Never one row: the guards hold for both or neither.
-- Runner labels go to buckets as capacity.ts reads them: the one label without self-hosted; an exact match; else,
--   without its longest scale-config prefix, a scale_config label; else fixed.
-- enable_analyzer: the old analyzer copies each WITH entry into every later subquery and takes far longer.
WITH
  {who} AS who,
  {days} AS n,
  {max_lag} AS max_lag,
  {cpu_floor} AS cpu_floor,
  {gpu_floor} AS gpu_floor,
  -- The latest sync, read once: its two files counted and checked, their bytes, and when (ISO 8601, UTC) and from which commit.
  (SELECT (
      countIf(file = '{og}'),
      countIf(file = '{rlb}'),
      uniqExact(git_sha),
      countIf(file IN ('{og}', '{rlb}') AND lower(hex(SHA256(json))) = sha256),
      anyIf(json, file = '{og}'),
      anyIf(json, file = '{rlb}'),
      formatDateTime(max(synced_at), '%Y-%m-%dT%H:%i:%S.%fZ', 'UTC'),
      any(git_sha))
   FROM {db}.cost_config
   WHERE synced_at = (SELECT max(synced_at) FROM {db}.cost_config)) AS synced,
  tupleElement(synced, 5) AS og_json,
  tupleElement(synced, 6) AS rlb_json,
  -- Each file parsed once. Numbers are Nullable: a missing one reads as NULL, not 0. growth_pct is a map, so a key's
  -- presence is checked apart from its value (an explicit null is valid: not alerted). JSONExtract coerces a string
  -- such as "25" to a number and reads "abc" as NULL, so the numbers used are also checked to be JSON numbers.
  JSONExtract(og_json, 'Tuple(version Nullable(UInt32), alerts Tuple(attribution Nullable(String)),
    owners Map(String, Tuple(growth_pct Map(String, Nullable(Float64)),
      baseline Tuple(occupancy Tuple(elastic_cpu Nullable(Float64), elastic_gpu Nullable(Float64)),
        test_ratio Tuple(elastic_cpu Nullable(Float64), elastic_gpu Nullable(Float64))))))') AS og,
  JSONExtract(rlb_json, 'Tuple(version Nullable(UInt32), prefixes Tuple(scale_config Array(String)),
    labels Map(String, Tuple(bucket String, source String)))') AS rlb,
  og.alerts.attribution AS attr,
  og.owners AS entries,
  rlb.labels AS m,
  -- Longest first, as capacity.ts tries them.
  arraySort(p -> -length(p), rlb.prefixes.scale_config) AS prefixes,
  tupleElement(synced, 1) = 1 AND tupleElement(synced, 2) = 1 AND tupleElement(synced, 3) = 1
    AND tupleElement(synced, 4) = 2 AND og.version = {og_version} AND rlb.version = {rlb_version}
    AND JSONType(og_json, 'version') IN ('Int64', 'UInt64')
    AND JSONType(rlb_json, 'version') IN ('Int64', 'UInt64')
    AND JSONExtractString(og_json, 'repo') = {repo} AND attr IN ({attributions})
    -- As config.parse checks every owner: a unique name without outer spaces, exactly the growth keys, each growth
    --   null or a whole percent from 0 to {max_growth}, and each elastic baseline finite and >= 0.
    AND length(entries) > 0 AND length(arrayDistinct(mapKeys(entries))) = length(entries)
    AND arrayAll(k -> k != '' AND NOT match(k, '^[[:space:]]|[[:space:]]$'), mapKeys(entries))
    AND arrayAll(e -> arraySort(mapKeys(e.growth_pct)) = [{growth_keys}]
      AND arrayAll(g -> ifNull(g >= 0 AND g <= {max_growth} AND g = floor(g), true), mapValues(e.growth_pct))
      AND arrayAll(x -> ifNull(isFinite(x) AND x >= 0, true), [e.baseline.occupancy.elastic_cpu,
        e.baseline.occupancy.elastic_gpu, e.baseline.test_ratio.elastic_cpu, e.baseline.test_ratio.elastic_gpu]),
      mapValues(entries))
    --   (JSONExtract reads "25" as 25, and "abc" as NULL: so each growth is also a whole JSON number or null, and each
    --   elastic baseline a JSON number.)
    AND arrayAll(o -> arrayAll(k -> JSONType(og_json, 'owners', o, 'growth_pct', k) IN ('Int64', 'UInt64', 'Null'),
        [{growth_keys}])
      AND arrayAll(a -> arrayAll(k -> JSONType(og_json, 'owners', o, 'baseline', a, k) IN ('Int64', 'UInt64', 'Double'),
        [{elastic}]), [{attributions}]),
      mapKeys(entries))
    -- As buckets.schema_problems checks the map: unique labels, each one runner label with a bucket and source
    --   capacity.ts reads (it would read any other entry as unmapped), and the prefixes non-empty JSON strings.
    AND length(m) > 0 AND length(arrayDistinct(mapKeys(m))) = length(m)
    AND arrayAll(k -> k NOT IN ('', 'self-hosted') AND position(k, ',') = 0, mapKeys(m))
    AND arrayAll(v -> v.bucket IN ({buckets}) AND v.source IN ({sources}), mapValues(m))
    AND JSONType(rlb_json, 'prefixes', 'scale_config') = 'Array'
    -- (synced is Nullable, and an Array can't be.)
    AND arrayAll(p -> startsWith(p, '"') AND p != '""',
      JSONExtractArrayRaw(ifNull(rlb_json, ''), 'prefixes', 'scale_config'))
    AS config_ok,
  -- The owner's entry: a missing owner reads as an empty growth map, so not alerted.
  mapContains(entries, who) AS present,
  entries[who].growth_pct AS growth,
  growth['elastic_cpu'] AS cpu_growth,
  growth['elastic_gpu'] AS gpu_growth,
  if(attr = 'test_ratio', entries[who].baseline.test_ratio, entries[who].baseline.occupancy) AS b,
  isNotNull(cpu_growth) OR isNotNull(gpu_growth) AS alerted,
  mapContains(growth, 'elastic_cpu') AND mapContains(growth, 'elastic_gpu')
    AND (isNull(cpu_growth) OR isNotNull(b.elastic_cpu))
    AND (isNull(gpu_growth) OR isNotNull(b.elastic_gpu))
    -- JSONType is an Enum: compare with IN (has() against strings never matches).
    AND JSONType(og_json, 'owners', who, 'growth_pct', 'elastic_cpu') IN ('Int64', 'UInt64', 'Null')
    AND JSONType(og_json, 'owners', who, 'growth_pct', 'elastic_gpu') IN ('Int64', 'UInt64', 'Null')
    AND (isNull(cpu_growth)
      OR JSONType(og_json, 'owners', who, 'baseline', attr, 'elastic_cpu') IN ('Int64', 'UInt64', 'Double'))
    AND (isNull(gpu_growth)
      OR JSONType(og_json, 'owners', who, 'baseline', attr, 'elastic_gpu') IN ('Int64', 'UInt64', 'Double'))
    AS entry_ok,
  latest AS (
    SELECT day, max(computed_at) AS c FROM ci.test_cost
    WHERE repo = {repo} AND day >= today() - (n + max_lag + 1) GROUP BY day
  ),
  (SELECT maxIf(day, c >= toDateTime(day, 'UTC') + INTERVAL {filling} HOUR) FROM latest) AS last_whole,
  (SELECT countIf(day > last_whole - n AND day <= last_whole AND c >= toDateTime(day, 'UTC') + INTERVAL {filling} HOUR)
   FROM latest) AS whole_days,
  (SELECT sum(p) FROM (
     SELECT toDate(head_commit.timestamp) AS day, uniqExact(head_commit.id) AS p FROM default.push
     PREWHERE head_commit.timestamp >= last_whole - n + 1 AND head_commit.timestamp < last_whole + 1
     WHERE repository.full_name = {repo} AND ref IN ('refs/heads/main', 'refs/heads/master') AND NOT deleted
     GROUP BY day)) AS pushes,
  whole_days = n AND pushes > 0 AND last_whole >= today() - max_lag AS data_ok,
  -- The window, for detail and data.
  assumeNotNull(last_whole) AS last_day,
  last_day - n + 1 AS first_day,
  concat(formatDateTime(first_day, '%b '), toString(toDayOfMonth(first_day)), '-',
    if(toMonth(first_day) = toMonth(last_day), '', formatDateTime(last_day, '%b ')),
    toString(toDayOfMonth(last_day))) AS span,
  files AS (SELECT file, length(owners) AS k FROM ci.owners FINAL WHERE repo = {repo} AND has(owners, who)),
  hours AS (
    SELECT c.bucket AS bucket, sum(c.ms / f.k) / 3600000 AS h
    FROM (
      SELECT test_file, arrayFilter(x -> x != 'self-hosted', runner_labels) AS ls, if(length(ls) = 1, ls[1], '') AS key,
        arrayFirst(p -> startsWith(key, p), prefixes) AS prefix, substring(key, length(prefix) + 1) AS base,
        multiIf(
          mapContains(m, key), m[key].bucket,
          prefix != '' AND mapContains(m, base) AND m[base].source = 'scale_config', m[base].bucket,
          'fixed') AS bucket,
        sum(if(attr = 'test_ratio', test_ratio_runner_milliseconds, occupancy_runner_milliseconds)) AS ms
      FROM ci.test_cost
      WHERE repo = {repo} AND day > last_whole - n AND day <= last_whole AND trigger = {main}
        AND (day, computed_at) IN (SELECT day, c FROM latest) AND test_file IN (SELECT file FROM files)
      GROUP BY test_file, ls HAVING ms > 0
    ) AS c
    INNER JOIN files AS f ON f.file = c.test_file
    GROUP BY bucket
  )
SELECT {columns}
FROM (
  -- data: both buckets as JSON, the same on each row.
  SELECT *,
    toJSONString(CAST(({data_version}, who, attr, [toString(first_day), toString(last_day)],
        JSONExtract(ifNull(og_json, ''), 'owners', who, 'window', 'Array(String)'),
        (tupleElement(synced, 7), tupleElement(synced, 8)),
        anyIf(stats, bucket = 'elastic_cpu') OVER (), anyIf(stats, bucket = 'elastic_gpu') OVER ()),
      'Tuple(v UInt8, owner String, attribution String, window Array(String), baseline_window Array(String),
        sync Tuple(synced_at String, git_sha String), elastic_cpu {stats}, elastic_gpu {stats})')) AS data
  FROM (
    -- Each bucket: allowance = max(growth x baseline, floor), opening above baseline + {open_k} x allowance and
    --   closing below baseline + {close_k} x allowance; growth_used is 0 when growth is null.
    SELECT k.1 AS bucket, k.2 AS g, k.3 AS base, k.4 AS fl, k.5 AS cur,
      if(isNull(g), NULL, greatest(g / 100 * base, fl)) AS allowance,
      base + {open_k} * allowance AS open_above,
      base + {close_k} * allowance AS close_below,
      toFloat64(ifNull(if(isNull(g), 0, (cur - base) / allowance), 0)) AS growth_used,
      CAST((g, round(base, 4), round(allowance, 4), g / 100 * base < fl, round(open_above, 4), round(close_below, 4),
          if(isFinite(cur), round(cur, 4), NULL), round(growth_used, 4)), '{stats}') AS stats,
      -- In words, ASCII without the characters alerting-infra strips from annotations.
      concat(
        if(isNull(g), if(present, 'not alerted (growth null); ', 'not alerted (owner not in the sync); '), ''),
        if(isFinite(cur), toDecimalString(cur, 2), 'n/a'), ' h/commit over ', span,
        if(isNull(g),
          if(isNull(base), '', concat(', baseline ', toDecimalString(assumeNotNull(base), 2))),
          concat(' vs open line ', toDecimalString(assumeNotNull(open_above), 2),
            ' (baseline ', toDecimalString(assumeNotNull(base), 2), ' + ', toDecimalString(assumeNotNull(allowance), 2),
            if(assumeNotNull(g / 100 * base < fl), ' floor', concat(' = ', toString(toUInt16(assumeNotNull(g))), '%')),
            '), closes below ', toDecimalString(assumeNotNull(close_below), 2)))) AS detail
    FROM (
      SELECT arrayJoin([
          ('elastic_cpu', cpu_growth, b.elastic_cpu, cpu_floor, ifNull(hp.cpu, nan)),
          ('elastic_gpu', gpu_growth, b.elastic_gpu, gpu_floor, ifNull(hp.gpu, nan))]) AS k
      FROM (
        SELECT sumIf(h, bucket = 'elastic_cpu') / pushes AS cpu, sumIf(h, bucket = 'elastic_gpu') / pushes AS gpu
        FROM hours
      ) AS hp
    )
  )
)
WHERE config_ok AND (NOT present OR entry_ok) AND (NOT alerted OR data_ok)
ORDER BY bucket
SETTINGS enable_analyzer = 1, max_threads = 8, max_execution_time = 60, max_memory_usage = 2000000000
"""


def uid(owner: str) -> str:
    """The owner's rule UID: the prefix and the owner's name lowercased, each
    run of characters other than [a-z0-9_] as one '-', MAX_UID at most.
    Owners can share one (callers refuse that)."""
    slug = re.sub(r"[^a-z0-9_]+", "-", owner.lower()).strip("-")
    if not slug:
        raise ValueError(f"owner {owner!r} has no letters or digits for a rule UID")
    return (settings.ALERT_UID_PREFIX + slug)[:MAX_UID].rstrip("-")


def labels(owner: str) -> Dict[str, str]:
    return {"owner": owner, **settings.ALERT_LABELS}


def literal(text: str) -> str:
    """A ClickHouse string literal."""
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _list(values: Any) -> str:
    return ", ".join(literal(v) for v in values)


def rule_sql(owner: str, detail: bool = False) -> str:
    """The owner's rule query (A), or with detail its detail query (D): the
    same text but for the final SELECT's columns."""
    return RULE_SQL.format(
        columns=DETAIL_COLUMNS if detail else COLUMNS,
        who=literal(owner),
        db=settings.ALERT_DATABASE,
        og=mirror.OWNER_GROWTH,
        rlb=mirror.RUNNER_LABEL_BUCKETS,
        og_version=settings.OWNER_GROWTH_VERSION,
        rlb_version=buckets.VERSION,
        attributions=_list(settings.ATTRIBUTIONS),
        buckets=_list(buckets.BUCKETS),
        sources=_list(buckets.READ_SOURCES),
        growth_keys=_list(sorted(settings.BUCKETS)),
        elastic=_list(settings.ELASTIC),
        max_growth=settings.MAX_GROWTH_PCT,
        days=settings.RECENT_DAYS,
        max_lag=settings.ALERT_MAX_LAG_DAYS,
        cpu_floor=repr(float(settings.ALERT_FLOORS["elastic_cpu"])),
        gpu_floor=repr(float(settings.ALERT_FLOORS["elastic_gpu"])),
        repo=literal(settings.REPO),
        main=literal(settings.MAIN),
        filling=settings.FILLING_HOURS,
        open_k=OPEN_ABOVE,
        close_k=CLOSE_BELOW,
        data_version=DATA_VERSION,
        stats=STATS_TYPE,
    )


def rule_annotations(owner: str) -> Dict[str, str]:
    """Stable text and templates only: the numbers come from the queries at
    each evaluation (the detail query's detail and data labels), as a sync
    changes them without touching the rule. The owner comes from its label."""
    b, d = f"$values.{VALUE}", f"$values.{DETAIL}"
    return {
        "Team": "pytorch-dev-infra",
        "Priority": "P3",
        "summary": (
            "{{ $labels.owner }} {{ if eq $labels.bucket `elastic_cpu` }}elastic CPU"
            "{{ else if eq $labels.bucket `elastic_gpu` }}elastic GPU"
            "{{ else }}{{ $labels.bucket }}{{ end }}: growth used"
            f" {{{{ humanizePercentage {b}.Value }}}}; {{{{ with {d} }}}}"
            # D read another sync or window than A: its words would not match.
            f"{{{{ if eq (printf `%.4f` .Value) (printf `%.4f` {b}.Value) }}}}"
            "{{ .Labels.detail }}{{ else }}details changed during evaluation{{ end }}"
            "{{ else }}details unavailable{{ end }}"
        ),
        "description": (
            "Growth used = (current - baseline) / max(growth x baseline, floor): the"
            " rise over the baseline as a share of the rise allowed, current being"
            " push:main runner-hours per push to main over the last"
            f" {settings.RECENT_DAYS} whole days. There is one alert per owner and"
            f" elastic bucket (CPU, GPU), opening above {OPEN_ABOVE:.0%} and closing"
            f" below {CLOSE_BELOW:.0%} on its own; a bucket not alerted (growth null)"
            " reads 0%. The baselines,"
            " growth and attribution are the latest sync of ci_cost/owner-growth.json"
            f" in {settings.ALERT_DATABASE}.cost_config; to see them: python3 -m"
            " torchci.ci_cost show {{ $labels.owner }}, from test-infra/tools. The"
            " runbook link opens the Growth tab."
        ),
        "runbook_url": f"{settings.HUD_GROWTH_URL}?{urlencode({'owner': owner})}",
        # Both buckets as JSON (the detail query's data), for the Issue bot.
        "ci_cost_data": f"{{{{ with {d} }}}}{{{{ .Labels.data }}}}{{{{ end }}}}",
    }


def _sql_query(ref_id: str, sql: str) -> Dict[str, Any]:
    ds = settings.ALERT_DATASOURCE_UID
    return {
        "refId": ref_id,
        "queryType": "table",
        "relativeTimeRange": {"from": 600, "to": 0},
        "datasourceUid": ds,
        "model": {
            "datasource": {"type": "grafana-clickhouse-datasource", "uid": ds},
            "editorType": "sql",
            "format": 1,
            **MODEL_DEFAULTS,
            "queryType": "table",
            "rawSql": sql,
            "refId": ref_id,
        },
    }


def rule(owner: str, paused: bool = False) -> Dict[str, Any]:
    """The owner's rule as the provisioning API takes it: one instance per
    elastic bucket (A's rows), each with its own hysteresis (B, C). D feeds
    the annotations, matched to each instance by owner and bucket; an empty
    or failed D makes the whole rule NoData (every alert keeps its state)."""
    expr = {"type": "__expr__", "uid": "__expr__"}
    return {
        "uid": uid(owner),
        "title": f"Growth: {owner} push:main h/commit above baseline",
        "condition": CONDITION,
        "data": [
            _sql_query(QUERY, rule_sql(owner)),
            {
                "refId": VALUE,
                "queryType": "expression",
                "relativeTimeRange": {"from": 0, "to": 0},
                "datasourceUid": "__expr__",
                "model": {
                    "datasource": expr,
                    "expression": QUERY,
                    **MODEL_DEFAULTS,
                    "reducer": "last",
                    "refId": VALUE,
                    "type": "reduce",
                },
            },
            {
                "refId": CONDITION,
                "queryType": "",
                "relativeTimeRange": {"from": 0, "to": 0},
                "datasourceUid": "__expr__",
                "model": {
                    "conditions": [
                        {
                            "evaluator": {"params": [OPEN_ABOVE], "type": "gt"},
                            "unloadEvaluator": {"params": [CLOSE_BELOW], "type": "lt"},
                        }
                    ],
                    "datasource": expr,
                    "expression": VALUE,
                    **MODEL_DEFAULTS,
                    "refId": CONDITION,
                    "type": "threshold",
                },
            },
            _sql_query(DETAIL, rule_sql(owner, detail=True)),
        ],
        "noDataState": "KeepLast",
        "execErrState": "KeepLast",
        "for": "0s",
        "labels": labels(owner),
        "annotations": rule_annotations(owner),
        "isPaused": paused,
        "notification_settings": {
            "receiver": settings.ALERT_RECEIVER,
            # One notification per owner, with each firing (or just resolved)
            # bucket; each one's ci_cost_data has both buckets' numbers.
            "group_by": ["grafana_folder", "alertname"],
            "repeat_interval": settings.ALERT_REPEAT_INTERVAL,
        },
    }


def group(rules: List[Dict[str, Any]], interval_s: int) -> Dict[str, Any]:
    """The group as the provisioning API takes it, rules by UID."""
    return {
        "title": settings.ALERT_GROUP,
        "folderUid": settings.ALERT_FOLDER_UID,
        "interval": interval_s,
        "rules": sorted(rules, key=lambda r: r["uid"]),
    }


# ------------------------------------------------------- comparing rules

_UNITS = {"y": 365 * 86400, "w": 7 * 86400, "d": 86400, "h": 3600, "m": 60, "s": 1}
_DURATION = re.compile(r"(\d+)(ms|[ywdhms])")


def seconds(text: Optional[str]) -> float:
    """A Prometheus duration (5m, 24h, 1d, 1h30m) in seconds; none is 0."""
    if text in (None, "", "0"):
        return 0.0
    parts = _DURATION.findall(str(text))
    if "".join(n + u for n, u in parts) != text:
        raise ValueError(f"not a duration: {text!r}")
    return float(sum(int(n) * (0.001 if u == "ms" else _UNITS[u]) for n, u in parts))


def _query(q: Dict[str, Any]) -> Dict[str, Any]:
    span = q.get("relativeTimeRange") or {}
    return {
        "refId": q.get("refId"),
        "queryType": q.get("queryType") or "",
        "relativeTimeRange": {"from": span.get("from", 0), "to": span.get("to", 0)},
        "datasourceUid": q.get("datasourceUid"),
        "model": {**MODEL_DEFAULTS, "refId": q.get("refId"), **(q.get("model") or {})},
    }


_ROUTING_DURATIONS = ("group_wait", "group_interval", "repeat_interval")


def normalize(r: Dict[str, Any]) -> Dict[str, Any]:
    """A rule's fields as Grafana stores them, with its defaults filled in and
    durations in seconds; server bookkeeping (id, updated, provenance, folder,
    group) left out."""
    ns = r.get("notification_settings")
    if ns is not None:
        ns = {
            k: seconds(v) if k in _ROUTING_DURATIONS else v
            for k, v in ns.items()
            if v not in (None, "", [])
        }
    return {
        "uid": r.get("uid"),
        "title": r.get("title"),
        "condition": r.get("condition"),
        "data": [_query(q) for q in r.get("data") or []],
        "noDataState": r.get("noDataState"),
        "execErrState": r.get("execErrState"),
        "for": seconds(r.get("for")),
        "keep_firing_for": seconds(r.get("keep_firing_for")),
        "labels": r.get("labels") or {},
        "annotations": r.get("annotations") or {},
        "isPaused": bool(r.get("isPaused")),
        "notification_settings": ns,
        "record": r.get("record"),
        "missingSeriesEvalsToResolve": r.get("missingSeriesEvalsToResolve"),
    }


def differences(old: Dict[str, Any], new: Dict[str, Any]) -> List[str]:
    """The fields that differ, as Grafana would store them."""
    a, b = normalize(old), normalize(new)
    return [k for k in a if a[k] != b[k]]


def change(old: Dict[str, Any], new: Dict[str, Any]) -> Optional[str]:
    """How replacing old with new acts on the alert: None (no change), SAFE
    update (annotations only: state kept), pause or resume, or RESETS STATE."""
    fields = differences(old, new)
    if not fields:
        return None
    if fields == ["annotations"]:
        return "SAFE update"
    if fields == ["isPaused"]:
        return "pause" if new.get("isPaused") else "resume"
    return "RESETS STATE"


def routing_problems(r: Dict[str, Any]) -> List[str]:
    """Why the rule could notify outside the allowlist: another receiver, or
    labels other than ALERT_LABELS' (which keep a rule that lost its receiver
    off production routes)."""
    problems = []
    receiver = (r.get("notification_settings") or {}).get("receiver")
    if receiver != settings.ALERT_RECEIVER:
        problems.append(f"receiver {receiver!r}, not {settings.ALERT_RECEIVER!r}")
    got = r.get("labels") or {}
    for k, v in settings.ALERT_LABELS.items():
        if got.get(k) != v:
            problems.append(f"label {k}={got.get(k)!r}, not {v!r}")
    extra = sorted(set(got) - set(settings.ALERT_LABELS) - {"owner"})
    if extra:
        problems.append(f"labels {', '.join(extra)} aren't allowed")
    return problems
