"""Durable boundary identity and fail-closed supervision for managed resources."""
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import time

from hcm import managed_runtime as engine
from hcm.publication import descriptor
from hcm.store_files import DIRECTORY


def durable_record(path, record, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        try:
            output.write(json.dumps(record, sort_keys=True, allow_nan=False).encode())
            output.flush()
            os.fchmod(output.fileno(), mode)
            os.fsync(output.fileno())
            os.replace(output.name, path)
            with descriptor(path.parent, DIRECTORY) as parent:
                os.fsync(parent)
        finally:
            Path(output.name).unlink(missing_ok=True)


def private_record(path):
    with descriptor(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK) as source:
        info = os.fstat(source)
        if (info.st_uid != os.geteuid() or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 512 * 1024):
            raise PermissionError("The protected identity record is unsafe. Preserve the original records. Have your administrator verify the protected installation before recovery.")
        result = json.loads(os.read(source, info.st_size + 1))
        if not isinstance(result, dict):
            raise ValueError("The protected identity record is invalid. Preserve the original records. Have your administrator verify the protected installation before recovery.")
        return result


def fingerprint(files):
    result = {}
    for path in files:
        with descriptor(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK) as source:
            info = os.fstat(source)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022
                    or info.st_nlink != 1 or info.st_size > 1024 * 1024):
                raise PermissionError("The installed service identity cannot be verified. Preserve the original records. Have your administrator verify the protected installation before recovery.")
            result[str(path)] = hashlib.sha256(os.read(source, info.st_size + 1)).hexdigest()
    return result


def retained_inventory(runtime, files, *, root=None, images=None):
    if root is None:
        root = engine.verify_daemon(runtime.owner)
    image = runtime.resolve_image(engine.IMAGE, images)["Id"]
    stores = {}
    for key in engine.VOLUMES:
        path = runtime.volume(root, key)
        with descriptor(path, DIRECTORY) as fd:
            stores[key] = engine.directory_identity(fd)
    return {"schema": 1, "installation": runtime.installation, "owner": runtime.owner,
            "image": image, "volumes": stores, "files": fingerprint(files)}


def inventory(runtime, files, *, root=None):
    # Share only digest-pinned image records within this one preflight.
    images = {}
    retained = retained_inventory(runtime, files, root=root, images=images)
    retained["network"] = runtime.network()
    retained["roles"] = {name: runtime.role(name, retained["image"], images=images)["Id"] for name in engine.ROLES}
    return retained


def halt(identities):
    # Never address a replacement by the old resource name.
    failed = False
    for identity in identities:
        try:
            if len(identity) != 64 or any(c not in "0123456789abcdef" for c in identity):
                raise ValueError("Invalid container identity. Stop affected work and review the original installation and security incident in Agents.")
            state = engine.inspect("container", identity)
            if state["Id"] != identity:
                raise engine.RuntimeRefused("The container identity changed. Stop affected work and review the original installation and security incident in Agents.")
            if state["State"]["Running"]:
                engine.run_engine("kill", identity)
                stopped = engine.inspect("container", identity)
                if stopped["Id"] != identity or stopped["State"]["Running"]:
                    failed = True
        except (OSError, RuntimeError, ValueError, KeyError):
            failed = True
    return not failed


class Guard:
    def __init__(self, runtime, state, files):
        self.runtime = runtime
        self.state = state
        self.files = files
        self.expected = private_record(state / "boundary.json")
        self.incident = state / "incident.json"
        self.lock = threading.RLock()
        self.worker_path = state / "copier.json"
        self.worker = private_record(self.worker_path)["id"] if self.worker_path.exists() else None
        self.blocked = self.incident.exists()
        self.checked = None
        self.revoke = lambda: None
        self.approved_running = lambda current: False

    def copier(self, code):
        with self.lock:
            self.check()
            worker = self.runtime.copier(code, expected_id=self.worker)
            if self.worker is None:
                durable_record(self.worker_path, {"id": worker})
                self.worker = worker
            return worker

    def check(self):
        with self.lock:
            if self.blocked:
                raise engine.RuntimeRefused("Possible prior exposure. Review both environments and stores. Revoke potentially exposed credentials and restore protection before resuming work.")
            try:
                root = engine.verify_daemon(self.runtime.owner)
                if inventory(self.runtime, self.files, root=root) != self.expected:
                    raise engine.RuntimeRefused("Installation identity changed. Stop affected work and review the original installation and security incident in Agents.")
                if self.worker and engine.inspect("container", engine.COPIER)["Id"] != self.worker:
                    raise engine.RuntimeRefused("The verified copier changed identity. Stop affected work and review the original installation and security incident in Agents.")
                for identity in self.expected["roles"].values():
                    current = engine.inspect("container", identity)
                    if (current["Id"] != identity
                            or current["State"]["Running"] and not self.approved_running(current)):
                        raise engine.RuntimeRefused("An unapproved Hermes process was detected. Stop affected work and review the original installation and security incident in Agents.")
                self.checked = int(time.time())
                return root
            except Exception:
                self.trip()
                raise

    def trip(self):
        with self.lock:
            self.blocked = True
            self.checked = None
            self.revoke()
            ids = list(self.expected["roles"].values())
            if self.worker:
                ids.append(self.worker)
            setup = self.state / "cloud-setup.json"
            if setup.exists():
                try:
                    ids.extend(filter(None, [private_record(setup).get("id")]))
                except (OSError, ValueError):
                    ids.append("")  # An unreadable record cannot count as a verified stop.
            record = {"time": int(time.time()), "scope": "both", "stopVerified": False}
            try:
                durable_record(self.incident, record)
            finally:
                record["stopVerified"] = halt(ids)
            durable_record(self.incident, record)


def reference(boundary):
    return hashlib.sha256(json.dumps(boundary, sort_keys=True).encode()).hexdigest()


def incident_reference(guard):
    return reference([guard.expected, private_record(guard.incident)])


def review_incident(guard, reviewed):
    """Archive the reviewed incident only when the exact original boundary is restored."""
    if not guard.blocked or incident_reference(guard) != reviewed:
        raise PermissionError("The installation or incident changed since review. Refresh Agents and check the current incident before continuing.")
    if (guard.state / "pending-policy.json").exists():
        raise PermissionError("Interrupted maintenance must be resolved separately. Complete maintenance recovery in Agents before returning to the incident.")
    if inventory(guard.runtime, guard.files) != guard.expected:
        raise PermissionError("The original installation has not been restored. Restore the verified installation before repeating the incident review.")
    ids = list(guard.expected["roles"].values())
    if guard.worker:
        ids.append(guard.worker)
    if not halt(ids):
        raise PermissionError("An affected process could not be stopped. Close active clients and have your administrator identify the remaining process before continuing.")
    if incident_reference(guard) != reviewed or inventory(guard.runtime, guard.files) != guard.expected:
        raise PermissionError("The boundary changed while stopping affected work. Refresh Agents and check the current incident before continuing.")
    archive = guard.state / ("incident-" + reviewed + ".json")
    if archive.exists():
        raise PermissionError("The incident was already reviewed. Refresh Agents and check the current incident before continuing.")
    os.rename(guard.incident, archive)
    with descriptor(guard.state, DIRECTORY) as directory:
        os.fsync(directory)
