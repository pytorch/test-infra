"""The review scan's per-pass helpers that need none of its state: the Dr. CI poke and the LAND tier's stop."""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

from greenlight import drci_poke

if TYPE_CHECKING:
    import contextlib
    from collections.abc import Callable

    from greenlight.config import Config
    from greenlight.guards import ScanDeadline
    from greenlight.repo_config import RepoEntry


def _no_poke(_pr_number: int) -> None:
    return None


def land_tier_stop(deadline: ScanDeadline | None, *, optional: bool) -> Callable[[], bool] | None:
    """When the LAND tier stops: a capped scan at the dispatch cutoff, a safety-only one at the poke cutoff."""
    if deadline is None:
        return None
    if optional:
        return deadline.dispatch_expired
    return lambda: deadline.remaining_poke() <= 0.0


def poke_submitter(
    entry: RepoEntry,
    config: Config,
    stack: contextlib.ExitStack,
    poke_drci: Callable[..., None],
    deadline: ScanDeadline | None,
) -> Callable[[int], None]:
    """The scan's Dr. CI poke for ``entry``: a no-op unless its status comment is Dr. CI's."""
    if entry.status_comment != "drci":
        return _no_poke
    # drci_poke's configured delay covers the verdict path's gap between writing the row to /tmp
    # and a later workflow step uploading it. Both emits have already PUT the object to S3
    # before returning, so the wait buys nothing here and one such sleep per PR would multiply
    # into the Lambda's function timeout.
    poke_config = dataclasses.replace(config, drci_poke_delay_seconds=0.0)
    # Entered on the ExitStack so the drain is __exit__-driven. AWS Lambda freezes the execution
    # environment the instant the handler returns, so an unjoined poke thread would not finish
    # here -- it would thaw and log its outcome inside some later invocation instead.
    return stack.enter_context(drci_poke.poke_pool(entry.repo, poke_config, poke_drci, deadline=deadline))
