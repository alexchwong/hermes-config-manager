"""Read-only engine discovery and recognition of retired user units."""
import http.client
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

SERVICE = "hermes-config-manager-llmster.service"
WATCHDOG = "hermes-config-manager-llmster-watchdog.service"
TIMER = "hermes-config-manager-llmster-watchdog.timer"
NATIVE_MODEL_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,159}")


def engine_listing(loopback, path):
    """Only fixed, anonymous local discovery requests. Never follow a redirect."""
    from hcm.vendor_model import DISCOVERY_LIMIT

    with loopback.connection() as client:
        client.sock.settimeout(2)
        client.request("GET", path, headers={"Connection": "close"})
        with client.getresponse() as response:
            if response.status != 200 or response.headers.get_content_type() != "application/json":
                return {}
            data = response.read(DISCOVERY_LIMIT + 1)
            if len(data) > DISCOVERY_LIMIT:
                return {}
            value = json.loads(data)
            return value if isinstance(value, dict) else {}


def unverified_listener(row, port):
    """Only a listener observation. Never construct a bindable engine route."""
    from contextlib import contextmanager
    from hcm.model_channel import tcp_entry

    if port not in (11434, 8080):
        return

    def identity():
        address = tcp_entry(("127.0.0.1", port))
        with open("/proc/net/tcp") as table:
            return [fields[9] for line in table if (fields := line.split())[1] == address and fields[3] == "0A"]

    class Anonymous:
        @contextmanager
        def connection(self):
            client = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            try:
                client.connect()
                yield client
            finally:
                client.close()

    sockets = identity()
    if len(sockets) != 1:
        return
    row.update(serving="listening", verified=False, detectionOnly=True)
    route = Anonymous()
    if port == 11434:
        version = engine_listing(route, "/api/version").get("version")
        entries = engine_listing(route, "/api/tags").get("models")
        field = "name"
    else:
        version = None
        entries = engine_listing(route, "/v1/models").get("data")
        field = "id"
    if sockets != identity():
        row.update(serving="unknown")
        return
    if isinstance(version, str) and re.fullmatch(r"[0-9][0-9a-zA-Z.+-]{0,47}", version):
        row["claimedVersion"] = version
    if isinstance(entries, list):
        keys = {item[field] for item in entries if isinstance(item, dict) and isinstance(item.get(field), str)
                and NATIVE_MODEL_KEY.fullmatch(item[field]) and ".." not in item[field]}
        row["claimedModels"] = sorted(keys)[:256]


