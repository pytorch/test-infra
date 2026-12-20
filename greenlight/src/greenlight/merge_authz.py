"""Resolve a repo's merge rules: the merge-authorized login set and the rules themselves.

The scan filters fingerprint comments down to authors who can authorize a merge, drawn
from ``.github/merge_rules.yaml``: every rule's ``approved_by`` entry, with team refs
(``org/team-slug``) expanded to member logins. Team expansion needs org ``Members: read``
(``read:org``). The resolved set is a filter, so a login entering or leaving it only
changes a PR's fingerprint when that login has authored a comment on the PR.

The same fetch keeps every rule as a ``MergeRule``: its approvers in exact case and its file
patterns compiled with trymerge's own semantics, so a rule can be asked whether it covers all of
a PR's files (``changed_files``) the way trymerge asks at land time.

``accepts_base_for`` is each repo's base rule: trymerge's (``accepts_base``) on a ``pytorchbot`` repo, and on a
``safety: gate`` repo ``main`` or a GitHub-native stack whose trunk is ``main``.

The scan reads them through a ``snapshot_cache.SnapshotCache`` (``repo_scan``).
"""

from __future__ import annotations

import itertools
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

import yaml

from greenlight import constants

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from greenlight.github_types import RepoBasedPR, _BasedPR, _FilesPR

    ResolveTrunk = Callable[[_BasedPR], str | None]

logger = logging.getLogger(__name__)

# trymerge's RE_GHSTACK_HEAD_REF.
_GHSTACK_HEAD_REF = re.compile(r"^(gh/[^/]+/[0-9]+/)head$")

# Exact port of pytorch's gitutils.patterns_to_regex and trymerge._find_non_matching_files; keep
# every quirk in sync with them.
_INVALID_PATTERN_CHARS = "{}()[]\\"
_GLOB_TOKEN = re.compile(r"\*\*|[*.+]")
_GLOB_TOKEN_REGEX = {"**": ".*", "*": "[^/]*", ".": r"\.", "+": r"\+"}


class _Content(Protocol):
    @property
    def decoded_content(self) -> bytes: ...


class _Member(Protocol):
    @property
    def login(self) -> str | None: ...


class _Team(Protocol):
    def get_members(self) -> Iterable[_Member]: ...


class _Organization(Protocol):
    def get_team_by_slug(self, slug: str) -> _Team: ...


class _MergeRulesRepo(Protocol):
    # Sequence (not list) keeps this covariant so the real ``Repository.get_contents`` --
    # ``ContentFile | list[ContentFile]`` -- satisfies it; a file yields one ``_Content``.
    def get_contents(self, path: str) -> _Content | Sequence[_Content]: ...


class AuthzClient(Protocol):
    """Structural GitHub client for merge-rules resolution; the real ``github.Github`` satisfies it."""

    def get_repo(self, full_name_or_id: str) -> _MergeRulesRepo: ...
    def get_organization(self, login: str) -> _Organization: ...


def _glob_to_regex(pattern: str) -> str:
    return _GLOB_TOKEN.sub(lambda token: _GLOB_TOKEN_REGEX[token.group()], pattern)


def _patterns_to_regex(patterns: Sequence[str]) -> re.Pattern[str]:
    for pattern in patterns:
        if any(c in pattern for c in _INVALID_PATTERN_CHARS):
            raise ValueError(f"pattern contains invalid characters (braces/parens/brackets/backslash): {pattern!r}")
    regex = "(" + "|".join(map(_glob_to_regex, patterns)) + ")"
    try:
        return re.compile(regex)
    except re.PatternError as exc:
        raise ValueError(f"patterns {list(patterns)!r} compile to an invalid regex {regex!r}: {exc}") from exc


@dataclass(frozen=True)
class _Matcher:
    include: re.Pattern[str]
    exclude: re.Pattern[str] | None

    def matches(self, path: str) -> bool:
        return self.include.match(path) is not None and (self.exclude is None or self.exclude.match(path) is None)


def _compile(patterns: Sequence[str]) -> _Matcher:
    positive = [p for p in patterns if not p.startswith("-")]
    negative = [p[1:] for p in patterns if p.startswith("-")]
    return _Matcher(_patterns_to_regex(positive), _patterns_to_regex(negative) if negative else None)


@dataclass(frozen=True)
class MergeRule:
    """One merge_rules.yaml rule: whom it names and which files it covers. Build it with ``compile_rule``.

    ``approvers`` keep their exact case -- raw YAML entries, team members as GitHub returns them --
    because trymerge compares approvers case-sensitively. A rule whose patterns are malformed or do
    not compile is invalid: it covers nothing, so it qualifies nobody.
    """

    name: str
    patterns: tuple[str, ...]
    approvers: frozenset[str]
    covers_all: bool
    _matcher: _Matcher | None = field(default=None, repr=False)

    @property
    def valid(self) -> bool:
        return self._matcher is not None

    def covers(self, files: Iterable[str]) -> bool:
        matcher = self._matcher
        return matcher is not None and all(matcher.matches(f) for f in files)


