"""A repo's GreenLight config: ``.github/greenlight/config.yml`` on its own default branch.

``parse_settings`` and ``read_settings`` return a ``Settings`` (absent, valid, invalid, unreadable), and
``read_settings_cached`` the same outcome by an ETag-conditional read; rate limits and ``IterationTimeout``
re-raise. The primary (``TARGET_REPO``) reads only ``mode``, ``change_source`` and ``full_tick_minutes`` (other fields
stay pinned to ``BUILTIN_PYTORCH``; mismatches, bad change keys and unknown keys are logged and ignored). A non-primary
file with unknown keys is safety-only. See REPOS.md.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, Protocol, cast, get_args

from greenlight import github_client, repo_config_yaml
from greenlight.constants import (
    DEFAULT_FULL_TICK_MINUTES,
    DRCI_STATUS_COMMENT_REPOS,
    GATE_ACTIVE_REPOS,
    MAX_FULL_TICK_MINUTES,
    MIN_FULL_TICK_MINUTES,
    PYTORCHBOT_GUARDED_REPOS,
    REPO_CONFIG_PATH,
    TARGET_REPO,
    normalize_repo,
    validate_repo,
)
from greenlight.guards import IterationTimeout
from greenlight.repo_config_yaml import InvalidConfig, check_entry, decode_answer, load, read_local, shown

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    class _Content(Protocol):
        @property
        def size(self) -> int: ...

        @property
        def decoded_content(self) -> bytes: ...

    class _ContentsRepo(Protocol):
        def get_contents(self, path: str) -> _Content | Sequence[_Content]: ...

    class _Requester(Protocol):
        def requestJson(
            self,
            verb: str,
            url: str,
            parameters: dict[str, Any] | None = None,
            headers: dict[str, Any] | None = None,
            *,
            follow_302_redirect: bool = False,
        ) -> tuple[int, dict[str, Any], str]: ...

        def createException(self, status: int, headers: dict[str, Any], output: dict[str, Any]) -> Exception: ...

    class _RequesterClient(Protocol):
        @property
        def requester(self) -> _Requester: ...


logger = logging.getLogger(__name__)

StatusComment = Literal["drci", "greenlight"]
Safety = Literal["pytorchbot", "gate"]
Eligibility = Literal["merge_rules", "write_permission"]
Mode = Literal["shadow", "active", "off"]
MinimumRole = Literal["write", "maintain"]
ChangeSource = Literal["github", "clickhouse"]
SettingsKind = Literal["absent", "valid", "invalid", "unreadable"]

STATUS_COMMENTS: tuple[StatusComment, ...] = get_args(StatusComment)
SAFETIES: tuple[Safety, ...] = get_args(Safety)
ELIGIBILITIES: tuple[Eligibility, ...] = get_args(Eligibility)
MODES: tuple[Mode, ...] = get_args(Mode)
MINIMUM_ROLES: tuple[MinimumRole, ...] = get_args(MinimumRole)
CHANGE_SOURCES: tuple[ChangeSource, ...] = get_args(ChangeSource)
_DEFAULT_MINIMUM_ROLE: MinimumRole = "write"

_ENUMS: dict[str, tuple[str, ...]] = {
    "status_comment": STATUS_COMMENTS,
    "safety": SAFETIES,
    "eligibility": ELIGIBILITIES,
    "mode": MODES,
    "minimum_role": MINIMUM_ROLES,
    "change_source": CHANGE_SOURCES,
}
_OPTIONAL_FIELDS = frozenset({"minimum_role", "change_source"})
_FULL_TICK = "full_tick_minutes"
_KNOWN_KEYS = frozenset({*_ENUMS, _FULL_TICK})
_PINNED_FIELDS = ("status_comment", "safety", "eligibility", "minimum_role")


class _ContentsClient(Protocol):
    def get_repo(self, full_name_or_id: str) -> _ContentsRepo: ...


@dataclass(frozen=True)
class RepoEntry:
    repo: str
    status_comment: StatusComment
    safety: Safety
    eligibility: Eligibility
    mode: Mode
    minimum_role: MinimumRole = _DEFAULT_MINIMUM_ROLE
    change_source: ChangeSource = "github"
    full_tick_minutes: int = DEFAULT_FULL_TICK_MINUTES

    @property
    def strict_base(self) -> bool:
        """Whether the repo takes the strict base rule (``merge_authz.accepts_base_for``): a ``gate`` repo does."""
        return self.safety == "gate"


BUILTIN_PYTORCH = RepoEntry(TARGET_REPO, "drci", "pytorchbot", "merge_rules", "active")


def is_primary(repo: str) -> bool:
    """True for the primary repo, by exact name: the one every pytorch special case asks about."""
    return repo == TARGET_REPO


@dataclass(frozen=True)
class Settings:
    """How GreenLight serves ``repo``: ``entry`` (None: no work at all), ``served`` (False with an entry:
    its safety work only), and ``problem`` (why it is not simply served or absent, or None)."""

    repo: str
    kind: SettingsKind
    entry: RepoEntry | None
    served: bool
    problem: str | None = None


def _outcome(repo: str, kind: SettingsKind, reason: str = "", *, last: Settings | None = None) -> Settings:
    """Settings for an absent, invalid or unreadable file; unreadable serves ``last`` when given."""
    primary = is_primary(repo)
    builtin = BUILTIN_PYTORCH if primary else None
    if kind == "absent":
        return Settings(repo, kind, builtin, served=primary)
    if kind == "invalid":
        action = "safety-only under the built-in entry" if primary else "refused"
        settings = Settings(repo, kind, builtin, served=False, problem=f"invalid config, {action}: {reason}")
    elif last is not None:
        problem = f"config unreadable, serving the last settings read: {reason}"
        settings = Settings(repo, kind, last.entry, served=last.served, problem=problem)
    else:
        action = "serving the built-in entry" if primary else "no work"
        settings = Settings(repo, kind, builtin, served=primary, problem=f"config unreadable, {action}: {reason}")
    logger.error("%s %s: %s", repo, REPO_CONFIG_PATH, settings.problem)
    return settings


def _full_tick_problem(raw: Mapping[object, object]) -> str | None:
    """Why ``raw``'s ``full_tick_minutes`` is unusable: no integer in its range, or set off ``clickhouse``."""
    range_problem = repo_config_yaml.int_problem(_FULL_TICK, raw, MIN_FULL_TICK_MINUTES, MAX_FULL_TICK_MINUTES)
    return range_problem or repo_config_yaml.only_for_problem(_FULL_TICK, raw, "change_source", "clickhouse")


