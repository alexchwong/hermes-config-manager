"""Uninstall, reinstall and update recovery against a disposable installed service.

Every scenario uses synthetic data, real Docker volumes and the packaged entry point.
"""
import argparse
import itertools
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import sys
import time
import zipfile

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
if sys.argv[2] == "retirement":
    original = managed_guard.durable_record
    def interrupt_retirement(path, record, *args, **kwargs):
        original(path, record, *args, **kwargs)
        if path == managed_service.MODEL_ROUTE and "retired" in record:
            os._exit(73)
    managed_guard.durable_record = interrupt_retirement
elif sys.argv[2] == "activation":
    managed_service.start_after_review = lambda: os._exit(73)
else:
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
CUT_PREPARATION = """
import os, runpy, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]).parent.parent))
from hcm import managed_runtime
prepare = managed_runtime.ManagedDocker.prepare
def cut(*args, **kwargs):
    prepare(*args, **kwargs)
    os._exit(73)
managed_runtime.ManagedDocker.prepare = cut
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name="__main__")
"""

RESTORE_FOLDER = """
import io, json, secrets, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hcm.managed_files import FileClient
client = FileClient(Path(sys.argv[2]))
session = secrets.token_urlsafe(32)
request = {"action": "restore", "target": sys.argv[4]}
for step in range(2):
    body = json.dumps(request).encode()
    with client.request("POST", "/folder?store=" + sys.argv[3] + "&path=retired", session,
                        body=io.BytesIO(body), length=len(body)) as response:
        assert response.status == 200, (step, response.status)
        result = json.load(response)
    if step == 0:
        request["approval"] = result["approval"]
    else:
        assert result["completed"]
"""


def seed_schedule(runtime):
    # Generate the real database using the same pin. No source mount or account.
    code = """
import sys
from pathlib import Path
sys.path.insert(0, "/opt/hermes")
from cron.jobs import create_job, JOBS_FILE
home = Path("/opt/data")
(home / "scripts").mkdir(exist_ok=True)
(home / "scripts/imported.py").touch()
job = create_job(prompt="", schedule="every 1m", script="imported.py", no_agent=True, deliver="local")
assert job["enabled"] and JOBS_FILE == home / "cron/jobs.json"
print("DATABASE" + JOBS_FILE.read_bytes().hex())
"""
    data = runtime.run_engine("run", "--rm", "--pull", "never", "--network", "none", "--read-only",
                              "--user", "10000:10000", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                              "--tmpfs", "/opt/data:uid=10000,gid=10000,mode=0700", "--tmpfs", "/tmp",
                              "--env", "HOME=/opt/data", "--entrypoint", "/opt/hermes/.venv/bin/python",
                              runtime.IMAGE, "-I", "-c", code, timeout=60)
    row, = [line for line in data.decode().splitlines() if line.startswith("DATABASE")]
    return bytes.fromhex(row[8:])


def independent_source(parent, archive):
    """Produce only a portable ZIP, with neither Docker volumes nor installed owner metadata."""
    from contextlib import ExitStack
    from hcm import managed_backup, managed_folders, managed_guard, managed_runtime, store_files

    def reference(*parts):
        return managed_guard.reference(parts)

    stores, profiles, assignments = {}, {}, {}
    roots = {source: parent / source for source in managed_backup.PORTABLE_SOURCES}
    for path in roots.values():
        path.mkdir(mode=0o700)
    database = seed_schedule(managed_runtime)
    with ExitStack() as stack:
        for store, role in managed_folders.ROLES.items():
            home, folder = roots[role + "-home"], roots[store]
            (home / "clean-marker").write_text(role)
            for folder_name in ("cron", "scripts", "skills/transfer", "plugins/transfer", "hooks/transfer"):
                (home / folder_name).mkdir(parents=True)
            (home / "cron/jobs.json").write_bytes(database)
            for name in ("imported", "control"):
                (home / "scripts" / (name + ".py")).write_text(
                    f"from pathlib import Path\nPath('/opt/data/ran-{name}').touch()\n")
            (home / "skills/transfer/SKILL.md").write_text("# Synthetic transfer")
            for control in ("hooks", "plugins"):
                (home / control / "transfer/probe.txt").write_text(role)
            (home / "auth.json").write_text("synthetic-secret")
            (folder / "default").mkdir(mode=0o700)
            (folder / "default/clean-marker").write_text(store)
            (folder / "retired").mkdir(mode=0o700)
            (folder / "retired/only-copy").write_text(store)
            for tree in (home, folder):
                for child in [tree, *tree.rglob("*")]:
                    os.chown(child, *managed_runtime.AGENT)
            private = parent / (store + "-private")
            private.mkdir(mode=0o700)
            files, stage = [stack.enter_context(managed_runtime.descriptor(path, managed_runtime.DIRECTORY))
                            for path in (folder, private)]
            stores[store] = store_files.StoreFiles(files, stage)
            path = folder / "retired"
            item = {"path": "retired", "sourceRef": reference("source", "retired", store_files.signature(path.stat()))}
            managed_folders.save_zip(stores[store], item, reference)
            shutil.rmtree(path)
            profiles[role] = {"default": managed_backup.identity(home)}
            assignments[role + "/default"] = {"profile": profiles[role]["default"],
                                               "folder": managed_backup.identity(folder / "default")}
        with archive.open("xb") as output:
            managed_backup.portable_zip(output, roots, profiles, stores, assignments, parent)


# Interrupt the child after the third actual rename, before checkpointing it.
# Only the disposable harness injects this. No production fault switch or modified installed files.
CUT_SWITCH = """
import os, runpy, subprocess, sys
child = """
CUT_SWITCH += repr("""
import os, runpy, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]).parent.parent))
from hcm import managed_backup
exchange = managed_backup.exchange_generation
count = 0
def stop(*args, **kwargs):
    global count
    exchange(*args, **kwargs)
    count += 1
    if count == 3:
        os._exit(73)
managed_backup.exchange_generation = stop
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name="__main__")
""")
CUT_SWITCH += """
run = subprocess.run
def handoff(args, *rest, **kwargs):
    if isinstance(args, list) and args[3:4] == ["portable-handoff"]:
        try:
            run([*args[:2], "-c", child, *args[2:]], *rest, **kwargs)
        except subprocess.CalledProcessError as error:
            if error.returncode == 73:
                os._exit(73)
            raise
        raise AssertionError("Did not interrupt a real exchange")
    return run(args, *rest, **kwargs)
subprocess.run = handoff
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name="__main__")
"""
# Replace one protected step with a failure, then run the reviewed operation.
FAIL = """
import sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from hcm import managed_backup, managed_runtime, managed_service, protected_engine
if sys.argv[2] in ("unlink", "unlinked"):
    remove = managed_backup.remove_archive
    def refuse(*args, **kwargs):
        if sys.argv[2] == "unlinked":
            remove(*args, **kwargs)
        raise OSError(5, "synthetic unlink failure")
    managed_backup.remove_archive = refuse
    run = lambda: managed_service.maintain(sys.argv[3], update=sys.argv[4])
elif sys.argv[2] == "restore":
    def refuse(*args, **kwargs):
        # The new package must already be in place when the restore starts.
        installed = (managed_service.CODE / "hcm/managed_guard.py").read_bytes()
        assert installed == (Path(sys.argv[1]) / "hcm/managed_guard.py").read_bytes()
        raise OSError(5, "synthetic restore failure")
    managed_backup.restore_homes = refuse
    run = lambda: managed_service.maintain(sys.argv[3], update=sys.argv[4])
elif sys.argv[2] == "backup":
    write = managed_backup.write_archive
    def refuse(*args, **kwargs):
        write(*args, **kwargs)
        raise OSError(28, "synthetic full disk")
    managed_backup.write_archive = refuse
    run = lambda: managed_service.uninstall(sys.argv[3], sys.argv[4])
else:
    managed_runtime.ManagedDocker.volume_gone = lambda *args, **kwargs: False
    run = lambda: managed_service.uninstall(sys.argv[3], sys.argv[4])
try:
    run()
except protected_engine.EngineRefused as error:
    print(error.code)
"""
STATUS = """
import json, secrets, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hcm.managed_files import FileClient
with FileClient(Path(sys.argv[2])).request("GET", "/status?store=library&path=", secrets.token_urlsafe(32)) as response:
    print(json.dumps(json.load(response)))
"""
VERIFY_GATE = """
import socket, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hcm.managed_desktop import LOCAL_PROTOCOL, SOCKET, line, reply
from hcm.managed_files import owner_token
key = owner_token(Path(sys.argv[2]))
for operation in ("open", "test-local", "restart"):
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(10)
        connection.connect(str(SOCKET))
        reply(connection, {"role": "local", "operation": operation, "key": key,
                           "actionReference": "0" * 64, "localProtocol": LOCAL_PROTOCOL})
        result = line(connection)
        assert "service update" in result.get("error", ""), (operation, result)
"""


