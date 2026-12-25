# Retired code from hcm/profile_management.py

Baseline `7ee64dc0aa0a5661411044df5e9fdf341473b0e9` · Reference only

Host profile deletion required independent gateway intervention. Sandbox parking remains supported.

## RETIRED · preview

`hcm/profile_management.py:162–191`

```text
    elif action == "delete":
        if not isinstance(data.get("workspace"), bool):
            raise ValueError("Choose whether to delete the workspace as part of this operation.")
        if (profile / "sandboxes").exists():
            raise ValueError("Remove the verified profile sandbox in its separate terminal batch before deleting the profile.")
        snapshot = safe_tree(home, profile)
        for base in (home / ".config/systemd/user", Path("/etc/systemd/system"),
                     Path("/etc/systemd/user"), Path("/usr/lib/systemd/system")):
            if (base / f"hermes-gateway-{name}.service").exists():
                raise ValueError("Remove the profile's installed gateway service through maintenance first.")
        if os.path.lexists(home / ".local/bin" / name):
            raise ValueError("The profile has a wrapper that requires separate identification before deletion. Preserve external files and identify the custom launcher and workspace before deletion.")
        selected = dispatch.configuration(home)
        if any(item.get("unknown") or name in (item["selected"] or []) for item in selected):
            raise ValueError("Remove this profile from the explicit Kanban lists before deleting it.")
        if data["workspace"] and own is None:
            raise ValueError("The workspace of this externally managed profile could not be identified safely. Preserve external files and identify the custom launcher and workspace before deletion.")
        workspace_identity = safe_tree(home, own) if data["workspace"] else None
        gateways = dispatch.running_gateways(dispatch.homes(home))
        default_running = GATEWAY_UNIT in gateways
        plan.update(workspace=data["workspace"], workspacePath=str(own) if own else None,
                    workspaceIdentity=workspace_identity, identity=snapshot,
                    argv=[launcher, "profile", "delete", name, "--yes"],
                    defaultGateway=default_running,
                    gatewayActions=[USER_SYSTEMCTL + [verb, GATEWAY_UNIT] for verb in ("stop", "start", "is-active")]
                    if default_running else [],
                    effect="Delete the named profile and selected containers."
                           + (" Briefly pause the default gateway while Hermes settles the removed profile's routing records."
                              if default_running else "")
                           + (" Delete its workspace data." if data["workspace"] else " Keep its workspace data."))
```

## RETIRED · paused_profile

`hcm/profile_management.py:234–236`

```text
        if plan["action"] == "delete":
            # Vendor deletion takes the same lock. The parked marker remains in place.
            fcntl.flock(handle, fcntl.LOCK_UN)
```

## RETIRED · pause_default_gateway

`hcm/profile_management.py:276–289`

```text
@contextmanager
def pause_default_gateway(plan):
    if plan.get("defaultGateway"):
        dispatch.service_action("stop", GATEWAY_UNIT)
        try:
            yield
        finally:
            dispatch.service_action("start", GATEWAY_UNIT)
            if query([*USER_SYSTEMCTL, "is-active", GATEWAY_UNIT]) != "active":
                raise ValueError("The default gateway could not be verified after profile deletion. Check the remaining profiles and gateway configuration before restarting it.")
    else:
        yield
```

## RETIRED · run

`hcm/profile_management.py:297–297`

```text
        with pause_default_gateway(plan), paused_profile(home, profile, plan, changes):
```

## RETIRED · run

`hcm/profile_management.py:302–319`

```text
            elif plan["action"] == "delete":
                if safe_tree(home, profile) != plan["identity"]:
                    raise ValueError("The profile tree changed before deletion. Rescan the profile and review a new plan after other edits finish.")
                status, _ = run_bounded(
                    ["/usr/bin/setpriv", "--no-new-privs", *plan["argv"]], home=home,
                    env=vendor_environment(home, home / ".hermes"), timeout=80)
                if profile.exists():
                    raise ValueError("The vendor command could not remove the profile folder. Check for files still in use and confirm a backup exists before cleanup.")
                if status:
                    raise ValueError("The profile folder was removed, but Hermes returned an incomplete removal result. Rescan remaining registrations rather than repeating deletion.")
                if plan["workspace"]:
                    workspace = Path(plan["workspacePath"])
                    if safe_tree(home, workspace) != plan["workspaceIdentity"]:
                        raise ValueError("The workspace changed and was kept. Review the preserved folder and back it up before separate cleanup.")
                    shutil.rmtree(workspace)
                record.unlink(missing_ok=True)
                (state / f"folders-{plan['name']}.json").unlink(missing_ok=True)
                result = {"status": "verified", "message": "The selected profile and assets were removed."}
```
