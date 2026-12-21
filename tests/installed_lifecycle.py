"""Uninstall, reinstall and update recovery against a disposable installed service.

Every scenario uses synthetic data, real Docker volumes and the packaged entry point.
"""
import argparse
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys

PROTECTED = Path("/var/lib/hermes-config-manager")
CODE = Path("/usr/local/lib/hermes-config-manager")
UNIT = Path("/etc/systemd/system/hermes-config-manager.service")
SERVICE = UNIT.name
PYTHON = "/usr/bin/python3"

# Exit before the Nth durable write or storage switch, as a power loss would.
CRASH = """
import os, sys
sys.path.insert(0, sys.argv[1])
from hcm import managed_backup, managed_guard, managed_service
from pathlib import Path
limit, count = int(sys.argv[2]), 0
def interrupt(module, name):
    original = getattr(module, name)
    def replacement(*args, **kwargs):
        global count
        count += 1
        if count == limit:
            os._exit(73)
        return original(*args, **kwargs)
    setattr(module, name, replacement)
interrupt(managed_guard, "durable_record")
managed_backup.durable_record = managed_guard.durable_record
interrupt(managed_backup, "exchange_generation")
for name in ("move_record", "exchange", "sync_state"):
    interrupt(managed_service, name)
managed_service.maintain(sys.argv[3], update=sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4] not in {"backup", "delete"} \\
    else managed_service.uninstall(sys.argv[3], sys.argv[4])
"""
STATUS = """
import json, secrets, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hcm.managed_files import FileClient
with FileClient(Path(sys.argv[2])).request("GET", "/status?store=library&path=", secrets.token_urlsafe(32)) as response:
    print(json.dumps(json.load(response)))
"""


