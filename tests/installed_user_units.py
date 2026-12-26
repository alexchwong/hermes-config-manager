"""Retire actual HCM user automation in the disposable upgrade account."""
import json
import os
from pathlib import Path
import subprocess

from hcm import maintenance, models


def private_folder(folder):
    """Only for the disposable account. mkdir(exist_ok=True) retains an earlier umask."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    assert folder.resolve(strict=True) == folder and folder.stat().st_uid == os.getuid()
    folder.chmod(0o700)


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
    print("PASS real user timer and startup disabled, foreign units and stop overrides refused")


if __name__ == "__main__":
    main()
