"""Point-to-point inference transport. No engine or owner operations are available here."""
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import select
import socket
import ssl
import stat
import subprocess
from socketserver import ThreadingMixIn, UnixStreamServer
import struct
import threading
import time
from urllib.parse import urlsplit

from hcm.managed_files import UnixConnection
from hcm.model_channel import SERVER_GRANT, ModelHandler, VerifiedLoopback, tcp_entry
from hcm.vendor_model import link_disabled, llama_mode, local_ollama_models, MODEL, ApprovalChanged, ModelRefused, VendorModel, WindowsVendorModel, valid_vendor_token
from hcm.publication import descriptor

BOOT_ID = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
PORT = 1123
GENERATION = {
    "temperature": (float, 0, 1), "top_p": (float, .01, 1),
    "top_k": (int, 1, 200), "repeat_penalty": (float, .8, 1.5),
    "seed": (int, 0, 2**31 - 1),
}


def generation_settings(value):
    if not isinstance(value, dict) or not value.keys() <= GENERATION.keys():
        raise ValueError("Choose only supported generation settings.")
    for key, number in value.items():
        kind, low, high = GENERATION[key]
        if type(number) not in ((int,) if kind is int else (int, float)) or not low <= number <= high:
            raise ValueError(f"{key} must be between {low} and {high}{' (integer)' if kind is int else ''}.")
    return value


def cloud_provider_state(settings, cloud_ports=()):
    """Classify provider settings without resolving credentials or sending a request."""
    if not isinstance(settings, dict):
        return "invalid"
    configured = False
    route_names = {"model", "provider", "name", "alias", "base_url", "api_base", "endpoint", "url"}
    route_blocks = {"model", "providers", "custom_providers", "fallback_model", "fallback_providers",
                    "auxiliary", "named_models", "model_profiles"}

    def check(value, field=""):
        nonlocal configured
        if isinstance(value, dict):
            for key, value in value.items():
                if not isinstance(key, str):
                    return "invalid"
                if key.casefold().replace("-", "").replace("_", "").replace(" ", "") in {"lmstudio", "llmster"}:
                    return "blocked"
                result = check(value, key.casefold())
                if result:
                    return result
        elif isinstance(value, list):
            for item in value:
                result = check(item, field)
                if result:
                    return result
        elif isinstance(value, str) and field in route_names | route_blocks | {"default"} and value.strip():
            route = value.strip()
            if "${" in route or any(ord(char) < 32 for char in route):
                return "invalid"
            normalized = re.sub(r"[^a-z0-9]", "", route.casefold().removeprefix("custom:"))
            if normalized in {"lmstudio", "llmster"} or re.match(r"(?i)^(lm[-_ ]?studio|llmster)[/:]", route):
                return "blocked"
            if "://" in route or field in {"base_url", "api_base", "endpoint", "url"}:
                try:
                    endpoint = urlsplit(route)
                    host = (endpoint.hostname or "").rstrip(".").lower()
                    port = endpoint.port
                except ValueError:
                    return "invalid"
                if endpoint.scheme not in {"http", "https"} or not host or endpoint.username or endpoint.password or endpoint.fragment:
                    return "invalid"
                if (host in {"localhost", "host.docker.internal", "gateway.docker.internal", "lmstudio.ai"}
                        or host.endswith((".localhost", ".lmstudio.ai")) or "%" in host):
                    return "blocked"
                try:
                    ip = ipaddress.ip_address(host)
                except ValueError:
                    # Numeric spellings that clients can interpret as a local IPv4 address.
                    if re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)(?:[.](?:0x[0-9a-f]+|[0-9]+))*", host):
                        return "blocked"
                    loopback = False
                else:
                    loopback = (ip.is_unspecified or ip.is_loopback or getattr(ip, "ipv4_mapped", None) is not None)
                if loopback and (port not in cloud_ports or route not in {
                        f"http://127.0.0.1:{port}/v1", f"http://127.0.0.1:{port}/v1/"}):
                    return "blocked"
            if route.casefold() not in {"auto", "inherit", "none", "default", "unbound"}:
                configured = True
        return None

    for field in route_blocks.intersection(settings):
        value = settings[field]
        if value is not None and not isinstance(value, (str, dict, list)):
            return "invalid"
        verdict = check(value, field)
        if verdict:
            return verdict
    return "configured" if configured else "absent"


