#!/usr/bin/env python3
"""Observe release-portal URL checks and append their state to misc.release_event.

Run without --write-to-clickhouse to print proposed rows. The daily job checks the
configured releases, including those that have shipped, because the get-started page
may be updated after the GA tag is pushed.
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from email.message import Message
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen


sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dev_discuss_scan import github_get  # noqa: E402
from github_analyze import (  # noqa: E402
    insert_clickhouse_rows,
    workflow_run_info,
    write_step_summary,
)
from torchci.release_portal_config import (  # noqa: E402
    discover_links,
    load_resolved,
    RELEASES_DIR,
)


RC_TAG = re.compile(r"^refs/tags/v\d+\.\d+\.\d+-(rc\d+)$")
VERSION = re.compile(r"^\d+\.\d+\.\d+$")
MAX_BODY_BYTES = 2_000_000
PLACEHOLDER = re.compile(r"\{([^{}]+)\}")
LINK_PLACEHOLDERS = {
    "milestone",
    "tracker_issue",
    "tracker_issue_url",
    "validation_issue",
    "validation_issue_url",
}


def latest_states(release: str) -> Dict[Tuple[str, str], str]:
    """Read the same latest-per-step state as the portal before writing new rows."""
    endpoint = os.environ["CLICKHOUSE_ENDPOINT"].rstrip("/")
    if not endpoint.startswith("http"):
        endpoint = f"https://{endpoint}"
    query = """SELECT step_id, rc, argMax(toString(status), observed_at) AS status
