"""Exercise the installed Hermes profile, skill and dispatch integrations."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import subprocess
import threading
import time


class LocalModel(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        content = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path == "/v1/chat/completions"
        assert content["model"] == "fixture-model"
        body = json.dumps({"choices": [{"message": {"content": "OK"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def operation(call, name, request, success="verified", confirmed=None):
    plan = call(f"/api/agents/{name}/plan", request)
    applied = {"code": plan["code"]}
    if confirmed is not None:
        applied["confirmation"] = confirmed
    assert call(f"/api/agents/{name}/apply", applied)["status"] == "pending"
    deadline = time.monotonic() + 125
    while time.monotonic() < deadline:
        result = call("/api/agents/result")
        if result["status"] != "pending":
            assert result["status"] == success, result["message"]
            return result
        time.sleep(1)
    raise AssertionError(f"The {name} operation did not finish.")


def setup_workspace(call):
    import yaml
    home = Path.home()
    hermes = home / ".hermes"
    workspace = home / "hermes-work"
    current = yaml.safe_load((hermes / "config.yaml").read_text()) or {}
    current["model"] = {"provider": "lmstudio", "default": "fixture-model",
                        "base_url": "http://127.0.0.1:1234/v1"}
    current["terminal"] = {"backend": "local", "cwd": "."}
    (hermes / "config.yaml").write_text(yaml.safe_dump(current))
    workspace_plan = call("/api/workspace/plan", {"path": str(workspace)})
    call("/api/workspace/apply", {"id": workspace_plan["id"], "code": workspace_plan["code"]})
    return hermes, workspace


def qualify_agents(call):
    hermes, workspace = setup_workspace(call)
    home = hermes.parent
    agents = hermes / "profiles"
    cloud_template = agents / "cloud"
    cloud_template.mkdir(parents=True)
    (cloud_template / "config.yaml").write_text(
        'model:\n  provider: openai-codex\n  default: fixture-cloud\ngateway:\n  standalone: true\n')
    operation(call, "tooling", {})
    assert (hermes / "skills/agent-admin/spawn-agent/SKILL.md").is_file()
    print("PASS: installed reviewed default skill and verified the real lock")

    role = "Handle $(printf test) as plain text.\nEOF"
    with ThreadingHTTPServer(("127.0.0.1", 1234), LocalModel) as endpoint:
        fixture = threading.Thread(target=endpoint.serve_forever, daemon=True)
        fixture.start()
        try:
            operation(call, "create", {"mode": "docker", "name": "local-brief", "role": role})
            operation(call, "create", {"mode": "docker", "name": "local-docker", "role": role})
            state = home / ".local/state/hermes-config-manager"
            request = state / "requests" / (secrets.token_hex(16) + ".json")
            request.write_text(json.dumps({"mode": "docker", "name": "skill-test", "role": role}))
            run = subprocess.run([str(home / ".local/bin/hermes-agent-setup"), "--confirmed-request", request.name],
                                 capture_output=True, text=True, timeout=120)
            assert run.returncode == 0 and run.stdout.startswith("RESULT: skill-test"), run.stdout
            assert not request.exists(), "The skill request was not consumed."
        finally:
            endpoint.shutdown()
    shared_store = hermes / "auth.json"
    original = shared_store.read_bytes() if shared_store.exists() else None
    shared_store.write_text(json.dumps({"providers": {"openai-codex": {"token": "synthetic"}}}))
    try:
        try:
            call("/api/agents/create/plan", {"mode": "cloud", "name": "cloud-blocked", "role": role})
        except AssertionError as error:
            assert "shared logins" in str(error)
        else:
            raise AssertionError("A cloud profile plan exposed a shared login.")
        assert not (agents / "cloud-blocked").exists()
    finally:
        if original is None:
            shared_store.unlink()
        else:
            shared_store.write_bytes(original)
    operation(call, "create", {"mode": "cloud", "name": "cloud-test", "role": role}, success="login pending")
    for name in ("local-brief", "local-docker", "cloud-test", "skill-test"):
        assert (agents / name / "SOUL.md").read_text() == role + "\n"
        assert not (agents / name / "skills/agent-admin/spawn-agent").exists()
    print("PASS: local Docker, setup tool and detached cloud provisioning through the GUI")

    (agents / "cloud-test/.env").write_text("# Synthetic credential\nFIXTURE_KEY=temporary\n")
    operation(call, "credentials", {"name": "cloud-test", "keys": ["FIXTURE_KEY"]})
    assert (agents / "cloud-test/.env").read_text() == "# Synthetic credential\n"
    operation(call, "dispatch", {"names": ["local-brief", "local-docker"]})
    print("PASS: copied-key removal and real Hermes dispatch list read-back")
    operation(call, "modify", {"name": "local-brief", "mode": "docker", "role": "Updated role.", "rules": None})
    assert (agents / "local-brief/SOUL.md").read_text() == "Updated role.\n"
    operation(call, "delete", {"name": "skill-test", "workspace": False}, confirmed="skill-test")
    assert (workspace / "local-agents/skill-test").is_dir()
    assert not (agents / "skill-test").exists()
    print("PASS: profile editing and scoped vendor deletion preserve unrelated workspace data")


def qualify_profile_removal(call):
    hermes, workspace = setup_workspace(call)
    with ThreadingHTTPServer(("127.0.0.1", 1234), LocalModel) as endpoint:
        fixture = threading.Thread(target=endpoint.serve_forever, daemon=True)
        fixture.start()
        try:
            operation(call, "create", {"mode": "docker", "name": "remove-test", "role": "Disposable profile."})
        finally:
            endpoint.shutdown()
    plan = call("/api/agents/delete/plan", {"name": "remove-test", "workspace": False})
    assert plan["defaultGateway"], "A running default gateway is needed for this fixture."
    operation(call, "delete", {"name": "remove-test", "workspace": False}, confirmed="remove-test")
    assert not (hermes / "profiles/remove-test").exists()
    assert (workspace / "local-agents/remove-test").is_dir()
    service = subprocess.run(["systemctl", "--user", "is-active", "hermes-gateway.service"],
                             check=True, capture_output=True, text=True, timeout=10)
    assert service.stdout.strip() == "active"
    print("PASS: real profile deletion, retained workspace and restored default gateway")
