"""Exercise the failure artifact without querying the host."""
from contextlib import chdir
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch


COLLECTOR = Path(__file__).resolve().parents[1] / ".github/diagnostics.py"


class FailureDiagnosticsTest(unittest.TestCase):
    def collect(self, inner=None, job="desktop"):
        env = {"GITHUB_JOB": job, "STEP_RESULTS": '["failure","unexpected"]'}
        if inner is not None:
            env["HCM_INNER_STEPS"] = inner
        with tempfile.TemporaryDirectory() as directory, chdir(directory), patch.dict(os.environ, env, clear=True):
            with patch("subprocess.run") as probe:
                probe.return_value.returncode = 0
                runpy.run_path(str(COLLECTOR), run_name="__main__")
            report = json.loads(Path("report/ci/diagnostics.json").read_text())
        self.assertEqual(report["stepConclusions"], ["failure"])
        self.assertNotIn("unexpected", json.dumps(report))
        return report["innerStepConclusions"]

    def test_distinguishes_failures_and_only_retains_known_results(self):
        for failed in ("entrypoints", "package"):
            expected = {failed: "failure", "policy": "skipped", "gateway": "cancelled"}
            extra = {"unexpected": "success", "worker": "success"}
            self.assertEqual(self.collect(json.dumps({**expected, **extra})), expected)
        self.assertEqual(self.collect('{"trace":"success","worker":"unexpected"}', "worker"),
                         {"trace": "success"})

    def test_missing_or_invalid_results_preserve_caller(self):
        for value in (None, "", "{", "[]", '{"gateway":["unexpected"]}', "x" * 1025):
            self.assertEqual(self.collect(value), {})
        self.assertEqual(self.collect('{"gateway":"failure"}', "unknown"), {})