def rescan_engines(home, protected=()):
    """Discovery evidence is separate from the protected model binding."""
    from hcm.managed_inference import listener_process
    from hcm.model_channel import VerifiedLoopback

    from hcm.managed_service import server_candidates, product_name
    from hcm.managed_inference import PRODUCTS
    engines, observed, linux = [], {}, {}
    # Windows loopback is not WSL loopback. Never use a helper observation
    # as a Linux probe address or collapse a saved grant into a new listener.
    ports = {1234: "lmstudio", 11434: "ollama", 8080: "llama.cpp"}
    if Path("/proc").is_dir():
        for key, candidate in server_candidates(os.getuid()).items():
            source, port = candidate["source"], candidate["port"]
            if source in PRODUCTS:
                ports[port] = source
                linux[port] = key
            else:
                observed[key] = dict(id=key, product=product_name(source), windows=True, port=port, listening=True)
    for item in protected:
        observed[item["id"]] = item
    hints = {}
    for port, source in ports.items():
        names = {PRODUCTS[source][0]: source}
        row = {"engine": next(iter(names.values())),
               "platform": "linux", "serving": "unknown", "version": None, "models": None,
               "port": port, "detectionOnly": source != "lmstudio"}
        engines.append(row)
        hints[port] = row
        try:
            try:
                pid = listener_process(os.getuid(), port)
            except (OSError, ValueError):
                unverified_listener(row, port)
                continue
            executable = Path(os.readlink(f"/proc/{pid}/exe"))
            info = executable.stat()
            if (executable.name not in names or info.st_uid not in {0, os.getuid()}
                    or info.st_mode & 0o022 or not stat.S_ISREG(info.st_mode)):
                continue
            route = VerifiedLoopback(pid, executable, port, exclusive=True)
            try:
                version = None
                if source == "ollama":
                    version = engine_listing(route, "/api/version").get("version")
                    path, collection, field = "/api/tags", "models", "name"
                elif source == "llama.cpp":
                    path, collection, field = "/v1/models", "data", "id"
                else:
                    path, collection, field = "/api/v1/models", "models", "key"
                entries = engine_listing(route, path).get(collection)
                route.verify_binding()
                if listener_process(os.getuid(), port) != pid:
                    continue
                row.update(engine=names[executable.name], serving="listening")
                if isinstance(version, str) and re.fullmatch(r"[0-9][0-9a-zA-Z.+-]{0,47}", version):
                    row["version"] = version
                if isinstance(entries, list):
                    keys = {entry[field] for entry in entries if isinstance(entry, dict)
                            and isinstance(entry.get(field), str) and NATIVE_MODEL_KEY.fullmatch(entry[field])
                            and ".." not in entry[field] and (source != "lmstudio" or entry.get("type") == "llm")}
                    row.update(serving="responding", models=sorted(keys)[:256], truncated=len(keys) > 256)
            finally:
                route.close()
        except (OSError, ValueError, IndexError, RuntimeError, http.client.HTTPException):
            continue
    sources = {name: source for source, (_, name) in PRODUCTS.items()}
    for key, item in observed.items():
        source = sources.get(item.get("product"))
        if not source:
            continue
        port = item["port"]
        windows = item.get("windows", False)
        serving = ("unavailable" if not item["listening"] else "blocked" if item.get("pending")
                   else "sleeping" if item.get("modelActivity") == "sleeping"
                   else "ready" if item.get("active") else "listening")
        hint = None if windows else hints.get(port)
        if (hint and hint["engine"] == source and linux.get(port, key) == key
                and (item["listening"] or hint["serving"] == "unknown")):
            hints.pop(port)
            hint["detectionOnly"] = False
            if serving != "listening" or hint["serving"] == "unknown":
                hint["serving"] = serving
        else:
            engines.append(dict(engine=source, platform="windows" if windows else "linux", port=port,
                                serving=serving, models=None, version=None, detectionOnly=False))
    return engines


def unit_path(home, name):
    path = home / ".config/systemd/user" / name
    if path.resolve() != path:
        raise ValueError("The model unit path uses a symlink. Review the link and restore a regular owner-controlled service file before continuing.")
    return path


def systemd_quote(value):
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'


def unit_files(state, *, legacy=False):
    source = str(Path(__file__).resolve().parent.parent)
    if any(char in source for char in "\r\n") or source.endswith("\\") or source.rstrip() != source:
        raise ValueError("Use a standard installation directory without a trailing space, slash escape or line break.")
    command = " ".join(systemd_quote(value) for value in (sys.executable, "-m", "hcm.models", str(state)))
    header = "[Unit]\nDescription=Hermes Config Manager"
    directory = systemd_quote(source) if legacy else source.replace("%", "%%")
    worker = f"WorkingDirectory={directory}\n"
    return {
        SERVICE: header + " llmster\n\n[Service]\nType=oneshot\nRemainAfterExit=yes\n" + worker
        + f"ExecStart={command} start\nExecStop={command} stop\nTimeoutStartSec=150\n\n[Install]\nWantedBy=default.target\n",
        WATCHDOG: header + " llmster watchdog\nAfter=" + SERVICE + "\n\n[Service]\nType=oneshot\n" + worker
        + f"ExecStart={command} watchdog\n",
        TIMER: header + " llmster watchdog timer\n\n[Timer]\nOnActiveSec=30s\nOnUnitActiveSec=30s\n"
        + f"AccuracySec=1s\nUnit={WATCHDOG}\n\n[Install]\nWantedBy=timers.target\n",
    }


def windows_distro():
    distro = os.environ.get("WSL_DISTRO_NAME", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", distro):
        raise ValueError("The WSL distro name could not be verified. Open the intended distribution from Windows and check wsl --list --verbose in PowerShell.")
    return distro


def call(argv, timeout=45):
    process = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, timeout=timeout)
    if process.returncode:
        raise ValueError(f"{Path(argv[0]).name} exited with status {process.returncode}. Review the command output and current model service status before retrying.")


if __name__ == "__main__":
    # A reviewed legacy oneshot may still have this module as its ExecStop.
    # It no longer controls any daemon or reads the supplied state directory.
    if len(sys.argv) != 3 or sys.argv[-1] != "stop":
        raise SystemExit("Model startup is retired. Review user automation in HCM.")
