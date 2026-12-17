#!/usr/bin/env python3
"""The reviewed repository's GreenLight review policy: check it, stage it, and keep PRs off it.

Each repository keeps the policy the reviewer follows at ``.github/greenlight/SKILL.md`` on its default
branch. The reviewer workflow (``greenlight-pr-review.yml``), the policy replay harness and the test
suite all run this one script, so they share one reading of the policy and of a diff:

- ``checkout-dir <repo>`` prints the directory the reviewed repo is checked out into: ``pytorch`` for
  pytorch/pytorch, ``target`` for any other repo.
- ``touches <diff_path>`` prints ``true`` when a path named by any file header of the unified diff
  (``diff --git``, ``---``/``+++``, ``rename from/to``, ``copy from/to``, git's C-quoted forms
  included) is ``.github/greenlight`` or lies under it, else ``false``. A header it cannot read counts
  as touching, so a malformed diff is declined rather than reviewed under a policy it may edit.
- ``check-policy <skill_path>`` exits 1, printing each problem, unless the policy offers exactly one
  ``- LAND:`` bullet naming only ``clean`` and exactly one ``- NO_LAND:`` bullet naming only codes
  from ``verdict-schema.json``'s reason enum (beside this script) other than ``clean``.
- ``stage --repo <repo> --trusted <dir> --dest <path>`` copies ``<dir>/.github/greenlight/SKILL.md``
  (a checkout of the repo's main) to ``<path>`` with mode 0644 and prints ``policy_missing=false``
  when it is a regular, non-empty UTF-8 file that passes ``check-policy``, reached through no
  symlink and resolving inside ``<dir>``. Otherwise nothing is written: pytorch/pytorch exits 1 (its
  review job fails), any other repo prints ``policy_missing=true`` and exits 0, so the workflow
  records a canned NO_LAND instead of running the model without a policy.

Problems go to stderr; any unexpected error (a missing ``<dir>``, an unreadable diff) exits 1 with
nothing on stdout. Standard library only, so it runs under the runner's system python3.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import tempfile
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

PRIMARY_REPO = "pytorch/pytorch"
PRIMARY_CHECKOUT = "pytorch"
OTHER_CHECKOUT = "target"
GUARDED_DIR = ".github/greenlight"
POLICY_PARTS = (".github", "greenlight", "SKILL.md")
LAND_REASON = "clean"
SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "verdict-schema.json")

_BACKTICKED = re.compile(r"`([^`]+)`")
_LAND_BULLET = re.compile(r"^[ \t]*- LAND:", re.MULTILINE)
_NO_LAND_BULLET = re.compile(r"^[ \t]*- NO_LAND:", re.MULTILINE)
_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
_OCTAL = re.compile(r"[0-3][0-7]{2}")
_SIDE_SPLIT = re.compile(r' (?="?b/)')
_NAMED_HEADERS = ("rename from ", "rename to ", "copy from ", "copy to ")


class PolicyError(Exception):
    """The trusted checkout holds no usable policy."""


def checkout_dir(repo: str) -> str:
    return PRIMARY_CHECKOUT if repo == PRIMARY_REPO else OTHER_CHECKOUT


def _unquote(text: str) -> tuple[str, str]:
    """The git C-quoted path opening ``text`` and the text after its closing quote."""
    out = bytearray()
    index = 1
    while index < len(text):
        char = text[index]
        if char == '"':
            return out.decode("utf-8", "surrogateescape"), text[index + 1 :]
        if char != "\\":
            out += char.encode("utf-8", "surrogateescape")
            index += 1
        elif text[index + 1 : index + 2] in _ESCAPES:
            out.append(_ESCAPES[text[index + 1]])
            index += 2
        elif _OCTAL.fullmatch(text[index + 1 : index + 4]):
            out.append(int(text[index + 1 : index + 4], 8))
            index += 4
        else:
            raise ValueError(f"bad escape in quoted path {text!r}")
    raise ValueError(f"unterminated quoted path {text!r}")


def _header_path(value: str, prefix: str) -> str | None:
    """One header value, ``<prefix>path`` or its quoted form, as a path; None for ``/dev/null``."""
    if value == "/dev/null":
        return None
    if value.startswith('"'):
        value, rest = _unquote(value)
        if rest:
            raise ValueError(f"text after a quoted path: {rest!r}")
    if not value.startswith(prefix):
        raise ValueError(f"path {value!r} lacks its {prefix!r} prefix")
    return value[len(prefix) :]


def _git_line_paths(rest: str) -> list[str]:
    """Every path any reading of ``diff --git``'s ``a/X b/Y`` names: an unquoted name may hold ' b/'."""
    paths: list[str] = []
    for split in _SIDE_SPLIT.finditer(rest):
        try:
            old, new = _header_path(rest[: split.start()], "a/"), _header_path(rest[split.end() :], "b/")
        except ValueError:
            continue
        paths += [path for path in (old, new) if path is not None]
    if not paths:
        raise ValueError(f"unreadable diff --git line {rest!r}")
    return paths


