"""Exercise real sign-in shortcuts on the disposable Windows files runner only."""
import contextlib
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import threading
import time


def change_shortcut(owner, helper, key, port, mode, enable):
    import json
    from hcm import managed_service as service
    from installed_boundary import terminal
    from installed_model_route import command

    _, row = service.windows_startup(owner.pw_uid, key, helper)
    assert row["enabled"] != enable and row["mode"] == mode
    args = command(owner, "windows-startup", row["reference"], "--assignments", json.dumps({key: enable}),
                   "--review-until", str(int(time.monotonic()) + 120))
    print("CONFIRM", port, key, flush=True)
    status, output = terminal(args, [], seconds=100)
    assert status == 0, output[-300:]
    assert (key in helper.owned_startups()) == enable


def ubuntu():
    import pwd
    from hcm import managed_service as service
    from installed_boundary import terminal
    from installed_model_route import command

    owner = pwd.getpwnam("hcm-browser-owner")
    code = input().strip()
    result, _ = terminal(command(owner, "helper-pair"), [("pairing code: ", code)])
    assert result == 0, "The test helper did not pair"
    helper = service.HelperClient(service.HELPER_SOCKET)
    keys = {row["port"]: key for key, row in service.windows_candidates(owner.pw_uid, helper).items()}
    assert set(keys) == {11434, 19315, 19316}, "Unexpected Windows listener list"
    for enable in (True, False):
        for port, mode in ((11434, "serve"), (19315, "single"), (19316, "router")):
            key = keys[port]
            change_shortcut(owner, helper, key, port, mode, enable)
        print("ENABLED" if enable else "DISABLED", flush=True)
        assert input().strip() == "checked"
    helper.unpair()


def open_console(work):
    from winpty import PtyProcess
    # PowerShell Core may pass an incompatible module path to Windows PowerShell.
    # Require the same native certificate store used by the installed helper.
    subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                    "if (-not (Test-Path Cert:\\CurrentUser\\My)) { exit 1 }"], check=True, timeout=20)
    console = PtyProcess.spawn(["powershell.exe", "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass",
                                "-File", str(Path("hermes-config-manager-windows.ps1").resolve()),
                                "-ManagedModel"], dimensions=(60, 240))
    work.callback(console.close)
    chunks = queue.Queue()

    def read():
        try:
            while console.isalive():
                chunks.put(console.read(1024))
        except (EOFError, ConnectionAbortedError):
            pass

    def wait(pattern):
        end = time.monotonic() + 90
        seen = ""
        while time.monotonic() < end:
            seen += chunks.get(timeout=60)
            clean = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", seen)
            match = re.search(pattern, clean)
            if match:
                return match
        raise AssertionError("Expected helper prompt did not appear")

    threading.Thread(target=read, daemon=True).start()
    wait("Type yes and press Enter")
    console.write("yes\r")
    code = wait(r"Pairing code: ([a-f0-9]{64}\.[A-Za-z0-9_-]{43})")[1]

    def confirm():
        wait("Press Y to confirm or N to cancel")
        console.write("Y")
    return code, confirm


def ordinary_profile():
    import ctypes
    # Windows PowerShell can write a UTF-8 preamble to redirected stdin.
    sys.stdin.reconfigure(encoding="utf-8-sig")
    identity = subprocess.check_output(["whoami.exe"], text=True).strip().split("\\")[-1]
    if identity.lower() != "hcmstartuptest" or sys.stdout.isatty():
        raise SystemExit("Requires the disposable standard account and private pipes.")

    def folder(number):
        path = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, number | 0x8000, None, 0, path):
            raise RuntimeError("Could not resolve the test user's folders.")
        return Path(path.value)

    # The alternate logon can inherit environment variables from the runner.
    profile = folder(0x28)
    if profile.name.lower() != identity.lower():
        raise SystemExit("Unexpected profile.")
    local = folder(0x1C)
    startup = folder(0x07)
    temp = local / "Temp"
    temp.mkdir(exist_ok=True)
    os.environ.update(USERPROFILE=str(profile), USERNAME=identity, APPDATA=str(folder(0x1A)),
                      LOCALAPPDATA=str(local), TEMP=str(temp), TMP=str(temp))
    return startup


def windows():
    startup = ordinary_profile()
    root = Path(os.environ["LOCALAPPDATA"]) / "Programs/Ollama"
    assert not root.exists() and startup.is_dir() and not (startup / "Ollama.lnk").exists()
    prior = set(startup.iterdir())
    (root / "lib").mkdir(parents=True)
    launcher = root / "ollama app.exe"
    program = root / "ollama.exe"
    llama = root / "llama-server.exe"
    template = root / "lib/Ollama.lnk"
    model = root / "cold.gguf"
    model.touch()
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([compiler, "/nologo", "/platform:x64", "/out:" + str(program),
                    Path(__file__).with_name("WindowsServerFixture.cs")], check=True, stdout=subprocess.DEVNULL, timeout=30)
    shutil.copyfile(program, launcher)
    shutil.copyfile(program, llama)
    subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                    "$link = (New-Object -ComObject WScript.Shell).CreateShortcut($env:TEST_LINK); "
                    "$link.TargetPath = $env:TEST_TARGET; $link.Save()"],
                   env={**os.environ, "TEST_LINK": str(template), "TEST_TARGET": str(launcher)},
                   stdout=subprocess.DEVNULL, check=True)
    launches = [[program, "serve"], [llama, "--port", "19315", "--model", model],
                [llama, "--port", "19316", "--offline", "--models-dir", root]]
    with contextlib.ExitStack() as work:
        children = []
        for args in launches:
            child = work.enter_context(subprocess.Popen(args, cwd=root, stdout=subprocess.PIPE, text=True,
                                                       env={**os.environ, "OLLAMA_HOST": "127.0.0.1:11434"}))
            work.callback(child.kill)
            assert child.stdout.readline().strip() == "ready"
            children.append(child)
        code, confirm = open_console(work)
        print(code, flush=True)
        links = set()
        phases = []
        for line in sys.stdin:
            if line.startswith("CONFIRM "):
                _, port, key = line.split()
                assert re.fullmatch("hcm-[a-f0-9]{16}", key)
                links.add(startup / ("Ollama.lnk" if port == "11434" else key + ".lnk"))
                confirm()
            elif line.strip() == "ENABLED":
                assert len(links) == 3 and set(startup.iterdir()) == prior | links
                assert (startup / "Ollama.lnk").read_bytes() == template.read_bytes()
                for child in children:
                    assert child.poll() is None
                    child.terminate()
                    assert not child.communicate(timeout=10)[0].strip()
                phases.append("enabled")
                print("checked", flush=True)
            elif line.strip() == "DISABLED":
                assert set(startup.iterdir()) == prior
                phases.append("disabled")
                print("checked", flush=True)
        assert phases == ["enabled", "disabled"]


if __name__ == "__main__":
    if os.name == "nt" and sys.argv[1:] == ["--native"]:
        windows()
    elif sys.platform == "linux" and sys.argv[1:] == ["--disposable"]:
        sys.stdin.reconfigure(encoding="utf-8-sig")
        ubuntu()
    else:
        raise SystemExit("Use the disposable Windows startup fixture.")
