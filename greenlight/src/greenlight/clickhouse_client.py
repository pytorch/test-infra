"""ClickHouse connection helper for the greenlight service.

Connection settings come from the standard ``CLICKHOUSE_*`` environment variables. The
returned client is used for the service's read (SELECT) queries; verdict writes go
through the S3 -> replicator path (see ``verdict``), not a direct INSERT from here.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from clickhouse_connect.driver.client import Client

logger = logging.getLogger(__name__)

_DEFAULT_PORT = 8443
_CLICKHOUSE_CLOUD_DOMAIN = ".clickhouse.cloud"
_ENV_HELP = (
    "Set CLICKHOUSE_HOST (or its alias CLICKHOUSE_ENDPOINT), CLICKHOUSE_USERNAME, "
    "CLICKHOUSE_PASSWORD (and optionally CLICKHOUSE_PORT, default 8443)."
)


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ValueError(f"{name} is required to connect to ClickHouse. {_ENV_HELP}")
    return value


def _host_from_env() -> str:
    raw = os.environ.get("CLICKHOUSE_HOST") or os.environ.get("CLICKHOUSE_ENDPOINT")
    if not raw:
        raise ValueError(f"CLICKHOUSE_HOST is required to connect to ClickHouse. {_ENV_HELP}")
    return raw.removeprefix("https://").removesuffix(":8443")


def _port_from_env() -> int:
    raw = os.environ.get("CLICKHOUSE_PORT")
    if not raw:
        return _DEFAULT_PORT
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"CLICKHOUSE_PORT must be an integer, got {raw!r}") from exc


def _ensure_clickhouse_cloud_no_proxy() -> None:
    # clickhouse_connect's TLS to *.clickhouse.cloud fails through a corporate proxy;
    # excluding the domain from NO_PROXY/no_proxy routes it directly.
    for var in ("NO_PROXY", "no_proxy"):
        entries = [e.strip() for e in os.environ.get(var, "").split(",") if e.strip()]
        if _CLICKHOUSE_CLOUD_DOMAIN not in entries:
            os.environ[var] = ",".join([*entries, _CLICKHOUSE_CLOUD_DOMAIN])


def connect(*, connect_timeout: int | None = None, send_receive_timeout: int | None = None) -> Client:
    """Open a client; each timeout (seconds) reaches ``clickhouse_connect`` only when given, else its default applies.

    These are client-side HTTP timeouts, not query SETTINGS: a ``readonly=1`` user refuses per-query SETTINGS.
    """
    host = _host_from_env()
    username = _require_env("CLICKHOUSE_USERNAME")
    password = _require_env("CLICKHOUSE_PASSWORD")
    port = _port_from_env()
    _ensure_clickhouse_cloud_no_proxy()
    import clickhouse_connect  # lazy: keeps this module importable without the dep

    timeouts: dict[str, Any] = {
        name: value
        for name, value in (("connect_timeout", connect_timeout), ("send_receive_timeout", send_receive_timeout))
        if value is not None
    }
    client: Client = clickhouse_connect.get_client(
        host=host,
        username=username,
        password=password,
        port=port,
        secure=True,
        interface="https",
        **timeouts,
    )
    return client
