"""End-to-end TLS pairing and inference using the real native-helper wire protocol."""
import argparse
from contextlib import ExitStack, closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hcm.vendor_model import WindowsVendorModel, ModelRefused

from vendor_api_fixture import MODEL, TOKEN, VENDOR


def generate(target, directory):
    query = {"model": MODEL, "messages": [{"role": "user", "content": "paired Windows marker"}]}
    headers = {"Content-Type": "application/json", "Connection": "close", "Authorization": "Bearer " + TOKEN}
    with ExitStack() as stack:
        if os.name == "nt":
            client = stack.enter_context(target.connection())
        else:
            from hcm.managed_files import UnixConnection
            from hcm.managed_inference import Channel
            path = directory / "model.sock"
            namespace = Path("/proc/self/ns/pid").stat().st_ino
            broker = stack.enter_context(Channel(path, target, MODEL, TOKEN, namespace, uid=os.getuid()))
            thread = threading.Thread(target=broker.serve_forever)
            thread.start()
            stack.callback(thread.join)
            stack.callback(broker.shutdown)
            client = stack.enter_context(closing(UnixConnection(path, os.getuid())))
            client.request("POST", "/v1/chat/completions", json.dumps({**query, "model": "unapproved"}), headers)
            with client.getresponse() as response:
                assert response.status == 400
        client.request("POST", "/v1/chat/completions", json.dumps(query), headers)
        with client.getresponse() as response:
            assert response.status == 200
            assert json.load(response)["choices"][0]["message"]["content"] == "PINE"


def check(source, powershell, directory, wsl=None):
    binary = directory / "LM Studio.exe"
    shutil.copyfile(sys.executable, binary)
    binary.chmod(0o700)
    model_file, received = directory / "loaded", directory / "received"
    model_file.write_text("2048")
    with binary.open("rb") as contents:
        digest = hashlib.file_digest(contents, "sha256").hexdigest()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    vendor_code = VENDOR.replace('(sys.argv[1], 0)', '(sys.argv[1], 1234)')
    env = {**os.environ, "PYTHONHOME": sys.base_prefix, "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]}
    with subprocess.Popen([binary, "-c", vendor_code, "127.0.0.1", model_file, received],
                          text=True, stdout=subprocess.PIPE, env=env) as vendor:
        try:
            model_port, pid = vendor.stdout.readline().split()
            assert model_port == "1234"
            env["HCM_FIXTURE_MODEL_PID"] = pid
            if os.name == "nt":
                entry = ROOT / "hermes-config-manager-windows.ps1"
                options = ["-ManagedModel", "-ModelSource", source, "-ModelDigest", digest, "-RelayPort", str(port)]
            else:
                entry = ROOT / "tests/windows-model-relay-fixture.ps1"
                options = [source, digest, str(port)]
            with subprocess.Popen([powershell, "-NoLogo", "-NoProfile", "-File", entry, *options],
                                  stdout=subprocess.PIPE, text=True, env=env) as relay:
                try:
                    assert "bound to" in relay.stdout.readline()
                    code = relay.stdout.readline().removeprefix("Pairing code: ").strip()
                    assert len(code) == 108
                    for wrong in ("0" * 64 + code[64:], code[:65] + "A" * 43):
                        try:
                            WindowsVendorModel(source, port, MODEL, TOKEN, wrong)
                        except (OSError, ModelRefused):
                            pass
                        else:
                            raise AssertionError("An unpaired Windows model route was accepted.")
                    try:
                        WindowsVendorModel("windows-llmster", port, MODEL, TOKEN, code)
                    except (ValueError, ModelRefused):
                        pass
                    else:
                        raise AssertionError("A retired Windows source accepted a live pairing.")
                    target = WindowsVendorModel(source, port, MODEL, TOKEN, code)
                    approval = target.approval()
                    assert approval["identity"]["pid"] == int(pid)
                    assert approval["identity"]["sha256"] == digest
                    WindowsVendorModel(source, port, MODEL, TOKEN, code, expected=approval)
                    generate(target, directory)
                    expected = ["paired Windows marker"]
                    if wsl:
                        from wsl_relay_ssh import wsl_exec
                        with wsl.connect(port):
                            subprocess.run(wsl_exec(wsl.distro, "python3", "tests/installed_model_route.py",
                                                    "--disposable-windows", wsl.owner, source, str(port)),
                                           input=code + "\n", text=True, check=True, timeout=240)
                        expected.append("installed WSL Windows model marker")
                    assert received.read_text().splitlines() == expected
                    model_file.write_text("4096")
                    try:
                        with target.connection():
                            raise AssertionError("A changed model received a connection.")
                    except ModelRefused:
                        pass
                    vendor.terminate()
                    vendor.wait(timeout=10)
                    try:
                        target.probe()
                    except (OSError, ModelRefused):
                        pass
                    else:
                        raise AssertionError("A stopped native listener was trusted.")
                    print(f"PASS {source} TLS pairing, process identity, generation and drift refusal", flush=True)
                finally:
                    relay.terminate()
        finally:
            if vendor.poll() is None:
                vendor.terminate()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--powershell", default="powershell.exe" if os.name == "nt" else "pwsh")
    parser.add_argument("--installed-wsl", nargs=2, metavar=("DISTRO", "OWNER"))
    args = parser.parse_args()
    if args.installed_wsl and os.name != "nt":
        parser.error("--installed-wsl runs from Windows")
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        forward = None
        if args.installed_wsl:
            from wsl_relay_ssh import WslRelayForward
            forward = WslRelayForward(*args.installed_wsl, directory)
        for selected in ("windows-lmstudio",):
            fixture = directory / selected
            fixture.mkdir()
            check(selected, args.powershell, fixture, forward)
