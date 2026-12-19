"""Reviewed Hermes installation in an unprivileged process."""
import hashlib
import os
import re
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import tempfile
import time
from contextlib import contextmanager
import urllib.request

from hcm.privilege import write_record

URL = "https://hermesagent.com/install.sh"
DIGEST = "834210f073bf44b46d7831cb909287a5582de9dcad322c76e8fd7a70339faa39"
ARGS = ["--non-interactive", "--no-gateway-service", "--skip-browser", "--skip-computer-use"]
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


def local_upgrade_plan(home, stable):
    from hcm import versions

    launcher, checkout, head, identity, modified = upgrade_checkout(home)
    installed = versions.hermes_version(checkout)
    warning = "Hermes may pause or restart gateways and rebuild Desktop. Read and respond to the updater prompts."
    if modified:
        warning += " The checkout has local changes or Git could not confirm it is clean. Review those changes before continuing."
    return {"path": str(checkout), "head": head, "identity": identity,
            "installedVersion": installed, "stableReleaseSeen": stable,
            "argv": [str(launcher), "update"], "terminal": upgrade_terminal(),
            "effect": "Run hermes update in a terminal as your user. It uses your configured update channel, not a pinned version.",
            "warning": warning}


def upgrade_plan(home, expected):
    from hcm import versions

    plan = local_upgrade_plan(home, expected)
    comparison = versions.check("hermes", plan["installedVersion"])
    if comparison["latest"] != expected or comparison["status"] != "Newer version available":
        raise ValueError("The installed version or stable release changed. Check again before upgrading.")
    return plan


def run_upgrade_terminal(home, terminal, argv, env, state):
    # The terminal exit code is not necessarily the exit code of its child.
    # A private marker written by the child is the only evidence of completion.
    wrapper = '''result=$1
shift
"$@"
status=$?
printf '%s\\n' "$status" > "$result.tmp" && /usr/bin/mv -T -- "$result.tmp" "$result"
exit "$status"
'''
    with tempfile.TemporaryDirectory(prefix="hermes-terminal-", dir=state) as directory:
        result = Path(directory) / "exit-status"
        command = [*terminal, "/usr/bin/setpriv", "--no-new-privs", "/bin/sh", "-c", wrapper,
                   "hermes-update", str(result), *argv]
        process = subprocess.Popen(command, cwd=home, env=env, stdin=subprocess.DEVNULL, start_new_session=True)
        while not result.is_file() and process.poll() is None:
            time.sleep(0.25)
        try:
            return int(result.read_text())
        except FileNotFoundError:
            return None
        finally:
            # A terminal profile can keep its window open after the command.
            if process.poll() is None:
                from threading import Thread
                Thread(target=process.wait, daemon=True).start()


def upgrade(home, plan, record):
    from hcm import versions
    from hcm.agents import vendor_environment

    result = {"status": "failed", "message": "Hermes upgrade could not be verified. Run hermes --version and hermes doctor before starting gateways."}
    try:
        if local_upgrade_plan(home, plan["stableReleaseSeen"]) != plan:
            raise ValueError("The checkout or terminal changed. Review a new plan.")
        env = vendor_environment(home, home / ".hermes")
        env.update({k: os.environ[k] for k in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR",
                                               "XDG_CONFIG_HOME", "XDG_DATA_HOME", "DBUS_SESSION_BUS_ADDRESS") if k in os.environ})
        env["PATH"] = str(home / ".local/bin") + ":" + env["PATH"]
        status = run_upgrade_terminal(home, plan["terminal"], plan["argv"], env, record.parent)
        if status is None or status == 130:
            result.update(status="interrupted", message="The Hermes updater was interrupted or the terminal closed before it reported completion. Rescan and run hermes --version before starting another update.")
            return
        if status:
            raise ValueError(f"Hermes update exited with status {status}. Check the installation before retrying.")
        observed = versions.hermes_version(Path(plan["path"]))
        if not observed:
            raise ValueError("Hermes update finished, but HCM could not verify the installed version. Run hermes --version and hermes doctor before starting gateways.")
        if observed == plan["installedVersion"]:
            result.update(status="unchanged", message=f"Hermes update finished. The reported version is still {observed}.")
        else:
            result.update(status="verified", message=f"Hermes update finished. Installed version: {observed} (previously {plan['installedVersion']}).")
    except ValueError as error:
        result["message"] = str(error)
    except OSError:
        pass
    finally:
        write_record(record, result)


