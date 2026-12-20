"""Check isolated provider discovery against the pinned Hermes implementation."""
import inspect
import json
import os
from pathlib import Path
import subprocess
import tempfile

from hcm.managed_inference import cloud_provider_state, policy as inference_policy
from hcm.managed_runtime import CLOUD_ENDPOINT_CHECK, CLOUD_REVIEW, IMAGE
from hcm.managed_service import local_generation_probe


def test():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        home, policy = root / "home", root / "policy"
        for path in (home, policy, home / "profiles", home / "profiles" / "research"):
            path.mkdir(mode=0o755)
        (policy / "config.yaml").write_text('{"terminal":{"backend":"local"}}\n')
        command = [
            "docker", "run", "--rm", "--network", "none", "--read-only", "--user", "10000:10000",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec",
            "--mount", f"type=bind,src={home},dst=/opt/data,readonly",
            "--mount", f"type=bind,src={policy},dst=/etc/hermes,readonly",
            "--env", "HOME=/opt/data", "--entrypoint", "/opt/hermes/.venv/bin/python",
            os.environ.get("HCM_TEST_HERMES_IMAGE", IMAGE), "-I", "-c",
        ]
        script = inspect.getsource(cloud_provider_state) + "\n" + CLOUD_REVIEW
        for name, default, named, expected in (
            ("no provider", {}, {}, "absent"),
            ("allowed Ollama", {"model": {"provider": "ollama", "base_url": "http://127.0.0.1:11434/v1"}}, {}, "configured:ollama"),
            ("named LM Studio fallback", {}, {"fallback_providers": [{"provider": "lm-studio"}]}, "blocked:fallback"),
            ("configured vendor destination", {"model": {"provider": "custom", "base_url": "http://127.0.0.1:1234/v1"}}, {}, "blocked:model"),
        ):
            (home / "config.yaml").write_text(json.dumps(default))
            (home / "profiles" / "research" / "config.yaml").write_text(json.dumps(named))
            actual = subprocess.run([*command, script, '["","research"]'], check=True, capture_output=True,
                                    text=True, timeout=55).stdout.strip()
            assert actual == expected, (name, actual, expected)
            print(f"PASS pinned Cloud policy · {name}", flush=True)

        (home / "config.yaml").write_text(json.dumps({"model": {
            "provider": "ollama", "base_url": "http://127.0.0.1:11434/v1"}}))
        listener = "import socket; server = socket.create_server(('127.0.0.1', 11434))"
        for setup, expected in [(listener, "reachable"), ("", "unreachable")]:
            result = subprocess.run([*command, setup + "\n" + CLOUD_ENDPOINT_CHECK], text=True,
                                    capture_output=True, check=True, timeout=30)
            assert result.stdout.strip() == expected, result.stdout
        print("PASS isolated Cloud endpoint availability and refusal", flush=True)

        class PinnedRuntime:
            def inspect_role_config(self, role, program, *args):
                assert role == "local"
                result = subprocess.run([*command, program, *args], capture_output=True, timeout=55)
                if result.returncode:
                    raise AssertionError(result.stderr.decode("utf-8", errors="replace")[-1800:])
                return result.stdout

        settings = {"temperature": 0.36, "top_p": 0.81, "top_k": 25, "repeat_penalty": 1.14, "seed": 37}
        for generation in (settings, {}):
            (home / "config.yaml").write_text('{"model":{"provider":"custom:hcm-local"}}' if generation else "{}")
            (home / "profiles" / "research" / "config.yaml").write_text("{}")
            installed = inference_policy("local", "approved", {"default", "research"}, [], generation)
            (policy / "config.yaml").write_text(json.dumps(installed))
            local_generation_probe(PinnedRuntime(), {"default", "research"}, "approved", generation)
        print("PASS pinned Local profile defaults and named-profile routes", flush=True)


if __name__ == "__main__":
    test()
