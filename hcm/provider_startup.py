"""Verified provider startup files. No service start, stop or assignment here."""
from dataclasses import dataclass
import fcntl
import hashlib
import re
import os
from pathlib import Path
import stat

from hcm import confinement, managed_guard, managed_inference, models
from hcm.discovery import query
from hcm.services import USER_SYSTEMCTL
from hcm.managed_service import server_candidates, server_key


def owned(path, *, directory=False):
    info = path.lstat()
    if (path.resolve(strict=True) != path or info.st_uid != os.getuid() or info.st_mode & 0o022
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
        raise ValueError("Check the provider startup file ownership and permissions.")


def check_binary(path, digest):
    info = path.lstat()
    if (path.resolve(strict=True) != path or info.st_uid not in (0, os.getuid())
            or info.st_mode & 0o6022 or not stat.S_ISREG(info.st_mode) or not os.access(path, os.X_OK)):
        raise ValueError("Check the provider executable and its ownership.")
    return managed_inference.reviewed_binary(path, os.getuid(), digest, os.O_NOFOLLOW)


@dataclass(frozen=True)
class UserTarget:
    unit: Path
    binary: Path
    digest: str
    mode: str
    content: bytes

    @property
    def link(self):
        return self.unit.parent / "default.target.wants" / self.unit.name

    def install(self):
        owned(self.unit.parent, directory=True)
        check_binary(self.binary, self.digest)
        if os.path.lexists(self.link):
            raise ValueError("A startup link already exists. Review it before continuing.")
        fd = os.open(self.unit, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(self.content)
            stream.flush()
            os.fsync(stream.fileno())

    def status(self):
        owned(self.unit.parent, directory=True)
        owned(self.unit)
        if self.unit.stat().st_size != len(self.content) or confinement.private_text(self.unit, 16384).encode() != self.content:
            raise ValueError("The startup unit changed. Review it in the user service manager.")
        if os.path.lexists(self.link.parent):
            owned(self.link.parent, directory=True)
        if not os.path.lexists(self.link):
            return "off"
        info = self.link.lstat()
        if (not stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or os.readlink(self.link) != str(self.unit)):
            raise ValueError("A different startup link exists. Review it in the user service manager.")
        return "on"

    def observed(self):
        """Require agreement between the real user manager and the exact link."""
        state = self.status()
        expected = {"LoadState": "loaded", "FragmentPath": str(self.unit), "DropInPaths": "",
                    "NeedDaemonReload": "no", "Transient": "no", "Names": self.unit.name,
                    "UnitFileState": "enabled" if state == "on" else "disabled",
                    "ControlPID": "0", "RequiredBy": "", "TriggeredBy": "",
                    "WantedBy": "default.target" if state == "on" else ""}
        fields = ",".join([*expected, "MainPID", "ActiveState"])
        report = query(USER_SYSTEMCTL + ["show", "--all", "--property=" + fields, self.unit.name])
        actual = dict(line.split("=", 1) for line in (report or "").splitlines() if "=" in line)
        pid = actual.pop("MainPID", "")
        active = actual.pop("ActiveState", "")
        if (actual != expected or not pid.isdecimal() or active not in ("active", "inactive", "failed")
                or (active == "active") != (int(pid) > 1)):
            raise ValueError("Check the user manager, overrides and other provider startup settings.")
        return dict(state=state, pid=int(pid), active=active, **self.files(state))

    def files(self, state):
        def identity(path):
            info = path.lstat()
            return [info.st_dev, info.st_ino, info.st_ctime_ns]
        return dict(unit=identity(self.unit), link=identity(self.link) if state == "on" else None)

    def apply(self, enable, reviewed, record_delta=None):
        if self.observed() != reviewed:
            raise ValueError("Startup changed since review. Rescan the provider.")
        if enable:
            settings = query(USER_SYSTEMCTL + ["show-environment"])
            if settings is None or any(line.startswith(("LD_", "OLLAMA_", "LLAMA_", "HF_", "GGML_"))
                                       for line in settings.splitlines()):
                raise ValueError("Check provider overrides in the user service manager.")
        self.toggle(enable)
        changed = self.files("on" if enable else "off")
        if changed["unit"] != reviewed["unit"]:
            raise ValueError("The startup unit changed. Review it in the user service manager.")
        if record_delta:
            record_delta(changed)
        models.call(USER_SYSTEMCTL + ["daemon-reload"])
        current = self.observed()
        if (current["state"] != ("on" if enable else "off") or current["link"] != changed["link"]
                or any(current[name] != reviewed[name] for name in ("unit", "active", "pid"))):
            raise ValueError("Startup could not be confirmed. Rescan before making another change.")
        return current

    def toggle(self, enable):
        if type(enable) is not bool or self.status() != ("off" if enable else "on"):
            raise ValueError("Startup changed. Rescan before reviewing it again.")
        if enable:
            check_binary(self.binary, self.digest)
            self.link.parent.mkdir(mode=0o700, exist_ok=True)
            owned(self.link.parent, directory=True)
            self.link.symlink_to(self.unit)
        else:
            self.link.unlink()
        if self.status() != ("on" if enable else "off"):
            raise ValueError("Check the provider startup link in the user service manager.")


def user_target(home, key, source, port, digest, command, environment):
    """Derive a unit from a verified invocation, never from client arguments."""
    if (source not in {"ollama", "llama.cpp"} or not command or "--api-key" in command
            or key != server_key(os.getuid(), port, digest, source)
            or any(not arg.isprintable() or not arg for arg in command)):
        raise ValueError("Review a local server command without credentials or control characters.")
    binary = Path(command[0])
    if not binary.is_absolute() or str(binary) != command[0]:
        raise ValueError("Use the absolute path to the server executable.")
    check_binary(binary, digest)
    mode = managed_inference.native_mode(source, command, environment, port)
    if source == "ollama" and (port != 11434 or any(k.startswith("OLLAMA_") for k in environment)):
        raise ValueError("Use an existing reviewed unit for custom Ollama settings.")
    line = " ".join(map(models.systemd_quote, command))
    content = (f"[Unit]\nDescription=HCM provider {key}\n\n[Service]\nExecStart={line}\n"
               "\n[Install]\nWantedBy=default.target\n").encode()
    return UserTarget(models.unit_path(home, key + ".service"), binary, digest, mode, content)


def existing_user_target(target, name, command, pid):
    """Accept only a simple user unit whose complete command matches the verified listener."""
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,160}\.service", name) or name.startswith("hcm-"):
        raise ValueError("Check the existing service in its own manager.")
    unit = target.unit.with_name(name)
    owned(unit.parent, directory=True)
    owned(unit)
    text = confinement.private_text(unit, 16384)
    lines = [line for line in text.split("\n") if line]
    if len(lines) > 1 and re.fullmatch(r"Description=[A-Za-z0-9 ._-]+", lines[1]):
        del lines[1]
    if lines[2:3] == ["Type=simple"]:
        del lines[2]
    commands = {" ".join(map(models.systemd_quote, command))}
    if all(re.fullmatch(r"[A-Za-z0-9_/.:+-]+", arg) for arg in command):
        commands.add(" ".join(command))
    if not any(lines == ["[Unit]", "[Service]", "ExecStart=" + invocation, "[Install]", "WantedBy=default.target"]
               for invocation in commands):
        raise ValueError("Review the existing service command, dependencies and startup target.")
    existing = UserTarget(unit, target.binary, target.digest, target.mode, text.encode())
    if existing.observed()["pid"] != pid:
        raise ValueError("The user manager does not own this server.")
    return existing


def live_user_target(home, key, candidate):
    """Read the listener's actual executable, command and environment twice."""
    from contextlib import closing
    from hcm.model_channel import VerifiedLoopback

    if candidate["owner"] != os.getuid() or candidate["source"] not in ("llama.cpp", "ollama"):
        raise ValueError("Use the manager that owns this server.")
    pid = candidate["pid"]
    process = Path("/proc") / str(pid)
    binary = Path(os.readlink(process / "exe"))
    identity = check_binary(binary, candidate["digest"])
    with closing(VerifiedLoopback(pid, binary, candidate["port"], exclusive=True, binary=identity)) as peer:
        if peer.start != candidate["start"] or process.stat().st_uid != os.getuid():
            raise ValueError("The provider restarted. Rescan before choosing startup.")
        command, environment = managed_inference.process_arguments(process)
        if not command or Path(command[0]) != binary:
            raise ValueError("Use the verified absolute executable path for this server.")
        services = {part for line in (process / "cgroup").read_text().splitlines()
                    for part in line.split(":")[-1].split("/")
                    if part.endswith(".service") and not part.startswith("user@")}
        target = user_target(home, key, candidate["source"], candidate["port"], candidate["digest"],
                             command, environment)
        if services and services != {target.unit.name}:
            if len(services) != 1 or os.path.lexists(target.unit) or os.path.lexists(target.link):
                raise ValueError("Check competing provider services before changing startup.")
            target = existing_user_target(target, services.pop(), command, pid)
        peer.verify_binding()
        if managed_inference.process_arguments(process) != (command, environment):
            raise ValueError("The provider launch changed. Rescan and review startup again.")
        return target


def inspect_user(home, state, key, enable):
    if (not isinstance(key, str) or not re.fullmatch("hcm-[a-f0-9]{16}", key)
            or type(enable) is not bool or os.getuid() == 0):
        raise ValueError("Choose a provider using the regular owner account.")
    unit = models.unit_path(home, key + ".service")
    receipt = state / (key + "-startup.json")
    saved = managed_guard.private_record(receipt) if os.path.lexists(receipt) else None
    if query(USER_SYSTEMCTL + ["is-active", "default.target"]) != "active":
        raise ValueError("Sign in with an active user service manager before changing startup.")
    candidate = None
    if enable or not saved:
        candidate = server_candidates(os.getuid()).get(key)
        if not candidate:
            raise ValueError("Start this provider and rescan before enabling startup.")
        target = live_user_target(home, key, candidate)
        source, port = candidate["source"], candidate["port"]
        unit = target.unit
        if not enable and unit.name == key + ".service":
            raise ValueError("Review this startup entry in the user service manager.")
    else:
        name = saved.get("name", unit.name)
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,160}\.service", name):
            raise ValueError("Review the saved provider unit.")
        unit = models.unit_path(home, name)
        if not os.path.lexists(unit):
            raise ValueError("Review this startup entry in the user service manager.")
        # Off never depends on the server still being available.
        source, port = saved["source"], saved["port"]
        target = UserTarget(unit, Path(saved["binary"]), saved["digest"], saved["mode"],
                            confinement.private_text(unit, 16384).encode())
    identity = dict(source=source, port=port, owner=os.getuid(), binary=str(target.binary),
                    digest=target.digest, mode=target.mode, unitHash=hashlib.sha256(target.content).hexdigest())
    existing = unit.name != key + ".service"
    if existing:
        identity["name"] = unit.name
    if saved and saved["identity"] != managed_guard.reference(identity):
        raise ValueError("The provider or startup file changed. Review this entry in the user service manager.")
    if os.path.lexists(unit):
        if not saved and not existing:
            raise ValueError("This unit is externally managed. Check its existing startup settings.")
        current = target.observed()
        if saved and any(current[field] != saved[field] for field in ("unit", "link")):
            raise ValueError("The startup files changed outside HCM. Check the user service manager.")
    else:
        if (existing or saved or os.path.lexists(target.link)
                or query(USER_SYSTEMCTL + ["show", "--value", "-p", "LoadState", unit.name]) != "not-found"):
            raise ValueError("Check existing provider startup entries before continuing.")
        current = {"state": "off"}
    if current["state"] == ("on" if enable else "off"):
        raise ValueError("This setting is already in effect. Rescan provider startup.")
    evidence = [identity, current, saved, candidate]
    action = "Enable" if enable else "Disable"
    effect = (f"{action} {source} on port {port} at user manager startup. This only changes future starts. "
              "The server can run while HCM is closed. Running servers and assignments stay unchanged.")
    if enable and target.mode == "single":
        effect += " The model normally loads at startup and occupies memory until the server stops."
    plan = dict(action="provider-startup", server=key, enable=enable, reference=managed_guard.reference(evidence),
                settings=[str(target.link), str(unit), str(target.binary)], effect=effect)
    return plan, target, current, receipt, identity


