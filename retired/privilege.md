# Retired code from hcm/privilege.py

Baseline `7ee64dc0aa0a5661411044df5e9fdf341473b0e9` · Reference only

Independent gateway replacement and automatic user-unit rollback are prohibited. Reviewed removal stays supported.

## RETIRED · legacy_gateway_plan

`hcm/privilege.py:804–804`

```text
    from hcm.services import GATEWAY_UNIT, USER_SYSTEMCTL, gateway_config, inspect_system_gateway, replacement_gateway_unit, trusted_hermes
```

## RETIRED · legacy_gateway_plan

`hcm/privilege.py:812–813`

```text
    if (not isinstance(unit_name, str) or not re.fullmatch(r"hermes[-a-z0-9]{0,46}\.service", unit_name)
            or type(remove_only) is not bool):
```

## RETIRED · legacy_gateway_plan

`hcm/privilege.py:816–818`

```text
    linger = invoke(["/usr/bin/loginctl", "show-user", "-p", "Linger", "--value", owner], capture=True)
    if not remove_only and (linger.returncode or linger.stdout.strip() != "yes"):
        raise ValueError("Enable user linger before migrating the gateway.")
```

## RETIRED · legacy_gateway_plan

`hcm/privilege.py:830–832`

```text
    if not remove_only and (local.resolve() != local or os.path.lexists(local)):
        raise ValueError("An existing user gateway or symlink needs separate inspection. Review the original gateway unit and its permissions with your administrator before migration.")
    configuration = gateway_config(home, allow_profiles=True, profile=profile) if not remove_only else {}
```

## RETIRED · legacy_gateway_plan

`hcm/privilege.py:849–852`

```text
    user_actions = [USER_SYSTEMCTL + ["daemon-reload"],
                    USER_SYSTEMCTL + ["start", user_name], USER_SYSTEMCTL + ["enable", user_name]]
    effect = (f"Remove the recognized system gateway {unit_name}. Preserve the Hermes data and current linger setting."
              if remove_only else f"Replace {unit_name} with an owner-scoped user service. Keep its previous unit file until the replacement verifies.")
```

## RETIRED · legacy_gateway_plan

`hcm/privilege.py:857–859`

```text
            "userUnitContent": "" if remove_only else replacement_gateway_unit(home, launcher, profile),
            "configuration": configuration, "sourceUnit": unit_name, "removeOnly": remove_only,
            "userActions": [] if remove_only else user_actions, "rollback": recover,
```

## RETIRED · run

`hcm/privilege.py:1144–1144`

```text
    gateway_modified = False
```

## RETIRED · run

`hcm/privilege.py:1170–1176`

```text
        if plan["kind"] == "legacy-gateway-migrate" and not plan["removeOnly"]:
            from hcm.services import gateway_home, save_gateway_backup

            home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
            profile_home = gateway_home(home, plan["profile"])
            modes = {name: stat.S_IMODE((profile_home / name).lstat().st_mode) for name in plan["configuration"]}
            save_gateway_backup(home, record, plan["configuration"], plan["profile"])
```

## RETIRED · run

`hcm/privilege.py:1182–1200`

```text
                if index == 1 and not plan["removeOnly"]:
                    from hcm.confinement import inventory
                    from hcm.models import call
                    from hcm.privacy import checks
                    from hcm.services import gateway_config, publish_gateway_unit, verify_gateway_listener

                    if gateway_config(home, allow_profiles=True, profile=plan["profile"]) != plan["configuration"]:
                        raise ValueError("The gateway configuration changed during migration. Stop competing changes and compare the current service with the migration preview and backup.")
                    findings = inventory(home, state) + checks(home, state, 0, False)
                    if any(item["result"] == "FAIL" for item in findings):
                        raise ValueError("Resolve failed confinement or privacy checks before starting the replacement gateway.")
                    publish_gateway_unit(Path(plan["userUnit"]), plan["userUnitContent"])
                    gateway_modified = True
                    for user_index, user_action in enumerate(plan["userActions"]):
                        if user_index == 2:
                            verify_gateway_listener(plan["userUnitName"])
                        call(user_action, timeout=90)
                    if gateway_config(home, allow_profiles=True, profile=plan["profile"]) != plan["configuration"]:
                        raise ValueError("The replacement changed the preserved gateway configuration. Keep the replacement stopped and check the private backup before reactivating either service.")
```

## RETIRED · run

`hcm/privilege.py:1435–1437`

```text
            message = ("The selected system gateway unit was removed."
                       if plan["removeOnly"] else "The loopback user gateway replaced the system gateway.")
            result.update(status="verified", message=message)
```

## RETIRED · run

`hcm/privilege.py:1478–1498`

```text
            try:
                from hcm import models

                if plan["kind"] == "legacy-gateway-migrate":
                    local = Path(plan["userUnit"])
                    if gateway_modified and local.is_file() and not local.is_symlink() and local.read_text() == plan["userUnitContent"]:
                        models.call(plan["userRollback"], timeout=90)
                        local.unlink()
                        models.call(["/usr/bin/systemctl", "--user", "daemon-reload"])
                else:
                    models.call(plan["userRollback"], timeout=90)
            except (OSError, ValueError, subprocess.SubprocessError):
                result["message"] += " The replacement could not be fully stopped. Inspect listener state before reactivating the prior service."
            if gateway_modified:
                from hcm.services import restore_gateway_backup

                try:
                    restore_gateway_backup(home, record, plan["configuration"], modes, plan["profile"])
                    result["message"] += " Restored the prior gateway configuration."
                except (OSError, ValueError):
                    result["message"] += " Check the private gateway configuration backup before restarting a service."
```
