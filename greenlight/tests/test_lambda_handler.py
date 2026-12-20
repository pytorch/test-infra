from __future__ import annotations

import base64
import importlib
import json
import logging
import math
import os
import sys
import time
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from greenlight import cli, discovery, lambda_handler, lambda_state, repo_scan
from greenlight.config import Config
from greenlight.exit_codes import EXIT_OK
from greenlight.guards import ScanDeadline
from greenlight.merge_authz import MergeRulesSnapshot, compile_rule
from greenlight.quota import QuotaGuard, RateLimitActiveError
from greenlight.scan_memory import ScanMemory
from greenlight.scan_store import DiscoveryRecord, EligibilityRecord, MemoryScanStore, StackFallbackRecord
from greenlight.snapshot_cache import SnapshotCache, deserialize_merge_rules, serialize_merge_rules
from tests.test_lambda_state import big_memory

_PEM = "-----BEGIN RSA PRIVATE KEY-----\nline-one\nline-two\n-----END RSA PRIVATE KEY-----\n"
_PEM_B64 = base64.b64encode(_PEM.encode("utf-8")).decode("ascii")
_CH_PASSWORD = "clickhouse-secret-pw"
_TOKEN = "ghs_minted_installation_token"
_SECRET_STORE = "greenlight/prod"
_APP_ID = "123456"
_INSTALLATION_ID = 42
_APP_SLUG = "pytorchgreenlight"
_TABLE = "greenlight-scan-state"
_FUNCTION = "greenlight-scan"
_PRIMARY = "pytorch/pytorch"
_VISION = "pytorch/vision"
_MAX_ENV = lambda_handler._MAX_DISPATCHES_ENV
_WORKERS_ENV = lambda_handler._MAX_WORKERS_ENV
_TTL_ENV = lambda_handler._DISCOVERY_TTL_ENV
# Pinned, not derived from the handler's constants: the default cap exists to keep a cold-start scan
# inside the Lambda timeout, so raising it must be a deliberate two-place edit.
_DEFAULT_MAX = 30
_EXPECTED_PERMISSIONS = {"actions": "write", "pull_requests": "write", "contents": "read", "members": "read"}
_SNAPSHOT = MergeRulesSnapshot(frozenset({"alice"}), (compile_rule("core", ("*",), frozenset({"alice"})),))
_TTL = Config().merge_rules_ttl_seconds


def _worker(repo: object = _PRIMARY) -> dict[str, object]:
    return {"greenlight_worker": True, "repo": repo}


class _Context:
    """A Lambda context whose ``get_remaining_time_in_millis`` returns ``millis``."""

    def __init__(self, millis: object) -> None:
        self.millis = millis

    def get_remaining_time_in_millis(self) -> object:
        return self.millis


class _Scan:
    """Stand-in for ``repo_scan.scan_repo``: records each call and runs ``hook`` in its place."""

    def __init__(self) -> None:
        self.calls: list[tuple[Config, dict[str, Any]]] = []
        self.hook: Any = None

    def __call__(self, config: Config, **kwargs: Any) -> None:
        self.calls.append((config, kwargs))
        if self.hook is not None:
            self.hook(config, kwargs)

    @property
    def kwargs(self) -> dict[str, Any]:
        return self.calls[-1][1]


@pytest.fixture(autouse=True)
def _restore_environ():
    saved = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved)


@pytest.fixture(autouse=True)
def _cold_bot_logins(monkeypatch):
    monkeypatch.setattr(lambda_handler, "_BOT_LOGINS", {})


@pytest.fixture
def env(monkeypatch):
    for name, value in {
        "SECRET_STORE_NAME": _SECRET_STORE,
        "GITHUB_APP_ID": _APP_ID,
        "GITHUB_INSTALLATION_ID": str(_INSTALLATION_ID),
        "CLICKHOUSE_USERNAME": "greenlight-ro",
        "CLICKHOUSE_HOST": "greenlight.clickhouse.cloud",
        "PYTORCH_GREENLIGHT_STATE_TABLE": _TABLE,
        "AWS_LAMBDA_FUNCTION_NAME": _FUNCTION,
    }.items():
        monkeypatch.setenv(name, value)
    for name in ("CLICKHOUSE_ENDPOINT", _MAX_ENV, _WORKERS_ENV, _TTL_ENV, "BOT_LOGIN"):
        monkeypatch.delenv(name, raising=False)


class _Fakes:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.store = MemoryScanStore()
        self.tables: list[str] = []
        self.secrets = MagicMock()
        self.secrets.get_secret_value.return_value = {
            "SecretString": json.dumps({"GITHUB_APP_SECRET": _PEM_B64, "CLICKHOUSE_PASSWORD": _CH_PASSWORD})
        }
        self.lambda_client = MagicMock()
        self.boto3 = MagicMock()
        self.boto3.client.side_effect = self._client
        self.github = MagicMock()
        self.integration = self.github.GithubIntegration.return_value
        self.integration.requester.requestJsonAndCheck.return_value = ({}, {"token": _TOKEN})
        self.integration.get_app.return_value.slug = _APP_SLUG
        self.scan = _Scan()
        self.log_levels: list[str] = []
        monkeypatch.setitem(sys.modules, "boto3", self.boto3)
        # Import the real github module first so monkeypatch restores it on teardown instead of evicting
        # it: a later `from github import ...` would rebuild its exception classes and break isinstance.
        real_github = importlib.import_module("github")
        self.github.GithubException = real_github.GithubException
        self.github.RateLimitExceededException = real_github.RateLimitExceededException
        monkeypatch.setitem(sys.modules, "github", self.github)
        monkeypatch.setattr(lambda_handler, "DynamoScanStore", self._dynamo)
        monkeypatch.setattr(repo_scan, "scan_repo", self.scan)
        monkeypatch.setattr(lambda_handler, "configure_logging", self.log_levels.append)

    def _client(self, service: str, *, region_name: str) -> MagicMock:
        assert region_name == "us-east-1"
        return {"secretsmanager": self.secrets, "lambda": self.lambda_client}[service]

    def _dynamo(self, table: str) -> MemoryScanStore:
        self.tables.append(table)
        return self.store

    def mint_inputs(self) -> list[dict[str, object]]:
        return [call.kwargs["input"] for call in self.integration.requester.requestJsonAndCheck.call_args_list]

    def payloads(self) -> list[dict[str, object]]:
        calls = self.lambda_client.invoke.call_args_list
        assert all(c.kwargs["FunctionName"] == _FUNCTION and c.kwargs["InvocationType"] == "Event" for c in calls)
        return [json.loads(c.kwargs["Payload"]) for c in calls]

    def invoked(self) -> list[object]:
        return [payload["repo"] for payload in self.payloads()]


