#!/usr/bin/env python3
"""PreToolUse hook: confine the reviewer's Read/Glob/Grep to the reviewed checkout.

Usage: restrict-read.py [<checkout_dir>]. The reviewed checkout is $GITHUB_WORKSPACE/<checkout_dir>
(default ./pytorch). <checkout_dir> must be one plain directory name: an empty value, one holding
'/', '\\' or NUL, '.', '..', '.git', a leading '-', or a second argument makes every invocation
block, so a misconfigured hook denies everything rather than widening what it allows.

Read/Glob/Grep are otherwise unrestricted by path, so the untrusted model could read the
OIDC credentials in /proc/self/environ or $GITHUB_ENV and the scoped checkout token in
the checkout's .git/config. This is deny-by-default: a target is allowed only when its
os.path.realpath (symlinks and '..' resolved, because the checkout tree is attacker-
controlled) lands under an allowed root with an os.sep boundary, and never when the resolved
path carries a .git component. exit 2 blocks with a stderr reason; exit 0 allows — silently deferring to the normal
permission flow, except a path-less Glob/Grep, which exits 0 with an "allow" decision that
rewrites the search path (see below). Read and an explicit Glob/Grep path stay deny-by-default; a path-less
Glob/Grep is not denied but rewritten to search the checkout via an exit-0
hookSpecificOutput.updatedInput "allow" decision. That rewrite relies on the reviewer CLI
honoring updatedInput; a CLI that ignored it would fall back to a workspace-root search.
Depends only on the standard library so it runs under the CI system python3, and fails closed
on ANY error: claude-code-action treats every non-2 exit as non-blocking, so main() converts
any unexpected exception into a blocking exit 2.
"""

from __future__ import annotations

import json
import os
import sys
from typing import NamedTuple

_SCRATCH_BASENAME_PREFIX = "greenlight-"
_DEFAULT_CHECKOUT_DIR = "pytorch"
_UNSAFE_NAME_CHARS = ("/", "\\", "\0")
_RESERVED_NAMES = (".", "..", ".git")


class _Workspace(NamedTuple):
    root: str
    checkout_dir: str

    @property
    def checkout(self) -> str:
        return os.path.join(self.root, self.checkout_dir)

    @property
    def allowed_desc(self) -> str:
        return f"./{self.checkout_dir}, ./.claude/skills, ./.claude/hooks, and /tmp/greenlight-* scratch"


def _deny(reason: str) -> int:
    print(reason, file=sys.stderr)
    return 2


def _scratch_prefix() -> str:
    # /tmp is a symlink on macOS (-> /private/tmp); realpath it so this prefix matches the
    # realpath of the target on both the CI runner (/tmp) and dev machines (/private/tmp).
    return os.path.realpath("/tmp") + os.sep + _SCRATCH_BASENAME_PREFIX  # noqa: S108


def _checkout_dir_problem(argv: list[str]) -> str | None:
    if len(argv) > 1:
        return f"expected at most one checkout directory argument, got {len(argv)}"
    if not argv:
        return None
    name = argv[0]
    unsafe = any(char in name for char in _UNSAFE_NAME_CHARS)
    if not name or unsafe or name.startswith("-") or name.lower() in _RESERVED_NAMES:
        return f"checkout directory {name!r} is not a plain directory name"
    return None


def _allowed_roots(workspace: _Workspace) -> list[str]:
    roots = [
        workspace.checkout,
        os.path.join(workspace.root, ".claude", "skills"),
        os.path.join(workspace.root, ".claude", "hooks"),
    ]
    return [os.path.realpath(root) for root in roots]


def _under_root(resolved: str, root: str) -> bool:
    return resolved == root or resolved.startswith(root + os.sep)


def _reject_dotdot(field: str, value: str) -> int:
    if ".." in value:
        return _deny(f"read blocked: '..' is not allowed in {field}.")
    return 0


def _reject_glob_syntax(field: str, value: object, workspace: _Workspace) -> int:
    # pattern (Glob) / glob (Grep) are glob syntax, not paths: a '..' or a leading '/' escapes the
    # confined search path. Grep's 'pattern' is a search regex where '..' is legitimate ("any two
    # chars"), so it is never routed here.
    if not isinstance(value, str):
        return 0
    denied = _reject_dotdot(field, value)
    if denied:
        return denied
    if value.startswith("/"):
        return _deny(
            f"read blocked: an absolute {field} is not allowed; pass a relative glob under ./{workspace.checkout_dir}."
        )
    return 0


