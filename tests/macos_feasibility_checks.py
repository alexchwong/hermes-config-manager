"""Offline checks of the macOS feasibility evaluator. They prove nothing about a real guest or Hermes."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import macos_feasibility as feasibility

SECRET = "synthetic-secret-sentinel"


class Clock:
    now = 0.0

    def __call__(self):
        self.now += 1
        return self.now


class FakeLab(feasibility.Lab):
    """A guest that behaves, except for the one fault a case names."""

    def __init__(self, report, fault=None):
        self.report, self.fault, self.closed, self.marker, self.running = report, fault, 0, None, False

    def host(self):
        return {"system": "Linux" if self.fault == "host" else "Darwin", "machine": "arm64"}

    def emulator(self):
        if self.fault == "outage":
            raise feasibility.Blocked("Homebrew could not provide QEMU.")
        return "11.2.0"

    def image(self):
        return [feasibility.IMAGE_SHA256], "0" * 64 if self.fault == "digest" else feasibility.IMAGE_SHA256

    def disks(self):
        if self.fault == "unexpected":
            raise RuntimeError(SECRET)

    def launch(self):
        self.running = True

    def alive(self):
        return self.running

    def pause(self):
        self.report.clock.now += 30

    def milestones(self):
        return "kernel"

    def ssh(self, command, limit):
        reply = lambda text="", code=0: SimpleNamespace(returncode=code, stdout=text, stderr=SECRET)
        if command == "true" and self.fault == "timeout":
            raise feasibility.TimedOut("The step ran out of time. The cause is not established.")
        if found := re.search(r"printf %s (\w+)", command):
            digest = hashlib.sha256(found[1].encode()).hexdigest()
            machine = "x86_64" if self.fault == "guest" else "aarch64"
            return reply(f"{digest}\nLinux\n{machine}\n1000\nubuntu\n26.04\n7.0.0-10-generic\nqemu\n")
        if found := re.match(r"echo (\w+) >", command):
            self.marker = found[1]
        if command.startswith("cat"):
            return reply("stale" if self.fault == "marker" else self.marker)
        return reply()

    def wait_exit(self, limit):
        self.running = False
        return None if self.fault == "forced" else 0

    def close(self):
        self.closed += 1
        return {"guest": "normal", "complete": self.fault != "cleanup"}


class EvaluatorTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for patcher in (patch.object(feasibility, "ROOT", self.root),
                        patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(self.root / "summary.md"), "TOKEN": SECRET})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def attempt(self, fault=None, stages=None):
        stages = stages or feasibility.STAGES
        report = feasibility.Report(tuple(stages), Clock())
        self.lab = FakeLab(report, fault)
        code = feasibility.experiment(report, self.lab, stages)
        text = (self.root / "report/macos-feasibility/result.json").read_text()
        summary = (self.root / "summary.md").read_text()
        self.assertNotIn(SECRET, text + summary)
        self.assertEqual(self.lab.closed, 1)
        return code, json.loads(text), summary

    def test_each_fault_is_classified_and_leaves_b_unstarted(self):
        for fault, status in (("host", "BLOCKED"), ("outage", "BLOCKED"), ("digest", "FAIL"), ("guest", "FAIL"),
                              ("timeout", "FAIL"), ("forced", "FAIL"), ("marker", "FAIL"), ("unexpected", "FAIL")):
            with self.subTest(fault=fault):
                code, data, _ = self.attempt(fault)
                self.assertEqual((code, data["stages"]["A"]["status"]), (1, status))
                self.assertEqual(data["stages"]["B"]["status"], "NOT RUN")
                self.assertTrue(data["stages"]["A"]["firstFailure"] and data["stages"]["A"]["failedStep"])

    def test_missing_times_stay_unknown_and_completed_evidence_is_kept(self):
        _, data, summary = self.attempt("forced")
        self.assertIsNotNone(data["seconds"]["firstBoot"])
        self.assertIsNone(data["seconds"]["repeatBoot"])
        self.assertIn("| repeatBoot | unknown |", summary)

    def test_failed_cleanup_is_not_green(self):
        code, data, _ = self.attempt("cleanup")
        self.assertEqual((code, data["stages"]["A"]["status"]), (1, "PASS"))

    def test_stage_a_alone_is_green_and_labelled(self):
        code, data, summary = self.attempt(stages={"A": feasibility.stage_a})
        self.assertEqual((code, data["stages"]["A"]["status"], data["stages"]["B"]["status"]), (0, "PASS", "NOT RUN"))
        self.assertGreater(data["seconds"]["repeatBoot"], 0)
        self.assertIn("Stage A only. Not acceptance evidence.", summary)

    def test_real_cleanup_stops_the_process_and_removes_files(self):
        with patch.dict(os.environ, {"RUNNER_TEMP": str(self.root)}):
            lab = feasibility.Lab(feasibility.Report(("A",)))
        lab.process = feasibility.subprocess.Popen(["sleep", "60"])
        lab.port = 9
        with patch.object(lab, "wait_exit", side_effect=lambda limit, wait=lab.wait_exit: wait(min(limit, 1))):
            self.assertEqual(lab.close(), {"guest": "forced", "complete": True})
        self.assertFalse(lab.directory.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