@pytest.fixture
def fakes(env, monkeypatch):
    return _Fakes(monkeypatch)


def _fresh_discovery(fakes: _Fakes, repos: tuple[str, ...]) -> None:
    fakes.store.save_discovery(DiscoveryRecord(repos, time.time(), discovery.encode_probes({})))


# --- planner ---------------------------------------------------------------------------------------


def test_planner_skips_while_the_rate_limit_latch_holds(fakes):
    fakes.store.trip(time.time() + 100)
    _fresh_discovery(fakes, (_PRIMARY,))

    assert lambda_handler.handler({"source": "aws.events"}, object()) == {"status": "rate_limited"}

    fakes.boto3.client.assert_not_called()
    fakes.github.GithubIntegration.assert_not_called()


def test_planner_serves_cached_discovery_without_loading_the_secret(fakes):
    _fresh_discovery(fakes, (_PRIMARY, _VISION))

    result = lambda_handler.handler({}, object())

    assert result == {"status": "ok", "invoked": [_PRIMARY, _VISION]}
    assert json.loads(json.dumps(result)) == result
    assert fakes.payloads() == [
        {"greenlight_worker": True, "repo": _PRIMARY},
        {"greenlight_worker": True, "repo": _VISION},
    ]
    fakes.secrets.get_secret_value.assert_not_called()
    fakes.github.GithubIntegration.assert_not_called()
    assert fakes.tables == [_TABLE]
    assert fakes.scan.calls == []


def test_planner_refresh_mints_a_contents_read_token_for_every_repo(fakes, monkeypatch):
    listed: list[str] = []

    def list_repos(client: Any) -> list[str]:
        listed.append("called")
        return []

    monkeypatch.setattr(discovery, "list_installation_repos", list_repos)

    assert lambda_handler.handler({}, object()) == {"status": "ok", "invoked": []}

    assert listed == ["called"]
    fakes.secrets.get_secret_value.assert_called_once_with(SecretId=_SECRET_STORE)
    fakes.github.Auth.AppAuth.assert_called_once_with(_APP_ID, _PEM)
    assert fakes.mint_inputs() == [{"permissions": {"contents": "read"}}]
    fakes.lambda_client.invoke.assert_not_called()
    assert "CLICKHOUSE_PASSWORD" not in os.environ or os.environ["CLICKHOUSE_PASSWORD"] != _CH_PASSWORD


def test_planner_passes_the_discovery_ttl(fakes, monkeypatch):
    monkeypatch.setenv(_TTL_ENV, " 90.5 ")
    seen: list[float] = []

    def discover(store: Any, *, mint_token: Any, guard: QuotaGuard, now: float, ttl_seconds: float) -> tuple[str, ...]:
        seen.append(ttl_seconds)
        return ()

    monkeypatch.setattr(discovery, "discover_configured_repos", discover)

    lambda_handler.handler({}, object())

    assert seen == [90.5]


def test_planner_default_discovery_ttl(fakes, monkeypatch):
    seen: list[float] = []

    def discover(store: Any, **kw: Any) -> tuple[str, ...]:
        seen.append(kw["ttl_seconds"])
        return ()

    monkeypatch.setattr(discovery, "discover_configured_repos", discover)

    lambda_handler.handler({}, object())

    assert seen == [600.0]


def test_planner_rate_limited_discovery_skips_the_tick(fakes, monkeypatch):
    def discover(*_args: Any, **_kw: Any) -> tuple[str, ...]:
        raise RateLimitActiveError(time.time() + 60)

    monkeypatch.setattr(discovery, "discover_configured_repos", discover)

    assert lambda_handler.handler({}, object()) == {"status": "rate_limited"}
    fakes.lambda_client.invoke.assert_not_called()


def test_planner_discovery_failure_propagates(fakes, monkeypatch):
    def discover(*_args: Any, **_kw: Any) -> tuple[str, ...]:
        raise ValueError("listing broke")

    monkeypatch.setattr(discovery, "discover_configured_repos", discover)

    with pytest.raises(ValueError, match="listing broke"):
        lambda_handler.handler({}, object())


def _lease(store: MemoryScanStore, repo: str, *, started: float, active: bool) -> None:
    assert store.acquire_lease(repo, "someone", now=started, duration=10_000 if active else 1)


def test_planner_orders_never_started_then_oldest_with_alphabetical_ties(fakes):
    now = time.time()
    repos = (_PRIMARY, "pytorch/a", "pytorch/b", "pytorch/busy", "pytorch/c", "pytorch/old", "pytorch/z")
    _fresh_discovery(fakes, repos)
    _lease(fakes.store, _PRIMARY, started=now - 100, active=False)
    _lease(fakes.store, "pytorch/old", started=now - 500, active=False)
    _lease(fakes.store, "pytorch/c", started=now - 500, active=False)
    _lease(fakes.store, "pytorch/busy", started=now - 50, active=True)

    result = lambda_handler.handler({}, object())

    expected = ["pytorch/a", "pytorch/b", "pytorch/z", "pytorch/c", "pytorch/old", _PRIMARY]
    assert fakes.invoked() == expected
    assert result == {"status": "ok", "invoked": expected}


def test_planner_caps_invocations_at_free_worker_slots(fakes, monkeypatch, caplog):
    monkeypatch.setenv(_WORKERS_ENV, "3")
    now = time.time()
    _fresh_discovery(fakes, ("pytorch/a", "pytorch/b", "pytorch/c", "pytorch/d", "pytorch/e"))
    _lease(fakes.store, "pytorch/a", started=now, active=True)
    _lease(fakes.store, "pytorch/b", started=now, active=True)

    with caplog.at_level(logging.INFO, logger="greenlight.lambda_handler"):
        lambda_handler.handler({}, object())

    assert fakes.invoked() == ["pytorch/c"]
    assert "deferred ['pytorch/d', 'pytorch/e']" in caplog.text


