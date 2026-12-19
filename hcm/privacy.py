"""Profile credential inventory, preserving key removal, and local privacy checks."""
import hashlib
import json
from pathlib import Path
import re
import stat

from hcm import confinement, ssh_setup
from hcm.agent_tooling import write_file
from hcm.agents import cloud_credential_sources
from hcm.dispatch import configuration
from hcm.discovery import query, wsl_hardening
from hcm.privilege import write_record
from hcm.workspace import private_directory

from hcm.managed_profiles import keys_in, remove_keys

PORTS = {1234, 9119, 8642}


def read_env(path):
    if path.parent.resolve() != path.parent:
        raise ValueError("The profile uses a symlinked parent. Verify the original profile folder is accessible and has no links in its path.")
    try:
        return confinement.private_text(path, 262144)
    except FileNotFoundError:
        return ""


def profiles(home, state):
    tree = home / ".hermes/profiles"
    if tree.resolve() != tree:
        return []
    items = []
    for profile in sorted(tree.glob("*"))[:128]:
        name = profile.name
        if not confinement.valid_name(name) or not profile.is_dir() or profile.is_symlink():
            continue
        try:
            record = json.loads(confinement.private_text(state / f"agent-{name}.json", 32768))
            mode = record["mode"]
        except (OSError, KeyError, ValueError, TypeError):
            mode = "unknown"
        try:
            names = keys_in(read_env(profile / ".env"))
        except (OSError, ValueError):
            names = None
        provider = None
        try:
            model = confinement.load_config(profile / "config.yaml").get("model", {})
            possible = model.get("provider") if isinstance(model, dict) else None
            if isinstance(possible, str) and re.fullmatch(r"[a-z0-9_-]{1,50}", possible):
                provider = possible
        except (OSError, ValueError):
            pass
        items.append({"name": name, "mode": mode, "provider": provider, "keys": names})
    return items


def credential_plan(home, state, request):
    name, keys = request.get("name"), request.get("keys")
    if not confinement.valid_name(name) or not isinstance(keys, list) or not keys:
        raise ValueError("Choose a cloud profile and at least one credential key.")
    if any(not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) for key in keys):
        raise ValueError("A selected credential key has an unsupported name. Review the key name in the profile’s credential manager. Never share the value.")
    path = home / ".hermes/profiles" / name / ".env"
    candidates = {entry["name"]: entry for entry in profiles(home, state)}
    candidate = candidates.get(name)
    if candidate is None:
        raise ValueError("The named profile could not be inspected. Verify the original profile folder is accessible and has no links in its path.")
    if candidate["mode"] != "cloud":
        config = confinement.load_config(path.parent / "config.yaml")
        model = config.get("model")
        if not isinstance(model, dict) or model.get("provider") != "openai-codex":
            raise ValueError("Copied-key removal is available for an established cloud profile. Select an existing cloud profile in Agents.")
    original = read_env(path)
    remove_keys(original, set(keys))
    default_keys = keys_in(read_env(home / ".hermes/.env"))
    return {"name": name, "keys": sorted(set(keys)), "path": str(path),
            "before": hashlib.sha256(original.encode()).hexdigest(),
            "defaultKeysPresent": sorted(set(default_keys) & set(keys)),
            "effect": "Remove selected entries from this profile's .env and retain a private backup. Shared login state is separate."}


def run(home, state, approved, record):
    result = {"status": "failed", "message": "Copied-key removal stopped. Check credential names and the backup before repeating removal."}
    changed = False
    try:
        if credential_plan(home, state, approved) != approved:
            raise ValueError("The profile or its credential keys changed after preview. Refresh the profile and review the current key names again.")
        path = Path(approved["path"])
        before = read_env(path)
        if hashlib.sha256(before.encode()).hexdigest() != approved["before"]:
            raise ValueError("The credential file changed before backup. Refresh the profile and review the current key names again.")
        mode = stat.S_IMODE(path.lstat().st_mode)
        output = remove_keys(before, set(approved["keys"]))
        backup = record.parent / (record.stem + "-backup")
        private_directory(backup)
        write_file(backup / ".env", before.encode(), 0o600)
        changed = True
        write_file(path, output.encode(), 0o600)
        if read_env(path) != output:
            raise ValueError("The updated file could not be verified. Keep the profile inactive and compare the current keys with the private backup.")
        default = keys_in(read_env(home / ".hermes/.env"))
        if not set(approved["defaultKeysPresent"]).issubset(default):
            raise ValueError("The default profile's credential key inventory changed. Keep the profile inactive and compare the current keys with the private backup.")
        result = {"status": "verified", "message": "Selected keys removed from the cloud profile and a private backup saved."}
    except (OSError, ValueError) as error:
        if type(error) is ValueError:
            result["message"] = str(error)
        if changed:
            try:
                write_file(path, before.encode(), mode)
                result["message"] += " Original file restored." if read_env(path) == before else " Restoration could not be verified. Preserve the backup and review the credential file before using this profile."
            except (OSError, ValueError):
                result["message"] += " Restoration could not be verified. Preserve the backup and review the credential file before using this profile."
    finally:
        write_record(record, result)


