# Retired host profile operations

Reference only · hermes-container-manager devel @ 560909e19e8c604d817adecb7cc8bf7bdaaf73f1

## RETIRED · hcm.access.preview

`hcm/access.py:62–136` · Host access, folder and credential changes are refused at the API.

```text
def preview(home, state, request):
    name = request.get("name")
    if not confinement.valid_name(name):
        raise ValueError("Select a supported profile.")
    workspace = agents.select_workspace(home, state)
    entry = folders.profile(home, state, name, workspace)
    if not entry["folder"]:
        raise ValueError("Identify the inference provider before applying access.")
    if not entry["ready"]:
        raise ValueError("Assign the input and output folders before applying access.")
    folder_plan = folders.preview(home, state, entry)
    if folder_plan["actions"]:
        raise ValueError("Review the agent folders again.")
    profile = Path(entry["profile"])
    config_path = profile / "config.yaml"
    original = confinement.load_config(config_path)
    raw = confinement.private_text(config_path, 262144)
    mode = confinement.provider_mode(original)
    if not mode or str(confinement.agent_directory(workspace, name, mode)) != entry["folder"]:
        raise ValueError("The provider changed during the access review. Refresh the profile and review access using its current provider and folders.")
    confinement.verify_global_policy(home)
    terminal = confinement.settings(name, mode, workspace)
    confinement.verify_bind_sources(terminal)
    try:
        environment = confinement.private_text(profile / ".env", 262144)
    except FileNotFoundError:
        environment = ""
    confinement.check_declared({"terminal": terminal}, environment, terminal)
    replace_terminal(raw, original, terminal)
    record = state / f"agent-{name}.json"
    saved = None
    if os.path.lexists(record):
        previous = confinement.private_text(record, 32768)
        if not entry["managedMode"]:
            raise ValueError("Resolve the incomplete agent record before applying access. Review the previous profile operation and its backup before changing permissions.")
        saved = hashlib.sha256(previous.encode()).hexdigest()
    trusted_hermes(home)
    hermes_assets.require_paused(home)
    image_id = agents.sandbox_image_id(confinement.IMAGE)
    containers = query(
        [
            *ENGINE,
            "ps",
            "-a",
            "--no-trunc",
            "--filter",
            "label=hermes-agent=1",
            "--filter",
            f"label=hermes-profile={name}",
            "--format",
            "{{.ID}}",
        ]
    )
    if containers != "":
        raise ValueError("Close and remove existing containers for this profile before changing access.")
    return {
        "name": name,
        "mode": mode,
        "workspace": str(workspace),
        "folder": entry["folder"],
        "files": [str(config_path)],
        "terminal": terminal,
        "imageId": image_id,
        "before": hashlib.sha256(raw.encode()).hexdigest(),
        "recordDigest": saved,
        "entries": folder_plan["entries"],
        "effect": "Back up the profile and replace its terminal settings with a Docker sandbox. "
        "Only this agent’s own directory is writable. "
        + (
            "Only cloud-agents is shared read-only."
            if mode == "cloud"
            else "Both local-agents and cloud-agents are shared read-only."
        )
        + " A temporary container will verify the mounts. Existing files stay where they are.",
    }
```

## RETIRED · hcm.access.run

`hcm/access.py:139–191` · Host access, folder and credential changes are refused at the API.

```text
def run(home, state, plan, operation):
    result = {"status": "failed", "message": "Could not verify sandbox access. Check Docker, the sandbox image and folder assignments before using this agent."}
    changed = False
    try:
        if preview(home, state, plan) != plan:
            raise ValueError("The profile, provider or workspace changed. Review access again.")
        name = plan["name"]
        target = Path(plan["files"][0])
        mode = stat.S_IMODE(target.lstat().st_mode)
        original = confinement.load_config(target)
        raw = confinement.private_text(target, 262144)
        if hashlib.sha256(raw.encode()).hexdigest() != plan["before"]:
            raise ValueError("The profile changed before backup. Refresh the profile and review access using its current provider and folders.")
        proposed = replace_terminal(raw, original, plan["terminal"])
        backup = operation.parent / (operation.stem + "-backup")
        private_directory(backup)
        agent_tooling.write_file(backup / "config.yaml", raw.encode(), 0o600)
        agent_tooling.write_file(target, proposed.encode(), 0o600)
        changed = True
        agents.check_docker_probe(home, home / ".hermes", plan)
        if confinement.private_text(target, 262144) != proposed:
            raise ValueError("The profile changed during the access check. Refresh the profile and review access using its current provider and folders.")
        previous = folders.read_map(state / f"agent-{name}.json")
        status = (
            "login pending"
            if previous.get("status") == "login pending" and plan["mode"] == "cloud"
            else "verified"
        )
        write_record(
            state / f"agent-{name}.json",
            {
                "name": name,
                "mode": plan["mode"],
                "status": status,
                "workspace": plan["workspace"],
                "image": confinement.IMAGE,
                "imageId": plan["imageId"],
            },
        )
        result = {"status": "verified", "message": f"Verified Docker workspace access for {name}."}
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        if type(error) is ValueError:
            result["message"] = str(error)
        if changed:
            try:
                if confinement.private_text(target, 262144) != proposed:
                    raise ValueError("Concurrent edit")
                agent_tooling.write_file(target, raw.encode(), mode)
                result["message"] += " Restored the previous configuration."
            except (OSError, ValueError):
                result["message"] += " Check the private configuration backup before retrying."
    finally:
        write_record(operation, result)
```

