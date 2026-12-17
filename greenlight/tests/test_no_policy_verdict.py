"""Spec tests for the canned no-policy decline verdict.

When a repository other than pytorch/pytorch has no valid review policy on its default branch
(stage-policy.py ``stage`` prints ``policy_missing=true``), the reviewer workflow copies this fixture
to the reviewer's verdict path instead of running the model, so it must be a valid NO_LAND verdict
that passes the record job's checks and dismisses any prior GreenLight approval. Like the oversized
diff decline, it is a message GreenLight writes itself, so it is held to the skill's outline shape
with test_too_large_verdict.py's parser.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema

from greenlight.verdict import ALLOWED_REASONS
from tests.test_too_large_verdict import _outline

_HOOKS = Path(__file__).resolve().parents[2] / ".claude" / "hooks" / "greenlight"
_VERDICT_FILE = _HOOKS / "no-policy-verdict.json"
_SCHEMA_FILE = _HOOKS / "verdict-schema.json"


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_verdict_file_present():
    assert _VERDICT_FILE.is_file()


def test_is_a_review_error_no_land():
    verdict = _load(_VERDICT_FILE)
    assert verdict["status"] == "NO_LAND"
    assert verdict["reason"] == "review_error"
    assert verdict["reason"] in ALLOWED_REASONS


def test_message_names_the_missing_policy():
    message = _load(_VERDICT_FILE)["message"]
    assert ".github/greenlight/SKILL.md" in message
    assert "A human reviewer should assess this change" in message


def test_message_is_a_bullet_outline():
    groups = _outline(_load(_VERDICT_FILE)["message"])
    assert 1 <= len(groups) <= 4, f"the skill asks for at most 4 topic bullets, this has {len(groups)}"
    for topic, details in groups:
        assert 1 <= len(details) <= 3, f"{topic!r} carries {len(details)} detail bullets, not 1 to 3"


def test_matches_schema_shape():
    verdict = _load(_VERDICT_FILE)
    schema = _load(_SCHEMA_FILE)
    assert set(verdict.keys()) == set(schema["required"])
    assert schema["additionalProperties"] is False
    assert verdict["status"] in schema["properties"]["status"]["enum"]
    assert verdict["reason"] in schema["properties"]["reason"]["enum"]
    assert len(verdict["message"]) >= schema["properties"]["message"]["minLength"]


def test_validates_against_jsonschema():
    jsonschema.validate(instance=_load(_VERDICT_FILE), schema=_load(_SCHEMA_FILE))


def test_is_formatted_like_the_too_large_verdict():
    text = _VERDICT_FILE.read_text(encoding="utf-8")
    assert text == json.dumps(_load(_VERDICT_FILE), indent=2) + "\n"
    too_large = (_HOOKS / "too-large-verdict.json").read_text(encoding="utf-8")
    assert too_large == json.dumps(json.loads(too_large), indent=2) + "\n"