def test_planner_invokes_nothing_when_every_slot_is_leased(fakes, monkeypatch):
    monkeypatch.setenv(_WORKERS_ENV, "2")
    now = time.time()
    _fresh_discovery(fakes, ("pytorch/a", "pytorch/b", "pytorch/c"))
    for repo in ("pytorch/a", "pytorch/b", "pytorch/c"):
        _lease(fakes.store, repo, started=now, active=True)

    assert lambda_handler.handler({}, object()) == {"status": "ok", "invoked": []}
    fakes.boto3.client.assert_not_called()


def test_planner_default_max_workers_is_eight(fakes):
    repos = tuple(f"pytorch/r{index}" for index in range(10))
    _fresh_discovery(fakes, repos)

    lambda_handler.handler({}, object())

    assert fakes.invoked() == list(repos[:8])


def test_planner_isolates_a_failed_invoke(fakes, caplog):
    _fresh_discovery(fakes, ("pytorch/a", "pytorch/b", "pytorch/c"))

    def invoke(**kwargs: Any) -> None:
        if json.loads(kwargs["Payload"])["repo"] == "pytorch/b":
            raise RuntimeError("throttled")

    fakes.lambda_client.invoke.side_effect = invoke

    with (
        caplog.at_level(logging.ERROR, logger="greenlight.lambda_handler"),
        pytest.raises(RuntimeError, match=r"Failed to invoke the worker for \['pytorch/b'\]") as raised,
    ):
        lambda_handler.handler({}, object())

    assert fakes.invoked() == ["pytorch/a", "pytorch/b", "pytorch/c"]
    assert "['pytorch/a', 'pytorch/c']" in str(raised.value)
    assert "pytorch/b" in caplog.text
    assert "throttled" in caplog.text


def test_planner_raises_when_every_invoke_fails(fakes):
    _fresh_discovery(fakes, ("pytorch/a", "pytorch/b"))
    fakes.lambda_client.invoke.side_effect = RuntimeError("AccessDeniedException")

    with pytest.raises(RuntimeError, match=r"\['pytorch/a', 'pytorch/b'\]; invoked \[\]"):
        lambda_handler.handler({}, object())

    assert fakes.invoked() == ["pytorch/a", "pytorch/b"]


def test_planner_requires_its_function_name(fakes, monkeypatch):
    monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME")

    with pytest.raises(ValueError, match="AWS_LAMBDA_FUNCTION_NAME"):
        lambda_handler.handler({}, object())


@pytest.mark.parametrize("flag", ["true", 1, "yes"])
def test_only_a_literal_true_worker_flag_runs_a_worker(fakes, flag):
    _fresh_discovery(fakes, ())

    assert lambda_handler.handler({"greenlight_worker": flag, "repo": _PRIMARY}, object()) == {
        "status": "ok",
        "invoked": [],
    }
    assert fakes.scan.calls == []


# --- worker ----------------------------------------------------------------------------------------


def test_worker_happy_path_runs_the_scan_like_the_cli(fakes):
    def hook(config: Config, kwargs: dict[str, Any]) -> None:
        leases = fakes.store.leases([_PRIMARY])
        assert leases[_PRIMARY].expires_at > time.time()

    fakes.scan.hook = hook

    assert lambda_handler.handler(_worker(), object()) == {"status": "ok", "repo": _PRIMARY}

    fakes.secrets.get_secret_value.assert_called_once_with(SecretId=_SECRET_STORE)
    fakes.github.Auth.AppAuth.assert_called_once_with(_APP_ID, _PEM)
    fakes.github.GithubIntegration.assert_called_once_with(auth=fakes.github.Auth.AppAuth.return_value)
    fakes.integration.requester.requestJsonAndCheck.assert_called_once_with(
        "POST",
        f"/app/installations/{_INSTALLATION_ID}/access_tokens",
        input={"permissions": _EXPECTED_PERMISSIONS, "repositories": ["pytorch", "test-infra"]},
    )
    assert os.environ["CLICKHOUSE_PASSWORD"] == _CH_PASSWORD
    assert os.environ["PYTORCH_GREENLIGHT_GITHUB_TOKEN"] == _TOKEN
    assert os.environ["PYTORCH_GREENLIGHT_MAX_RUNTIME_SECONDS"] == "0"
    assert os.environ["BOT_LOGIN"] == f"{_APP_SLUG}[bot]"
    config, kwargs = fakes.scan.calls[0]
    assert config.github_token == _TOKEN
    assert config.max_runtime_seconds == 0
    assert fakes.log_levels == [config.log_level]
    assert kwargs["repo"] == _PRIMARY
    assert kwargs["max_dispatches"] == _DEFAULT_MAX
    assert kwargs["memories"].keys() == {_PRIMARY}
    assert isinstance(kwargs["build_github"].__self__, QuotaGuard)
    assert kwargs["build_eligibility_github"] == kwargs["build_github"]
    assert fakes.store.leases([_PRIMARY])[_PRIMARY].expires_at == 0.0


def test_worker_scan_arguments_match_the_cli_review_path(fakes, monkeypatch):
    captured: list[Any] = []

    def dispatch(config: Config, run: Any, **kw: Any) -> int:
        captured.append(run)
        return EXIT_OK

    monkeypatch.setattr(cli, "_dispatch", dispatch)
    monkeypatch.setattr(cli, "configure_logging", lambda level: None)
    os.environ["BOT_LOGIN"] = f"{_APP_SLUG}[bot]"
    assert cli.main(["review", "--ref", "main", "--max", str(_DEFAULT_MAX)]) == EXIT_OK
    del os.environ["BOT_LOGIN"]

    lambda_handler.handler(_worker(), object())

    worker_only = {
        "eligibility_caches",
        "memories",
        "build_github",
        "build_eligibility_github",
        "on_memory_checkpoint",
        "stack_resolver",
        "deadline",
        "on_eligibility_checkpoint",
        "on_progress_checkpoint",
    }
    cli_kwargs = {k: v for k, v in captured[0].keywords.items() if k not in worker_only}
    worker_kwargs = {k: v for k, v in fakes.scan.kwargs.items() if k not in worker_only}
    assert captured[0].func is repo_scan.scan_repo
    assert worker_kwargs == cli_kwargs


