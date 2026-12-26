"""Cloud's network block through the installed service, its real terminal and the pinned image. Called by installed_model_route.py."""
import json
import os
from pathlib import Path
import pty
import select
import signal
import subprocess
import time

import cloud_boundary_proof as proof
from hcm import cloud_boundary, managed_guard, managed_runtime, managed_service
from hcm.managed_service import CLOUD_SETUP, CLOUD_TABLE, HELPER_CODE, SERVICE, STATE, replace_private

PYTHON = managed_service.PYTHON
CONNECT = ("import socket,sys\ntry:\n s=socket.create_connection((sys.argv[1],int(sys.argv[2])),4); s.sendall((sys.argv[3]+'\\n').encode());"
           " print('connected')\nexcept OSError as e: print(type(e).__name__)")


def terminal(arguments, answers, *, seconds=200, kill_after=None):
    """Answer the owner's private terminal. Returns its exit status and text."""
    child, screen = pty.fork()
    if not child:
        os.execv(arguments[0], arguments)
    text, waiting, limit = "", list(answers), time.monotonic() + seconds
    try:
        while time.monotonic() < limit:
            if kill_after and kill_after():
                os.killpg(child, signal.SIGKILL)  # Its Docker client too, so nothing asks the container to stop.
                break
            if not select.select([screen], [], [], .3)[0]:
                continue
            try:
                data = os.read(screen, 4096)
            except OSError:
                break
            if not data:
                break
            text += data.decode(errors="replace")
            if waiting and waiting[0][0] in text:
                os.write(screen, (waiting.pop(0)[1] + "\n").encode())
        else:
            os.killpg(child, signal.SIGKILL)
            raise AssertionError("The private terminal did not finish: " + text[-600:])
        return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]), text
    finally:
        os.close(screen)


def tables():
    return cloud_boundary.listed() & set(cloud_boundary.TABLES)


def reach(container, host, port, token):
    return managed_runtime.run_engine("exec", container, PYTHON, "-I", "-c", CONNECT, host, str(port), token, timeout=20).decode().strip()


def exercise(owner, cloud, command, activate, status, image):
    """Block, approval, use, withdrawal, service loss and a killed setup terminal."""
    operation = lambda name: command(owner, name, status(owner)["providerReference"])
    assert len(tables()) == 1, "The installed service holds no single Cloud table."
    home = Path(managed_runtime.inspect("volume", "hcm-cloud-home")["Mountpoint"])
    config = home / "config.yaml"
    original = config.read_bytes() if config.exists() else None
    proof.clear()
    network = managed_runtime.inspect("network", managed_runtime.CLOUD_NETWORK)
    gateway = network["IPAM"]["Config"][0]["Gateway"]
    remote = host = None
    try:
        proof.run("ip", "netns", "add", "hcmboundary")
        proof.run("ip", "link", "add", "hcmb0", "type", "veth", "peer", "name", "hcmb1", "netns", "hcmboundary")
        proof.run("ip", "addr", "add", proof.LINK + "/30", "dev", "hcmb0")
        proof.run("ip", "link", "set", "hcmb0", "up")
        for item in (["addr", "add", "198.18.7.2/30", "dev", "hcmb1"], ["link", "set", "hcmb1", "up"], ["link", "set", "lo", "up"],
                     ["addr", "add", proof.SERVER + "/32", "dev", "lo"], ["route", "add", "default", "via", proof.LINK]):
            proof.run("ip", "-n", "hcmboundary", *item)
        proof.run("ip", "route", "add", proof.SERVER + "/32", "via", "198.18.7.2")
        remote, host = proof.Receiver(("ip", "netns", "exec", "hcmboundary")), proof.Receiver()

        activate(owner, "cloud")
        for name, address, receiver in (("this computer", gateway, host), ("another computer", proof.SERVER, remote)):
            control = managed_runtime.run_engine("run", "--rm", "--network", "bridge", "--entrypoint", PYTHON, managed_runtime.IMAGE, "-I", "-c",
                                                 CONNECT, address, str(proof.PORT), "control", timeout=60).decode().strip()
            found = reach(cloud, address, proof.PORT, "cloud")
            time.sleep(.3)
            assert control == "connected" and receiver.got("control"), f"No working control for {name}: {control}"
            assert found != "connected" and not receiver.got("cloud"), f"Cloud reached {name}."
        assert reach(cloud, "9.9.9.9", 53, "public") == "connected", "Cloud lost public internet access."
        print("PASS the installed Cloud role reaches public addresses only, while an ordinary container reaches the rest", flush=True)

        replace_private(config, json.dumps({"model": {"provider": "custom", "default": "m", "base_url":
                                                      f"http://{proof.SERVER}:{proof.PORT}/v1"}}).encode(), 0o600, managed_runtime.AGENT)
        proof_until(lambda: status(owner)["privateServers"]["needApproval"] == 1, "The new private server was not noticed.")
        assert proof.SERVER not in json.dumps(status(owner)), "A private address left the service."
        assert reach(cloud, proof.SERVER, proof.PORT, "unapproved") != "connected"
        activate(owner, "cloud", endpoint="unreachable")
        code, text = terminal(operation("cloud-approve-servers"), [("Type approve", "approve")])
        assert code == 0 and f"{proof.SERVER}:{proof.PORT} is approved. It answered as llama.cpp" in text, (code, text[-600:])
        assert not managed_runtime.inspect("container", cloud)["State"]["Running"], "Approval started Cloud."
        activate(owner, "cloud")
        assert reach(cloud, proof.SERVER, proof.PORT, "approved") == "connected" and reach(cloud, proof.SERVER, proof.CLOSED, "other") != "connected"
        activate(owner, "cloud", endpoint="reachable")
        time.sleep(17)
        assert reach(cloud, proof.SERVER, proof.PORT, "renewed") == "connected", "The approved server was not renewed."
        code, text = terminal(operation("cloud-withdraw-servers"), [("Type withdraw", "withdraw")])
        assert code == 0, text[-600:]
        activate(owner, "cloud")
        assert reach(cloud, proof.SERVER, proof.PORT, "withdrawn") != "connected" and not remote.got("withdrawn") and not remote.got("unapproved")
        activate(owner, "cloud", endpoint="stop")
        print("PASS one approval opens one server, renews it and closes on withdrawal", flush=True)

        # The table outlives the service in every way it can end.
        record = managed_guard.private_record(STATE / CLOUD_TABLE)
        first = tables()
        subprocess.run(["systemctl", "stop", SERVICE], check=True, timeout=200)
        cloud_boundary.verify_stored(record, network["Id"])
        assert tables() == first, "Stopping the service removed the table."
        subprocess.run(["systemctl", "start", SERVICE], check=True, timeout=200)
        second = tables()
        assert len(second) == 1 and second != first
        subprocess.run(["systemctl", "kill", "-s", "KILL", SERVICE], check=True)
        time.sleep(1)
        assert tables() == second, "A crash removed the table."
        proof_until(lambda: tables() and tables() != second and subprocess.run(["systemctl", "is-active", "--quiet", SERVICE]).returncode == 0,
                    "The service did not recover after a crash.", 90)
        print("PASS systemd kept the table across stop, crash and restart of the installed service", flush=True)

        # The owner's terminal dies during online sign-in, while its container is on Cloud's network.
        time.sleep(3)
        replace_private(config, original if original is not None else b"{}", 0o600, managed_runtime.AGENT)
        proof_until(lambda: status(owner)["providerState"] in ("absent", "configured"), "Cloud settings were not reviewed again.")

        def started():
            try:
                identity = managed_guard.private_record(STATE / CLOUD_SETUP)["id"]
                return identity and managed_runtime.inspect("container", identity)["State"]["Running"]
            except (OSError, RuntimeError, ValueError):
                return False
        terminal(operation("cloud-provider-online"), [], kill_after=started)
        left = managed_guard.private_record(STATE / CLOUD_SETUP)["id"]
        assert managed_runtime.inspect("container", left)["State"]["Running"] and len(tables()) == 1, "Expected a surviving, covered container."
        assert reach(left, gateway, proof.PORT, "orphan") != "connected" and not host.got("orphan")
        subprocess.run(["systemctl", "start", SERVICE], check=True, timeout=200)
        assert left not in managed_runtime.run_engine("container", "ls", "--all", "--no-trunc", "--quiet").decode()
        assert not (STATE / CLOUD_SETUP).exists() and not (STATE / "incident.json").exists()
        print("PASS a killed sign-in terminal left a covered container that the service removed", flush=True)
    finally:
        for item in (remote, host):
            if item:
                item.child.kill()
        proof.run("ip", "link", "del", "hcmb0", check=False)
        proof.run("ip", "netns", "del", "hcmboundary", check=False)
        if original is None:
            config.unlink(missing_ok=True)
        else:
            replace_private(config, original, 0o600, managed_runtime.AGENT)


