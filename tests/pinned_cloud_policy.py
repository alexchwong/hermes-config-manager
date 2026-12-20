"""Check isolated provider discovery against the pinned Hermes implementation."""
import inspect
import json
import os
from pathlib import Path
import subprocess
import tempfile

from hcm.managed_inference import cloud_provider_state
from hcm.managed_runtime import CLOUD_REVIEW, IMAGE


def test():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        home, policy = root / "home", root / "policy"
        for path in (home, policy, home / "profiles", home / "profiles" / "research"):
            path.mkdir(mode=0o755)
        (policy / "config.yaml").write_text('{"terminal":{"backend":"local"}}\n')
        script = inspect.getsource(cloud_provider_state) + "\n" + CLOUD_REVIEW
        command = [
            "docker", "run", "--rm", "--network", "none", "--read-only", "--user", "10000:10000",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec",
            "--mount", f"type=bind,src={home},dst=/opt/data,readonly",
            "--mount", f"type=bind,src={policy},dst=/etc/hermes,readonly",
            "--env", "HOME=/opt/data", "--entrypoint", "/opt/hermes/.venv/bin/python",
            os.environ.get("HCM_TEST_HERMES_IMAGE", IMAGE), "-I", "-c", script, '["","research"]',
        ]
        for name, default, named, expected in (
            ("no provider", {}, {}, "absent"),
            ("allowed Ollama", {"model": {"provider": "ollama", "base_url": "http://127.0.0.1:11434/v1"}}, {}, "configured"),
            ("named LM Studio fallback", {}, {"fallback_providers": [{"provider": "lm-studio"}]}, "blocked"),
            ("configured vendor destination", {"model": {"provider": "custom", "base_url": "http://127.0.0.1:1234/v1"}}, {}, "blocked"),
        ):
            (home / "config.yaml").write_text(json.dumps(default))
            (home / "profiles" / "research" / "config.yaml").write_text(json.dumps(named))
            actual = subprocess.run(command, check=True, capture_output=True, text=True, timeout=55).stdout.strip()
            assert actual == expected, (name, actual, expected)
            print(f"PASS pinned Cloud policy · {name}", flush=True)


if __name__ == "__main__":
    test()