def test_worker_scan_shares_the_native_stack_fallback_through_the_table(fakes):
    fakes.store.save_stack_fallback(StackFallbackRecord("head_list", time.time() + 600))
    lambda_handler.handler(_worker(), object())

    resolver = fakes.scan.kwargs["stack_resolver"]
    requester = MagicMock()
    requester.requestJsonAndCheck.return_value = ({}, [{"number": 7, "stack": {"base": {"ref": "main"}}}])
    pr = SimpleNamespace(raw_data={"head": {"label": "pytorch:part-2", "ref": "part-2"}})

    assert resolver.trunk(SimpleNamespace(requester=requester), _PRIMARY, 7, pr) == "main"
    requester.graphql_query.assert_not_called()
    assert requester.requestJsonAndCheck.call_args.kwargs["parameters"]["head"] == "pytorch:part-2"


@pytest.mark.parametrize(
    ("repo", "repositories"),
    [
        (_PRIMARY, ["pytorch", "test-infra"]),
        (_VISION, ["test-infra", "vision"]),
        ("pytorch/test-infra", ["test-infra"]),
    ],
)
def test_worker_token_is_scoped_to_the_repo_and_the_dispatch_repo(fakes, repo, repositories):
    lambda_handler.handler(_worker(repo), object())

    assert fakes.mint_inputs() == [{"permissions": _EXPECTED_PERMISSIONS, "repositories": repositories}]
    assert fakes.scan.kwargs["repo"] == repo


@pytest.mark.parametrize("repo", ["meta/pytorch", "pytorch-labs/x"])
def test_worker_refuses_a_repo_of_another_owner(fakes, repo):
    with pytest.raises(ValueError, match="not under 'pytorch'"):
        lambda_handler.handler(_worker(repo), object())

    assert fakes.store.leases([repo]) == {}
    fakes.secrets.get_secret_value.assert_not_called()


@pytest.mark.parametrize("repo", [None, 7, "pytorch", "pytorch/../x"])
def test_worker_refuses_a_malformed_repo(fakes, repo):
    with pytest.raises(ValueError, match="repo"):
        lambda_handler.handler(_worker(repo), object())

    fakes.secrets.get_secret_value.assert_not_called()


def test_worker_skips_while_the_rate_limit_latch_holds(fakes):
    fakes.store.trip(time.time() + 100)

    assert lambda_handler.handler(_worker(), object()) == {"status": "rate_limited", "repo": _PRIMARY}

    assert fakes.store.leases([_PRIMARY]) == {}
    fakes.secrets.get_secret_value.assert_not_called()
    assert fakes.scan.calls == []


def test_worker_skips_a_repo_leased_by_another_worker(fakes):
    assert fakes.store.acquire_lease(_PRIMARY, "other", now=time.time(), duration=330)

    assert lambda_handler.handler(_worker(), object()) == {"status": "leased", "repo": _PRIMARY}

    fakes.secrets.get_secret_value.assert_not_called()
    assert fakes.scan.calls == []
    assert fakes.store.leases([_PRIMARY])[_PRIMARY].expires_at > time.time()


@pytest.mark.parametrize(
    ("context", "duration"),
    [
        pytest.param(_Context(600_000), 630.0, id="remaining-time"),
        pytest.param(_Context(299_500.5), 329.5005, id="float-millis"),
        pytest.param(object(), 330.0, id="no-remaining-time"),
    ],
)
def test_worker_lease_outlives_the_function_timeout(fakes, context, duration):
    durations: list[float] = []
    real = fakes.store.acquire_lease

    def acquire(repo: str, owner: str, *, now: float, duration: float) -> bool:
        durations.append(duration)
        acquired: bool = real(repo, owner, now=now, duration=duration)
        return acquired

    fakes.store.acquire_lease = acquire

    lambda_handler.handler(_worker(), context)

    assert durations == [pytest.approx(duration)]


@pytest.mark.parametrize(
    ("context", "expected"),
    [
        pytest.param(_Context(123_456), 123.456, id="int-millis"),
        pytest.param(_Context(1_500.5), 1.5005, id="float-millis"),
        pytest.param(_Context(0), 0.0, id="zero"),
        pytest.param(object(), None, id="plain-object"),
        pytest.param(SimpleNamespace(get_remaining_time_in_millis=5_000), None, id="not-callable"),
        pytest.param(_Context(True), None, id="bool"),
        pytest.param(_Context(math.nan), None, id="nan"),
        pytest.param(_Context(math.inf), None, id="inf"),
        pytest.param(_Context(-1), None, id="negative"),
        pytest.param(_Context("5000"), None, id="string"),
        pytest.param(_Context(None), None, id="none"),
    ],
)
def test_remaining_seconds_reads_only_a_usable_remaining_time(context, expected):
    assert lambda_handler._remaining_seconds(context) == expected


def test_worker_without_a_usable_remaining_time_warns_and_runs_with_no_deadline(fakes, caplog):
    with caplog.at_level(logging.WARNING, logger="greenlight.lambda_handler"):
        lambda_handler.handler(_worker(), object())

    assert fakes.scan.kwargs["deadline"] is None
    [record] = [r for r in caplog.records if "remaining time" in r.getMessage()]
    assert record.levelno == logging.WARNING
    assert _PRIMARY in record.getMessage()
    assert "330s lease" in record.getMessage()
    assert "no soft deadline" in record.getMessage()


def test_worker_with_a_remaining_time_does_not_warn(fakes, caplog):
    with caplog.at_level(logging.WARNING, logger="greenlight.lambda_handler"):
        lambda_handler.handler(_worker(), _Context(600_000))

    assert "remaining time" not in caplog.text
    assert isinstance(fakes.scan.kwargs["deadline"], ScanDeadline)


def test_worker_samples_the_lease_and_the_deadline_after_a_slow_latch_read(fakes, monkeypatch):
    clock = SimpleNamespace(wall=1_000.0, mono=50.0)
    monkeypatch.setattr(lambda_handler, "time", SimpleNamespace(time=lambda: clock.wall, monotonic=lambda: clock.mono))

    def slow_tripped_until() -> float:
        clock.wall += 35.0
        clock.mono += 35.0
        return 0.0

    started = clock.mono
    context = SimpleNamespace(get_remaining_time_in_millis=lambda: 600_000 - (clock.mono - started) * 1000)
    fakes.store.tripped_until = slow_tripped_until
    leases: list[tuple[float, float]] = []
    real = fakes.store.acquire_lease

    def acquire(repo: str, owner: str, *, now: float, duration: float) -> bool:
        leases.append((now, duration))
        acquired: bool = real(repo, owner, now=now, duration=duration)
        return acquired

    fakes.store.acquire_lease = acquire

    assert lambda_handler.handler(_worker(), context) == {"status": "ok", "repo": _PRIMARY}

    assert leases == [(1_035.0, 595.0)]
    deadline = fakes.scan.kwargs["deadline"]
    assert deadline == ScanDeadline.from_remaining(565.0, start=85.0)
    assert (deadline.scan_at, deadline.dispatch_at, deadline.hard_at) == (85.0 + 490.0, 85.0 + 525.0, 85.0 + 565.0)


