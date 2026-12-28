import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import List, Optional
from unittest import main, TestCase


UV_ENV = Path(__file__).resolve().parents[2] / ".github" / "scripts" / "uv_env.sh"

VENV = "venv-123"

# Shadow rm and sleep with functions that log their arguments to $CALLS. The
# first $RM_FAILURES calls to rm fail the way it does on a busy directory.
STUBS = """
rm_calls=0
rm() {
    echo "rm $*" >> "${CALLS}"
    rm_calls=$(( rm_calls + 1 ))
    if (( rm_calls <= RM_FAILURES )); then
        echo "rm: cannot remove '${!#}': Device or resource busy" >&2
        return 1
    fi
}
sleep() { echo "sleep $*" >> "${CALLS}"; }
"""


class TestRemoveUvVenv(TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.calls_file = self.root / "calls"

    def run_bash(
        self, script: str, target_os: Optional[str], rm_failures: int = 0
    ) -> "subprocess.CompletedProcess[str]":
        self.calls_file.write_text("")
        env = {
            "PATH": os.environ["PATH"],
            "CALLS": str(self.calls_file),
            "RM_FAILURES": str(rm_failures),
        }
        if target_os is not None:
            env["TARGET_OS"] = target_os
        return subprocess.run(
            ["bash", "-euo", "pipefail", "-c", f'source "{UV_ENV}"\n{script}'],
            cwd=self.root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=60,
        )

    def calls(self) -> List[str]:
        return self.calls_file.read_text().splitlines()

    def make_venv(self) -> Path:
        venv = self.root / VENV
        (venv / "Lib" / "site-packages").mkdir(parents=True)
        (venv / "Lib" / "site-packages" / "mod.py").write_text("")
        return venv

    def test_deactivates_and_deletes_directory(self) -> None:
        for target_os in ("windows", "macos-arm64", "linux"):
            with self.subTest(target_os=target_os):
                venv = self.make_venv()
                result = self.run_bash(
                    'deactivate() { echo deactivate >> "${CALLS}"; }\n'
                    f"remove_uv_venv {VENV}",
                    target_os,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(venv.exists())
                self.assertEqual(self.calls(), ["deactivate"])
                self.assertEqual(result.stdout, "")

    def test_deletes_directory_without_an_active_venv(self) -> None:
        venv = self.make_venv()
        result = self.run_bash(f"remove_uv_venv {VENV}", "windows")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(venv.exists())
        self.assertEqual(result.stdout, "")

    def test_windows_retries_a_busy_directory_with_backoff(self) -> None:
        result = self.run_bash(
            f"{STUBS}\nremove_uv_venv {VENV}\necho done", "windows", rm_failures=2
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        rm = f"rm -rf -- {VENV}"
        self.assertEqual(self.calls(), [rm, "sleep 2", rm, "sleep 4", rm])
        self.assertIn("(attempt 1/4); retrying in 2s", result.stderr)
        self.assertIn("(attempt 2/4); retrying in 4s", result.stderr)
        self.assertEqual(result.stdout, "done\n")

    def test_windows_warns_when_the_directory_stays_busy(self) -> None:
        result = self.run_bash(
            f"{STUBS}\nremove_uv_venv {VENV}\necho done", "windows", rm_failures=4
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        rm = f"rm -rf -- {VENV}"
        self.assertEqual(
            self.calls(), [rm, "sleep 2", rm, "sleep 4", rm, "sleep 8", rm]
        )
        warning, after = result.stdout.splitlines()
        self.assertTrue(warning.startswith("::warning::"), warning)
        self.assertIn(VENV, warning)
        self.assertEqual(after, "done")

    def test_other_platforms_fail_without_retrying(self) -> None:
        for target_os in ("macos-arm64", "linux", None):
            with self.subTest(target_os=target_os):
                result = self.run_bash(
                    f"{STUBS}\nremove_uv_venv {VENV}\necho done",
                    target_os,
                    rm_failures=1,
                )
                self.assertEqual(result.returncode, 1)
                self.assertEqual(self.calls(), [f"rm -rf -- {VENV}"])
                self.assertEqual(result.stdout, "")

    def test_earlier_failure_keeps_its_exit_code(self) -> None:
        result = self.run_bash(
            f"{STUBS}\n(exit 7)\nremove_uv_venv {VENV}", "windows", rm_failures=4
        )
        self.assertEqual(result.returncode, 7)
        self.assertEqual(self.calls(), [])
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    main()