def policy(role, model, profiles, dispatch):
    if (role not in ("cloud", "local") or not MODEL.fullmatch(model) or ".." in model
            or type(dispatch) is not list or len(set(dispatch)) != len(dispatch)
            or any(name not in profiles or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", name) for name in dispatch)):
        raise ModelRefused("Invalid managed inference or dispatch selection. Select the environment in Agents and approve the current server and model again in Models.")
    config = {
        "terminal": {"backend": "local", "env_passthrough": [], "credential_files": []},
        "kanban": {"dispatch_profiles": dispatch},
        "model": {"provider": "custom", "default": model, "base_url": f"http://127.0.0.1:{PORT}/v1"},
    }
    if role == "local":
        config.update({
            "fallback_model": [], "fallback_providers": [], "providers": {}, "custom_providers": [],
            "toolsets": ["terminal", "file"], "mcp_servers": {}, "plugins": {"enabled": []},
            "auxiliary": {name: {"provider": "custom", "model": model, "base_url": config["model"]["base_url"]}
                          for name in ("compression", "vision", "web_extract", "session_search", "title_generation")},
        })
    return config


def server_policy(profiles, dispatch, servers):
    """Build only locked destinations. Each key survives a change of model."""
    config = policy("local", "unbound", profiles, dispatch)
    del config["model"], config["auxiliary"]
    ports = set()
    for key, product, port in servers:
        if (not re.fullmatch(r"hcm-[a-f0-9]{16}", key) or key in config["providers"]
                or product not in {"LM Studio", "Ollama", "llama.cpp"}
                or type(port) is not int or not 1 <= port <= 65535 or port in ports):
            raise ModelRefused("Review server identities and choose a different port for each Local server.")
        ports.add(port)
        config["providers"][key] = {"name": f"HCM {product} {port}", "base_url": f"http://127.0.0.1:{port}/v1"}
    return config


# Read both layers inside the networkless inspector. The picker saves a
# default_model under providers.<key>, even for a locked server. That value
# belongs to Hermes. No endpoint or credential can accompany it.
LOCAL_CHOICES = """
import contextlib, json, os, sys
from pathlib import Path
sys.path.insert(0, "/opt/hermes")
from hermes_cli.config import get_config_path, load_env
from hermes_cli.config_store import ConfigLayer, ConfigStore, OnReadError
from hermes_cli.runtime_provider import frozen_runtime_config, resolve_runtime_provider
from hermes_constants import set_hermes_home_override, reset_hermes_home_override

def review(expected):
    store = ConfigStore.for_path(get_config_path())
    raw = store.read(ConfigLayer.RAW, on_error=OnReadError.RAISE, backup=False)
    config = store.read(ConfigLayer.MERGED, on_error=OnReadError.RAISE, backup=False)
    env = load_env()
    if any(value and (key in {"HERMES_INFERENCE_PROVIDER", "OLLAMA_HOST"} or
                      key.endswith(("_BASE_URL", "_API_BASE", "_ENDPOINT"))) for key, value in env.items()):
        return "environment"
    if any(raw.get(key) for key in ("named_models", "model_profiles", "custom_providers")):
        return "alias"
    for key, row in raw.get("providers", {}).items():
        if not isinstance(row, dict) or row.keys() - {"default_model"}:
            return "collision"
        if key not in expected and not key.startswith("hcm-"):
            return "alias"
    for key, row in expected.items():
        actual = dict(config["providers"][key])
        actual.pop("default_model", None)
        if actual != row:
            return "collision"
    if any(layer.get("fallback_model") or layer.get("fallback_providers") for layer in (raw, config)):
        return "fallback"
    main = config.get("model", {})
    overrides = ("api", "url", "api_key", "key_env", "api_key_env", "api_base", "endpoint")
    def conflicts(choice):
        key = choice.get("provider", "").removeprefix("custom:")
        return any(choice.get(field) for field in overrides) or (
            key in expected and choice.get("base_url") and choice["base_url"] != expected[key]["base_url"])
    for choice in (raw.get("model"), main):
        if isinstance(choice, dict) and conflicts(choice):
            return "collision"
    def matches(choice, name):
        provider = choice.get("provider", "")
        key = provider.removeprefix("custom:")
        if key not in expected or not isinstance(name, str) or not name:
            return False
        if conflicts(choice):
            return False
        base = expected[key]["base_url"]
        with frozen_runtime_config(config):
            route = resolve_runtime_provider(requested=provider, target_model=name)
        return (route.get("base_url") == base and route.get("api_mode") == "chat_completions"
                and not route.get("request_overrides", {}).get("extra_body"))
    selected = main.get("default") if isinstance(main, dict) else None
    for choice in config.get("auxiliary", {}).values():
        if not isinstance(choice, dict):
            continue
        if choice.get("provider") in (None, "", "auto", "inherit"):
            if choice.get("base_url") or any(choice.get(field) for field in overrides):
                return "auxiliary"
        elif not matches(choice, choice.get("model") or selected):
            return "auxiliary"
    if not isinstance(main, dict) or not raw.get("model"):
        return "missing"
    if not matches(main, selected):
        return "selection"
    return main["provider"].removeprefix("custom:") if sys.argv[2:] == ["selected"] else "verified"

names, expected = json.loads(sys.argv[1])
results = []
with contextlib.redirect_stdout(sys.stderr):
    for name in names:
        home = Path("/opt/data") if name == "default" else Path("/opt/data/profiles") / name
        scope = set_hermes_home_override(home)
        before = dict(os.environ)
        try:
            results.append(review(expected))
        except Exception:
            results.append("unknown")
        finally:
            os.environ.clear()
            os.environ.update(before)
            reset_hermes_home_override(scope)
print(json.dumps(results))
"""


def local_choices(runtime, profiles, providers, *, preview=None, selected=False):
    names = sorted(profiles)
    args = ("local", LOCAL_CHOICES, json.dumps([names, providers]))
    if selected:
        args += ("selected",)
    result = json.loads(runtime.inspect_role_config(*args, preview=preview))
    if not isinstance(result, list) or len(result) != len(names) or any(
            not (selected and isinstance(value, str) and value in providers) and
            value not in ("verified", "unknown", "environment", "alias", "collision", "fallback",
                          "selection", "auxiliary", "missing") for value in result):
        raise ModelRefused("Local profile review failed. Check the installed Hermes version and rescan.")
    return dict(zip(names, result))


def review_linux_vendor(source, owner, executable, *, desktop_digest=None):
    """Verify an executable selected by the protected deployment, never by an agent."""
    import pwd

    if type(owner) is not int or owner <= 0:
        raise ModelRefused("A model server must belong to the verified ordinary owner. Start the model server from the same regular account that configured HCM.")
    home = Path(pwd.getpwuid(owner).pw_dir)
    executable = Path(executable)
    if not executable.is_absolute() or executable.resolve(strict=True) != executable:
        raise ModelRefused("The reviewed model executable is no longer at its canonical location. Verify the vendor installation and executable ownership before approving the server again.")
    if source == "lmstudio":
        if executable.name != "lm-studio" or not isinstance(desktop_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", desktop_digest):
            raise ModelRefused("Review the exact Linux LM Studio binary before use.")
    else:
        raise ModelRefused("This process check applies to native Linux vendor servers. Verify the vendor installation and executable ownership before approving the server again.")
    return reviewed_binary(executable, owner, desktop_digest, os.O_NOFOLLOW)


def reviewed_binary(path, owner, desktop_digest, flags):
    with descriptor(path, os.O_RDONLY | flags | os.O_NONBLOCK) as binary:
        status = os.fstat(binary)
        if not stat.S_ISREG(status.st_mode) or status.st_mode & 0o022 or status.st_uid not in {0, owner}:
            raise ModelRefused("The model executable is outside the approved ownership boundary. Verify the vendor installation and executable ownership before approving the server again.")
        if desktop_digest:
            with os.fdopen(binary, "rb", closefd=False) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != desktop_digest:
                    raise ModelRefused("The reviewed Desktop model binary changed. Verify the vendor installation and executable ownership before approving the server again.")
        return status.st_dev, status.st_ino


def process_start(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return None if fields[0] == "Z" else fields[19]
    except (FileNotFoundError, ProcessLookupError):
        return None


def listener_process(owner, port):
    """Find the owner of the listening socket. VerifiedLoopback rechecks it at bind."""
    address = tcp_entry(("127.0.0.1", port))
    with Path("/proc/net/tcp").open() as table:
        sockets = [f"socket:[{fields[9]}]" for row in table
                   if (fields := row.split())[1] == address and fields[3] == "0A"]
    if len(sockets) != 1:
        raise ModelRefused("Check the model listener and retry.")
    matches = []
    for process in Path("/proc").iterdir():
        if not process.name.isdecimal():
            continue
        try:
            if process.stat().st_uid != owner:
                continue
            for handle in (process / "fd").iterdir():
                try:
                    if os.readlink(handle) == sockets[0]:
                        matches.append(int(process.name))
                        break
                except FileNotFoundError:
                    continue
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    if len(matches) != 1:
        raise ModelRefused("Cannot verify a single model listener. Review source.")
    return matches[0]


class LinuxVendorModel(VendorModel):
    """Attest Linux LM Studio before sending private model requests."""

    def __init__(self, source, owner, pid, executable, port, model, secret, *, desktop_digest=None, expected_start=None):
        if not MODEL.fullmatch(model) or not valid_vendor_token(secret):
            raise ModelRefused("An approved model and a dedicated API token are required. Create a dedicated token in the model server and approve the selected model in HCM.")
        approved = review_linux_vendor(source, owner, executable, desktop_digest=desktop_digest)
        self.bind(owner, pid, executable, port, model, secret, approved, expected_start=expected_start)

    @classmethod
    def studio(cls, owner, port, digest, link_digest, *, approved=None, ask_token=None):
        pid = listener_process(owner, port)
        process_exe = Path(f"/proc/{pid}/exe")
        if approved is None:
            executable = process_exe.resolve(strict=True)
            binary = review_linux_vendor("lmstudio", owner, executable, desktop_digest=digest)
        else:
            # ProtectHome hides the pathname. Check the live inode through procfs.
            executable = Path(os.readlink(process_exe))
            if executable.name != "lm-studio" or not re.fullmatch("[0-9a-f]{64}", digest):
                raise ApprovalChanged("Review the changed LM Studio executable before use.")
            binary = reviewed_binary(process_exe, owner, digest, 0)
        target = cls.__new__(cls)
        target.loopback = VerifiedLoopback(pid, executable, port, exclusive=True, binary=binary)
        try:
            if target.loopback.process.stat().st_uid != owner:
                raise ApprovalChanged("The server account changed. Review the listener again.")
            target.model = SERVER_GRANT
            target.secret = None
            target.link_digest = link_digest
            target.authority = {"source": "lmstudio", "owner": owner, "port": port,
                                "executable": str(executable), "sha256": digest, "linkDigest": link_digest,
                                "launch": target.launch_identity(), "role": "local"}
            if approved is not None and target.authority != approved["authority"]:
                raise ApprovalChanged("The LM Studio program or launch changed. Review its Local assignment.")
            check_link(target, link_digest)
            requires_token = target.studio_inventory(review=True)
            if approved is not None:
                if requires_token != approved["authenticated"]:
                    raise ApprovalChanged("LM Studio authentication changed. Review its Local assignment.")
                target.secret = approved["secret"]
            elif requires_token:
                if ask_token is None:
                    raise ApprovalChanged("LM Studio requires authentication. Review its token in the private terminal.")
                target.secret = ask_token()
            target.probe()
            return target
        except BaseException:
            target.close()
            raise

    def launch_identity(self):
        peer = self.loopback
        peer.verify_binding()
        with (peer.process / "cmdline").open("rb") as source:
            command = source.read(131073)
        if not command or len(command) > 131072:
            raise ModelRefused("The model server launch is unreadable. Restart it and rescan.")
        return hashlib.sha256(command).hexdigest()

    def probe(self):
        if self.model is not SERVER_GRANT:
            return super().probe()
        if self.launch_identity() != self.authority["launch"]:
            raise ApprovalChanged("The server launch changed. Review it again.")
        self.studio_inventory()
        return self.loopback.start

    @contextmanager
    def connection(self):
        if self.model is not SERVER_GRANT:
            with super().connection() as client:
                yield client
            return
        self.probe()
        with self.transport() as client:
            yield client

    def server_record(self):
        return {"authority": self.authority, "authenticated": self.secret is not None, "secret": self.secret,
                "live": {"pid": int(self.loopback.process.name), "start": self.loopback.start, "boot": BOOT_ID}}

    def bind(self, owner, pid, executable, port, model, secret, binary, expected_start=None):
        self.loopback = VerifiedLoopback(pid, executable, port, exclusive=True, binary=binary)
        self.model = model
        self.secret = secret
        try:
            if expected_start is not None and self.loopback.start != expected_start:
                raise ModelRefused("The vendor process changed. Reconnect Local Hermes before using this listener.")
            if self.loopback.process.stat().st_uid != owner:
                raise ModelRefused("The approved model process is not owned by the selected login. Start the model server from the same regular account that configured HCM.")
            self.instance = self.probe()
        except BaseException:
            self.close()
            raise

    def approval(self):
        loopback = self.loopback
        return {
                "boot": BOOT_ID, "pid": int(loopback.process.name), "executable": str(loopback.executable),
                "port": loopback.port, "binary": list(loopback.binary), "start": loopback.start,
                "model": self.model, "instance": self.instance}

    @classmethod
    def resume(cls, owner, evidence, secret, *, source):
        if (source != "lmstudio" or "localOnly" in evidence
                or Path(evidence.get("executable", "")).name != "lm-studio"):
            raise ApprovalChanged("Unsupported model source. Review LM Studio in Local Hermes.")
        pid = evidence.get("pid")
        if type(pid) is not int or pid < 2:
            raise ApprovalChanged("Invalid approved process. Reconnect the model.")
        start = process_start(pid)
        if evidence.get("boot") != BOOT_ID or not start or start != evidence.get("start"):
            raise ApprovalChanged("The model server restarted. Reconnect the model.")
        if not valid_vendor_token(secret):
            raise ModelRefused("Reconnect the model using its dedicated API token.")
        route = cls.__new__(cls)
        route.bind(owner, evidence["pid"], evidence["executable"], evidence["port"],
                   evidence["model"], secret, tuple(evidence["binary"]), evidence["start"])
        if route.approval() != evidence:
            route.close()
            raise ApprovalChanged("The approved vendor process or loaded model changed. Refresh Models and approve the current instance again.")
        return route

    def close(self):
        self.loopback.close()

    def transport(self):
        return self.loopback.connection()




PRODUCTS = {"lmstudio": ("lm-studio", "LM Studio"), "ollama": ("ollama", "Ollama"),
            "llama.cpp": ("llama-server", "llama.cpp")}


def process_arguments(process):
    def fields(name):
        with (process / name).open("rb") as file:
            data = file.read(131073)
        if len(data) > 131072 or not data.endswith(b"\0"):
            raise ModelRefused("The serving process has unreadable launch options. Restart it and rescan.")
        return data[:-1].decode().split("\0")

    command = fields("cmdline")
    environment = {}
    for field in fields("environ"):
        key, separator, value = field.partition("=")
        if not separator or key in environment:
            raise ModelRefused("The server environment is ambiguous. Start the server without duplicate settings.")
        environment[key] = value
    return command, environment


def ollama_account():
    import pwd
    try:
        account = pwd.getpwnam("ollama")
    except KeyError:
        return None
    if account.pw_dir == "/usr/share/ollama" and account.pw_shell == "/bin/false" and 0 < account.pw_uid < 1000:
        return account.pw_uid
    return None


def stock_ollama(process, executable):
    """Identify the vendor's system service independently of its listening port."""
    unit = Path("/etc/systemd/system/ollama.service")
    if (executable not in (Path("/usr/local/bin/ollama"), Path("/usr/bin/ollama"))
            or unit.resolve(strict=True) != unit or executable.resolve(strict=True) != executable):
        raise ModelRefused("Check the installed Ollama service and executable.")
    for path in (unit, executable):
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_mode & 0o6022:
            raise ModelRefused("The Ollama service files need protected ownership and permissions.")
    fields = "MainPID,User,Group,FragmentPath,LoadState,ActiveState,SubState,DropInPaths,NeedDaemonReload,Transient"
    result = subprocess.run(["/usr/bin/systemctl", "show", "--all", "--property=" + fields, "ollama.service"],
                            capture_output=True, timeout=4, env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
    expected = {"MainPID": process.name, "User": "ollama", "Group": "ollama", "FragmentPath": str(unit),
                "LoadState": "loaded", "ActiveState": "active", "SubState": "running", "DropInPaths": "",
                "NeedDaemonReload": "no", "Transient": "no"}
    if (result.returncode or dict(line.split("=", 1) for line in result.stdout.decode().splitlines()) != expected
            or not os.path.samefile(process / "exe", executable)):
        raise ModelRefused("The stock Ollama unit and running server do not match. Review the system service.")
    with unit.open("rb") as stream:
        raw = stream.read(16385)
    lines = [line.strip() for line in raw.decode().splitlines() if line.strip()]
    if (len(raw) > 16384 or len(lines) != 12
            or lines[:9] != ["[Unit]", "Description=Ollama Service", "After=network-online.target", "[Service]",
                             f"ExecStart={executable} serve", "User=ollama", "Group=ollama", "Restart=always", "RestartSec=3"]
            or not re.fullmatch(r'Environment="PATH=[a-zA-Z0-9/._:-]+"', lines[9])
            or lines[10:] != ["[Install]", "WantedBy=default.target"]):
        raise ModelRefused("The Ollama system unit differs from the reviewed vendor unit.")
    return hashlib.sha256(raw).hexdigest()


def serving_processes(pid):
    """Capture every current descendant, including children of non-leader threads."""
    # /proc/PID/task/TID/children needs CONFIG_CHECKPOINT_RESTORE, absent on some kernels.
    children = {}
    for process in Path("/proc").iterdir():
        if not process.name.isdecimal():
            continue
        try:
            fields = (process / "stat").read_bytes().rsplit(b")", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError):
            continue
        if fields[0] != b"Z":
            children.setdefault(int(fields[1]), []).append(int(process.name))
    seen = {}
    pending = [pid]
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        start = process_start(current)
        if not start or len(seen) >= 1024:
            raise PermissionError("Cannot verify the server worker set. Stop outstanding tasks and rescan.")
        pending.extend(children.get(current, ()))
        if process_start(current) != start:
            raise PermissionError("The worker set changed. Rescan before reviewing access.")
        seen[current] = start
    return [[pid, start] for pid, start in sorted(seen.items())]


def llama_workers(peer, expected):
    """Match the router's loaded models to the actual child executables and launch options."""
    parent = int(peer.process.name)
    before = serving_processes(parent)
    remaining = expected.copy()
    for pid, start in before:
        if pid == parent:
            continue
        worker = Path("/proc") / str(pid)
        if (worker.stat().st_uid != peer.process.stat().st_uid
                or not os.path.samefile(worker / "exe", peer.process / "exe")):
            raise ModelRefused("An unexpected worker is running. Stop the workers and restart llama.cpp.")
        command, environment = process_arguments(worker)
        if (not command or Path(command[0]).name != "llama-server" or command[1:] not in remaining
                or process_start(pid) != start):
            raise ModelRefused("The llama.cpp worker options changed. Review the router.")
        llama_child(command, environment)
        remaining.remove(command[1:])
    if remaining or serving_processes(parent) != before:
        raise ModelRefused("The llama.cpp workers changed. Wait for loading to finish and rescan.")


def llama_child(args, environment):
    if not isinstance(args, list) or not args or not all(isinstance(v, str) for v in args):
        raise ModelRefused("The router options are unreadable.")
    port = args[args.index("--port") + 1] if "--port" in args[:-1] else "8080"
    if not re.fullmatch("[0-9]{1,5}", port) or llama_mode(args[1:], environment, int(port)) != "single":
        raise ModelRefused("Check the local router child process.")
    option = "-m" if "-m" in args else "--model"
    return args[args.index(option) + 1]


def native_mode(source, command, environment, port):
    if not command or Path(command[0]).name != PRODUCTS[source][0]:
        raise ModelRefused("Check the original server command and rescan.")
    if source == "llama.cpp":
        return llama_mode(command[1:], environment, port)
    endpoint = environment.get("OLLAMA_HOST", "127.0.0.1:11434").removeprefix("http://")
    if (command[1:] != ["serve"] or endpoint not in (f"127.0.0.1:{port}", f"localhost:{port}")
            or any(key.startswith("LD_") for key in environment)
            or environment.get("OLLAMA_KV_CACHE_DISK_SIZE", "0") != "0"):
        raise ModelRefused("Use ollama serve on loopback with OLLAMA_KV_CACHE_DISK_SIZE=0. Restart and rescan.")
    return "serve"


class NativeServer(LinuxVendorModel):
    """An Ubuntu Ollama or llama.cpp listener. Model IDs never select a different endpoint."""

    @classmethod
    def review(cls, owner, source, port, digest, role, *, approved=None, ask_token=None, inspect_cloud=False):
        if source not in ("ollama", "llama.cpp") or role not in ("cloud", "local") or not owner:
            raise ModelRefused("Choose a supported server and one environment.")
        pid = listener_process(owner, port)
        process = Path("/proc") / str(pid)
        exe = process / "exe"
        path = Path(os.readlink(exe))
        if (path.name != PRODUCTS[source][0] or not re.fullmatch("[a-f0-9]{64}", digest)
                or approved is None and path.resolve(strict=True) != path):
            raise ModelRefused("The running program differs from the selected server. Rescan before reviewing it.")
        binary = reviewed_binary(exe, owner, digest, 0)
        route = cls.__new__(cls)
        route.loopback = VerifiedLoopback(pid, path, port, exclusive=True, binary=binary)
        try:
            route.model, route.secret, route.link_digest = SERVER_GRANT, None, None
            route.authority = {"source": source, "owner": owner, "port": port, "executable": str(path),
                               "sha256": digest, "linkDigest": None, "role": role}
            route.authority["launch"] = route.launch_identity()
            if approved is not None and route.authority != approved["authority"]:
                raise ApprovalChanged("The server launch or identity changed. Review the assignment again.")
            if source == "llama.cpp":
                needs_token = route.listing("/v1/models", False, inspect_mode=True) is None
                if approved is not None:
                    if needs_token != approved["authenticated"]:
                        raise ApprovalChanged("The server authentication changed. Review access again.")
                    route.secret = approved["secret"]
                elif needs_token and ask_token:
                    route.secret = ask_token()
                if needs_token and not valid_vendor_token(route.secret):
                    raise ModelRefused("Review the dedicated server token in the private terminal.")
            if inspect_cloud and source == "ollama":
                route.cloud_disabled = route.ollama_disabled()
            else:
                route.probe()
            return route
        except BaseException:
            route.close()
            raise

    def server_record(self):
        record = super().server_record()
        record["live"]["workers"] = serving_processes(record["live"]["pid"])
        return record

    def launch_identity(self):
        peer, auth = self.loopback, self.authority
        peer.verify_binding()
        if peer.process.stat().st_uid != auth["owner"]:
            raise ApprovalChanged("The server account changed. Review its access.")
        command, env = process_arguments(peer.process)
        self.mode = native_mode(auth["source"], command, env, peer.port)
        unit = None
        if auth["source"] == "ollama" and auth["owner"] == ollama_account():
            unit = stock_ollama(peer.process, peer.executable)
            if env.get("HOME") != "/usr/share/ollama":
                raise ModelRefused("Check the Ollama service account home.")
        settings = {k: v for k, v in env.items() if k.startswith(("LLAMA_", "OLLAMA_", "GGML_", "HF_"))
                    or k in ("HOME", "XDG_CACHE_HOME")}
        return hashlib.sha256(json.dumps([command, settings, unit], sort_keys=True).encode()).hexdigest()

    def ollama_disabled(self):
        version = self.listing("/api/version", False, inspect_mode=True)
        if not version or version.get("version") != "0.40.26":
            raise ModelRefused("Check the Ollama version. This build has reviewed the 0.40.26 API.")
        status = self.listing("/api/status", False, inspect_mode=True)
        cloud = status.get("cloud") if status else None
        if not isinstance(cloud, dict) or type(cloud.get("disabled")) is not bool:
            raise ModelRefused("The serving Ollama instance did not report a cloud setting. Check the server.")
        return cloud["disabled"]

    def permitted_models(self):
        auth = self.authority
        if self.launch_identity() != auth["launch"]:
            raise ApprovalChanged("The running server options changed. Recheck its launch.")
        if auth["source"] in ("ollama", "windows-ollama"):
            if auth["role"] == "cloud":
                self.ollama_disabled()
                return None
            tags = self.listing("/api/tags", False, inspect_mode=True)
            if not tags:
                raise ModelRefused("Check the native Ollama inventory.")
            return local_ollama_models({"cloud": {"disabled": self.ollama_disabled()}}, tags)
        if self.secret and self.listing("/v1/models", False, inspect_mode=True) is not None:
            raise ApprovalChanged("The server no longer requires authentication. Review access.")
        path = "/models" if self.mode == "router" else "/v1/models"
        listing = self.listing(path, bool(self.secret), inspect_mode=True)
        if not listing or not isinstance(listing.get("data"), list):
            raise ModelRefused("Check llama.cpp model access.")
        expected = []
        names = set()
        for row in listing["data"]:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str) or row["id"] in names:
                raise ModelRefused("Check the llama.cpp model names.")
            if self.mode == "router":
                model_path, state = row.get("path"), row.get("status")
                if auth["source"] == "windows-llama-cpp":
                    model_path = windows_weights(model_path)
                if (not isinstance(model_path, str) or not model_path.startswith("/") or model_path.startswith("//")
                        or not model_path.lower().endswith(".gguf") or not isinstance(state, dict)
                        or state.get("value") not in {"loaded", "unloaded", "sleeping", "loading"}):
                    raise ModelRefused("Use only local GGUF models in the offline router.")
                args = state.get("args", [])
                if args and auth["source"] == "windows-llama-cpp":
                    args = ["llama-server", *windows_options(args[1:])]
                if args and llama_child(args, {}) != model_path:
                    raise ModelRefused("The router worker uses a different model file.")
                if state["value"] != "unloaded":
                    if not args:
                        raise ModelRefused("Check the active router model options.")
                    expected.append(args[1:])
            names.add(row["id"])
        if auth["source"] == "windows-llama-cpp":
            if sorted(expected) != sorted(self.children):
                raise ModelRefused("The active Windows router workers changed. Rescan after model loading.")
        else:
            llama_workers(self.loopback, expected)
        return names

    def probe(self):
        self.permitted_models()
        return self.loopback.start

    @contextmanager
    def connection(self):
        with self.transport() as client:
            yield client


LINK_REFUSAL = "LM Link could not be verified. Disable Link in LM Studio, check the CLI and review Local access again."


def check_link(target, digest):
    deadline = time.monotonic() + 10
    try:
        if linux_link_disabled(target, digest, deadline) and time.monotonic() < deadline:
            return
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    raise ApprovalChanged(LINK_REFUSAL)


class WindowsStudio(WindowsVendorModel):
    """A server-wide Local assignment, bound to one verified Windows process per session."""
    def __init__(self, helper, owner, server, *, approved=None, ask_token=None):
        self.helper = helper
        self.source = "windows-lmstudio"
        self.port = server["port"]
        self.model, self.secret = SERVER_GRANT, None
        self.link_digest = server.get("linkDigest")
        self.server = server
        if (server["source"] != self.source or server["listeners"] != ["127.0.0.1"]
                or not isinstance(self.link_digest, str) or not re.fullmatch("[0-9a-f]{64}", self.link_digest)):
            raise ModelRefused(LINK_REFUSAL)
        self.authority = {"owner": owner, "role": "local", "port": self.port, "source": self.source,
                          "executable": server["path"], "sha256": server["sha256"], "linkDigest": self.link_digest,
                          "principal": server["principal"]}
        if approved and self.authority != approved["authority"]:
            raise ApprovalChanged("The Windows program, account or CLI changed. Review the assignment again.")
        if not self.observe(time.monotonic() + 10):
            raise ApprovalChanged(LINK_REFUSAL)
        required = self.studio_inventory(review=True)
        if approved:
            if required != approved["authenticated"]:
                raise ApprovalChanged("Windows LM Studio authentication changed. Review access again.")
            self.secret = approved["secret"]
        elif required and ask_token:
            self.secret = ask_token()
        self.probe()

    def observe(self, deadline):
        return self.helper.link(self.server, self.link_digest, deadline)

    def check(self, found):
        if any(self.server.get(key) != value for key, value in found.items()):
            raise ApprovalChanged("The Windows server changed. Reopen Local to check its identity and Link status.")

    def probe(self):
        self.studio_inventory()
        return self.server["started"]

    def server_record(self):
        return {"authority": self.authority, "authenticated": self.secret is not None, "secret": self.secret,
                "live": {"pid": self.server["pid"], "start": self.server["started"]}}

    @contextmanager
    def connection(self):
        self.probe()
        with self.transport() as client:
            yield client


class WindowsSelection(WindowsVendorModel):
    """Keep a narrow model selection bound to the same Link and process checks as a server grant."""
    observe = WindowsStudio.observe

    def __init__(self, helper, server, model, secret, *, expected=None):
        self.helper, self.server = helper, server
        self.link_digest = server.get("linkDigest")
        if (server["listeners"] != ["127.0.0.1"] or not isinstance(self.link_digest, str)
                or not re.fullmatch("[0-9a-f]{64}", self.link_digest)
                or expected and (self.link_digest != expected.get("linkDigest")
                                 or server["principal"] != expected.get("principal"))
                or not self.observe(time.monotonic() + 10)):
            raise ApprovalChanged(LINK_REFUSAL)
        super().__init__(server["source"], server["port"], model, secret, helper, expected=expected)

    def check(self, found):
        WindowsStudio.check(self, found)
        super().check(found)

    def approval(self):
        return {**super().approval(), "linkDigest": self.link_digest, "principal": self.server["principal"]}


def windows_weights(path):
    if not isinstance(path, str) or not re.fullmatch(r"[a-zA-Z]:[\\/][^:]+", path):
        raise ModelRefused("Use an absolute model path on a local Windows drive.")
    return "/" + path.replace(chr(92), "/")


def windows_options(options):
    if not isinstance(options, list) or not all(isinstance(value, str) for value in options):
        raise ModelRefused("The Windows launch is unreadable.")
    result = options.copy()
    for index in range(1, len(result)):
        if options[index - 1] in {"--model", "-m", "--models-dir"}:
            result[index] = windows_weights(options[index])
        elif options[index - 1] == "--api-key":
            result[index] = "private-key-omitted"
    return result


class WindowsNative(WindowsVendorModel):
    """API checks stay identical on both hosts. Only the paired helper can inspect Windows processes."""
    ollama_disabled = NativeServer.ollama_disabled
    permitted_models = NativeServer.permitted_models

    def __init__(self, helper, owner, server, role, *, approved=None, inspect_cloud=False, ask_token=None):
        self.helper, self.server = helper, server
        self.source, self.port = server["source"], server["port"]
        self.model, self.secret, self.link_digest = SERVER_GRANT, None, None
        if (self.source not in ("windows-ollama", "windows-llama-cpp") or role not in ("local", "cloud") or server["listeners"] != ["127.0.0.1"]):
            raise ModelRefused("Check the Windows server assignment.")
        self.authority = {"owner": owner, "role": role, "port": self.port, "source": self.source,
                          "executable": server["path"], "sha256": server["sha256"], "linkDigest": None,
                          "principal": server["principal"], "launch": self.launch_identity()}
        if approved and self.authority != approved["authority"]:
            raise ApprovalChanged("The Windows program, account or settings changed. Review the assignment again.")
        if self.source == "windows-llama-cpp":
            requires_token = self.listing("/v1/models", False, inspect_mode=True) is None
            if approved:
                if requires_token != approved["authenticated"]:
                    raise ApprovalChanged("Check the server authentication setting.")
                self.secret = approved["secret"]
            elif requires_token and ask_token:
                self.secret = ask_token()
            if requires_token and not valid_vendor_token(self.secret):
                raise ModelRefused("Review the dedicated server token in the private terminal.")
        if inspect_cloud:
            self.cloud_disabled = self.ollama_disabled()
        else:
            self.probe()

    def launch_identity(self):
        launch = self.helper.evidence(self.server)["launch"]
        if self.source == "windows-llama-cpp":
            options = windows_options(launch.get("options"))
            self.mode = llama_mode(options, {}, self.port)
            children = launch.get("children")
            if not isinstance(children, list) or len(children) + 1 != len(launch["members"]):
                raise ModelRefused("Check the Windows router worker set.")
            self.children = []
            for child in children:
                args = windows_options(child["options"])
                llama_child(["llama-server", *args], {})
                self.children.append(args)
            return hashlib.sha256(json.dumps(options).encode()).hexdigest()
        if launch.get("mode") != "serve":
            raise ModelRefused("Review the native Ollama command.")
        return hashlib.sha256(b"ollama serve").hexdigest()

    def probe(self):
        self.permitted_models()
        return self.server["started"]

    check = WindowsStudio.check
    def server_record(self):
        record = WindowsStudio.server_record(self)
        members = self.helper.evidence(self.server)["launch"]["members"]
        record["live"]["workers"] = [[row["pid"], row["started"]] for row in members]
        return record

    connection = NativeServer.connection


class LinkLease:
    """One LM Studio instance and grant. Never shared across reconnects."""
    def __init__(self, observe, interrupt, clock=time.monotonic):
        self.observe, self.interrupt, self.clock = observe, interrupt, clock
        self.lock = threading.Lock()
        self.timer = self.timeout = None
        self.expires = 0
        self.refreshing = False
        self.closed = False

    def require(self):
        with self.lock:
            if self.closed or self.clock() >= self.expires:
                raise ModelRefused("LM Link could not be verified. Disable Link in LM Studio and rescan.")

    def start(self):
        started = self.clock()
        self.refresh(started)
        self.require()

    def tick(self):
        with self.lock:
            now = self.clock()
            if self.closed or self.refreshing or now < self.expires - 20:
                return
            if now < self.expires:
                self.refreshing = True
                self.timeout = threading.Timer(min(10, self.expires - now), self.close, (self.expires,))
                self.timeout.daemon = True
                self.timeout.start()
                threading.Thread(target=self.refresh, args=(now,), daemon=True).start()
                return
        self.close()

    def refresh(self, started):
        try:
            with self.lock:
                limit = min(started + 10, self.expires or started + 10)
            if self.observe(limit) is True:
                with self.lock:
                    now = self.clock()
                    if not self.closed and now < limit:
                        self.refreshing = False
                        if self.timeout:
                            self.timeout.cancel()
                        self.expires = started + 120
                        if self.timer:
                            self.timer.cancel()
                        self.timer = threading.Timer(self.expires - now, self.close, (self.expires,))
                        self.timer.daemon = True
                        self.timer.start()
                        return
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            pass
        self.close()

    def close(self, expected=None):
        with self.lock:
            if self.closed or (expected is not None and self.expires != expected):
                return
            self.closed = True
            if self.timeout:
                self.timeout.cancel()
            if self.timer:
                self.timer.cancel()
        self.interrupt()


# The reviewed executable is in a home hidden from the service. Check it
# and exec the same descriptor as the ordinary owner in the transient unit.
LINK_COMMAND = """
import hashlib, os, stat, sys
path = os.path.join(os.environ["HOME"], ".lmstudio/bin/lms")
fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
info = os.fstat(fd)
if (not os.getuid() or os.path.realpath(path) != path or not stat.S_ISREG(info.st_mode)
        or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o6022):
    sys.exit(1)
with os.fdopen(fd, 'rb', closefd=False) as source:
    if hashlib.file_digest(source, 'sha256').hexdigest() != sys.argv[1]:
        sys.exit(1)
os.set_inheritable(fd, True)
os.execve(fd, [path, "link", "status", "--json", "--port", sys.argv[2]], os.environ)
"""


def linux_link_disabled(target, digest, deadline):
    import pwd
    peer = target.loopback
    peer.verify_binding()
    owner = peer.process.stat().st_uid
    if not owner or not re.fullmatch("[a-f0-9]{64}", digest):
        return False
    home = pwd.getpwuid(owner).pw_dir
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return False
    command = ["/usr/bin/systemd-run", "--quiet", "--pipe", "--wait", "--collect", f"--uid={owner}",
               "--property=NoNewPrivileges=yes", "--property=CapabilityBoundingSet=",
               "--property=ProtectSystem=strict", "--property=ProtectHome=read-only",
               "--property=TimeoutStopSec=500ms", f"--property=RuntimeMaxSec={int(remaining * 1000)}ms",
               f"--setenv=HOME={home}", "/usr/bin/python3", "-I", "-c", LINK_COMMAND, digest, str(peer.port)]
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        try:
            data = bytearray()
            while len(data) <= 65536:
                wait = deadline - time.monotonic()
                if wait <= 0 or not select.select([process.stdout], [], [], wait)[0]:
                    return False
                chunk = os.read(process.stdout.fileno(), 8192)
                if not chunk:
                    break
                data.extend(chunk)
            if len(data) > 65536 or process.wait(timeout=deadline-time.monotonic()):
                return False
        finally:
            if process.poll() is None:
                process.kill()
    peer.verify_binding()
    return link_disabled(data)


class Channel(ThreadingMixIn, UnixStreamServer):
    """One protected listener per runtime, bound to one process and PID namespace."""
    daemon_threads = True

    def __init__(self, path, target, model, secret, namespace, uid=10000, *, link_status=None, slots=None):
        if model is SERVER_GRANT:
            if not namespace or (secret is not None and not valid_vendor_token(secret)):
                raise ModelRefused("Review the server authentication mode and reconnect Hermes.")
        elif not MODEL.fullmatch(model) or not namespace or not secret:
            raise ModelRefused("A verified process, model and runtime identity are required. Select the environment in Agents and approve the current server and model again in Models.")
        self.target = target
        self.namespace = namespace
        self.uid = uid
        self.model = model
        self.model_headers = {"Content-Type": "application/json", "Connection": "close"}
        if secret is not None:
            self.model_headers["Authorization"] = "Bearer " + secret
        self.slots = slots or threading.BoundedSemaphore(4)
        self.delivered = threading.Event()
        self.connections = threading.BoundedSemaphore(16)
        self.generations = 0
        self.generations_lock = threading.Lock()
        self.path = path
        self.active = set()
        self.fenced = False
        self.verify_grant = None
        self.condition = threading.Condition()
        self.lease = LinkLease(link_status, self.interrupt) if link_status else None
        if self.lease:
            self.lease.start()
        try:
            super().__init__(str(path), ModelHandler)
        except BaseException:
            if self.lease:
                self.lease.close()
            raise
        self.identity = path.lstat().st_ino
        path.chmod(0o666)

    def record_generation(self):
        with self.generations_lock:
            self.generations += 1

    def verify_request(self, request, address):
        pid, uid, _ = struct.unpack("3i", request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        request.settimeout(60)
        try:
            return uid == self.uid and Path(f"/proc/{pid}/ns/pid").stat().st_ino == self.namespace
        except OSError:
            return False

    def process_request(self, request, address):
        if not self.connections.acquire(False):
            self.shutdown_request(request)
            return
        try:
            self.track(request)
            super().process_request(request, address)
        except BaseException:
            self.untrack(request)
            self.connections.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.untrack(request)
            self.connections.release()

    def interrupt(self):
        """Fence first, then wake readers on both sides, including stalled HTTP responses."""
        with self.condition:
            self.fenced = True
            for sock in self.active:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def track(self, sock):
        with self.condition:
            if self.fenced:
                raise ModelRefused("This route has closed. Check the server and rescan.")
            self.active.add(sock)

    def untrack(self, sock):
        with self.condition:
            self.active.discard(sock)
            self.condition.notify_all()

    def check_access(self):
        if self.lease:
            self.lease.require()
        with self.condition:
            if self.fenced:
                raise ModelRefused("This route has closed. Check the server and rescan.")

    @contextmanager
    def model_channel(self):
        self.check_access()
        if self.target is None:
            self.delivered.set()
            raise ModelRefused("The selected server is offline. Restart it and reopen Hermes.")
        if self.verify_grant:
            self.verify_grant()
        if not self.slots.acquire(False):
            raise ModelRefused("The model is busy. Wait for the active request to finish or cancel it in the model application.")
        upstream = None

        def connected(sock):
            nonlocal upstream
            # http.client releases its socket reference when it sees
            # Connection: close. Keep a shutdown handle through the last byte.
            upstream = sock.dup() if not isinstance(sock, ssl.SSLSocket) else sock
            self.track(upstream)
            self.check_access()

        try:
            with self.target.connection() as connection:
                if connection.sock is connection:
                    connection.on_connect = connected
                else:
                    connected(connection.sock)
                self.delivered.set()
                yield connection
        finally:
            if upstream is not None:
                self.untrack(upstream)
                if not isinstance(upstream, ssl.SSLSocket):
                    upstream.close()
            self.slots.release()

    def server_close(self):
        if self.lease:
            self.lease.close()
        self.interrupt()
        super().server_close()
        if hasattr(self, "identity") and self.path.exists() and self.path.lstat().st_ino == self.identity:
            self.path.unlink()
        with self.condition:
            if not self.condition.wait_for(lambda: not self.active, timeout=12):
                raise ModelRefused("A model request is still closing. Keep Hermes stopped and review recovery.")


    def handle_error(self, request, client_address):
        pass


def bridge():
    config = json.loads(Path("/etc/hermes/config.yaml").read_text())
    model = config["model"]["default"]
    if not MODEL.fullmatch(model) or os.geteuid() != 10000:
        raise ModelRefused("Invalid contained model identity. Select the environment in Agents and approve the current server and model again in Models.")

    @contextmanager
    def connect():
        client = UnixConnection(Path("/model/model.sock"), 0)
        client.timeout = 430
        try:
            yield client
        finally:
            client.close()

    with ThreadingHTTPServer(("127.0.0.1", PORT), ModelHandler) as server:
        server.model = model
        server.model_headers = {"Content-Type": "application/json"}
        server.model_channel = connect
        server.serve_forever()

# This listener runs as the container's unprivileged user. The protected host
# socket terminates HTTP and authorizes the PID namespace and the model request.
BRIDGE = """
import socket, sys
from socketserver import BaseRequestHandler, ThreadingTCPServer
from threading import Thread

class Bridge(BaseRequestHandler):
    def handle(self):
        def copy(source, destination):
            try:
                while data := source.recv(65536):
                    destination.sendall(data)
            except OSError:
                pass
            finally:
                try:
                    destination.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            self.request.settimeout(440)
            channel.settimeout(440)
            channel.connect("/etc/hermes/" + sys.argv[2])
            sending = Thread(target=copy, args=(self.request, channel), daemon=True)
            sending.start()
            copy(channel, self.request)
            channel.shutdown(socket.SHUT_RDWR)
            sending.join(1)

with ThreadingTCPServer(("127.0.0.1", int(sys.argv[1])), Bridge) as server:
    server.daemon_threads = True
    server.serve_forever()
"""

# Run inside the verified namespace. This never controls the gateway or Docker.
PROBE = """
from http.client import HTTPConnection
import json
import sys
with_connection = HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=5)
with_connection.request("GET", "/v1/models")
response = with_connection.getresponse()
if sys.argv[2:] == ["--offline"]:
    raise SystemExit(0 if response.status == 503 else 1)
if response.status != 200:
    raise SystemExit(1)
rows = json.loads(response.read(524289))["data"]
if not isinstance(rows, list) or (len(sys.argv) > 2 and [row["id"] for row in rows] != [sys.argv[2]]):
    raise SystemExit(1)
"""
