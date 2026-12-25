# Retired code from hcm/maintenance.py

Baseline `7ee64dc0aa0a5661411044df5e9fdf341473b0e9` · Reference only

Independent image refresh and host update or replacement are retired. Keep asset removal and restore.

## RETIRED · recorded_docker_profiles, refresh_docker_images

`hcm/maintenance.py:69–130`

```text
def recorded_docker_profiles(home, state):
    records = []
    images = set()
    for file in sorted(state.glob("agent-*.json")):
        name = file.stem.removeprefix("agent-")
        if not confinement.valid_name(name) or name.startswith("operation-"):
            continue
        item = json.loads(confinement.private_text(file, 32768))
        if item.get("mode") not in {"docker", "cloud"}:
            continue
        if item.get("name") != name or item.get("status") not in {"verified", "login pending"}:
            raise ValueError("An incomplete agent operation needs review before updating images. Review the previous agent operation and complete recovery first.")
        profile = home / ".hermes" if name == "default" else home / ".hermes/profiles" / name
        configured = confinement.load_config(profile / "config.yaml")
        image = (configured.get("terminal") or {}).get("docker_image")
        terminal = confinement.settings(name, item["mode"], Path(item["workspace"]), image=image)
        try:
            env = confinement.private_text(profile / ".env", 262144)
        except FileNotFoundError:
            env = ""
        confinement.check_declared(configured, env, terminal)
        confinement.verify_bind_sources(terminal)
        containers = query([*ENGINE, "ps", "-a", "--no-trunc", "--filter", "label=hermes-agent=1",
                            "--filter", f"label=hermes-profile={name}", "--format", "{{.ID}}"])
        if containers is None or containers:
            raise ValueError(f"Park {name} and remove its identified container through profile maintenance before updating its image.")
        images.add(image)
        records.append({"name": name, "image": image, "mode": item["mode"], "workspace": item["workspace"],
                        "terminal": terminal, "record": item})
    return records, sorted(images or {confinement.IMAGE})


def refresh_docker_images(home, state, plan):
    for argv in plan["argv"]:
        subprocess.run(argv, check=True, timeout=900, capture_output=True, stdin=subprocess.DEVNULL)
    digests = {}
    for image in plan["images"]:
        digest = query(ENGINE + ["image", "inspect", "--format", "{{.Id}}", image])
        if not digest or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
            raise ValueError("A pulled image could not be verified. Do not start the image. Check registry access and repeat the approved pull.")
        digests[image] = digest
    if preview(home, state, plan) != plan:
        raise ValueError("The configured profile images or container state changed during the pull. Pause affected agents and preview the image update again.")
    verified = []
    for profile in plan["profiles"]:
        updated = {**profile, "imageId": digests[profile["image"]]}
        check_docker_probe(home, home / ".hermes", updated)
        verified.append(updated)
    published = []
    try:
        for profile in verified:
            path = state / f"agent-{profile['name']}.json"
            old = profile["record"]
            write_record(path, {**old, "image": profile["image"], "imageId": profile["imageId"]})
            published.append((path, old))
    except OSError:
        for path, old in reversed(published):
            write_record(path, old)
        raise
    return [f"{image} {digest}" for image, digest in digests.items()]
```

## RETIRED · preview

`hcm/maintenance.py:162–169`

```text
    if action == "image":
        hermes_assets.require_paused(home)
        profiles, images = recorded_docker_profiles(home, state)
        if query(ENGINE + ["version", "--format", "{{.Server.Version}}"]) is None:
            raise ValueError("The in-distro Docker engine is unavailable. Check systemctl status docker. If installed but stopped, run sudo systemctl start docker in Ubuntu.")
        return {"action": action, "profiles": profiles, "images": images,
                "argv": [ENGINE + ["pull", image] for image in images],
                "effect": "Pull each configured Hermes sandbox image, verify isolated profile containers and record the verified image IDs."}
```

## RETIRED · preview

`hcm/maintenance.py:189–189`

```text
    if action in {"hermes-remove", "hermes-replace"}:
```

## RETIRED · preview

`hcm/maintenance.py:191–199`

```text
    if action == "hermes-update":
        launcher = trusted_hermes(home)
        hermes_assets.require_paused(home)
        version = hermes_version(home, launcher)
        if version is None:
            raise ValueError("The installed Hermes version could not be verified. Run hermes --version and hermes doctor before starting any gateway.")
        return {"action": action, "version": version,
                "argv": ["/usr/bin/setpriv", "--no-new-privs", launcher, "update", "--yes", "--no-gateway-restart"],
                "effect": f"Run the vendor updater as the current user on Hermes {version}. Keep gateways stopped until confinement is checked again."}
```

## RETIRED · hermes_version, update_hermes

`hcm/maintenance.py:237–265`

```text
def hermes_version(home, launcher):
    code, output = run_bounded(
        ["/usr/bin/setpriv", "--no-new-privs", launcher, "--version"], home=home,
        env=vendor_environment(home, home / ".hermes"), timeout=15, capture=True)
    if code or not output:
        return None
    match = re.search(rb"(?m)^Hermes Agent v?([\w.+-]+)", output)
    return match[1].decode("ascii") if match else None


def update_hermes(home, state, plan):
    with tempfile.TemporaryDirectory(prefix="hcm-update-", dir=state) as directory:
        path = Path(directory) / "tools"
        tool_path(path)
        env = vendor_environment(home, home / ".hermes")
        env.update(PATH=str(path), TERM="dumb")
        code, _ = run_bounded(plan["argv"], home=home, env=env, timeout=900)
        if code:
            raise ValueError("The Hermes updater failed. Inspect the installation before starting any gateway. Run hermes --version and hermes doctor before starting any gateway.")
    version = hermes_version(home, plan["argv"][2])
    if version is None:
        raise ValueError("The updated Hermes version could not be verified. Run hermes --version and hermes doctor before starting any gateway.")
    hermes_assets.require_paused(home)
    checks = confinement.inventory(home, state) + privacy.checks(home, state, 0, False)
    if any(entry["result"] == "FAIL" for entry in checks):
        raise ValueError(f"Hermes {version} reported failed post-update checks. Review Confinement and Privacy.")
    return f"Hermes version before: {plan['version']}. Version after: {version}. Gateways remain paused."
```

## RETIRED · run

`hcm/maintenance.py:308–309`

```text
        elif action == "image":
            completed.extend(refresh_docker_images(home, state, plan))
```

## RETIRED · run

`hcm/maintenance.py:330–330`

```text
        elif action in {"hermes-remove", "hermes-replace"}:
```

## RETIRED · run

`hcm/maintenance.py:332–333`

```text
        elif action == "hermes-update":
            completed.append(update_hermes(home, state, plan))
```
