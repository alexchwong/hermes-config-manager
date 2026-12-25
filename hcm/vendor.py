"""Read-only Hermes version probes and shared process helpers."""
import os
from pathlib import Path
import signal
import stat
import subprocess


SYSTEM_TOOL_DIRECTORIES = (Path("/usr/bin"), Path("/usr/sbin"))


def upgrade_checkout(home):
    from hcm import discovery, hermes_assets

    launcher = home / ".local/bin/hermes"
    try:
        checkout = hermes_assets.checkout_for(launcher, home)
        target = hermes_assets.launcher_target(launcher, home)
        identity = []
        for path, meta in ((launcher, launcher.lstat()), (target, target.stat())):
            if (meta.st_uid != os.getuid() or not os.access(path, os.X_OK)
                    or not (stat.S_ISLNK(meta.st_mode) or stat.S_ISREG(meta.st_mode) and not meta.st_mode & 0o022)):
                raise ValueError("The Hermes launcher or its executable is not owner-controlled. Check launcher ownership with your administrator or select your own installation.")
            identity.append([meta.st_dev, meta.st_ino, meta.st_ctime_ns])
        git = ["/usr/bin/git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(checkout)]
        head = discovery.query([*git, "rev-parse", "HEAD"])
        changes = discovery.query([*git, "status", "--porcelain", "--untracked-files=normal"])
        if not head:
            raise ValueError("HCM could not identify the Hermes checkout's current revision. Verify the original Git checkout and its source before updating.")
    except (OSError, RuntimeError) as error:
        raise ValueError("HCM could not verify the Hermes source checkout. Verify the original Git checkout and its source before updating.") from error
    return launcher, checkout, head, identity, changes != ""


def upgrade_terminal():
    title = "Hermes Agent Update"
    terminals = {
        "/usr/bin/ptyxis": ["--standalone", "--title", title, "--"],
        "/usr/bin/gnome-terminal": ["--wait", "--title", title, "--"],
        "/usr/bin/xterm": ["-T", title, "-e"],
    }
    preferred = os.path.realpath("/usr/bin/x-terminal-emulator")
    for path in dict.fromkeys([preferred, *terminals]):
        if path in terminals and Path(path).is_file() and os.access(path, os.X_OK):
            return [path, *terminals[path]]
    raise ValueError("No supported terminal was found (Ptyxis, GNOME Terminal, or xterm). Run hermes update manually.")


def tool_path(directory):
    directory.mkdir(mode=0o700)
    for root in SYSTEM_TOOL_DIRECTORIES:
        for tool in root.iterdir():
            target = tool.resolve()
            if any("sudo" in name.lower() for name in (tool.name, target.name)):
                continue
            if tool.is_file() and os.access(tool, os.X_OK) and not (directory / tool.name).exists():
                (directory / tool.name).symlink_to(tool)


def run_bounded(argv, *, home, env, timeout, capture=False):
    with subprocess.Popen(argv, cwd=home, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, start_new_session=True) as process:
        try:
            output, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise
    return process.returncode, output
