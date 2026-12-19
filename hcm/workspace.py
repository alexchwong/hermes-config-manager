"""Preview and apply per-user workspace changes with a private journal."""
from contextlib import ExitStack
from pathlib import Path
import json
import os
import stat
import tempfile


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("State directory must be an owner-only directory (mode 700). Verify ownership and the real path before setting mode 700 on the private HCM directory only.")


def identity(info):
    return [info.st_dev, info.st_ino, stat.S_IMODE(info.st_mode), info.st_uid]


class Workspace:
    def __init__(self, home, state):
        self.home = home.resolve(strict=True)
        self.state = state
        private_directory(state)

    def preview(self, value):
        if not isinstance(value, str) or len(value) > 4096:
            raise ValueError("Enter an absolute workspace path inside your Linux home.")
        target = Path(value)
        if str(target) != value or self.home not in target.parents or ".." in target.parts:
            raise ValueError("Use an absolute canonical subdirectory of your Linux home.")
        if self.state.resolve() in (target, *target.parents) or target in self.state.resolve().parents:
            raise ValueError("The workspace cannot contain the app state directory. Choose a separate folder such as ~/hermes-work.")
        root_device = self.home.stat().st_dev
        parent = target.parent.resolve(strict=True)
        if parent != target.parent or parent.stat().st_dev != root_device:
            raise ValueError("Workspace parent must exist inside the Linux home without symlinks or a crossover. Choose a normal folder owned by you directly under your Linux home.")
        paths = [target, target / "local-agents", target / "cloud-agents"]
        current = []
        actions = []
        for path in paths:
            try:
                info = path.lstat()
            except FileNotFoundError:
                current.append(None)
                actions.append(f"Create directory {path} (mode 700)")
                continue
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_dev != root_device:
                raise ValueError("Refusing a symlink, foreign owner, mount or non-directory workspace entry. Choose a normal folder owned by you directly under your Linux home.")
            current.append(identity(info))
            if path == target and stat.S_IMODE(info.st_mode) != 0o700:
                actions.append(f"Change {path} permissions to 700")
        return {"path": value, "parent": identity(parent.stat()), "entries": current, "actions": actions}

    def pending(self):
        return [entry.get("path") for entry in self.state_entries() if entry.get("status") == "pending"]

    def state_entries(self):
        for file in self.state.glob("workspace-*.json"):
            try:
                yield json.loads(file.read_text())
            except (OSError, ValueError):
                continue

    def write_journal(self, code, data):
        with tempfile.NamedTemporaryFile(mode="w", dir=self.state, delete=False) as file:
            json.dump(data, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(file.name, self.state / f"workspace-{code}.json")

    def apply(self, plan, code):
        if self.preview(plan["path"]) != plan:
            raise ValueError("Workspace state changed. Review a new plan.")
        target = Path(plan["path"])
        entry = {"path": str(target), "status": "pending", "before": plan["entries"], "completed": []}
        self.write_journal(code, entry)
        flags = os.O_NOFOLLOW | os.O_DIRECTORY | os.O_RDONLY
        with ExitStack() as stack:
            parent_fd = os.open(self.home, flags)
            stack.callback(os.close, parent_fd)
            device = os.fstat(parent_fd).st_dev
            for part in target.parent.relative_to(self.home).parts:
                parent_fd = os.open(part, flags, dir_fd=parent_fd)
                stack.callback(os.close, parent_fd)
                if os.fstat(parent_fd).st_dev != device:
                    raise ValueError("Workspace boundary changed. Stop changes to the workspace and review a new folder plan.")
            if identity(os.fstat(parent_fd)) != plan["parent"]:
                raise ValueError("Workspace parent changed. Stop changes to the workspace and review a new folder plan.")
            for index, name in enumerate((target.name, "local-agents", "cloud-agents")):
                current = plan["entries"][index]
                created = current is None
                if created:
                    os.mkdir(name, mode=0o700, dir_fd=parent_fd)
                fd = os.open(name, flags, dir_fd=parent_fd)
                stack.callback(os.close, fd)
                info = os.fstat(fd)
                if info.st_dev != device or info.st_uid != os.getuid() or (
                        current is not None and identity(info) != current):
                    raise ValueError("Workspace identity changed during execution. Stop changes to the workspace and review a new folder plan.")
                if index == 0 or created:
                    os.fchmod(fd, 0o700)
                    if stat.S_IMODE(os.fstat(fd).st_mode) != 0o700:
                        raise ValueError("Could not verify workspace permissions. Check ownership and permissions or choose another private directory inside your Linux home.")
                if index == 0:
                    parent_fd = fd
                entry["completed"].append(name)
                self.write_journal(code, entry)
        entry["status"] = "verified"
        self.write_journal(code, entry)
        return entry
