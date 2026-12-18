"""Materializing the policy under test and refusing what no sweep could survive.

Everything here is a property of the policy rather than of any pull request: its
verdict schema, its hook scripts, the model its inference profile maps to. Each
fault would fail every review in a sweep identically, so ``prepare_policy`` finds
them once, before the clone and before anything is spent, in a dry run as well as
a real one.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from torchci.greenlight_replay.policy import materialize as materialize_policy, Policy
from torchci.greenlight_replay.runner import (
    bedrock_enabled,
    DEFAULT_MODEL,
    schema_support_violation,
)
from torchci.greenlight_replay.settings import assert_hooks_present


POLICY_DIRNAME = "policy"

# The workflow names a Bedrock inference profile and a CLI off Bedrock names a
# model, so off Bedrock the profile is translated into a model. Mapped rather than
# defaulted: a policy pull request that switches models would otherwise replay
# silently on the model it replaced and read as a clean sweep of the new policy.
LOCAL_MODELS = {"global.anthropic.claude-opus-5": DEFAULT_MODEL}

logger = logging.getLogger(__name__)


def prepare_policy(
    policy_ref: str, workdir: Path, model: str | None
) -> tuple[Policy, str]:
    """Materialize the policy and refuse anything about it a sweep cannot survive.

    Every fault found here is a property of the policy rather than of any pull
    request, so each would otherwise fail every review in the sweep identically.
    Safe to run twice: ``materialize`` clears its destination and re-extracts, so
    a dry run doing this does not spoil the real run that follows it.
    """
    policy = materialize_policy(policy_ref, workdir / POLICY_DIRNAME)
    check_schema(policy)
    # A hook that cannot exec does not deny, it silently does not run.
    assert_hooks_present(policy)
    model = model or local_model(policy.model)
    logger.info(
        "policy %s asks for %s; running %s locally", policy_ref, policy.model, model
    )
    return policy, model


def local_model(profile: str) -> str:
    """The local CLI's name for the Bedrock inference profile the policy asks for.

    On Claude Code's Bedrock provider (``runner.bedrock_enabled``) the profile is
    itself the model id the CLI takes, so it passes through unchanged. Anywhere
    else it is mapped, and raises rather than falling back. The runner asserts
    that the model which answered is the one it asked for, so a profile passed
    through to another backend fails every run; a profile quietly replaced by
    the default reviews the new policy on the old policy's model and reads as a
    clean sweep, which is worse.
    """
    if bedrock_enabled():
        return profile
    try:
        return LOCAL_MODELS[profile]
    except KeyError:
        raise ValueError(
            f"the policy asks for {profile!r}; this harness maps only "
            f"{', '.join(sorted(LOCAL_MODELS))}. Pass --model to name one"
        ) from None


def check_schema(policy: Policy) -> None:
    """Refuse a verdict schema the runner could not read or could not interpret.

    Both are properties of the policy rather than of any pull request, so either
    fails every review in the sweep identically -- and a keyword the validator
    does not implement fails them twice, since each gets retried first. Checked
    once here instead, before anything is spent.
    """
    try:
        schema = json.loads(Path(policy.schema_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{policy.schema_path} is not readable JSON: {exc}") from exc
    unsupported = schema_support_violation(schema)
    if unsupported is not None:
        raise ValueError(f"{policy.schema_path} cannot be interpreted: {unsupported}")