## RETIRED · hcm.folders.preview

`hcm/folders.py:134–182` · Host access, folder and credential changes are refused at the API.

```text
def preview(home, state, request):
    name = request.get("name")
    leaves = [request.get("input"), request.get("output")]
    if not all(isinstance(v, str) and LEAF.fullmatch(v) for v in [name, *leaves]) or leaves[0] == leaves[1]:
        raise ValueError("Use distinct folder names of up to 63 letters, digits, underscores or dashes.")
    entry = profile(home, state, name, workspace_path(home, state))
    directory = Path(entry["profile"])
    if not directory.is_dir() or directory.resolve() != directory or directory.stat().st_uid != os.getuid():
        raise ValueError("Select an existing owner profile without symlinks.")
    workspace = Path(entry["workspace"])
    if state == workspace or state in workspace.parents:
        raise ValueError("Private app state cannot contain the workspace. Choose an ordinary folder under ~/hermes-work without links or mounted filesystems.")
    if not entry["configured"] or Workspace(home, state).preview(str(workspace))["actions"]:
        raise ValueError("Configure or repair the agent workspace first. Review the assigned folder and restore the original owner-controlled workspace.")
    if not entry["folder"]:
        raise ValueError("Identify the profile's inference provider before assigning workspace access.")
    folder = Path(entry["folder"])
    targets = [workspace, folder.parent, folder, *(folder / leaf for leaf in leaves)]
    mounts = set(confinement.mount_paths())
    entries, actions = {}, []
    for path in targets:
        if path.resolve() != path or path in mounts or path == state:
            raise ValueError("Folder assignments cannot cross symlinks or mount points. Choose an ordinary folder under ~/hermes-work without links or mounted filesystems.")
        try:
            info = path.lstat()
        except FileNotFoundError:
            if path in targets[:2]:
                raise ValueError("Restore the managed profile workspace first. Review the assigned folder and restore the original owner-controlled workspace.")
            entries[str(path)] = None
            actions.append(f"Create {path} (mode 700)")
            continue
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_dev != home.stat().st_dev
            or info.st_mode & 0o022
        ):
            raise ValueError("Use an owner-controlled directory inside the workspace.")
        entries[str(path)] = identity(info)
    return {
        "name": name,
        "folder": str(folder),
        "input": leaves[0],
        "output": leaves[1],
        "files": [str(folder / leaf) for leaf in leaves],
        "entries": entries,
        "actions": actions,
        "effect": "Assign these directories under the provider group. Existing data is not moved. Review Docker access separately.",
    }
```

## RETIRED · hcm.folders.apply

`hcm/folders.py:185–211` · Host access, folder and credential changes are refused at the API.

```text
def apply(home, state, plan):
    if preview(home, state, plan) != plan:
        raise ValueError("The workspace changed. Review the folders again.")
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    with ExitStack() as stack:
        opened = {home: os.open(home, flags)}
        stack.callback(os.close, opened[home])
        for target in plan["files"]:
            parent = home
            for leaf in Path(target).relative_to(home).parts:
                path = parent / leaf
                if path not in opened:
                    if path == state:
                        raise ValueError("The state directory cannot be used for agent folders. Choose an ordinary folder under ~/hermes-work without links or mounted filesystems.")
                    if plan["entries"].get(str(path), False) is None:
                        os.mkdir(leaf, mode=0o700, dir_fd=opened[parent])
                    fd = os.open(leaf, flags, dir_fd=opened[parent])
                    stack.callback(os.close, fd)
                    expected = plan["entries"].get(str(path))
                    if expected and identity(os.fstat(fd)) != expected:
                        raise ValueError("A workspace directory changed. Review the folders again.")
                    opened[path] = fd
                parent = path
        write_record(
            state / f"folders-{plan['name']}.json", {k: plan[k] for k in ("folder", "input", "output")}
        )
    return {"status": "verified", "message": "Input and output folders assigned."}
```

