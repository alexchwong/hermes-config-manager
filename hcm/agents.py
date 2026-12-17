"""Plan and provision owner-confirmed Hermes profiles away from the live profile root."""
import argparse
import ctypes
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import re
import select
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

from hcm import confinement
from hcm.discovery import NoRedirect, query
from hcm.privilege import write_record
from hcm.services import ENGINE, HOST_TOOLS, trusted_hermes
from hcm.vendor import run_bounded
from hcm.workspace import Workspace, private_directory

RESERVED = {"default", "hermes", "help", "system"}
CLOUD_DISABLED = ["browser", "computer_use", "cronjob", "kanban", "moa", "vision"]
CREATE_PROFILE = """from pathlib import Path
import os
import sys
from hermes_constants import get_default_hermes_root
from hermes_cli.profiles import create_profile

root = Path(os.environ["HERMES_HOME"])
if get_default_hermes_root().resolve() != root:
    raise SystemExit("The installed Hermes runtime selected another profile root.")
name = sys.argv[1]
target = create_profile(name, no_alias=True, no_skills=True, seed_model=False)
if target != root / "profiles" / name:
    raise SystemExit("The installed Hermes runtime returned an unexpected profile path.")
"""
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
            if ws.preview(target)["actions"]:
                raise ValueError("Repair the configured workspace before creating a profile.")
            return Path(target)
    raise ValueError("Configure a workspace in the app before creating a profile.")


def model_template(home, mode):
    root = home / ".hermes"
    config_path = root / "profiles/cloud/config.yaml" if mode == "cloud" else root / "config.yaml"
    config = confinement.load_config(config_path)
    model = config.get("model")
    provider = "openai-codex" if mode == "cloud" else "lmstudio"
    if not isinstance(model, dict) or model.get("provider") != provider:
        raise ValueError(f"Configure a {provider} model template in Hermes before creating this profile.")
    model_name = model.get("default")
    if not isinstance(model_name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}", model_name):
        raise ValueError("The selected template does not identify a supported model.")
    output = {"provider": provider, "default": model_name}
    if mode != "cloud":
        if model.get("base_url") != "http://127.0.0.1:1234/v1":
            raise ValueError("The local model template must point to the loopback inference source.")
        output["base_url"] = model["base_url"]
    context = model.get("context_length")
    if type(context) is int and context > 0:
        output["context_length"] = context
    return output


def cloud_credential_sources(home):
    names = set()
    try:
        store = json.loads(confinement.private_text(home / ".hermes/auth.json", 1048576))
    except FileNotFoundError:
        store = {}
    for key in ("providers", "credential_pool"):
        entries = store.get(key, {})
        if not isinstance(entries, dict):
            raise ValueError("The shared Hermes login store could not be qualified.")
        for provider, value in entries.items():
            if value:
                names.add(provider if re.fullmatch(r"[a-z0-9_-]{1,50}", provider) else "unrecognized provider")
    override = os.environ.get("CODEX_HOME")
    external = Path(override).expanduser() if override else home / ".codex"
    if not external.is_absolute() or os.path.lexists(external / "auth.json") or os.path.lexists(home / ".codex/auth.json"):
        names.add("Codex CLI login store")
    return sorted(names)