def _check_target(target: str, workspace: _Workspace) -> int:
    resolved = os.path.realpath(target)
    # Lowercase the components: a case-insensitive filesystem serves the checkout's .GIT/config too.
    if ".git" in [part.lower() for part in resolved.split(os.sep)]:
        return _deny(f"read blocked: '.git' is off-limits ({resolved}).")
    if resolved.startswith(_scratch_prefix()):
        return 0
    if any(_under_root(resolved, root) for root in _allowed_roots(workspace)):
        return 0
    return _deny(f"read blocked: {resolved} is outside the allowed roots ({workspace.allowed_desc}).")


def _check_read(tool_input: dict[str, object], workspace: _Workspace) -> int:
    file_path = tool_input.get("file_path")
    if not isinstance(file_path, str) or not file_path:
        return _deny(f"read blocked: Read requires a file_path under ./{workspace.checkout_dir}.")
    denied = _reject_dotdot("file_path", file_path)
    if denied:
        return denied
    return _check_target(file_path, workspace)


def _allow_with_default_path(tool_input: dict[str, object], workspace: _Workspace) -> int:
    # updatedInput replaces the ENTIRE tool input, so copy every original field and set
    # 'path' last (an attacker-supplied empty/junk path cannot survive). Absolute, not
    # CWD-relative, so the search root is pinned to the checkout regardless of the tool's
    # working directory and matches the checkout's allowed root by construction.
    updated = dict(tool_input)
    updated["path"] = workspace.checkout
    decision = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "permissionDecisionReason": f"path-less Glob/Grep defaulted to ./{workspace.checkout_dir}",
            "updatedInput": updated,
        }
    }
    print(json.dumps(decision))
    return 0


def _check_search_path(tool_input: dict[str, object], workspace: _Workspace) -> int:
    path = tool_input.get("path")
    if not isinstance(path, str) or not path:
        return _allow_with_default_path(tool_input, workspace)
    denied = _reject_dotdot("path", path)
    if denied:
        return denied
    return _check_target(path, workspace)


def _check_glob(tool_input: dict[str, object], workspace: _Workspace) -> int:
    denied = _reject_glob_syntax("pattern", tool_input.get("pattern"), workspace)
    if denied:
        return denied
    return _check_search_path(tool_input, workspace)


def _check_grep(tool_input: dict[str, object], workspace: _Workspace) -> int:
    denied = _reject_glob_syntax("glob", tool_input.get("glob"), workspace)
    if denied:
        return denied
    return _check_search_path(tool_input, workspace)


def _handle(raw_event: str, checkout_dir: str) -> int:
    try:
        event = json.loads(raw_event)
    except (json.JSONDecodeError, ValueError) as exc:
        return _deny(f"read blocked: unparseable hook event ({exc}).")
    if not isinstance(event, dict):
        return _deny("read blocked: hook event is not a JSON object.")

    root = os.environ.get("GITHUB_WORKSPACE", "")
    if not root:
        return _deny("read blocked: GITHUB_WORKSPACE is unset.")
    workspace = _Workspace(root, checkout_dir)

    tool_input = event.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = {}

    tool_name = event.get("tool_name")
    if tool_name == "Read":
        return _check_read(tool_input, workspace)
    if tool_name == "Glob":
        return _check_glob(tool_input, workspace)
    if tool_name == "Grep":
        return _check_grep(tool_input, workspace)
    return _deny(f"read blocked: unsupported tool {tool_name!r}.")


def main(argv: list[str] | None = None) -> int:
    try:
        args = sys.argv[1:] if argv is None else argv
        problem = _checkout_dir_problem(args)
        if problem is not None:
            return _deny(f"read blocked: {problem}.")
        return _handle(sys.stdin.read(), args[0] if args else _DEFAULT_CHECKOUT_DIR)
    except Exception as exc:  # every non-2 exit is non-blocking upstream, so any error must deny
        return _deny(f"read blocked: unexpected error: {exc!r}")


if __name__ == "__main__":
    raise SystemExit(main())