def checks(home, state, app_port, is_wsl):
    findings = []
    records = sorted(state.glob("privilege-*.json"), key=lambda path: path.lstat().st_mtime_ns, reverse=True)
    for record in records[:64]:
        try:
            entry = json.loads(confinement.private_text(record, 131072))
            if entry.get("status") == "pending":
                continue
            if entry.get("sudoPolicy") == "passwordless":
                findings.append({"name": "Sudo policy", "result": "FAIL", "detail": "The last completed probe was passwordless. Run sudo -l and ask your administrator to restore password-required access."})
            break
        except (OSError, ValueError, AttributeError):
            continue
    try:
        shared = cloud_credential_sources(home)
        if shared:
            findings.append({"name": "Shared login sources", "result": "WARN",
                             "detail": "Review which profiles need access and separate credentials where necessary. Shared sources: " + ", ".join(shared)})
    except (OSError, ValueError, AttributeError):
        shared = None
        findings.append({"name": "Shared login sources", "result": "NOT RUN", "detail": "Shared sources could not be read. Verify access to the original profile and login files before relying on this check."})
    for profile in profiles(home, state):
        if profile["keys"] is None:
            findings.append({"name": profile["name"], "result": "NOT RUN", "detail": "Credential file unavailable. Verify access to the original profile and login files before relying on this check."})
        if profile["mode"] in {"host", "docker"}:
            try:
                path = home / ".hermes/profiles" / profile["name"] / "auth.json"
                store = json.loads(confinement.private_text(path, 1048576))
                local_cloud_login = bool(store.get("providers", {}).get("openai-codex"))
            except FileNotFoundError:
                local_cloud_login = False
            except (OSError, ValueError, AttributeError):
                local_cloud_login = None
            if local_cloud_login or profile["provider"] == "openai-codex" or shared and "openai-codex" in shared:
                findings.append({"name": profile["name"], "result": "FAIL",
                                 "detail": "A local-intent profile has a cloud login or cloud provider. Review the provider and shared logins before sending private data to this profile."})
            elif local_cloud_login is None:
                findings.append({"name": profile["name"], "result": "NOT RUN", "detail": "Profile logins unavailable. Verify access to the original profile and login files before relying on this check."})
    try:
        entries = configuration(home)
    except ValueError:
        entries = []
    if any(entry.get("unknown") for entry in entries) or not entries:
        findings.append({"name": "Dispatch lists", "result": "NOT RUN", "detail": "One or more gateway homes are unavailable. Check gateway configuration paths and rescan before changing dispatch."})
    else:
        if any(entry["selected"] != entries[0]["selected"] for entry in entries[1:]):
            findings.append({"name": "Dispatch lists", "result": "FAIL", "detail": "Gateway homes have different dispatch lists. Review the intended profiles and apply a consistent list before automatic dispatch."})
        selected = entries[0]["selected"]
        for entry in entries:
            if entry["cloud"] and (selected is None or entry["name"] in selected):
                findings.append({"name": entry["name"], "result": "WARN", "detail": "Kanban can dispatch to this cloud profile. Remove this profile from dispatch if tasks could contain private information."})
    monitored_ports = PORTS | {app_port}
    if is_wsl:
        try:
            monitored_ports.add(ssh_setup.managed_port(home.owner()))
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            findings.append({"name": "Desktop SSH policy", "result": "FAIL",
                             "detail": "The installed SSH drop-in could not be verified. Check /etc/ssh/sshd_config.d/ for conflicting settings before reconnecting Desktop."})
    listeners = query(["/usr/bin/ss", "-H", "-ltn"])
    if listeners is None:
        findings.append({"name": "Listeners", "result": "NOT RUN", "detail": "Listener listing unavailable. Check ss -ltn in Ubuntu before starting services."})
    else:
        for row in listeners.splitlines():
            fields = row.split()
            if len(fields) < 4:
                continue
            address, _, port = fields[3].rpartition(":")
            if port.isdecimal() and int(port) in monitored_ports:
                if address.strip("[]") not in {"127.0.0.1", "::1"}:
                    findings.append({"name": "Listener " + port, "result": "FAIL",
                                     "detail": "A checked port has a non-loopback listener. Identify the service with sudo ss -ltnp and restore local-only access before continuing."})
    if is_wsl:
        for finding in wsl_hardening():
            findings.append({"name": finding["name"], "result": finding["status"].upper(),
                             "detail": finding["detail"]})
    return findings
