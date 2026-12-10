import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest import main, TestCase


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "analytics"))

from analytics.release_pipeline_report import report_rows  # noqa: E402
from torchci.release_portal_config import load_resolved  # noqa: E402


CONFIG = load_resolved("2.16.0")
WORKFLOW = "release-stage-pypi.yml"
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


def rows(outcomes, evidence=None, rc="rc3"):
    return report_rows(
        CONFIG, WORKFLOW, outcomes, evidence or {}, "7-1", "https://run/7", NOW, rc
    )


class TestReportRows(TestCase):
    def test_staged_and_validated_report_steps_3_6_and_3_7(self):
        by_step = {
            r["step_id"]: r
            for r in rows(
                {"staged": "success", "validated": "failure"},
                {"validated": "48 wheels; Over the 850 MB limit: a.whl (912.3 MB)"},
            )
        }
        self.assertEqual(sorted(by_step), ["3.6", "3.7"])
        self.assertEqual(
            (by_step["3.6"]["status"], by_step["3.6"]["blocking"]), ("done", 0)
        )
        self.assertEqual(
            (by_step["3.7"]["status"], by_step["3.7"]["blocking"]), ("blocked", 1)
        )
        self.assertIn("850 MB", by_step["3.7"]["evidence_text"])
        self.assertEqual(
            by_step["3.6"]["evidence_text"], "release-stage-pypi.yml staged: success"
        )
        for row in by_step.values():
            self.assertEqual(row["source"], "release_pipeline")
            self.assertEqual(row["check_type"], "release_pipeline")
            self.assertEqual(row["release"], "2.16.0")
            self.assertEqual(row["evidence_url"], "https://run/7")
            self.assertEqual(row["observed_at"], "2026-12-09 12:00:00.000")
            json.loads(row["details"])

    def test_only_the_rc_scoped_step_3_7_is_reported_for_the_rc(self):
        by_step = {
            r["step_id"]: r["rc"]
            for r in rows({"staged": "success", "validated": "success"})
        }
        self.assertEqual(by_step, {"3.6": "", "3.7": "rc3"})

    def test_a_skipped_step_is_blocked_and_an_unreported_outcome_writes_nothing(self):
        (row,) = rows({"validated": "skipped"})
        self.assertEqual((row["step_id"], row["status"]), ("3.7", "blocked"))

    def test_an_unknown_outcome_or_workflow_is_an_error(self):
        with self.assertRaises(SystemExit):
            rows({"stagged": "success"})
        with self.assertRaises(SystemExit):
            report_rows(CONFIG, "other.yml", {"staged": "success"}, {}, "", "", NOW)


if __name__ == "__main__":
    main()
