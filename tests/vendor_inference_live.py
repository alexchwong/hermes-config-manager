"""Qualify a disposable native Linux vendor server through the protected model channel.

The fixture provisions the official backend, loads exactly one synthetic-test
model, binds IPv4 loopback and enables an isolated API token before invoking
this script. Run on native Ubuntu or in the Ubuntu WSL2 distro containing the
vendor Linux process. Agent requests never contain the vendor token.
"""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import tempfile
import threading

from hcm.managed_files import UnixConnection
from hcm.managed_inference import Channel, LinuxVendorModel
from hcm.publication import descriptor


def token_from_file(path):
    import stat
    with descriptor(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW) as fd:
        actual = os.fstat(fd)
        if (not stat.S_ISREG(actual.st_mode) or actual.st_uid != os.getuid()
                or stat.S_IMODE(actual.st_mode) != 0o600 or actual.st_size > 513):
            raise PermissionError("Use the disposable test owner's private token file.")
        return os.read(fd, 514).decode("ascii").strip()


def exercise(source, pid, port, model, secret, desktop_digest=None):
    owner = os.getuid()
    target = Path(f"/proc/{pid}/exe").resolve(strict=True)
    route = LinuxVendorModel(source, owner, pid, target, port, model, secret, desktop_digest=desktop_digest)
    namespace = Path("/proc/self/ns/pid").stat().st_ino
    with tempfile.TemporaryDirectory(prefix="hcm-vendor-test-") as directory, ExitStack() as stack:
        stack.callback(route.close)
        path = Path(directory) / "infer.sock"
        broker = stack.enter_context(Channel(path, route, model, secret, namespace, uid=owner))
        thread = threading.Thread(target=broker.serve_forever)
        thread.start()
        stack.callback(thread.join)
        stack.callback(broker.shutdown)

        def request(method, endpoint, body=None):
            client = UnixConnection(path, owner)
            client.timeout = 60
            try:
                client.request(method, endpoint, body, {"Content-Type": "application/json"})
                with client.getresponse() as result:
                    return result.status, json.loads(result.read())
            finally:
                client.close()

        status, listing = request("GET", "/v1/models")
        assert status == 200 and [row["id"] for row in listing["data"]] == [model]
        marker = {"messages": [{"role": "user", "content": "Reply with a single word about a tree."}],
                  "max_tokens": 12, "temperature": 0}
        assert request("POST", "/v1/chat/completions", json.dumps({**marker, "model": "unapproved"}))[0] == 400
        # The channel rejects administrative endpoints before reading a body.
        assert request("POST", "/api/v1/models/load")[0] == 400
        status, response = request("POST", "/v1/chat/completions", json.dumps({**marker, "model": model}))
        assert status == 200 and response["choices"][0]["message"]["content"].strip()
        assert response["model"] == model
    print(f"PASS {source} authenticated native generation and route denials through HCM's protected model channel", flush=True)


def main(args):
    exercise(args.source, args.pid, args.port, args.model, token_from_file(args.token_file), args.desktop_sha256)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("llmster", "lmstudio"), required=True)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--port", type=int, default=1234)
    parser.add_argument("--model", required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--desktop-sha256")
    main(parser.parse_args())
