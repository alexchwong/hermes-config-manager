"""Opt-in Ollama and llama.cpp qualification. Only fixed commands on disposable hosted runners."""
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sys
import socket
import subprocess
import tempfile
import time
from http.client import HTTPConnection

from provider_model import acquire_model

OWNER = "hcm-browser-owner"
INSIDE = "/var/tmp/hcm-browser-source"
PYTHON = "/usr/bin/python3"


def metadata(url):
    return json.loads(subprocess.check_output(["curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
                                               "--max-filesize", "2097152", "--max-time", "40", url], timeout=45))


def package(folder, url, digest):
    archive = folder / url.split("/")[-1]
    subprocess.run(["curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--max-time", "600",
                    "-o", archive, url], check=True, timeout=610)
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("The package did not match its release SHA-256.")
    print(f"Verified {url} SHA-256 {digest}", flush=True)
    if archive.name == "OllamaSetup.exe":
        destination = Path(os.environ["LOCALAPPDATA"]) / "Programs/Ollama"
        if destination.exists():
            raise ValueError("Expected a fresh disposable Ollama profile.")
        subprocess.run([archive, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], check=True, timeout=300)
        if not (destination / "lib/Ollama.lnk").is_file():
            raise ValueError("Missing vendor startup template.")
        return destination
    destination = folder / "runtime"
    destination.mkdir()
    subprocess.run(["tar", "-xf", archive, "-C", destination], check=True, timeout=180)
    return destination


def launch(binary, product, mode, model, port):
    if product == "ollama" and mode == "serve":
        return [binary, "serve"]
    if product != "llama.cpp" or mode not in ("single", "router"):
        raise ValueError("Unexpected qualification mode.")
    args = [binary, "--host", "127.0.0.1", "--port", str(port), "--offline"]
    if mode == "single":
        return [*args, "--model", model, "--alias", "hcm-small", "--gpu-layers", "0"]
    return [*args, "--models-dir", model.parent]


def listing(port, path):
    client = HTTPConnection("127.0.0.1", port, timeout=8)
    try:
        client.request("GET", path)
        response = client.getresponse()
        if response.status != 200:
            raise OSError("Server is not ready.")
        return json.load(response)
    finally:
        client.close()


def wait_for_server(process, port, mode):
    deadline = time.monotonic() + 120
    while process.poll() is None and time.monotonic() < deadline:
        try:
            if mode == "serve":
                return listing(port, "/api/status")["cloud"]["disabled"]
            if mode == "router":
                row, = listing(port, "/models")["data"]
                if row["status"]["value"] != "unloaded":
                    raise AssertionError("The offline router unexpectedly loaded a model.")
            else:
                row, = listing(port, "/v1/models")["data"]
            return row["id"]
        except (ConnectionError, OSError):
            time.sleep(.5)
    raise AssertionError("The CPU server did not open its model API.")


def installed(windows, source):
    args = [PYTHON, "tests/installed_model_route.py", "--qualify-native", OWNER, source]
    if windows:
        return ["wsl.exe", "-d", "Ubuntu-24.04", "-u", "root", "--cd", INSIDE, "--exec", *args]
    return ["sudo", "-n", *args]