def _entry_problems(raw: Mapping[object, object]) -> list[str]:
    problems = repo_config_yaml.enum_problems(raw, _ENUMS, _OPTIONAL_FIELDS)
    return problems if (tick := _full_tick_problem(raw)) is None else [*problems, tick]


def _cross_field_problems(repo: str, raw: Mapping[object, object]) -> list[str]:
    problems: list[str] = []
    if raw["safety"] == "pytorchbot" and repo not in PYTORCHBOT_GUARDED_REPOS:
        problems.append(f"safety: pytorchbot is only for {sorted(PYTORCHBOT_GUARDED_REPOS)}")
    if raw["status_comment"] == "drci" and normalize_repo(repo) not in DRCI_STATUS_COMMENT_REPOS:
        problems.append(f"status_comment: drci is only for {sorted(DRCI_STATUS_COMMENT_REPOS)}")
    if raw["safety"] == "gate" and raw["mode"] == "active" and normalize_repo(repo) not in GATE_ACTIVE_REPOS:
        problems.append(f"safety: gate with mode: active is only for {sorted(GATE_ACTIVE_REPOS)}")
    if "minimum_role" in raw and raw["eligibility"] != "write_permission":
        problems.append("minimum_role is only for eligibility: write_permission")
    return problems


def _entry(repo: str, raw: Mapping[object, object]) -> RepoEntry:
    """``raw`` as an entry; its fields were already checked against their values."""
    return RepoEntry(repo, **cast("dict[str, Any]", {key: raw[key] for key in _KNOWN_KEYS if key in raw}))


def _primary_change(raw: Mapping[object, object], ignored: list[str]) -> RepoEntry:
    """``BUILTIN_PYTORCH`` with the file's valid change keys; a bad one joins ``ignored`` and stays at its default."""
    changes: dict[str, Any] = {}
    source_problem = repo_config_yaml.field_problem("change_source", raw, CHANGE_SOURCES, optional=True)
    for key, problem in (("change_source", source_problem), (_FULL_TICK, _full_tick_problem(raw))):
        if problem is not None:
            ignored.append(f"{problem}; ignored, it stays {getattr(BUILTIN_PYTORCH, key)!r}")
        elif key in raw:
            changes[key] = raw[key]
    return dataclasses.replace(BUILTIN_PYTORCH, **changes)


