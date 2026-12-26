"""Synthetic picker and discovery controls for the network-isolated Hermes interpreter."""
import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import select
import signal
import struct
import sys
import termios
import time


def answer(output, target, stage, model=None):
    # Prompt-toolkit redraws the previous prompt on accept and on Ctrl-C.
    text = re.sub(r"\x1b\[[?0-9;]*[a-zA-Z]", "", output.decode(errors="replace"))
    if stage == 0 and re.search(r"Choice [^\n]*:", text):
        if target is None:
            return b"\x03"
        numbers = re.findall(r"(?m)^.*?\s(\d+)\. " + re.escape(target) + r" \(", text)
        assert len(numbers) == 1
        return numbers[0].encode() + b"\r"
    if stage == 1 and target and re.search(re.escape(model or target + "model") + r".*?Choice [^\n]*:", text, re.S):
        return b"1\r"
    if 2 <= stage < 6 and "reasoning" in text.lower() and re.search(r"Choice [^\n]*:", text):
        return b"\r"


def select_provider(target, model=None):
    pid, fd = pty.fork()
    if pid == 0:
        os.environ.update(TERM="hcm-numbered", NO_COLOR="1", PROMPT_TOOLKIT_NO_CPR="1")
        fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 60, 140, 0, 0))
        os.execv("/opt/hermes/.venv/bin/hermes", ["hermes", "model", "--no-browser"])
    deadline = time.monotonic() + 32
    stage, output = 0, b""
    try:
        while time.monotonic() < deadline:
            if not select.select([fd], [], [], 1)[0]:
                continue
            try:
                block = os.read(fd, 8192)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                break
            if not block:
                break
            output = (output + block)[-32768:]
            reply = answer(output, target, stage, model)
            if reply:
                os.write(fd, reply)
                stage += 1
                output = b""
        else:
            raise TimeoutError("Picker failed to exit.")
        assert stage >= 2 if target else stage == 1
    finally:
        os.close(fd)
        if not os.waitpid(pid, os.WNOHANG)[0]:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)


def exercise():
    sys.path.insert(0, "/opt/hermes")
    root = Path("/tmp/picker")
    assert os.getuid() == 10000
    os.environ.update(HOME="/tmp", HERMES_HOME=str(root))
    root.mkdir(mode=0o700)
    from ruamel.yaml import YAML
    from hermes_cli.plugins import PluginManager
    from hermes_cli.main_provider_setup import _named_custom_provider_map
    from hermes_cli.config import load_config

    for directory, name in ((root, "activeprobe"), (Path("/tmp/held"), "heldprobe")):
        plugin = directory / "plugins" / name
        plugin.mkdir(parents=True)
        (plugin / "plugin.yaml").write_text(f'name: {name}\nversion: "1.0.0"\ndescription: inert\n')
        (plugin / "__init__.py").touch()
        (directory / "config.yaml").write_text(json.dumps({
            "custom_providers": [{"name": name, "base_url": "http://127.0.0.1:18888/v1"}]}))
    for names in ({item.name for item in PluginManager()._collect_directory_manifests()},
                  {row["name"] for row in _named_custom_provider_map(load_config()).values()}):
        assert "activeprobe" in names and "heldprobe" not in names
    print("PASS isolated plugin and provider discovery")

    providers = [dict(name=name, base_url=f"http://127.0.0.1:{port}/v1", discover_models=False,
                      model=name+"model", models=[name+"model"], api_mode="chat_completions")
                 for name, port in (("probealpha", 18901), ("probebeta", 18902))]
    settings = root / "config.yaml"
    current = dict(provider="custom", default="probealphamodel", base_url=providers[0]["base_url"])
    settings.write_text(json.dumps(dict(custom_providers=providers, model=current)))
    select_provider(None)
    assert YAML(typ="safe").load(settings.read_text())["model"] == current
    for row in reversed(providers):
        select_provider(row["name"])
        model = YAML(typ="safe").load(settings.read_text())["model"]
        assert model["provider"] == "custom" and model["default"] == row["model"]
        assert model["api_mode"] == row["api_mode"] and model["base_url"] == row["base_url"]
    print("PASS synthetic picker cancellation, change and return")


if __name__ == "__main__":
    exercise()
