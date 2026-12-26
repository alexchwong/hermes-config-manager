"""Retire actual HCM user automation in the disposable upgrade account."""
import hashlib
import json
import os
from pathlib import Path
import subprocess

from hcm import maintenance, models, provider_startup
from hcm.managed_service import server_key


def private_folder(folder):
    """Only for the disposable account. mkdir(exist_ok=True) retains an earlier umask."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    assert folder.resolve(strict=True) == folder and folder.stat().st_uid == os.getuid()
    folder.chmod(0o700)


def provider_units(home, systemd):
    """Exercise the installed user manager without running a real vendor."""
    folder = home / "provider-fixtures"
    folder.mkdir(mode=0o700)
    for source, name, port, options in (
            ("ollama", "ollama", 11434, ["serve"]),
            ("llama.cpp", "llama-server", 8080, ["-m", str(folder / "sample model.gguf")]),
            ("llama.cpp", "llama-server", 8081, ["--offline", "--models-dir", str(folder), "--port", "8081"])):
        executable = folder / name
        marker = folder / str(port)
        executable.write_text(f"#!/usr/bin/python3\nfrom pathlib import Path\nPath({str(marker)!r}).touch()\n")
        executable.chmod(0o700)
        digest = hashlib.sha256(executable.read_bytes()).hexdigest()
        key = server_key(os.getuid(), port, digest, source)
        target = provider_startup.user_target(home, key, source, port, digest, [str(executable), *options], {})
        target.install()
        systemd("daemon-reload")
        initial = target.observed()
        assert initial["state"] == "off"
        enabled = target.apply(True, initial)
        assert not marker.exists() and enabled["state"] == "on"
        # The installed manager must resolve this dependency through the link.
        assert "default.target" in subprocess.check_output(
            ["systemctl", "--user", "show", "--value", "-p", "WantedBy", target.unit.name], text=True).split()
        override = target.unit.parent / (target.unit.name + ".d") / "override.conf"
        override.parent.mkdir()
        override.write_text("[Service]\nEnvironment=LLAMA_ARG_PORT=8101\n")
        systemd("daemon-reload")
        try:
            target.apply(False, enabled)
        except ValueError:
            pass
        else:
            raise AssertionError("Startup accepted an effective override")
        assert target.link.is_symlink()
        override.unlink()
        override.parent.rmdir()
        systemd("daemon-reload")
        disabled = target.apply(False, target.observed())
        assert disabled["state"] == "off" and not marker.exists()
        target.unit.unlink()
        systemd("daemon-reload")
    print("PASS user provider links enabled and reversed, overrides refused, no provider started")


def main():
    os.umask(0o022)
    home = Path.home()
    assert os.getuid() and home == Path("/home/hcm-browser-owner")
    state = home / ".local/state/hermes-config-manager"
    folder = home / ".config/systemd/user"
    private_folder(folder)
    for target in ("default", "timers"):
        private_folder(folder / (target + ".target.wants"))

    def systemd(*args):
        subprocess.run(["systemctl", "--user", *args], check=True, timeout=30)

    def review():
        return maintenance.preview(home, state, {"action": "retire-model-units"})

    def refused():
        try:
            review()
        except ValueError:
            return
        raise AssertionError("Unexpected startup file accepted")

    sentinel = state / "unreviewed-hook"
    foreign = f"[Service]\nType=oneshot\nExecStart=/usr/bin/true\nExecStop=/usr/bin/touch {sentinel}\n"
    independent = folder / "independent-model.service"
    independent.write_text(foreign)
    service = folder / models.SERVICE
    assert not service.exists()
    service.write_text(foreign)
    service.chmod(0o600)
    systemd("daemon-reload")
    refused()
    assert service.read_text() == foreign
    for name, raw in models.unit_files(state).items():
        path = folder / name
        path.write_text(raw)
        path.chmod(0o600)
        assert path.lstat().st_nlink == 1 and path.lstat().st_uid == os.getuid()
    override = folder / (models.SERVICE + ".d") / "override.conf"
    override.parent.mkdir()
    override.write_text(f"[Service]\nExecStop=/usr/bin/touch {sentinel}\n")
    systemd("daemon-reload")
    refused()
    override.unlink()
    systemd("daemon-reload")
    # Enable the oneshot without starting it. Only the real timer needs to run.
    systemd("enable", models.SERVICE, models.TIMER)
    systemd("start", models.TIMER)
    try:
        before = review()
    except ValueError:
        for name in (models.SERVICE, models.WATCHDOG, models.TIMER):
            systemd("show", "--all", "--property=LoadState,ActiveState,UnitFileState,MainPID,ControlPID,NeedDaemonReload", name)
        raise
    assert before["units"][models.TIMER]["active"] == "active"
    assert all(before["units"][key]["link"] for key in (models.SERVICE, models.TIMER))
    record = state / "retire-automation.json"
    maintenance.run(home, state, before, record)
    result = json.loads(record.read_text())
    assert result["status"] == "verified", result["message"]
    after = review()
    for name, row in after["units"].items():
        assert row["active"] == "inactive" and row["link"] is None
        assert row["digest"] == before["units"][name]["digest"]
    assert not sentinel.exists() and independent.read_text() == foreign
    provider_units(home, systemd)
    print("PASS real user timer and startup disabled, foreign units and stop overrides refused")


if __name__ == "__main__":
    main()
