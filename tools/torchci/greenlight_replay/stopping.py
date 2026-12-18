"""When a sweep stops early, and what its exit status says about the runs it made.

``interrupt_guard`` turns a first Ctrl-C into a stop flag the sweep honours between
reviews, so what is checkpointed still becomes a CSV. ``runs_are_trustworthy`` decides
whether enough runs reached a verdict for that CSV to describe the policy rather than
the harness.
"""

from __future__ import annotations

import contextlib
import logging
import signal
import threading
from collections.abc import Iterator, Mapping
from typing import Any


__all__ = ["RUN_FAILURE_ABORT_RATIO", "interrupt_guard", "runs_are_trustworthy"]

# Above this share of attempted runs reaching no verdict, the new columns
# describe the harness rather than the policy, and that has to show in the exit
# status. Mirrors the decision export's LOC_FAILURE_ABORT_RATIO.
RUN_FAILURE_ABORT_RATIO = 0.5

logger = logging.getLogger(__name__)


@contextlib.contextmanager
def interrupt_guard() -> Iterator[threading.Event]:
    """Turn the first SIGINT into a stop flag so the checkpoint still becomes a CSV.

    The default handler goes back in place as the flag is set, so a second Ctrl-C
    kills the sweep outright rather than waiting on an in-flight reviewer that
    can hold the process for another half hour.
    """
    interrupted = threading.Event()

    def handle(signum: int, frame: Any) -> None:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        interrupted.set()
        logger.warning(
            "interrupted; finishing the in-flight runs, then writing what is "
            "checkpointed. Ctrl-C again to stop now"
        )

    previous = signal.signal(signal.SIGINT, handle)
    try:
        yield interrupted
    finally:
        signal.signal(signal.SIGINT, previous)


def runs_are_trustworthy(
    results: Mapping[int, Mapping[str, str]], errors: Mapping[int, str]
) -> bool:
    """Whether enough runs reached a verdict for the new columns to mean anything.

    One awkward pull request degrades one row and is expected. The gateway being
    down degrades every row while the file still looks like a replay, so that
    case has to be visible in the exit status.
    """
    attempted = len(results) + len(errors)
    if not attempted:
        return True
    failed = len(errors) + sum(
        1 for entry in results.values() if not entry.get("new_decision")
    )
    return failed / attempted <= RUN_FAILURE_ABORT_RATIO
