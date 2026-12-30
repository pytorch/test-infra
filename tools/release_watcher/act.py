#!/usr/bin/env python3
"""Prepare, and with AUTO_PUBLISH=1 open, the artifacts of the release steps that are ready.

This starts with the branch cut: a minor release is acted on once its release branch
exists in pytorch/pytorch (step 1.8 then counts as done, before the portal sees it).

For each ready step (see digest.py) that has an artifact here and was not handled yet, the
GitHub and dev-discuss context its skill needs is fetched into $RELWATCH_HOME/act/<release>-<step>/,
and `claude -p` with the release-artifacts agent drafts it from there: the agent reads and
drafts only, and says when the step is not ready for its artifact yet. This script then
opens the issue (AUTO_PUBLISH=1, and no issue with that title exists yet) or leaves the
draft, and prints a Slack markdown line for each step it handled. dev-discuss posts are
always left as drafts for a person to post. State is kept in $RELWATCH_HOME/acted.json.
"""

import datetime as dt
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import digest


REPO = Path(__file__).resolve().parents[2]
HOME = Path(os.environ.get("RELWATCH_HOME", Path.home() / ".release-watcher"))
DEV_DISCUSS = "https://dev-discuss.pytorch.org"
ANNOUNCEMENTS = f"{DEV_DISCUSS}/c/release-announcements/27"
RETRY = dt.timedelta(hours=20)
ISSUE_TITLES = {"1.6": "Release Tracker", "2.7": "validation"}
ACTIONS = {
    "1.6": "issue",
    "2.7": "issue",
    "1.13": "post",
    "1.14": "post",
    "2.15": "post",
    "3.10": "post",
    "4.7": "post",
}
RESULT_SPEC = """Write your result to {dir}/result.json and nothing else there, as one of:
{{"action": "issue", "repo": "pytorch/pytorch", "title": "...", "labels": ["..."], "body_file": "body.md"}}
{{"action": "post", "title": "...", "body_file": "body.md"}}
{{"action": "skip", "reason": "..."}}
with body_file written next to it. Choose skip, with the reason, when the step's skill
needs something that does not exist yet (for example an announcement or branch it is built
from) or when the artifact already exists in the context files."""


def get_json(url: str, github: bool = False):
    headers = {"Accept": "application/json"}
    if github:
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    with urllib.request.urlopen(
        urllib.request.Request(url, headers=headers), timeout=60
    ) as r:
        return json.load(r)


def search_issues(query: str, limit: int = 5) -> list[dict]:
    q = urllib.parse.quote(f"repo:pytorch/pytorch is:issue {query}")
    found = get_json(
        f"https://api.github.com/search/issues?q={q}&sort=created&order=desc&per_page={limit}",
        github=True,
    )
    return [
        {
            k: i[k]
            for k in ("number", "title", "state", "html_url", "created_at", "body")
        }
        for i in found["items"]
    ]


def announcements(versions: list[str]) -> list[dict]:
    topics = []
    for page in range(4):
        topics += get_json(f"{ANNOUNCEMENTS}.json?page={page}")["topic_list"]["topics"]
    out = []
    for t in topics:
        entry = {
            "title": t["title"],
            "url": f"{DEV_DISCUSS}/t/{t['slug']}/{t['id']}",
            "created_at": t["created_at"],
        }
        if any(v in t["title"] for v in versions):
            post = get_json(f"{DEV_DISCUSS}/t/{t['id']}.json")["post_stream"]["posts"][
                0
            ]
            entry["text"] = re.sub(r"<[^>]+>", "", post["cooked"])
        out.append(entry)
    return out


def previous_minor(version: str) -> str:
    major, minor = version.split(".")[:2]
    return f"{major}.{int(minor) - 1}"


def gather(version: str, step: dict, release: dict, workdir: Path) -> list[str]:
    minor = ".".join(version.split(".")[:2])
    files = {
        "release.json": release,
        "step.json": step,
        "announcements.json": announcements([minor, previous_minor(version)]),
    }
    if step["id"] in ISSUE_TITLES:
        word = ISSUE_TITLES[step["id"]]
        files["issues.json"] = search_issues(f'in:title "{word}"', 8)
    for name, data in files.items():
        (workdir / name).write_text(json.dumps(data, indent=1))
    return list(files)