def proof_until(condition, message, seconds=40):
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        try:
            if condition():
                return
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError):
            pass
        time.sleep(.5)
    raise AssertionError(message)


def windows_helper(owner, command, bind, confirm, activate, status, roles, server_review):
    """Pair the real helper across WSL's own NAT connection. The Windows side answers on stdin and stdout."""
    import sys
    code, port = sys.stdin.readline().split()
    result, text = terminal(command(owner, "helper-pair"), [("pairing code: ", code)])
    assert result == 0 and "The Windows helper is connected" in text, (result, text[-600:])
    assert code not in json.dumps(status(owner)) and (STATE / HELPER_CODE).stat().st_mode & 0o777 == 0o600
    bind(owner, "windows-lmstudio", int(port))
    confirm(roles["local"], int(port), "installed WSL Windows model marker")
    activate(owner, "local", endpoint="stop")
    subprocess.run(["systemctl", "restart", SERVICE], check=True, timeout=200)
    proof_until(lambda: status(owner, "local")["actionReference"], "The same window did not reconnect after a service restart.", 60)
    activate(owner, "local")
    confirm(roles["local"], int(port), "after service restart")
    activate(owner, "local", endpoint="stop")
    print("PASS the installed service reached LM Studio on Windows 127.0.0.1 through WSL NAT, also after a restart", flush=True)
    server_review(owner, int(port), roles["local"])
    activate(owner, "cloud")
    assert not status(owner)["exposureNotice"], "A paired helper should leave no exposure notice."
    print("CLOSE-HELPER", flush=True)
    assert sys.stdin.readline().strip() == "closed"
    proof_until(lambda: (cloud := status(owner))["running"] and cloud["exposureNotice"], "Cloud did not test the network after the helper closed.")
    time.sleep(12)
    assert status(owner)["running"], "Cloud stopped although the Windows server is on 127.0.0.1 only."
    activate(owner, "cloud", endpoint="stop")
    assert not status(owner, "local")["actionReference"], "Local was offered without a helper."
    print("PASS Cloud ran with a paired and with a closed helper. Local waited for the helper", flush=True)
