"""Packaged self-replacement. Run only in a disposable Ubuntu owner home."""
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import zipfile

from workflow_client import WorkflowClient


TRANSPORT = '''
import base64, hashlib, io, json, platform, urllib.request
from pathlib import Path
from hcm import versions
from hcm.application_update import PROJECT, PACKAGE

data = Path(__file__).with_name("release.zip").read_bytes()
url = f"https://github.com/{PROJECT}/releases/download/v0.1.2/{PACKAGE}"
def fetch(host, path):
    if path == versions.HERMES_RELEASE_PATH:
        return json.dumps(dict(draft=False, prerelease=False, tag_name="v9.0.0"))
    if host == versions.HERMES_ASSETS:
        arch = "arm64" if platform.machine() == "aarch64" else "x86_64"
        link = f"/releases/tag/v3.7.1/HermesBundled-3.7.1-linux-{arch}.AppImage"
        digest = base64.b64encode(bytes(64)).decode("ascii")
        return f"version: 3.7.1\\nfiles:\\n- url: {link}\\n  sha512: {digest}\\n  size: 40\\npath: {link}\\nsha512: {digest}\\n"
    assert path == f"/repos/{PROJECT}/releases/latest"
    return json.dumps(dict(draft=False, prerelease=False, tag_name="v0.1.2", assets=[dict(
        name=PACKAGE, state="uploaded", browser_download_url=url, size=len(data),
        digest="sha256:" + hashlib.sha256(data).hexdigest())]))
versions.fetch = fetch
class Download:
    def open(self, link, timeout):
        assert link == url
        return io.BytesIO(data)
urllib.request.build_opener = lambda *args: Download()
'''


def session(process):
    for _ in range(4):
        if not select.select([process.stdout], [], [], 45)[0]:
            raise TimeoutError("Packaged server did not start.")
        line = process.stdout.readline().decode().strip()
        if line.startswith("http://127.0.0.1:"):
            return WorkflowClient(line)
    raise AssertionError("Successor did not publish its private session.")


def run(source, expected):
    home = Path.home()
    app = home / ".local/share/hermes-config-manager"
    assert not app.exists() and os.getuid() != 0
    # Ubuntu can create ~/.local group-writable when the runner provisions the state tree.
    # Only the disposable test owner may prepare this private installation.
    app.mkdir(mode=0o700, parents=True)
    for directory in (app.parent.parent, app.parent):
        assert directory.resolve(strict=True) == directory and directory.stat().st_uid == os.getuid()
        directory.chmod(0o700)
    with tempfile.TemporaryDirectory() as directory, zipfile.ZipFile(source) as package:
        transport = Path(directory)
        (transport / "sitecustomize.py").write_text(TRANSPORT)
        package.extractall(app)
        (app / "hermes-config-manager").chmod(0o755)
        (app / "VERSION").write_text("0.1.1")
        original_pin = (app / "hcm/managed_runtime.py").read_bytes()
        with zipfile.ZipFile(transport / "release.zip", "x") as successor:
            for entry in package.infolist():
                successor.writestr(entry, b"0.1.2" if entry.filename == "VERSION" else package.read(entry))
        env = dict(os.environ, PYTHONPATH=str(transport) + ":" + str(app), PYTHONDONTWRITEBYTECODE="1")
        process = subprocess.Popen([app / "hermes-config-manager", "--no-open"], env=env,
                                   stdout=subprocess.PIPE, bufsize=0)
        try:
            first = session(process)
            plan = first.request("workflow/plan", {"operation": "upgrade"})
            assert [step["kind"] for step in plan["steps"]] == ["hcm"]
            first.request("workflow/apply", {"code": plan["code"]})
            second = session(process)
            assert first.token != second.token
            assert second.request("overview")["appVersion"] == "0.1.2"
            review = second.request("workflow/result")
            assert review["stage"] == expected, review.get("reason")
            if expected == "review":
                assert [item["operation"] for item in review["steps"]] == ["update"]
                second.request("workflow/cancel", {"code": review["code"]})
            else:
                assert not review.get("steps")
            try:
                second.request("workflow/apply", {"code": plan["code"]})
            except RuntimeError:
                pass
            else:
                raise AssertionError("Old approval survived relaunch")
            previous, = app.parent.glob(".hermes-config-manager-previous-*")
            assert (previous / "VERSION").read_text() == "0.1.1"
            assert (app / "hcm/managed_runtime.py").read_bytes() == original_pin
            print("PASS package replacement, retained previous directory, new session and rescan", expected)
        finally:
            process.terminate()
            process.wait(timeout=20)


if __name__ == "__main__":
    run(Path(sys.argv[1]), sys.argv[2])
