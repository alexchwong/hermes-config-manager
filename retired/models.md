# Retired code from hcm/models.py

Baseline `7ee64dc0aa0a5661411044df5e9fdf341473b0e9` · Reference only

Direct default host profile configuration and chat are retired. Managed generation and model routes stay live.

## RETIRED · preview

`hcm/models.py:1017–1035`

```text
    if action == "configure-profile":
        if active["source"] == "unconfigured":
            raise ValueError("Select a local model source before changing the default profile.")
        path = home / ".hermes/config.yaml"
        raw = private_text(path, 262144)
        config = load_config(path)
        edit_profile_model(raw, config, active)
        if active.get("generation"):
            check_hermes_route(home, active)
        maximum = maximum_context(active["model"])
        if maximum is not None and active["context"] > maximum:
            raise ValueError(f"The selected model reports a maximum context of {maximum} tokens. Reduce the requested context to this limit or choose a larger model.")
        return {"action": action, "entry": active, "files": [str(path)],
                "before": hashlib.sha256(raw.encode()).hexdigest(),
                **({"warning": "Switch the default Hermes agent to HCM's named local provider at the same loopback URL to apply generation overrides. Restart the agent session afterward."}
                   if active.get("generation") else {}),
                **({"changes": ["Remove the former HCM output token cap from the named local provider."]}
                   if legacy_output_cap(config.get("providers")) else {}),
                "effect": "Set the default profile to the selected loopback model and save a private backup."}
```

## RETIRED · preview

`hcm/models.py:1042–1064`

```text
    if action == "verify-profile":
        if active["source"] == "unconfigured":
            raise ValueError("Configure a local model for the default Hermes agent first.")
        path = home / ".hermes/config.yaml"
        raw = private_text(path, 262144)
        config = load_config(path)
        settings = config.get("model")
        if not isinstance(settings, dict) or any(settings.get(key) != value for key, value in profile_model_settings(active).items()):
            raise ValueError("Apply the selected loopback settings to the default Hermes agent first.")
        if active.get("generation"):
            providers = config.get("providers")
            if not isinstance(providers, dict) or providers.get(TUNED_PROVIDER) != tuned_provider(active):
                raise ValueError("Apply the saved generation settings to the default Hermes agent first.")
            edit_profile_model(raw, config, active)  # Refuse conflicting provider identities.
            check_hermes_route(home, active)
        if config.get("fallback_model") or config.get("fallback_models"):
            raise ValueError("Disable model fallback in Hermes before the local default-agent check.")
        command = ["/usr/bin/setpriv", "--no-new-privs", trusted_hermes(home), "-p", "default",
                   "chat", "--quiet", "--ignore-rules", "--max-turns", "1",
                   "--provider", profile_model_settings(active)["provider"], "--model", active["model"], "--query", "Reply with exactly OK"]
        return {"action": action, "entry": active, "argv": [command],
                "before": hashlib.sha256(raw.encode()).hexdigest(),
                "effect": "Run a single fixed prompt through the default Hermes agent using the selected loopback model."}
```

## RETIRED · apply

`hcm/models.py:1305–1337`

```text
        elif plan["action"] == "configure-profile":
            if preview(home, state, platform, {"action": "configure-profile"}) != plan:
                raise ValueError("The source or default profile changed after preview. Refresh Models and review a new plan using the current selection.")
            path = Path(plan["files"][0])
            raw = private_text(path, 262144)
            if hashlib.sha256(raw.encode()).hexdigest() != plan["before"]:
                raise ValueError("The default configuration changed before backup. Refresh Models and review a new plan using the current selection.")
            proposed = edit_profile_model(raw, load_config(path), plan["entry"])
            backup = state / (record.stem + "-backup")
            private_directory(backup)
            write_file(backup / "config.yaml", raw.encode(), 0o600)
            try:
                write_file(path, proposed.encode(), 0o600)
                if private_text(path, 262144) != proposed:
                    raise ValueError("The new model settings could not be verified. Check the current profile against its private backup before using the new settings.")
            except (OSError, ValueError):
                write_file(path, raw.encode(), 0o600)
                raise
            message = "Default profile model settings updated and backed up. Restart the profile session to apply them."
        elif plan["action"] == "verify-profile":
            if preview(home, state, platform, {"action": "verify-profile"}) != plan:
                raise ValueError("The default agent or selected model changed after preview. Refresh Models and review a new plan using the current selection.")
            entry = plan["entry"]
            if entry["model"] not in observed_models():
                raise ValueError("The selected model was not listed by the loopback endpoint. Load the selected model or choose one from the refreshed list.")
            status, output = run_bounded(plan["argv"][0], home=home,
                                         env=vendor_environment(home, home / ".hermes"), timeout=90, capture=True)
            if status or not output or not output.strip():
                raise ValueError("The default Hermes agent stopped or returned an empty reply. Check the selected model and generation settings, then rerun the test.")
            seen = loaded_context(entry["model"])
            if seen is not None and seen != entry["context"]:
                raise ValueError(f"Hermes replied. Loaded context is {seen}, expected {entry['context']}. Reload with the requested context or adjust the saved settings to match.")
            message = f"The default Hermes agent replied. Loaded context: {seen if seen is not None else 'unknown'}."
```
