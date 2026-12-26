"""Only on the disposable files host. Never install or run a vendor."""
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import time

from hcm import managed_service as service
from installed_boundary import proof_until, terminal
from installed_model_route import command

ROOT = Path("/var/tmp/hcm-installed-browser")


def login_event(run, manager, full_restart):
    # The Ubuntu runner blocks on unrelated GPG and D-Bus sockets during a full
    # manager restart. Re-enter its real login target with those sockets intact.
    if full_restart:
        systemctl("restart", manager)
    else:
        subprocess.run([*run, "systemctl", "--user", "restart", "default.target"], check=True, timeout=30)


def user_event(owner, full_restart):
    """Exercise the disposable owner's login target. Only its default target can start the fixtures."""
    home = Path(owner.pw_dir)
    run = ["runuser", "-u", owner.pw_name, "--", "env", "XDG_RUNTIME_DIR=/run/user/" + str(owner.pw_uid),
           "PYTHONPATH=" + str(ROOT / "candidate")]
    executable = home / "llama-server"
    assert not os.path.lexists(executable)
    subprocess.run(["cc", "-pthread", "-Wall", "-Werror", "tests/llama_fixture.c", "-o", executable], check=True)
    executable.chmod(0o755)
    manager = f"user@{owner.pw_uid}.service"
    systemctl("start", manager)
    for step in ("install", "verify", "off"):
        if step != "install":
            login_event(run, manager, full_restart)
        proof_until(lambda: subprocess.run([*run, "systemctl", "--user", "is-active", "--quiet", "default.target"],
                                           timeout=3).returncode == 0, "No active user manager")
        subprocess.run([*run, "python3", "-c", """
from pathlib import Path
import hashlib, os, subprocess, sys, time
from hcm import managed_service as service, provider_startup as startup
home = Path.home()
executable = home / "llama-server"
directory = home / ".config/systemd/user"
directory.mkdir(mode=0o700, parents=True, exist_ok=True)
def ctl(*args):
    return subprocess.check_output(["/usr/bin/systemctl", "--user", *args], text=True, timeout=15).strip()
for port, options in [(19315, ["-m", str(home / "one.gguf")]), (19316, ["--offline", "--models-dir", str(home)])]:
    command = [str(executable), "--port", str(port), *options]
    digest = hashlib.sha256(executable.read_bytes()).hexdigest()
    key = service.server_key(os.getuid(), port, digest, "llama.cpp")
    target = startup.user_target(home, key, "llama.cpp", port, digest, command, {})
    if sys.argv[1] == "install":
        target.install()
        ctl("daemon-reload")
        on = target.apply(True, target.observed())
        assert on["pid"] == 0
    elif sys.argv[1] == "verify":
        for _ in range(60):
            row = service.server_candidates(os.getuid(), linux_only=True).get(key)
            if row:
                break
            time.sleep(.2)
        assert row and startup.live_user_target(home, key, row) == target
        assert row["pid"] == target.observed()["pid"]
        off = target.apply(False, target.observed())
        assert off["pid"] == row["pid"] and not target.link.is_symlink()
        if sys.argv[2] == "target":
            # Simulate logout only after proving that Off did not stop this server.
            ctl("stop", target.unit.name)
            assert target.observed()["pid"] == 0
    else:
        assert target.observed()["pid"] == 0
        assert key not in service.server_candidates(os.getuid(), linux_only=True)
        target.unit.unlink()
        ctl("daemon-reload")
        print("PASS user manager", target.mode, "one listener at login, zero after reversal")
""", step, "manager" if full_restart else "target"], check=True, timeout=90)


def systemctl(*args):
    return subprocess.check_output(["/usr/bin/systemctl", *args], timeout=45, text=True).strip()


def review(owner, name, enabled):
    row = service.system_startup(owner.pw_uid, name)[0]
    assert row["enabled"] is not enabled
    return command(owner, "system-startup", row["reference"], "--assignments", json.dumps({name: enabled}),
                   "--review-until", str(int(time.monotonic()) + 120))


def toggle(owner, name, enabled):
    link, before = service.system_provider_state(name)
    args = review(owner, name, enabled)
    status, output = terminal(args, [], seconds=60)
    assert not status, output[-450:]
    assert systemctl("show", "--value", "-p", "UnitFileState", name) == ("enabled" if enabled else "disabled")
    assert link.is_symlink() == enabled
    assert service.system_provider_state(name)[1]["pid"] == before["pid"]
    assert terminal(args, [], seconds=60)[0], "Duplicate startup review accepted"