def diff_paths(diff: str) -> list[str]:
    """Every path the diff's file headers name; ``ValueError`` for a header it cannot read.

    A hunk's lines start with ' ', '+', '-' or '\\' and run to the next ``diff --git`` line, so the
    other header forms are read only between a ``diff --git`` line and that file's first ``@@``.
    """
    paths: list[str] = []
    in_hunk = False
    for line in diff.split("\n"):
        line = line.removesuffix("\r")
        if line.startswith("diff --git "):
            paths += _git_line_paths(line[len("diff --git ") :])
            in_hunk = False
        elif in_hunk:
            continue
        elif line.startswith("@@"):
            in_hunk = True
        elif line.startswith(("--- ", "+++ ")):
            path = _header_path(line[4:].removesuffix("\t"), "a/" if line[0] == "-" else "b/")
            paths += [] if path is None else [path]
        else:
            named = next((header for header in _NAMED_HEADERS if line.startswith(header)), None)
            if named is not None:
                path = _header_path(line[len(named) :], "")
                paths += [] if path is None else [path]
    return paths


def is_guarded(path: str) -> bool:
    return path == GUARDED_DIR or path.startswith(GUARDED_DIR + "/")


def touches(diff: bytes) -> bool:
    try:
        paths = diff_paths(diff.decode("utf-8", "surrogateescape"))
    except ValueError as exc:
        print(f"stage-policy: unreadable diff header, counted as touching {GUARDED_DIR}: {exc}", file=sys.stderr)
        return True
    return any(is_guarded(path) for path in paths)


def schema_reasons(schema_path: str = SCHEMA_PATH) -> set[str]:
    with open(schema_path, encoding="utf-8") as handle:
        reasons = json.load(handle)["properties"]["reason"]["enum"]
    if not isinstance(reasons, list) or not reasons or not all(isinstance(code, str) for code in reasons):
        raise ValueError(f"{schema_path} has no list of reason codes")
    return set(reasons)


def block(text: str, offset: int) -> str:
    """One markdown block: the line holding ``offset`` plus its wrapped continuation lines.

    A sibling ``- `` bullet or a blank line ends it, which keeps each bullet to itself however the
    bullets are nested or ordered.
    """
    lines = text[text.rfind("\n", 0, offset) + 1 :].split("\n")
    kept = [lines[0]]
    for line in lines[1:]:
        if not line.strip() or line.lstrip().startswith("- "):
            break
        kept.append(line)
    return "\n".join(kept)


def _bullet_codes(text: str, pattern: re.Pattern[str], label: str) -> tuple[set[str] | None, list[str]]:
    """The backticked spans of the one bullet ``pattern`` anchors, or None and why there is no one.

    A copy of a bullet is written exactly as the real one, so a correct duplicate above it would pass
    every check while the passage the model reads drifts: more than one is refused, never resolved.
    """
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        return None, [f"the policy holds {len(matches)} line-initial '{label}' bullets; exactly one is required"]
    return set(_BACKTICKED.findall(block(text, matches[0].start()))), []


