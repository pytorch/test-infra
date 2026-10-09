import json
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from typing import Dict, List
from unittest import TestCase

import yaml


class TestPinNightlyDate(TestCase):
    """Runs the step that generates the matrix, as it is in the workflow file."""

    COMMIT_TIME = "2026-10-08T17:30:00-07:00"

    def setUp(self) -> None:
        with open(".github/workflows/generate_binary_build_matrix.yml") as f:
            self.workflow = yaml.safe_load(f)
        steps = self.workflow["jobs"]["generate"]["steps"]
        self.step = next(step for step in steps if step.get("id") == "generate")

    def run_step(self, **env: str) -> List[Dict[str, str]]:
        with tempfile.NamedTemporaryFile("r") as output:
            subprocess.run(
                ["bash", "-c", self.step["run"]],
                env={
                    "PATH": os.environ["PATH"],
                    "TZ": "PST8",
                    "GITHUB_OUTPUT": output.name,
                    **env,
                },
                stdout=subprocess.DEVNULL,
                check=True,
            )
            return json.loads(output.read().partition("matrix=")[2])["include"]

    def test_every_row_gets_the_utc_day_of_the_pushed_commit(self) -> None:
        env = self.step["env"]
        self.assertEqual(env["PIN_NIGHTLY_DATE"], "${{ inputs.pin-nightly-date }}")
        self.assertEqual(
            env["COMMIT_TIME"], "${{ github.event.head_commit.timestamp }}"
        )
        rows = self.run_step(
            CHANNEL="all", PIN_NIGHTLY_DATE="true", COMMIT_TIME=self.COMMIT_TIME
        )
        self.assertEqual({row["nightly_date"] for row in rows}, {"20261009"})

    def test_a_run_without_a_commit_takes_the_day_from_the_clock(self) -> None:
        days = [datetime.now(timezone.utc).strftime("%Y%m%d")]
        rows = self.run_step(PIN_NIGHTLY_DATE="true", COMMIT_TIME="")
        days.append(datetime.now(timezone.utc).strftime("%Y%m%d"))
        self.assertIn(rows[0]["nightly_date"], days)

    def test_rows_have_no_day_by_default_or_for_the_getting_started_page(self) -> None:
        inputs = self.workflow[True]["workflow_call"]["inputs"]
        self.assertIs(inputs["pin-nightly-date"]["default"], False)
        for env in (
            {"PIN_NIGHTLY_DATE": "false"},
            {"PIN_NIGHTLY_DATE": "true", "GETTING_STARTED": "true"},
        ):
            with self.subTest(env=env):
                rows = self.run_step(COMMIT_TIME=self.COMMIT_TIME, **env)
                self.assertTrue(rows)
                for row in rows:
                    self.assertNotIn("nightly_date", row)

    def test_a_build_uses_the_day_only_for_the_commit_of_the_run(self) -> None:
        for name in ("linux", "macos", "windows"):
            with self.subTest(name=name):
                with open(f".github/workflows/build_wheels_{name}.yml") as f:
                    env = yaml.safe_load(f)["jobs"]["build"]["env"]
                self.assertEqual(
                    env["NIGHTLY_DATE"],
                    "${{ inputs.ref == '' && inputs.repository == github.repository "
                    "&& matrix.nightly_date || '' }}",
                )
