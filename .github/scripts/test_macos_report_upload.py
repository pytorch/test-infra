import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import run_with_env_secrets
import yaml


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = yaml.safe_load((ROOT / ".github/workflows/macos_job.yml").read_text())
STEPS = WORKFLOW["jobs"]["job"]["steps"]
SETUP = next(step for step in STEPS if step["name"] == "Prepare test run reports")
STAGE = next(step for step in STEPS if step["name"] == "Stage test run reports")
UPLOAD = next(step for step in STEPS if step["name"] == "Upload test run reports")
FORK_GATE = "!(github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name != github.repository)"


class MacOSReportUploadTest(unittest.TestCase):
    def run_setup(
        self, tmp, job_id="12345", step=SETUP, docker_present=False, **overrides
    ):
        # Use the real Python/shutil.which guard with a controlled host-only PATH.
        bin_dir = tmp / "bin"
        bin_dir.mkdir(exist_ok=True)
        for program in ("bash", "python3", "rm", "mkdir", "cp"):
            link = bin_dir / program
            if not link.exists():
                link.symlink_to(shutil.which(program))
        if docker_present:
            docker = bin_dir / "docker"
            docker.write_text("#!/bin/sh\nexit 0\n")
            docker.chmod(0o755)
        return subprocess.run(
            ["bash", "-euc", step["run"]],
            env={
                **os.environ,
                "PATH": str(bin_dir),
                "REPORT_JOB_ID": job_id,
                "RUNNER_TEMP": str(tmp),
                "GITHUB_ENV": str(tmp / "env"),
                "GITHUB_OUTPUT": str(tmp / "output"),
                **overrides,
            },
            capture_output=True,
            text=True,
        )

    def test_positive_check_run_id_sets_report_environment(self):
        with tempfile.TemporaryDirectory(prefix="reports with spaces ") as name:
            tmp = Path(name)
            report_dir = tmp / "test-run-reports"
            report_dir.mkdir()
            (report_dir / "stale.report.jsonl").write_text("stale")
            sibling = tmp / "keep.txt"
            sibling.write_text("keep")
            result = self.run_setup(tmp)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                (tmp / "env").read_text().splitlines(),
                ["JOB_ID=12345", f"RUNNER_TEST_RUN_REPORTS_DIR={report_dir}"],
            )
            self.assertEqual((tmp / "output").read_text(), "ready=true\n")
            self.assertEqual(list(report_dir.iterdir()), [])
            self.assertEqual(sibling.read_text(), "keep")

    def test_unavailable_id_warns_without_changing_environment(self):
        for job_id in ("", "0", "-1", "01", "1.2", "not-an-id", "123\n456"):
            with self.subTest(job_id=job_id), tempfile.TemporaryDirectory() as name:
                tmp = Path(name)
                env_file = tmp / "env"
                env_file.write_text("EXISTING=keep\n")
                result = self.run_setup(tmp, job_id)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("::warning::", result.stdout)
                self.assertEqual(env_file.read_text(), "EXISTING=keep\n")
                self.assertFalse((tmp / "output").exists())
                self.assertFalse((tmp / "test-run-reports").exists())

    def test_prep_failure_does_not_mark_reports_ready(self):
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            result = self.run_setup(tmp, GITHUB_ENV=str(tmp))
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((tmp / "output").exists())
            self.assertIs(SETUP["continue-on-error"], True)

    def test_prep_script_is_valid_bash(self):
        result = subprocess.run(
            ["bash", "-n"], input=SETUP["run"], capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(SETUP["shell"], "bash -l {0}")

    def test_reporting_is_default_off_nonblocking_and_fork_gated(self):
        inputs = WORKFLOW[True]["workflow_call"]["inputs"]
        self.assertEqual(inputs["upload-test-run-reports"]["type"], "boolean")
        self.assertIs(inputs["upload-test-run-reports"]["default"], False)
        self.assertEqual(
            SETUP["if"],
            "${{ inputs.upload-test-run-reports && github.event_name != 'pull_request_target' && "
            + FORK_GATE
            + " }}",
        )
        self.assertEqual(
            UPLOAD["if"],
            "${{ always() && inputs.upload-test-run-reports && github.event_name != 'pull_request_target' && job.check_run_id && "
            "steps.test-run-reports.outputs.ready == 'true' && "
            "steps.stage-test-run-reports.outputs.ready == 'true' && "
            + FORK_GATE
            + " }}",
        )
        self.assertEqual(
            STAGE["if"],
            UPLOAD["if"].replace(
                " && steps.stage-test-run-reports.outputs.ready == 'true'", ""
            ),
        )
        for step in (SETUP, STAGE, UPLOAD):
            self.assertIs(step["continue-on-error"], True)
        self.assertEqual(SETUP["id"], "test-run-reports")

    def test_staging_includes_only_flat_regular_reports(self):
        with tempfile.TemporaryDirectory(prefix="stage with spaces ") as name:
            tmp = Path(name)
            report_dir = tmp / "test-run-reports"
            report_dir.mkdir()
            (report_dir / "case with spaces.report.jsonl").write_text("report")
            (report_dir / "unrelated.txt").write_text("do not upload")
            matching_dir = report_dir / "directory.report.jsonl"
            matching_dir.mkdir()
            (matching_dir / "descendant.txt").write_text("do not upload")
            (matching_dir / "descendant.report.jsonl").write_text("do not upload")
            external = tmp / "external.txt"
            external.write_text("do not upload")
            (report_dir / "symlink.report.jsonl").symlink_to(external)
            upload_dir = tmp / "test-run-reports-upload"
            upload_dir.mkdir()
            (upload_dir / "stale.report.jsonl").write_text("stale")
            result = self.run_setup(tmp, step=STAGE)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                sorted(p.name for p in upload_dir.iterdir()),
                ["case with spaces.report.jsonl"],
            )
            self.assertEqual(
                (upload_dir / "case with spaces.report.jsonl").read_text(), "report"
            )
            self.assertEqual((tmp / "output").read_text(), "ready=true\n")
            self.assertFalse((tmp / "env").exists())

    def test_missing_or_symlinked_report_directory_does_not_stage(self):
        for symlinked in (False, True):
            with self.subTest(
                symlinked=symlinked
            ), tempfile.TemporaryDirectory() as name:
                tmp = Path(name)
                if symlinked:
                    external = tmp / "external"
                    external.mkdir()
                    (external / "external.report.jsonl").write_text("do not upload")
                    (tmp / "test-run-reports").symlink_to(
                        external, target_is_directory=True
                    )
                result = self.run_setup(tmp, step=STAGE)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("::warning::", result.stdout)
                self.assertFalse((tmp / "output").exists())
                self.assertEqual(list((tmp / "test-run-reports-upload").iterdir()), [])

    def test_staging_failure_does_not_mark_upload_ready(self):
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            (tmp / "test-run-reports").mkdir()
            result = self.run_setup(tmp, step=STAGE, GITHUB_OUTPUT=str(tmp))
            self.assertNotEqual(result.returncode, 0)
            self.assertIs(STAGE["continue-on-error"], True)

    def test_input_documents_trusted_native_prerequisites(self):
        description = WORKFLOW[True]["workflow_call"]["inputs"][
            "upload-test-run-reports"
        ]["description"]
        for phrase in (
            "trusted job scripts",
            "repository/ref",
            "test-infra-repository/test-infra-ref",
            "trusted AWS runners",
            "existing S3 credentials",
            "native host path",
            "non-container",
            "pull_request_target",
            "top-level regular, non-symlink",
        ):
            self.assertIn(phrase, description)

    def test_docker_on_path_skips_report_prep(self):
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            result = self.run_setup(tmp, docker_present=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("::warning::", result.stdout)
            self.assertIn("only native host scripts", result.stdout)
            self.assertFalse((tmp / "env").exists())
            self.assertFalse((tmp / "output").exists())
            self.assertFalse((tmp / "test-run-reports").exists())

    def test_existing_helper_selects_host_only_without_docker(self):
        for docker_path in (None, "/fake/docker"):
            with (
                self.subTest(docker_path=docker_path),
                patch.dict(
                    os.environ,
                    {"ALL_SECRETS": "{}", "RUNNER_TEMP": "/tmp/native"},
                    clear=True,
                ),
                patch("sys.argv", ["run_with_env_secrets.py", ""]),
                patch.object(
                    run_with_env_secrets.shutil, "which", return_value=docker_path
                ),
                patch.object(
                    run_with_env_secrets, "run_cmd_or_die", return_value="container-id"
                ) as run,
                patch.object(run_with_env_secrets.subprocess, "run") as stop,
            ):
                run_with_env_secrets.main()
                if docker_path is None:
                    run.assert_called_once_with("bash /tmp/native/exec_script")
                    stop.assert_not_called()
                else:
                    self.assertIn("docker run", run.call_args_list[0].args[0])
                    self.assertEqual(
                        run.call_args_list[1].args,
                        ("docker exec -t container-id /exec",),
                    )
                    stop.assert_called_once_with(
                        ["docker", "stop", "container-id"], check=False
                    )

    def test_linux_identity_and_upload_contract(self):
        self.assertEqual(SETUP["env"], {"REPORT_JOB_ID": "${{ job.check_run_id }}"})
        self.assertEqual(
            UPLOAD["uses"], "pytorch/test-infra/.github/actions/upload-artifact-s3@main"
        )
        self.assertEqual(
            UPLOAD["with"],
            {
                "s3-bucket": "gha-artifacts",
                "s3-prefix": "torchci-reports/${{ github.repository }}/${{ github.run_id }}/${{ job.check_run_id }}",
                "retention-days": 14,
                "if-no-files-found": "ignore",
                "path": "${{ runner.temp }}/test-run-reports-upload/*.report.jsonl",
            },
        )

    def test_no_permission_or_credential_changes(self):
        self.assertNotIn("permissions", WORKFLOW)
        self.assertNotIn("permissions", WORKFLOW["jobs"]["job"])
        self.assertEqual(
            WORKFLOW["jobs"]["job"]["env"],
            {
                "REPOSITORY": "${{ inputs.repository || github.repository }}",
                "SCRIPT": "${{ inputs.script }}",
            },
        )
        self.assertFalse(
            any("configure-aws-credentials" in step.get("uses", "") for step in STEPS)
        )
        self.assertFalse(
            any("get-workflow-job-id" in step.get("uses", "") for step in STEPS)
        )

    def test_prep_precedes_script_and_upload_survives_test_failure(self):
        script = next(step for step in STEPS if step["name"] == "Run script")
        self.assertEqual(script["shell"], "bash -l {0}")
        self.assertEqual(script["continue-on-error"], "${{ inputs.continue-on-error }}")
        self.assertLess(STEPS.index(SETUP), STEPS.index(script))
        self.assertLess(STEPS.index(script), STEPS.index(STAGE))
        self.assertLess(STEPS.index(STAGE), STEPS.index(UPLOAD))
        cleanup = next(step for step in STEPS if step["name"] == "Clean up disk space")
        self.assertLess(STEPS.index(UPLOAD), STEPS.index(cleanup))
        self.assertIn("always()", UPLOAD["if"])

    def test_regression_suite_is_wired_into_ci(self):
        tests = yaml.safe_load((ROOT / ".github/workflows/tests.yml").read_text())
        script = tests["jobs"]["test-tools"]["with"]["script"]
        self.assertIn("python3 -m unittest -v test_macos_report_upload", script)
        self.assertIn(
            ".github/workflows/macos_job.yml", tests[True]["pull_request"]["paths"]
        )


if __name__ == "__main__":
    unittest.main()
