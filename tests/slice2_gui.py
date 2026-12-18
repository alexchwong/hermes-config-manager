"""Exercise retirement through the running application and preserve existing assets."""
import hashlib
from pathlib import Path


def expect_refusal(call, path, body):
    try:
        call(path, body)
    except AssertionError as error:
        assert "Create and initialise profiles in Hermes." in str(error), str(error)
    else:
        raise AssertionError(f"Retired operation accepted: {path}")


def qualify_agents(call):
    home = Path.home()
    profile = home / ".hermes/profiles"
    original = profile.stat().st_mtime_ns if profile.exists() else None
    expect_refusal(call, "/api/agents/create/plan",
                   {"mode": "docker", "name": "retirement-fixture", "role": "synthetic"})
    expect_refusal(call, "/api/agents/create/apply", {"code": "a" * 64})
    assert (profile.stat().st_mtime_ns if profile.exists() else None) == original
    print("PASS: the GUI refuses legacy profile creation and leaves the host profiles untouched")


def qualify_profile_removal(call):
    home = Path.home()
    launcher = home / ".local/bin/hermes-agent-setup"
    launcher.parent.mkdir(parents=True, exist_ok=True)
    created = not launcher.exists()
    if created:
        launcher.write_text("# Modified disposable fixture\n")
    before = hashlib.sha256(launcher.read_bytes()).digest()
    try:
        expect_refusal(call, "/api/agents/tooling/plan", {})
        expect_refusal(call, "/api/agents/tooling/apply", {"code": "a" * 64})
        assert hashlib.sha256(launcher.read_bytes()).digest() == before
    finally:
        if created:
            launcher.unlink()
    print("PASS: stale tooling requests cannot overwrite an existing modified helper")
