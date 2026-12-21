"""Synthetic data transitions against a disposable installed protected service."""
import argparse
import os
from pathlib import Path
import pwd
import subprocess
import sys
import uuid

CODE = Path("/usr/local/lib/hermes-config-manager")
sys.path.insert(0, str(CODE))

from hcm import managed_backup, managed_guard, managed_runtime, managed_service


def run(*args, expected=0, timeout=240, env=None):
    result = subprocess.run(args, text=True, capture_output=True, timeout=timeout, env=env)
    if result.returncode != expected:
        raise AssertionError((args[:4], result.returncode, result.stderr))
    return result.stdout


def verify_installation():
    assert os.geteuid() == 0
    config = managed_service.owner_configuration()
    owner = pwd.getpwuid(config["owner"])
    assert owner.pw_uid > 0
    env = {**os.environ, "SUDO_UID": str(owner.pw_uid)}
    state = managed_service.STATE
    service = managed_service.SERVICE
    entry = CODE / "hcm/managed_service.py"

    def call(*arguments, wanted=0):
        return run(sys.executable, "-I", entry, *arguments, expected=wanted, env=env, timeout=1200)

    def boundary():
        return managed_guard.private_record(state / "boundary.json")

    def reference():
        return managed_guard.reference(boundary())

    def healthy():
        run("systemctl", "is-active", "--quiet", service)
        run("runuser", "-u", owner.pw_name, "--", "docker", "info", expected=1)

    runtime = managed_runtime.ManagedDocker(owner.pw_uid, config["installation"])
    root = managed_runtime.verify_daemon(owner.pw_uid)
    paths = {key: runtime.volume(root, key) for key in managed_runtime.VOLUMES}
    name = "hcm-test-" + uuid.uuid4().hex

    def put(version):
        for key, directory in paths.items():
            (directory / name).write_text(f"{key}/{version}")

    def expect(version):
        for key, directory in paths.items():
            assert (directory / name).read_text() == f"{key}/{version}", key

    healthy()
    put("original")
    original = boundary()
    existing = set((state / "backups").iterdir()) if (state / "backups").exists() else set()
    call("backup", reference())
    selected, = set((state / "backups").iterdir()) - existing
    record = managed_backup.backup_record(state, selected.name)
    put("current")
    profiles, dispatch = managed_service.dispatch_target(runtime, root, "local", boundary())
    assert "default" in profiles
    call("dispatch", dispatch, "--environment", "local", "--profiles", '["default"]')
    changed = boundary()
    review = managed_service.restore_review(changed, selected.name, record)

    # A corrupt backup must leave the original generation active and readable.
    protected_copy = selected / "local-home" / name
    before = protected_copy.stat()
    protected_copy.write_text("corrupted")
    call("restore", review, "--backup", selected.name, wanted=1)
    healthy()
    assert boundary() == changed
    expect("current")
    protected_copy.write_text("local-home/original")
    os.utime(protected_copy, ns=(before.st_atime_ns, before.st_mtime_ns))
    call("restore", review, "--backup", selected.name)
    healthy()
    expect("original")
    restored = boundary()
    assert restored["volumes"] != changed["volumes"]
    assert restored["files"] == original["files"]
    assert restored["roles"] == original["roles"]
    assert not (state / managed_service.DATA_JOURNAL).exists()
    print("PASS restored all five active stores and prior dispatch policies; corrupt backup refused", flush=True)

    put("migrate")
    call("migrate-storage", reference())
    healthy()
    expect("migrate")
    moved = boundary()
    assert all(moved["volumes"][key] != restored["volumes"][key] for key in paths)
    assert moved["files"] == restored["files"] and moved["roles"] == restored["roles"]
    print("PASS all five stores migrated to new verified generations", flush=True)

    # Crash after the first durable directory exchange. This replaces no
    # protected service code and only changes the disposable process's function.
    fault = """
import os, sys
sys.path.insert(0, sys.argv[1])
from hcm import managed_backup, managed_service
original = managed_backup.exchange_generation
def power_loss(*args):
    original(*args)
    os._exit(73)
managed_backup.exchange_generation = power_loss
managed_service.maintain(sys.argv[2], data_operation="restore", restore=sys.argv[3])
"""
    review = managed_service.restore_review(moved, selected.name, record)
    run(sys.executable, "-I", "-c", fault, str(CODE), review, selected.name, expected=73, env=env)
    journal = managed_guard.private_record(state / managed_service.DATA_JOURNAL)
    assert journal["before"] == moved
    assert (paths["library"] / name).read_text() == "library/original"
    assert (paths["safe"] / name).read_text() == "safe/migrate"
    refused = subprocess.run(["systemctl", "start", service], capture_output=True, timeout=30)
    assert refused.returncode != 0
    run("systemctl", "stop", service)
    call("migrate-storage", reference(), wanted=1)
    reviewed = call("review-recovery").splitlines()[-1]
    assert reviewed == managed_guard.reference(journal)
    call("rollback", "0" * 64, wanted=1)
    assert (state / managed_service.DATA_JOURNAL).exists()
    call("rollback", reviewed)
    healthy()
    assert boundary() == moved
    expect("migrate")
    print("PASS interrupted restore blocked startup and a reviewed rollback recovered the original five stores", flush=True)

    if managed_runtime.platform_image() == managed_runtime.IMAGE:
        raise AssertionError("The image migration requires distinct immutable references.")
    call("migrate-image", reference(), "--image", "unapproved:latest", wanted=1)
    healthy()
    assert boundary() == moved
    image_fault = """
import os, sys
sys.path.insert(0, sys.argv[1])
from hcm import managed_runtime, managed_service
original = managed_runtime.ManagedDocker.create_role
def power_loss(*args, **kwargs):
    original(*args, **kwargs)
    os._exit(74)
managed_runtime.ManagedDocker.create_role = power_loss
managed_service.maintain(sys.argv[2], data_operation="migrate-image", image=managed_runtime.platform_image())
"""
    run(sys.executable, "-I", "-c", image_fault, str(CODE), reference(), expected=74, env=env, timeout=1200)
    reviewed = call("review-recovery").splitlines()[-1]
    call("rollback", reviewed)
    healthy()
    assert boundary() == moved
    expect("migrate")
    print("PASS interrupted image replacement restored both original runtime identities", flush=True)
    call("migrate-image", reference(), "--image", managed_runtime.platform_image())
    healthy()
    expect("migrate")
    new = boundary()
    assert new["image"] == moved["image"]
    assert new["volumes"] == moved["volumes"] and new["files"] == moved["files"]
    for role, old in moved["roles"].items():
        assert new["roles"][role] != old
        container = runtime.role(role, new["image"])
        assert container["Config"]["Image"].removeprefix("docker.io/") == managed_runtime.platform_image().removeprefix("docker.io/")
        assert not container["State"]["Running"]
        assert not managed_runtime.inspect("container", old)["State"]["Running"]
    call("migrate-image", reference(), "--image", managed_runtime.platform_image(), wanted=1)
    assert boundary() == new
    print("PASS both runtime containers migrated to the approved platform manifest with unchanged storage", flush=True)

    update_fault = """
import os, sys
sys.path.insert(0, sys.argv[1])
from hcm import managed_guard, managed_service
payload = managed_service.payload()
payload['managed_guard.py'] += b'\\n# disposable replacement\\n'
managed_service.payload = lambda: payload
original = managed_service.exchange
def power_loss(*args):
    original(*args)
    os._exit(75)
managed_service.exchange = power_loss
managed_service.maintain(sys.argv[2], update=managed_guard.reference(managed_service.digests(payload)))
"""
    run(sys.executable, "-I", "-c", update_fault, str(CODE), reference(), expected=75, env=env)
    journal = managed_guard.private_record(state / "pending-policy.json")
    assert journal["operation"] == managed_service.UPDATE_OPERATION
    assert (CODE / "hcm/managed_guard.py").read_bytes().endswith(b"# disposable replacement\n")
    refused = subprocess.run(["systemctl", "start", service], capture_output=True, timeout=30)
    assert refused.returncode != 0
    run("systemctl", "stop", service)
    call("recover-update", managed_guard.reference(["update", journal]))
    assert not (state / "pending-policy.json").exists()
    recovered = boundary()
    assert {**recovered, "volumes": new["volumes"]} == new
    healthy()
    expect("migrate")
    new = recovered
    run("systemctl", "stop", service)
    digest = managed_guard.reference(managed_service.digests(managed_service.payload()))
    subprocess.run(["script", "-qefc", f"{sys.executable} -I {entry} repair-service --digest {digest}", "/dev/null"],
                   input="REPAIR\n", env=env, text=True, timeout=240, check=True)
    healthy()
    assert all(not runtime.role(role, new["image"])["State"]["Running"] for role in managed_runtime.ROLES)
    expect("migrate")
    print("PASS interrupted service update restored the exact previous package and data, and reviewed repair verified the stores", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.parse_args()
    verify_installation()