def compile_rule(name: str, patterns: Sequence[str], approvers: frozenset[str]) -> MergeRule:
    """Compile ``patterns`` once. An invalid pattern is logged and yields an invalid rule; it never raises."""
    try:
        matcher = _compile(patterns)
    except ValueError:
        logger.error("merge rule %r has an invalid pattern; it qualifies nobody", name, exc_info=True)
        return MergeRule(name, tuple(patterns), approvers, covers_all=False)
    covers_all = any(p in ("*", "**") for p in patterns) and not any(p.startswith("-") for p in patterns)
    return MergeRule(name, tuple(patterns), approvers, covers_all, _matcher=matcher)


@dataclass(frozen=True)
class MergeRulesSnapshot:
    """One resolution of merge_rules.yaml: the lowercased approver union and every rule, in file order."""

    authorized: frozenset[str]
    rules: tuple[MergeRule, ...]


def _rule_from_yaml(rule: Mapping[str, object], approvers: frozenset[str]) -> MergeRule:
    name = str(rule.get("name"))
    patterns = rule.get("patterns")
    if isinstance(patterns, list) and all(isinstance(p, str) for p in patterns):
        return compile_rule(name, patterns, approvers)
    logger.error("merge rule %r: patterns must be a list of strings, got %r; it qualifies nobody", name, patterns)
    return MergeRule(name, (), approvers, covers_all=False)


def _expand_team(client: AuthzClient, team_ref: str) -> set[str]:
    org_name, _, slug = team_ref.partition("/")
    if not org_name or not slug or "/" in slug:
        raise ValueError(f"approved_by team ref must be 'org/team-slug', got {team_ref!r}")
    team = client.get_organization(org_name).get_team_by_slug(slug)
    members: set[str] = set()
    for member in team.get_members():
        login = member.login
        if login:
            members.add(login)
    return members


def resolve_merge_rules(client: AuthzClient, repo: str) -> MergeRulesSnapshot:
    """Resolve every merge rule in ``repo`` and the lowercased union of their approvers.

    Raises ``ValueError`` on malformed YAML, an unexpected rule/entry shape, or an empty
    union -- an empty allowlist would silently blank every comment from the fingerprint. Unusable
    patterns are not fatal: that rule is logged and qualifies nobody, and its approvers still join
    the union.
    """
    source = f"{repo}/{constants.MERGE_RULES_PATH}"
    contents = client.get_repo(repo).get_contents(constants.MERGE_RULES_PATH)
    if isinstance(contents, Sequence):
        raise ValueError(f"{source} resolved to a directory, not a single file")
    try:
        rules = yaml.safe_load(contents.decoded_content)
    except yaml.YAMLError as exc:
        raise ValueError(f"failed to parse {source}: {exc}") from exc
    if not isinstance(rules, list):
        raise ValueError(f"{source} must be a list of rules, got {type(rules).__name__}")

    logins: set[str] = set()
    merge_rules: list[MergeRule] = []
    for rule in rules:
        if not isinstance(rule, dict):
            raise ValueError(f"{source}: merge rule must be a mapping, got {type(rule).__name__}")
        approved_by = rule.get("approved_by", [])
        if not isinstance(approved_by, list):
            raise ValueError(f"{source}: approved_by must be a list, got {type(approved_by).__name__}")
        approvers: set[str] = set()
        for entry in approved_by:
            if not isinstance(entry, str) or not entry.strip():
                raise ValueError(f"{source}: approved_by entry must be a non-empty string, got {entry!r}")
            if "/" in entry:
                members = _expand_team(client, entry)
                approvers.update(members)
                logins.update(member.lower() for member in members)
            else:
                approvers.add(entry)
                logins.add(entry.strip().lower())
        merge_rules.append(_rule_from_yaml(rule, frozenset(approvers)))

    if not logins:
        raise ValueError(f"resolved an empty merge-authorized set from {source}")
    return MergeRulesSnapshot(authorized=frozenset(logins), rules=tuple(merge_rules))


def resolve_authorized_logins(client: AuthzClient, repo: str = constants.TARGET_REPO) -> frozenset[str]:
    """Return the lowercased set of logins authorized to approve a merge in ``repo``."""
    return resolve_merge_rules(client, repo).authorized


def is_ghstack_head(ref: str) -> bool:
    """Whether ``ref`` is a ghstack PR's head branch, as trymerge matches it."""
    return _GHSTACK_HEAD_REF.match(ref) is not None


def extract_stack_trunk(raw: Mapping[str, object]) -> str | None:
    """Return the trunk of the GitHub-native stack a REST PR payload says it is in, or None when it says none.

    GitHub omits ``stack`` for a PR in no stack; any shape but a dict whose ``base`` dict holds a string
    ``ref`` reads as no stack.
    """
    stack = raw.get("stack")
    base = stack.get("base") if isinstance(stack, dict) else None
    ref = base.get("ref") if isinstance(base, dict) else None
    return ref if isinstance(ref, str) else None


