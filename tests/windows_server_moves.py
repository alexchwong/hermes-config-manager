"""Disposable Windows hosts only. Keep the fixture programs separate from the real helper."""
from contextlib import ExitStack
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile

from windows_model_route import Helper, TOKEN
from wsl_windows_foundation import DISTRO, SOURCE


def exercise(root):
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    llama, ollama = root / "llama-server.exe", root / "ollama.exe"
    subprocess.run([compiler, "/nologo", "/platform:x64", "/out:" + str(llama),
                    Path(__file__).with_name("WindowsServerFixture.cs")], check=True, timeout=30)
    shutil.copyfile(llama, ollama)
    models = root / "models"
    models.mkdir()
    cold = models / "cold.gguf"
    cold.touch()
    with ExitStack() as sockets:
        ports = []
        for _ in range(3):
            sock = sockets.enter_context(socket.socket())
            sock.bind(("127.0.0.1", 0))
            ports.append(str(sock.getsockname()[1]))
    programs = {
        "windows-ollama": [[ollama, "serve"]],
        "windows-llama-cpp": [[llama, "--port", ports[1], "--model", cold],
                              [llama, "--port", ports[2], "--offline", "--models-dir", models, "--api-key", TOKEN]],
    }
    deliveries = {port: [] for port in ports}
    with ExitStack() as work:
        running = {name: {} for name in programs}

        def start(name):
            group = running[name]
            assert not group
            for args in programs[name]:
                port = ports[0] if args[0] == ollama else args[2]
                process = work.enter_context(subprocess.Popen(
                    args, cwd=root, stdout=subprocess.PIPE, text=True,
                    env={**os.environ, "OLLAMA_HOST": "127.0.0.1:" + ports[0]}))
                work.callback(process.kill)
                assert process.stdout.readline().strip() == "ready"
                group[port] = process

        # The owner confirms all three programs at the initial console prompt.
        # Subsequent starts reuse the same program, digest and port.
        for name in programs:
            start(name)
        helper = Helper("powershell.exe", 12431, profile=root)
        work.callback(helper.stop)
        inside = work.enter_context(subprocess.Popen(
            ["wsl.exe", "--distribution", DISTRO, "--user", "root", "--cd", SOURCE, "--exec", "python3",
             "tests/installed_model_route.py", "--windows-servers", "hcm-browser-owner"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, errors="replace"))
        work.callback(inside.kill)
        print(helper.code, *ports, file=inside.stdin, flush=True)
        for line in inside.stdout:
            print(line, end="", flush=True)
            command, _, name = line.strip().partition(" ")
            if name not in programs:
                continue
            if command == "START":
                if not running[name]:
                    start(name)
                print(*(child.pid for child in running[name].values()), file=inside.stdin, flush=True)
            elif command == "STOP":
                assert running[name]
                for port, process in running[name].items():
                    process.terminate()
                    deliveries[port].extend(process.communicate(timeout=10)[0].splitlines())
                running[name].clear()
                print("stopped", file=inside.stdin, flush=True)
        assert inside.wait(30) == 0 and not any(running.values())
    assert list(deliveries.values()) == [["small:7b", "small:7b", "remote"], ["same:7b"], ["same:7b"]], deliveries
    print("PASS native Windows Ollama and llama.cpp process replacement and exact deliveries", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        exercise(Path(directory).resolve())
