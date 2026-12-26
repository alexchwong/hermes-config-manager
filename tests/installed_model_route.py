"""Exercise each Linux vendor protocol through the installed protected service."""
from contextlib import suppress
import errno
import hashlib
import json
import os
from pathlib import Path
import pty
import pwd
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import traceback
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from hcm import managed_guard, managed_runtime
from hcm.managed_desktop import LOCAL_TEST_TIMEOUT
from hcm.managed_service import (
    CODE, MODEL_ROUTE, SERVICE, STATE, discard_sockets, dispatch_target, home_roots, installed_files, model_reference,
    owner_configuration, paused_writer_reference, replace_private,
)
from hcm.vendor_model import TOKEN_REFUSED_EXIT

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vendor_api_fixture import MODEL, TOKEN, VENDOR


def candidate_source():
    candidate = Path("/var/tmp/hcm-installed-browser/candidate")
    return candidate if candidate.is_dir() else Path(__file__).resolve().parents[1]


def command(owner, *arguments):
    return ["/usr/bin/env", f"SUDO_UID={owner.pw_uid}", "/usr/bin/python3", "-I",
            str(CODE / "hcm/managed_service.py"), *arguments]


def review_route():
    previous = managed_guard.private_record(MODEL_ROUTE) if MODEL_ROUTE.exists() else None
    return model_reference(managed_guard.private_record(STATE / "boundary.json"), previous)


def withdraw_studio(owner):
    record = managed_guard.private_record(MODEL_ROUTE)
    if record["servers"]:
        if role_status(owner, "local")["running"]:
            activate_role(owner, "local", endpoint="stop")
        installed_assign(owner, dict.fromkeys(record["servers"], "neither"))


def binding(owner, source, port, *, token=TOKEN, start=True, token_refused=False):
    from hcm.managed_service import server_candidates
    from installed_boundary import proof_until, terminal

    def find():
        return next((key for key, row in server_candidates(owner.pw_uid).items()
                     if row["port"] == port and row["source"] == source), None)

    proof_until(find, "The reviewed server did not appear.", 60)
    key = find()
    prompts = []
    if source == "lmstudio":
        cli = Path(owner.pw_dir) / ".lmstudio/bin/lms"
        prompts.append(("Reviewed SHA-256 of ~/.lmstudio/bin/lms: ", hashlib.sha256(cli.read_bytes()).hexdigest()))
    prompts.append(("Dedicated vendor API token: ", token))
    if token_refused:
        ref, _ = role_status(owner, "server-review")
        args = command(owner, "assign-servers", ref, "--assignments", json.dumps({key: "local"}),
                       "--review-until", str(int(time.monotonic()) + 600))
        status, text = terminal(args, [("Type approve to continue: ", "approve"), *prompts])
        assert status == TOKEN_REFUSED_EXIT and token not in text
        assert not MODEL_ROUTE.exists() or not managed_guard.private_record(MODEL_ROUTE)["enabled"]
        return
    installed_assign(owner, {key: "local"}, prompts)
    if start:
        proof_until(lambda: role_status(owner, "local")["actionReference"], "Local was not ready.", 90)
        activate_role(owner, "local")
        if source == "lmstudio":
            identity = managed_guard.private_record(STATE / "boundary.json")["roles"]["local"]
            picker = Path(__file__).with_name("pinned_picker.py").read_text().split("def exercise():")[0]
            managed_runtime.run_engine("exec", identity, "/opt/hermes/.venv/bin/python", "-I", "-c",
                                       picker + PROFILE_HOME + """
select_provider("HCM LM Studio " + sys.argv[2], sys.argv[3])
""", "default", str(port), MODEL, timeout=110)
            activate_role(owner, "local", restart=True)


def activate_role(owner, role, *, switch=False, rejected=False, test=False, restart=False, endpoint=None):
    # The ordinary owner uses the same protected observation and authorization
    # used by the production Desktop launcher.
    code = """
import json, secrets, sys
from pathlib import Path
from hcm.desktop_client import open_gateway
from hcm.managed_files import FileClient, owner_token
state, role, operation = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
switch = operation == "switch"
with FileClient(state).request("GET", "/status?store=library&path=", secrets.token_urlsafe(32)) as response:
    assert response.status == 200, response.status
    info = json.load(response)
entry = next(row for row in info["environments"] if row["environment"] == role)
reference = entry.get("stopReference" if operation in ("restart", "stop") else "actionReference")
assert reference, entry.get("launchReason")
action = {"actionReference": reference}
if operation == "refuse":
    source = next(row for row in info["environments"] if row["environment"] == "local")
    assert source["activeWorkers"] == 1, "Review missed the active task"
if switch:
    assert entry["switchReference"], [(item["environment"], item["running"], item.get("providerState"),
                                      item.get("reason")) for item in info["environments"]]
    action["switchReference"] = entry["switchReference"]
try:
    action_type = {"stop": "stop", "test": "test-local", "restart": "restart", "reachable": "check-cloud",
                   "unreachable": "check-cloud"}.get(operation, "open")
    connection, result = open_gateway(role, action_type, owner_token(state), action=action)
except PermissionError:
    if operation == "refuse" and entry["switchReference"]:
        sys.exit(9)
    raise
connection.close()
if action_type == "stop":
    assert result == {"status": "stopped"}
if action_type == "check-cloud":
    assert result == {"status": operation}, result
assert operation not in {"test", "restart"} or result == {"status": "verified"}, result
"""
    state = Path(owner.pw_dir) / ".local/state/hermes-config-manager"
    operation = "refuse" if rejected else "switch" if switch else "test" if test else "restart" if restart else "open"
    result = subprocess.run(["runuser", "-u", owner.pw_name, "--", "/usr/bin/python3", "-c", code,
                             str(state), role, endpoint or operation], check=not rejected,
                            timeout=LOCAL_TEST_TIMEOUT + 130 if test else 145, cwd=candidate_source())
    if rejected:
        assert result.returncode == 9, "The reviewed target did not refuse the unconfirmed switch."


def verify_local_defaults(owner, identity, received):
    settings = {"temperature": 0.36, "top_p": 0.81, "top_k": 25, "repeat_penalty": 1.14, "seed": 37}
    before = review_route()
    for values in (settings, {}):
        result = subprocess.run(command(owner, "local-generation", before, "--generation", json.dumps(values)),
                                capture_output=True, timeout=20)
        assert result.returncode and review_route() == before
    assert managed_runtime.inspect("container", identity)["State"]["Running"]
    activate_role(owner, "local", endpoint="stop")
    assert not managed_runtime.inspect("container", identity)["State"]["Running"]
    activate_role(owner, "local", test=True)
    defaults = json.loads(Path(str(received) + "-generation").read_text())
    assert all(defaults[key] != value for key, value in settings.items()), defaults
    print("PASS obsolete tuning requests refused and default agent used untuned policy", flush=True)
    activate_role(owner, "local")