## RETIRED · hcm.privacy.read_env

`hcm/privacy.py:21–27` · Only retired host checks or operations used this helper.

```text
def read_env(path):
    if path.parent.resolve() != path.parent:
        raise ValueError("The profile uses a symlinked parent. Verify the original profile folder is accessible and has no links in its path.")
    try:
        return confinement.private_text(path, 262144)
    except FileNotFoundError:
        return ""
```

## RETIRED · hcm.privacy.profiles

`hcm/privacy.py:30–57` · Only retired host checks or operations used this helper.

```text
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
```

## RETIRED · hcm.privacy.credential_plan

`hcm/privacy.py:60–82` · Host access, folder and credential changes are refused at the API.

```text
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
```

## RETIRED · hcm.privacy.run

`hcm/privacy.py:85–118` · Host access, folder and credential changes are refused at the API.

```text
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
```

## RETIRED · hcm.privacy.checks

`hcm/privacy.py:121–198` · Only retired host checks or operations used this helper.

```text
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
```

## RETIRED · hcm.confinement.inventory

`hcm/confinement.py:258–283` · Only retired host checks or operations used this helper.

```text
def inventory(home, state):
    findings = []
    default = home / ".hermes"
    profiles = [default] if (default / "config.yaml").is_file() else []
    profiles.extend(sorted((default / "profiles").glob("*"))[:128])
    for profile in profiles:
        name = "default" if profile == default else profile.name
        if not valid_name(name) or not profile.is_dir():
            continue
        try:
            record = json.loads(private_text(state / f"agent-{name}.json", 32768))
            if record.get("status") not in {"verified", "login pending"}:
                findings.append({"name": name, "result": "WARN", "detail": "Provisioning is incomplete. Review unfinished setup in Agents before using this profile."})
                continue
            result, detail = check_profile(home, profile, name, record["mode"], Path(record["workspace"]),
                                           expected_image=record.get("imageId"), image=record.get("image", IMAGE))
        except FileNotFoundError:
            if (state / f"agent-{name}.json").exists():
                result, detail = "FAIL", "A managed profile file is missing. Check the original profile folder and restore the file from a verified backup."
            else:
                result, detail = "NOT RUN", "No confinement policy was recorded by the app. Review the profile’s Docker workspace policy before relying on isolation."
        except (OSError, KeyError, ValueError, TypeError, AttributeError) as error:
            result = "FAIL"
            detail = str(error) if type(error) is ValueError else "Recorded policy or profile files could not be inspected. Check access to the original profile directory and rescan."
        findings.append({"name": name, "result": result, "detail": detail})
    return findings
```

## RETIRED · hcm.agents.cloud_credential_sources

`hcm/agents.py:55–72` · Only retired host checks or operations used this helper.

```text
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
```

## RETIRED · hcm.agents.sandbox_image_id

`hcm/agents.py:75–79` · Only retired host checks or operations used this helper.

```text
def sandbox_image_id(name):
    image = query([*ENGINE, "image", "inspect", "--format", "{{.Id}}", name])
    if not image or not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise ValueError("Verify the local Docker engine and pull the Hermes sandbox image first.")
    return image
```

## RETIRED · hcm.dispatch.list_from

`hcm/dispatch.py:25–38` · Only retired host checks or operations used this helper.

```text
def list_from(config):
    section = config.get("kanban", {})
    if not isinstance(section, dict):
        raise ValueError("A Kanban section is outside the supported layout. Back up the configuration and use a standard Kanban mapping with a list of supported profile names.")
    if "dispatch_profiles" not in section:
        return None
    current = section["dispatch_profiles"]
    if current is None or current == "":
        return []
    if isinstance(current, str):
        current = [name.strip() for name in current.split(",")]
    if not isinstance(current, list) or any(name != "default" and not valid_name(name) for name in current):
        raise ValueError("The dispatch list contains unsupported entries. Back up the configuration and use a standard Kanban mapping with a list of supported profile names.")
    return sorted(set(current))
```

## RETIRED · hcm.dispatch.configuration

`hcm/dispatch.py:41–54` · Only retired host checks or operations used this helper.

```text
def configuration(home):
    entries = []
    for name, directory in homes(home).items():
        path = directory / "config.yaml"
        try:
            config = load_config(path)
            selected = list_from(config)
            cloud = inference(config.get("model"))[1] == "Cloud"
            agent = config.get("agent", {})
            enabled = not isinstance(agent, dict) or "kanban" not in (agent.get("disabled_toolsets") or [])
            entries.append({"name": name, "selected": selected, "cloud": cloud, "kanbanTool": enabled})
        except (OSError, ValueError, TypeError):
            entries.append({"name": name, "unknown": True})
    return entries
```