def test_worker_releases_the_lease_when_the_scan_fails(fakes):
    def hook(config: Config, kwargs: dict[str, Any]) -> None:
        raise RuntimeError("scan exploded")

    fakes.scan.hook = hook

    with pytest.raises(RuntimeError, match="scan exploded"):
        lambda_handler.handler(_worker(), object())

    assert fakes.store.leases([_PRIMARY])[_PRIMARY].expires_at == 0.0


def test_worker_release_failure_does_not_mask_the_scan_failure(fakes, caplog):
    fakes.scan.hook = lambda config, kwargs: (_ for _ in ()).throw(RuntimeError("scan exploded"))

    def release(repo: str, owner: str) -> None:
        raise OSError("dynamodb down")

    fakes.store.release_lease = release

    with caplog.at_level(logging.ERROR, logger="greenlight.lambda_handler"), pytest.raises(RuntimeError, match="scan"):
        lambda_handler.handler(_worker(), object())

    assert "release the lease" in caplog.text
    assert "dynamodb down" in caplog.text


def test_worker_release_failure_after_a_clean_scan_propagates(fakes):
    def release(repo: str, owner: str) -> None:
        raise OSError("dynamodb down")

    fakes.store.release_lease = release

    with pytest.raises(OSError, match="dynamodb down"):
        lambda_handler.handler(_worker(), object())


def test_worker_memory_round_trips_between_invocations(fakes):
    def first(config: Config, kwargs: dict[str, Any]) -> None:
        kwargs["memories"][_PRIMARY].last_settings_etag = 'W/"first"'

    def second(config: Config, kwargs: dict[str, Any]) -> None:
        assert kwargs["memories"][_PRIMARY].last_settings_etag == 'W/"first"'

    fakes.scan.hook = first
    lambda_handler.handler(_worker(), object())
    fakes.scan.hook = second
    lambda_handler.handler(_worker(), object())

    assert len(fakes.scan.calls) == 2
    assert fakes.scan.calls[0][1]["memories"][_PRIMARY] is not fakes.scan.calls[1][1]["memories"][_PRIMARY]


def test_worker_ignores_stale_memory(fakes):
    stale = ScanMemory()
    stale.last_settings_etag = "old"
    fakes.store.save_memory(_PRIMARY, stale.to_bytes(), now=time.time() - 4000)

    lambda_handler.handler(_worker(), object())

    assert fakes.scan.kwargs["memories"][_PRIMARY].last_settings_etag is None


def test_worker_memory_checkpoint_saves_before_the_scan_ends(fakes):
    def hook(config: Config, kwargs: dict[str, Any]) -> None:
        memory = kwargs["memories"][_PRIMARY]
        memory.last_settings_etag = "checkpointed"
        kwargs["on_memory_checkpoint"](memory)
        data = fakes.store.load_memory(_PRIMARY, now=time.time())
        assert data is not None
        assert ScanMemory.from_bytes(data).last_settings_etag == "checkpointed"
        raise RuntimeError("after the checkpoint")

    fakes.scan.hook = hook

    with pytest.raises(RuntimeError, match="after the checkpoint"):
        lambda_handler.handler(_worker(), object())


def test_worker_memory_checkpoint_failure_propagates(fakes):
    def save(repo: str, data: bytes, *, now: float) -> None:
        raise OSError("table unavailable")

    def hook(config: Config, kwargs: dict[str, Any]) -> None:
        fakes.store.save_memory = save
        with pytest.raises(OSError, match="table unavailable"):
            kwargs["on_memory_checkpoint"](kwargs["memories"][_PRIMARY])
        del fakes.store.save_memory

    fakes.scan.hook = hook

    assert lambda_handler.handler(_worker(), object())["status"] == "ok"


class _MemorySaves:
    """Records each ``save_memory`` the store is asked for; the first ``failures`` of them raise."""

    def __init__(self, store: MemoryScanStore, failures: int = 0) -> None:
        self.store, self.failures, self.real = store, failures, store.save_memory
        self.attempts: list[bytes] = []
        store.save_memory = self  # type: ignore[method-assign]

    def __call__(self, repo: str, data: bytes, *, now: float) -> None:
        self.attempts.append(data)
        if len(self.attempts) <= self.failures:
            raise OSError("throttled")
        self.real(repo, data, now=now)

    def saved(self) -> ScanMemory:
        data = self.store.load_memory(_PRIMARY, now=time.time())
        assert data is not None
        return ScanMemory.from_bytes(data)


_MARK = datetime(2026, 5, 6, 7, 8, 9)


@pytest.mark.parametrize("context", [object(), _Context(600_000)], ids=["no-deadline", "deadline"])
@pytest.mark.parametrize("mark", [None, _MARK], ids=["unmarked", "marked"])
def test_worker_progress_checkpoint_saves_the_memory_mid_tick(fakes, context, mark):
    saves = _MemorySaves(fakes.store)

    def hook(config: Config, kwargs: dict[str, Any]) -> None:
        memory = kwargs["memories"][_PRIMARY]
        memory.last_settings_etag = "mid-tick"
        kwargs["on_progress_checkpoint"](memory, mark_full_tick_at=mark)
        assert len(saves.attempts) == 1
        saved = saves.saved()
        assert saved.last_settings_etag == "mid-tick"
        assert saved._last_full_tick_started == mark
        assert memory._last_full_tick_started is None
        raise RuntimeError("after the checkpoint")

    fakes.scan.hook = hook

    with pytest.raises(RuntimeError, match="after the checkpoint"):
        lambda_handler.handler(_worker(), context)