FROM misc.release_event
WHERE release = {release:String}
GROUP BY step_id, rc
FORMAT JSONEachRow"""
    params = urlencode({"query": query, "param_release": release})
    request = Request(
        f"{endpoint}/?{params}",
        headers={
            "X-ClickHouse-User": os.environ["CLICKHOUSE_USERNAME"],
            "X-ClickHouse-Key": os.environ["CLICKHOUSE_PASSWORD"],
        },
    )
    with urlopen(request, timeout=30) as response:
        return {
            (row["step_id"], row["rc"]): row["status"]
            for row in (json.loads(line) for line in response if line.strip())
        }


def release_refs(release: str) -> Tuple[List[str], bool, Optional[date]]:
    """The RC tags, GA tag, and GA publication date from pytorch/pytorch."""
    tags = (
        github_get(
            f"repos/pytorch/pytorch/git/matching-refs/tags/v{release}-rc",
            allow_404=True,
        )
        or []
    )
    rcs = {
        match.group(1)
        for tag in tags
        if (match := RC_TAG.fullmatch(tag.get("ref", "")))
        and tag["ref"].startswith(f"refs/tags/v{release}-")
    }
    ga = (
        github_get(f"repos/pytorch/pytorch/git/ref/tags/v{release}", allow_404=True)
        is not None
    )
    published = None
    if ga:
        published = github_get(
            f"repos/pytorch/pytorch/releases/tags/v{release}", allow_404=True
        )
    ga_date = (
        date.fromisoformat(published["published_at"][:10])
        if published and published.get("published_at")
        else None
    )
    return sorted(rcs, key=lambda rc: int(rc[2:])), ga, ga_date


def probe_url(
    url: str,
    contains: Optional[str] = None,
    opener: Callable[..., Any] = urlopen,
    pause: Callable[[float], None] = time.sleep,
) -> Tuple[Optional[bool], str]:
    """Return True/False for a conclusive response, None for a transient failure."""
    request = Request(url, headers={"User-Agent": "pytorch-test-infra-release-portal"})
    for attempt in range(3):
        try:
            with opener(request, timeout=15) as response:
                code = response.getcode()
                if code != 200:
                    if code >= 500 or code == 429:
                        raise HTTPError(
                            url, code, "transient HTTP response", Message(), None
                        )
                    return False, f"HTTP {code}"
                if contains is None:
                    return True, "HTTP 200"
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    return None, "response body exceeds 2 MB"
                if contains in body.decode("utf-8", errors="replace"):
                    return True, f"HTTP 200; page contains {contains}"
                return False, f"HTTP 200; page does not contain {contains}"
        except HTTPError as error:
            error.close()
            if error.code < 500 and error.code != 429:
                return False, f"HTTP {error.code}"
            reason = f"HTTP {error.code}"
        except (URLError, TimeoutError, OSError) as error:
            reason = f"request failed: {error}"
        if attempt < 2:
            pause(attempt + 1)
    return None, reason


def render(template: str, values: Dict[str, Any]) -> Optional[str]:
    """Fill a valid config template; return None when an optional value is unknown."""
    names = set(PLACEHOLDER.findall(template))
    if any(values.get(name) is None for name in names):
        return None
    return PLACEHOLDER.sub(lambda match: str(values[match.group(1)]), template)


def link_values(links: Dict[str, Any]) -> Dict[str, Any]:
    """The discovery fields accepted in URL-check templates.

    Discoveries are objects. Release-file overrides may also be numbers, HTTPS
    URLs, or plain strings such as a milestone title. A plain string is a
    template value, but does not identify a link URL.
    """
    values = {}
    for kind in ("milestone", "tracker_issue", "validation_issue"):
        link = links.get(kind)
        if isinstance(link, dict):
            value, url = link["number"], link["url"]
        elif isinstance(link, int) and not isinstance(link, bool):
            value = link
            path = "milestone" if kind == "milestone" else "issues"
            url = f"https://github.com/pytorch/pytorch/{path}/{link}"
        elif isinstance(link, str) and link.startswith("https://"):
            url = link
            tail = link.rsplit("/", 1)[-1]
            value = int(tail) if tail.isdecimal() else 0
        elif isinstance(link, str) and link:
            value, url = link, None
        else:
            value, url = None, None
        values[kind] = value
        if kind != "milestone":
            values[f"{kind}_url"] = url
    return values


def depends_on_done(
    step: Dict[str, Any],
    rc: str,
    states: Dict[Tuple[str, str], str],
    rcs: List[str],
    steps_by_id: Dict[str, Dict[str, Any]],
) -> bool:
    for dependency in step.get("depends_on", []):
        # The RC tag is the actual signal checked by step 2.1. Its collector may not
        # have written a state yet when this job runs.
        is_rc_tag_step = (
            dependency == "2.1"
            and steps_by_id[dependency]["check"].get("type") == "github_ref_exists"
            and steps_by_id[dependency]["check"].get("ref") == "v{version}-{rc}"
        )
        if is_rc_tag_step and rc in rcs:
            continue
        scoped_rc = rc if steps_by_id[dependency].get("rc_scoped") else ""
        if states.get((dependency, scoped_rc)) != "done":
            return False
    return True


def step_rows(
    release: str,
    config: Dict[str, Any],
    rcs: List[str],
    ga: bool,
    ga_date: Optional[date],
    branch_cut: bool,
    latest_ga: Optional[str],
    states: Dict[Tuple[str, str], str],
    today: date,
    check_url: Callable[[str, Optional[str]], Tuple[Optional[bool], str]],
    find_links: Callable[[Dict[str, Any]], Dict[str, Any]] = discover_links,
) -> List[Dict[str, Any]]:
    rows = []
    run_id, run_url = workflow_run_info()
    observed_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    steps_by_id = {step["id"]: step for step in config["steps"]}
    found_links: Optional[Dict[str, Any]] = None
    for step in config["steps"]:
        check = step["check"]
        if check["type"] != "url_exists" or step.get("informational"):
            continue
        window = step.get("window") or {}
        if window.get("opens") == "branch_cut" and not branch_cut:
            continue
        if window.get("opens") == "ga" and (
            not ga or ga_date is None or today < ga_date
        ):
            continue
        if window.get("closes") == "ga" and ga:
            continue
        if step.get("rc_scoped") and ga:
            continue
        # The get-started page displays one current release. An older release must
        # stop being checked when a newer one ships.
        if step["id"] == "4.9" and (
            not ga
            or release != latest_ga
            or ga_date is None
            or today < ga_date + timedelta(days=1)
        ):
            continue
        for rc in rcs if step.get("rc_scoped") else [""]:
            if states.get((step["id"], rc)) == "done":
                continue
            if not depends_on_done(step, rc, states, rcs, steps_by_id):
                continue
            values: Dict[str, Any] = {
                "version": release,
                "minor": ".".join(release.split(".")[:2]),
                "branch": config["branch"],
                "rc": rc or None,
                "triton_version": (config.get("versions") or {}).get("triton"),
            }
            templates = [
                check["url"],
                check.get("contains", ""),
                *check.get("required_urls", []),
            ]
            needed = {
                name for template in templates for name in PLACEHOLDER.findall(template)
            }
            if needed & LINK_PLACEHOLDERS:
                if found_links is None:
                    try:
                        found_links = link_values(find_links(config))
                    except Exception as error:
                        print(
                            f"::warning::{release} step {step['id']}: "
                            f"link discovery failed: {error}"
                        )
                        continue
                values.update(found_links)
            url = render(check["url"], values)
            contains = (
                render(check["contains"], values) if "contains" in check else None
            )
            required_urls = [
                render(required_url, values)
                for required_url in check.get("required_urls", [])
            ]
            if (
                url is None
                or ("contains" in check and contains is None)
                or any(required_url is None for required_url in required_urls)
            ):
                missing = sorted(name for name in needed if values.get(name) is None)
                print(
                    f"::warning::{release} step {step['id']}: "
                    f"missing template values {missing}; leaving prior state unchanged"
                )
                continue
            resolved_required_urls = [
                required_url
                for required_url in required_urls
                if required_url is not None
            ]
            exists, evidence = check_url(url, contains)
            if exists is None:
                print(
                    f"::warning::{release} step {step['id']}: {evidence}; "
                    "leaving prior state unchanged"
                )
                continue
            checks = [{"url": url, "evidence": evidence}]
            evidence_url = url
            required_check_transient = False
            if exists:
                for required_url in resolved_required_urls:
                    required_exists, required_evidence = check_url(required_url, None)
                    if required_exists is None:
                        print(
                            f"::warning::{release} step {step['id']}: {required_evidence}; "
                            "leaving prior state unchanged"
                        )
                        required_check_transient = True
                        break
                    checks.append({"url": required_url, "evidence": required_evidence})
                    if not required_exists:
                        exists = False
                        evidence_url = required_url
                        evidence = (
                            f"{evidence}; required URL {required_url}: {required_evidence}"
                        )
                        break
                else:
                    if resolved_required_urls:
                        evidence = "; ".join(
                            f"{check['url']}: {check['evidence']}" for check in checks
                        )
            if required_check_transient:
                continue
            rows.append(
                {
                    "release": release,
                    "step_id": step["id"],
                    "rc": rc,
                    "status": "done" if exists else "todo",
                    "blocking": 0,
                    "evidence_text": evidence,
                    "evidence_url": evidence_url,
                    "check_type": "url_exists",
                    "source": "collector",
                    "run_id": run_id,
                    "run_url": run_url,
                    "config_sha": os.environ.get("GITHUB_SHA", "0" * 40),
                    "details": json.dumps({"http_checks": checks}),
                    "observed_at": observed_at,
                }
            )
    return rows


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--release",
        action="append",
        help="release X.Y.Z; repeatable (default: all configured releases)",
    )
    parser.add_argument(
        "--write-to-clickhouse",
        action="store_true",
        help="append observed rows to misc.release_event",
    )
    args = parser.parse_args(argv)
    configured_releases = [path.stem for path in sorted(RELEASES_DIR.glob("*.yml"))]
    releases = args.release or configured_releases
    if any(not VERSION.fullmatch(release) for release in releases):
        parser.error("--release must be X.Y.Z")
    refs = {}
    errors = {}
    for release in sorted(set(configured_releases + releases)):
        try:
            refs[release] = release_refs(release)
        except Exception as error:
            errors[release] = error
    # When discovery fails, the newest GA is unknown. Do not check an older
    # release's get-started step against the current page in that case.
    latest_ga = (
        max(
            (r for r in refs if refs[r][1]),
            key=lambda r: tuple(map(int, r.split("."))),
            default=None,
        )
        if not errors
        else None
    )
    scanned_rows = []
    ok = not errors
    for release in sorted(set(errors) - set(releases)):
        print(f"::error::{release}: {errors[release]}")
    for release in releases:
        print(f"::group::{release}")
        try:
            if release in errors:
                raise errors[release]
            if not (RELEASES_DIR / f"{release}.yml").exists():
                raise ValueError(f"no release config for {release}")
            config = load_resolved(release)
            needs_branch = any(
                step["check"]["type"] == "url_exists"
                and (step.get("window") or {}).get("opens") == "branch_cut"
                for step in config["steps"]
            )
            branch_cut = bool(refs[release][0])
            if needs_branch and not branch_cut:
                branch_cut = (
                    github_get(
                        f"repos/pytorch/pytorch/git/ref/heads/{quote(config['branch'], safe='/')}",
                        allow_404=True,
                    )
                    is not None
                )
            states = latest_states(release) if args.write_to_clickhouse else {}
            rows = step_rows(
                release,
                config,
                *refs[release],
                branch_cut,
                latest_ga,
                states,
                datetime.now(timezone.utc).date(),
                probe_url,
            )
            scanned_rows.extend(rows)
            for row in rows:
                print(
                    f"step {row['step_id']} {row['rc']}: {row['status']}: "
                    f"{row['evidence_text']} ({row['evidence_url']})"
                )
            if args.write_to_clickhouse and rows:
                insert_clickhouse_rows("misc.release_event", rows)
                print(f"Inserted {len(rows)} rows into misc.release_event")
        except Exception as error:
            print(f"::error::{release}: {error}")
            ok = False
        finally:
            print("::endgroup::")
    write_step_summary("URL checks", scanned_rows, args.write_to_clickhouse)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