class Lifecycle:
    def __init__(self, owner, package):
        assert os.geteuid() == 0
        self.owner = pwd.getpwnam(owner)
        self.package = package
        self.state = Path(self.owner.pw_dir) / ".local/state/hermes-config-manager"
        self.env = {**os.environ, "SUDO_UID": str(self.owner.pw_uid)}
        self.volumes = Path(self.docker("info", "--format", "{{.DockerRootDir}}").strip()) / "volumes"
        # A second compatible build makes every service update a real package change.
        self.other = package.with_name(package.name + "-other")
        shutil.rmtree(self.other, ignore_errors=True)
        shutil.copytree(package, self.other)
        with (self.other / "hcm/managed_guard.py").open("a") as module:
            module.write("\n# disposable alternative build\n")
        sys.path.insert(0, str(package))
        from hcm import managed_backup, managed_guard, managed_runtime, managed_service
        self.backup, self.guard, self.runtime, self.service = managed_backup, managed_guard, managed_runtime, managed_service

    def docker(self, *args):
        return subprocess.run(["docker", *args], check=True, text=True, capture_output=True).stdout

    def call(self, *args, package=None, failure=None):
        entry = (package or self.package) / "hcm/managed_service.py"
        result = subprocess.run([PYTHON, "-I", str(entry), *map(str, args)], env=self.env, text=True,
                                capture_output=True, timeout=1200)
        if failure:
            assert result.returncode and f"HCM-FAILURE:{failure}\n" in result.stderr, (args[0], failure, result.returncode, result.stderr)
        else:
            assert result.returncode == 0, (args[0], result.returncode, result.stderr)
        return result.stdout

    def crash(self, event, reference, target, package):
        result = subprocess.run([PYTHON, "-I", "-c", CRASH, str(package), str(event), reference, target],
                                env=self.env, text=True, capture_output=True, timeout=1200)
        assert result.returncode in (0, 73), result.stderr
        return result.returncode == 73

    def status(self):
        for _ in range(60):
            result = subprocess.run(["runuser", "-u", self.owner.pw_name, "--", PYTHON, "-I", "-c", STATUS,
                                     str(self.package), str(self.state)], text=True, capture_output=True, timeout=60)
            if result.returncode == 0:
                value = json.loads(result.stdout)
                if value.get("reference") and all(set(row["profiles"]) == set(row["assigned"]) for row in value["environments"]):
                    return value
            subprocess.run(["sleep", "1"], check=True)
        raise AssertionError("The service did not report verified, assigned profiles.")

    def records(self):
        return json.loads(self.call("inspect-recovery"))

    def active(self):
        return subprocess.run(["systemctl", "is-active", "--quiet", SERVICE]).returncode == 0

    def home(self, name):
        return self.volumes / f"hcm-{name}-home/_data"

    def homes(self):
        return [self.backup.home_digest(self.home(name)) for name in ("cloud", "local")]

    def documents(self):
        result = {}
        for volume in ("hcm-cloud-library", "hcm-local-safe"):
            root = self.volumes / volume / "_data/files"
            result[volume] = root.stat().st_ino
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    result[str(path)] = path.read_bytes()
        return result

    def seed(self):
        agent = self.runtime.AGENT
        for name in ("cloud", "local"):
            root = self.home(name)
            (root / "profiles/writer").mkdir(parents=True, exist_ok=True)
            (root / ".env").write_text(f"SYNTHETIC_KEY={name}\n")
            (root / "profiles/writer/.note").write_text("hidden " + name)
            (root / "outside-link").unlink(missing_ok=True)
            (root / "outside-link").symlink_to("/etc/passwd")
            (root / "same").unlink(missing_ok=True)
            os.link(root / ".env", root / "same")
            for path in (root / "profiles", root / "profiles/writer", root / ".env", root / "profiles/writer/.note", root / "outside-link"):
                os.chown(path, *agent, follow_symlinks=False)
            for path in (root / "profiles", root / "profiles/writer"):
                path.chmod(0o700)
            os.utime(root / ".env", ns=(1, 1_577_934_245_123_456_789))

    def backups(self):
        folder = PROTECTED / "backups"
        return {path.name for path in folder.iterdir()} if folder.exists() else set()

    def leftovers(self):
        for volume in ("hcm-cloud-home", "hcm-local-home", "hcm-library-copy"):
            for mark, copied in (("a", True), ("b", False)):
                wrapper = self.volumes / volume / (".hcm-" + mark * 32)
                wrapper.mkdir(mode=0o700, exist_ok=True)
                if copied and not (wrapper / "generation").exists():
                    subprocess.run(["cp", "-a", self.volumes / volume / "_data", wrapper / "generation"], check=True)

    def removed(self):
        names = self.docker("volume", "ls", "--format", "{{.Name}}").split()
        for volume in ("hcm-cloud-home", "hcm-local-home", "hcm-library-copy"):
            assert volume not in names and not (self.volumes / volume).exists(), volume
        containers = self.docker("container", "ls", "--all", "--format", "{{.Names}}").split()
        assert not [name for name in containers if name.startswith("hcm-")], containers
        assert not UNIT.exists() and not (CODE / "hcm/managed_service.py").exists()

    def reinstall(self, choice):
        self.call("reinstall", self.state, "--choice", choice, "--reference", self.records()["reference"])
        status = self.status()
        assert not status["folderIssue"]
        assert all(row["dispatch"] == [] and not row["running"] for row in status["environments"])
        return status

    def installed(self, package):
        return (CODE / "hcm/managed_guard.py").read_bytes() == (package / "hcm/managed_guard.py").read_bytes()

    def update_target(self):
        target = self.other if self.installed(self.package) else self.package
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from hcm import managed_guard as g, managed_service as s; "
                "print(g.reference(s.digests(s.payload())))")
        digest = subprocess.run([PYTHON, "-I", "-c", code, str(target)], check=True, text=True, capture_output=True).stdout.strip()
        return target, digest, self.guard.reference(self.guard.private_record(PROTECTED / "boundary.json"))

    def no_update_remains(self):
        assert not [path for path in (PROTECTED / "backups").iterdir() if path.name.startswith(("update-2", ".partial-"))]
        assert not list(PROTECTED.glob("update-*.json")) and not (PROTECTED / "pending-policy.json").exists()
        assert not list(CODE.glob(".service-*"))

    def removal(self):
        """R4-R8: refusals, both choices, leftovers and interruptions."""
        self.leftovers()
        image = self.docker("inspect", "--format", "{{.Image}}", "hcm-cloud-hermes").strip()
        unrelated = "hcm-test-unrelated"
        self.docker("volume", "create", unrelated)
        (self.volumes / unrelated / "_data/keep").write_text("keep")
        documents, homes = self.documents(), self.homes()
        self.docker("create", "--name", "hcm-test-holder", "--volume", "hcm-cloud-home:/data", image, "true")
        assert self.status()["uninstall"]["reference"] is None
        self.docker("rm", "hcm-test-holder")
        review = self.status()["uninstall"]
        self.call("remove-managed", "0" * 64, "--mode", "delete", package=CODE, failure="removal-changed")
        assert self.active() and self.homes() == homes
        permanent = self.backups()

        self.call("remove-managed", review["reference"], "--mode", "delete", package=CODE)
        self.removed()
        assert self.documents() == documents and (self.volumes / unrelated / "_data/keep").read_text() == "keep"
        assert self.backups() == permanent
        self.call("install", self.state, failure="recovery-changed")
        self.reinstall("fresh")
        assert not (self.home("cloud") / ".env").exists() and self.documents() == documents
        print("PASS deletion removed every eligible generation and runtime, kept documents and reinstalled fresh", flush=True)

        for mode, events in (("delete", (2, 4, 14, 17)), ("backup", (3, 12))):
            for event in events:
                self.seed()
                reference = self.status()["uninstall"]["reference"]
                homes, documents = self.homes(), self.documents()
                assert self.crash(event, reference, mode, CODE), (mode, event)
                found = self.records()
                assert subprocess.run(["systemctl", "start", SERVICE], capture_output=True).returncode, "started while incomplete"
                subprocess.run(["systemctl", "stop", SERVICE], check=True)
                other = "backup" if mode == "delete" else "delete"
                self.call("resume-removal", found["reference"], "--mode", other, failure="recovery-changed")
                if found["state"] == "unstarted":
                    self.call("resume-removal", found["reference"], "--mode", mode, failure="removal-unstarted")
                    assert self.homes() == homes
                    subprocess.run(["systemctl", "reset-failed", SERVICE], check=False)
                    subprocess.run(["systemctl", "start", SERVICE], check=True, timeout=190)
                    continue
                assert found["state"] == "removing" and found["remaining"], found
                self.call("resume-removal", found["reference"], "--mode", mode)
                self.removed()
                assert self.documents() == documents
                self.reinstall("fresh" if mode == "delete" else self.records()["archives"][0]["id"])
                assert mode == "delete" or self.homes() == homes
        print("PASS interrupted uninstalls stayed blocked and resumed only their recorded work", flush=True)
        self.docker("volume", "rm", unrelated)

    def restoration(self):
        """R4-R7: many ZIPs, exact restore, newer documents and refused archives."""
        self.seed()
        self.status()
        homes = self.homes()
        config = self.service.owner_configuration()
        roots = {name + "-home": self.home(name) for name in ("cloud", "local")}
        binding = self.service.archive_binding(config)

        def archive(**changes):
            target = self.backup.reserve_archive(PROTECTED, "uninstall")
            return self.backup.create_archive(PROTECTED, target, roots, {**binding, **changes})["id"]

        first = archive()
        foreign = archive(installation="f" * 32)
        (self.home("cloud") / "later").write_text("later")
        for _ in range(12):
            archive()
        self.call("remove-managed", self.status()["uninstall"]["reference"], "--mode", "backup", package=CODE)
        self.removed()
        safe = self.volumes / "hcm-local-safe/_data/files/newer.txt"
        safe.write_text("added after the backup")
        os.chown(safe, *self.runtime.AGENT)
        documents = self.documents()
        found = self.records()
        assert sum(row["compatible"] for row in found["archives"]) >= 14
        self.call("reinstall", self.state, "--choice", foreign, "--reference", found["reference"], failure="archive-rejected")
        damaged = next((PROTECTED / "backups").glob(f"hermes-*-{found['archives'][0]['id']}.zip"))
        with damaged.open("r+b") as stream:
            stream.seek(damaged.stat().st_size // 2)
            byte = stream.read(1)
            stream.seek(-1, os.SEEK_CUR)
            stream.write(bytes([byte[0] ^ 1]))
        self.call("reinstall", self.state, "--choice", found["archives"][0]["id"], "--reference", found["reference"], failure="archive-rejected")
        self.removed()
        self.reinstall(first)
        assert self.homes() == homes and self.documents() == documents
        assert (self.home("cloud") / ".env").stat().st_ino == (self.home("cloud") / "same").stat().st_ino
        assert len(self.status()["uninstall"]["archives"]) == len(found["archives"])
        print("PASS restored the chosen older ZIP exactly, kept newer documents and refused damaged or foreign ZIPs", flush=True)

    def updates(self):
        """R7-R8: automatic restore, rollback, retained recovery data and cleanup."""
        self.seed()
        self.status()
        homes, documents = self.homes(), self.documents()
        similar = PROTECTED / "backups/update-similar.zip"
        similar.write_text("unrelated")
        kept = self.backups()
        inode = self.home("cloud").stat().st_ino
        target, digest, reference = self.update_target()
        self.call("update", reference, "--digest", digest, package=target)
        assert self.installed(target) and self.homes() == homes and self.documents() == documents
        assert self.home("cloud").stat().st_ino != inode
        assert self.backups() == kept
        self.no_update_remains()
        assert not self.status()["folderIssue"]
        print("PASS service update restored both homes on the new version without a full snapshot", flush=True)

        for event in (3, 6, 9, 12, 14, 16):
            previous = self.package if self.installed(self.package) else self.other
            target, digest, reference = self.update_target()
            assert self.crash(event, reference, digest, target), event
            found = self.records()
            assert found["state"] == "update", (event, found["state"])
            if (PROTECTED / "pending-policy.json").exists():
                assert subprocess.run(["systemctl", "start", SERVICE], capture_output=True).returncode
            self.call("recover-update", "0" * 64, failure="recovery-changed")
            if event == 12:
                name = next(path for path in (PROTECTED / "backups").glob("update-2*.zip"))
                original = name.read_bytes()
                with name.open("r+b") as stream:
                    stream.write(b"damaged")
                self.call("recover-update", self.records()["reference"], failure="update-interrupted")
                assert name.exists() and list(CODE.glob(".service-*")) and not self.active()
                with name.open("r+b") as stream:
                    stream.write(original)
            self.call("recover-update", self.records()["reference"])
            assert self.installed(previous) and self.active(), event
            assert self.homes() == homes and self.documents() == documents
            self.no_update_remains()
        print("PASS interrupted updates restored the previous version and data, and kept evidence on failure", flush=True)

        target, digest, reference = self.update_target()
        assert self.crash(12, reference, digest, target)
        self.call("uninstall-update", self.records()["reference"], "--mode", "delete")
        self.removed()
        self.no_update_remains()
        assert self.documents() == documents and similar.read_text() == "unrelated"
        assert self.backups() == kept
        self.reinstall("fresh")
        print("PASS a cancelled update was deleted with only its own temporary ZIP", flush=True)
        similar.unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.add_argument("owner")
    parser.add_argument("package", type=Path)
    arguments = parser.parse_args()
    lifecycle = Lifecycle(arguments.owner, arguments.package.resolve(strict=True))
    lifecycle.removal()
    lifecycle.restoration()
    lifecycle.updates()
    assert lifecycle.installed(lifecycle.package)
