"""Check isolated provider discovery against the pinned Hermes implementation."""
from contextlib import ExitStack
import inspect
import json
import os
from pathlib import Path
import subprocess
import tempfile

from hcm.managed_inference import cloud_provider_state, local_choices, policy as inference_policy, server_policy
from hcm.cloud_boundary import PRIVATE
from hcm.managed_runtime import CLOUD_ENDPOINT_CHECK, CLOUD_REVIEW, IMAGE, PRIVATE_PATH_CHECK, private_servers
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
        for filename in ("pinned_synthetic_controls.py", "pinned_provider_return.py", "pinned_picker.py", "pinned_context.py"):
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
            ("withdrawn Ollama", {"model": {"provider": "ollama", "base_url": "http://127.0.0.1:11434/v1"}}, {}, "blocked:model"),
            ("allowed Ollama", {"model": {"provider": "ollama", "base_url": "http://127.0.0.1:11434/v1"}}, {}, "configured:ollama"),
            ("named LM Studio fallback", {}, {"fallback_providers": [{"provider": "lm-studio"}]}, "blocked:fallback"),
            ("configured vendor destination", {"model": {"provider": "custom", "base_url": "http://127.0.0.1:1234/v1"}}, {}, "blocked:model"),
        ):
            (home / "config.yaml").write_text(json.dumps(default))
            (home / "profiles" / "research" / "config.yaml").write_text(json.dumps(named))
            actual = subprocess.run([*command, script, '["","research"]', json.dumps(PRIVATE),
                                     "[11434]" if name == "allowed Ollama" else "[]"], check=True, capture_output=True,
                                    text=True, timeout=timeout).stdout.partition("\n")[0]
            assert actual == expected, (name, actual, expected)
            print(f"PASS pinned Cloud policy · {name}", flush=True)

        # Which private servers does the pinned client itself resolve? Only these can ever be offered for approval.
        base = {"model": {"provider": "openrouter", "default": "m"}}
        url = "http://192.168.7.{}:8080/v1"
        for name, default, named, env, expected in (
            ("main", {"model": {"provider": "custom", "default": "m", "base_url": url.format(1)}}, {}, "", [1]),
            ("named profile", base, {"model": {"provider": "custom", "default": "m", "base_url": url.format(2)}}, "", [2]),
            ("registered and disabled", {**base, "providers": {"a": {"base_url": url.format(3)},
                                                                 "b": {"base_url": url.format(4), "enabled": False}}}, {}, "", [3]),
            ("fallback", {**base, "fallback_providers": [{"provider": "custom", "model": "f", "base_url": url.format(5)}]}, {}, "", [5]),
            ("auxiliary", {**base, "auxiliary": {"vision": {"provider": "custom", "model": "v", "base_url": url.format(6)}}}, {}, "", [6]),
            ("environment", {"model": {"provider": "openai-api", "default": "m"}}, {},
             "OPENAI_API_KEY=sk-synthetic-synthetic-key\nOPENAI_BASE_URL=" + url.format(7) + "\n", [7]),
            ("unrelated and unused", base, {}, "TELEMETRY_ENDPOINT=http://192.168.7.8/\nSMART_HOME_BASE_URL=http://192.168.7.9/\n"
             "OLLAMA_HOST=192.168.7.10:11434\nDEEPSEEK_BASE_URL=http://192.168.7.11/v1\n", []),
        ):
            (home / "config.yaml").write_text(json.dumps(default))
            (home / "profiles" / "research" / "config.yaml").write_text(json.dumps(named))
            (home / ".env").write_text(env)
            (home / ".env").chmod(0o644)
            output = subprocess.run([*command, script, '["","research"]', json.dumps(PRIVATE), "[]"], check=True, capture_output=True,
                                    text=True, timeout=timeout).stdout.partition("\n")
            assert output[0] == "configured" and output[2].strip() != "null", (name, output)
            found = [address for address, _ in private_servers(output[2])["servers"]]
            assert found == [f"192.168.7.{number}" for number in expected], (name, found)
            print(f"PASS pinned private server review · {name}", flush=True)
        (home / ".env").unlink()
        (home / "profiles" / "research" / "config.yaml").write_text("{}")
        (home / "config.yaml").write_text(json.dumps({"model": {
            "provider": "ollama", "base_url": "http://127.0.0.1:11434/v1"}}))
        listener = "import socket; server = socket.create_server(('127.0.0.1', 11434))"
        for setup, expected in [(listener, "reachable"), ("", "unreachable")]:
            result = subprocess.run([*command, setup + "\n" + CLOUD_ENDPOINT_CHECK], text=True,
                                    capture_output=True, check=True, timeout=timeout)
            assert result.stdout.strip() == expected, result.stdout
        print("PASS isolated Cloud endpoint availability and refusal", flush=True)

        class PinnedRuntime:
            def inspect_role_config(self, role, program, *args, preview=None):
                assert role == "local" and preview is None
                result = subprocess.run([*command, program, *args], capture_output=True, timeout=timeout)
                if result.returncode:
                    raise AssertionError(result.stderr.decode("utf-8", errors="replace")[-1800:])
                return result.stdout

        (home / "config.yaml").write_text("{}")
        (home / "profiles" / "research" / "config.yaml").write_text("{}")
        installed = inference_policy("local", "approved", {"default", "research"}, [])
        (policy / "config.yaml").write_text(json.dumps(installed))
        local_generation_probe(PinnedRuntime(), {"default", "research"}, "approved")
        print("PASS pinned Local profile defaults and named-profile routes", flush=True)

        servers = [("hcm-" + "a" * 16, "Ollama", 11434), ("hcm-" + "b" * 16, "llama.cpp", 8080)]
        names = {"default", "research"}
        first, second = (row[0] for row in servers)
        settings = server_policy(names, ["research"], servers)
        (policy / "config.yaml").write_text(json.dumps(settings))
        chosen = {"provider": "custom:" + first, "default": "same:7b"}
        named = {"provider": "custom:" + second, "default": "same:7b"}
        wrong = "http://127.0.0.1:19666/v1"
        (home / "profiles" / "research" / "config.yaml").write_text(json.dumps({"model": named}))
        for case, default, verdict in (
            ("same model", {"model": chosen}, "verified"),
            ("picker state", {"model": dict(chosen, default="other:8b"),
                              "providers": {first: {"default_model": "other:8b"}, second: {}}}, "verified"),
            ("unselected", {}, "missing"),
            ("conflict", {"model": chosen, "providers": {first: {"url": wrong}}}, "collision"),
            ("alias", {"model": chosen, "custom_providers": [{"name": first, "base_url": wrong}]}, "alias"),
            ("auxiliary", {"model": chosen, "auxiliary": {"vision": {"base_url": wrong}}}, "auxiliary"),
            ("another approved auxiliary", {"model": chosen, "auxiliary": {"vision": {
                "provider": named["provider"], "model": "another"}}}, "verified"),
            ("unselected auxiliary", {"auxiliary": {"vision": {"url": wrong}}}, "auxiliary"),
            ("conflicting main", {"model": dict(chosen, base_url=wrong)}, "collision"),
            ("raw fallback", {"model": chosen, "fallback_providers": ["other"]}, "fallback"),
            ("retired tuning", {"model": dict(chosen, provider="custom:hcm-local")}, "selection"),
        ):
            (home / "config.yaml").write_text(json.dumps(default))
            found = local_choices(PinnedRuntime(), names, settings["providers"])
            assert found == {"default": verdict, "research": "verified"}, (case, found)
            if case == "same model":
                actual = local_choices(PinnedRuntime(), names, settings["providers"], selected=True)
                assert actual == {"default": first, "research": second}, actual
        (home / "config.yaml").write_text(json.dumps({"model": chosen}))
        settings = server_policy(names, ["research"], servers[1:])
        (policy / "config.yaml").write_text(json.dumps(settings))
        assert local_choices(PinnedRuntime(), names, settings["providers"]) == {
            "default": "selection", "research": "verified"}
        print("PASS locked Local choices, conflicts and withdrawal", flush=True)


if __name__ == "__main__":
    from image_storage import preflight

    preflight()
    image = os.environ.get("HCM_TEST_HERMES_IMAGE", IMAGE)
    if os.environ.get("GITHUB_ACTIONS") and image != IMAGE:
        raise SystemExit("GitHub Actions requires the pinned Hermes image.")
    check_paths(image)
    check_providers(image)
