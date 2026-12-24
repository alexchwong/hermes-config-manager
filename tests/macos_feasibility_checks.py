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
from urllib.request import Request, urlopen

import macos_feasibility as feasibility
import macos_feasibility_probe as probe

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

    def ssh(self, command, limit, data=None):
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
        if "git rev-parse" in command:
            return reply("0" * 40 if self.fault == "commit" else feasibility.HERMES_COMMIT)
        if command == "python3 -":
            return reply("https://github.com/astral-sh/uv/releases/download/0.13.5/uv-aarch64-unknown-linux-gnu.tar.gz " + "a" * 64)
        if command.startswith("curl"):
            return reply(code=22 if self.fault == "uv outage" else 0)
        if command.startswith("sha256sum uv.tar.gz"):
            return reply("a" * 64)
        if "uv sync" in command and self.fault == "install":
            return reply(code=1)
        if "sha256sum uv.lock" in command:
            return reply("b" * 64 + "\n3.14.3 /home/ubuntu/hermes-agent/.venv/bin/python 0.0.0")
        if "probe.py 2>" in command:
            turn = {**dict.fromkeys(probe.CHECKS, True), "process": 7, "seconds": 2.0}
            count = 5 if self.fault == "turns" else 6
            return reply(f"noise {SECRET}\n" + probe.PREFIX + json.dumps({"startup": 40.0, "turns": [turn] * count}))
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

    def attempt(self, fault=None):
        report = feasibility.Report(Clock())
        self.lab, log = FakeLab(report, fault), io.StringIO()
        with contextlib.redirect_stdout(log):
            code = feasibility.experiment(report, self.lab)
        text = (self.root / "report/macos-feasibility/result.json").read_text()
        summary = (self.root / "summary.md").read_text()
        self.assertNotIn(SECRET, text + summary + log.getvalue())
        self.assertEqual(self.lab.closed, 1)
        return code, json.loads(text), summary, log.getvalue()

    def test_a_fault_in_stage_a_is_classified_and_leaves_b_unstarted(self):
        for fault, status in (("host", "BLOCKED"), ("outage", "BLOCKED"), ("digest", "FAIL"), ("guest", "FAIL"),
                              ("timeout", "FAIL"), ("forced", "FAIL"), ("marker", "FAIL"), ("unexpected", "FAIL")):
            with self.subTest(fault=fault):
                code, data, *_ = self.attempt(fault)
                self.assertEqual((code, data["stages"]["A"]["status"]), (1, status))
                self.assertEqual(data["stages"]["B"]["status"], "NOT RUN")
                self.assertTrue(data["stages"]["A"]["firstFailure"] and data["stages"]["A"]["failedStep"])

    def test_an_incomplete_b_is_not_green(self):
        for fault, status in (("commit", "FAIL"), ("uv outage", "BLOCKED"), ("install", "FAIL"), ("turns", "FAIL")):
            with self.subTest(fault=fault):
                code, data, *_ = self.attempt(fault)
                self.assertEqual((code, data["stages"]["A"]["status"], data["stages"]["B"]["status"]), (1, "PASS", status))
                self.assertIsNone(data["seconds"]["estimatedFirstAnswerAfterRestart"])

    def test_missing_times_stay_unknown_and_completed_evidence_is_kept(self):
        _, data, summary, _ = self.attempt("forced")
        self.assertIsNotNone(data["seconds"]["firstBoot"])
        self.assertIsNone(data["seconds"]["repeatBoot"])
        self.assertIn("| repeatBoot | unknown |", summary)
        self.assertIn("| estimatedFirstAnswerAfterRestart | unknown |", summary)

    def test_failed_cleanup_is_not_green(self):
        code, data, *_ = self.attempt("cleanup")
        self.assertEqual((code, data["stages"]["B"]["status"]), (1, "PASS"))

    def test_complete_run_is_green_with_every_time_and_live_progress(self):
        code, data, summary, log = self.attempt()
        self.assertEqual((code, data["stages"]["A"]["status"], data["stages"]["B"]["status"]), (0, "PASS", "PASS"))
        times = data["seconds"]
        self.assertNotIn(None, times.values())
        self.assertEqual((times["firstCall"], times["laterCallsMedian"], len(times["laterCalls"])), (2.0, 2.0, 5))
        self.assertEqual(times["estimatedFirstAnswerAfterRestart"], round(times["repeatBoot"] + 42, 1))
        self.assertIn("provide QEMU ...", log)
        self.assertIn(summary, log)

    def test_real_cleanup_stops_the_process_and_removes_files(self):
        with patch.dict(os.environ, {"RUNNER_TEMP": str(self.root)}):
            lab = feasibility.Lab(feasibility.Report())
        lab.process = feasibility.subprocess.Popen(["sleep", "60"])
        lab.port = 9
        with patch.object(lab, "wait_exit", side_effect=lambda limit, wait=lab.wait_exit: wait(min(limit, 1))):
            self.assertEqual(lab.close(), {"guest": "forced", "complete": True})
        self.assertFalse(lab.directory.exists())


