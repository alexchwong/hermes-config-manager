# Retired code from hcm/dispatch.py

Baseline `7ee64dc0aa0a5661411044df5e9fdf341473b0e9` · Reference only

Independent host dispatch edits and gateway activation are retired. Keep file-only journal recovery.

## RETIRED · edit_list

`hcm/dispatch.py:46–97`

```text
def edit_list(raw, loaded, names):
    expected = deepcopy(loaded)
    expected.setdefault("kanban", {})["dispatch_profiles"] = names
    try:
        json.loads(raw)
    except json.JSONDecodeError:
        if not safe_load:
            raise ValueError("The preserving YAML editor is unavailable. Run sudo apt install python3-yaml in Ubuntu and restart HCM.")
    else:
        if "kanban" in loaded:
            openings = list(re.finditer(r'"kanban"\s*:\s*', raw))
            if len(openings) != 1:
                raise ValueError("The existing flow-style Kanban section is ambiguous. Back up the configuration and use a standard Kanban mapping with a list of supported profile names.")
            position = openings[0].end()
            _, stop = json.JSONDecoder().raw_decode(raw, position)
            output = raw[:position] + json.dumps(expected["kanban"]) + raw[stop:]
        else:
            position = raw.rfind("}")
            separator = ", " if loaded else ""
            output = raw[:position] + separator + '"kanban": ' + json.dumps(expected["kanban"]) + raw[position:]
        if json.loads(output) != expected:
            raise ValueError("The proposed JSON edit would change unrelated settings. Back up the configuration and use a standard Kanban mapping with a list of supported profile names.")
        return output
    newline = "\r\n" if "\r\n" in raw else "\n"
    entry = "  dispatch_profiles: " + json.dumps(names)
    roots = list(re.finditer(r"(?m)^kanban:[ \t]*(?:#[^\r\n]*)?\r?$", raw))
    if "kanban" not in loaded:
        output = raw + ("" if raw.endswith(newline) else newline) + "kanban:" + newline + entry + newline
    elif len(roots) != 1:
        raise ValueError("The existing Kanban section cannot be edited without preserving its layout. Back up the configuration and use a standard Kanban mapping with a list of supported profile names.")
    else:
        offset = roots[0].end() + 1
        following = re.search(r"(?m)^[^\s#][^\r\n]*:", raw[offset:])
        end = offset + following.start() if following else len(raw)
        section = raw[offset:end]
        if "dispatch_profiles" not in loaded["kanban"]:
            output = raw[:offset] + entry + newline + raw[offset:]
        else:
            match = re.search(r"(?m)^  dispatch_profiles:[ \t]*([^#\r\n]*?)([ \t]*(?:#[^\r\n]*)?)(\r?)$", section)
            if not match:
                raise ValueError("The dispatch list cannot be edited while preserving surrounding text. Back up the configuration and use a standard Kanban mapping with a list of supported profile names.")
            stop = match.end()
            if not match[1].strip():
                block = re.match(r"(?:\n|\r\n)(?:[ \t]+-[ \t]+[^#\r\n]+(?:\r?\n|$))+", section[stop:])
                if block:
                    stop += block.end() - len(newline)
            output = raw[:offset + match.start()] + entry + match[2] + match[3] + raw[offset + stop:]
    if safe_load(output) != expected:
        raise ValueError("The proposed dispatch update would change unrelated configuration. Back up the configuration and use a standard Kanban mapping with a list of supported profile names.")
    return output
```

## RETIRED · preview, service_action, verify_effective

`hcm/dispatch.py:143–193`

```text
def preview(home, names):
    selected = configuration(home)
    if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
        raise ValueError("Choose profiles with the dispatch checkboxes.")
    names = sorted(set(names))
    if any(name not in {entry["name"] for entry in selected} for name in names) or any(
        entry.get("unknown") for entry in selected
    ):
        raise ValueError("A selected profile or its dispatch configuration is unavailable. Restore access to the original profile directories without links and rescan.")
    profile_homes = homes(home)
    files = {}
    for directory in profile_homes.values():
        path = directory / "config.yaml"
        raw = private_text(path, 262144)
        config = load_config(path)
        if list_from(config) != names:
            edit_list(raw, config, names)
        files[str(path)] = hashlib.sha256(raw.encode()).hexdigest()
    units = running_gateways(profile_homes)
    warnings = []
    if any(entry["selected"] is None for entry in selected):
        warnings.append("An unset list permits any existing profile.")
    if not names:
        warnings.append("An empty list stops new Kanban claims.")
    for entry in selected:
        if entry["cloud"] and entry["name"] in names:
            warnings.append(f"{entry['name']} may receive assigned data from Kanban.")
        if entry["cloud"] and entry["kanbanTool"]:
            warnings.append(f"{entry['name']} has the Kanban tool enabled.")
    return {"names": names, "files": files, "warnings": warnings, "units": units,
            "actions": [USER_SYSTEMCTL + [verb, unit] for verb in ("stop", "start") for unit in units]}


def service_action(verb, unit):
    status = subprocess.run([*USER_SYSTEMCTL, verb, unit], capture_output=True, timeout=40).returncode
    if status:
        raise ValueError(f"The user gateway could not {verb}. Check systemctl --user status and recent gateway logs before retrying.")


def verify_effective(home, directory, names):
    checkout, python = vendor_python(home)
    code = ("import json; from hermes_cli.kanban_db_dispatch import _dispatch_profile_allowlist;"
            "from hermes_cli.profiles import normalize_profile_name;"
            "result=_dispatch_profile_allowlist(normalize_profile_name);"
            "print(json.dumps(None if result is None else sorted(result)))")
    process = subprocess.run([str(python), "-c", code], cwd=checkout,
                             env=vendor_environment(home, directory), capture_output=True, text=True, timeout=30)
    if process.returncode or json.loads(process.stdout) != names:
        raise ValueError("Hermes did not read back the confirmed dispatch list. Keep gateways stopped and compare the current dispatch lists with the private backup before recovery.")
```

