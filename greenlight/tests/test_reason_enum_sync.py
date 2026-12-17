import os
import re
from pathlib import Path

import pytest

from greenlight.verdict import ALLOWED_REASONS
from tests.test_stage_policy import load_stage_policy

ROOT = Path(__file__).resolve().parents[2]
assert (ROOT / ".claude").is_dir()

_SKILL_PATH_ENV = "GREENLIGHT_SKILL_PATH"
_SKILL = Path(os.environ.get(_SKILL_PATH_ENV) or ROOT / ".claude/skills/greenlight-review/SKILL.md")
# A backticked token carrying at least one underscore. Every reason but `clean` is shaped this way
# and no other backticked word in the prose around them is, so this reads the codes a sentence
# names without having to know which sentence it is reading.
_CODE = re.compile(r"`([a-z0-9]+(?:_[a-z0-9]+)+)`")
_GUIDANCE = re.compile(r"Choosing a reason")
_HOOK_REASONS = re.compile(r"^ALLOWED_REASONS=\(([^)]*)\)", re.MULTILINE)
# Deliberately looser than the pattern the list is read with: bash assigns from an indented line
# too, and takes the last assignment where a scrape takes the first.
_HOOK_REASONS_ANY = re.compile(r"ALLOWED_REASONS=\(")


def _schema_reasons() -> set[str]:
    reasons: set[str] = load_stage_policy().schema_reasons()
    assert reasons
    return reasons


def _sole_match(pattern: re.Pattern[str], text: str, source: str, what: str) -> re.Match[str]:
    """The one match of ``pattern``, refusing to pick a first occurrence out of several.

    Every anchor here locates a passage by how it is written, and a copy is written the same way.
    A correct duplicate placed above the real passage satisfies each check below while the passage
    that is actually read -- by the model, or by bash, which takes the last assignment -- drifts
    freely underneath it.
    """
    matches = list(pattern.finditer(text))
    assert len(matches) == 1, f"{source} holds {len(matches)} {what}; exactly one can be the authoritative copy"
    return matches[0]


def _hook_reasons() -> set[str]:
    text = (ROOT / ".claude/hooks/greenlight/validate-on-stop.sh").read_text()
    _sole_match(_HOOK_REASONS_ANY, text, "validate-on-stop.sh", "ALLOWED_REASONS assignments")
    m = _sole_match(_HOOK_REASONS, text, "validate-on-stop.sh", "line-initial ALLOWED_REASONS lists")
    reasons: set[str] = set(m.group(1).split())
    assert reasons
    return reasons


def _skill_text() -> str:
    """The review policy; a missing file fails when GREENLIGHT_SKILL_PATH names it and skips otherwise."""
    if not os.environ.get(_SKILL_PATH_ENV) and not _SKILL.is_file():
        pytest.skip(
            f"no review policy at {_SKILL}; set {_SKILL_PATH_ENV} to a copy of pytorch/pytorch's "
            ".github/greenlight/SKILL.md"
        )
    return _SKILL.read_text()


_SOURCES = {
    "schema": _schema_reasons,
    "hook": _hook_reasons,
}


@pytest.mark.parametrize("source", list(_SOURCES))
def test_reason_enum_matches_canonical(source: str) -> None:
    extracted = _SOURCES[source]()
    assert extracted == ALLOWED_REASONS, (
        f"{source} reason enum drifted from greenlight.verdict.ALLOWED_REASONS; "
        f"symmetric difference: {sorted(extracted ^ ALLOWED_REASONS)}"
    )


def test_skill_reason_bullets_pass_the_policy_contract() -> None:
    # The reviewer workflow stages the policy only when stage-policy.py finds no problem with it, so the
    # same function decides here. The policy lives in each reviewed repo and that repo's CI checks it
    # against this repo's main, so its NO_LAND codes are held to a subset of ALLOWED_REASONS: equality
    # would deadlock every reason-code change, while a subset still refuses a code the verdict
    # validators would reject and lets a new code land here first and a retired one leave the policy
    # first. A LAND may offer only `clean`, the one code constants.LAND_REASON and both Stop-hook layers
    # accept with an approval.
    problems = load_stage_policy().policy_problems(_skill_text(), set(ALLOWED_REASONS))
    assert problems == [], f"{_SKILL.name}: {problems}"


def test_skill_reason_guidance_names_only_known_reasons() -> None:
    # The passage that tells the model how to choose between codes is prose rather than a list, so
    # the sides above do not cover it -- and it is the text the model re-reads while writing the
    # verdict. Containment, not equality: it discusses a few codes, never all of them.
    text = _skill_text()
    guidance = _sole_match(_GUIDANCE, text, _SKILL.name, "'Choosing a reason' passages")
    named = set(_CODE.findall(load_stage_policy().block(text, guidance.start())))
    assert named, "the 'Choosing a reason' guidance names no reason code"
    assert named <= ALLOWED_REASONS, f"it names unknown reason code(s): {sorted(named - ALLOWED_REASONS)}"
