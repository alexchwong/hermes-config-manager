"""Install the reviewed default-profile tooling and verify the vendor skill guard."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile

from hcm.agents import select_workspace, vendor_environment, vendor_python
from hcm.confinement import load_config, private_text
from hcm.discovery import safe_load
from hcm.privilege import write_record
from hcm.services import trusted_hermes
from hcm.vendor import run_bounded
from hcm.workspace import private_directory

SOURCE = Path(__file__).resolve().parent.parent


def edit_default_cwd(contents, original, workspace):
    if not safe_load:
        raise ValueError("The preserving YAML editor is unavailable.")
    newline = "\r\n" if "\r\n" in contents else "\n"
    expected = deepcopy(original)
    if "terminal" not in original:
        expected["terminal"] = {"cwd": str(workspace)}
        suffix = "" if contents.endswith(newline) else newline
        output = contents + suffix + "terminal:" + newline + "  cwd: " + json.dumps(str(workspace)) + newline
        if safe_load(output) != expected:
            raise ValueError("The proposed workspace edit would change unrelated YAML settings.")
        return output
    sections = list(re.finditer(r"(?m)^terminal:[ \t]*(?:#[^\r\n]*)?\r?$", contents))
    if len(sections) != 1 or not isinstance(original.get("terminal"), dict):
        raise ValueError("The default terminal section is outside the preserving editor's supported layout.")
    start = sections[0].end() + 1
    expected["terminal"]["cwd"] = str(workspace)
    if "cwd" not in original["terminal"]:
        output = contents[:start] + "  cwd: " + json.dumps(str(workspace)) + newline + contents[start:]
        if safe_load(output) != expected:
            raise ValueError("The proposed workspace edit would change unrelated YAML settings.")
        return output
    tail = contents[start:]
    next_section = re.search(r"(?m)^[^\s#][^\r\n]*:", tail)
    end = start + next_section.start() if next_section else len(contents)
    section = contents[start:end]
    matches = list(re.finditer(
        r'(?m)^(  cwd:[ \t]*)(?:"(?:\\.|[^"\\])*"|\x27(?:\x27\x27|[^\x27])*\x27|[^#\r\n]*?)([ \t]*(?:#[^\r\n]*)?)(\r?)$',
        section))
    if len(matches) != 1:
        raise ValueError("The default terminal working directory cannot be edited while preserving its text.")
    match = matches[0]
    replacement = section[:match.start()] + match[1] + json.dumps(str(workspace)) + match[2] + match[3] + section[match.end():]
    output = contents[:start] + replacement + contents[end:]
    if safe_load(output) != expected:
        raise ValueError("The proposed workspace edit would change unrelated YAML settings.")
    return output


def asset_paths(home):
    skill = home / ".hermes/skills/agent-admin/spawn-agent/SKILL.md"
    setup = home / ".local/bin/hermes-agent-setup"
    return setup, skill


def assets_for(home, state):
    setup, skill = asset_paths(home)
    launcher = (SOURCE / "assets/hermes-agent-setup").read_text()
    for marker, value in (("@HCM_SOURCE@", SOURCE), ("@HCM_STATE_HOME@", state.parent),
                          ("@HCM_PYTHON@", sys.executable)):
        launcher = launcher.replace(marker, shlex.quote(str(value)))
    skill_body = (SOURCE / "assets/spawn-agent/SKILL.md").read_text()
    skill_body = skill_body.replace("@HCM_REQUESTS@", str(state / "requests"))
    return {setup: (launcher, 0o700), skill: (skill_body, 0o600)}


def snapshot(path):
    if path.parent.resolve() != path.parent:
        raise ValueError("A tooling target uses a symlinked parent.")
    try:
        return private_text(path, 262144).encode()
    except FileNotFoundError:
        return None


def preview(home, state, replace=False):
    workspace = select_workspace(home, state)
    config_path = home / ".hermes/config.yaml"
    config = load_config(config_path)
    raw = snapshot(config_path)
    current = config.get("terminal")
    if not isinstance(current, dict) or current.get("cwd") != str(workspace):
        edit_default_cwd(raw.decode(), config, workspace)
    targets = assets_for(home, state)
    files = [config_path, home / ".hermes/skills/.usage.json", *targets]
    checksums = {}
    for path in files:
        previous = snapshot(path)
        checksums[str(path)] = None if previous is None else hashlib.sha256(previous).hexdigest()
        if not replace and path in targets and previous is not None and previous != targets[path][0].encode():
            raise ValueError("Existing tooling differs from the reviewed assets. Inspect it before replacement.")
    return {"workspace": str(workspace), "files": list(map(str, files)), "digests": checksums, "replace": replace,
            "argv": [trusted_hermes(home), "-p", "default", "curator", "lock", "spawn-agent"],
            "effect": "Set the default profile's workspace, install its agent setup tool and lock the default-only skill."}


def write_file(path, data, mode):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def run(home, state, plan, record):
    result = {"status": "failed", "message": "Tooling installation stopped."}
    previous = {}
    previous_modes = {}
    edits = []
    try:
        if preview(home, state, plan["replace"]) != plan:
            raise ValueError("The tooling target changed after preview.")
        config, usage, *targets = map(Path, plan["files"])
        backup = record.parent / (record.stem + "-backup")
        private_directory(backup)
        for path in (config, usage, *targets):
            old = snapshot(path)
            previous[path] = old
            if old is not None:
                previous_modes[path] = stat.S_IMODE(path.lstat().st_mode)
                if hashlib.sha256(old).hexdigest() != plan["digests"][str(path)]:
                    raise ValueError("A tooling target changed before backup.")
                write_file(backup / path.name, old, 0o600)
            elif plan["digests"][str(path)] is not None:
                raise ValueError("A tooling target disappeared before backup.")
        for path, (contents, mode) in assets_for(home, state).items():
            edits.append(path)
            write_file(path, contents.encode(), mode)
        configuration = load_config(config)
        if configuration.get("terminal", {}).get("cwd") != plan["workspace"]:
            output = edit_default_cwd(previous[config].decode(), configuration, Path(plan["workspace"]))
            edits.append(config)
            write_file(config, output.encode(), 0o600)
            if snapshot(config) != output.encode():
                raise ValueError("The default workspace change could not be read back.")
        private_directory(state / "requests")
        edits.append(usage)
        status, _ = run_bounded(
            ["/usr/bin/setpriv", "--no-new-privs", *plan["argv"]], home=home,
            env=vendor_environment(home, home / ".hermes"), timeout=30)
        if status:
            raise ValueError("Hermes did not lock the installed skill.")
        data = json.loads(snapshot(usage))
        if data.get("spawn-agent", {}).get("locked") is not True:
            raise ValueError("The installed skill's lock was not recorded.")
        checkout, interpreter = vendor_python(home)
        guard = subprocess.run(
            [str(interpreter), "-c",
             "from tools.skill_lock import path_refusal; import sys; sys.exit(not path_refusal([sys.argv[1]]))",
             str(targets[1])], cwd=checkout, env=vendor_environment(home, home / ".hermes"),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
        )
        if guard.returncode:
            raise ValueError("The installed Hermes write guard did not verify the lock.")
        result = {"status": "verified", "message": "Installed the default-profile tooling and verified the skill write lock."}
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        if type(error) is ValueError:
            result["message"] = str(error)
        restoration_failed = False
        for target in reversed(edits):
            try:
                old = previous[target]
                if old is None:
                    target.unlink(missing_ok=True)
                else:
                    write_file(target, old, previous_modes[target])
            except OSError:
                restoration_failed = True
        result["message"] += " Restoration could not be verified." if restoration_failed else " Prior files were restored."
    finally:
        write_record(record, result)
