"""Spec tests for stage-policy.py's policy contract: ``schema_reasons``, ``policy_problems``, ``check-policy``.

The contract is the one reading of a review policy's reason bullets, shared by the reviewer workflow's
``stage`` step and test_reason_enum_sync.py: exactly one line-initial ``- LAND:`` bullet offering only
``clean``, and exactly one line-initial ``- NO_LAND:`` bullet naming at least one code, every
backticked span in it a verdict-schema reason other than ``clean``.
"""

from __future__ import annotations

import json

import pytest

from greenlight.verdict import ALLOWED_REASONS
from tests.test_stage_policy import load_stage_policy, run_script

GOOD_POLICY = (
    "# Review policy\n\n"
    "Return a verdict with these fields:\n\n"
    "- status: `LAND` or `NO_LAND`\n"
    "- LAND: reason `clean`\n"
    "- NO_LAND: reason one of `possible_regression`, `security_risk`,\n"
    "  `review_error`, `not_trivial`\n"
    "- message: an outline\n"
)


def _problems(text: str) -> list[str]:
    problems: list[str] = load_stage_policy().policy_problems(text, set(ALLOWED_REASONS))
    return problems


def test_schema_reasons_reads_the_schema_beside_the_script():
    assert load_stage_policy().schema_reasons() == ALLOWED_REASONS


@pytest.mark.parametrize("enum", [[], "clean", [1, 2], None])
def test_schema_reasons_refuses_a_schema_without_codes(tmp_path, enum):
    schema = tmp_path / "verdict-schema.json"
    schema.write_text(json.dumps({"properties": {"reason": {"enum": enum}}}), encoding="utf-8")
    with pytest.raises(ValueError, match="has no list of reason codes"):
        load_stage_policy().schema_reasons(str(schema))


def test_a_good_policy_has_no_problem():
    assert _problems(GOOD_POLICY) == []


def test_indented_bullets_are_read():
    assert _problems(GOOD_POLICY.replace("- LAND", "  - LAND").replace("- NO_LAND", "\t- NO_LAND")) == []


@pytest.mark.parametrize(("count", "text"), [(0, "no bullets\n"), (2, GOOD_POLICY + "- LAND: `clean`\n")])
def test_exactly_one_land_bullet_is_required(count, text):
    expected = f"the policy holds {count} line-initial '- LAND:' bullets; exactly one is required"
    assert expected in _problems(text)


def test_a_mid_line_bullet_marker_is_not_a_bullet():
    assert _problems(GOOD_POLICY + "Prose naming - LAND: `security_risk` and - NO_LAND: `clean`.\n") == []


def test_two_no_land_bullets_are_refused():
    problems = _problems(GOOD_POLICY + "\n- NO_LAND: `security_risk`\n")
    assert problems == ["the policy holds 2 line-initial '- NO_LAND:' bullets; exactly one is required"]


@pytest.mark.parametrize("land", ["- LAND: `clean`, `security_risk`", "- LAND: always", "- LAND: `Clean`"])
def test_a_land_bullet_offering_anything_but_clean_is_refused(land):
    problems = _problems(GOOD_POLICY.replace("- LAND: reason `clean`", land))
    assert len(problems) == 1
    assert problems[0].startswith("the '- LAND:' bullet offers ")


def test_a_land_bullet_reads_its_continuation_lines():
    problems = _problems(GOOD_POLICY.replace("- LAND: reason `clean`", "- LAND: reason `clean`\n  or `security_risk`"))
    assert problems == ["the '- LAND:' bullet offers ['clean', 'security_risk'], not only 'clean'"]


def test_a_no_land_bullet_naming_no_code_is_refused():
    problems = _problems(
        GOOD_POLICY.replace("one of `possible_regression`, `security_risk`,\n  `review_error`, `not_trivial`", "any")
    )
    assert problems == ["the '- NO_LAND:' bullet names no reason code"]


def test_malformed_and_unknown_no_land_codes_are_refused():
    text = GOOD_POLICY.replace("`not_trivial`", "`possible-regression`,\n  `unclear intent`, `made_up`, `clean`")
    assert _problems(text) == [
        "the '- NO_LAND:' bullet offers code(s) the verdict schema refuses: "
        "['clean', 'made_up', 'possible-regression', 'unclear intent']"
    ]


def test_a_blank_line_or_sibling_bullet_ends_a_block():
    after_blank = GOOD_POLICY.replace("`not_trivial`\n", "`not_trivial`\n\n  `made_up`\n")
    assert _problems(after_blank) == []
    nested = GOOD_POLICY.replace("`not_trivial`\n", "`not_trivial`\n  - nested `made_up`\n")
    assert _problems(nested) == []


def test_the_block_function_stops_at_a_sibling_bullet():
    text = "- NO_LAND: `a_b`,\n  `c_d`\n- message: `e_f`\n"
    assert load_stage_policy().block(text, 0) == "- NO_LAND: `a_b`,\n  `c_d`"
    assert load_stage_policy().block("x\n- NO_LAND: `a_b`,\n  `c_d`", 2) == "- NO_LAND: `a_b`,\n  `c_d`"


def test_problems_from_both_bullets_are_all_reported():
    assert len(_problems("- LAND: `x_y`\n- NO_LAND: nothing\n")) == 2


def test_check_policy_passes_a_good_policy(tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text(GOOD_POLICY, encoding="utf-8")
    result = run_script("check-policy", str(skill))
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


def test_check_policy_prints_each_problem(tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text("- LAND: `security_risk`\n", encoding="utf-8")
    result = run_script("check-policy", str(skill))
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.splitlines() == [
        "stage-policy: the '- LAND:' bullet offers ['security_risk'], not only 'clean'",
        "stage-policy: the policy holds 0 line-initial '- NO_LAND:' bullets; exactly one is required",
    ]


def test_check_policy_refuses_a_non_utf8_file(tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_bytes(GOOD_POLICY.encode() + b"\xff")
    result = run_script("check-policy", str(skill))
    assert result.returncode == 1
    assert "is not UTF-8" in result.stderr


def test_check_policy_fails_on_a_missing_file(tmp_path):
    result = run_script("check-policy", str(tmp_path / "absent.md"))
    assert result.returncode == 1
    assert "unexpected error: FileNotFoundError" in result.stderr