def _primary_findings(raw: Mapping[object, object]) -> tuple[list[str], list[str], RepoEntry]:
    """The primary's reasons to be safety-only, what of its file is ignored, and its entry but for ``mode``."""
    ignored: list[str] = []
    for field in _PINNED_FIELDS:
        pinned = getattr(BUILTIN_PYTORCH, field)
        if field not in raw:
            if field not in _OPTIONAL_FIELDS:
                ignored.append(f"{field} is missing; it is pinned to {pinned!r}")
        elif raw[field] != pinned:
            ignored.append(f"{field} {shown(raw[field])} ignored; it is pinned to {pinned!r}")
    entry = _primary_change(raw, ignored)
    if unknown := repo_config_yaml.unknown_keys(raw, _KNOWN_KEYS):
        ignored.append(f"unknown key(s) {unknown} ignored")
    mode_problem = repo_config_yaml.field_problem("mode", raw, MODES, optional=False)
    return ([] if mode_problem is None else [mode_problem]), ignored, entry


def _other_findings(repo: str, raw: Mapping[object, object]) -> tuple[list[str], list[str]]:
    """A non-primary repo's reasons to be refused, and its unknown keys."""
    return _entry_problems(raw) or _cross_field_problems(repo, raw), repo_config_yaml.unknown_keys(raw, _KNOWN_KEYS)


def parse_settings(repo: str, text: str | bytes) -> Settings:
    """``repo``'s settings from its file's text. Never raises for bad content."""
    try:
        raw = load(text)
    except InvalidConfig as exc:
        return _outcome(repo, "invalid", str(exc))
    if is_primary(repo):
        invalid, ignored, entry = _primary_findings(raw)
        for finding in ignored:
            logger.error("%s %s: %s", repo, REPO_CONFIG_PATH, finding)
        if invalid:
            return _outcome(repo, "invalid", "; ".join(invalid))
        return Settings(repo, "valid", dataclasses.replace(entry, mode=cast("Mode", raw["mode"])), served=True)
    invalid, unknown = _other_findings(repo, raw)
    if invalid:
        return _outcome(repo, "invalid", "; ".join(invalid))
    if unknown:
        problem = f"safety-only: unknown key(s) {unknown}"
        logger.error("%s %s: %s", repo, REPO_CONFIG_PATH, problem)
        return Settings(repo, "valid", _entry(repo, raw), served=False, problem=problem)
    return Settings(repo, "valid", _entry(repo, raw), served=True)


def _read_file(client: _ContentsClient, repo: str) -> bytes:
    contents = client.get_repo(repo).get_contents(REPO_CONFIG_PATH)
    check_entry(contents)
    return cast("_Content", contents).decoded_content


def _is_not_found(exc: Exception) -> bool:
    from github import GithubException

    return isinstance(exc, GithubException) and exc.status == 404


def read_settings(client: _ContentsClient, repo: str, *, last: Settings | None = None) -> Settings:
    """``repo``'s settings from its default branch. Re-raises rate limits, ``IterationTimeout`` and bad slugs."""
    validate_repo(repo)
    try:
        data = _read_file(client, repo)
    except InvalidConfig as exc:
        return _outcome(repo, "invalid", str(exc))
    except IterationTimeout:
        raise
    except Exception as exc:
        return _failed_read(repo, exc, last)
    return parse_settings(repo, data)


def _failed_read(repo: str, exc: Exception, last: Settings | None) -> Settings:
    """The absent or unreadable outcome of a read that raised ``exc``; re-raises a rate limit."""
    if github_client.is_rate_limit_error(exc):
        raise exc
    if _is_not_found(exc):
        return _outcome(repo, "absent")
    logger.error("cannot read %s of %s", REPO_CONFIG_PATH, repo, exc_info=exc)
    return _outcome(repo, "unreadable", f"{type(exc).__name__}: {exc}", last=last)


class CachedSettings(NamedTuple):
    """``read_settings_cached``'s outcome and what to pass it next time: the file's ETag and bytes."""

    settings: Settings
    etag: str | None
    raw: bytes | None