def test_worker_progress_checkpoint_of_an_oversized_memory_keeps_the_ticks_fingerprints(fakes):
    fakes.store.save_memory(_PRIMARY, big_memory(6000).to_bytes(), now=time.time())

    def hook(config: Config, kwargs: dict[str, Any]) -> None:
        memory = kwargs["memories"][_PRIMARY]
        kwargs["on_progress_checkpoint"](memory)
        data = fakes.store.load_memory(_PRIMARY, now=time.time())
        assert data is not None
        assert ScanMemory.from_bytes(data)._fingerprints == {}
        assert len(memory._fingerprints) == 6000

    fakes.scan.hook = hook

    lambda_handler.handler(_worker(), _Context(600_000))


def test_worker_progress_checkpoint_saves_past_the_dispatch_cutoff(fakes):
    saves = _MemorySaves(fakes.store)

    def hook(config: Config, kwargs: dict[str, Any]) -> None:
        assert kwargs["deadline"].dispatch_expired()
        kwargs["on_progress_checkpoint"](kwargs["memories"][_PRIMARY], mark_full_tick_at=_MARK)
        assert len(saves.attempts) == 1
        assert saves.saved()._last_full_tick_started == _MARK

    fakes.scan.hook = hook

    lambda_handler.handler(_worker(), _Context(0))

    assert len(saves.attempts) == 2
    assert saves.saved()._last_full_tick_started is None


def test_worker_progress_checkpoint_failure_is_logged_and_the_scan_goes_on(fakes, caplog):
    saves = _MemorySaves(fakes.store, failures=1)
    reached: list[str] = []

    def hook(config: Config, kwargs: dict[str, Any]) -> None:
        kwargs["on_progress_checkpoint"](kwargs["memories"][_PRIMARY])
        reached.append("after")

    fakes.scan.hook = hook

    with caplog.at_level(logging.WARNING, logger="greenlight.lambda_handler"):
        assert lambda_handler.handler(_worker(), _Context(600_000))["status"] == "ok"

    assert reached == ["after"]
    [record] = [r for r in caplog.records if "checkpoint the scan memory" in r.getMessage()]
    assert _PRIMARY in record.getMessage()
    assert record.exc_info is not None
    assert "throttled" in caplog.text
    assert len(saves.attempts) == 2
    assert saves.attempts[0] == saves.attempts[1]


def test_worker_final_save_skips_a_memory_unchanged_since_its_checkpoint(fakes):
    saves = _MemorySaves(fakes.store)
    fakes.scan.hook = lambda config, kwargs: kwargs["on_progress_checkpoint"](kwargs["memories"][_PRIMARY])

    lambda_handler.handler(_worker(), _Context(600_000))

    assert len(saves.attempts) == 1


def test_worker_final_save_writes_a_memory_changed_since_its_checkpoint(fakes):
    saves = _MemorySaves(fakes.store)

    def hook(config: Config, kwargs: dict[str, Any]) -> None:
        memory = kwargs["memories"][_PRIMARY]
        kwargs["on_progress_checkpoint"](memory)
        memory.last_settings_etag = "changed"

    fakes.scan.hook = hook

    lambda_handler.handler(_worker(), _Context(600_000))

    assert len(saves.attempts) == 2
    assert saves.saved().last_settings_etag == "changed"


def test_worker_final_save_after_a_marked_checkpoint_writes_the_memory_as_it_is(fakes):
    saves = _MemorySaves(fakes.store)
    fakes.scan.hook = lambda config, kwargs: kwargs["on_progress_checkpoint"](
        kwargs["memories"][_PRIMARY], mark_full_tick_at=_MARK
    )

    lambda_handler.handler(_worker(), _Context(600_000))

    assert len(saves.attempts) == 2
    assert saves.saved()._last_full_tick_started is None


def test_worker_eligibility_checkpoint_saves_a_fresher_snapshot_once(fakes):
    record = _store_eligibility(fakes, fetched_at=time.time() - 100)
    saves: list[EligibilityRecord] = []
    real = fakes.store.save_eligibility

    def save(repo: str, rec: EligibilityRecord) -> None:
        saves.append(rec)
        real(repo, rec)

    fakes.store.save_eligibility = save

    def hook(config: Config, kwargs: dict[str, Any]) -> None:
        kwargs["eligibility_caches"][(_PRIMARY, "merge_rules", "write")].seed(_SNAPSHOT, record.fetched_at + 60)
        kwargs["on_eligibility_checkpoint"]()
        saved = fakes.store.load_eligibility(_PRIMARY)
        assert saved is not None
        assert saved.fetched_at == record.fetched_at + 60
        kwargs["on_eligibility_checkpoint"]()

    fakes.scan.hook = hook

    lambda_handler.handler(_worker(), _Context(600_000))

    assert [rec.fetched_at for rec in saves] == [record.fetched_at + 60]


def test_worker_eligibility_checkpoint_failure_is_logged_and_the_final_save_retries(fakes, caplog):
    record = _store_eligibility(fakes, fetched_at=time.time() - 100)
    attempts: list[float] = []
    real = fakes.store.save_eligibility

    def save(repo: str, rec: EligibilityRecord) -> None:
        attempts.append(rec.fetched_at)
        if len(attempts) == 1:
            raise OSError("throttled")
        real(repo, rec)

    fakes.store.save_eligibility = save
    reached: list[str] = []

    def hook(config: Config, kwargs: dict[str, Any]) -> None:
        kwargs["eligibility_caches"][(_PRIMARY, "merge_rules", "write")].seed(_SNAPSHOT, record.fetched_at + 60)
        kwargs["on_eligibility_checkpoint"]()
        reached.append("after")

    fakes.scan.hook = hook

    with caplog.at_level(logging.WARNING, logger="greenlight.lambda_handler"):
        assert lambda_handler.handler(_worker(), _Context(600_000))["status"] == "ok"

    assert reached == ["after"]
    [log] = [r for r in caplog.records if "checkpoint the eligibility snapshot" in r.getMessage()]
    assert _PRIMARY in log.getMessage()
    assert log.exc_info is not None
    assert attempts == [record.fetched_at + 60, record.fetched_at + 60]
    saved = fakes.store.load_eligibility(_PRIMARY)
    assert saved is not None
    assert saved.fetched_at == record.fetched_at + 60


