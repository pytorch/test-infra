import errno
import fcntl
import logging
import math
import signal
import threading
import time

import pytest

from greenlight import guards
from greenlight.guards import (
    IterationTimeout,
    LockError,
    ScanDeadline,
    SingleInstanceError,
    hard_deadline,
    iteration_timeout,
    single_instance_lock,
)


def test_exception_hierarchy():
    assert issubclass(SingleInstanceError, RuntimeError)
    assert issubclass(IterationTimeout, TimeoutError)


@pytest.mark.parametrize("path", [None, ""])
def test_lock_missing_path_is_noop_and_warns(path, caplog):
    ran = False
    with caplog.at_level(logging.WARNING, logger="greenlight"), single_instance_lock(path):
        ran = True
    assert ran
    assert "PYTORCH_GREENLIGHT_LOCK_PATH" in caplog.text


def test_lock_same_path_twice_raises(tmp_lock_path):
    with single_instance_lock(tmp_lock_path), pytest.raises(SingleInstanceError), single_instance_lock(tmp_lock_path):
        pass  # pragma: no cover - inner body must not run


def test_lock_released_then_reacquired(tmp_lock_path):
    with single_instance_lock(tmp_lock_path):
        pass
    with single_instance_lock(tmp_lock_path):
        pass


def test_lock_open_failure_raises_lock_error_naming_path(tmp_path):
    missing = str(tmp_path / "nope" / "greenlight.lock")
    with pytest.raises(LockError) as excinfo, single_instance_lock(missing):
        pass  # pragma: no cover - lock acquisition fails first
    assert missing in str(excinfo.value)
    assert not isinstance(excinfo.value, SingleInstanceError)


def test_lock_flock_oserror_propagates(tmp_lock_path, monkeypatch):
    def boom(fd, operation):
        raise OSError(errno.ENOLCK, "no locks available")

    monkeypatch.setattr(fcntl, "flock", boom)
    with pytest.raises(OSError) as excinfo, single_instance_lock(tmp_lock_path):
        pass  # pragma: no cover - lock acquisition fails first
    assert not isinstance(excinfo.value, SingleInstanceError)


def test_iteration_timeout_zero_is_noop():
    before = signal.getsignal(signal.SIGALRM)
    ran = False
    with iteration_timeout(0):
        ran = True
    assert ran
    assert signal.getsignal(signal.SIGALRM) is before


def test_iteration_timeout_negative_is_noop():
    before = signal.getsignal(signal.SIGALRM)
    ran = False
    with iteration_timeout(-1.0):
        ran = True
    assert ran
    assert signal.getsignal(signal.SIGALRM) is before


def test_iteration_timeout_success_restores_handler():
    before = signal.getsignal(signal.SIGALRM)
    with iteration_timeout(5.0):
        pass  # completes well within the timeout window
    assert signal.getsignal(signal.SIGALRM) is before


def test_iteration_timeout_fires_and_restores_handler():
    before = signal.getsignal(signal.SIGALRM)
    with pytest.raises(IterationTimeout), iteration_timeout(0.05):
        time.sleep(0.5)
    # The previous SIGALRM handler must be restored after the context exits.
    assert signal.getsignal(signal.SIGALRM) is before


def test_iteration_timeout_off_main_thread_runs_without_timeout():
    ran: list[bool] = []
    errors: list[Exception] = []

    def worker() -> None:
        try:
            with iteration_timeout(0.1):
                ran.append(True)
        except ValueError as exc:
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()

    assert ran == [True]
    assert errors == []


@pytest.mark.parametrize("error", [OverflowError("too large"), signal.ItimerError("bad timer")])
def test_iteration_timeout_arm_failure_runs_without_timer(error, monkeypatch, caplog):
    before = signal.getsignal(signal.SIGALRM)

    def boom(which, seconds):
        raise error

    monkeypatch.setattr(signal, "setitimer", boom)
    ran = False
    with caplog.at_level(logging.WARNING, logger="greenlight"), iteration_timeout(5.0):
        ran = True
    assert ran
    assert signal.getsignal(signal.SIGALRM) is before
    assert any(record.levelno == logging.WARNING for record in caplog.records)


def test_hard_watchdog_fires_once_when_deadline_passed():
    calls: list[int] = []
    now = {"t": 100.0}
    wd = guards._HardWatchdog(monotonic=lambda: now["t"], on_expire=lambda: calls.append(1))
    wd.register(105.0)
    now["t"] = 106.0
    assert wd.poll() is True
    assert wd.poll() is False
    assert calls == [1]