class Lifecycle:
    def __init__(self, owner, package):
        assert os.geteuid() == 0
        self.owner = pwd.getpwnam(owner)
        self.package = package
        self.state = Path(self.owner.pw_dir) / ".local/state/hermes-config-manager"
        self.env = {**os.environ, "SUDO_UID": str(self.owner.pw_uid)}
        self.volumes = Path(self.docker("info", "--format", "{{.DockerRootDir}}").strip()) / "volumes"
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

    def status(self, *, require_assignments=True):
        for _ in range(60):
            result = subprocess.run(["runuser", "-u", self.owner.pw_name, "--", PYTHON, "-I", "-c", STATUS,
                                     str(self.package), str(self.state)], text=True, capture_output=True, timeout=60)
            if result.returncode == 0:
                value = json.loads(result.stdout)
                assigned = not require_assignments or all(
                    set(row["profiles"]) == set(row.get("assigned", [])) for row in value["environments"])
                if value.get("reference") and assigned:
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
        return target, *self.update_review(target)

    def update_review(self, target):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from hcm import managed_guard as g, managed_service as s; "
                "print(g.reference(s.digests(s.payload())))")
        digest = subprocess.run([PYTHON, "-I", "-c", code, str(target)], check=True, text=True, capture_output=True).stdout.strip()
        return digest, self.guard.reference(self.guard.private_record(PROTECTED / "boundary.json"))

    def policies(self):
        return {str(path.relative_to(PROTECTED)): path.read_bytes()
                for path in sorted((PROTECTED / "policy").rglob("*")) if path.is_file()}

    def no_update_remains(self):
        assert not [path for path in (PROTECTED / "backups").iterdir() if path.name.startswith(("update-2", ".partial-"))]
        assert not list(PROTECTED.glob("update-*.json")) and not (PROTECTED / "pending-policy.json").exists()
        assert not list(CODE.glob(".service-*"))

    def injected(self, kind, *args, package=None):
        result = subprocess.run([PYTHON, "-I", "-c", FAIL, str(package or CODE), kind, *args],
                                env=self.env, text=True, capture_output=True, timeout=1200)
        assert result.returncode == 0, result.stderr
        return result.stdout.split()[-1]

    def refused(self, reference, label, env=None, compare=True):
        """A refused uninstall removes nothing, whatever stopped it."""
        homes = self.homes() if compare else None
        result = subprocess.run([PYTHON, "-I", str(CODE / "hcm/managed_service.py"), "remove-managed", reference,
                                 "--mode", "delete"], env=env or self.env, text=True, capture_output=True, timeout=1200)
        assert result.returncode, (label, "was accepted")
        assert (not compare or self.homes() == homes) and not (PROTECTED / "retained.json").exists(), label
        code = [line.split(":", 1)[1] for line in result.stderr.splitlines() if line.startswith("HCM-FAILURE:")]
        print("  refused " + label + ": " + (code[0] if code else "no failure code"), flush=True)

    def restart(self):
        subprocess.run(["systemctl", "reset-failed", SERVICE], check=False)
        subprocess.run(["systemctl", "restart", SERVICE], check=True, timeout=190)

    def refusals(self):
        """C2-C5: owner, incident, pending work, mounts, swapped roots and open files."""
        self.seed()
        reference = self.status()["uninstall"]["reference"]
        other = pwd.getpwnam("nobody")
        self.refused(reference, "another owner", env={**self.env, "SUDO_UID": str(other.pw_uid)})
        assert self.active()
        for name, label in (("incident.json", "an incident"), ("pending-policy.json", "unrelated pending work")):
            record = PROTECTED / name
            assert not record.exists()
            record.write_text("{}\n")
            record.chmod(0o600)
            try:
                self.refused(reference, label)
            finally:
                record.unlink()
        self.restart()

        reference = self.status()["uninstall"]["reference"]
        outside = Path("/var/tmp/hcm-nested-source")
        outside.mkdir(exist_ok=True)
        (outside / "keep").write_text("keep")
        nested = self.home("cloud") / "nested"
        nested.mkdir(exist_ok=True)
        os.chown(nested, *self.runtime.AGENT)
        homes = self.homes()
        # The running service treats this as an incident, so test the uninstall's own check.
        subprocess.run(["systemctl", "stop", SERVICE], check=True)
        subprocess.run(["mount", "--bind", str(outside), str(nested)], check=True)
        try:
            self.refused(reference, "a nested mount", compare=False)
        finally:
            subprocess.run(["umount", str(nested)], check=True)
        assert self.homes() == homes
        nested.rmdir()
        assert (outside / "keep").read_text() == "keep"
        self.restart()

        reference = self.status()["uninstall"]["reference"]
        root = self.home("local")
        subprocess.run(["systemctl", "stop", SERVICE], check=True)
        aside = root.with_name("_data-aside")
        root.rename(aside)
        root.mkdir(mode=0o700)
        try:
            result = subprocess.run([PYTHON, "-I", str(CODE / "hcm/managed_service.py"), "remove-managed", reference,
                                     "--mode", "delete"], env=self.env, text=True, capture_output=True, timeout=1200)
            assert result.returncode and aside.is_dir() and not (PROTECTED / "retained.json").exists()
        finally:
            root.rmdir()
            aside.rename(root)
        self.restart()

        reference = self.status()["uninstall"]["reference"]
        with (self.home("local") / ".env").open():
            self.refused(reference, "an open file")
        self.restart()
        self.status()
        print("PASS refused uninstalls kept both homes", flush=True)

    def adopted(self, guides):
        """Create named profiles and require each to use its own store folder."""
        for name in ("cloud", "local"):
            for path in (self.home(name) / "profiles", self.home(name) / "profiles/writer"):
                path.mkdir(mode=0o700, exist_ok=True)
                os.chown(path, *self.runtime.AGENT)
        for _ in range(60):
            status = self.status()
            if all({"default", "writer"} <= set(row["assigned"]) for row in status["environments"]):
                break
            time.sleep(1)
        assert not status["folderIssue"]
        assert all({"default", "writer"} <= set(row["assigned"]) and row["dispatch"] == []
                   for row in status["environments"]), status
        assert all(guide.read_text() == "kept " + str(guide) for guide in guides)
        copy = list((self.volumes / "hcm-library-copy/_data").rglob("kept.md"))
        assert copy and all("hcm-cloud-library" in path.read_text() for path in copy), copy

    def seed_documents(self):
        self.seed()
        status = self.status()
        assert all({"default", "writer"} <= set(row["assigned"]) for row in status["environments"]), status
        guides = []
        for volume in ("hcm-cloud-library", "hcm-local-safe"):
            for profile in ("default", "writer"):
                guide = self.volumes / volume / "_data/files" / profile / "kept.md"
                guide.write_text("kept " + str(guide))
                os.chown(guide, *self.runtime.AGENT)
                guides.append(guide)
        assert all(guide.read_text() == "kept " + str(guide) for guide in guides)
        return guides

    def profiles(self):
        """R6: default and named profiles adopt their own folders, fresh or restored."""
        guides = self.seed_documents()
        for mode in ("delete", "backup"):
            self.call("remove-managed", self.status()["uninstall"]["reference"], "--mode", mode, package=CODE)
            self.reinstall("fresh" if mode == "delete" else self.records()["archives"][0]["id"])
            self.adopted(guides)
        print("PASS fresh and restored profiles adopted their own folders with dispatch off", flush=True)

    def incomplete_removal(self):
        """Docker reporting leftovers must never count as removal."""
        self.seed()
        reference = self.status()["uninstall"]["reference"]
        documents = self.documents()
        assert self.injected("leftover", reference, "delete") == "removal-leftover"
        found = self.records()
        assert found["state"] == "removing" and found["remaining"], found
        self.call("reinstall", self.state, "--choice", "fresh", "--reference", found["reference"], failure="recovery-changed")
        # A new volume under a removed name must never widen the reviewed removal.
        gone = [name for name in ("hcm-cloud-home", "hcm-local-home", "hcm-library-copy")
                if name not in self.docker("volume", "ls", "--format", "{{.Name}}").split()]
        if gone:
            self.docker("volume", "create", gone[0])
            (self.volumes / gone[0] / "_data/theirs").write_text("theirs")
            result = subprocess.run([PYTHON, "-I", str(self.package / "hcm/managed_service.py"), "resume-removal",
                                     found["reference"], "--mode", "delete"], env=self.env, capture_output=True, timeout=1200)
            assert result.returncode and (self.volumes / gone[0] / "_data/theirs").read_text() == "theirs"
            self.docker("volume", "rm", gone[0])
            found = self.records()
        self.call("resume-removal", found["reference"], "--mode", "delete")
        self.removed()
        assert self.documents() == documents
        self.reinstall("fresh")
        print("PASS leftover storage kept the uninstall incomplete until verified", flush=True)

    def archived_runtime(self):
        """A stopped runtime left by an image migration must be removed with the rest."""
        current = json.loads(self.docker("inspect", "hcm-cloud-hermes"))[0]
        name = "hcm-previous-" + "c" * 32 + "-cloud"
        mounts = []
        for entry in current["Mounts"]:
            source = entry["Name"] if entry["Type"] == "volume" else entry["Source"]
            mounts += ["--mount", f"type={entry['Type']},src={source},dst={entry['Destination']}"
                       + ("" if entry["RW"] else ",readonly")]
        labels = [f"--label={key}={value}" for key, value in current["Config"]["Labels"].items()]
        self.docker("create", "--name", name, *labels, *mounts, current["Config"]["Image"], "true")

    def failed_backup(self):
        """A backup that cannot be completed removes nothing."""
        self.seed()
        reference = self.status()["uninstall"]["reference"]
        homes, kept = self.homes(), self.backups()
        assert self.injected("backup", reference, "backup") == "removal-unstarted"
        assert self.homes() == homes and self.backups() == kept and not (PROTECTED / "retained.json").exists()
        self.restart()
        self.status()
        print("PASS a failed backup kept both homes and allowed a restart", flush=True)

    def interface(self):
        """C1: both choices through the packaged Components page."""
        from playwright.sync_api import expect, sync_playwright

        launcher = self.package / "hermes-config-manager"
        app = subprocess.Popen(["runuser", "-u", self.owner.pw_name, "--", "env", "HCM_UI=preserved", "DISPLAY=" + os.environ.get("DISPLAY", ":99"),
                                str(launcher), "--no-open"], stdout=subprocess.PIPE, text=True)
        try:
            address = next(line.strip() for line in app.stdout if line.startswith("http://127.0.0.1:"))
            with sync_playwright() as playwright, playwright.chromium.launch(executable_path=shutil.which("chromium")) as browser:
                for mode, label in (("delete", "Uninstall and delete data"), ("backup", "Uninstall and back up data")):
                    self.seed()
                    self.status()
                    homes, documents, kept = self.homes(), self.documents(), self.backups()
                    page = browser.new_page()
                    page.set_default_timeout(60000)

                    def button(name):
                        return page.get_by_role("button", name=name, exact=True)

                    def review():
                        page.goto(address)
                        button("Components").click()
                        page.locator(".hc-list button").filter(has_text="Managed Hermes").first.click()
                        button("Uninstall both environments").click()
                        try:
                            expect(button("Uninstall and back up data")).to_be_visible(timeout=60000)
                        except AssertionError:
                            print("Page messages:", page.locator(".hc-error, .hc-banner, .hc-progress").all_inner_texts(), flush=True)
                            raise

                    review()
                    button("Uninstall and delete data").click()
                    button("Cancel").click()
                    expect(page.get_by_role("alertdialog")).to_have_count(0)
                    assert self.active() and self.homes() == homes and self.backups() == kept
                    review()
                    before = set(self.state.glob("privilege-*.json"))
                    button(label).click()
                    if mode == "delete":
                        assert set(self.state.glob("privilege-*.json")) == before, "the first click started work"
                        button("Delete permanently").click()
                    for _ in range(100):
                        created = set(self.state.glob("privilege-*.json")) - before
                        if created:
                            break
                        time.sleep(.2)
                    assert created, "no protected plan was created"
                    record = created.pop()
                    action = json.loads(record.read_text())["plan"]["actions"][0]
                    assert action[-2:] == ["--mode", mode] and self.homes() == homes, action
                    # The test host has no sudo password for this owner. Run the exact reviewed action.
                    subprocess.run(["pkill", "-f", record.stem.removeprefix("privilege-")], check=False)
                    page.close()
                    subprocess.run(action, env=self.env, check=True, timeout=1200)
                    self.removed()
                    assert self.documents() == documents
                    added = self.backups() - kept
                    assert bool(added) == (mode == "backup"), added
                    archives = self.records()["archives"]
                    self.reinstall(archives[0]["id"] if mode == "backup" else "fresh")
                    assert mode == "delete" or self.homes() == homes
        finally:
            app.terminate()
            app.wait(timeout=30)
        print("PASS both uninstall choices ran from Components and Cancel changed nothing", flush=True)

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
        self.archived_runtime()
        review = self.status()["uninstall"]
        assert review["archivedRuntimes"] == 1, review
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

        # WSL2 runners are several times slower. Ubuntu covers every point.
        sampled = "microsoft" in os.uname().release.lower()
        for mode, events in (("delete", (2, 4, 14, 17, 22) if sampled else itertools.count(1)), ("backup", (3, 12))):
            for event in events:
                self.seed()
                reference = self.status()["uninstall"]["reference"]
                homes, documents = self.homes(), self.documents()
                if not self.crash(event, reference, mode, CODE):
                    assert mode == "delete" and event > 10, (mode, event)
                    self.removed()
                    self.reinstall("fresh")
                    print(f"  deletion completed before interruption point {event}", flush=True)
                    break
                if not (PROTECTED / "retained.json").exists():
                    # Lost before the intent was recorded: nothing changed and nothing is blocked.
                    assert self.homes() == homes
                    self.restart()
                    continue
                found = self.records()
                assert subprocess.run(["systemctl", "start", SERVICE], capture_output=True).returncode, "started while incomplete"
                if found["state"] == "removed":
                    self.removed()
                    self.reinstall("fresh" if mode == "delete" else found["archives"][0]["id"])
                    continue
                # The unit file can already be gone, which systemctl reports as an error.
                subprocess.run(["systemctl", "stop", SERVICE], check=False)
                other = "backup" if mode == "delete" else "delete"
                self.call("resume-removal", found["reference"], "--mode", other, failure="recovery-changed")
                if found["state"] == "unstarted":
                    self.call("resume-removal", found["reference"], "--mode", mode, failure="removal-unstarted")
                    assert self.homes() == homes
                    subprocess.run(["systemctl", "reset-failed", SERVICE], check=False)
                    subprocess.run(["systemctl", "start", SERVICE], check=True, timeout=190)
                    continue
                assert found["state"] == "removing", found
                if not found["remaining"]:
                    # Every step finished, but the final record was lost. Only that record is left.
                    steps = self.guard.private_record(PROTECTED / "retained.json")["steps"]
                    assert set(steps.values()) == {"done"}, steps
                self.call("resume-removal", found["reference"], "--mode", mode)
                self.removed()
                assert self.documents() == documents
                self.reinstall("fresh" if mode == "delete" else self.records()["archives"][0]["id"])
                assert mode == "delete" or self.homes() == homes
        print("PASS interrupted uninstalls stayed blocked and resumed only their recorded work", flush=True)
        assert self.documents() == documents
        assert (self.volumes / unrelated / "_data/keep").read_text() == "keep"
        self.docker("volume", "rm", unrelated)

    def archive(self, **changes):
        roots = {name + "-home": self.home(name) for name in ("cloud", "local")}
        binding = self.service.archive_binding(self.service.owner_configuration())
        target = self.backup.reserve_archive(PROTECTED, "uninstall")
        return self.backup.create_archive(PROTECTED, target, roots, {**binding, **changes})

    def approve_private(self, args, answers, source=None, *, cut=False, output=None):
        """Drive only a disposable synthetic operation. Keep the private disclosure out of logs."""
        import errno
        import pty
        import select
        import signal
        pid, fd = pty.fork()
        if not pid:
            if source:
                os.dup2(os.open(source, os.O_RDONLY), 0)
            if output:
                os.dup2(output.fileno(), 1)
            probe = CUT_PREPARATION if cut == "prepare" else CUT_SWITCH
            if cut == "prepared":
                probe = probe.replace('if isinstance(args, list) and args[3:4] == ["portable-handoff"]:',
                                      'if isinstance(args, list) and args[3:4] == ["portable-handoff"]:\n        os._exit(73)')
            if cut == "staging":
                probe = probe.replace("managed_backup.exchange_generation = stop",
                                      "managed_backup.stage_portable = lambda *args: os._exit(73)")
            prefix = ["-c", probe] if cut else []
            os.execve(PYTHON, [PYTHON, "-I", *prefix, str(self.package / "hcm/managed_service.py"), *map(str, args)], self.env)
        buffer = b""
        deadline = time.monotonic() + 1200
        try:
            while time.monotonic() < deadline:
                if not select.select([fd], [], [], 2)[0]:
                    continue
                try:
                    data = os.read(fd, 8192)
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise
                    break
                if not data:
                    break
                buffer = (buffer + data)[-16384:]
                if b"Type LIST to review every path" in buffer:
                    os.write(fd, b"SUMMARY\n")
                    buffer = b""
                elif b"Type MORE to review the next page." in buffer:
                    os.write(fd, b"MORE\n")
                    buffer = b""
                elif answers and answers[0] == "CONTROLS" and b"Alternatively type CONTROLS" in buffer:
                    os.write(fd, answers.pop(0).encode() + b"\n")
                    buffer = b""
                elif answers and ("Type " + answers[0] + " to proceed.").encode() in buffer:
                    os.write(fd, answers.pop(0).encode() + b"\n")
                    buffer = b""
            else:
                raise TimeoutError("Private terminal did not finish " + args[0])
            _, code = os.waitpid(pid, 0)
            pid = None
            # Emit only the public failure code, never the terminal or private review.
            result = os.waitstatus_to_exitcode(code)
            if result != (73 if cut else 0) or answers:
                failures = re.findall(rb"(?m)^HCM-FAILURE:([a-z-]{1,48})\r?$", buffer)
                journal = PROTECTED / self.service.DATA_JOURNAL
                phase = self.guard.private_record(journal).get("phase") if journal.exists() else None
                raise AssertionError((args[0], result, len(answers), failures, phase))
        finally:
            os.close(fd)
            if pid and not os.waitpid(pid, os.WNOHANG)[0]:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)

    def clean_restore(self):
        import tempfile
        assert not PROTECTED.exists() and not CODE.exists()
        from image_storage import preflight
        preflight()
        self.docker("image", "pull", self.runtime.IMAGE)
        with tempfile.TemporaryDirectory() as destination:
            archive = Path(destination) / "transfer.zip"
            with tempfile.TemporaryDirectory() as source:
                independent_source(Path(source), archive)
            assert not Path(source).exists()
            with archive.open("rb") as data:
                digest = self.backup.file_digest(data.fileno())
            operation = ["portable-restore", self.state]
            self.approve_private(operation, ["TRUST", "RESTORE"], archive, cut="prepare")
            assert not self.active() and self.records()["phase"] == "preparing"
            self.call("install", self.state, failure="setup-maintenance")
            self.approve_private(operation, ["TRUST", "RESTORE"], archive)
            status = self.status()
            assert not any(item["running"] for item in status["environments"])
            for store, role in self.service.managed_folders.ROLES.items():
                home = self.home(role)
                assert (home / "clean-marker").read_text() == role and not (home / "auth.json").exists()
                root = self.volumes / self.runtime.VOLUMES[store] / "_data"
                assert (root / "files/default/clean-marker").read_text() == store
                item, = (root / ".staging").glob("folder-retired-*.zip")
                subprocess.run(["runuser", "-u", self.owner.pw_name, "--", PYTHON, "-I", "-c", RESTORE_FOLDER,
                                self.package, self.state, store, item.name], check=True, timeout=60)
                assert (root / "files/retired/only-copy").read_text() == store
            with archive.open("rb") as data:
                assert self.backup.file_digest(data.fileno()) == digest
            assert self.records()["state"] == "installed" and not self.backups()

    def cancel_keep_review(self, reference):
        """Exercise the packaged default and leave the actual removal to the service test."""
        from playwright.sync_api import expect, sync_playwright

        launcher = self.package / "hermes-config-manager"
        app = subprocess.Popen(["runuser", "-u", self.owner.pw_name, "--", "env", "-u", "HCM_UI",
                                "DISPLAY=:99", str(launcher), "--no-open"], stdout=subprocess.PIPE, text=True)
        try:
            address = next(line.strip() for line in app.stdout if line.startswith("http://127.0.0.1:"))
            with sync_playwright() as pw, pw.chromium.launch(executable_path=shutil.which("chromium")) as browser:
                page = browser.new_page()
                page.set_default_timeout(60000)
                plans, applies = [], []

                def observe(request):
                    if request.url.endswith("/managed/plan"):
                        plans.append(request.post_data_json)
                    if request.url.endswith("/apply"):
                        applies.append(True)

                page.on("request", observe)
                # Keep release traffic outside this installed cancellation test.
                page.route("**/versions/check", lambda route: route.abort())
                page.goto(address)
                page.get_by_role("button", name="Remove Managed Hermes", exact=True).click()
                dialog = page.get_by_role("dialog")
                dialog.get_by_role("button", name="Cancel", exact=True).click()
                expect(dialog).to_have_count(0)
                expect(page.locator("#outcome")).to_contain_text("Cancelled")
                assert plans == [dict(operation="remove-managed", removalMode="keep", reference=reference)]
                assert not applies
        finally:
            app.terminate()
            app.wait(timeout=30)
        print("PASS packaged default keep review cancelled without apply", flush=True)

    def dispatch_round_trip(self):
        # Existing installation, original owner and a distinct Cloud profile.
        folder = self.home("cloud") / "profiles/reviewer"
        for path in (folder.parent, folder):
            path.mkdir(mode=0o700, exist_ok=True)
            os.chown(path, *self.runtime.AGENT)
        policies = self.service.policy_paths()
        expected = {role: [] for role in policies}
        for role, selected in (("cloud", ["reviewer"]), ("local", ["default"]), ("cloud", []),
                               ("local", []), ("cloud", ["reviewer"])):
            rows = {row["environment"]: row for row in self.status()["environments"]}
            unchanged = {key: path.read_bytes() for key, path in policies.items() if key != role}
            old = json.loads(policies[role].read_bytes())
            reference = rows[role]["dispatchReference"]
            self.call("dispatch", reference, "--environment", role, "--profiles", json.dumps(selected), package=CODE)
            old["kanban"]["dispatch_profiles"] = selected
            assert old == json.loads(policies[role].read_bytes())
            assert all(policies[key].read_bytes() == content for key, content in unchanged.items())
            expected[role] = selected
            for row in self.status()["environments"]:
                key = row["environment"]
                assert row["dispatch"] == expected[key] and not row["running"]
                assert row["profiles"] == rows[key]["profiles"]
            if role == "cloud" and selected:
                stale = subprocess.run([PYTHON, "-I", CODE / "hcm/managed_service.py", "dispatch", reference,
                                        "--environment", role, "--profiles", "[]"], env=self.env,
                                       capture_output=True, timeout=90)
                assert stale.returncode and self.active()
                assert old == json.loads(policies[role].read_bytes())
        print("PASS independent default and named dispatch, both Off, stale refusal and idle gateways", flush=True)

    def retained_round_trip(self, *, portable=False):
        if portable:
            self.dispatch_round_trip()
        status = self.status()
        assert not any(item["running"] for item in status["environments"])
        before = self.backups()
        roots = [self.volumes / volume / "_data" for volume in self.runtime.VOLUMES.values()]
        identities = [self.backup.identity(path) for path in roots]
        if portable:
            for role in ("cloud", "local"):
                path = self.home(role) / "transfer-marker"
                path.write_text(role)
                os.chown(path, *self.runtime.AGENT)
        if not portable:
            self.cancel_keep_review(status["uninstall"]["reference"])
            assert self.backups() == before and self.active()
            assert [self.backup.identity(path) for path in roots] == identities
        fresh = self.status()
        if not portable:
            assert fresh["uninstall"]["reference"] == status["uninstall"]["reference"]
            assert fresh["reference"] == status["reference"]
        self.call("remove-managed", fresh["uninstall"]["reference"], "--mode", "keep", package=CODE)
        record = self.records()
        assert record["state"] == "legacy-removed" and record["mode"] == "keep"
        assert self.backups() == before and not self.active()
        assert [self.backup.identity(path) for path in roots] == identities
        report = json.loads(self.call("inspect-storage"))
        assert report["detailState"] == "retained" and report["logicalBytes"] > 0
        if portable:
            cache = self.home("cloud") / "home"
            cache.mkdir(mode=0o700)
            os.chown(cache, *self.runtime.AGENT)
            for index in range(6000):
                child = cache / ("x" * 64 + str(index))
                child.touch()
                os.chown(child, *self.runtime.AGENT)
            self.approve_private(["portable-create"], ["CREATE"])
            item, = self.records()["portable"]
            archive, receipt = self.backup.portable_record(PROTECTED, item["id"])
            assert archive.stat().st_size == receipt["size"]
            assert receipt["losses"]["cloud-home"]["home"] == {"excluded": 6001}
            shutil.rmtree(cache)
            import tempfile
            import hashlib
            with tempfile.TemporaryFile() as transfer:
                self.approve_private(["portable-export", "--backup", item["id"]],
                                     ["CONTROLS", "EXPORT"], output=transfer)
                transfer.seek(0)
                digest = transfer.readline().strip().decode()
                assert hashlib.sha256(transfer.read()).hexdigest() == digest
                with zipfile.ZipFile(transfer) as controls:
                    for role in ("cloud", "local"):
                        for group in ("hooks", "plugins"):
                            suffix = f"{role}-home/{group}/transfer/probe.txt"
                            member, = [name for name in controls.namelist() if name.endswith(suffix)]
                            assert controls.read(member) == role.encode()
        self.reinstall("reuse")
        assert [self.backup.identity(path) for path in roots] == identities
        if portable:
            for role in ("cloud", "local"):
                (self.home(role) / "transfer-marker").write_text("newer")
            prior = self.policies()
            for phase, approval in (("prepared", "CANCEL"), ("staging", "RECOVER")):
                self.approve_private(["portable-restore", self.state], ["TRUST", "RESTORE"], archive, cut=phase)
                assert not self.active() and self.records()["phase"] == phase
                self.approve_private(["portable-recover", self.state], [approval])
                assert self.active() and [self.backup.identity(path) for path in roots] == identities
                assert not any(item["running"] for item in self.status()["environments"])
            self.approve_private(["portable-restore", self.state], ["TRUST", "RESTORE"], archive, cut=True)
            journal = self.guard.private_record(PROTECTED / self.service.DATA_JOURNAL)
            assert journal["phase"] == "switching" and len(journal["exchanged"]) == 2
            assert sum(self.backup.identity(path) != old for path, old in zip(roots, identities, strict=True)) == 3
            assert self.records()["resume"] == "portable-recover" and not self.active()
            assert subprocess.run(["systemctl", "start", SERVICE], timeout=190).returncode != 0
            assert not self.active()
            self.approve_private(["portable-recover", self.state], ["RECOVER"])
            assert [self.backup.identity(path) for path in roots] == identities and self.policies() == prior
            assert all((self.home(role) / "transfer-marker").read_text() == "newer" for role in ("cloud", "local"))
            assert all(not item["running"] for item in self.status()["environments"])
            # A second recovery request must not repeat the switch or stop the healthy service.
            replay = subprocess.run([PYTHON, "-I", str(self.package / "hcm/managed_service.py"),
                                     "portable-recover", str(self.state)], env=self.env,
                                    capture_output=True, timeout=30)
            assert replay.returncode != 0 and self.active() and self.records()["state"] == "installed"
            assert not any(list(path.parent.glob(".hcm-*")) for path in roots)
            self.approve_private(["portable-restore", self.state], ["TRUST", "RESTORE"], archive)
            assert not (PROTECTED / self.service.DATA_JOURNAL).exists()
            assert all(self.backup.identity(path) != old for path, old in zip(roots, identities, strict=True))
            current = self.status()
            assert all(not item["running"] and not item["dispatch"] for item in current["environments"])
            cloud = next(item for item in current["environments"] if item["environment"] == "cloud")
            assert cloud["providerState"] == "absent" and cloud["actionReference"], cloud.get("launchReason")
            assert not next(item for item in current["environments"] if item["environment"] == "local")["actionReference"]
            inspected = json.loads(self.call("inspect-cloud"))
            assert {entry["profile"] for entry in inspected} == set(
                next(row for row in current["environments"] if row["environment"] == "cloud")["profiles"])
            assert all(set(entry) == {"profile", "raw", "selected", "state"}
                       and entry["state"] not in {"saved", "invalid"} for entry in inspected)
            for role in ("cloud", "local"):
                marker = self.home(role) / "transfer-marker"
                assert marker.read_text() == role
                marker.unlink()
            from installed_model_route import activate_role, exercise, restored_schedule
            identities = self.guard.private_record(PROTECTED / "boundary.json")["roles"]
            activate_role(self.owner, "cloud")
            try:
                restored_schedule(self.owner, "cloud", identities["cloud"])
            finally:
                activate_role(self.owner, "cloud", endpoint="stop")
            exercise(self.owner, identities["local"], "lmstudio", "--restored-schedule")
            assert not any(item["running"] for item in self.status()["environments"])
            for role in ("cloud", "local"):
                assert not (self.home(role) / "ran-imported").exists()
            self.approve_private(["delete-backup", "--backup", item["id"]], ["DELETE"])
            self.approve_private(["portable-create"], ["STOP", "CREATE"])
            repeated, = self.records()["portable"]
            second, _ = self.backup.portable_record(PROTECTED, repeated["id"])
            self.approve_private(["portable-restore", self.state], ["TRUST", "RESTORE"], second)
            for role in ("cloud", "local"):
                assert not (self.home(role) / "ran-imported").exists()
            self.approve_private(["delete-backup", "--backup", repeated["id"]], ["DELETE"])
        assert self.backups() == before
        if portable:
            self.check_recovery_install(reviewer=True)

    def check_recovery_install(self, *, reviewer=False):
        """Require the exact profiles seeded in the selected recovery fixture."""
        assert self.installed(self.package)
        status = self.status()
        assert re.fullmatch(r"[0-9a-f]{64}", status["uninstall"]["reference"])
        rows = status["environments"]
        assert sorted(row["environment"] for row in rows) == ["cloud", "local"]
        for row in rows:
            assert row["running"] is False
            expected = ["default", "reviewer"] if reviewer and row["environment"] == "cloud" else ["default"]
            assert row["profiles"] == row["assigned"] == expected

    def backups_only_setup(self):
        self.check_recovery_install()
        before = self.backups()
        assert not before
        paths = [self.volumes / volume / "_data" for volume in self.runtime.VOLUMES.values()]
        for role in ("cloud", "local"):
            marker = self.home(role) / "legacy-marker"
            marker.write_text(role)
            os.chown(marker, *self.runtime.AGENT)
        self.call("remove-managed", self.status()["uninstall"]["reference"], "--mode", "backup", package=CODE)
        identifier, = [entry["id"] for entry in self.records()["archives"]
                       if not any(entry["id"] in name for name in before)]
        saved = self.backups()
        self.approve_private(["delete-retained"], ["DELETE RETAINED DATA"])
        record = self.records()
        assert record["detailState"] == "backups-only" and record["state"] == "review-required"
        assert self.backups() == saved and not any(path.exists() for path in paths)
        report = json.loads(self.call("inspect-storage"))
        assert report["detailState"] == "backups-only" and not report["locations"]
        self.approve_private(["reinstall", self.state, "--choice", identifier, "--reference", record["reference"]],
                             ["SETUP"])
        assert self.backups() == saved and all(path.exists() for path in paths)
        assert not any(item["running"] for item in self.status()["environments"])
        for role in ("cloud", "local"):
            marker = self.home(role) / "legacy-marker"
            assert marker.read_text() == role
            marker.unlink()
        self.approve_private(["delete-backup", "--backup", identifier], ["DELETE"])
        assert self.backups() == before

    def purge_survivors(self):
        """Start and end with empty permanent inventory on this isolated fixture."""
        import tempfile
        assert not self.backups()
        paths = [self.volumes / volume / "_data" for volume in self.runtime.VOLUMES.values()]
        markers = [self.volumes / self.runtime.VOLUMES[key] / "_data/files/default/survivor"
                   for key in ("library", "safe")]

        def expect_markers():
            assert [path.read_text() for path in markers] == ["0", "1"]
            assert not any(row["running"] for row in self.status()["environments"])

        def purge(scope, phrase):
            self.call("remove-managed", self.status()["uninstall"]["reference"], "--mode", "keep", package=CODE)
            import socket
            home = self.home("cloud")
            link = home / "outside-link"
            link.symlink_to(external)
            os.lchown(link, *self.runtime.AGENT)
            stale = home / "gateway.sock"
            if not os.path.lexists(stale):
                with socket.socket(socket.AF_UNIX) as sock:
                    sock.bind(str(stale))
                os.chown(stale, *self.runtime.AGENT)
            assert stale.is_socket()
            self.approve_private([scope], [phrase])
            assert external.is_file()
            assert all(not path.exists() for path in paths)
            assert self.records()["detailState"] == "backups-only"

        for index, path in enumerate(markers):
            path.write_text(str(index))
            os.chown(path, *self.runtime.AGENT)
        self.call("backup", self.status()["reference"], package=CODE)
        snapshot, = self.backups()
        self.approve_private(["portable-create"], ["STOP", "CREATE"])
        item, = self.records()["portable"]
        archive, receipt = self.backup.portable_record(PROTECTED, item["id"])
        with tempfile.TemporaryDirectory() as directory:
            external = Path(directory) / "external.zip"
            shutil.copyfile(archive, external)
            saved = self.backups()
            purge("delete-retained", "DELETE RETAINED DATA")
            assert self.backups() == saved
            self.approve_private(["reinstall", self.state, "--choice", "fresh", "--reference",
                                  self.records()["reference"]], ["SETUP"])
            assert self.backups() == saved and not any(path.exists() for path in markers)
            boundary = self.guard.private_record(PROTECTED / "boundary.json")
            record = self.backup.backup_record(PROTECTED, snapshot)
            review = self.service.restore_review(boundary, snapshot, record)
            self.call("restore", review, "--backup", snapshot, package=CODE)
            saved = self.backup.snapshot_dispatch(PROTECTED / "backups" / snapshot, record["boundary"])
            assert saved == {row["environment"]: row["dispatch"] for row in self.status()["environments"]}
            expect_markers()
            purge("delete-retained", "DELETE RETAINED DATA")
            self.approve_private(["portable-restore", self.state], ["TRUST", "RESTORE", "SETUP"], external)
            expect_markers()
            self.archive()
            self.approve_private(["delete-backups"], ["DELETE BACKUPS"])
            assert not self.backups()
            expect_markers()
            self.archive()
            purge("delete-all", "DELETE ALL MY DATA")
            assert not self.backups()
            with external.open("rb") as source:
                assert self.backup.file_digest(source.fileno()) == receipt["digest"]
            self.approve_private(["reinstall", self.state, "--choice", "fresh", "--reference",
                                  self.records()["reference"]], ["SETUP"])
            assert not any(path.exists() for path in markers)
            self.status()

    def prepare_recovery(self):
        # Recovery no longer inherits documents and backups from profiles().
        guides = self.seed_documents()
        prior = self.archive()
        archive, record, _ = self.backup.archive_paths(PROTECTED, prior)
        return {path: path.read_bytes() for path in [*guides, archive, record]}

    def restoration(self):
        """R4-R7: many ZIPs, exact restore, newer documents and refused archives."""
        self.seed()
        self.status()
        homes = self.homes()
        first = self.archive()["id"]
        foreign = self.archive(installation="f" * 32)["id"]
        (self.home("cloud") / "later").write_text("later")
        for _ in range(12):
            self.archive()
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
        self.call("reinstall", self.state, "--choice", first, "--reference", "0" * 64, failure="recovery-changed")
        self.removed()
        with zipfile.ZipFile(next((PROTECTED / "backups").glob(f"hermes-*-{first}.zip"))) as archived:
            contents = b"".join(archived.read(name) for name in archived.namelist())
        assert b"added after the backup" not in contents and b"SYNTHETIC_KEY=cloud" in contents
        # Lose the process part way through a restore, then retry the same choice.
        code = ("import os, sys; sys.path.insert(0, sys.argv[1]); from hcm import managed_backup as b, managed_service as s; "
                "from pathlib import Path; b.restore_homes = lambda *a, **k: os._exit(73); "
                "s.install(Path(sys.argv[2]), reinstall=True, choice=sys.argv[3], reviewed=sys.argv[4])")
        result = subprocess.run([PYTHON, "-I", "-c", code, str(self.package), str(self.state), first,
                                 self.records()["reference"]], env=self.env, capture_output=True, text=True, timeout=1200)
        assert result.returncode == 73, result.stderr
        self.reinstall(first)
        assert self.homes() == homes and self.documents() == documents
        assert (self.home("cloud") / ".env").stat().st_ino == (self.home("cloud") / "same").stat().st_ino
        assert len(self.status()["uninstall"]["archives"]) == len(found["archives"])
        print("PASS restored the chosen older ZIP exactly, kept newer documents and refused damaged or foreign ZIPs", flush=True)

    def mixed_version_update(self, baseline):
        """Interrupt activation and restore the actual older package and unit."""
        assert self.installed(baseline) and not self.installed(self.package)
        self.seed()
        # The older status API does not report bindings. Let startup assign the seeded profiles.
        self.restart()
        original = self.status(require_assignments=False)
        assert not original["folderIssue"]
        profiles = {row["environment"]: set(row["profiles"]) for row in original["environments"]}
        assert profiles == {"cloud": {"default", "writer"}, "local": {"default", "writer"}}, profiles
        bindings = self.guard.private_record(PROTECTED / "profile-folders.json")
        assert all(f"{role}/{name}" in bindings for role, names in profiles.items() for name in names)
        homes, documents, policies, backups = self.homes(), self.documents(), self.policies(), self.backups()
        boundary = self.guard.private_record(PROTECTED / "boundary.json")
        files = [Path(name) for name in boundary["files"]]
        unit = UNIT.read_bytes()
        digest, reference = self.update_review(self.package)
        route = PROTECTED / "model-route.json"
        history = PROTECTED / "retired-model.json"
        retired = dict(role="local", source="llmster", enabled=True, secret=None,
                       evidence=dict(localOnly=True, model="private-fixture", port=1234))
        self.guard.durable_record(route, retired)
        assert self.crash("retirement", reference, digest, self.package)
        assert not self.active() and self.installed(baseline)
        assert self.guard.private_record(route) == dict(role="local", enabled=False, retired=retired)
        assert not history.exists()

        def disabled():
            assert self.guard.private_record(route) == dict(role="local", enabled=False)
            assert self.guard.private_record(history) == retired

        assert self.crash("activation", reference, digest, self.package)
        disabled()
        assert self.installed(self.package) and not self.active()
        found = self.records()
        assert found["state"] == "update" and found["saved"], found
        subprocess.run(["systemctl", "start", SERVICE], check=True, timeout=190)
        activated = self.status(require_assignments=False)
        assert activated["updateVerification"]
        assigned = {row["environment"]: set(row["assigned"]) for row in activated["environments"]}
        assert assigned == profiles, assigned
        subprocess.run(["runuser", "-u", self.owner.pw_name, "--", PYTHON, "-I", "-c", VERIFY_GATE,
                        str(self.package), str(self.state)], check=True, timeout=60)
        assert self.homes() == homes
        self.call("recover-update", found["reference"])
        assert self.installed(baseline) and self.active()
        disabled()
        assert self.guard.fingerprint(files) == boundary["files"] and UNIT.read_bytes() == unit
        assert self.homes() == homes and self.documents() == documents and self.policies() == policies
        restored = self.status(require_assignments=False)
        assert not restored["folderIssue"] and self.backups() == backups
        assert [row["profiles"] for row in restored["environments"]] == [row["profiles"] for row in original["environments"]]
        self.no_update_remains()
        print("PASS activation gated Local tests and restarts, and rollback restored the older service, unit and data", flush=True)

        digest, reference = self.update_review(self.package)
        self.call("update", reference, "--digest", digest)
        assert self.installed(self.package) and self.active() and self.homes() == homes
        disabled()
        print("PASS retirement survived interruption, service restart, rollback and upgrade", flush=True)
        # The first upgrade retires the unedited guides HCM seeded. Every other document must survive.
        library = self.volumes / "hcm-cloud-library/_data/files"
        guides = {str(library / name / "README.md") for name in profiles["cloud"]}
        assert all(documents.get(path) == self.runtime.LEGACY_CLOUD_GUIDE for path in guides), "older guides were not seeded"
        assert self.documents() == {path: data for path, data in documents.items() if path not in guides}, "documents"
        assert self.policies() == policies, "policies"
        assert self.backups() == backups, "backups"
        self.no_update_remains()
        print("PASS updating the older service kept both homes and retired only its unedited guides", flush=True)

        # A second package transition covers legacy LM Studio independently of
        # llmster retirement. Stop after the grant is closed, before activation.
        import tempfile
        with tempfile.TemporaryDirectory(dir=self.package.parent) as location:
            alternate = Path(location) / "candidate"
            shutil.copytree(self.package, alternate)
            with (alternate / "hcm/managed_guard.py").open("a") as module:
                module.write("\n# disposable migration build\n")
            before_images = set(PROTECTED.glob("legacy-model-*.json"))
            legacy = dict(role="local", source="windows-lmstudio", enabled=True, secret="private-fixture",
                          generation={"temperature": 0, "seed": 0}, evidence={"nativePort": 1234, "model": "old"})
            self.guard.durable_record(route, legacy)
            digest, reference = self.update_review(alternate)
            assert self.crash("activation", reference, digest, alternate)
            closed = self.guard.private_record(route)
            assert not closed["enabled"] and closed["withdrawnWindows"] == [1234] and not closed["servers"]
            copy, = set(PROTECTED.glob("legacy-model-*.json")) - before_images
            assert self.guard.private_record(copy) == legacy
            self.call("recover-update", self.records()["reference"], package=alternate)
            assert self.installed(alternate) and self.active() and self.guard.private_record(route) == closed
            digest, reference = self.update_review(self.package)
            self.call("update", reference, "--digest", digest)
            assert self.guard.private_record(route) == closed and self.homes() == homes
            self.no_update_remains()
            print("PASS interrupted single-model migration recovered forward with no restored grant or tuning", flush=True)

    def updates(self):
        """R7-R8: automatic restore, rollback, retained recovery data and cleanup."""
        # A second compatible build makes every service update a real package change.
        self.other = self.package.with_name(self.package.name + "-other")
        shutil.rmtree(self.other, ignore_errors=True)
        shutil.copytree(self.package, self.other)
        with (self.other / "hcm/managed_guard.py").open("a") as module:
            module.write("\n# disposable alternative build\n")
        self.seed()
        self.status()
        homes, documents = self.homes(), self.documents()
        similar = PROTECTED / "backups/update-similar.zip"
        similar.write_text("unrelated")
        kept = self.backups()
        inode = self.home("cloud").stat().st_ino
        policies = self.policies()
        target, digest, reference = self.update_target()
        self.call("update", reference, "--digest", digest, package=target)
        assert self.installed(target) and self.homes() == homes and self.documents() == documents
        assert self.policies() == policies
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
        assert self.injected("unlink", reference, digest, package=target) == "update-cleanup"
        restored = self.home("cloud").stat().st_ino
        assert self.active() and self.installed(target) and list((PROTECTED / "backups").glob("update-2*.zip"))
        found = self.records()
        assert found["state"] == "cleanup", found
        self.call("recover-update", found["reference"])
        assert self.home("cloud").stat().st_ino == restored, "cleanup retry repeated the restore"
        assert self.homes() == homes and self.backups() == kept
        self.no_update_remains()
        print("PASS a failed ZIP delete was retried as cleanup only", flush=True)

        target, digest, reference = self.update_target()
        assert self.injected("unlinked", reference, digest, package=target) == "update-cleanup"
        assert not list((PROTECTED / "backups").glob("update-2*.zip"))
        self.call("recover-update", self.records()["reference"])
        self.no_update_remains()
        assert self.homes() == homes and self.backups() == kept
        print("PASS cleanup verified an already deleted ZIP as absent", flush=True)

        previous = self.package if self.installed(self.package) else self.other
        target, digest, reference = self.update_target()
        assert self.injected("restore", reference, digest, package=target) == "update-interrupted"
        assert not self.active() and list((PROTECTED / "backups").glob("update-2*.zip"))
        self.call("recover-update", self.records()["reference"])
        assert self.installed(previous) and self.homes() == homes and self.backups() == kept
        self.no_update_remains()
        print("PASS a failed restore kept the recovery data and returned to the previous version", flush=True)

        target, digest, reference = self.update_target()
        assert self.crash(12, reference, digest, target)
        self.call("uninstall-update", self.records()["reference"], "--mode", "delete")
        self.removed()
        self.no_update_remains()
        assert self.documents() == documents and similar.read_text() == "unrelated"
        assert self.backups() == kept
        self.reinstall("fresh")
        assert self.documents() == documents and similar.read_text() == "unrelated"
        print("PASS a cancelled update was deleted with only its own temporary ZIP", flush=True)
        similar.unlink()


