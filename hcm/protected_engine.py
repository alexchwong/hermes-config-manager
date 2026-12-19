"""Preflight checks for a Linux service controlling a rootful Docker socket."""
import errno
import os
from pathlib import Path
import pwd
import socket
import stat
import struct


DOCKER_SOCKET = Path("/run/docker.sock")

# Only these fixed descriptions may travel from the protected process to Activity.
FAILURES = {
    "docker-access": ("Protected Hermes setup requires a login without direct Docker access. "
                      "Review Docker & sandbox → Docker group before choosing Disable. Removing membership "
                      "can break other Docker tools. After a change, sign out of all Ubuntu sessions "
                      "or save your work and restart the WSL distribution, then rescan. If membership "
                      "is already off, check for old sessions or other access grants."),
    "docker-groups": "Could not verify login groups. Sign out of all Ubuntu sessions, sign back in and rescan.",
    "docker-socket": "Cannot verify the Docker socket. Check systemctl status docker and socket ownership and permissions in Ubuntu.",
    "docker-policy": "Docker must be rootful with seccomp and without live restore. Review the engine configuration before setup.",
    "docker-tcp": "Docker has a TCP listener. Ask your administrator to disable Docker TCP access before protected setup.",
    "docker-operation": "Docker could not complete the operation. Check systemctl status docker and available disk space, then rescan Agents.",
    "docker-pull": "The approved Hermes image could not be pulled. Check registry connectivity and Docker storage, then rescan Agents.",
    "storage-full": "Storage is full. Check df -h in Ubuntu and free space before rescanning.",
    "protected-service": "Protected service verification failed. Check Docker and review service setup and recovery in Agents before retrying.",
    "administrator-step": "An administrator command failed. Review completed steps and rescan before repeating any changes.",
}


def direct_access():
    """Advisory only: the privileged check also inspects other login processes."""
    try:
        info = DOCKER_SOCKET.lstat()
        if not stat.S_ISSOCK(info.st_mode):
            return False
        if os.access(DOCKER_SOCKET, os.W_OK):
            return True
        account = pwd.getpwuid(os.getuid())
        return bool(info.st_mode & stat.S_IWGRP and info.st_gid in os.getgrouplist(account.pw_name, account.pw_gid))
    except (OSError, KeyError):
        return False


class EngineRefused(RuntimeError):
    """The service must leave runtime setup and execution blocked."""

    def __init__(self, message, code="docker-socket"):
        super().__init__(message)
        self.code = code


def login_groups(owner):
    try:
        account = pwd.getpwuid(owner)
        result = set(os.getgrouplist(account.pw_name, account.pw_gid))
        for process in Path("/proc").iterdir():
            if not process.name.isdecimal():
                continue
            try:
                status = (process / "status").read_text().splitlines()
            except (FileNotFoundError, ProcessLookupError):
                continue
            uids = next((line.split()[1:] for line in status if line.startswith("Uid:")), ())
            if str(owner) not in uids:
                continue
            for line in status:
                if line.startswith(("Gid:", "Groups:")):
                    result.update(map(int, line.split()[1:]))
        return result
    except (OSError, KeyError, ValueError) as exc:
        raise EngineRefused(FAILURES["docker-groups"], "docker-groups") from exc


def socket_snapshot(path):
    try:
        info = path.lstat()
        try:
            os.getxattr(path, "system.posix_acl_access", follow_symlinks=False)
        except OSError as exc:
            if exc.errno not in {errno.ENODATA, errno.ENOTSUP}:
                raise
        else:
            raise EngineRefused("The Docker socket has an extended access list. Have your administrator restore the restricted system Docker socket. Do not grant your account direct access.")
    except OSError as exc:
        raise EngineRefused("The service could not verify the Docker socket. Check systemctl status docker and verify the Ubuntu engine is running.") from exc
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o007:
        raise EngineRefused("The Docker socket must be a restricted root-owned socket. Have your administrator restore the restricted system Docker socket. Do not grant your account direct access.")
    return info.st_dev, info.st_ino, info.st_gid, info.st_mode


def connect(owner):
    """Connect to the system socket after checking the selected ordinary login.

    This is a socket preflight. A deployment also needs to verify Docker daemon
    configuration, alternate transports and effective access on each platform.
    """
    if os.geteuid() != 0 or type(owner) is not int or owner <= 0:
        raise EngineRefused("Docker access requires the protected root service and an ordinary owner login. Launch HCM without sudo and complete protected service setup in Agents.")
    path = DOCKER_SOCKET
    before = socket_snapshot(path)
    groups = login_groups(owner)
    if before[2] in groups and before[3] & stat.S_IWGRP:
        raise EngineRefused(FAILURES["docker-access"], "docker-access")
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.settimeout(4)
        connection.connect(str(path))
        credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _, uid, _ = struct.unpack("3i", credentials)
        if uid != 0 or before != socket_snapshot(path):
            raise EngineRefused("The Docker socket identity changed or its peer is outside the root service. Have your administrator restore the restricted system Docker socket. Do not grant your account direct access.")
    except BaseException:
        connection.close()
        raise
    return connection
