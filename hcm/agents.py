"""Shared vendor runtime helpers and reviewed legacy sandbox checks."""
import ctypes
import json
import os
import re
from pathlib import Path
import select
import subprocess
import sys

from hcm import confinement
from hcm.discovery import query
from hcm.services import ENGINE, HOST_TOOLS
from hcm.workspace import Workspace

CONTROLLED_DOCKER = """
import json, time
from terminal_backends.docker import DockerEnvironment
expected = json.loads(__import__('sys').argv[1])
environment = DockerEnvironment(
    image=expected['docker_image'], cwd=expected['cwd'],
    task_id='hcm-confinement-probe', persistent_filesystem=False,
    volumes=expected['docker_volumes'], run_as_host_user=True,
    persist_across_processes=False,
)
try:
    print('HCM_READY', flush=True)
    __import__('sys').stdin.readline()
finally:
    environment.cleanup()
    if not environment.wait_for_cleanup():
        raise SystemExit(1)
"""


def select_workspace(home, state):
    ws = Workspace(home, state)
    candidates = sorted(state.glob("workspace-*.json"),
                        key=lambda path: (path.lstat().st_mtime_ns, path.name), reverse=True)
    for candidate in candidates:
        try:
            record = json.loads(confinement.private_text(candidate, 8192))
        except (OSError, ValueError):
            continue
        if isinstance(record, dict) and record.get("status") == "verified":
            target = record.get("path")
            if target != str(home / "hermes-work"):
                raise ValueError("Configure ~/hermes-work first. Existing data stays in its original location.")
            if ws.preview(target)["actions"]:
                raise ValueError("Repair the configured workspace before creating a profile. Check that the recorded folder exists and belongs to your account.")
            return Path(target)
    raise ValueError("Configure a workspace in the app before creating a profile.")


def cloud_credential_sources(home):
    names = set()
    try:
        store = json.loads(confinement.private_text(home / ".hermes/auth.json", 1048576))
    except FileNotFoundError:
        store = {}
    for key in ("providers", "credential_pool"):
        entries = store.get(key, {})
        if not isinstance(entries, dict):
            raise ValueError("The shared Hermes login store could not be qualified. Check ownership of the original login files. Do not copy credentials into the new profile.")
        for provider, value in entries.items():
            if value:
                names.add(provider if re.fullmatch(r"[a-z0-9_-]{1,50}", provider) else "unrecognized provider")
    override = os.environ.get("CODEX_HOME")
    external = Path(override).expanduser() if override else home / ".codex"
    if not external.is_absolute() or os.path.lexists(external / "auth.json") or os.path.lexists(home / ".codex/auth.json"):
        names.add("Codex CLI login store")
    return sorted(names)


def sandbox_image_id(name):
    image = query([*ENGINE, "image", "inspect", "--format", "{{.Id}}", name])
    if not image or not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise ValueError("Verify the local Docker engine and pull the Hermes sandbox image first.")
    return image


def vendor_environment(home, hermes_home):
    return {"HOME": str(home), "USER": home.owner(), "LOGNAME": home.owner(),
            "HERMES_HOME": str(hermes_home), "PATH": HOST_TOOLS, "LC_ALL": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1"}


def publish(source, target):
    libc = ctypes.CDLL(None, use_errno=True)
    rename = libc.renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    # Linux RENAME_NOREPLACE preserves even an empty destination created after preview.
    if rename(-100, os.fsencode(source), -100, os.fsencode(target), 1) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def vendor_python(home):
    checkout = home / ".hermes/hermes-agent"
    runtime = subprocess.run(
        [sys.executable, "-c", "from pm.environments import project_python; from pathlib import Path;"
        "print(project_python(Path.cwd()))"], cwd=checkout, env=vendor_environment(home, home / ".hermes"),
        capture_output=True, text=True, timeout=15,
    )
    interpreter = Path(runtime.stdout.strip())
    if runtime.returncode or not interpreter.is_absolute() or not interpreter.is_file():
        raise ValueError("The installed Hermes runtime could not be located for the confinement check. Rescan the Hermes installation and check the launcher location.")
    return checkout, interpreter


def check_docker_probe(home, stage, plan):
    checkout, interpreter = vendor_python(home)
    profile = stage if plan["name"] == "default" else stage / "profiles" / plan["name"]
    confinement.verify_bind_sources(plan["terminal"])
    args = ["/usr/bin/setpriv", "--no-new-privs", str(interpreter), "-c",
            CONTROLLED_DOCKER, json.dumps(plan["terminal"])]
    with subprocess.Popen(args, cwd=checkout, env=vendor_environment(home, profile),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True) as probe:
        try:
            if not select.select([probe.stdout], [], [], 90)[0] or probe.stdout.readline().strip() != "HCM_READY":
                raise ValueError("The controlled Hermes container did not become ready. Check Docker status, the sandbox image and available memory before repeating the test.")
            outcome, reason = confinement.check_profile(
                home, profile, plan["name"], plan["mode"], Path(plan["workspace"]),
                expected_image=plan.get("imageId"), image=plan["terminal"]["docker_image"])
            if outcome != "PASS":
                raise ValueError(reason)
        finally:
            try:
                probe.communicate("\n", timeout=15)
            except subprocess.TimeoutExpired:
                probe.kill()
                probe.communicate()
        if probe.returncode:
            raise ValueError("The controlled Hermes container did not stop cleanly. Review the profile’s container in maintenance before running another test.")