def change_user(home, state, plan):
    from hcm.publication import descriptor
    with descriptor(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW) as directory:
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fresh, target, current, receipt, identity = inspect_user(home, state, plan["server"], plan["enable"])
        if fresh != plan:
            raise ValueError("The reviewed provider changed. Rescan startup.")
        def remember(observed):
            managed_guard.durable_record(receipt, {**identity, "identity": managed_guard.reference(identity),
                                                  "unit": observed["unit"], "link": observed["link"]})

        # The maintenance executor already journalled the approved intent.
        if "unit" not in current:
            folder = target.unit.parent
            for path in (folder.parent.parent, folder.parent, folder):
                path.mkdir(mode=0o700, exist_ok=True)
                owned(path, directory=True)
            target.install()
            remember(target.files("off"))
            models.call(USER_SYSTEMCTL + ["daemon-reload"])
            current = target.observed()
            if current["state"] != "off" or current["active"] != "inactive":
                raise ValueError("Inspect the new user service before enabling it.")
        target.apply(plan["enable"], current, remember)


def startup_rows(home, state, status):
    """An explicit Advanced inspection. Never infer enablement from a listener."""
    from http.client import HTTPException
    from hcm import privilege
    from hcm.managed_service import SYSTEM_PROVIDERS, product_name

    failures = (OSError, ValueError, RuntimeError, KeyError, TypeError, HTTPException)
    if status.get("incident") or not isinstance(status.get("localServers"), list):
        raise ValueError("Check the protected installation before reviewing provider startup.")
    servers = {row["id"]: row for row in status["localServers"] if row["product"] != "LM Studio"}
    result = {}

    def add(host, row):
        key = row["server"]
        current = servers.get(key, {})
        result[key] = dict(row, host=host, listening=bool(current.get("listening")),
                           role=current.get("role", "neither"), active=bool(current.get("active")),
                           pending=bool(current.get("pending")))

    for name in SYSTEM_PROVIDERS:
        try:
            add("system", privilege.system_startup_status(state, name))
        except failures:
            continue
    windows = {key for key, row in servers.items() if row["windows"]}
    paired = (status.get("windowsHelper") or {}).get("state") == "connected"
    if paired:
        try:
            windows.update(privilege.owned_windows_startups(state))
        except failures:
            pass
        for key in sorted(windows):
            try:
                add("windows", privilege.windows_startup_status(state, key))
            except failures:
                continue
    users = set(servers) - windows - result.keys()
    users.update(path.name[:-len("-startup.json")] for path in state.glob("hcm-*-startup.json")
                 if re.fullmatch(r"hcm-[a-f0-9]{16}-startup\.json", path.name))
    for key in sorted(users):
        if key in result:
            continue
        for enable in (False, True):
            try:
                plan, target, _, _, identity = inspect_user(home, state, key, enable)
                add("user", dict(server=key, product=product_name(identity["source"]), port=identity["port"],
                                 mode=target.mode, unit=target.unit.name, reference=plan["reference"], enabled=not enable))
                break
            except failures:
                continue
    for key, row in servers.items():
        if key not in result:
            add("windows" if row["windows"] else "ubuntu",
                dict(server=key, product=row["product"], port=row["port"], enabled=None))
    return dict(rows=list(result.values()), paired=paired)
