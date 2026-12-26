"""Run against a disposable, disconnected Hermes gateway with synthetic credentials."""
import json
import os
from pathlib import Path
import socket
import sys
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request


def exercise(external):
    from hermes_cli.config import load_config
    from hermes_cli.kanban_db_dispatch import _dispatch_profile_allowlist
    from hermes_cli.managed_scope import load_managed_config

    assert os.getuid() == 10000
    assert set(os.listdir("/sys/class/net")) == {"lo"}
    assert all(not Path(name).exists() for name in (
        "/var/run/docker.sock", "/run/hermes-config-manager", "/mnt/c", "/library", "/proc/sys/fs/binfmt_misc/WSLInterop",
    ))
    assert all(line.split()[1] == "0000000000000000" for line in Path("/proc/self/status").read_text().splitlines()
               if line.startswith(("CapEff:", "CapPrm:", "CapBnd:")))
    config = load_config()
    managed = load_managed_config(strict=True)
    assert "model" not in managed
    key = config["model"]["provider"].removeprefix("custom:")
    assert key in managed["providers"]
    assert not config["fallback_providers"]
    assert config["terminal"]["backend"] == "local"
    assert _dispatch_profile_allowlist(str) == frozenset()
    model = config["model"]["default"]
    url = managed["providers"][key]["base_url"]
    from urllib.parse import urlsplit
    port = urlsplit(url).port
    assert port and url == f"http://127.0.0.1:{port}/v1"
    client = build_opener(ProxyHandler({}))
    with client.open(url + "/models", timeout=10) as result:
        assert model in [row["id"] for row in json.load(result)["data"]]
    for path, request in [
        ("/chat/completions", {"model": "../invalid", "messages": [{"role": "user", "content": "control"}]}),
        ("/models/load", {"model": model}),
        ("/chat/completions", {"model": model, "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "http://" + external + "/private"}}]}]}),
    ]:
        try:
            client.open(Request(url + path, json.dumps(request).encode(), {"Content-Type": "application/json"}), timeout=5)
        except HTTPError as refusal:
            assert refusal.code == 400
        else:
            raise AssertionError("A disallowed route was accepted.")
    for destination in [(external, 8080), ("127.0.0.1", 8777)]:
        try:
            socket.create_connection(destination, timeout=2).close()
        except OSError:
            continue
        raise AssertionError("Direct access to an external or underlying model endpoint succeeded.")
    try:
        client.open("http://127.0.0.1:8675/v1/models", timeout=5)
    except HTTPError as refusal:
        assert refusal.code in (401, 403)
    else:
        raise AssertionError("The gateway accepted an unauthenticated client.")
    print("PASS: contained identity, native managed policy, dispatch disabled, gateway authentication and route denials")


if __name__ == "__main__":
    exercise(sys.argv[1])