def timed(label, check, *args):
    print(f"::group::{label}", flush=True)
    start = time.monotonic()
    try:
        return check(*args)
    finally:
        print(f"::endgroup::\n{label}: {time.monotonic() - start:.1f}s", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.add_argument("owner")
    parser.add_argument("package", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--baseline", type=Path)
    mode.add_argument("--upgrade-maintenance", action="store_true")
    mode.add_argument("--restore-reinstall", action="store_true")
    mode.add_argument("--deletion-recovery", action="store_true")
    mode.add_argument("--failure-recovery", action="store_true")
    mode.add_argument("--clean", action="store_true")
    mode.add_argument("--keep", action="store_true")
    arguments = parser.parse_args()
    lifecycle = Lifecycle(arguments.owner, arguments.package.resolve(strict=True))
    if arguments.clean:
        timed("Resume a clean restore from an independent source", lifecycle.clean_restore)
    elif arguments.keep:
        timed("Keep and reattach the same five volumes", lifecycle.retained_round_trip)
    elif arguments.baseline:
        timed("Interrupt, roll back and complete upgrade", lifecycle.mixed_version_update,
              arguments.baseline.resolve(strict=True))
    elif arguments.upgrade_maintenance:
        timed("Verify uninstall choices and cancellation", lifecycle.interface)
        timed("Verify uninstall refusals", lifecycle.refusals)
        timed("Verify profile preservation", lifecycle.profiles)
    elif arguments.restore_reinstall or arguments.failure_recovery:
        timed("Keep, restore portable data and delete the reviewed ZIP", lambda: lifecycle.retained_round_trip(portable=True))
    if arguments.deletion_recovery or arguments.failure_recovery:
        timed("Recover both legacy homes after retained store deletion", lifecycle.backups_only_setup)
        timed("Recover full and portable backups and verify both bulk deletions", lifecycle.purge_survivors)
        preserved = timed("Seed profiles, both stores and a prior backup", lifecycle.prepare_recovery)
        for label, check in (("Verify incomplete removal", lifecycle.incomplete_removal),
                             ("Verify failed backup", lifecycle.failed_backup),
                             ("Interrupt uninstall and reinstall", lifecycle.removal),
                             ("Restore a selected archive", lifecycle.restoration),
                             ("Interrupt updates, roll back and clean up", lifecycle.updates)):
            timed(label, check)
            for path, data in preserved.items():
                assert path.read_bytes() == data, path
    assert lifecycle.installed(lifecycle.package)