class ScriptedAgent:
    """Speak to the real handler as Hermes does, except for the one fault a case names."""

    def __init__(self, model, fault=None):
        self.base_url, self.model, self.fault, self.previous = model.url, probe.MODEL, fault, None

    def post(self, messages, model=probe.MODEL):
        tools = [] if self.fault == "tool not offered" else [{"type": "function", "function": {"name": "read_file"}}]
        body = json.dumps({"model": model, "messages": messages, "tools": tools}).encode()
        with urlopen(Request(self.base_url + "/chat/completions", body, {"Content-Type": "application/json"}), timeout=5) as reply:
            return json.loads(reply.read())["choices"][0]["message"]

    def run_conversation(self, prompt):
        messages = [{"role": "user", "content": prompt}]
        try:
            message = self.post(messages, "another-model" if self.fault == "fallback" else probe.MODEL)
        except OSError:
            return {"completed": True, "final_response": Path(re.search(r"/\S+\.txt", prompt)[0]).read_text().strip()}
        if message.get("tool_calls"):
            call = message["tool_calls"][0]
            fresh = "1|" + Path(json.loads(call["function"]["arguments"])["path"]).read_text().strip()
            content = json.dumps({"content": self.previous or fresh if self.fault == "stale output" else fresh})
            self.previous = fresh
            if self.fault == "tool error":
                content = json.dumps({"error": "could not read"})
            identity = "call_other" if self.fault == "wrong ID" else call["id"]
            if self.fault != "absent output":
                messages += [message, {"role": "tool", "tool_call_id": identity, "content": content}]
            message = self.post(messages)
        answer = "0" * 32 if self.fault == "incorrect answer" else message["content"]
        return {"completed": self.fault != "incomplete reply", "final_response": answer}


class TurnTest(unittest.TestCase):
    def evidence(self, fault=None):
        model = probe.ScriptedModel()
        self.addCleanup(model.server.server_close)
        self.addCleanup(model.server.shutdown)
        processes = iter(range(probe.TURNS)) if fault == "cold restart" else iter([7] * probe.TURNS)
        with tempfile.TemporaryDirectory() as workspace, patch.object(probe.os, "getpid", lambda: next(processes)):
            return {"startup": 1.0, "turns": probe.measure(model, ScriptedAgent(model, fault), workspace)}

    def test_matching_evidence_passes(self):
        self.assertIsNone(probe.judge(self.evidence()))

    def test_only_complete_matching_evidence_passes(self):
        for fault in ("tool not offered", "wrong ID", "stale output", "absent output", "tool error", "incorrect answer",
                      "incomplete reply", "fallback", "cold restart"):
            with self.subTest(fault=fault):
                self.assertIsNotNone(probe.judge(self.evidence(fault)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