def profile_plan(home, state, data):
    name, mode, role = (data.get(key) for key in ("name", "mode", "role"))
    if not confinement.valid_name(name) or name in RESERVED:
        raise ValueError("Choose a lowercase profile name with at most one dash and up to 32 characters.")
    if mode not in ("host", "docker", "cloud") or not isinstance(role, str) or len(role) > 1024 or "\x00" in role:
        raise ValueError("Select an execution mode and provide a short role.")
    if len([sentence for sentence in re.split(r"(?<=[.!?])\s+", role.strip()) if sentence]) > 2:
        raise ValueError("Describe the requested role in at most two sentences.")
    confinement.verify_global_policy(home)
    workspace = select_workspace(home, state)
    group = workspace / ("cloud-agents" if mode == "cloud" else "local-agents")
    profile_root = home / ".hermes/profiles"
    if profile_root.resolve() != profile_root or not profile_root.parent.is_dir():
        raise ValueError("The standard profile root is unavailable or uses a symlink.")
    paths = (profile_root / name, group / name, home / ".local/bin" / name, state / f"agent-{name}.json")
    if any(os.path.lexists(path) for path in paths) or shutil.which(name):
        raise ValueError("This profile name collides with an existing asset or command.")
    trusted_hermes(home)
    checkout, interpreter = vendor_python(home)
    template = model_template(home, mode)
    expected = confinement.settings(name, mode, workspace)
    image = None
    if mode != "host":
        image = query([*ENGINE, "image", "inspect", "--format", "{{.Id}}", confinement.IMAGE])
        if not image or not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
            raise ValueError("Verify the local Docker engine and pull the Hermes sandbox image first.")
    if mode == "cloud":
        shared = cloud_credential_sources(home)
        if shared:
            raise ValueError("Cloud profile creation would have access to shared logins: " + ", ".join(shared))
    try:
        docker_group = grp.getgrnam("docker").gr_gid in (*os.getgroups(), os.getgid())
    except KeyError:
        docker_group = False
    exposure = {
        "host": "Host access follows the Linux account. Workspace rules are instructions only."
                + (" Active Docker-group membership grants root-equivalent access." if docker_group else ""),
        "docker": "Write to its own folder and read the shared workspace through a dedicated Docker container.",
        "cloud": "Write to its own folder and read the shared cloud folders. Cloud login and first contact are yours.",
    }[mode]
    return {
        "name": name, "mode": mode, "role": role, "workspace": str(workspace),
        "input": str(group / name / "input"), "output": str(group / name / "output"),
        "folder": str(group / name), "profile": str(profile_root / name), "model": template,
        "terminal": expected, "imageId": image, "exposure": exposure,
        "disabled": CLOUD_DISABLED if mode == "cloud" else [],
        "checkout": str(checkout),
        "argv": ["/usr/bin/setpriv", "--no-new-privs", str(interpreter), "-c", CREATE_PROFILE, name],
    }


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
        raise ValueError("The installed Hermes runtime could not be located for the confinement check.")
    return checkout, interpreter


def verify_staging_root(home, stage):
    checkout, interpreter = vendor_python(home)
    check = subprocess.run(
        [str(interpreter), "-c", "from hermes_constants import get_default_hermes_root;"
         " print(get_default_hermes_root().resolve())"],
        cwd=checkout, env=vendor_environment(home, stage), capture_output=True, text=True, timeout=15,
    )
    if check.returncode or check.stdout.strip() != str(stage):
        raise ValueError("Hermes did not resolve the private staging root. Nothing was published.")


def check_docker_probe(home, stage, plan):
    checkout, interpreter = vendor_python(home)
    profile = stage / "profiles" / plan["name"]
    confinement.verify_bind_sources(plan["terminal"])
    args = ["/usr/bin/setpriv", "--no-new-privs", str(interpreter), "-c",
            CONTROLLED_DOCKER, json.dumps(plan["terminal"])]
    with subprocess.Popen(args, cwd=checkout, env=vendor_environment(home, profile),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True) as probe:
        try:
            if not select.select([probe.stdout], [], [], 90)[0] or probe.stdout.readline().strip() != "HCM_READY":
                raise ValueError("The controlled Hermes container did not become ready.")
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
            raise ValueError("The controlled Hermes container did not stop cleanly.")


def verify_local_generation(model):
    body = json.dumps({"model": model["default"], "max_tokens": 10,
                       "messages": [{"role": "user", "content": "Reply with exactly OK"}]}).encode()
    request = urllib.request.Request(
        "http://127.0.0.1:1234/v1/chat/completions", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=35) as response:
            reply = json.loads(response.read(65537))["choices"][0]["message"]["content"]
    except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TypeError):
        raise ValueError("The loopback model could not complete the local generation check.") from None
    if reply != "OK":
        raise ValueError("The loopback model did not reply with exactly OK.")