def policy_problems(text: str, reasons: set[str]) -> list[str]:
    land, problems = _bullet_codes(text, _LAND_BULLET, "- LAND:")
    if land is not None and land != {LAND_REASON}:
        problems.append(f"the '- LAND:' bullet offers {sorted(land)}, not only {LAND_REASON!r}")
    no_land, no_land_problems = _bullet_codes(text, _NO_LAND_BULLET, "- NO_LAND:")
    problems += no_land_problems
    if no_land is not None:
        unknown = no_land - (reasons - {LAND_REASON})
        if not no_land:
            problems.append("the '- NO_LAND:' bullet names no reason code")
        elif unknown:
            problems.append(f"the '- NO_LAND:' bullet offers code(s) the verdict schema refuses: {sorted(unknown)}")
    return problems


def _file_problems(path: str, data: bytes) -> list[str]:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return [f"{path} is not UTF-8"]
    return policy_problems(text, schema_reasons())


def check_policy(skill_path: str) -> list[str]:
    with open(skill_path, "rb") as handle:
        return _file_problems(skill_path, handle.read())


def _require_trusted(trusted: str) -> None:
    if os.path.islink(trusted) or not os.path.isdir(trusted):
        raise NotADirectoryError(f"trusted checkout {trusted!r} is not an existing, non-symlink directory")


def read_policy(trusted: str) -> bytes:
    """The policy bytes of the trusted checkout; ``PolicyError`` when it holds no usable one."""
    path = trusted
    for part in POLICY_PARTS:
        path = os.path.join(path, part)
        try:
            mode = os.lstat(path).st_mode
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise PolicyError(f"{os.path.join(*POLICY_PARTS)} is missing from {trusted}") from exc
        if stat.S_ISLNK(mode):
            raise PolicyError(f"{os.path.relpath(path, trusted)} is a symlink")
    if not stat.S_ISREG(mode):
        raise PolicyError(f"{path} is not a regular file")
    if not os.path.realpath(path).startswith(os.path.realpath(trusted) + os.sep):
        raise PolicyError(f"{path} resolves outside {trusted}")
    with open(path, "rb") as handle:
        data = handle.read()
    problems = _file_problems(path, data) if data else [f"{path} is empty"]
    if problems:
        raise PolicyError("; ".join(problems))
    return data


def _write(dest: str, data: bytes) -> None:
    parent = os.path.dirname(os.path.abspath(dest))
    os.makedirs(parent, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=parent, prefix=".stage-policy-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            os.fchmod(handle.fileno(), 0o644)
        os.replace(temp, dest)
    except BaseException:
        os.unlink(temp)
        raise


def stage(repo: str, trusted: str, dest: str) -> int:
    _require_trusted(trusted)
    try:
        data = read_policy(trusted)
    except PolicyError as exc:
        print(f"stage-policy: no valid review policy for {repo}: {exc}", file=sys.stderr)
        if repo == PRIMARY_REPO:
            return 1
        print("policy_missing=true")
        return 0
    _write(dest, data)
    print("policy_missing=false")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="stage-policy.py", description="The reviewed repository's GreenLight policy.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("checkout-dir", help="the reviewed repo's checkout directory").add_argument("repo")
    commands.add_parser("touches", help=f"whether a diff touches {GUARDED_DIR}").add_argument("diff_path")
    commands.add_parser("check-policy", help="check a policy file's reason bullets").add_argument("skill_path")
    staging = commands.add_parser("stage", help="copy the trusted checkout's policy into place")
    staging.add_argument("--repo", required=True)
    staging.add_argument("--trusted", required=True)
    staging.add_argument("--dest", required=True)
    return parser


def _run(args: argparse.Namespace) -> int:
    if args.command == "checkout-dir":
        print(checkout_dir(args.repo))
        return 0
    if args.command == "touches":
        with open(args.diff_path, "rb") as handle:
            print("true" if touches(handle.read()) else "false")
        return 0
    if args.command == "check-policy":
        problems = check_policy(args.skill_path)
        for problem in problems:
            print(f"stage-policy: {problem}", file=sys.stderr)
        return 1 if problems else 0
    return stage(args.repo, args.trusted, args.dest)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return _run(args)
    except Exception as exc:
        print(f"stage-policy: unexpected error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