def test_worker_saves_an_oversized_memory_without_its_fingerprints(fakes, caplog):
    big = big_memory(6000)
    big.last_settings_etag = "kept"
    assert len(big.to_bytes()) > lambda_state.MAX_MEMORY_BYTES

    def hook(config: Config, kwargs: dict[str, Any]) -> None:
        kwargs["memories"][_PRIMARY] = big

    fakes.scan.hook = hook
    fakes.store.save_memory(_PRIMARY, big.to_bytes(), now=time.time())

    with caplog.at_level(logging.WARNING, logger="greenlight.lambda_state"):
        lambda_handler.handler(_worker(), object())

    data = fakes.store.load_memory(_PRIMARY, now=time.time())
    assert data is not None
    assert len(data) < lambda_state.MAX_MEMORY_BYTES
    saved = ScanMemory.from_bytes(data)
    assert saved.last_settings_etag == "kept"
    assert saved._fingerprints == {}
    assert _PRIMARY in caplog.text
    assert "without its kept fingerprints" in caplog.text


def test_worker_keeps_the_fingerprints_of_a_memory_under_the_cap(fakes):
    memory = big_memory(10)
    fakes.store.save_memory(_PRIMARY, memory.to_bytes(), now=time.time())

    lambda_handler.handler(_worker(), object())

    data = fakes.store.load_memory(_PRIMARY, now=time.time())
    assert data is not None
    assert len(ScanMemory.from_bytes(data)._fingerprints) == 10


def _store_eligibility(fakes: _Fakes, **fields: Any) -> EligibilityRecord:
    record = EligibilityRecord(
        **{
            "eligibility": "merge_rules",
            "minimum_role": "write",
            "fetched_at": time.time() - 10,
            "data": serialize_merge_rules(_SNAPSHOT),
            **fields,
        }
    )
    fakes.store.save_eligibility(_PRIMARY, record)
    return record


def test_worker_seeds_a_usable_eligibility_snapshot_and_does_not_resave_it(fakes):
    record = _store_eligibility(fakes)
    saves: list[EligibilityRecord] = []
    real = fakes.store.save_eligibility

    def save(repo: str, rec: EligibilityRecord) -> None:
        saves.append(rec)
        real(repo, rec)

    fakes.store.save_eligibility = save

    lambda_handler.handler(_worker(), object())

    caches = fakes.scan.kwargs["eligibility_caches"]
    state = caches[(_PRIMARY, "merge_rules", "write")].state()
    assert state is not None
    assert state[1] == record.fetched_at
    assert state[0] == _SNAPSHOT
    assert saves == []


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"eligibility": "everyone"}, id="unknown-eligibility"),
        pytest.param({"minimum_role": "admin"}, id="unknown-role"),
        pytest.param({"fetched_at": time.time() - 3 * _TTL - 5}, id="too-old"),
        pytest.param({"fetched_at": time.time() + 3600}, id="future"),
        pytest.param({"data": b"corrupt"}, id="corrupt"),
    ],
)
def test_worker_ignores_an_unusable_eligibility_snapshot(fakes, fields):
    _store_eligibility(fakes, **fields)

    lambda_handler.handler(_worker(), object())

    assert fakes.scan.kwargs["eligibility_caches"] == {}


def _fetch(caches: repo_scan.EligibilityCaches, key: Any, snapshot: MergeRulesSnapshot, at: float) -> None:
    cache: SnapshotCache[Any, MergeRulesSnapshot] = SnapshotCache(
        lambda c: snapshot, ttl_seconds=1, max_stale_seconds=1
    )
    cache.seed(snapshot, at)
    caches[key] = cache


def test_worker_saves_the_newest_eligibility_snapshot_the_scan_fetched(fakes):
    _store_eligibility(fakes, fetched_at=time.time() - 100)
    newer = MergeRulesSnapshot(frozenset({"bob"}), (compile_rule("all", ("*",), frozenset({"bob"})),))
    now = time.time()

    def hook(config: Config, kwargs: dict[str, Any]) -> None:
        caches = kwargs["eligibility_caches"]
        _fetch(caches, (_PRIMARY, "write_permission", "maintain"), newer, now)
        _fetch(caches, (_PRIMARY, "write_permission", "write"), _SNAPSHOT, now - 50)
        _fetch(caches, (_VISION, "merge_rules", "write"), _SNAPSHOT, now + 50)

    fakes.scan.hook = hook

    lambda_handler.handler(_worker(), object())

    saved = fakes.store.load_eligibility(_PRIMARY)
    assert saved is not None
    assert (saved.eligibility, saved.minimum_role, saved.fetched_at) == ("write_permission", "maintain", now)
    assert deserialize_merge_rules(saved.data) == newer
    assert fakes.store.load_eligibility(_VISION) is None


def test_worker_saves_an_advanced_eligibility_snapshot_even_when_the_scan_fails(fakes):
    record = _store_eligibility(fakes, fetched_at=time.time() - 100)

    def hook(config: Config, kwargs: dict[str, Any]) -> None:
        kwargs["eligibility_caches"][(_PRIMARY, "merge_rules", "write")].seed(_SNAPSHOT, record.fetched_at + 60)
        raise RuntimeError("review failed")

    fakes.scan.hook = hook

    with pytest.raises(RuntimeError, match="review failed"):
        lambda_handler.handler(_worker(), object())

    saved = fakes.store.load_eligibility(_PRIMARY)
    assert saved is not None
    assert saved.fetched_at == record.fetched_at + 60


def test_worker_save_failure_does_not_mask_the_scan_failure(fakes, caplog):
    fakes.scan.hook = lambda config, kwargs: (_ for _ in ()).throw(RuntimeError("review failed"))

    def save(repo: str, data: bytes, *, now: float) -> None:
        raise OSError("item too large")

    fakes.store.save_memory = save

    with (
        caplog.at_level(logging.ERROR, logger="greenlight.lambda_handler"),
        pytest.raises(RuntimeError, match="review failed"),
    ):
        lambda_handler.handler(_worker(), object())

    assert "save the scan state of pytorch/pytorch" in caplog.text
    assert "item too large" in caplog.text
    assert fakes.store.leases([_PRIMARY])[_PRIMARY].expires_at == 0.0


def test_worker_save_failure_after_a_clean_scan_propagates(fakes):
    def save(repo: str, data: bytes, *, now: float) -> None:
        raise OSError("item too large")

    fakes.store.save_memory = save

    with pytest.raises(OSError, match="item too large"):
        lambda_handler.handler(_worker(), object())

    assert fakes.store.leases([_PRIMARY])[_PRIMARY].expires_at == 0.0