def install(owner, name):
    source = service.SYSTEM_PROVIDERS[name]
    executable = Path("/usr/bin") / name.removesuffix(".service")
    unit = service.UNIT_PATH.parent / name
    assert not os.path.lexists(executable) and not os.path.lexists(unit)
    subprocess.run(["cc", "-pthread", "-Wall", "-Werror", "tests/llama_fixture.c", "-o", executable], check=True)
    executable.chmod(0o755)
    if source == "ollama":
        assert not Path("/usr/share/ollama").exists()
        subprocess.run(["useradd", "--system", "--user-group", "--create-home", "--home-dir", "/usr/share/ollama",
                        "--shell", "/bin/false", "ollama"], check=True)
        text = ("[Unit]\nDescription=Ollama Service\nAfter=network-online.target\n[Service]\n"
                f"ExecStart={executable} serve\nUser=ollama\nGroup=ollama\nRestart=always\nRestartSec=3\n"
                'Environment="PATH=/usr/local/bin:/usr/bin:/bin"\n[Install]\nWantedBy=default.target\n')
    else:
        models = ROOT / "synthetic-models"
        models.mkdir(mode=0o755)
        models.chmod(0o755)
        (models / "cold.gguf").touch(mode=0o644)
        text = (f"[Unit]\nDescription=llama.cpp\n[Service]\nUser={owner.pw_name}\n"
                f"ExecStart={executable} --port 19314 --offline --models-dir {models}\n"
                "[Install]\nWantedBy=multi-user.target\n")
    unit.write_text(text)
    unit.chmod(0o644)
    systemctl("daemon-reload")
    systemctl("start", name)
    proof_until(lambda: service.system_startup(owner.pw_uid, name)[0]["running"], "No verified " + name)
    toggle(owner, name, True)
    override = unit.parent / (unit.name + ".d")
    override.mkdir()
    path = override / "override.conf"
    path.write_text("[Service]\nEnvironment=UNREVIEWED=1\n")
    systemctl("daemon-reload")
    try:
        review(owner, name, False)
    except ValueError:
        pass
    else:
        raise AssertionError("Unreviewed override allowed")
    path.unlink()
    override.rmdir()
    systemctl("daemon-reload")
    systemctl("stop", name)
    assert service.system_startup(owner.pw_uid, name)[0]["enabled"]
    print("PASS", name, "enabled without immediate restart and drift refused", flush=True)


def same_role(owner):
    """Exercise cold access after replacing both approved processes, without reapproval."""
    from installed_model_route import activate_role, installed_assign
    from hcm import managed_guard, managed_runtime

    names = list(service.SYSTEM_PROVIDERS)
    keys = [service.system_startup(owner.pw_uid, name)[0]["server"] for name in names]
    for attempt in range(3):
        systemctl("start", *names)
        proof_until(lambda: set(keys) <= service.server_candidates(owner.pw_uid, linux_only=True).keys(),
                    "Missing serving identity after system manager start")
        if attempt < 2:
            installed_assign(owner, dict.fromkeys(keys, "local"))
            systemctl("stop", *names)
    identity = managed_guard.private_record(service.STATE / "boundary.json")["roles"]["local"]
    activate_role(owner, "local")
    managed_runtime.run_engine("exec", identity, "/opt/hermes/.venv/bin/python", "-I", "-c", """
from http.client import HTTPConnection
import json
for port in (11434, 19314):
    client = HTTPConnection("127.0.0.1", port, timeout=15)
    client.request("POST", "/v1/embeddings", json.dumps({"model": "same:7b", "input": "fixture"}),
                   {"Content-Type": "application/json"})
    response = client.getresponse()
    assert response.status == 200 and json.load(response)["data"][0]["embedding"] == [0.5], response.status
    client.close()
""", timeout=40)
    activate_role(owner, "local", endpoint="stop")
    installed_assign(owner, dict.fromkeys(keys, "neither"))
    for name in names:
        output = subprocess.check_output(["journalctl", "-b", "-u", name, "-o", "cat", "--no-pager"], text=True)
        assert output.splitlines().count("delivered") == 1
        assert service.system_startup(owner.pw_uid, name)[0]["enabled"]
    systemctl("stop", *names)
    print("PASS unchanged system providers reconnected, one delivery each and independent startup", flush=True)


def finish(owner, name, reboot):
    row = service.system_startup(owner.pw_uid, name)[0]
    assert row["enabled"] and row["running"] == reboot, name
    if reboot:
        proof_until(lambda: row["server"] in service.server_candidates(owner.pw_uid, linux_only=True),
                    "Startup listener missing after WSL reboot")
        systemctl("stop", name)
    toggle(owner, name, False)
    assert not service.system_provider_state(name)[1]["pid"]
    print("PASS", name, "offline reversal", "after distribution restart" if reboot else "after stop", flush=True)


if __name__ == "__main__":
    if (os.geteuid() or len(sys.argv) != 3 or sys.argv[1] != "--disposable"
            or sys.argv[2] not in ("prepare", "reboot", "local") or not (ROOT / "candidate.zip").is_file()):
        raise SystemExit("Run only in the installed files test on a disposable runner.")
    owner = pwd.getpwnam("hcm-browser-owner")
    assert service.owner_configuration()["owner"] == owner.pw_uid
    route = service.MODEL_ROUTE
    before = route.read_bytes() if route.exists() else None
    if sys.argv[2] != "reboot":
        from installed_model_route import role_status
        for role in ("cloud", "local"):
            row = role_status(owner, role)
            assert "default" in row["assigned"]
            assert service.guidance_status(role)["guidance"] == row["guidance"]
            if row["guidance"] == "installed":
                assert row["instructions"] == service.guidance_bytes(role).decode().split('"')[1]
            else:
                assert "instructions" not in row
            if role == "cloud":
                assert set(row["imports"]) == set(row["profiles"])
            elif row.get("copyState") == "verified":
                assert all(service.managed_runtime.PROFILE_NAME.fullmatch(name) for name in row["published"])
        print("PASS protected guidance, assignments and independent folder evidence", flush=True)
        user_event(owner, full_restart=sys.argv[2] == "prepare")
        for name in service.SYSTEM_PROVIDERS:
            install(owner, name)
        assert (route.read_bytes() if route.exists() else None) == before
        same_role(owner)
        before = route.read_bytes()
    if sys.argv[2] != "prepare":
        for name in service.SYSTEM_PROVIDERS:
            finish(owner, name, sys.argv[2] == "reboot")
    assert (route.read_bytes() if route.exists() else None) == before
