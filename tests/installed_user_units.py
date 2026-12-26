"""Retire actual HCM user automation in the disposable upgrade account."""
import json
import os
from pathlib import Path
import subprocess

from hcm import maintenance, models


def main():
    os.umask(0o022)
    home = Path.home()
    assert os.getuid() and home == Path("/home/hcm-browser-owner")
    state = home / ".local/state/hermes-config-manager"
    folder = home / ".config/systemd/user"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)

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
    systemd("daemon-reload")
    refused()
    assert service.read_text() == foreign
    for name, raw in models.unit_files(state).items():
        (folder / name).write_text(raw)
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
    before = review()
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
