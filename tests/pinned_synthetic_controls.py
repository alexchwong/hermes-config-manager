"""Synthetic runtime checks. Run inside an isolated, unprivileged, no-network image only."""
import datetime
import json
import os
import re
from pathlib import Path
import secrets
import subprocess
import sys
import time

rejected = ValueError

sys.path.insert(0, "/opt/hermes")
os.environ.update(HOME="/tmp", HERMES_HOME="/tmp/probe")
home = Path(os.environ["HERMES_HOME"])
assert home == Path("/tmp/probe") and os.getuid() == 10000 and not home.exists()
home.mkdir(mode=0o700)
launcher = "/opt/hermes/.venv/bin/hermes"
initial = {"model": {"provider": "ollama", "default": "local-test", "base_url": "http://127.0.0.1:11434/v1"}}
config = home / "config.yaml"
config.write_text(json.dumps(initial))


def auth():
    from agent.credential_pool import load_pool
    from ruamel.yaml import YAML

    command = [launcher, "auth", "add", "openrouter", "--type", "api-key", "--label", "synthetic"]

    def unchanged():
        assert YAML(typ="safe").load(config.read_text())["model"] == initial["model"]

    subprocess.run(command, input=b"", capture_output=True, timeout=25)
    unchanged()
    assert not load_pool("openrouter").entries()
    print("PASS cancelled key entry preserved default", flush=True)
    token = secrets.token_urlsafe(32)
    added = subprocess.run(command + ["--api-key", token], input=b"", capture_output=True, timeout=25)
    assert added.returncode == 0, "Credential add failed"
    unchanged()
    assert any(entry.label == "synthetic" for entry in load_pool("openrouter").entries())
    selected, = [entry for entry in load_pool("openrouter").entries() if entry.label == "synthetic"]
    assert selected.access_token == token, "The pinned verifier cannot read the newly labelled synthetic key"
    for count in (1, 2):
        pool = load_pool("openrouter")
        pool.select()
        data = json.loads((home / "auth.json").read_bytes())
        entry, = data["credential_pool"]["openrouter"]
        assert entry["request_count"] == count
    print("PASS synthetic add kept the effective selection on disk. No live authentication.", flush=True)


def scheduler():
    from cron.jobs import create_job, JOBS_FILE
    from cron.scheduler import tick

    assert JOBS_FILE == home / "cron/jobs.json"
    scripts = home / "scripts"
    scripts.mkdir(exist_ok=True)
    marker = home / "marker"
    (scripts / "control.py").write_text("from pathlib import Path\nPath('/tmp/probe/marker').touch()\n")
    due = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=3)
    create_job(prompt="", schedule=due.isoformat(), script="control.py", no_agent=True, deliver="local")
    before = JOBS_FILE.read_bytes()
    time.sleep(4)
    tick(verbose=False, sync=True, headless=True)
    assert marker.is_file(), "No positive control"
    print("PASS scheduled marker produced", flush=True)
    marker.unlink()
    held = Path("/tmp/inert/cloud/default/cron/jobs.json")
    held.parent.mkdir(parents=True, mode=0o700)
    held.write_bytes(before)
    JOBS_FILE.unlink()
    tick(verbose=False, sync=True, headless=True)
    assert not marker.exists() and held.read_bytes() == before
    print("PASS held schedule outside home remained inert", flush=True)
    JOBS_FILE.write_bytes(paused_schedules(before))
    from hermes_cli.web_routers.cron import _list_cron_jobs_sync
    for _ in range(2):
        tick(verbose=False, sync=True, headless=True)
        restored, = _list_cron_jobs_sync("default")
        assert not marker.exists() and not restored["enabled"]
        assert restored["state"] == "paused" and not restored.get("last_run_at")
    print("PASS imported job is paused in Desktop after two scheduler ticks", flush=True)


auth()
scheduler()