def _parsed_body(output: str | bytes) -> Any:
    """``output`` parsed as PyGithub's ``requestJsonAndCheck`` parses a body."""
    if not output:
        return None
    text = output.decode() if isinstance(output, bytes) else output
    try:
        return json.loads(text)
    except ValueError:
        if text.startswith(("{", "[")):
            raise
        return {"data": text}


def read_settings_cached(
    client: _RequesterClient,
    repo: str,
    *,
    last: Settings | None = None,
    cached_etag: str | None = None,
    cached_raw: bytes | None = None,
) -> CachedSettings:
    """``read_settings`` by a conditional GET when both cached values are given: a 304 re-parses ``cached_raw``.
    An unreadable read keeps the cached values; an absent file or an answer that is no usable file entry drops
    them; a file read in full, valid or not, is cached so a 304 re-parses it."""
    validate_repo(repo)
    cached = (cached_etag, cached_raw) if cached_etag is not None and cached_raw is not None else None
    url = f"/repos/{repo}/contents/{urllib.parse.quote(REPO_CONFIG_PATH)}"
    etag: str | None
    try:
        status, headers, output = client.requester.requestJson(
            "GET", url, headers=None if cached is None else {"If-None-Match": cached[0]}, follow_302_redirect=True
        )
        if cached is not None and status == 304:
            etag, raw = cached
        else:
            answer = _parsed_body(output)
            if status >= 400:
                raise client.requester.createException(status, headers, answer)
            etag, raw = headers.get("etag"), decode_answer(answer)
    except InvalidConfig as exc:
        return CachedSettings(_outcome(repo, "invalid", str(exc)), None, None)
    except IterationTimeout:
        raise
    except Exception as exc:
        settings = _failed_read(repo, exc, last)
        if settings.kind == "unreadable":
            return CachedSettings(settings, cached_etag, cached_raw)
        return CachedSettings(settings, None, None)
    return CachedSettings(parse_settings(repo, raw), etag, raw)


def fetch_settings(token: str, repo: str) -> Settings:
    """``read_settings`` with its own patient ``build_authz_client(token)`` that rides out a short rate limit."""
    client = github_client.build_authz_client(token)
    try:
        return read_settings(client, repo)
    finally:
        github_client.close_client(client)


def record_entry(token: str, repo: str) -> tuple[RepoEntry, bool]:
    """``repo``'s entry and whether it is served, for a LAND or NO_LAND. Raises with no usable entry."""
    settings = fetch_settings(token, repo)
    if settings.entry is None or settings.kind == "unreadable":
        why = settings.problem or f"no {REPO_CONFIG_PATH}"
        raise ValueError(f"{repo} has no valid GreenLight settings ({why}); no row is recorded")
    return settings.entry, settings.served


def marker_entry(token: str | None, repo: str) -> tuple[RepoEntry, bool]:
    """``repo``'s entry and whether it is served, for a marker. Never raises; on unreadable/missing config falls
    back to ``BUILTIN_PYTORCH`` (served) on the primary and an unserved shadow entry elsewhere."""
    settings: Settings | None = None
    try:
        if not token:
            raise ValueError("no GitHub token to read it with")
        settings = fetch_settings(token, repo)
    except Exception:
        logger.warning("cannot read %s of %s for a marker; falling back", REPO_CONFIG_PATH, repo, exc_info=True)
    if (settings is None or settings.kind == "unreadable") and is_primary(repo):
        return BUILTIN_PYTORCH, True
    if settings is None or settings.entry is None or settings.kind == "unreadable":
        return RepoEntry(repo, "greenlight", "gate", "merge_rules", "shadow"), False
    return settings.entry, settings.served


def check_file(path: Path, repo: str) -> list[str]:
    """Every problem of the config file at ``path`` for ``repo``; for the primary also what of it is ignored."""
    try:
        raw = read_local(path)
    except OSError as exc:
        return [f"cannot read {path}: {exc}"]
    except InvalidConfig as exc:
        return [str(exc)]
    if is_primary(repo):
        invalid, ignored, _ = _primary_findings(raw)
        return invalid + ignored
    invalid, unknown = _other_findings(repo, raw)
    return invalid + ([f"unknown key(s) {unknown}"] if unknown else [])
