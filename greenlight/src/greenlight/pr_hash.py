"""Deterministic PR fingerprint hashing (the eval_hash).

SHA-256 over a canonical JSON payload: a collision-resistant content fingerprint,
not a secrecy mechanism. This module is the single source of truth for the
fingerprint; greenlight's scan and decision compare it to tell whether a PR changed
since its last review. The payload covers ``head_sha``, the filtered human events,
from scheme 7, the PR body after ``normalize_pr_body`` and, when ``base_ref`` is set
(``safety: gate`` repos), the PR's base branch, so a retarget changes the digest.
pytorchbot's land guard keys on the ledger row's ``head_sha``, not on this digest.
``scheme_version`` is part of the hashed payload, so any change to the payload, its
canonicalization, or the hash algorithm MUST bump ``HASH_SCHEME_VERSION`` and add a new
golden test that pins the new digest. The one exception is an optional key that is left out
of the payload when unset: every digest computed without it stays byte-identical, and one
computed with it cannot equal one without it, so it needs only its own golden test.

Which comments feed the hash is part of the contract: only events authored by
pytorch/pytorch's merge-authorized set count (see ``merge_authz`` and
``github_client.build_pr_fingerprint``), resolved via
``merge_authz.resolve_authorized_logins``, which lowercases every login and unions ALL
merge_rules entries. Any process that recomputes the digest MUST resolve that same set
the same way, never with pytorch's ``trymerge.py`` authorization check: that is
case-sensitive and scoped to the rules whose file patterns match a single PR, so its set
diverges from this full lowercased union and yields a different digest.

Bot-command comments/reviews are excluded too: any comment or review whose body contains a
bot-command @-mention (see ``BOT_COMMAND_MENTIONS`` / ``is_bot_command``) is dropped whole, so a
trusted author's ``@pytorchbot merge`` never perturbs the digest. Any process that recomputes the
digest MUST import ``is_bot_command`` rather than reimplement it.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from typing import Any

HASH_SCHEME_VERSION = 7
_BODY_SCHEME_VERSION = 7

BOT_LOGINS: frozenset[str] = frozenset(
    {
        "pytorchbot",
        "pytorch-bot",
        "pytorchmergebot",
        "pytorchupdatebot",
        "github-actions",
        "dependabot",
        "facebook-github-bot",
        "facebook-github-tools",
        "meta-codesync",
        "codecov",
        "codecov-commenter",
        "linux-foundation-easycla",
    }
)

# Lowercase; ``@pytorchbot`` is NOT a substring of ``@pytorchmergebot``, so both are listed.
BOT_COMMAND_MENTIONS: frozenset[str] = frozenset(
    {
        "@pytorchbot",
        "@pytorchmergebot",
        "@claude",
        "@greenlight",
        "@meta-codesync",
    }
)


def is_bot(login: str | None, user_type: str | None = None) -> bool:
    if user_type is not None and user_type.lower() == "bot":
        return True
    if not login:
        return False
    normalized_login = login.lower()
    if normalized_login.endswith("[bot]"):
        return True
    return normalized_login in BOT_LOGINS


def is_bot_command(body: str | None) -> bool:
    if not body:
        return False
    normalized_body = body.lower()
    return any(mention in normalized_body for mention in BOT_COMMAND_MENTIONS)


_GHSTACK_STACK_HEADER = "Stack from [ghstack]("
_GHSTACK_STACK_BULLET = "*"
_TOOL_TRAILER_PREFIXES: tuple[str, ...] = ("ghstack-source-id:", "Differential Revision:")
# pytorchbot's ``reCC`` in torchci/lib/bot/autoCcBot.ts, anchored to a whole line: the bot appends
# ``\n\ncc @a @b`` on its own line, then rewrites that match in place whenever a subscribed label is
# added. Anchoring leaves an inline ``cc @x`` in author prose or code in the fingerprint.
_AUTO_CC_LINE_RE = re.compile(r"^[ \t]*cc( +@[a-zA-Z0-9/-]+)+[ \t]*$", re.MULTILINE)
# Release oncall adds this line to tell ShipIt to skip a co-dev PR; ShipIt matches the ``@`` and ``#``
# forms, and the bare form is a common slip of the same intent.
_SKIP_MERGE_MARKER_LINES: frozenset[str] = frozenset(
    {"@diff-train-skip-merge", "#diff-train-skip-merge", "diff-train-skip-merge"}
)


def normalize_pr_body(body: str | None) -> str:
    """Return the PR body with the text tools and bots rewrite removed.

    Drops every line that is only a cc list (pytorchbot's auto-cc footer), the ghstack stack
    block when it opens the body (the ``Stack from [ghstack](`` line and the ``*`` bullets right
    after it), every ``ghstack-source-id:`` and ``Differential Revision:`` line, and every line that
    is only the ``diff-train-skip-merge`` marker, so only an author's edit changes the result.
    """
    if body is None:
        return ""
    text = _AUTO_CC_LINE_RE.sub("", body.replace("\r\n", "\n").replace("\r", "\n"))
    lines = text.split("\n")
    start = next((i for i, line in enumerate(lines) if line.strip()), len(lines))
    if start < len(lines) and lines[start].startswith(_GHSTACK_STACK_HEADER):
        end = start + 1
        while end < len(lines) and lines[end].startswith(_GHSTACK_STACK_BULLET):
            end += 1
        lines = lines[end:]
    kept = [
        line
        for line in lines
        if not line.startswith(_TOOL_TRAILER_PREFIXES) and line.strip() not in _SKIP_MERGE_MARKER_LINES
    ]
    return "\n".join(kept).strip()


@dataclass(frozen=True, slots=True)
class HumanEvent:
    id: int
    body: str


@dataclass(frozen=True, slots=True)
class PRFingerprint:
    head_sha: str
    human_events: tuple[HumanEvent, ...]
    scheme_version: int = HASH_SCHEME_VERSION
    body: str = ""
    base_ref: str | None = None


def _canonical(item: dict[str, Any]) -> str:
    return json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def compute_pr_hash(fingerprint: PRFingerprint) -> str:
    payload: dict[str, Any] = {
        "scheme_version": fingerprint.scheme_version,
        "head_sha": fingerprint.head_sha,
        "human_events": sorted((asdict(e) for e in fingerprint.human_events), key=_canonical),
    }
    if fingerprint.scheme_version >= _BODY_SCHEME_VERSION:
        payload["body"] = fingerprint.body
    if fingerprint.base_ref is not None:
        payload["base_ref"] = fingerprint.base_ref
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(data).hexdigest()
