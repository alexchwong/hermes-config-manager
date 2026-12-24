"""Run with PYTHONPATH pointing at the pre-change HCM tree on disposable Ubuntu."""
from contextlib import ExitStack
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from hcm import managed_service as service, managed_guard, protected_engine


def refused(action):
    try:
        action()
    except (protected_engine.EngineRefused, PermissionError):
        return
    raise AssertionError("A legacy operation accepted the interlock")


def exercise():
    with TemporaryDirectory() as directory, ExitStack() as stack:
        root = Path(directory)
        home, state, code = root / "home", root / "state", root / "code"
        owner = home / "owner"
        owner.mkdir(mode=0o700, parents=True)
        state.mkdir(mode=0o700)
        (code / "hcm").mkdir(mode=0o755, parents=True)
        retained = state / "retained.json"
        for name, value in (("STATE", state), ("CODE", code), ("RETAINED", retained),
                            ("CONFIG", state / "owner.json"), ("UNIT_PATH", root / "service")):
            stack.enter_context(patch.object(service, name, value))
        uid = os.getuid()
        assert uid > 0
        stack.enter_context(patch.dict(os.environ, SUDO_UID=str(uid)))
        stack.enter_context(patch.object(service.pwd, "getpwuid", return_value=SimpleNamespace(pw_uid=uid, pw_dir=str(home))))
        stack.enter_context(patch.object(service.managed_runtime, "verify_daemon", return_value=root))
        stack.enter_context(patch.object(service, "managed_networks", return_value={}))
        stack.enter_context(patch.object(service.managed_runtime, "run_engine", side_effect=AssertionError("engine effect")))
        stack.enter_context(patch.object(service.subprocess, "run", side_effect=AssertionError("host effect")))
        stack.enter_context(patch.object(service, "owner_configuration", return_value={
            "owner": uid, "installation": "a" * 32, "key": "k" * 43}))

        def check_directory(path, mode):
            assert path.is_dir() and not path.is_symlink() and path.stat().st_mode & 0o777 == mode

        # No root ownership in the ordinary-owner fixture. Every directory must already exist.
        for path in (code, code / "hcm"):
            path.chmod(0o755)
        stack.enter_context(patch.object(service, "root_directory", side_effect=check_directory))
        for phase in ("prepare", "removing", "kept", "purging", "backups-only", "reinstalling"):
            record = dict(schema=2, mode="backups-only" if phase == "backups-only" else "keep", removed=False, phase=phase, steps={}, archive=None)
            managed_guard.durable_record(retained, record)
            reference = service.removal_reference(record)

            def contents():
                return {item: (item.stat().st_ino, item.stat().st_mtime_ns,
                               item.read_bytes() if item.is_file() else None) for item in root.rglob("*")}

            before = contents()
            refused(lambda: service.install(owner))
            refused(lambda: service.install(owner, reinstall=True))
            for choice in ("fresh", "a" * 32):
                refused(lambda: service.install(owner, reinstall=True, choice=choice, reviewed=reference))
            for mode in ("backup", "delete"):
                refused(lambda: service.resume_uninstall(reference, mode))
            refused(service.remove_managed)
            assert before == contents()
            print("PASS legacy refusal", phase)


if __name__ == "__main__":
    exercise()
