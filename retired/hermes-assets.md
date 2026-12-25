# Retired code from hcm/hermes_assets.py

Baseline `7ee64dc0aa0a5661411044df5e9fdf341473b0e9` · Reference only

Independent replacement and installer rollback retire together. Preserve recovery on partial removal.

## RETIRED · preview

`hcm/hermes_assets.py:212–213`

```text
    if action == "hermes-replace" and launcher != canonical and os.path.lexists(canonical):
        raise ValueError("Another standard launcher already exists. Resolve the conflict before replacement.")
```

## RETIRED · preview

`hcm/hermes_assets.py:217–219`

```text
    target = home / ".hermes/hermes-agent"
    if action == "hermes-replace" and target != checkout and os.path.lexists(target):
        raise ValueError("Another Hermes checkout occupies the standard target path. Review and back up the existing checkout before choosing which copy to keep.")
```

## RETIRED · preview

`hcm/hermes_assets.py:225–225`

```text
    affects_checkout = action == "hermes-replace" or request.get("ids") == ["launcher", "checkout"]
```

## RETIRED · preview

`hcm/hermes_assets.py:237–249`

```text
    if action == "hermes-replace":
        installer = vendor.installer_plan([target, canonical])
        desktop = checkout / "apps/desktop/release"
        if desktop.is_dir() and any(desktop.glob("linux*-unpacked")):
            installer["argv"].append("--include-desktop")
        plan.update(installer=installer, argv=[installer["argv"]],
                    effect="Move the discovered source and launcher to private recovery storage, then install into the standard layout. Preserve existing configuration, credentials, profiles, memories and sessions.")
    else:
        ids = request.get("ids")
        if not isinstance(ids, list) or ids not in (["launcher"], ["launcher", "checkout"]):
            raise ValueError("Select the launcher and optionally its identified source checkout.")
        plan.update(ids=ids, files=[items[name] for name in ids],
                    effect="Move only selected Hermes code into private recovery storage. Preserve profiles, credentials, memories and sessions.")
```

## RETIRED · restore_configuration

`hcm/hermes_assets.py:258–277`

```text
def restore_configuration(home, backup, expected):
    for relative, (digest, mode, _) in expected.items():
        path = home / relative
        if path.parent.resolve() != path.parent:
            raise ValueError("A configuration parent changed to a symlink during installation. Review the linked files and restore the original directory layout before allowing changes.")
        archived = archived_config(backup, relative)
        saved = confinement.private_text(archived, 262144).encode()
        if hashlib.sha256(saved).hexdigest() != digest:
            raise ValueError("A private configuration backup changed before recovery. Keep gateways stopped and compare the preserved configuration with a trusted private backup.")
        try:
            current = confinement.private_text(path, 262144).encode()
        except FileNotFoundError:
            current = None
        if current != saved or stat.S_IMODE(path.lstat().st_mode) != mode:
            agent_tooling.write_file(path, saved, mode)
    fingerprints = data_fingerprints(home)
    if any(fingerprints.get(name) != expected[name] for name in expected):
        raise ValueError("Preserved Hermes configuration did not verify. Keep gateways stopped and compare the preserved configuration with a trusted private backup.")
```

## RETIRED · run

`hcm/hermes_assets.py:310–326`

```text
        if plan["action"] == "hermes-remove":
            park(plan["ids"])
            if any(os.path.lexists(plan["items"][name]) for name in plan["ids"]):
                raise ValueError("One of the selected assets remains at its original location. Review the original location and recovery copy before repeating the change.")
            files = ", ".join(plan["files"])
            return f"Removed {files} from the active installation. Recovery copy: {backup}."
        with vendor.prepared_installer(home, state) as (installer, env):
            if preview(home, state, plan) != plan:
                raise ValueError("The Hermes installation changed during installer preparation. Rescan and review a fresh plan after other changes finish.")
            park(("launcher", "checkout"))
            _, findings = vendor.install_prepared(home, plan["installer"], installer, env)
            restore_configuration(home, config_backup, plan["data"])
            require_paused(home)
        message = f"Standard Hermes launcher and checkout verified. Previous code is in {backup}."
        if findings is not None:
            message += f" Hermes Doctor reported {findings} findings."
        return message
```

## RETIRED · run

`hcm/hermes_assets.py:330–335`

```text
                if plan["action"] == "hermes-replace" and len(moved) == 2:
                    for name, destination in (("new-launcher", home / ".local/bin/hermes"),
                                              ("new-checkout", home / ".hermes/hermes-agent")):
                        if os.path.lexists(destination):
                            publish(destination, backup / name)
                    restore_configuration(home, config_backup, plan["data"])
```