def plan(home):
    paths = [home / ".hermes", home / ".local/bin/hermes"]
    if any(os.path.lexists(path) for path in paths) or shutil.which("hermes"):
        raise ValueError("A Hermes installation or configuration already exists. Use discovery before changing it.")
    return installer_plan(paths)


def installer_plan(paths):
    status = subprocess.run(["/usr/bin/dpkg-query", "--show", "--showformat=${db:Status-Status}",
                             "libatomic1"], capture_output=True, timeout=5, check=False)
    if status.returncode or status.stdout != b"installed":
        raise ValueError("Install libatomic1 in Ubuntu with sudo apt install libatomic1, then retry installation.")
    packages = {"setpriv": "util-linux", "bash": "bash", "git": "git", "curl": "curl",
                "tar": "tar", "sha256sum": "coreutils"}
    missing = [name for name in packages if not shutil.which(name, path="/usr/bin:/usr/sbin")]
    if missing:
        install = " ".join(packages[name] for name in missing)
        raise ValueError(f"Missing installer tools: {', '.join(missing)}. In Ubuntu run sudo apt install {install}, then retry.")
    return {"url": URL, "sha256": DIGEST,
            "argv": ["/usr/bin/setpriv", "--no-new-privs", "/bin/bash", "<verified installer>", *ARGS],
            "paths": [str(path) for path in paths],
            "effect": "Install Hermes as your Linux user using the reviewed installer. Desktop and the gateway are separate."}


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


@contextmanager
def prepared_installer(home, state):
    with tempfile.TemporaryDirectory(prefix="hcm-install-", dir=state) as directory:
        root = Path(directory)
        tools = root / "tools"
        tool_path(tools)
        with urllib.request.urlopen(URL, timeout=30) as response:
            source = response.read(256 * 1024 + 1)
        if hashlib.sha256(source).hexdigest() != DIGEST:
            raise ValueError("Installer digest changed. This version requires qualification before execution. Do not run this installer. Check for a trusted HCM update.")
        installer = root / "installer.sh"
        installer.write_bytes(source)
        installer.chmod(0o600)
        env = {"HOME": str(home), "USER": home.owner(), "LOGNAME": home.owner(),
               "PATH": str(tools), "LC_ALL": "C.UTF-8", "TERM": "dumb"}
        yield installer, env


def install_prepared(home, approved, installer, env):
    status, _ = run_bounded([*approved["argv"][:3], str(installer), *approved["argv"][4:]],
                            home=home, env=env, timeout=900)
    if status:
        raise ValueError(f"Installer exited with status {status}. Inspect discovered Hermes assets. Rescan the launcher and source directory before repeating installation.")
    launcher = str(home / ".local/bin/hermes")
    command = ["/usr/bin/setpriv", "--no-new-privs", launcher]
    status, version = run_bounded([*command, "--version"], home=home, env=env, timeout=30, capture=True)
    if status or not version:
        raise ValueError("Hermes version check failed after installation. Run hermes --version and hermes doctor before starting gateways.")
    status, diagnostics = run_bounded([*command, "doctor"], home=home, env=env, timeout=90, capture=True)
    if status == 1:
        findings = re.search(rb"Found ([0-9]+) issue\(s\) to address:", diagnostics or b"")
        if findings is not None:
            return version, int(findings.group(1))
    if status:
        raise ValueError("Hermes is installed, but its doctor command failed before reporting a result. Run hermes doctor in Ubuntu and resolve any reported issues before starting a gateway.")
    return version, None


def install(home, approved, record):
    result = {"status": "failed", "message": "Installer interrupted. Inspect discovered Hermes assets. Rescan the launcher and source directory before repeating installation."}
    try:
        if plan(home) != approved:
            raise ValueError("Installer preconditions changed. Review a new plan.")
        with prepared_installer(home, record.parent) as (installer, env):
            version, findings = install_prepared(home, approved, installer, env)
        if findings is not None:
            result.update(status="installed with findings",
                          message=f"Hermes installed. Doctor reported {findings} issues. Run the vendor diagnostic in your terminal for details.")
            return
        message = "Hermes installation, version and doctor checks completed."
        if b"v1." not in version:
            message += " Hermes did not report a 1.x version."
        result.update(status="verified", message=message)
    except ValueError as error:
        result["message"] = str(error)
    except (OSError, subprocess.SubprocessError):
        result["message"] = "Installer download, execution or verification failed. Run discovery before retrying. Check network access, disk space and any partially installed files."
    finally:
        write_record(record, result)
