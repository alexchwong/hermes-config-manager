"""Check isolated provider discovery against the pinned Hermes implementation."""
from contextlib import ExitStack
import inspect
import json
import os
from pathlib import Path
import subprocess
import tempfile

from hcm.managed_inference import cloud_provider_state, policy as inference_policy
from hcm.managed_runtime import CLOUD_ENDPOINT_CHECK, CLOUD_REVIEW, IMAGE, PRIVATE_PATH_CHECK
from hcm.managed_service import local_generation_probe


def check_paths(image=IMAGE, *, timeout=55):
    # No bind mounts, installed home, or user settings. Send only per-profile synthetic paths.
    paths = ["auth.json", "auth.json.corrupt", ".netrc", "cert.pem", "home/notes.txt", "docs/reading.txt"]
    paths += ["proxy_token", ".cargo/credentials.toml", ".config/rclone/rclone.conf", "tools/token.json"]
    result = subprocess.run([
        "docker", "run", "--rm", "--pull", "never", "-i", "--network", "none", "--read-only",
        "--tmpfs", "/opt/data:rw,nosuid,nodev,noexec", "--user", "10000:10000", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--tmpfs", "/tmp:rw,nosuid,nodev,noexec", "--env", "HOME=/tmp", "--env", "HERMES_HOME=/tmp/empty",
        "--entrypoint", "/opt/hermes/.venv/bin/python", image, "-I", "-c", PRIVATE_PATH_CHECK,
    ], input=json.dumps(paths), text=True, capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError("Pinned path-policy check failed: " + result.stderr[-900:])
    flags = json.loads(result.stdout)
    assert flags[:7] == [True, True, True, True, True, False, True]
    assert len(flags) == len(paths) and all(type(flag) is bool for flag in flags)
    print("Synthetic residual fixtures now recognised as private:", sum(flags[7:]), flush=True)
    print("PASS isolated Hermes credential predicates", flush=True)


def check_providers(image=IMAGE, *, timeout=55, reuse=False):
    with tempfile.TemporaryDirectory() as directory, ExitStack() as cleanup:
        root = Path(directory)
        home, policy = root / "home", root / "policy"
        for path in (home, policy, home / "profiles", home / "profiles" / "research"):
            path.mkdir(mode=0o755)
            # The outer temporary directory stays private. Only synthetic, mounted files
            # must be readable by the distinct container uid under a strict host umask.
            path.chmod(0o755)
            if path.name != "profiles":
                fixture = path / "config.yaml"
                fixture.touch(mode=0o644)
                fixture.chmod(0o644)
        (policy / "config.yaml").write_text('{"terminal":{"backend":"local"}}\n')
        command = [
            "docker", "run", "--rm", "--pull", "never", "--network", "none", "--read-only", "--user", "10000:10000",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec",
            "--mount", f"type=bind,src={home},dst=/opt/data,readonly",
            "--mount", f"type=bind,src={policy},dst=/etc/hermes,readonly",
            "--env", "HOME=/opt/data", "--entrypoint", "/opt/hermes/.venv/bin/python",
            image, "-I", "-c",
        ]
        if reuse:
            # A VFS container start copies the entire root. Keep just this synthetic, read-only
            # fixture running. Each probe still gets a fresh isolated interpreter.
            create = ["docker", "create", *command[3:], "import time; time.sleep(600)"]
            container = subprocess.check_output(create, text=True).strip()
            cleanup.callback(subprocess.run, ["docker", "rm", "--force", container], check=True)
            subprocess.run(["docker", "start", container], check=True, timeout=timeout)
            command = ["docker", "exec", container, "/opt/hermes/.venv/bin/python", "-I", "-c"]
        # Synthetic inputs only. Keep control output and credentials out of failure logs.
        for filename in ("pinned_synthetic_controls.py", "pinned_provider_return.py", "pinned_picker.py"):
            controls = Path(__file__).with_name(filename).read_text()
            if filename == "pinned_synthetic_controls.py":
                from hcm.managed_backup import paused_schedules, unique_fields
                controls = inspect.getsource(unique_fields) + "\n" + inspect.getsource(paused_schedules) + "\n" + controls
            result = subprocess.run([*command, controls], capture_output=True, text=True, timeout=120)
            if result.returncode:
                raise RuntimeError(f"Isolated {filename} failed. Check the pinned image.")
            print(result.stdout, end="", flush=True)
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
                                    text=True, timeout=timeout).stdout.strip()
            assert actual == expected, (name, actual, expected)
            print(f"PASS pinned Cloud policy · {name}", flush=True)

        (home / "config.yaml").write_text(json.dumps({"model": {
            "provider": "ollama", "base_url": "http://127.0.0.1:11434/v1"}}))
        listener = "import socket; server = socket.create_server(('127.0.0.1', 11434))"
        for setup, expected in [(listener, "reachable"), ("", "unreachable")]:
            result = subprocess.run([*command, setup + "\n" + CLOUD_ENDPOINT_CHECK], text=True,
                                    capture_output=True, check=True, timeout=timeout)
            assert result.stdout.strip() == expected, result.stdout
        print("PASS isolated Cloud endpoint availability and refusal", flush=True)

        class PinnedRuntime:
            def inspect_role_config(self, role, program, *args):
                assert role == "local"
                result = subprocess.run([*command, program, *args], capture_output=True, timeout=timeout)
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
    from image_storage import preflight

    preflight()
    image = os.environ.get("HCM_TEST_HERMES_IMAGE", IMAGE)
    if os.environ.get("GITHUB_ACTIONS") and image != IMAGE:
        raise SystemExit("GitHub Actions requires the pinned Hermes image.")
    check_paths(image)
    check_providers(image)