def exercise(windows, product, mode, binary, model, owner):
    source = ("windows-" + product.replace(".", "-")) if windows else product
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    if product == "ollama":
        port = 11434
    prefix = [] if windows else ["sudo", "-n", "-u", OWNER, "-H", "--"]
    env = os.environ.copy()
    manager = []
    if not windows:
        uid = subprocess.check_output(["id", "-u", OWNER], text=True).strip()
        subprocess.run(["sudo", "-n", "systemctl", "start", f"user@{uid}.service"], check=True, timeout=45)
        manager = ["env", "XDG_RUNTIME_DIR=/run/user/" + uid, "systemd-run", "--user", "--scope", "--quiet", "--"]
    start = launch(binary, product, mode, model, port)

    @contextmanager
    def server():
        with subprocess.Popen([*prefix, *manager, *start], cwd=owner if windows else "/tmp", env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
            try:
                observed = wait_for_server(process, port, mode)
                yield observed
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=30)

    with ExitStack() as work:
        active = work.enter_context(ExitStack())
        observed = active.enter_context(server())
        if mode == "serve":
            if windows and observed is not True:
                raise AssertionError("Check effective Windows Ollama cloud disablement.")
            if listing(port, "/api/version")["version"] != "0.40.26":
                raise ValueError("Qualification requires the reviewed Ollama release.")
            modelfile = model.parent / "Modelfile"
            name = "hcm-small:latest"
            subprocess.run([*prefix, binary, "create", name, "-f", modelfile], env=env, cwd=owner if windows else "/tmp",
                           check=True, timeout=240, stdout=subprocess.DEVNULL)
        else:
            name = observed
        if windows:
            from windows_startup import open_console
            code, confirm = open_console(work)
            outgoing, incoming = sys.__stdout__, sys.stdin
        else:
            child = work.enter_context(subprocess.Popen(installed(False, source), stdin=subprocess.PIPE,
                                                        stdout=subprocess.PIPE, text=True))
            work.callback(child.kill)
            outgoing, incoming = child.stdin, child.stdout
        print(json.dumps([code if windows else None, port, name, observed is False, mode]), file=outgoing, flush=True)
        restarts = 0
        for line in incoming:
            if windows and line.strip() == "DONE " + mode:
                break
            if windows and line.startswith(f"CONFIRM {port} "):
                confirm()
            elif line.strip() == "RESTART":
                active.close()
                fresh = active.enter_context(server())
                if mode == "serve":
                    assert fresh is True, "Ollama cloud was not disabled after restart."
                else:
                    assert fresh == name, "The model identity changed during restart."
                restarts += 1
                print("ready", file=outgoing, flush=True)
            elif line.startswith("PASS "):
                print(line, end="", flush=True)
        else:
            if windows:
                raise AssertionError("Missing installed qualification result.")
            assert child.wait(30) == 0
        assert restarts >= 3
    print(f"PASS {source} {mode} role changes and {restarts} verified restarts", flush=True)


def qualify(job, acquire):
    windows = job.startswith("windows-")
    if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted" or windows != (os.name == "nt"):
        raise SystemExit("Select a matching disposable hosted runner.")
    product = "ollama" if "ollama" in job else "llama.cpp"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=windows) as temp:
        root = Path(temp).resolve()
        runtime = acquire(job, metadata, lambda url, digest: package(root, url, digest), None)
        model = acquire_model(runtime / "hcm-models")
        program = "ollama" if product == "ollama" else "llama-server"
        binary, = runtime.rglob(program + (".exe" if windows else ""))
        if binary.is_symlink() or not binary.is_file() or not binary.resolve().is_relative_to(runtime):
            raise ValueError("Unexpected release executable.")
        if windows:
            owner = Path.home()
            if product == "ollama":
                # The disposable test account starts with cloud disabled.
                settings = owner / ".ollama"
                settings.mkdir(exist_ok=False)
                (settings / "server.json").write_text('{"disable_ollama_cloud":true}')
        else:
            owner = Path("/home") / OWNER
            target = owner / "qualification"
            binary, model = target / binary.relative_to(runtime), target / model.relative_to(runtime)
        if product == "ollama":
            (runtime / "hcm-models/Modelfile").write_text(f'FROM "{model}"\n')
        if not windows:
            subprocess.run(["sudo", "-n", "cp", "-a", runtime, target], timeout=180, check=True)
            subprocess.run(["sudo", "-n", "chown", "-R", OWNER, target], timeout=90, check=True)
        for mode in (("serve",) if product == "ollama" else ("single", "router")):
            exercise(windows, product, mode, binary, model, owner)