## RETIRED · recover_interrupted

`hcm/dispatch.py:208–210`

```text
            units = plan["units"]
            if any(unit != "hermes-gateway.service" and not re.fullmatch(
                    r"hermes-gateway-[a-z][a-z0-9-]{1,31}\.service", unit) for unit in units):
```

## RETIRED · recover_interrupted

`hcm/dispatch.py:225–231`

```text
            if restore:
                for unit in units:
                    service_action("stop", unit)
                for path, original, mode in restore:
                    write_file(path, original.encode(), mode)
                    if private_text(path, 262144) != original:
                        raise ValueError("An interrupted dispatch target did not restore. Keep gateways stopped and compare the current dispatch lists with the private backup before recovery.")
```

## RETIRED · recover_interrupted

`hcm/dispatch.py:232–233`

```text
            for unit in units:
                service_action("start", unit)
```

## RETIRED · run

`hcm/dispatch.py:240–303`

```text
def run(home, state, plan, record):
    result = {"status": "failed", "message": "Dispatch update stopped. Check the result of restoration before restarting gateways."}
    saved = {}
    changed = []
    stopped = []
    plan_units = plan["units"]
    try:
        if preview(home, plan["names"]) != plan:
            raise ValueError("Dispatch configuration or gateway state changed after preview. Refresh the current gateway state and approve a new dispatch plan.")
        backup = record.parent / (record.stem + "-backup")
        private_directory(backup)
        manifest = {}
        for key, digest in plan["files"].items():
            path = Path(key)
            raw = private_text(path, 262144)
            if hashlib.sha256(raw.encode()).hexdigest() != digest:
                raise ValueError("A dispatch file changed before backup. Refresh the current gateway state and approve a new dispatch plan.")
            saved[path] = raw, stat.S_IMODE(path.lstat().st_mode)
            write_file(backup / (hashlib.sha256(os.fsencode(path)).hexdigest() + ".yaml"), raw.encode(), 0o600)
            config = load_config(path)
            proposed = raw if list_from(config) == plan["names"] else edit_list(raw, config, plan["names"])
            manifest[key] = [digest, hashlib.sha256(proposed.encode()).hexdigest(), saved[path][1]]
        write_record(backup / "rollback.json", manifest)
        for unit in plan_units:
            service_action("stop", unit)
            stopped.append(unit)
        for path, (raw, mode) in saved.items():
            config = load_config(path)
            if list_from(config) == plan["names"]:
                continue
            output = edit_list(raw, config, plan["names"])
            if private_text(path, 262144) != raw:
                raise ValueError("A dispatch file changed after backup. Refresh the current gateway state and approve a new dispatch plan.")
            changed.append(path)
            write_file(path, output.encode(), mode)
        for path in saved:
            verify_effective(home, path.parent, plan["names"])
        for unit in plan_units:
            service_action("start", unit)
        result = {"status": "verified", "message": "Every gateway home reads the confirmed dispatch list."}
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
        if type(error) is ValueError:
            result["message"] = str(error)
        okay = True
        for unit in stopped:
            try:
                service_action("stop", unit)
            except (OSError, ValueError, subprocess.SubprocessError):
                okay = False
        for path in reversed(changed):
            try:
                raw, mode = saved[path]
                write_file(path, raw.encode(), mode)
                okay = (private_text(path, 262144) == raw) and okay
            except (OSError, ValueError):
                okay = False
        for unit in stopped:
            try:
                service_action("start", unit)
            except (OSError, ValueError, subprocess.SubprocessError):
                okay = False
        result["message"] += " Prior state restored." if okay else " Prior state could not be fully restored."
    finally:
        write_record(record, result)
```
