#!/usr/bin/env python3
"""Print a Slack markdown digest of the steps of each active release that can be done now.

A step is listed when it is in the release's current phase, is not done, and every step it
depends on is done. Blocking or overdue steps of the other phases are listed too. When
$RELWATCH_HOME/live.json (written by live.py) is less than a day old, its results replace
the portal's for the steps it covers, and the steps where they differ say so.
"""

import datetime as dt
import json
import os
import sys
import urllib.request
from pathlib import Path


HUD = "https://hud.pytorch.org"
HOME = Path(os.environ.get("RELWATCH_HOME", Path.home() / ".release-watcher"))
STATUS = {
    "blocked": "🔴 blocked",
    "in_progress": "🟡 in progress",
    "todo": "⚪ todo",
    "done": "✅ done",
}


def get(path: str):
    req = urllib.request.Request(
        HUD + path, headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}"}
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def load_live(now: dt.datetime) -> dict:
    try:
        live = json.loads((HOME / "live.json").read_text())
        if now - dt.datetime.fromisoformat(live["checked_at"]) < dt.timedelta(hours=24):
            return live
    except (OSError, ValueError, KeyError):
        pass
    return {}


def merge(step: dict, live: dict) -> dict:
    s = dict(step)
    got = live.get(step["id"])
    if got and got["status"] != step["status"]:
        s["portal_status"] = step["status"]
        s["status"] = got["status"]
        s["evidence"] = {"text": got["evidence"]}
    return s


def line(s: dict, today: dt.date) -> str:
    parts = [f"`{s['id']}` {s['name']}", STATUS.get(s["status"], s["status"])]
    if "portal_status" in s:
        parts.append(f"portal still says {s['portal_status']}")
    if s.get("due") and s["status"] != "done":
        days = (dt.date.fromisoformat(s["due"]) - today).days
        parts.append(f"*overdue {-days}d*" if days < 0 else f"due {s['due']} ({days}d)")
    manual = s.get("manual") or {}
    if manual:
        parts.append("✋ manual")
    text = (s.get("evidence") or {}).get("text") or manual.get("what_to_check")
    if text:
        parts.append(f"_{text[:140]}_")
    return "• " + " · ".join(parts)


def key(s: dict):
    return (
        s["status"] != "blocked",
        s.get("due") or "9999",
        [int(x) for x in s["id"].split(".")],
    )


def split(r: dict, live: dict) -> tuple[list[dict], dict, list[dict], list[dict]]:
    """The phases with live results merged, the current phase, its open steps, and those of them that are ready."""
    phases = [{**p, "steps": [merge(s, live) for s in p["steps"]]} for p in r["phases"]]
    cur = next((p for p in phases if p["name"] == r["phase"]), phases[0])
    done = {s["id"] for p in phases for s in p["steps"] if s["status"] == "done"}
    pending = [
        s
        for s in cur["steps"]
        if s["status"] != "done" and (s.get("manual") or not s.get("informational"))
    ]
    ready = sorted(
        (s for s in pending if set(s.get("depends_on") or []) <= done), key=key
    )
    return phases, cur, pending, ready


def ready_steps(r: dict, live: dict) -> list[dict]:
    return split(r, live)[3]


def release(version: str, today: dt.date, live: dict) -> list[str]:
    r = get(f"/api/authed/releases/{version}")
    phases, cur, pending, ready = split(r, live)
    st = r["stats"]
    head = (
        f"*{version}* ({r['type']}) · phase {cur['id']}/{len(phases)} *{cur['name']}*"
        f" · {st['done']}/{st['total']} done"
    )
    if st.get("next_milestone"):
        m = st["next_milestone"]
        days = (dt.date.fromisoformat(m["date"]) - today).days
        head += f" · next: {m['name']} {m['date']} ({days}d)"
    out = [head, f"<{HUD}/release/{version}|Release board>"]

    out.append(
        f"*Ready to complete now ({len(ready)}):*"
        if ready
        else "_Nothing ready to complete in this phase._"
    )
    out += [line(s, today) for s in ready]
    if len(pending) > len(ready):
        out.append(
            f"_{len(pending) - len(ready)} more in this phase wait on other steps._"
        )

    elsewhere = [
        s
        for p in phases
        if p is not cur
        for s in p["steps"]
        if s["status"] != "done"
        and (
            s["blocking"] or (s.get("due") and dt.date.fromisoformat(s["due"]) < today)
        )
    ]
    if elsewhere:
        out.append("*Blocking or overdue in other phases:*")
        out += [line(s, today) for s in sorted(elsewhere, key=key)]

    newly_done = [
        s
        for p in phases
        for s in p["steps"]
        if s.get("portal_status") and s["status"] == "done"
    ]
    if newly_done:
        out.append("*Done since the portal's last check:*")
        out += [line(s, today) for s in sorted(newly_done, key=key)]
    return out


def main() -> int:
    now = dt.datetime.now(dt.timezone.utc)
    today = now.date()
    live = load_live(now)
    active = [r["version"] for r in get("/api/authed/releases").get("active", [])]
    title = f"*Daily release digest · {today}*"
    if live:
        title += f" · live check {live['checked_at'][11:16]} UTC"
    lines = [title]
    errors = live.get("errors", {})
    failed = [v for v in ["*", *active] if v in errors]
    if failed:
        lines.append(
            f"_The live check had errors ({', '.join(sorted({m.split(':')[0] for v in failed for m in errors[v]}))});"
            " the portal's state is shown where it has no result._"
        )
    if not active:
        lines.append("No active releases.")
    for v in active:
        lines.append("")
        lines += release(v, today, live.get("releases", {}).get(v, {}))
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