def measure_installed_writer_pauses(owner, identity):
    state = Path(owner.pw_dir) / ".local/state/hermes-config-manager"
    script = """
import io, json, secrets, sys, time
from pathlib import Path
from hcm.managed_files import FileClient

client = FileClient(Path(sys.argv[1]))
session = secrets.token_urlsafe(32)
reports = []
for name, sizes in (('single', [100]), ('split', [60, 45])):
    source, dest = f'hcm-pause-{name}-source', f'hcm-pause-{name}-dest'
    with client.request('GET', '/list?store=safe&path=' + source, session) as response:
        assert response.status == 200
        entries = json.load(response)['entries']
    assert len(entries) == sum(sizes)
    with client.request('GET', '/list?store=safe&path=' + dest, session) as response:
        assert response.status == 200
        folder = json.load(response)['folderRef']
    started = time.monotonic()
    begin = 0
    outcomes = {}
    for size in sizes:
        items = [{'path': source + '/' + row['name'], 'sourceRef': row['sourceRef']} for row in entries[begin:begin+size]]
        body = json.dumps({'items': items, 'folderRef': folder}).encode()
        with client.request('POST', '/move?store=safe&path=' + dest, session, body=io.BytesIO(body), length=len(body)) as response:
            data = json.load(response)
            assert response.status == 200 and data['environment'] == 'unchanged', data['environment']
            for row in data['results']:
                outcome = row['outcome']
                assert outcome in ('moved', 'refused', 'unstarted')
                if outcome == 'refused':
                    assert 'work limit' in row['reason']
                outcomes[entries[begin + row['index']]['name']] = outcome
        begin += size
    reports.append({'name': name, 'seconds': time.monotonic() - started, 'outcomes': outcomes})
print(json.dumps(reports))
"""
    fixture = """
from pathlib import Path
import json, sys
root = Path('/safe/files')
if sys.argv[1] == 'prepare':
    for group, count in (('single', 100), ('split', 105), ('queue', 205)):
        source = root / f'hcm-pause-{group}-source'
        source.mkdir()
        (root / f'hcm-pause-{group}-dest').mkdir()
        for index in range(count):
            path = source / f'measure-{index:03}.txt'
            path.write_text(f'Synthetic body {index}\\n')
            path.chmod(0o640 if index % 2 else 0o600)
else:
    for group in json.loads(sys.stdin.read()):
        name, outcomes = group['name'], group['outcomes']
        source, dest = (root / f'hcm-pause-{name}-{suffix}' for suffix in ('source', 'dest'))
        assert len(outcomes) == {'single': 100, 'split': 105, 'queue': 205}[name]
        for index in range(len(outcomes)):
            filename = f'measure-{index:03}.txt'
            expected, other = (dest, source) if outcomes[filename] == 'moved' else (source, dest)
            path = expected / filename
            assert path.read_text() == f'Synthetic body {index}\\n' and not (other / filename).exists()
            assert path.stat().st_mode & 0o777 == (0o640 if index % 2 else 0o600)
            path.unlink()
        source.rmdir()
        dest.rmdir()
"""
    command = ("exec", identity, "/opt/hermes/.venv/bin/python", "-I", "-c", fixture)
    managed_runtime.run_engine(*command, "prepare")
    start = time.time_ns()
    # Four listings and three move requests share this outer process timeout.
    # Allow each socket its existing 30 seconds. Keep the per-pause limit independent.
    report = subprocess.check_output(["runuser", "-u", owner.pw_name, "--", "/usr/bin/python3", "-c", script, str(state)],
                                      timeout=7 * 30, cwd=candidate_source(), text=True).strip()
    # Launch the installed UI only for the single-selection exercise. The
    # dashboard must remain closed during the independent publication checks.
    fixture_dir = Path("/var/tmp/hcm-installed-browser")
    with subprocess.Popen(["runuser", "-u", owner.pw_name, "--", "env", "HCM_UI=preserved", "DISPLAY=:99",
                           str(candidate_source() / "hermes-config-manager"), "--no-open"],
                          stdout=subprocess.PIPE, text=True) as launcher:
        try:
            address = next(line.strip() for line in launcher.stdout if line.startswith("http://127.0.0.1:"))
            session_file = fixture_dir / "session"
            session_file.write_text(address)
            queued = json.loads(subprocess.check_output(
                [os.environ.get("HCM_BROWSER_PYTHON", sys.executable), "tests/browser_files_installed.py",
                 "--session-file", str(session_file), "--queue"], timeout=990, text=True))
        finally:
            launcher.terminate()
    end = time.time_ns()
    events = managed_runtime.run_engine("events", "--since", str(start // 10**9 - 1), "--until", str(end // 10**9 + 1),
        "--filter", f"container={identity}", "--filter", "event=pause", "--filter", "event=unpause", "--format", "{{json .}}")
    decoded = [json.loads(line) for line in events.splitlines()]
    actual = [event for event in decoded if start <= event["timeNano"] <= end]
    batches = 3 + queued["batches"]
    assert [event["Action"] for event in actual] == ["pause", "unpause"] * batches, actual
    pauses = [(end["timeNano"] - start["timeNano"]) / 10**9 for start, end in zip(actual[::2], actual[1::2])]
    longest = max(pauses)
    assert longest <= 10, longest
    print(f"QT3 queue used {queued['batches']} pauses, longest {max(pauses[3:]):.3f}s.", flush=True)
    results = json.loads(report)
    results.append({"name": "queue", "seconds": queued["seconds"],
                    "outcomes": {f"measure-{i:03}.txt": "moved" for i in range(205)}})
    managed_runtime.run_engine("exec", "-i", *command[1:], "verify", payload=json.dumps(results).encode())
    for group in results:
        outcomes = list(group["outcomes"].values())
        print(f"PASS installed {group['name']} Local Safe move ({len(outcomes)} files, {outcomes.count('moved')} moved) "
              f"preserved bytes and modes in {group['seconds']:.3f}s.", flush=True)
    print(f"PASS installed moves used one pause per batch, {batches} pauses in total, longest {longest:.3f}s.", flush=True)


def wait_until_stopped(identity):
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if not managed_runtime.inspect("container", identity)["State"]["Running"]:
            return
        time.sleep(1)
    raise AssertionError("The changed source or provider did not stop the approved environment.")


def verify_closed_publication(owner, cloud):
    # run-installed-browser.sh has closed the dashboard. Only the service and
    # approved containers are needed for publication and access enforcement.
    runtime = managed_runtime.ManagedDocker(owner.pw_uid, owner_configuration()["installation"])
    root = managed_runtime.verify_daemon(owner.pw_uid)
    published = runtime.volume(root, "copy") / "current" / "hcm-publication.txt"
    worker = managed_guard.private_record(STATE / "copier.json")["id"]

    def wait_for(state, expected):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            lines = managed_runtime.run_engine("logs", "--tail", "1", worker).splitlines()
            if (lines and json.loads(lines[-1])["publication"] == state
                    and published.is_file() and published.read_text() == expected):
                return
            time.sleep(1)
        raise AssertionError(f"Expected {state} publication with the {expected} marker")

    def write_library(program):
        managed_runtime.run_engine("exec", cloud, managed_runtime.COPIER_ENTRY, "-I", "-c", """
from pathlib import Path
import os, shutil
assert os.getuid() != 0
assert not Path('/safe').exists() and not Path('/copy').exists()
assert not Path('/run/docker.sock').exists()
library = Path('/library/files')
marker = library / 'hcm-publication.txt'
deep = library / 'hcm-over-depth'
""" + program)

    write_library("with marker.open('x') as output: output.write('previous')")
    wait_for("fresh", "previous")
    # Exceed the real copier depth bound before altering the source.
    write_library("(deep / ('d/' * 32)).mkdir(parents=True)\nmarker.write_text('replacement')")
    wait_for("stale", "previous")
    write_library("shutil.rmtree(deep)")
    wait_for("fresh", "replacement")
    print("PASS Cloud published with HCM closed, retained the previous copy on failed scan and recovered", flush=True)


def verify_read_only_copy(local):
    managed_runtime.run_engine("exec", local, managed_runtime.COPIER_ENTRY, "-I", "-c", """
from pathlib import Path
import errno, os
assert os.getuid() != 0 and not Path('/library').exists()
marker = Path('/copy/current/hcm-publication.txt')
assert marker.read_text() == 'replacement'
try:
    marker.write_text('reverse')
except OSError as error:
    assert error.errno in (errno.EROFS, errno.EACCES)
else:
    raise AssertionError('Local changed the Library copy')
with Path('/safe/files/hcm-private.txt').open('x') as output:
    output.write('safe-only')
""")
    print("PASS Local read the new copy, could not write back and wrote only to Safe", flush=True)


def verify_cloud_drift(owner, cloud, local):
    config = owner_configuration()
    runtime = managed_runtime.ManagedDocker(owner.pw_uid, config["installation"])
    path = runtime.cloud_home() / "config.yaml"
    previous = path.read_bytes() if path.is_file() else None
    try:
        # An isolated Cloud listener cannot substitute for a host assignment.
        route = {"provider": "ollama", "default": "fixture", "base_url": "http://127.0.0.1:11434/v1"}
        replace_private(path, json.dumps({"model": route}).encode(), 0o600, managed_runtime.AGENT)
        blocked = role_status(owner)
        assert blocked["providerState"] == "blocked" and not blocked["switchReference"]
        assert managed_runtime.inspect("container", local)["State"]["Running"]
        route["base_url"] = "https://ollama.com/v1"
        replace_private(path, json.dumps({"model": route}).encode(), 0o600, managed_runtime.AGENT)
        activate_role(owner, "cloud", switch=True)
        assert role_status(owner)["providerDetail"] == "ollama"
        print("PASS unassigned loopback refused before switch, public Ollama configuration accepted", flush=True)
        program = '''
from pathlib import Path
assert all(not Path(value).exists() for value in ('/safe', '/copy', '/etc/hermes/model.sock', '/run/docker.sock'))
assert Path('/library/files/hcm-publication.txt').read_text() == 'replacement'
assert not Path('/library/files/hcm-private.txt').exists()
from hermes_constants import get_hermes_home
(get_hermes_home() / 'config.yaml').write_text('{"model":{"provider":"lmstudio"}}')
'''
        managed_runtime.run_engine("exec", cloud, "/opt/hermes/.venv/bin/python", "-I", "-c",
                                   "import sys; sys.path.insert(0,'/opt/hermes');\n" + program)
        wait_until_stopped(cloud)
        assert not managed_runtime.inspect("container", local)["State"]["Running"]
        assert runtime.cloud_provider()[1] == "blocked"
    finally:
        if previous is not None:
            replace_private(path, previous, 0o600, managed_runtime.AGENT)
        else:
            path.unlink(missing_ok=True)
    activate_role(owner, "local")
    print("PASS Cloud had no Local mounts and stopped after a native edit selected LM Studio", flush=True)


def role_status(owner, role="cloud"):
    code = """
import json, secrets, sys
from pathlib import Path
from hcm.managed_files import FileClient
with FileClient(Path(sys.argv[1])).request('GET', '/status?store=library&path=', secrets.token_urlsafe(32)) as response:
    assert response.status == 200, response.status
    status = json.load(response)
    if sys.argv[2] == 'server-review':
        print(json.dumps([status['serverReview'], status.get('serverStop')]))
    else:
        print(json.dumps(next(row for row in status['environments'] if row['environment'] == sys.argv[2])))
"""
    state = Path(owner.pw_dir) / ".local/state/hermes-config-manager"
    return json.loads(subprocess.check_output(["runuser", "-u", owner.pw_name, "--", "/usr/bin/python3", "-c",
                                                code, str(state), role], cwd=candidate_source(), timeout=45))


def verify_cloud_provider_terminal(owner, cloud):
    configuration = owner_configuration()
    runtime = managed_runtime.ManagedDocker(owner.pw_uid, configuration["installation"])
    home = runtime.cloud_home()
    paths = [home / name for name in ("config.yaml", ".env", "auth.json")]
    original = {path: path.read_bytes() if path.is_file() else None for path in paths}
    reference = role_status(owner)["providerReference"]
    args = command(owner, "cloud-provider", reference)
    child, terminal = pty.fork()
    if not child:
        # This synthetic terminal has no curses entry. Hermes can use its numbered menu.
        os.execve(args[0], args, {**os.environ, "TERM": "hcm-test-numbered"})
    waited = False
    transcript = bytearray()
    deadline = time.monotonic() + 140

    def read_until(prompt):
        while prompt not in transcript:
            if time.monotonic() >= deadline or not select.select([terminal], [], [], max(0, deadline - time.monotonic()))[0]:
                raise AssertionError(f"The protected provider terminal did not reach {prompt!r}.")
            try:
                transcript.extend(os.read(terminal, 4096))
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                raise AssertionError(f"The protected provider terminal closed before {prompt!r}.") from error

    try:
        read_until(b"Choice [")
        option = re.search(rb"(\d+)\. Custom endpoint \(enter URL manually\)", transcript)
        assert option, "Hermes did not offer its custom endpoint menu item."
        os.write(terminal, option[1] + b"\n")
        for prompt, answer in (
            (b"API base URL", b"https://hcm-provider.example/v1"), (b"API key [", b""),
            (b"Enter to keep current/detected", b"2"), (b"Model name (e.g.", b"hcm-synthetic-model"),
            (b"Context length in tokens", b"2048"), (b"Display name [", b"HCM synthetic provider"),
        ):
            read_until(prompt)
            os.write(terminal, answer + b"\n")
        read_until(b"Default model set to: hcm-synthetic-model")
        read_until(b"Skip (keep current)")
        skip = re.search(rb"(\d+)\. Skip \(keep current\)", transcript)
        assert skip, "Hermes did not offer its keep-current reasoning choice."
        os.write(terminal, skip[1] + b"\n")
        while time.monotonic() < deadline:
            exited, status = os.waitpid(child, os.WNOHANG)
            if exited:
                waited = True
                assert os.waitstatus_to_exitcode(status) == 0, "The protected provider terminal returned an error."
                break
            if select.select([terminal], [], [], .2)[0]:
                with suppress(OSError):
                    os.read(terminal, 4096)
        assert waited, "The protected provider terminal did not finish after choosing to keep the current reasoning setting."
        assert not managed_runtime.inspect("container", cloud)["State"]["Running"], "Provider setup started Cloud."
        assert role_status(owner)["providerState"] == "configured"
        print("PASS native hermes model saved Cloud provider changes without starting a gateway", flush=True)
    finally:
        if not waited:
            with suppress(ProcessLookupError):
                os.killpg(child, signal.SIGINT)
            os.waitpid(child, 0)
        os.close(terminal)
        for path, data in original.items():
            if data is None:
                path.unlink(missing_ok=True)
            else:
                replace_private(path, data, 0o600, managed_runtime.AGENT)


def inspect_as_owner(owner):
    # Only substitute the graphical terminal. Feed the actual installed
    # operation result into the packaged server as the unprivileged owner.
    rows = subprocess.run(command(owner, "inspect-cloud"), check=True, capture_output=True, timeout=180)
    program = (Path(__file__).with_name("workflow_client.py").read_text().split('if __name__')[0] + """
import sys, threading
from pathlib import Path
from unittest.mock import patch
from hcm.server import LocalServer
from hcm.privilege import write_record
data = json.load(sys.stdin)
assert data and any(row["profile"] == "default" for row in data)
home = Path.home()
with LocalServer(home, home / ".local/state/hermes-config-manager", "Ubuntu") as server:
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        def finish(*args):
            process, path = server.popup
            write_record(path, {"status": "verified", "providers": data})
            process.poll.return_value = 0
        client = WorkflowClient("http://" + server.authority + "/#" + server.token)
        with patch("hcm.server.sudo_terminal", return_value="/usr/bin/xterm"), patch(
                "hcm.server.subprocess.Popen") as launch, patch("time.sleep", finish):
            launch.return_value.poll.return_value = None
            result = client.managed("inspect-cloud", lambda plan: True)
            assert result["providers"] == data
    finally:
        server.shutdown()
        thread.join()
""")
    subprocess.run(["runuser", "-u", owner.pw_name, "--", "/usr/bin/python3", "-c", program],
                   input=rows.stdout, check=True, timeout=40, cwd=candidate_source())
    print("PASS installed inspection rows through the owner's authenticated workflow", flush=True)


def check_detection_only(owner):
    import http.server
    import threading
    from contextlib import ExitStack

    class Claim(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            assert not self.headers.get("Authorization")
            bodies = {"/api/version": {"version": "1.2.3"}, "/api/tags": {"models": [{"name": "sample"}]},
                      "/v1/models": {"data": [{"id": "sample"}]}}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(bodies[self.path]).encode())

        def log_message(self, *_):
            pass

    probe = """
from pathlib import Path
from hcm.models import rescan_engines
_, ollama, llama = rescan_engines(Path.home())
for row in (ollama, llama):
    assert row["detectionOnly"] and row["verified"] is False
    assert row["models"] is None and row["claimedModels"] == ["sample"]
assert ollama["claimedVersion"] == "1.2.3" and ollama["version"] is None
"""
    with ExitStack() as stack:
        for port in (11434, 8080):
            server = stack.enter_context(http.server.HTTPServer(("127.0.0.1", port), Claim))
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            stack.callback(thread.join)
            stack.callback(server.shutdown)
        subprocess.run(["runuser", "-u", owner.pw_name, "--", "/usr/bin/python3", "-c", probe],
                       check=True, timeout=30, cwd=candidate_source())
    print("PASS other-user listeners expose only unverified detection claims", flush=True)


def stop_during_transfer(owner):
    from hcm.managed_service import state_lock, protected_engine
    runtime = managed_runtime.ManagedDocker(owner.pw_uid, owner_configuration()["installation"])
    root = managed_runtime.verify_daemon(owner.pw_uid)
    source = runtime.volume(root, "safe") / "files/hcm-stop-test.bin"
    data = bytes(range(256)) * 16384
    with source.open("xb") as output:
        output.write(data)
        os.fchown(output.fileno(), *managed_runtime.AGENT)
    program = """
import secrets, select, sys
from pathlib import Path
from hcm.managed_files import FileClient
client = FileClient(Path.home() / ".local/state/hermes-config-manager")
with client.request("GET", "/download?store=safe&path=hcm-stop-test.bin", secrets.token_urlsafe(32)) as reply:
    assert reply.status == 200
    first = bytearray(reply.read(1))
    print("ready", flush=True)
    while not select.select([sys.stdin], [], [], 3)[0]:
        chunk = reply.read(131072)
        assert chunk, "Download completed before Stop"
        first.extend(chunk)
    assert sys.stdin.readline() == "continue\\n"
    assert first + reply.read() == bytes(range(256)) * 16384
"""
    try:
        activate_role(owner, "cloud")
        with subprocess.Popen(["runuser", "-u", owner.pw_name, "--", "/usr/bin/python3", "-c", program],
                              cwd=candidate_source(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True) as transfer:
            try:
                assert select.select([transfer.stdout], [], [], 40)[0] and transfer.stdout.readline().strip() == "ready"
                for stopped in (False, True):
                    try:
                        with state_lock():
                            raise AssertionError("Maintenance entered during a download")
                    except protected_engine.EngineRefused:
                        pass
                    if not stopped:
                        activate_role(owner, "cloud", endpoint="stop")
                assert not role_status(owner)["running"]
            finally:
                transfer.communicate("continue\n", timeout=45)
            assert transfer.returncode == 0
        print("PASS Stop during authenticated Safe download, maintenance excluded and all bytes matched", flush=True)
    finally:
        source.unlink()


def review_paused_cloud_writer(owner, cloud):
    activate_role(owner, "cloud")
    recover_paused_writer(owner, "cloud", cloud)


def recover_paused_writer(owner, role, identity):
    managed_runtime.run_engine("pause", identity)
    reviewed = role_status(owner, role)["pausedWriterReference"]
    assert reviewed
    stale = subprocess.run(command(owner, "recover-writer", "0" * 64, "--environment", role),
                           timeout=30, capture_output=True)
    assert stale.returncode and managed_runtime.inspect("container", identity)["State"]["Paused"]
    subprocess.run(command(owner, "recover-writer", reviewed, "--environment", role),
                   timeout=220, check=True)
    observed = role_status(owner, role)
    assert not observed["running"] and not observed["paused"]
    print(f"PASS reviewed {role} writer recovery refused stale review and stopped the exact paused process", flush=True)


def clean_crash(owner, role, identity):
    from hcm.managed_service import SESSION_RECORD
    receipt = STATE / SESSION_RECORD
    session = managed_guard.private_record(receipt)
    assert session["id"] == identity and session["role"] == role
    subprocess.run(["systemctl", "kill", "--signal=SIGKILL", SERVICE], check=True, timeout=30)
    deadline = time.monotonic() + 100
    while time.monotonic() < deadline:
        assert not (STATE / "incident.json").exists(), "An unchanged gateway triggered an incident."
        if not receipt.exists() and not subprocess.run(["systemctl", "is-active", "--quiet", SERVICE]).returncode:
            break
        time.sleep(1)
    else:
        raise AssertionError("The service did not recover the stopped gateway.")
    for item in managed_guard.private_record(STATE / "boundary.json")["roles"].values():
        state = managed_runtime.inspect("container", item)["State"]
        assert not state["Running"] and not state["Paused"]
    activate_role(owner, role)
    assert managed_guard.private_record(receipt)["started"] != session["started"]
    print(f"PASS clean {role} crash verified stop and permitted manual relaunch", flush=True)


def interrupt_paused_writer(owner, cloud):
    # Only the disposable installed runner calls this. Neither restart may
    # adopt a pause just because the container ID still matches.
    activate_role(owner, "cloud")
    clean_crash(owner, "cloud", cloud)
    managed_runtime.run_engine("pause", cloud)
    subprocess.run(["systemctl", "restart", SERVICE], check=True, timeout=190)
    state = managed_runtime.inspect("container", cloud)["State"]
    assert not state["Running"] and not state["Paused"]
    activate_role(owner, "cloud")
    managed_runtime.run_engine("pause", cloud)
    subprocess.run(["systemctl", "kill", "--signal=SIGKILL", SERVICE], check=True, timeout=30)
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if (STATE / "incident.json").exists():
            incident = managed_guard.private_record(STATE / "incident.json")
            if incident["stopVerified"] and subprocess.run(["systemctl", "is-active", "--quiet", SERVICE]).returncode == 0:
                break
        time.sleep(1)
    else:
        raise AssertionError("A lost service did not verify the stopped writer and expose its incident.")
    state = managed_runtime.inspect("container", cloud)["State"]
    assert not state["Running"] and not state["Paused"]
    reference = managed_guard.reference([managed_guard.private_record(STATE / "boundary.json"), incident])
    subprocess.run(command(owner, "recheck", reference), check=True, timeout=240)
    assert not role_status(owner)["running"]
    print("PASS orderly and abrupt service loss while paused stopped Cloud and recovered after incident review", flush=True)


def confirm_generation(identity, port, marker):
    interpreter = "/opt/hermes/.venv/bin/python"
    probe = """from http.client import HTTPConnection
import json, sys
con = HTTPConnection("127.0.0.1", int(sys.argv[4]), timeout=30)
data = {"model": sys.argv[1], "messages": [{"role": "user", "content": sys.argv[2]}]}
con.request("POST", "/v1/chat/completions", json.dumps(data), {"Content-Type": "application/json"})
response = con.getresponse()
assert response.status == int(sys.argv[3]), response.status
if response.status == 200:
    answer = json.load(response)["choices"][0]["message"]
    assert answer["content"] == "PINE"
    data["messages"].extend([dict(answer, reasoning="tree", reasoning_content="tree"),
                             {"role": "user", "content": "HCM-REPLAY-PROBE"}])
    con.request("POST", "/v1/chat/completions", json.dumps(data), {"Content-Type": "application/json"})
    response = con.getresponse()
    assert response.status == 200, response.status
    assert json.load(response)["choices"][0]["message"]["content"] == "PINE"
"""
    for model, expected in (("../invalid", 400), (MODEL, 200)):
        managed_runtime.run_engine("exec", identity, interpreter, "-I", "-c", probe, model, marker,
                                   str(expected), str(port), timeout=90)
    # No legacy shared endpoint is available in the disconnected Local network.
    denied = """import socket, sys
socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=2)
"""
    result = subprocess.run([managed_runtime.DOCKER, "exec", identity, interpreter, "-I", "-c", denied, "1123"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    assert result.returncode


def link_renewal(identity, port):
    # Only the installed service is supervising this stream. Its client
    # remains in the real Local PID namespace with the usual role mounts.
    program = """
import json, sys, time
from http.client import HTTPConnection
client = HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=15)
body = {"model": "approved", "stream": True, "messages": [{"role": "user", "content": "HCM-LINK-RENEWAL"}]}
client.request("POST", "/v1/chat/completions", json.dumps(body), {"Content-Type":"application/json"})
response = client.getresponse()
assert response.status == 200
started = time.monotonic()
assert response.read().count(b": heartbeat") == 335
assert time.monotonic() - started >= 330
"""
    managed_runtime.run_engine("exec", identity, "/opt/hermes/.venv/bin/python", "-I", "-c", program, str(port), timeout=380)
    print("PASS Linux LM Link remained verified across three renewal periods", flush=True)


def report_desktop_failure(role, error):
    # Subprocess arguments and the terminal transcript can contain private data.
    frame = traceback.extract_tb(error.__traceback__)[-1]
    detail = str(error) if isinstance(error, AssertionError) else getattr(error, "returncode", getattr(error, "errno", ""))
    print(f"{role} Desktop failed in {frame.name}:{frame.lineno} ({type(error).__name__}) {detail}",
          file=sys.stderr, flush=True)


def wait_for_profiles(owner):
    """A new service assigns the default profiles shortly after it starts."""
    for _ in range(60):
        with suppress(subprocess.SubprocessError):
            if all("default" in role_status(owner, role)["assigned"] for role in managed_runtime.ROLES):
                return
        time.sleep(1)
    raise AssertionError("The service did not assign both default profiles.")


def restored_schedule(owner, role, identity):
    # The first separately approved gateway launch must see a paused imported
    # job, even once its due time passes. An enabled control proves the tick.
    script = """
import datetime, sys, time
from pathlib import Path
sys.path.insert(0, "/opt/hermes")
from cron.jobs import create_job, JOBS_FILE
from cron.scheduler import tick
from hermes_cli.web_routers.cron import _list_cron_jobs_sync
home = Path("/opt/data")
assert JOBS_FILE == home / "cron/jobs.json"
assert (home / "scripts/imported.py").is_file()
assert (home / "skills/transfer/SKILL.md").is_file()
assert not (home / "plugins/transfer").exists()
assert not (home / "hooks/transfer").exists()
assert not (home / "ran-imported").exists()
(home / "ran-control").unlink(missing_ok=True)
due = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=3)
create_job(prompt="", schedule=due.isoformat(), script="control.py", no_agent=True, deliver="local")
time.sleep(4)
tick(verbose=False, sync=True, headless=True)
assert (home / "ran-control").is_file(), "No scheduler control"
jobs = _list_cron_jobs_sync("default")
job, = [item for item in jobs if item.get("script") == "imported.py"]
assert not job["enabled"] and job["state"] == "paused" and not job.get("last_run_at")
assert not (home / "ran-imported").exists()
"""
    for restart in (False, True):
        if restart:
            activate_role(owner, role, restart=True)
        subprocess.run(["docker", "exec", "-i", identity, "/opt/hermes/.venv/bin/python", "-I", "-"],
                       input=script, text=True, check=True, timeout=75)
    print(f"PASS {role} scheduler control fired while imported job stayed paused through restart", flush=True)


def studio_fixture(owner):
    home = Path(owner.pw_dir)
    cli = home / ".lmstudio/bin/lms"
    script = f"""#!/usr/bin/python3
import json, os, sys
assert os.getuid() == {owner.pw_uid}
assert sys.argv[1:-1] == ['link', 'status', '--json', '--port']
assert 0 < int(sys.argv[-1]) <= 65535
print(json.dumps(dict(issues=['deviceDisabled'], peers=[], status='offline')))
"""
    if not cli.exists():
        for folder in (cli.parent.parent, cli.parent):
            if not folder.exists():
                folder.mkdir()
                folder.chmod(0o755)
        cli.write_text(script)
        cli.chmod(0o755)
    assert cli.read_text() == script
    target = home / "lm-studio"
    shutil.copyfile("/usr/bin/python3", target)
    target.chmod(0o700)
    os.chown(target, owner.pw_uid, owner.pw_gid)
    return target


def exercise(owner, identity, source, part, reboot=None):
    desktop = part == "--desktop"
    home = Path(owner.pw_dir)
    target = studio_fixture(owner)
    settings = home / f"{source}-loaded"
    received = home / f"{source}-received"
    settings.write_text("2048")
    os.chown(settings, owner.pw_uid, owner.pw_gid)
    args = ["runuser", "-u", owner.pw_name, "--", str(target), "-c", VENDOR, "127.0.0.1", str(settings), str(received)]
    desktop_error = None
    if desktop:
        runtime = managed_runtime.ManagedDocker(owner.pw_uid, owner_configuration()["installation"])
        root = managed_runtime.verify_daemon(owner.pw_uid)

        def dispatch(names):
            cloud = (managed_runtime.POLICY / "cloud/config.yaml").read_bytes()
            _, reference = dispatch_target(runtime, root, "local", managed_guard.private_record(STATE / "boundary.json"))
            subprocess.run(command(owner, "dispatch", reference, "--environment", "local", "--profiles",
                                   json.dumps(names)), check=True, timeout=300)
            assert role_status(owner, "local")["dispatch"] == names
            assert cloud == (managed_runtime.POLICY / "cloud/config.yaml").read_bytes()

        previous = json.loads((managed_runtime.POLICY / "local/config.yaml").read_bytes())["kanban"]["dispatch_profiles"]
        dispatch(["default"])
    with subprocess.Popen(args, stdout=subprocess.PIPE, text=True) as process:
        try:
            assert select.select([process.stdout], [], [], 12)[0], "The vendor fixture did not listen."
            port, pid = map(int, process.stdout.readline().split())
            if part == "--restored-schedule":
                binding(owner, source, port)
                try:
                    restored_schedule(owner, "local", identity)
                finally:
                    withdraw_studio(owner)
                return
            if reboot == "--prepare-reboot":
                binding(owner, source, port, start=False)
                return
            if reboot == "--after-reboot":
                local = role_status(owner, "local")
                assert not local["running"]
                withdraw_studio(owner)
                binding(owner, source, port)
                try:
                    confirm_generation(identity, port, "after WSL reboot")
                    assert received.read_text().endswith("after WSL reboot\n")
                finally:
                    withdraw_studio(owner)
                print("PASS both gateways stayed stopped across reboot and a fresh Local approval restored generation")
                return
            binding(owner, source, port, token="deliberately-invalid-test-token", token_refused=True)
            assert process.poll() is None and not received.exists()
            print("PASS rejected Local token left the listener running and made no generation request", flush=True)
            binding(owner, source, port)
            try:
                marker = f"private {source} marker"
                confirm_generation(identity, port, marker)
                assert received.read_text() == marker + "\n"
                control = managed_guard.private_record(STATE / "model-route.json")
                authority, = [item["authority"] for item in control["servers"].values()]
                assert authority["source"] == source and authority["role"] == "local" and authority["port"] == port
                assert stat.S_IMODE((STATE / "model-route.json").stat().st_mode) == 0o600
                if part == "--recovery":
                    if "microsoft" not in os.uname().release.lower():
                        link_renewal(identity, port)
                    measure_installed_writer_pauses(owner, identity)
                if desktop:
                    from managed_desktop_e2e import exercise as verify_desktop
                    try:
                        verify_desktop(owner, home / ".local/state/hermes-config-manager", received=received)
                    except (AssertionError, OSError, ValueError, subprocess.SubprocessError) as error:
                        desktop_error = error
                        report_desktop_failure("Local", error)
                    cloud = managed_guard.private_record(STATE / "boundary.json")["roles"]["cloud"]
                    worker = ("exec", identity, managed_runtime.GATEWAY, "kanban")
                    managed_runtime.run_engine(*worker, "create", "HCM switch check", "--assignee", "default",
                                               "--body", "Include HCM-SWITCH-PROBE in your answer.")
                    managed_runtime.run_engine(*worker, "dispatch", "--json")
                    deadline = time.monotonic() + 60
                    while not Path(str(received) + "-worker").exists():
                        assert time.monotonic() < deadline, "No request from the dispatched Kanban task"
                        time.sleep(0.5)
                    activate_role(owner, "cloud", rejected=True)
                    assert managed_runtime.inspect("container", identity)["State"]["Running"]
                    assert not managed_runtime.inspect("container", cloud)["State"]["Running"]
                    activate_role(owner, "cloud", switch=True)
                    assert not managed_runtime.inspect("container", identity)["State"]["Running"]
                    assert managed_runtime.inspect("container", cloud)["State"]["Running"]
                    print("PASS a dispatched Local Kanban worker reached the model, survived cancellation "
                          "and stopped on confirmed switch", flush=True)
                    verify_closed_publication(owner, cloud)
                    if os.environ.get("HCM_TEST_OFFICIAL_DESKTOP"):
                        from managed_desktop_e2e import exercise_official_cloud
                        launcher = Path(os.environ.get("HCM_TEST_DESKTOP_LAUNCHER", str(candidate_source() / "hermes-config-manager")))
                        try:
                            assert role_status(owner)["providerState"] == "absent"
                            state = home / ".local/state/hermes-config-manager"
                            exercise_official_cloud(owner, state, launcher)
                            verify_desktop(owner, state, role="cloud")
                            assert role_status(owner)["providerState"] == "configured"
                            activate_role(owner, "cloud", restart=True)
                            self_check = """
import sys
sys.path.insert(0, "/opt/hermes")
from hermes_cli.config import load_config, read_raw_config
for cfg in (read_raw_config(), load_config()):
    assert cfg["model"]["provider"] == "hcmalpha"
    assert cfg["model"]["default"] == "hcmalpha-model"
    for name in ("hcmalpha", "hcmbeta", "hcmgamma"):
        entry = cfg["providers"][name]
        assert entry["base_url"] == "https://" + name + ".invalid/v1"
        assert entry.get("key_env") or entry.get("api_key")
"""
                            managed_runtime.run_engine("exec", cloud, "/opt/hermes/.venv/bin/python", "-I", "-c", self_check)
                            exercise_official_cloud(owner, state, launcher)
                        except (AssertionError, OSError, ValueError, subprocess.SubprocessError) as error:
                            desktop_error = desktop_error or error
                            report_desktop_failure("Cloud", error)
                    activate_role(owner, "local", switch=True)
                    assert not managed_runtime.inspect("container", cloud)["State"]["Running"]
                    assert managed_runtime.inspect("container", identity)["State"]["Running"]
                    print("PASS confirmed switch Local → providerless Cloud → Local with only one running gateway", flush=True)
                    verify_read_only_copy(identity)
                    verify_local_defaults(owner, identity, received)
                    before = managed_runtime.inspect("container", identity)["State"]["StartedAt"]
                    activate_role(owner, "local", restart=True)
                    after = managed_runtime.inspect("container", identity)["State"]
                    assert after["Running"] and before != after["StartedAt"]
                    print("PASS reviewed restart verified a new Local gateway process", flush=True)
                    verify_cloud_drift(owner, cloud, identity)
                settings.write_text("4096")
                # Loaded model changes no longer invalidate an entire server.
                time.sleep(6)
                assert managed_runtime.inspect("container", identity)["State"]["Running"]
                confirm_generation(identity, port, "after context change")
                assert received.read_text() == marker + "\nafter context change\n"
                subprocess.run(["systemctl", "is-active", "--quiet", SERVICE], check=True)
                if desktop:
                    settings.write_text("2048")
                    with subprocess.Popen(args, stdout=subprocess.PIPE, text=True) as replacement:
                        try:
                            assert select.select([replacement.stdout], [], [], 12)[0]
                            new_port, new_pid = map(int, replacement.stdout.readline().split())
                            assert new_pid != pid
                            withdraw_studio(owner)
                            binding(owner, source, new_port)
                            confirm_generation(identity, new_port, "replacement marker")
                            assert received.read_text().endswith("replacement marker\n")
                            print("PASS reviewed reconnect to a replacement listener after drift", flush=True)
                        finally:
                            replacement.terminate()
            finally:
                withdraw_studio(owner)
            print(f"PASS installed service protected {source} generation and preserved approval on model changes", flush=True)
            if part == "--recovery":
                settings.write_text("2048")
                binding(owner, source, port)
                before = managed_guard.private_record(MODEL_ROUTE)
                recover_paused_writer(owner, "local", identity)
                assert managed_guard.private_record(MODEL_ROUTE) == before
                withdraw_studio(owner)
        finally:
            process.terminate()
    if desktop:
        dispatch(previous)
    return desktop_error


def installed_assign(owner, requested, answers=(), *, running=None):
    from installed_boundary import terminal
    from hcm.managed_service import assignment_reference, server_candidates
    prior = managed_guard.private_record(MODEL_ROUTE) if MODEL_ROUTE.exists() else None
    boundary = managed_guard.private_record(STATE / "boundary.json")
    if running:
        ref, session = role_status(owner, "server-review")
        assert session["role"] == running and session["workers"] >= 0
        identity = boundary["roles"][running]
        started = managed_runtime.inspect("container", identity)["State"]["StartedAt"]
    else:
        ref = assignment_reference(boundary, prior, owner.pw_uid, server_candidates(owner.pw_uid))
    args = command(owner, "assign-servers", ref, "--assignments", json.dumps(requested),
                   "--review-until", str(int(time.monotonic()) + 600))
    if running:
        status, output = terminal(args, [("Type approve to continue: ", "cancel")])
        assert status and f"Stop {running.title()} Hermes" in output and TOKEN not in output
        observed = managed_runtime.inspect("container", identity)["State"]
        assert observed["Running"] and observed["StartedAt"] == started
        assert managed_guard.private_record(MODEL_ROUTE) == prior
    status, output = terminal(args, [("Type approve to continue: ", "approve"), *answers])
    assert TOKEN not in output and status == 0, f"Server review failed ({status})."
    for identity in managed_guard.private_record(STATE / "boundary.json")["roles"].values():
        assert not managed_runtime.inspect("container", identity)["State"]["Running"]


def llama_servers(owner, identity):
    """Native single and router command lines, real accepted sockets and synthetic replies only."""
    from contextlib import ExitStack, contextmanager
    import socket
    from hcm.managed_service import server_key

    root = Path(owner.pw_dir) / "synthetic-llama"
    root.mkdir(mode=0o700)
    os.chown(root, owner.pw_uid, owner.pw_gid)
    binary = root / "llama-server"
    run = ["runuser", "-u", owner.pw_name, "--"]
    subprocess.run([*run, "cc", "-pthread", "-Wall", "-Werror", "-x", "c", "-", "-o", binary],
                   input=Path(__file__).with_name("llama_fixture.c").read_bytes(), cwd=root, check=True, timeout=30)
    binary.chmod(0o700)
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    instances = {}
    with ExitStack() as sockets:
        for options in (["--model", "/models/cold.gguf"], ["--offline", "--models-dir", "/models", "--api-key", TOKEN]):
            sock = sockets.enter_context(socket.socket())
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            instances[server_key(owner.pw_uid, port, digest, "llama.cpp")] = (port, options)

    @contextmanager
    def serving(*, expect_delivery=False):
        with ExitStack() as sessions:
            processes = []
            for port, options in instances.values():
                process = sessions.enter_context(subprocess.Popen(
                    [*run, binary, "--port", str(port), *options], cwd=root, stdout=subprocess.PIPE, text=True))
                sessions.callback(process.terminate)
                assert select.select([process.stdout], [], [], 10)[0] and process.stdout.readline().strip() == "ready"
                processes.append(process)
            yield instances
            if expect_delivery:
                for process in processes:
                    assert select.select([process.stdout], [], [], 5)[0] and process.stdout.readline().strip() == "delivered"

    exercise_llama(owner, identity, [port for port, _ in instances.values()], serving)


def exercise_llama(owner, identity, ports, serving, timeout=10):
    with serving() as instances:
        installed_assign(owner, dict.fromkeys(instances, "local"))
        assert set(managed_guard.private_record(MODEL_ROUTE)["pendingServers"]) == set(instances)
    with serving(expect_delivery=True) as restarted:
        assert set(restarted) == set(instances)
        installed_assign(owner, dict.fromkeys(instances, "local"), [("Dedicated vendor API token: ", TOKEN)])
        activate_role(owner, "local")
        for port in ports:
            managed_runtime.run_engine("exec", identity, "/opt/hermes/.venv/bin/python", "-I", "-c", """
import json, sys
from http.client import HTTPConnection
port = int(sys.argv[1])
for model, expected in (("unlisted", 503), ("same:7b", 200)):
    client = HTTPConnection("127.0.0.1", port, timeout=int(sys.argv[-1]))
    client.request("POST", "/v1/embeddings", json.dumps({"model": model, "input": "fixture"}),
                   {"Content-Type": "application/json"})
    response = client.getresponse()
    assert response.status == expected, response.status
    if expected == 200:
        assert json.load(response)["data"][0]["embedding"] == [0.5]
    client.close()
""", str(port), str(timeout), timeout=timeout * 2 + 10)
        activate_role(owner, "local", endpoint="stop")
    installed_assign(owner, dict.fromkeys(instances, "neither"))
    assert not managed_guard.private_record(MODEL_ROUTE)["enabled"]
    print("PASS installed llama.cpp single and idle router, authentication, embeddings and offline withdrawal", flush=True)


def ollama_fixture(owner, name):
    from contextlib import contextmanager
    import socket
    from hcm.managed_service import server_key
    from vendor_api_fixture import OLLAMA

    root = Path(owner.pw_dir) / name
    root.mkdir(mode=0o700)
    os.chown(root, owner.pw_uid, owner.pw_gid)
    binary, script = root / "ollama", root / "serve"
    shutil.copyfile("/usr/bin/python3", binary)
    script.write_text(OLLAMA)
    for path in (binary, script):
        os.chown(path, owner.pw_uid, owner.pw_gid)
        path.chmod(0o700)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    key = server_key(owner.pw_uid, port, hashlib.sha256(binary.read_bytes()).hexdigest(), "ollama")

    @contextmanager
    def serving():
        args = ["runuser", "-u", owner.pw_name, "--", "env", "OLLAMA_KV_CACHE_DISK_SIZE=0",
                f"OLLAMA_HOST=127.0.0.1:{port}", str(binary), "serve"]
        with subprocess.Popen(args, cwd=root, stdout=subprocess.PIPE, text=True) as process:
            try:
                assert select.select([process.stdout], [], [], 12)[0]
                assert process.stdout.readline().strip() == "ready"
                yield [key]
            finally:
                process.terminate()

    return key, port, root, serving


def move_ollama(owner, roles):
    from installed_boundary import proof_until
    key, port, root, serving = ollama_fixture(owner, "synthetic-ollama")
    (root / "start-worker").touch()

    def worker_seen():
        pid = int((root / "worker-pid").read_text())
        live = managed_guard.private_record(MODEL_ROUTE)["servers"][key]["live"]
        return pid != live["pid"] and pid in {number for number, _ in live["workers"]}

    def verify_worker():
        proof_until(worker_seen, "The worker started during use was not recorded.", 45)
        print("PASS supervised worker recorded before withdrawal", flush=True)

    exercise_ollama(owner, roles, port, serving, verify_worker=verify_worker)
    assert (root / "delivery").read_text().splitlines() == ["small:7b", "small:7b", "remote"]


def exercise_ollama(owner, roles, port, serving, timeout=8, verify_worker=None):
    with serving() as instances:
        key, = instances
        installed_assign(owner, {key: "local"})
        assert key in managed_guard.private_record(MODEL_ROUTE)["pendingServers"]
    for role, next_role in (("local", "cloud"), ("cloud", "neither")):
        with serving() as restarted:
            assert list(restarted) == [key]
            installed_assign(owner, {key: role})
            activate_role(owner, role)
            managed_runtime.run_engine("exec", roles[role], "/opt/hermes/.venv/bin/python", "-I", "-c", """
from http.client import HTTPConnection
import json, sys
def call(model=None):
    client = HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=int(sys.argv[-1]))
    if model:
        client.request("POST", "/v1/embeddings", json.dumps({"model": model, "input": "test"}),
                       {"Content-Type": "application/json"})
    else:
        client.request("GET", "/v1/models")
    response = client.getresponse()
    return response.status, json.load(response)
names = [item["id"] for item in call()[1]["data"]]
assert "small:7b" in names and ("remote" in names) == (sys.argv[2] == "cloud")
assert call("small:7b")[0] == 200
assert (call("remote")[0] == 200) == (sys.argv[2] == "cloud")
""", str(port), role, str(timeout), timeout=max(30, timeout * 3 + 6))
            if verify_worker:
                verify_worker()
                before = managed_guard.private_record(MODEL_ROUTE)
                recover_paused_writer(owner, role, roles[role])
                assert managed_guard.private_record(MODEL_ROUTE) == before
                activate_role(owner, role)
            activate_role(owner, role, endpoint="stop")
            if verify_worker:
                activate_role(owner, role)
            installed_assign(owner, {key: next_role}, running=role if verify_worker else None)
            if verify_worker:
                print(f"PASS active {role} assignment cancelled without disruption and applied with verified stop", flush=True)
            assert not managed_guard.private_record(MODEL_ROUTE)["enabled"]
    print("PASS installed Ollama restart, Local alias refusal, Cloud delivery and withdrawal", flush=True)


def cloud_routing(owner, identity):
    """Two same-name models, using only Hermes-owned Cloud profile settings."""
    from contextlib import ExitStack
    from installed_boundary import proof_until
    from hcm.managed_service import review_cloud_provider

    runtime = managed_runtime.ManagedDocker(owner.pw_uid, owner_configuration()["installation"])
    home = runtime.cloud_home()
    instances = [ollama_fixture(owner, f"cloud-{index}") for index in range(2)]
    keys = [key for key, _, _, _ in instances]
    assert len(set(keys)) == 2
    with ExitStack() as processes:
        for _, _, _, serving in instances:
            processes.enter_context(serving())
        installed_assign(owner, dict.fromkeys(keys, "cloud"))
        assert set(managed_guard.private_record(MODEL_ROUTE)["pendingServers"]) == set(keys)
    with ExitStack() as processes:
        for _, _, _, serving in instances:
            processes.enter_context(serving())
        installed_assign(owner, dict.fromkeys(keys, "cloud"))
        approved = managed_guard.private_record(MODEL_ROUTE)
        activate_role(owner, "cloud")
        managed_runtime.run_engine("exec", identity, "/opt/hermes/.venv/bin/hermes", "profile", "create", "research",
                                   "--no-alias", "--no-credentials", "--no-skills", timeout=60)
        activate_role(owner, "cloud", endpoint="stop")
        profiles = ("research", "default")
        for profile, (_, port, _, _) in zip(profiles, instances):
            folder = home if profile == "default" else home / "profiles" / profile
            model = {"provider": "custom", "base_url": f"http://127.0.0.1:{port}/v1", "default": "small:7b"}
            replace_private(folder / "config.yaml", json.dumps({"model": model}).encode(), 0o600, managed_runtime.AGENT)
        assert review_cloud_provider(runtime)[1] == "configured"
        activate_role(owner, "cloud")
        for profile, (_, port, root, _) in zip(profiles, instances):
            managed_runtime.run_engine("exec", identity, "/opt/hermes/.venv/bin/python", "-I", "-c", PROFILE_HOME + """
import json, subprocess
from http.client import HTTPConnection
port = int(sys.argv[2])
def request(path, data=None):
    client = HTTPConnection("127.0.0.1", port, timeout=15)
    client.request("POST" if data else "GET", "/v1/" + path, json.dumps(data) if data else None,
                   {"Content-Type": "application/json"})
    reply = client.getresponse()
    assert reply.status == 200, reply.status
    return json.load(reply)
assert [row["id"] for row in request("models")["data"]] == ["small:7b", "remote"]
assert request("embeddings", {"model": "small:7b", "input": "probe"})["data"][0]["embedding"] == [0.25]
assert request("chat/completions", {"model": "remote", "messages": [
    {"role": "user", "content": "probe"}]})["choices"][0]["message"]["content"] == "PINE"
result = subprocess.run(["/opt/hermes/.venv/bin/hermes", "chat", "--oneshot", "-Q", "-q", "Respond with OK."],
                        capture_output=True, timeout=65, check=True)
assert b"PINE" in result.stdout
""", profile, str(port), timeout=110)
            assert (root / "delivery").read_text().splitlines() == ["small:7b", "remote", "small:7b"]
        assert managed_guard.private_record(MODEL_ROUTE) == approved
        activate_role(owner, "cloud", endpoint="stop")
        installed_assign(owner, {keys[0]: "neither"})
        proof_until(lambda: role_status(owner)["providerState"] == "blocked", "Withdrawn profile stayed eligible.")
        assert not role_status(owner)["actionReference"]
        assert review_cloud_provider(runtime)[1] == "blocked"
        installed_assign(owner, {keys[1]: "neither"})
        assert all((root / "delivery").read_text().splitlines() == ["small:7b", "remote", "small:7b"]
                   for _, _, root, _ in instances)
        print("PASS installed Cloud same-name profile delivery, model changes and withdrawal", flush=True)


# Run the installed transaction unchanged up to each durable boundary.
# Only this disposable test process exits early. No installed files are edited.
CUT_ASSIGNMENT = """
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
from hcm import managed_guard, managed_service as service
stage, reference, changes = sys.argv[2:]
publish = managed_guard.durable_record
def write(path, record, *args, **kwargs):
    publish(path, record, *args, **kwargs)
    if path == service.STATE / "pending-policy.json" and stage == "intent":
        os._exit(73)
    if path == service.MODEL_ROUTE and stage == ("grant" if record["enabled"] else "withdrawal"):
        os._exit(73)
managed_guard.durable_record = write
def cut(fn):
    def interrupted(*args, **kwargs):
        fn(*args, **kwargs)
        os._exit(73)
    return interrupted
if stage == "drain":
    service.quiesce = cut(service.quiesce)
if stage == "acknowledgement":
    service.start_after_review = cut(service.start_after_review)
service.review_assignments(reference, json.loads(changes), int(time.monotonic()) + 600)
"""


def assignment_recovery(owner, identity):
    from installed_boundary import proof_until, terminal
    from hcm.managed_service import server_key

    binary = studio_fixture(owner)
    home = Path(owner.pw_dir)
    receiver = home / "assignment-recovery"
    settings = home / "assignment-loaded"
    settings.write_text("2048")
    os.chown(settings, owner.pw_uid, owner.pw_gid)
    Path(f"{receiver}-anonymous").touch()
    cli = hashlib.sha256((home / ".lmstudio/bin/lms").read_bytes()).hexdigest()
    prompt = ("Reviewed SHA-256 of ~/.lmstudio/bin/lms: ", cli)
    journal = STATE / "pending-policy.json"
    with subprocess.Popen(["runuser", "-u", owner.pw_name, "--", str(binary), "-c", VENDOR,
                           "127.0.0.1", str(settings), str(receiver)], stdout=subprocess.PIPE, text=True) as process:
        try:
            assert select.select([process.stdout], [], [], 12)[0]
            port, _ = map(int, process.stdout.readline().split())
            key = server_key(owner.pw_uid, port, hashlib.sha256(binary.read_bytes()).hexdigest())
            for stage in ("intent", "drain", "withdrawal", "grant", "acknowledgement"):
                grant = stage == "grant"
                if not grant:
                    installed_assign(owner, {key: "local"}, [prompt])
                if stage == "intent":
                    activate_role(owner, "local")
                    reference, _ = role_status(owner, "server-review")
                else:
                    from hcm.managed_service import assignment_reference, server_candidates
                    reference = assignment_reference(managed_guard.private_record(STATE / "boundary.json"),
                                                     managed_guard.private_record(MODEL_ROUTE), owner.pw_uid,
                                                     server_candidates(owner.pw_uid))
                changes = json.dumps({key: "local" if grant else "neither"})
                args = ["/usr/bin/env", f"SUDO_UID={owner.pw_uid}", "/usr/bin/python3", "-I", "-c",
                        CUT_ASSIGNMENT, str(CODE), stage, reference, changes]
                result, _ = terminal(args, [("Type approve to continue: ", "approve")] + ([prompt] if grant else []))
                assert result == 73, stage
                if stage == "intent":
                    proof_until(lambda: not managed_runtime.inspect("container", identity)["State"]["Running"],
                                "An abandoned assignment left the original gateway running.", 45)
                if stage != "acknowledgement":
                    intent = managed_guard.private_record(journal)
                    assert intent["operation"] == "assign-servers" and not intent["closed"]["servers"]
                    subprocess.run(command(owner, "rollback", managed_guard.reference(intent)), timeout=240, check=True)
                assert not journal.exists() and not managed_guard.private_record(MODEL_ROUTE)["servers"]
                assert not managed_runtime.inspect("container", identity)["State"]["Running"]
                assert not role_status(owner, "local")["actionReference"]
                replay, transcript = terminal(args, [("Type approve to continue: ", "cancel")], seconds=30)
                assert replay not in (0, 73) and not journal.exists() and "Type approve" not in transcript
                print(f"PASS installed assignment interrupted at {stage}, closed and rejected replay", flush=True)
        finally:
            process.terminate()


def same_name_servers(owner, identity, *, prepare_relay=False):
    """Exercise the installed private terminal, both bridges and the pinned picker."""
    from contextlib import ExitStack
    from hcm.managed_service import server_key

    home = Path(owner.pw_dir)
    binary = home / "lm-studio"
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    cli = hashlib.sha256((home / ".lmstudio/bin/lms").read_bytes()).hexdigest()
    servers = {}
    interpreter = "/opt/hermes/.venv/bin/python"

    def client(code, *args):
        return managed_runtime.run_engine("exec", identity, interpreter, "-I", "-c", code, *map(str, args), timeout=110)

    picker = Path(__file__).with_name("pinned_picker.py").read_text().split("def exercise():")[0]
    with ExitStack() as work:
        for index in range(2):
            receiver = home / f"multi-{index}"
            settings = home / f"multi-loaded-{index}"
            settings.write_text("2048" if index else "0")
            os.chown(settings, owner.pw_uid, owner.pw_gid)
            Path(f"{receiver}-multi").touch()
            if not index:
                Path(f"{receiver}-anonymous").touch()
            process = work.enter_context(subprocess.Popen(
                ["runuser", "-u", owner.pw_name, "--", str(binary), "-c", VENDOR, "127.0.0.1",
                 str(settings), str(receiver)], stdout=subprocess.PIPE, text=True))
            work.callback(process.terminate)
            assert select.select([process.stdout], [], [], 12)[0]
            port, pid = map(int, process.stdout.readline().split())
            servers[server_key(owner.pw_uid, port, digest)] = (port, receiver)
        assert len(servers) == 2
        prompt = ("Reviewed SHA-256 of ~/.lmstudio/bin/lms: ", cli)
        installed_assign(owner, dict.fromkeys(servers, "local"), [prompt, prompt, ("Dedicated vendor API token: ", TOKEN)])
        approved = managed_guard.private_record(MODEL_ROUTE)
        assert set(approved["servers"]) == set(servers)
        if prepare_relay:
            # The paired Windows exercise must follow an actual Ubuntu withdrawal.
            installed_assign(owner, dict.fromkeys(servers, "neither"))
            withdrawn = managed_guard.private_record(MODEL_ROUTE)
            assert withdrawn["version"] == 2 and not withdrawn["enabled"] and not withdrawn["servers"]
            print("PASS two Ubuntu server approvals withdrawn before the Windows relay", flush=True)
            return
        activate_role(owner, "local")
        clean_crash(owner, "local", identity)
        first, second = servers
        client("""
import subprocess
subprocess.run(["/opt/hermes/.venv/bin/hermes", "profile", "create", "research",
                "--no-alias", "--no-credentials", "--no-skills"], capture_output=True, check=True, timeout=45)
""")
        for key, (port, receiver) in servers.items():
            client(MULTI_REQUESTS, port)
            profile = "research" if key == first else "default"
            client(picker + PROFILE_HOME + """
select_provider("HCM LM Studio " + sys.argv[2], "common:7b")
""", profile, port)
            client(PROFILE_CHAT, profile, key)
            assert Path(f"{receiver}-delivery").read_text().splitlines() == ["second:3b", "common:7b"]
        assert managed_guard.private_record(MODEL_ROUTE) == approved
        activate_role(owner, "local", endpoint="stop")
        activate_role(owner, "local")
        for key, profile in ((first, "research"), (second, "default")):
            client(PROFILE_CHAT, profile, key)
            assert Path(f"{servers[key][1]}-delivery").read_text().splitlines() == ["second:3b", "common:7b", "common:7b"]
            assert "/api/show" not in Path(f"{servers[key][1]}-requests").read_text().splitlines()
        activate_role(owner, "local", endpoint="stop")
        print("PASS native picker choices persisted across restart for default and named profiles", flush=True)
        installed_assign(owner, {first: "neither"})
        removed, receiver = servers[first]
        requests = Path(f"{receiver}-requests")
        before = requests.read_bytes()
        activate_role(owner, "local")
        client("""import socket, sys
with socket.socket() as sock:
    assert sock.connect_ex(("127.0.0.1", int(sys.argv[1]))) != 0
""", removed)
        client(PROFILE_HOME + PROFILE_CHOICE, "research", first)
        client(PROFILE_CHAT, "default", second)
        client(MULTI_REQUESTS, servers[second][0])
        assert requests.read_bytes() == before
        activate_role(owner, "local", endpoint="stop")
        installed_assign(owner, {second: "neither"})
        assert not managed_guard.private_record(MODEL_ROUTE)["enabled"]
        print("PASS installed Local picker, equal names, idle server, both auth modes and withdrawal", flush=True)


PROFILE_HOME = """
import os, sys
from pathlib import Path
home = Path("/opt/data") if sys.argv[1] == "default" else Path("/opt/data/profiles") / sys.argv[1]
os.environ["HERMES_HOME"] = str(home)
"""

PROFILE_CHOICE = """
from ruamel.yaml import YAML
choice = YAML(typ="safe").load((home / "config.yaml").read_text())["model"]
assert choice["provider"] == "custom:" + sys.argv[2] and choice["default"] == "common:7b"
"""

PROFILE_CHAT = PROFILE_HOME + PROFILE_CHOICE + """
import subprocess
result = subprocess.run(["/opt/hermes/.venv/bin/hermes", "chat", "--oneshot", "-Q", "-q", "Respond with OK."],
                        capture_output=True, timeout=65, check=True)
assert b"PINE" in result.stdout
"""

MULTI_REQUESTS = """
import json, sys
from http.client import HTTPConnection
def request(path, body=None, expected=200):
    conn = HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=10)
    conn.request("POST" if body else "GET", "/v1/" + path, json.dumps(body) if body else None,
                 {"Content-Type": "application/json"})
    response = conn.getresponse()
    assert response.status == expected, response.status
    raw = response.read()
    conn.close()
    if expected == 200:
        return json.loads(raw)
assert request("models")["data"] == [{"id": name, "object": "model"} for name in ("common:7b", "second:3b")]
metadata = HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=10)
metadata.request("POST", "/api/show", json.dumps({"model": "common:7b"}), {"Content-Type": "application/json"})
assert metadata.getresponse().status == 400
metadata.close()
assert request("embeddings", {"model": "second:3b", "input": "probe"})["data"][0]["embedding"] == [0.5]
chat = {"model": "second:3b", "messages": [{"role": "user", "content": "test"}]}
request("chat/completions", dict(chat, options={"num_ctx": 8192}), 400)
assert request("chat/completions", chat)["choices"][0]["message"]["content"] == "PINE"
"""


def main():
    parts = ("--check", "--desktop", "--recovery", "--prepare-reboot", "--after-reboot",
             "--writer-recovery", "--cloud-recovery", "--model-routing", "--server-moves", "--cloud-routing", "--assignment-recovery", "--windows-relay")
    if os.geteuid() != 0 or len(sys.argv) != 4 or sys.argv[1] != "--disposable" or sys.argv[3] not in parts:
        raise SystemExit("Use --disposable OWNER with one of " + ", ".join(parts) + " on the disposable installed-service test host.")
    owner, part = pwd.getpwnam(sys.argv[2]), sys.argv[3]
    wait_for_profiles(owner)
    roles = managed_guard.private_record(STATE / "boundary.json")["roles"]
    if part.endswith("-reboot"):
        for identity in roles.values():
            state = managed_runtime.inspect("container", identity)["State"]
            assert not state["Running"] and not state["Paused"]
        return exercise(owner, roles["local"], "lmstudio", part, reboot=part)
    desktop_error = None
    if part in ("--check", "--desktop"):
        desktop_error = exercise(owner, roles["local"], "lmstudio", part)
    if part in ("--writer-recovery", "--recovery"):
        exercise(owner, roles["local"], "lmstudio", "--recovery")
        inspect_as_owner(owner)
        check_detection_only(owner)
        stop_during_transfer(owner)
    if part in ("--cloud-recovery", "--recovery"):
        # Starting Cloud first gives the provider terminal an initialized home.
        review_paused_cloud_writer(owner, roles["cloud"])
        verify_cloud_provider_terminal(owner, roles["cloud"])
        import installed_boundary
        installed_boundary.exercise(owner, roles["cloud"], command, activate_role, role_status, managed_runtime.IMAGE)
        interrupt_paused_writer(owner, roles["cloud"])
    if part in ("--model-routing", "--windows-relay"):
        studio_fixture(owner)
    if part == "--windows-relay":
        same_name_servers(owner, roles["local"], prepare_relay=True)
    if part in ("--model-routing", "--recovery"):
        same_name_servers(owner, roles["local"])
    if part in ("--server-moves", "--recovery"):
        move_ollama(owner, roles)
        llama_servers(owner, roles["local"])
    if part in ("--cloud-routing", "--recovery"):
        cloud_routing(owner, roles["cloud"])
    if part in ("--assignment-recovery", "--recovery"):
        assignment_recovery(owner, roles["local"])
    if part == "--check":
        # Later tests compare whole homes. HCM drops these stale sockets before its own home operations.
        runtime = managed_runtime.ManagedDocker(owner.pw_uid, owner_configuration()["installation"])
        discard_sockets(home_roots(runtime, managed_runtime.verify_daemon(owner.pw_uid)))
    assert not (STATE / "incident.json").exists()
    if desktop_error is not None:
        raise desktop_error


def confirmed_windows_keys(current, count, source):
    """Require two complete matching PID reports within the original readiness deadline."""
    from installed_boundary import proof_until
    keys = []

    def confirmed():
        nonlocal keys
        keys = current()
        return len(keys) == count and current() == keys

    proof_until(confirmed, "No fresh Windows process report for " + source, 60)
    return keys


def windows_servers(owner):
    """Only the disposable test driver controls fixture lifetimes, never the helper."""
    from contextlib import contextmanager
    from hcm.managed_service import windows_candidates
    from installed_boundary import proof_until, terminal

    wait_for_profiles(owner)
    code, ollama, single, router = sys.stdin.readline().split()
    result, output = terminal(command(owner, "helper-pair"), [("pairing code: ", code)])
    assert result == 0 and "The Windows helper is connected" in output
    roles = managed_guard.private_record(STATE / "boundary.json")["roles"]

    @contextmanager
    def serving(source, ports):
        print("START " + source, flush=True)
        pids = dict(zip(ports, map(int, sys.stdin.readline().split()), strict=True))

        def current():
            return [key for key, row in windows_candidates(owner.pw_uid, None).items()
                    if row["source"] == source and pids.get(row["port"]) == row["pid"]]

        keys = confirmed_windows_keys(current, len(ports), source)
        assert len(keys) == len(ports)
        yield keys
        print("STOP " + source, flush=True)
        assert sys.stdin.readline().strip() == "stopped"
        proof_until(lambda: not current(), "Windows process still reported after exit.", 60)

    port = int(ollama)
    exercise_ollama(owner, roles, port, lambda: serving("windows-ollama", [port]), timeout=30)
    ports = [int(single), int(router)]
    exercise_llama(owner, roles["local"], ports, lambda **_: serving("windows-llama-cpp", ports), timeout=30)
    assert not (STATE / "incident.json").exists()


def installed_windows_review(owner, port, identity):
    from hcm.managed_service import windows_candidates
    from installed_boundary import proof_until
    withdraw_studio(owner)
    def candidate():
        return next((key for key, row in windows_candidates(owner.pw_uid, None).items()
                     if row["port"] == port and row["source"] == "windows-lmstudio"), None)
    proof_until(candidate, "Windows server did not reappear after withdrawal.", 60)
    key = candidate()
    installed_assign(owner, {key: "local"}, [("Dedicated vendor API token: ", TOKEN)])
    proof_until(lambda: role_status(owner, "local")["actionReference"], "Windows server did not pass Link review.", 90)
    activate_role(owner, "local")
    managed_runtime.run_engine("exec", identity, "/opt/hermes/.venv/bin/python", "-I", "-c", """
import json, sys
from http.client import HTTPConnection
client = HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=30)
client.request("POST", "/v1/chat/completions", json.dumps({"model": sys.argv[2],
    "messages": [{"role": "user", "content": "Windows server approval"}]}), {"Content-Type": "application/json"})
response = client.getresponse()
assert response.status == 200 and json.load(response)["choices"][0]["message"]["content"] == "PINE"
""", str(port), MODEL)
    activate_role(owner, "local", endpoint="stop")
    print("PASS Windows server approval, Link observation and installed delivery", flush=True)


def disconnected_wsl(owner):
    from hcm import cloud_boundary
    from installed_boundary import proof_until
    assert cloud_boundary.network_mode() == "none", "WSL did not start in disconnected mode."
    proof_until(lambda: subprocess.run(["systemctl", "is-active", "--quiet", SERVICE]).returncode == 0,
                "The installed service did not recover after WSL shutdown.", 90)
    wait_for_profiles(owner)
    saved, = managed_guard.private_record(MODEL_ROUTE)["servers"].values()
    assert saved["authority"]["source"] == "windows-lmstudio" and saved["authority"]["role"] == "local"
    for role in ("local", "cloud"):
        row = role_status(owner, role)
        assert not row["running"] and not row["actionReference"]
        assert row["launchReason"] == cloud_boundary.mode_refusal("none"), role
    roles = managed_guard.private_record(STATE / "boundary.json")["roles"]
    # Withdraw the unavailable Windows server and use a fresh Ubuntu approval.
    exercise(owner, roles["local"], "lmstudio", "--after-reboot", reboot="--after-reboot")
    assert not role_status(owner, "cloud")["actionReference"]
    assert not managed_guard.private_record(MODEL_ROUTE)["servers"]
    print("PASS WSL none blocked Cloud and Windows while Ubuntu Local generated offline", flush=True)


def windows_route(owner, source, *, real, keep_for_reboot=False):
    import installed_boundary
    assert source == "windows-lmstudio"
    if real:
        from hcm.vendor_model import valid_vendor_token
        code, _ = sys.stdin.readline().split()
        token = sys.stdin.readline(514).strip()
        assert not token or valid_vendor_token(token)
        result, text = installed_boundary.terminal(command(owner, "helper-pair"), [("pairing code: ", code)])
        assert result == 0, text[-600:]
        return real_studio(owner, source, "hcm-small", token)
    roles = managed_guard.private_record(STATE / "boundary.json")["roles"]
    try:
        installed_boundary.windows_helper(owner, command, binding, confirm_generation, activate_role, role_status, roles,
                                          installed_windows_review)
    finally:
        record = managed_guard.private_record(MODEL_ROUTE)
        if record.get("servers") and not keep_for_reboot:
            installed_assign(owner, dict.fromkeys(record["servers"], "neither"))
    print(f"PASS installed WSL service used the paired native {source} process", flush=True)


def qualify_startup(owner, source, key, port, mode):
    """Use the installed product's actual user startup and paired shortcut review paths."""
    if source.startswith("windows-"):
        from hcm.managed_service import HelperClient, HELPER_SOCKET
        from windows_startup import change_shortcut
        helper = HelperClient(HELPER_SOCKET)
        for enable in (True, False):
            change_shortcut(owner, helper, key, port, mode, enable)
    else:
        subprocess.run(["runuser", "-u", owner.pw_name, "--", "env", "PYTHONPATH=" + str(candidate_source()),
                        f"XDG_RUNTIME_DIR=/run/user/{owner.pw_uid}", "/usr/bin/python3", "-c", """
import os, sys
from pathlib import Path
from hcm import provider_startup as startup
from hcm.managed_service import server_candidates
home = Path.home()
state = home / ".local/state/hermes-config-manager"
key, mode = sys.argv[1:]
before = server_candidates(os.getuid(), linux_only=True)[key]
for enable in (True, False):
    plan, target, *_ = startup.inspect_user(home, state, key, enable)
    assert target.mode == mode
    startup.change_user(home, state, plan)
    assert target.observed()["state"] == ("on" if enable else "off")
    assert before == server_candidates(os.getuid(), linux_only=True)[key]
""", key, mode], check=True, timeout=90)
    print(f"PASS {source} {mode} startup and reversal", flush=True)


def qualify_native(owner, source):
    """Installed side of a disposable native job. A restart never grants access on its own."""
    from installed_boundary import proof_until, terminal
    from hcm.managed_service import product_name, server_candidates

    assert source in {"ollama", "llama.cpp", "windows-ollama", "windows-llama-cpp"}
    code, port, model, enabled, mode = json.loads(sys.stdin.readline())
    assert type(port) is int and 1024 <= port <= 65535 and isinstance(model, str) and model
    if source.startswith("windows-"):
        result, _ = terminal(command(owner, "helper-pair"), [("pairing code: ", code)])
        assert result == 0 and not enabled
    wait_for_profiles(owner)

    def current():
        return {key: row for key, row in server_candidates(owner.pw_uid).items()
                if row["source"] == source and row["port"] == port}

    proof_until(lambda: len(current()) == 1, "Expected one confirmed native listener.", 60)
    key, = current()
    qualify_startup(owner, source, key, port, mode)
    answers = [("Type disable to approve the account change: ", "disable")] if enabled else []
    try:
        for role in ("local", "cloud", "local"):
            # The first move is direct. The return move follows an explicit withdrawal.
            before = current()[key]
            installed_assign(owner, {key: role}, answers)
            answers = []
            pending = managed_guard.private_record(MODEL_ROUTE)
            assert key in pending["pendingServers"] and key not in pending["servers"]
            print("RESTART", flush=True)
            assert sys.stdin.readline().strip() == "ready"
            proof_until(lambda: current()[key]["start"] != before["start"], "No fresh process report.", 60)
            installed_assign(owner, {key: role})
            approved = managed_guard.private_record(MODEL_ROUTE)
            assert approved["servers"][key]["authority"]["role"] == role
            if role == "local":
                real_agent_test(owner, key, product_name(source), port, model)
            else:
                identity = managed_guard.private_record(STATE / "boundary.json")["roles"]["cloud"]
                activate_role(owner, "cloud")
                try:
                    managed_runtime.run_engine("exec", identity, "/opt/hermes/.venv/bin/python", "-I", "-c", """
from http.client import HTTPConnection
import json, sys
client = HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=160)
client.request("POST", "/v1/chat/completions", json.dumps({"model": sys.argv[2], "max_tokens": 12,
               "messages": [{"role":"user", "content":"Say hello to Cloud."}]}), {"Content-Type":"application/json"})
with client.getresponse() as response:
    assert response.status == 200 and json.load(response)["choices"][0]["message"]["content"]
client.close()
""", str(port), model, timeout=180)
                finally:
                    activate_role(owner, "cloud", endpoint="stop")
                installed_assign(owner, {key: "neither"})
                assert not managed_guard.private_record(MODEL_ROUTE)["enabled"]
            print(f"PASS {source} {role} delivery after restart", flush=True)
    finally:
        if MODEL_ROUTE.exists():
            record = managed_guard.private_record(MODEL_ROUTE)
            if key in record.get("servers", {}) or key in record.get("pendingServers", {}):
                installed_assign(owner, {key: "neither"})
    assert not managed_guard.private_record(MODEL_ROUTE)["enabled"]


def real_linux_route(source, pid, model):
    owner = pwd.getpwuid(int(os.environ["SUDO_UID"]))
    token = sys.stdin.read(514).strip()
    assert source == "lmstudio"
    real_studio(owner, source, model, token, pid=pid)


def real_studio(owner, source, model, token, *, pid=None):
    """No fallback to a legacy port or a direct vendor call if the installed path fails."""
    from installed_boundary import proof_until
    from hcm.managed_service import server_candidates
    from hcm.vendor_model import valid_vendor_token

    assert not token or valid_vendor_token(token)
    wait_for_profiles(owner)

    def candidates():
        return [key for key, row in server_candidates(owner.pw_uid).items()
                if row["source"] == source and row["port"] == 1234 and (pid is None or row["pid"] == pid)]

    proof_until(lambda: len(candidates()) == 1, "Expected one reviewed LM Studio listener.", 60)
    key, = candidates()
    answers = []
    if source == "lmstudio":
        cli = Path(owner.pw_dir) / ".lmstudio/bin/lms"
        answers.append(("Reviewed SHA-256 of ~/.lmstudio/bin/lms: ", hashlib.sha256(cli.read_bytes()).hexdigest()))
    if token:
        answers.append(("Dedicated vendor API token: ", token))
    installed_assign(owner, {key: "local"}, answers)
    try:
        item = managed_guard.private_record(MODEL_ROUTE)["servers"][key]
        assert item["authority"]["linkDigest"] and item["authenticated"] is bool(token)
        assert item["authority"]["role"] == "local" and item["authority"]["source"] == source
        real_agent_test(owner, key, "LM Studio", 1234, model)
    finally:
        installed_assign(owner, {key: "neither"})
    assert not managed_guard.private_record(MODEL_ROUTE)["enabled"]
    print("PASS installed Studio detection, Link proof, Local generation and withdrawal",
          "authenticated" if token else "anonymous", flush=True)


def real_agent_test(owner, key, product, port, model):
    """Select the server with the pinned CLI, then check streaming and a full Agent response."""
    identity = managed_guard.private_record(STATE / "boundary.json")["roles"]["local"]
    picker = Path(__file__).with_name("pinned_picker.py").read_text().split("def exercise():")[0]
    activate_role(owner, "local")
    try:
        managed_runtime.run_engine("exec", identity, "/opt/hermes/.venv/bin/python", "-I", "-c", picker + """
from http.client import HTTPConnection
from ruamel.yaml import YAML
import subprocess
key, product, port, model = sys.argv[1:]
select_provider("HCM " + product + " " + port, model)
choice = YAML(typ="safe").load(Path("/opt/data/config.yaml").read_text())["model"]
assert choice["provider"] == "custom:" + key and choice["default"] == model
connection = HTTPConnection("127.0.0.1", int(port), timeout=160)
try:
    request = {"model": model, "messages": [{"role": "user", "content": "Say hello."}],
               "temperature": 0, "max_tokens": 12, "stream": True}
    connection.request("POST", "/v1/chat/completions", json.dumps(request), {"Content-Type": "application/json"})
    with connection.getresponse() as response:
        assert response.status == 200, response.status
        chunks = [json.loads(line[6:]) for line in response if line.startswith(b"data: ") and line.strip() != b"data: [DONE]"]
        assert any(choice.get("delta", {}).get("content") for chunk in chunks for choice in chunk["choices"])
finally:
    connection.close()
result = subprocess.run(["/opt/hermes/.venv/bin/hermes", "chat", "--oneshot", "-Q", "-q", "Respond with exactly OK."],
                        capture_output=True, timeout=180, check=True)
assert result.stdout.strip()
""", key, product, str(port), model, timeout=400)
    finally:
        activate_role(owner, "local", endpoint="stop")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--qualify-native" and os.geteuid() == 0:
        if sys.argv[3].startswith("windows-"):
            sys.stdin.reconfigure(encoding="utf-8-sig")
        qualify_native(pwd.getpwnam(sys.argv[2]), sys.argv[3])
    elif len(sys.argv) == 3 and sys.argv[1] == "--windows-servers" and os.geteuid() == 0:
        windows_servers(pwd.getpwnam(sys.argv[2]))
    elif len(sys.argv) == 3 and sys.argv[1] == "--disconnected-wsl" and os.geteuid() == 0:
        disconnected_wsl(pwd.getpwnam(sys.argv[2]))
    elif len(sys.argv) == 4 and sys.argv[1] in ("--disposable-windows", "--prepare-disconnected-wsl", "--real-windows") and os.geteuid() == 0:
        windows_route(pwd.getpwnam(sys.argv[2]), sys.argv[3], real=sys.argv[1] == "--real-windows",
                      keep_for_reboot=sys.argv[1] == "--prepare-disconnected-wsl")
    elif len(sys.argv) == 5 and sys.argv[1] == "--disposable-linux-vendor" and os.geteuid() == 0:
        real_linux_route(sys.argv[2], int(sys.argv[3]), sys.argv[4])
    else:
        main()
