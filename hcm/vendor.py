"""Reviewed Hermes installation in an unprivileged process."""
import hashlib
import os
import re
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
from contextlib import contextmanager
import urllib.request

from hcm.privilege import write_record

URL = "https://hermesagent.com/install.sh"
DIGEST = "834210f073bf44b46d7831cb909287a5582de9dcad322c76e8fd7a70339faa39"
ARGS = ["--non-interactive", "--no-gateway-service", "--skip-browser", "--skip-computer-use"]
SYSTEM_TOOL_DIRECTORIES = (Path("/usr/bin"), Path("/usr/sbin"))


def plan(home):
    paths = [home / ".hermes", home / ".local/bin/hermes"]
    if any(os.path.lexists(path) for path in paths) or shutil.which("hermes"):
        raise ValueError("A Hermes installation or configuration already exists. Use discovery before changing it.")
    return installer_plan(paths)


def installer_plan(paths):
    status = subprocess.run(["/usr/bin/dpkg-query", "--show", "--showformat=${db:Status-Status}",
                             "libatomic1"], capture_output=True, timeout=5, check=False)
    if status.returncode or status.stdout != b"installed":
        raise ValueError("Install the Ubuntu libatomic1 prerequisite before running this installer.")
    if any(shutil.which(name, path="/usr/bin:/usr/sbin") is None
           for name in ("setpriv", "bash", "git", "curl", "tar", "sha256sum")):
        raise ValueError("The reviewed installer prerequisites are unavailable.")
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
            raise ValueError("Installer digest changed. This version requires qualification before execution.")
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
        raise ValueError(f"Installer exited with status {status}. Inspect discovered Hermes assets.")
    launcher = str(home / ".local/bin/hermes")
    command = ["/usr/bin/setpriv", "--no-new-privs", launcher]
    status, version = run_bounded([*command, "--version"], home=home, env=env, timeout=30, capture=True)
    if status or not version:
        raise ValueError("Hermes version check failed after installation.")
    status, diagnostics = run_bounded([*command, "doctor"], home=home, env=env, timeout=90, capture=True)
    if status == 1:
        findings = re.search(rb"Found ([0-9]+) issue\(s\) to address:", diagnostics or b"")
        if findings is not None:
            return version, int(findings.group(1))
    if status:
        raise ValueError("Hermes is installed, but its doctor command failed before reporting a result.")
    return version, None


def install(home, approved, record):
    result = {"status": "failed", "message": "Installer interrupted. Inspect discovered Hermes assets."}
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
        result["message"] = "Installer download, execution or verification failed. Run discovery before retrying."
    finally:
        write_record(record, result)
