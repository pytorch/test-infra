"""A repo's GreenLight config: ``.github/greenlight/config.yml`` on its own default branch.

``parse_settings`` and ``read_settings`` return a ``Settings`` (absent, valid, invalid, unreadable), and
``read_settings_cached`` the same outcome by an ETag-conditional read; rate limits and ``IterationTimeout``
re-raise. The primary (``TARGET_REPO``) reads only ``mode`` (other fields stay pinned to ``BUILTIN_PYTORCH``;
mismatches and unknown keys are logged and ignored). A non-primary file with unknown keys is safety-only. See REPOS.md.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, Protocol, cast, get_args

from greenlight import github_client
from greenlight.constants import (
    CONFIG_MAX_BYTES,
    DRCI_STATUS_COMMENT_REPOS,
    PYTORCHBOT_GUARDED_REPOS,
    REPO_CONFIG_PATH,
    TARGET_REPO,
    normalize_repo,
    validate_repo,
)
from greenlight.guards import IterationTimeout
from greenlight.repo_config_yaml import InvalidConfig, check_entry, check_stat, cut, decode_answer, load, shown, too_big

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
SettingsKind = Literal["absent", "valid", "invalid", "unreadable"]

STATUS_COMMENTS: tuple[StatusComment, ...] = get_args(StatusComment)
SAFETIES: tuple[Safety, ...] = get_args(Safety)
ELIGIBILITIES: tuple[Eligibility, ...] = get_args(Eligibility)
MODES: tuple[Mode, ...] = get_args(Mode)
MINIMUM_ROLES: tuple[MinimumRole, ...] = get_args(MinimumRole)
_DEFAULT_MINIMUM_ROLE: MinimumRole = "write"

_ENUMS: dict[str, tuple[str, ...]] = {
    "status_comment": STATUS_COMMENTS,
    "safety": SAFETIES,
    "eligibility": ELIGIBILITIES,
    "mode": MODES,
    "minimum_role": MINIMUM_ROLES,
}
_OPTIONAL_FIELDS = frozenset({"minimum_role"})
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


def _field_problem(field: str, raw: Mapping[object, object]) -> str | None:
    """Why ``raw``'s ``field`` is not one of its values, or None; an optional field may be absent."""
    if field not in raw:
        return None if field in _OPTIONAL_FIELDS else f"{field} is missing"
    value, allowed = raw[field], _ENUMS[field]
    if not isinstance(value, str):
        return f"{field} must be a string, got {type(value).__name__}"
    if value not in allowed:
        return f"{field} {shown(value)} is not one of {list(allowed)}"
    return None


def _entry_problems(raw: Mapping[object, object]) -> list[str]:
    return [problem for field in _ENUMS if (problem := _field_problem(field, raw)) is not None]


def _cross_field_problems(repo: str, raw: Mapping[object, object]) -> list[str]:
    problems: list[str] = []
    if raw["safety"] == "pytorchbot" and repo not in PYTORCHBOT_GUARDED_REPOS:
        problems.append(f"safety: pytorchbot is only for {sorted(PYTORCHBOT_GUARDED_REPOS)}")
    if raw["status_comment"] == "drci" and normalize_repo(repo) not in DRCI_STATUS_COMMENT_REPOS:
        problems.append(f"status_comment: drci is only for {sorted(DRCI_STATUS_COMMENT_REPOS)}")
    if raw["safety"] == "gate" and raw["mode"] == "active":
        problems.append("safety: gate cannot be active in this release")
    if "minimum_role" in raw and raw["eligibility"] != "write_permission":
        problems.append("minimum_role is only for eligibility: write_permission")
    return problems


def _entry(repo: str, raw: Mapping[object, object]) -> RepoEntry:
    """``raw`` as an entry; its fields were already checked against their values."""
    return RepoEntry(
        repo,
        status_comment=cast("StatusComment", raw["status_comment"]),
        safety=cast("Safety", raw["safety"]),
        eligibility=cast("Eligibility", raw["eligibility"]),
        mode=cast("Mode", raw["mode"]),
        minimum_role=cast("MinimumRole", raw.get("minimum_role", _DEFAULT_MINIMUM_ROLE)),
    )


def _unknown_keys(raw: Mapping[object, object]) -> list[str]:
    return sorted(cut(str(key)) for key in raw if key not in _ENUMS)


def _primary_findings(raw: Mapping[object, object]) -> tuple[list[str], list[str]]:
    """The primary's reasons to be safety-only, and what of its file is ignored."""
    ignored: list[str] = []
    for field in _PINNED_FIELDS:
        pinned = getattr(BUILTIN_PYTORCH, field)
        if field not in raw:
            if field not in _OPTIONAL_FIELDS:
                ignored.append(f"{field} is missing; it is pinned to {pinned!r}")
        elif raw[field] != pinned:
            ignored.append(f"{field} {shown(raw[field])} ignored; it is pinned to {pinned!r}")
    if unknown := _unknown_keys(raw):
        ignored.append(f"unknown key(s) {unknown} ignored")
    mode_problem = _field_problem("mode", raw)
    return ([] if mode_problem is None else [mode_problem]), ignored


def _other_findings(repo: str, raw: Mapping[object, object]) -> tuple[list[str], list[str]]:
    """A non-primary repo's reasons to be refused, and its unknown keys."""
    return _entry_problems(raw) or _cross_field_problems(repo, raw), _unknown_keys(raw)


def parse_settings(repo: str, text: str | bytes) -> Settings:
    """``repo``'s settings from its file's text. Never raises for bad content."""
    try:
        raw = load(text)
    except InvalidConfig as exc:
        return _outcome(repo, "invalid", str(exc))
    if is_primary(repo):
        invalid, ignored = _primary_findings(raw)
        for finding in ignored:
            logger.error("%s %s: %s", repo, REPO_CONFIG_PATH, finding)
        if invalid:
            return _outcome(repo, "invalid", "; ".join(invalid))
        mode = cast("Mode", raw["mode"])
        return Settings(repo, "valid", dataclasses.replace(BUILTIN_PYTORCH, mode=mode), served=True)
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
        check_stat(path.lstat(), path)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as handle:
            check_stat(os.fstat(handle.fileno()), path)
            data = handle.read(CONFIG_MAX_BYTES + 1)
        if len(data) > CONFIG_MAX_BYTES:
            raise InvalidConfig(too_big(len(data)))
        raw = load(data)
    except OSError as exc:
        return [f"cannot read {path}: {exc}"]
    except InvalidConfig as exc:
        return [str(exc)]
    if is_primary(repo):
        invalid, ignored = _primary_findings(raw)
        return invalid + ignored
    invalid, unknown = _other_findings(repo, raw)
    return invalid + ([f"unknown key(s) {unknown}"] if unknown else [])