def test_worker_bot_login_is_resolved_once_per_app(fakes):
    lambda_handler.handler(_worker(), object())
    lambda_handler.handler(_worker(_VISION), object())

    fakes.integration.get_app.assert_called_once_with()
    assert fakes.scan.calls[1][1]["bot_login"] == f"{_APP_SLUG}[bot]"


@pytest.mark.parametrize("slug", [pytest.param("", id="empty"), pytest.param(None, id="absent")])
def test_worker_unusable_app_slug_raises(fakes, slug):
    fakes.integration.get_app.return_value.slug = slug

    # An empty or missing slug yields a login that matches none of greenlight's reviews, so the
    # dismissal would report success having revoked nothing. None is the dangerous one: "None[bot]"
    # is App-shaped.
    with pytest.raises(ValueError, match="unusable app slug"):
        lambda_handler.handler(_worker(), object())

    assert "BOT_LOGIN" not in os.environ
    assert fakes.scan.calls == []
    assert fakes.store.leases([_PRIMARY])[_PRIMARY].expires_at == 0.0


@pytest.mark.parametrize("missing", ["GITHUB_APP_SECRET", "CLICKHOUSE_PASSWORD"])
def test_worker_secret_missing_key_raises(fakes, missing):
    secret = {"GITHUB_APP_SECRET": _PEM_B64, "CLICKHOUSE_PASSWORD": _CH_PASSWORD}
    del secret[missing]
    fakes.secrets.get_secret_value.return_value = {"SecretString": json.dumps(secret)}

    with pytest.raises(ValueError, match=missing) as exc_info:
        lambda_handler.handler(_worker(), object())

    assert _SECRET_STORE in str(exc_info.value)
    assert fakes.scan.calls == []


def test_worker_token_mint_error_propagates(fakes):
    fakes.integration.requester.requestJsonAndCheck.side_effect = RuntimeError("installation token mint failed")

    with pytest.raises(RuntimeError, match="installation token mint failed"):
        lambda_handler.handler(_worker(), object())

    assert fakes.scan.calls == []


def test_worker_token_response_missing_token_raises(fakes):
    fakes.integration.requester.requestJsonAndCheck.return_value = ({}, {})

    with pytest.raises(ValueError, match="installation token response"):
        lambda_handler.handler(_worker(), object())


# --- environment -----------------------------------------------------------------------------------


@pytest.mark.parametrize("event", [{}, _worker()], ids=["planner", "worker"])
@pytest.mark.parametrize(
    "missing",
    [
        "SECRET_STORE_NAME",
        "GITHUB_APP_ID",
        "GITHUB_INSTALLATION_ID",
        "CLICKHOUSE_USERNAME",
        "PYTORCH_GREENLIGHT_STATE_TABLE",
    ],
)
def test_missing_env_raises_before_any_work(fakes, monkeypatch, event, missing):
    monkeypatch.delenv(missing)

    with pytest.raises(ValueError, match=missing):
        lambda_handler.handler(event, object())

    assert fakes.tables == []
    fakes.boto3.client.assert_not_called()


def test_missing_clickhouse_host_and_endpoint_raises(fakes, monkeypatch):
    monkeypatch.delenv("CLICKHOUSE_HOST")

    with pytest.raises(ValueError, match="CLICKHOUSE_HOST or CLICKHOUSE_ENDPOINT"):
        lambda_handler.handler(_worker(), object())


def test_clickhouse_endpoint_alone_is_enough(fakes, monkeypatch):
    monkeypatch.delenv("CLICKHOUSE_HOST")
    monkeypatch.setenv("CLICKHOUSE_ENDPOINT", "https://greenlight.clickhouse.cloud:8443")

    assert lambda_handler.handler(_worker(), object())["status"] == "ok"


def test_non_numeric_installation_id_raises(fakes, monkeypatch):
    monkeypatch.setenv("GITHUB_INSTALLATION_ID", "not-a-number")

    with pytest.raises(ValueError, match="invalid literal for int"):
        lambda_handler.handler(_worker(), object())


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param("", _DEFAULT_MAX, id="empty"),
        pytest.param("   ", _DEFAULT_MAX, id="whitespace"),
        pytest.param("5", 5, id="lower"),
        pytest.param("31", 31, id="above_default"),
        pytest.param("  7  ", 7, id="padded"),
        # Zero is a valid setting, not a blank: it pauses dispatching without pausing the scan.
        pytest.param("0", 0, id="zero"),
        pytest.param("-0", 0, id="negative-zero"),
    ],
)
def test_max_dispatches_reaches_the_scan(fakes, monkeypatch, raw, expected):
    monkeypatch.setenv(_MAX_ENV, raw)

    lambda_handler.handler(_worker(), object())

    assert fakes.scan.kwargs["max_dispatches"] == expected


@pytest.mark.parametrize(
    ("name", "raw"),
    [
        pytest.param(_MAX_ENV, "thirty", id="max-word"),
        pytest.param(_MAX_ENV, "30.5", id="max-float"),
        pytest.param(_MAX_ENV, "-1", id="max-negative"),
        pytest.param(_WORKERS_ENV, "0", id="workers-zero"),
        pytest.param(_WORKERS_ENV, "-2", id="workers-negative"),
        pytest.param(_WORKERS_ENV, "1.5", id="workers-float"),
        pytest.param(_WORKERS_ENV, "eight", id="workers-word"),
        pytest.param(_TTL_ENV, "0", id="ttl-zero"),
        pytest.param(_TTL_ENV, "-5", id="ttl-negative"),
        pytest.param(_TTL_ENV, "nan", id="ttl-nan"),
        pytest.param(_TTL_ENV, "inf", id="ttl-inf"),
        pytest.param(_TTL_ENV, "ten", id="ttl-word"),
    ],
)
@pytest.mark.parametrize("event", [{}, _worker()], ids=["planner", "worker"])
def test_malformed_numeric_env_raises_before_any_work(fakes, monkeypatch, name, raw, event):
    monkeypatch.setenv(name, raw)

    with pytest.raises(ValueError, match=name) as exc_info:
        lambda_handler.handler(event, object())

    assert repr(raw) in str(exc_info.value)
    assert fakes.tables == []
    fakes.github.GithubIntegration.assert_not_called()


def test_worker_scan_failure_propagates(fakes):
    fakes.scan.hook = lambda config, kwargs: (_ for _ in ()).throw(RuntimeError("cli main exploded"))

    with pytest.raises(RuntimeError, match="cli main exploded"):
        lambda_handler.handler(_worker(), object())
