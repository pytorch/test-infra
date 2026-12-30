#!/usr/bin/env python3
"""Run the release portal collectors now, without writing to ClickHouse.

The portal shows what the collectors of GitHub Analytics Daily wrote once a day. This runs
the same collectors locally and saves what they print to $RELWATCH_HOME/live.json, so the
digest can show the steps whose state changed since. github_analyze.py needs a pytorch
clone, kept blobless in $RELWATCH_HOME/pytorch.
"""

import datetime as dt
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]
HOME = Path(os.environ.get("RELWATCH_HOME", Path.home() / ".release-watcher"))
PYTORCH = HOME / "pytorch"
STEP = re.compile(r"^step (\d+(?:\.\d+)*)\S*\s*: (\w+): (.*)$")
SCANS = [
    ["nightly_scan.py"],
    ["triton_scan.py"],
    ["dev_discuss_scan.py"],
    ["url_exists_scan.py"],
    [
        "github_analyze.py",
        "--repo-path",
        str(PYTORCH),
        "--remote",
        "origin",
        "--in-flight",
    ],
]


def run(scan: list[str]) -> tuple[str, str, str]:
    cmd = [
        *("uv", "run", "-q", "--no-project", "--with", "PyYAML==6.0.3", "python"),
        os.path.join("tools", "analytics", scan[0]),
        *scan[1:],
    ]
    try:
        p = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, timeout=1500)
    except subprocess.TimeoutExpired:
        return scan[0], "", "timed out"
    err = "" if p.returncode == 0 else (p.stderr.strip().splitlines() or ["failed"])[-1]
    return scan[0], p.stdout, err


def update_pytorch() -> None:
    if not PYTORCH.exists():
        subprocess.run(
            [
                *("git", "clone", "-q", "--filter=blob:none", "--no-checkout"),
                *("https://github.com/pytorch/pytorch.git", str(PYTORCH)),
            ],
            check=True,
            timeout=1800,
        )
    subprocess.run(
        ["git", "-C", str(PYTORCH), "fetch", "-q", "--tags", "--force", "origin"],
        check=False,
        timeout=900,
    )


def main() -> int:
    update_pytorch()
    releases: dict[str, dict[str, dict[str, str]]] = {}
    errors: dict[str, list[str]] = {}
    with ThreadPoolExecutor(len(SCANS)) as pool:
        for name, out, err in pool.map(run, SCANS):
            if err and "::error::" not in out:
                errors.setdefault("*", []).append(f"{name}: {err}")
            version = None
            for raw in out.splitlines():
                if raw.startswith("::error::"):
                    failed = raw[len("::error::") :].split(":")[0].strip()
                    errors.setdefault(failed, []).append(f"{name}: {raw[9:]}")
                elif raw.startswith("::group::"):
                    version = raw[len("::group::") :].split(":")[0].strip()
                elif raw.startswith("::endgroup::"):
                    version = None
                elif version and (m := STEP.match(raw.strip())):
                    releases.setdefault(version, {})[m[1]] = {
                        "status": m[2],
                        "evidence": m[3],
                        "source": name,
                    }
    result = {
        "checked_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"),
        "errors": errors,
        "releases": releases,
    }
    tmp = HOME / "live.json.tmp"
    tmp.write_text(json.dumps(result, indent=1))
    tmp.replace(HOME / "live.json")
    for msgs in errors.values():
        for msg in msgs:
            print(msg, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