def test_hard_watchdog_does_not_fire_before_deadline():
    calls: list[int] = []
    wd = guards._HardWatchdog(monotonic=lambda: 100.0, on_expire=lambda: calls.append(1))
    wd.register(200.0)
    assert wd.poll() is False
    assert calls == []


def test_hard_watchdog_cleared_deadline_does_not_fire():
    calls: list[int] = []
    now = {"t": 100.0}
    wd = guards._HardWatchdog(monotonic=lambda: now["t"], on_expire=lambda: calls.append(1))
    wd.register(105.0)
    wd.clear()
    now["t"] = 999.0
    assert wd.poll() is False
    assert calls == []


def test_hard_watchdog_thread_fires_when_breached():
    fired = threading.Event()
    now = {"t": 100.0}
    wd = guards._HardWatchdog(monotonic=lambda: now["t"], on_expire=fired.set, poll_seconds=0.01)
    wd.start()
    now["t"] = 999.0
    wd.register(200.0)
    assert fired.wait(2.0)


def test_hard_watchdog_start_is_idempotent():
    wd = guards._HardWatchdog(on_expire=lambda: None, poll_seconds=0.05)
    wd.start()
    first = wd._thread
    assert first is not None
    assert first.is_alive()
    wd.start()
    assert wd._thread is first
    wd.register(-1.0)  # breach against the real clock so the daemon exits cleanly
    first.join(2.0)
    assert not first.is_alive()


def test_hard_watchdog_start_replaces_dead_thread():
    wd = guards._HardWatchdog(on_expire=lambda: None, poll_seconds=0.05)
    dead = threading.Thread(target=lambda: None)
    dead.start()
    dead.join()
    wd._thread = dead
    wd.start()
    replacement = wd._thread
    assert replacement is not None
    assert replacement is not dead
    assert replacement.is_alive()
    wd.register(-1.0)  # breach so the fresh daemon exits cleanly
    replacement.join(2.0)


def test_hard_deadline_arms_and_clears_watchdog(recording_watchdog):
    with hard_deadline(5.0, grace=30.0, monotonic=lambda: 1000.0, watchdog=recording_watchdog):
        pass
    assert recording_watchdog.started == 1
    assert recording_watchdog.registered == [1035.0]
    assert recording_watchdog.cleared == 1


def test_hard_deadline_clears_even_on_exception(recording_watchdog):
    with pytest.raises(ValueError), hard_deadline(5.0, monotonic=lambda: 0.0, watchdog=recording_watchdog):
        raise ValueError("boom")
    assert recording_watchdog.cleared == 1


@pytest.mark.parametrize("seconds", [0.0, -1.0])
def test_hard_deadline_non_positive_arms_nothing(seconds, recording_watchdog):
    ran = False
    with hard_deadline(seconds, watchdog=recording_watchdog):
        ran = True
    assert ran
    assert recording_watchdog.started == 0
    assert recording_watchdog.registered == []
    assert recording_watchdog.cleared == 0


class _Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize(
    ("remaining", "authority", "scan", "dispatch", "poke_end"),
    [
        (300.0, 220.0, 225.0, 260.0, 280.0),
        (600.0, 520.0, 525.0, 560.0, 580.0),
        (900.0, 820.0, 825.0, 860.0, 880.0),
        (0.0, 0.0, 0.0, 0.0, 0.0),
    ],
)
def test_scan_deadline_from_remaining_cutoffs(remaining, authority, scan, dispatch, poke_end):
    deadline = ScanDeadline.from_remaining(remaining, start=100.0)
    assert deadline.authority_at == pytest.approx(100.0 + authority)
    assert deadline.scan_at == pytest.approx(100.0 + scan)
    assert deadline.dispatch_at == pytest.approx(100.0 + dispatch)
    assert deadline.hard_at == pytest.approx(100.0 + remaining)
    assert deadline.hard_at - deadline.poke_tail_reserve == pytest.approx(100.0 + poke_end)


@pytest.mark.parametrize("remaining", [0.0, 0.5, 1.0, 7.0, 30.0, 60.0, 100.0, 150.0, 250.0, 299.0, 301.0, 1e6])
def test_scan_deadline_short_budgets_keep_the_stages_in_order(remaining):
    d = ScanDeadline.from_remaining(remaining, start=50.0)
    assert 50.0 <= d.authority_at <= d.scan_at <= d.dispatch_at <= d.hard_at - d.poke_tail_reserve <= d.hard_at
    assert d.hard_at == pytest.approx(50.0 + remaining)
    assert d.poke_tail_reserve >= 0.0