def native_stack_trunk(pr: _BasedPR) -> str | None:
    """Return the trunk branch of the GitHub-native stack the PR is in, or None when it is in none.

    PyGithub has no attribute for the REST ``stack`` object, so it is read from the raw response.
    """
    return extract_stack_trunk(pr.raw_data)


def _trunk(pr: _BasedPR, resolve_trunk: ResolveTrunk | None) -> str | None:
    return native_stack_trunk(pr) if resolve_trunk is None else resolve_trunk(pr)


def accepts_base(pr: _BasedPR, resolve_trunk: ResolveTrunk | None = None) -> bool:
    """Whether trymerge accepts the PR's base: main, a ghstack PR's, or any in a GitHub-native stack on main.

    trymerge refuses a PR on any other base, so greenlight's verdict carries authority only on these.
    ``resolve_trunk`` (``stack_lookup.NativeStackResolver.for_pr``) finds the stack's trunk when the PR's
    own payload may lack it, and is asked only for a PR on neither main nor a ghstack head; what it raises
    propagates. Without it the trunk is read from the PR's payload alone.
    """
    return (
        pr.base.ref == constants.TARGET_BRANCH
        or is_ghstack_head(pr.head.ref)
        or _trunk(pr, resolve_trunk) == constants.TARGET_BRANCH
    )


def is_target_branch(ref: str | None) -> bool:
    """Whether ``ref`` is exactly ``TARGET_BRANCH``."""
    return ref == constants.TARGET_BRANCH


def accepts_base_for(pr: RepoBasedPR, *, strict: bool, resolve_trunk: ResolveTrunk | None = None) -> bool:
    """The repo's base rule: ``accepts_base`` (with ``resolve_trunk``), or when ``strict`` (a ``safety: gate`` repo)
    a repo whose default branch, as the same PR payload reports it, is ``TARGET_BRANCH``, and a base that is
    ``TARGET_BRANCH`` or a GitHub-native stack whose trunk is.

    A ``gate`` repo merges through GitHub, which lands a native stack onto its trunk; nothing there lands a
    ghstack, so a ghstack head never counts. The trunk comes from ``resolve_trunk`` when given (a ``gate``
    repo's is ``stack_lookup.NativeStackResolver.gate``'s), else from the PR's payload, and is asked only for a
    PR on another base.
    """
    if strict:
        return is_target_branch(pr.base.repo.default_branch) and (
            is_target_branch(pr.base.ref) or is_target_branch(_trunk(pr, resolve_trunk))
        )
    return accepts_base(pr, resolve_trunk)


def changed_files(
    pr: _FilesPR, resolve_trunk: ResolveTrunk | None = None, *, strict: bool = False
) -> tuple[str, ...] | None:
    """Return the paths the PR changes, or None when its listing cannot be checked.

    None for a PR trymerge refuses on its base, for more than ``MAX_DIFF_FILES`` listed entries (a cap
    kept below the 3000 at which GitHub's file listing stops silently; it counts entries, not the paths
    they expand to), for an empty listing, and for a listing whose number of distinct filenames differs
    from the PR's own ``changed_files`` count, which trymerge refuses too (GitHub lists a file replaced by
    a symlink twice but counts it once). trymerge checks each PR of a ghstack or
    GitHub-native stack against that PR's own file list; this mirrors it. That list does not bound what
    trymerge lands from a stack (greenlight/TRUSTED_AUTHORS.md, "Accepted risks"). An entry contributes
    its path and, when GitHub reports one (a rename or copy), its previous path, which a rename deletes.
    The base rule is ``accepts_base_for``'s, ``strict`` on a ``gate`` repo; ``resolve_trunk`` is its too.
    """
    if not accepts_base_for(pr, strict=strict, resolve_trunk=resolve_trunk):
        if strict:
            logger.warning(
                "PR base %r on default branch %r is neither %r nor a native stack on it; its files are not listed",
                pr.base.ref,
                pr.base.repo.default_branch,
                constants.TARGET_BRANCH,
            )
            return None
        logger.warning(
            "PR base %r is not %r, head %r is not a ghstack head and its native stack trunk is %r; "
            "its files are not listed",
            pr.base.ref,
            constants.TARGET_BRANCH,
            pr.head.ref,
            _trunk(pr, resolve_trunk),
        )
        return None
    entries = list(itertools.islice(pr.get_files(), constants.MAX_DIFF_FILES + 1))
    if len(entries) > constants.MAX_DIFF_FILES:
        logger.warning("PR changes more than %d files; its file listing is not checked", constants.MAX_DIFF_FILES)
        return None
    if not entries:
        logger.warning("PR lists no changed files; its file listing is not checked")
        return None
    distinct = len({entry.filename for entry in entries})
    if distinct != pr.changed_files:
        logger.warning(
            "PR lists %d files but reports %d changed; its file listing is not checked", distinct, pr.changed_files
        )
        return None
    paths: list[str] = []
    for entry in entries:
        paths.append(entry.filename)
        if entry.previous_filename:
            paths.append(entry.previous_filename)
    return tuple(paths)
