import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path
from unittest import main, mock, TestCase


sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "release" / "pypi"))

import check_staged_metadata as csm  # noqa: E402


METADATA = """Metadata-Version: 2.1
Name: torch
Version: 2.16.0
Requires-Python: >=3.10
Classifier: Programming Language :: Python :: 3.11
Requires-Dist: filelock

"""


def wheel(directory, name, padding=0):
    path = os.path.join(directory, name)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("torch-2.16.0.dist-info/METADATA", METADATA)
        zf.writestr("torch/pad.bin", b"\0" * padding)
    return path


class TestSizeLimit(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, "recorded")
        self.small = wheel(self.tmp.name, "torch-2.16.0-cp311-cp311-win_amd64.whl")
        self.big = wheel(
            self.tmp.name,
            "torch-2.16.0-cp311-cp311-manylinux_2_28_x86_64.whl",
            padding=20_000,
        )
        # PyPI is not reachable from the tests; its comparison is informational
        patcher = mock.patch.object(csm, "_fetch", side_effect=OSError("offline"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def check(self, max_mb):
        result = os.path.join(self.tmp.name, "result.json")
        with mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""}):
            code = csm.check(
                self.dir, "torch", "2.16.0", "3.11", ["win_amd64"], max_mb, result
            )
        with open(result) as f:
            return code, json.load(f)

    def test_record_refuses_a_wheel_over_the_limit(self):
        self.assertEqual(csm.record(self.small, self.dir, "2.16.0", 0.01), 0)
        self.assertEqual(csm.record(self.big, self.dir, "2.16.0", 0.01), 1)

    def test_the_check_fails_and_reports_a_wheel_over_the_limit(self):
        for path in (self.small, self.big):
            csm.record(path, self.dir, "2.16.0", 1)
        code, result = self.check(0.01)
        self.assertEqual(code, 1)
        self.assertFalse(result["valid"])
        self.assertIn("Over the 0.01 MB limit", result["summary"])
        self.assertIn("manylinux_2_28_x86_64", result["summary"])

    def test_the_check_passes_under_the_limit(self):
        for path in (self.small, self.big):
            csm.record(path, self.dir, "2.16.0", 1)
        code, result = self.check(1)
        self.assertEqual(code, 0)
        self.assertTrue(result["valid"])
        self.assertEqual(result["wheels"], 2)
        self.assertIn(
            "metadata consistent, largest 0.0 MB (limit 1 MB)", result["summary"]
        )

    def test_the_default_limit_is_850_mb(self):
        self.assertEqual(csm.MAX_MB, 850)
        self.assertEqual(csm.MB, 10**6)


if __name__ == "__main__":
    main()