def test_scan_deadline_short_budget_caps_each_reserve_at_its_share():
    d = ScanDeadline.from_remaining(100.0, start=0.0)
    assert d.poke_tail_reserve == pytest.approx(15.0)
    assert d.dispatch_at == pytest.approx(75.0)
    assert d.scan_at == pytest.approx(60.0)
    assert d.authority_at == pytest.approx(45.0)


def test_scan_deadline_mid_budget_caps_only_the_reserves_past_their_share():
    d = ScanDeadline.from_remaining(150.0, start=0.0)
    assert d.poke_tail_reserve == pytest.approx(20.0)
    assert d.dispatch_at == pytest.approx(112.5)
    assert d.scan_at == pytest.approx(90.0)
    assert d.authority_at == pytest.approx(70.0)


def test_scan_deadline_custom_reserves_are_raised_to_the_next_stage():
    d = ScanDeadline.from_remaining(
        1000.0, authority_reserve=10.0, scan_reserve=20.0, dispatch_reserve=5.0, poke_tail_reserve=8.0, start=0.0
    )
    assert d.poke_tail_reserve == pytest.approx(8.0)
    assert d.dispatch_at == pytest.approx(992.0)
    assert d.scan_at == pytest.approx(980.0)
    assert d.authority_at == pytest.approx(980.0)


def test_scan_deadline_start_defaults_to_the_injected_clock():
    clock = _Clock(500.0)
    d = ScanDeadline.from_remaining(300.0, monotonic=clock)
    assert d.hard_at == pytest.approx(800.0)
    assert d.monotonic is clock


def test_scan_deadline_default_clock_is_time_monotonic():
    before = time.monotonic()
    d = ScanDeadline.from_remaining(300.0)
    assert d.monotonic is time.monotonic
    assert before + 300.0 <= d.hard_at <= time.monotonic() + 300.0


def test_scan_deadline_accepts_an_int_budget():
    d = ScanDeadline.from_remaining(300, start=0.0)
    assert d.dispatch_at == pytest.approx(260.0)


@pytest.mark.parametrize("bad", [-1.0, -0.001, math.nan, math.inf, -math.inf, True, False, "300", None])
@pytest.mark.parametrize(
    "name", ["remaining_seconds", "authority_reserve", "scan_reserve", "dispatch_reserve", "poke_tail_reserve"]
)
def test_scan_deadline_from_remaining_rejects_invalid_seconds(name, bad):
    kwargs = {"remaining_seconds": 300.0, name: bad}
    remaining = kwargs.pop("remaining_seconds")
    with pytest.raises(ValueError, match=name):
        ScanDeadline.from_remaining(remaining, start=0.0, **kwargs)


def test_scan_deadline_predicates_follow_the_clock():
    clock = _Clock(0.0)
    d = ScanDeadline.from_remaining(300.0, monotonic=clock, start=0.0)
    assert not d.authority_expired()
    assert not d.scan_expired()
    assert not d.dispatch_expired()
    assert d.remaining_scan() == pytest.approx(225.0)
    assert d.remaining_dispatch() == pytest.approx(260.0)
    assert d.remaining_poke() == pytest.approx(280.0)

    clock.now = 219.9
    assert not d.authority_expired()

    clock.now = 220.0
    assert d.authority_expired()
    assert not d.scan_expired()

    clock.now = 225.0
    assert d.scan_expired()
    assert not d.dispatch_expired()
    assert d.remaining_scan() == 0.0
    assert d.remaining_dispatch() == pytest.approx(35.0)

    clock.now = 260.0
    assert d.dispatch_expired()
    assert d.remaining_dispatch() == 0.0
    assert d.remaining_poke() == pytest.approx(20.0)

    clock.now = 1000.0
    assert d.remaining_scan() == d.remaining_dispatch() == d.remaining_poke() == 0.0


def test_scan_deadline_is_frozen_and_ignores_the_clock_in_equality():
    a = ScanDeadline.from_remaining(300.0, start=0.0, monotonic=_Clock())
    b = ScanDeadline.from_remaining(300.0, start=0.0, monotonic=_Clock())
    assert a == b
    assert "monotonic" not in repr(a)
    with pytest.raises(AttributeError):
        a.scan_at = 1.0  # type: ignore[misc]
