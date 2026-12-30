"""Grafana's provisioning API for one rule group: read, replace, delete.

Writes carry no X-Disable-Provenance header, so the rules get provenance
"api": the UI can't edit them, and only this tool writes them (silences still
work). The group GET leaves provenance out; the single-rule GET has it. Only
a 404 reads as absent: any other answer that isn't the object asked for is an
incomplete read, refused. Redirects are never followed (urllib would send the
token on to wherever they point). Tests swap in a fake
(tests/test_ci_cost_alerts.py).
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any, Dict, Optional, Protocol
from urllib.parse import quote, urlsplit

from torchci.ci_cost import settings


# Characters of an error's message shown.
MAX_MESSAGE = 200


class GrafanaError(Exception):
    """A Grafana call failed (reported as an error, exit 1); status is the
    HTTP status, if Grafana answered."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


class Client(Protocol):
    def get_group(self, folder_uid: str, group: str) -> Optional[Dict[str, Any]]:
        """The group as Grafana stores it, with at least one rule (Grafana
        has no empty groups); None if it (or its folder) doesn't exist."""
        ...

    def put_group(self, folder_uid: str, group: str, body: Dict[str, Any]) -> None:
        """Replace the group: rules missing from body are deleted."""
        ...

    def delete_group(self, folder_uid: str, group: str) -> None: ...

    def get_rule(self, uid: str) -> Optional[Dict[str, Any]]:
        """One rule, wherever it is, with its folderUID, ruleGroup and
        provenance; None if there's no such rule."""
        ...


def group_problem(got: Any) -> Optional[str]:
    """Why a group GET's answer isn't a whole group; None when it is. Grafana
    answers 404 for a group without rules (GetRuleGroup), so a group must
    have some."""
    rules = got.get("rules") if isinstance(got, dict) else None
    if not isinstance(rules, list):
        return "no rules list"
    if not rules:
        return "an empty rules list"
    if not all(isinstance(r, dict) and isinstance(r.get("uid"), str) for r in rules):
        return "a rule that isn't an object with a UID"
    return None


def rule_problem(got: Any, uid: str) -> Optional[str]:
    """Why a single-rule GET's answer isn't the rule asked for; None when it
    is."""
    if not isinstance(got, dict) or got.get("uid") != uid:
        return f"not rule {uid}"
    return None


def url() -> str:
    """GRAFANA_URL (settings.GRAFANA_URL by default): https://<host>[:port]
    only, so no credential can reach a message."""
    text = (os.environ.get("GRAFANA_URL") or settings.GRAFANA_URL).strip()
    try:
        parts = urlsplit(text)
        port_ok = parts.port is None or parts.port > 0
    except ValueError:  # a port that isn't a number
        parts, port_ok = urlsplit(""), False
    if (
        not port_ok
        or parts.scheme != "https"
        or "@" in text
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or not re.fullmatch(r"[a-z0-9.-]+", parts.hostname or "")
    ):
        raise GrafanaError("GRAFANA_URL must be just https://<host>[:port]")
    return text.rstrip("/")


def _path(folder_uid: str, group: str) -> str:
    return (
        f"/api/v1/provisioning/folder/{quote(folder_uid, safe='')}"
        f"/rule-groups/{quote(group, safe='')}"
    )


def _message(body: bytes, token: str) -> str:
    """Grafana's error message, from its JSON body: the message field only,
    one line, MAX_MESSAGE characters at most, never the token. Any other body
    (which could quote anything) is left out."""
    try:
        message = json.loads(body).get("message")
    except (ValueError, AttributeError):
        return ""
    if not isinstance(message, str):
        return ""
    text = " ".join(message.split()).replace(token, "***")
    return text[:MAX_MESSAGE] + ("..." if len(text) > MAX_MESSAGE else "")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuses every redirect: urllib resends a GET's headers, the token
    included, to wherever a redirect points, another host too."""

    def redirect_request(  # type: ignore[override]
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)


class Http:
    """The provisioning API over HTTPS (GRAFANA_URL, GRAFANA_TOKEN). The token
    is read on first use and never printed."""

    def __init__(self, timeout: float = settings.GRAFANA_TIMEOUT_S) -> None:
        self.timeout = timeout
        self.opener = urllib.request.build_opener(NoRedirect())

    def _send(
        self, method: str, path: str, body: Optional[Dict[str, Any]] = None
    ) -> Any:
        token = os.environ.get("GRAFANA_TOKEN", "").strip()
        if not token:
            raise GrafanaError(
                "GRAFANA_TOKEN is not set: a Grafana service account token"
            )
        # Python's error for a bad header value quotes it, token and all.
        if not re.fullmatch(r"[\x21-\x7e]+", token):
            raise GrafanaError(
                "GRAFANA_TOKEN has characters an HTTP header can't carry"
                " (a space, a line break or non-ASCII)"
            )
        req = urllib.request.Request(
            url() + path,
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "torchci-ci-cost",
            },
        )
        try:
            with self.opener.open(req, timeout=self.timeout) as res:
                raw = res.read()
        except urllib.error.HTTPError as e:
            if 300 <= e.code < 400:
                raise GrafanaError(
                    f"{method} {path}: HTTP {e.code}, a redirect: not followed;"
                    " GRAFANA_URL must be Grafana itself",
                    e.code,
                ) from None
            message = _message(e.read(), token)
            raise GrafanaError(
                f"{method} {path}: HTTP {e.code}" + (f": {message}" if message else ""),
                e.code,
            ) from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            reason = getattr(e, "reason", None) or type(e).__name__
            raise GrafanaError(f"{method} {url()}{path}: {reason}") from None
        except ValueError:  # its message can quote a header, so it's left out
            raise GrafanaError(
                f"{method} {url()}{path}: the request couldn't be built"
            ) from None
        try:
            return json.loads(raw) if raw.strip() else None
        except ValueError:
            raise GrafanaError(f"{method} {path}: the answer isn't JSON") from None

    def get_group(self, folder_uid: str, group: str) -> Optional[Dict[str, Any]]:
        path = _path(folder_uid, group)
        try:
            got = self._send("GET", path)
        except GrafanaError as e:
            # No folder or no group: nothing there yet.
            if e.status == 404:
                return None
            raise
        problem = group_problem(got)
        if problem:
            raise GrafanaError(
                f"GET {path}: HTTP 200 with {problem}: an incomplete read"
            )
        return got

    def put_group(self, folder_uid: str, group: str, body: Dict[str, Any]) -> None:
        # Grafana answers with the body it was sent; callers read the group back.
        self._send("PUT", _path(folder_uid, group), body)

    def delete_group(self, folder_uid: str, group: str) -> None:
        self._send("DELETE", _path(folder_uid, group))

    def get_rule(self, uid: str) -> Optional[Dict[str, Any]]:
        path = f"/api/v1/provisioning/alert-rules/{quote(uid, safe='')}"
        try:
            got = self._send("GET", path)
        except GrafanaError as e:
            if e.status == 404:
                return None
            raise
        problem = rule_problem(got, uid)
        if problem:
            raise GrafanaError(f"GET {path}: HTTP 200, {problem}: an incomplete read")
        return got