def provision(home, state, approved):
    with (state / "agent-provision.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another profile creation is in progress.") from None
        if profile_plan(home, state, approved) != approved:
            raise ValueError("The profile prerequisites changed. Review a new plan.")
        name, mode = approved["name"], approved["mode"]
        if mode != "cloud":
            verify_local_generation(approved["model"])
        record = state / f"agent-{name}.json"
        entry = {"name": name, "mode": mode, "status": "pending", "workspace": approved["workspace"],
                 "imageId": approved["imageId"]}
        write_record(record, entry)
        stage = Path(tempfile.mkdtemp(prefix=".hcm-profile-", dir=home))
        try:
            if stage.stat().st_dev != (home / ".hermes").stat().st_dev:
                raise ValueError("Private staging and the profile root must be on the same filesystem.")
            verify_staging_root(home, stage)
            workspace = Path(approved["folder"])
            workspace.mkdir(mode=0o700)
            for leaf in ("input", "output"):
                (workspace / leaf).mkdir(mode=0o700)
            (workspace / "AGENTS.md").write_text(
                f"# Workspace rules\n\n{approved['exposure']} Put new work in this agent's own folder.\n")
            try:
                status, _ = run_bounded(approved["argv"], home=Path(approved["checkout"]),
                                        env=vendor_environment(home, stage), timeout=30)
            except subprocess.TimeoutExpired:
                raise ValueError("The private Hermes profile creation exceeded its time limit.") from None
            if status:
                raise ValueError("Hermes refused the private profile staging request.")
            staged = stage / "profiles" / name
            if staged.resolve() != staged or not staged.is_dir():
                raise ValueError("The profile was not staged in the private Hermes root.")
            config = {"terminal": approved["terminal"], "model": approved["model"]}
            if mode == "cloud":
                config.update(gateway={"standalone": True}, agent={"disabled_toolsets": CLOUD_DISABLED})
            write_record(staged / "config.yaml", config)
            (staged / "SOUL.md").write_text(approved["role"] + "\n")
            try:
                environment = confinement.private_text(staged / ".env", 262144)
            except FileNotFoundError:
                environment = ""
            if re.search(r"(?m)^\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*\s*=\s*[^\s#]", environment):
                raise ValueError("The staged profile inherited nonempty environment settings.")
            if os.path.lexists(staged / "auth.json"):
                raise ValueError("The staged profile unexpectedly has a login file.")
            confinement.check_declared(config, environment, approved["terminal"])
            if mode != "host":
                check_docker_probe(home, stage, approved)
            if mode == "cloud" and cloud_credential_sources(home):
                raise ValueError("The shared credential state changed before publishing the profile.")
            target = Path(approved["profile"])
            target.parent.mkdir(mode=0o700, exist_ok=True)
            if target.parent.resolve() != target.parent:
                raise ValueError("The standard parent changed before publishing the profile.")
            publish(staged, target)
            entry["status"] = "login pending" if mode == "cloud" else "verified"
            write_record(record, entry)
            return entry
        finally:
            shutil.rmtree(stage)


def run(home, state, plan, record):
    result = {"status": "failed", "message": "Profile creation stopped. Inspect incomplete operations before retrying."}
    try:
        entry = provision(home, state, plan)
        if entry["status"] == "login pending":
            message = f"Profile {entry['name']} is created, login pending. Sign in through Hermes Desktop or run hermes -p {entry['name']} auth add openai-codex."
        else:
            message = f"Profile {entry['name']} was created. The local generation check returned exactly OK."
        result.update(status=entry["status"], message=message)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        if type(error) is ValueError:
            result["message"] = str(error)
    finally:
        write_record(record, result)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--confirmed-request", required=True)
    args = parser.parse_args()
    home = Path.home().resolve()
    state = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state") / "hermes-config-manager"
    try:
        private_directory(state)
        if not re.fullmatch(r"[a-f0-9]{32}\.json", args.confirmed_request):
            raise ValueError("Invalid confirmed request filename.")
        requests = state / "requests"
        private_directory(requests)
        request = requests / args.confirmed_request
        with (state / "skill-request.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            payload = json.loads(confinement.private_text(request, 8192))
            if not isinstance(payload, dict) or set(payload) != {"name", "mode", "role"}:
                raise ValueError("The request must contain a name, mode and role.")
            request.unlink()
        plan = profile_plan(home, state, payload)
        result = provision(home, state, plan)
        print(f"RESULT: {result['name']} is {result['status']}. {plan['exposure']}")
        if plan["mode"] == "cloud":
            print(f"NEXT: Sign in through Hermes Desktop or run hermes -p {result['name']} auth add openai-codex.")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        detail = str(error) if type(error) is ValueError else "Provisioning stopped. Check the app for incomplete changes."
        print(f"ERROR: {detail}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
