import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = yaml.safe_load((ROOT / ".github/workflows/_claude-code.yml").read_text())
JOB = WORKFLOW["jobs"]["claude-code"]
CHECK = next(step for step in JOB["steps"] if step.get("id") == "ghstack-check")
CLAUDE = next(step for step in JOB["steps"] if step.get("name") == "Run Claude Code")


class ClaudeCodeWorkflowTest(unittest.TestCase):
    def test_automatic_run_needs_every_condition(self):
        for condition in (
            "github.event_name == 'pull_request_target' && inputs.prompt != '' &&",
            """'["opened","reopened","ready_for_review"]'), github.event.action) &&""",
            "!github.event.pull_request.draft &&",
            "github.event.pull_request.head.repo.full_name == github.repository &&",
            "github.actor == github.event.pull_request.user.login &&",
            """!contains(fromJSON('["pytorchupdatebot","pytorch-auto-revert[bot]"]')""",
            "github.event.pull_request.author_association) &&",
        ):
            with self.subTest(condition=condition):
                self.assertIn(condition, JOB["if"])

    def test_automatic_run_is_read_only(self):
        script = CHECK["with"]["script"]
        self.assertIn("context.eventName === 'pull_request_target';", script)
        self.assertEqual(script.count("if (!isAutomatic && "), 2)
        self.assertIn("mode = isAutomatic ? ' --permission-mode default' : '';", script)
        self.assertIn('`--disallowedTools "${disabledTools}"${mode}`', script)
        for tool in ("Edit", "Write", "NotebookEdit"):
            with self.subTest(tool=tool):
                self.assertIn(f"'{tool}',", script)
        self.assertIn("&& github.token", CLAUDE["with"]["github_token"])
        self.assertEqual(JOB["permissions"]["contents"], "read")


if __name__ == "__main__":
    unittest.main()