def draft(version: str, step: dict, workdir: Path, files: list[str]) -> dict:
    (workdir / "result.json").unlink(missing_ok=True)
    branch = json.loads((workdir / "release.json").read_text())["branch"]
    prompt = (
        f"Use the release-artifacts agent to prepare the artifact of step {step['id']}"
        f" ({step['name']}) of PyTorch {version}.\n"
        "GitHub and dev-discuss may be unreachable from this session, so their data was"
        f" fetched into {workdir}: {', '.join(files)}. release.json is the release portal's"
        " view of the release, updated with the results of checks run since its last"
        f" refresh: the release branch {branch} exists in pytorch/pytorch now;"
        " announcements.json lists the Release Announcements posts of dev-discuss, with"
        " the text of the ones about this release and the previous one;"
        " issues.json, when present, has the recent issues of this kind in pytorch/pytorch.\n"
        f"The release config is release/portal/config/releases/{version}.yml in this"
        " repository. Draft only: do not publish, post, push or comment.\n"
        + RESULT_SPEC.format(dir=workdir)
    )
    subprocess.run(
        [
            *("timeout", "1800", "claude", "-p", prompt),
            *("--allowedTools", "Task", "Read", "Grep", "Glob", f"Write({workdir}/**)"),
            *("--disallowedTools", "Edit", "NotebookEdit", "WebFetch"),
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    try:
        return json.loads((workdir / "result.json").read_text())
    except (OSError, ValueError):
        return {"action": "skip", "reason": "the agent wrote no result"}


def branch_exists(branch: str) -> bool:
    try:
        get_json(
            f"https://api.github.com/repos/pytorch/pytorch/branches/{urllib.parse.quote(branch, safe='')}",
            github=True,
        )
        return True
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return False
        raise


def issue_exists(repo: str, title: str) -> str | None:
    q = urllib.parse.quote(f'repo:{repo} is:issue in:title "{title}"')
    found = get_json(f"https://api.github.com/search/issues?q={q}", github=True)
    return next(
        (i["html_url"] for i in found["items"] if i["title"].strip() == title.strip()),
        None,
    )


def open_issue(result: dict, body: Path) -> str:
    cmd = [
        "gh",
        "issue",
        "create",
        "--repo",
        result["repo"],
        "--title",
        result["title"],
    ]
    for label in result.get("labels", []):
        cmd += ["--label", label]
    out = subprocess.run(
        [*cmd, "--body-file", str(body)],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "GH_TOKEN": os.environ["GITHUB_TOKEN"]},
    )
    return out.stdout.strip().splitlines()[-1]


def main() -> int:
    publish = os.environ.get("AUTO_PUBLISH") == "1"
    only = set(sys.argv[1:])
    now = dt.datetime.now(dt.timezone.utc)
    state_file = HOME / "acted.json"
    try:
        state = json.loads(state_file.read_text())
    except (OSError, ValueError):
        state = {}
    live = digest.load_live(now)
    messages = []
    for version in [r["version"] for r in digest.get("/api/authed/releases")["active"]]:
        release = digest.get(f"/api/authed/releases/{version}")
        if release["type"] != "minor" or not branch_exists(release["branch"]):
            continue
        observed = dict(live.get("releases", {}).get(version, {}))
        observed["1.8"] = {
            "status": "done",
            "evidence": f"branch {release['branch']} exists in pytorch/pytorch",
        }
        current = {**release, "phases": digest.split(release, observed)[0]}
        for step in digest.ready_steps(release, observed):
            key = f"{version}:{step['id']}"
            if step["id"] not in ACTIONS or (only and key not in only):
                continue
            seen = state.get(key, {})
            if seen.get("status") in ("published", "drafted"):
                continue
            if (
                not only
                and seen.get("status") == "skipped"
                and now - dt.datetime.fromisoformat(seen["date"]) < RETRY
            ):
                continue
            workdir = HOME / "act" / f"{version}-{step['id']}"
            workdir.mkdir(parents=True, exist_ok=True)
            result = draft(
                version, step, workdir, gather(version, step, current, workdir)
            )
            label = f"*{version}* `{step['id']}` {step['name']}"
            entry = {
                "date": now.isoformat(timespec="minutes"),
                "action": result["action"],
            }
            if result["action"] == "skip":
                entry |= {"status": "skipped", "reason": result.get("reason", "")}
                if state.get(key, {}).get("reason") != entry["reason"]:
                    messages.append(f"• {label}: not yet. {entry['reason'][:500]}")
            elif result["action"] == "issue" and ACTIONS[step["id"]] == "issue":
                body = workdir / result["body_file"]
                existing = issue_exists(result["repo"], result["title"])
                if existing:
                    entry |= {"status": "published", "url": existing}
                    messages.append(f"• {label}: already exists, {existing}")
                elif publish:
                    url = open_issue(result, body)
                    entry |= {"status": "published", "url": url}
                    messages.append(f"• {label}: opened {url}")
                else:
                    entry |= {"status": "drafted"}
                    messages.append(
                        f"• {label}: draft issue *{result['title']}* in `{body}`"
                        " (AUTO_PUBLISH is off)\n```\n"
                        + body.read_text()[:2500]
                        + "\n```"
                    )
            else:
                body = workdir / result.get("body_file", "body.md")
                entry |= {"status": "drafted"}
                messages.append(
                    f"• {label}: draft dev-discuss post *{result.get('title', '')}*,"
                    " for a person to post\n```\n" + body.read_text()[:2500] + "\n```"
                )
            state[key] = entry
            tmp = state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, indent=1))
            tmp.replace(state_file)
    if messages:
        print("*Release artifacts*\n" + "\n".join(messages))
    return 0


if __name__ == "__main__":
    sys.exit(main())
