"""Provision and verify the fixed Cloud and Local Docker resources."""
from contextlib import contextmanager, ExitStack
from http.client import HTTPException
from io import BytesIO
from urllib.parse import quote
import json
import inspect as python_inspect
import ipaddress
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile
import time

from hcm import protected_engine
from hcm.cloud_boundary import PRIVATE, private_address
from hcm.managed_files import UnixConnection
from hcm.publication import descriptor, mount_identity
from hcm.store_files import StoreFiles, DIRECTORY, FileRequestError, directory_identity as store_directory_identity


IMAGE = "docker.io/nousresearch/hermes-agent@sha256:31757ca295c4f050a47c2712bf9f2dcb5bc5d0ce3478c9709aa730d81388638b"
PLATFORM_MANIFESTS = {
    "x86_64": "sha256:0da3703087b4e8d8382b02259be16d0741dcadd8427fb0cfa7c85370a9fb0a80",
    "aarch64": "sha256:2fd6159789d0fcd8c237b011f5c3e13dcc706b3b38ed59ee93015d40002147ba",
}
DOCKER = "/usr/bin/docker"
ENGINE_ENV = {"PATH": "/usr/bin:/bin", "HOME": "/var/lib/hermes-config-manager", "LC_ALL": "C"}
AGENT = (10000, 10000)
LABEL = "io.hermes-config-manager.installation"
VOLUMES = {
    "library": "hcm-cloud-library",
    "copy": "hcm-library-copy",
    "safe": "hcm-local-safe",
    "cloud-home": "hcm-cloud-home",
    "local-home": "hcm-local-home",
}
HOMES = ("cloud-home", "local-home")
# Uninstall removes only these. Library and Safe are never deletion targets.
REMOVED_VOLUMES = (*HOMES, "copy")
ORIGINAL_VOLUMES = ("library", "safe")
ARCHIVED_ROLE = re.compile(r"hcm-previous-[0-9a-f]{32}-(cloud|local)")
STAGED_GENERATION = re.compile(r"\.hcm-[0-9a-f]{32}")
PROFILE_NAME = re.compile(r"[a-z][a-z0-9-]{0,63}")
CANDIDATES = "@candidates"
CLOUD_NETWORK = "hcm-cloud"
# Docker answers lookups from the computer's own connection when Cloud inherits a
# local resolver. Named public servers keep lookups on the Cloud network.
CLOUD_DNS = ("9.9.9.9", "149.112.112.112")
CLOUD_DNS_ARGS = tuple(value for server in CLOUD_DNS for value in ("--dns", server))
COPIER = "hcm-library-copier"
COPIER_ENTRY = "/opt/hermes/.venv/bin/python"
COPIER_COMMAND = [
    "-I", "-B", "-c",
    "import sys; sys.path.insert(0, '/app'); from hcm.publication import supervise; supervise('/library/files', '/copy')",
]
GATEWAY = "/opt/hermes/.venv/bin/hermes"
GATEWAY_PORT = 9120
LEGACY_GATEWAY_ARGS = ["gateway", "run"]
GATEWAY_ARGS = [*LEGACY_GATEWAY_ARGS, "--listen", f"127.0.0.1:{GATEWAY_PORT}"]
GATEWAY_TOKEN_FILE = "hcm-gateway-token"
GATEWAY_TOKEN_ENV = f"HERMES_DASHBOARD_SESSION_TOKEN=file:/etc/hermes/{GATEWAY_TOKEN_FILE}"
POLICY = Path("/var/lib/hermes-config-manager/policy")
ROLES = {
    "cloud": {
        "name": "hcm-cloud-hermes",
        "network": CLOUD_NETWORK,
        "volumes": {
            "cloud-home": ("/opt/data", True),
            "library": ("/library", True),
        },
    },
    "local": {
        "name": "hcm-local-hermes",
        "network": "none",
        "volumes": {
            "local-home": ("/opt/data", True),
            "copy": ("/copy", False),
            "safe": ("/safe", True),
        },
    },
}
HASH = re.compile(r"sha256:[0-9a-f]{64}\Z")
VERSION = r"([0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9})"
# Frozen bytes for the reviewed upgrade only. Never seed new folders.
LEGACY_CLOUD_GUIDE = b"""# Cloud Library

Publish material that another agent can use as a reference. Organise it as
you see fit. Skills, reports, decision guides, templates, examples,
troubleshooting notes, and checklists are possible starting points.

Files may be read or edited by other Cloud agents. Safe data and credentials
belong outside the Cloud Library. Local receives an independent read-only
copy and does not automatically execute published material.
"""


class RuntimeRefused(RuntimeError):
    """Docker resources could not be proven safe to use."""


class RetainedFolderRefused(RuntimeRefused):
    """A preserved profile folder requires review before it can be adopted."""


def platform_image():
    digest = PLATFORM_MANIFESTS.get(os.uname().machine)
    if digest is None:
        raise RuntimeRefused("No compatible platform manifest is approved for this architecture. Check uname -m and choose an HCM release supporting that architecture.")
    return IMAGE.split("@", 1)[0] + "@" + digest


def role_environment(role, *, native=True):
    store = {"cloud": "/library/files", "local": "/safe/files"}[role]
    return ["HOME=/opt/data", "HERMES_WRITE_SAFE_ROOT=/opt/data:" + store] + ([GATEWAY_TOKEN_ENV] if native else [])


def run_engine(*arguments, timeout=30, payload=None, show_pull_output=False):
    if show_pull_output and (arguments != ("image", "pull", IMAGE) or payload is not None):
        raise ValueError("Live output is limited to the approved Hermes image pull.")
    try:
        result = subprocess.run([DOCKER, "--host", "unix:///run/docker.sock", *arguments],
                                timeout=timeout, check=False, env=ENGINE_ENV, input=payload,
                                stdout=None if show_pull_output else subprocess.PIPE,
                                stderr=subprocess.STDOUT if show_pull_output else subprocess.PIPE)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeRefused("The protected Docker engine did not respond. Check systemctl status docker and Docker storage space, then rescan Agents before repeating changes.") from exc
    if result.returncode or len(result.stdout or b"") > 2 * 1024**2:
        raise RuntimeRefused("The protected Docker operation failed. Check systemctl status docker and Docker storage space, then rescan Agents before repeating changes.")
    return result.stdout or b""


def portable_header(header):
    """The two-home format and the portable format have independent version numbers."""
    if (not isinstance(header, dict) or header.get("kind") != "hcm-portable"
            or type(header.get("format")) is not int or header["format"] not in (1, 2)
            or type(header.get("layout")) is not int or header["layout"] != 1
            or header.get("runtime") != IMAGE
            or IMAGE != "docker.io/nousresearch/hermes-agent@sha256:31757ca295c4f050a47c2712bf9f2dcb5bc5d0ce3478c9709aa730d81388638b"):
        raise ValueError("This portable format, layout and Hermes version have not been verified together.")


# Runs only inside the fixed image with synthetic roots. No user configuration or code is mounted.
PRIVATE_PATH_CHECK = """
import json, sys
from pathlib import PurePosixPath
sys.path.insert(0, "/opt/hermes")
from hermes_cli.profiles import PROFILE_CREDENTIAL_PATHS, profile_path_is_private
from hermes_cli.home_data_layout import is_proxy_token_path
from agent.file_safety import is_credential_name

known = {str(value).rstrip("/") for value in PROFILE_CREDENTIAL_PATHS}
def private(relative):
    path = PurePosixPath(relative)
    return bool(known.intersection([relative, *(str(p) for p in path.parents)])
                or profile_path_is_private(path.parts) or is_proxy_token_path(path.parts)
                or any(is_credential_name(component) for component in path.parts))

print(json.dumps([private(relative) for relative in json.load(sys.stdin)]))
"""


def private_path_batch(paths):
    """Evaluate relative names, one batch per verified root. A false result is not export approval."""
    if (not isinstance(paths, list) or not 1 <= len(paths) <= 512
            or any(not isinstance(path, str) or "\\" in path or "\x00" in path
                   or any(part in ("", ".", "..") for part in path.split("/")) for path in paths)):
        raise ValueError("Invalid relative paths in private storage review.")
    payload = json.dumps(paths).encode()
    if len(payload) > 65536:
        raise ValueError("Reduce the private path review batch.")
    output = run_engine(
        "run", "--rm", "--pull", "never", "-i", "--network", "none", "--read-only", "--user", "10000:10000",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec",
        "--env", "HOME=/tmp", "--env", "HERMES_HOME=/tmp/empty",
        "--entrypoint", "/opt/hermes/.venv/bin/python", IMAGE, "-I", "-c", PRIVATE_PATH_CHECK,
        payload=payload, timeout=30)
    try:
        result = json.loads(output)
    except (ValueError, RecursionError):
        raise RuntimeRefused("Hermes returned an invalid path review. Check the installed image.") from None
    if not isinstance(result, list) or len(result) != len(paths) or any(type(item) is not bool for item in result):
        raise RuntimeRefused("Hermes private path checks were inconclusive. No portable operation is available.")
    return result


def inspect(kind, name):
    # Use the existing root-owned engine socket for read-only inspection.
    # The service chooses every identifier and method, including the API version.
    paths = {"container": "/containers/{}/json", "image": "/images/{}/json",
             "network": "/networks/{}", "volume": "/volumes/{}", "info": "/info"}
    if kind not in paths or not isinstance(name, str) or name in {".", ".."}:
        raise RuntimeRefused("Unknown inspection scope. Refresh Agents and select the original protected installation.")
    path = "/v1.44" + paths[kind].format(quote(name, safe=""))
    connection = UnixConnection(protected_engine.DOCKER_SOCKET, 0)
    try:
        connection.request("GET", path)
        with connection.getresponse() as response:
            raw = response.read(2 * 1024**2 + 1)
            if response.status != 200 or len(raw) > 2 * 1024**2:
                raise RuntimeRefused("Docker could not verify the requested resource. Check systemctl status docker and Docker storage space, then rescan Agents before repeating changes.")
            record = json.loads(raw)
            if not isinstance(record, dict):
                raise RuntimeRefused("Docker returned invalid inspection data. Check systemctl status docker and Docker storage space, then rescan Agents before repeating changes.")
            return record
    except (OSError, HTTPException, ValueError) as exc:
        raise RuntimeRefused("Docker inspection failed. Check systemctl status docker and Docker storage space, then rescan Agents before repeating changes.") from exc
    finally:
        connection.close()


def verify_daemon(owner):
    with protected_engine.connect(owner):
        pass
    info = inspect("info", "")
    security = info.get("SecurityOptions", [])
    if (not any("seccomp" in item for item in security) or
            any("rootless" in item for item in security) or info.get("LiveRestoreEnabled")):
        raise protected_engine.EngineRefused(protected_engine.FAILURES["docker-policy"], "docker-policy")
    try:
        listeners = subprocess.run(["/usr/bin/ss", "-lntpH"], capture_output=True, check=True,
                                   timeout=10, env=ENGINE_ENV)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeRefused("Could not verify Docker's listening endpoints. Have your administrator check Docker listeners and disable TCP access before protected setup.") from exc
    if b'"dockerd"' in listeners.stdout:
        raise protected_engine.EngineRefused(protected_engine.FAILURES["docker-tcp"], "docker-tcp")
    root = Path(info.get("DockerRootDir", "/"))
    if not root.is_absolute() or root == Path("/") or root.resolve(strict=True) != root:
        raise RuntimeRefused("Docker's storage root could not be verified. Preserve the data and have your administrator verify Docker’s storage path and ownership.")
    for parent in (root, *root.parents):
        found = parent.stat()
        if found.st_uid or found.st_mode & 0o022:
            raise RuntimeRefused("Docker storage is outside the protected owner boundary. Preserve the data and have your administrator verify Docker’s storage path and ownership.")
    return root


def directory_identity(fd):
    try:
        return store_directory_identity(fd)
    except FileRequestError as error:
        raise RuntimeRefused("A managed directory identity could not be verified. Have your administrator check the original Linux storage before moving data.") from error


def mounts_below(directory):
    """Find mounts under a directory in this namespace."""
    found = []
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        point = re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), line.split()[4])
        if Path(point) == directory or directory in Path(point).parents:
            found.append(point)
    return found


def open_below(directories):
    """Find processes using a directory. Containers must already be stopped."""
    prefixes = tuple(str(directory) + "/" for directory in directories)
    for process in Path("/proc").glob("[0-9]*"):
        if process.name == str(os.getpid()):
            continue
        try:
            links = [process / "cwd", process / "root", *(process / "fd").iterdir()]
        except (FileNotFoundError, ProcessLookupError):
            continue
        for link in links:
            try:
                if (os.readlink(link) + "/").startswith(prefixes):
                    return True
            except (FileNotFoundError, ProcessLookupError):
                continue
    return False


def agent_folder(folder, parent):
    """Check ownership and the store mount of an open profile directory."""
    found = os.fstat(folder)
    return ((found.st_uid, found.st_gid) == AGENT
            and mount_identity(folder) == mount_identity(parent)
            and not mounts_below(Path(os.readlink(f"/proc/self/fd/{folder}"))))


def bundled_agent_version(bundle):
    """Read static metadata from the reviewed read-only runtime."""
    try:
        with tarfile.open(fileobj=BytesIO(bundle), mode="r:") as archive:
            member = archive.next()
            if (member is None or member.name != "install-stamp.json" or not member.isreg()
                    or not 0 < member.size <= 65536 or archive.next() is not None):
                return None
            with archive.extractfile(member) as source:
                metadata = json.loads(source.read().decode("utf-8-sig"))
    except (OSError, ValueError, tarfile.TarError):
        return None
    if not isinstance(metadata, dict):
        return None
    commit, version = metadata.get("commit"), metadata.get("baseVersion")
    if (isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit) and set(commit) != {"0"}
            and isinstance(version, str) and re.fullmatch(VERSION, version) and version != "0.0.0"):
        return version
    return None


def installed_agent_version(container):
    labels = inspect("image", container["Image"]).get("Config", {}).get("Labels") or {}
    label = labels.get("org.opencontainers.image.version")
    if isinstance(label, str):
        found = re.fullmatch(rf"v?{VERSION}", label)
        if found and found[1] != "0.0.0":
            return found[1]
    try:
        bundle = run_engine("cp", container["Id"] + ":/opt/hermes/install-stamp.json", "-")
    except RuntimeRefused:
        return None
    return bundled_agent_version(bundle)


def cloud_policy_fingerprint(home):
    # Check directory identities and bounded config contents without following
    # links supplied by a managed profile. No secret leaves the protected service.
    with ExitStack() as stack:
        root = stack.enter_context(descriptor(home, DIRECTORY))
        profiles = []
        try:
            parent = stack.enter_context(descriptor("profiles", DIRECTORY, root))
        except FileNotFoundError:
            pass
        else:
            with os.scandir(parent) as entries:
                for index, entry in enumerate(entries):
                    if index >= 500:
                        raise RuntimeRefused("The Cloud profile list exceeds its inspection limit.")
                    if entry.is_dir(follow_symlinks=False) and re.fullmatch(r"[a-z][a-z0-9-]{0,63}", entry.name):
                        profiles.append(entry.name)
                    elif entry.is_symlink():
                        raise RuntimeRefused("A Cloud profile is a symbolic link. Review the configuration in Agents.")
        fingerprint = []
        for name in ["", *sorted(profiles)]:
            with ExitStack() as profile:
                fd = profile.enter_context(descriptor(name, DIRECTORY, parent)) if name else root
                files = []
                for file in ("config.yaml", ".env", "auth.json"):
                    try:
                        stream = profile.enter_context(descriptor(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, fd))
                    except FileNotFoundError:
                        continue
                    info = os.fstat(stream)
                    if not stat.S_ISREG(info.st_mode) or info.st_size > 1024**2:
                        raise RuntimeRefused("Cloud provider settings cannot be verified. Review the managed Cloud home.")
                    # ctime changes even when a writer restores the old mtime.
                    files.append((file, info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns))
                fingerprint.append((name, tuple(files)))
        return tuple(fingerprint)


# Executed as the managed user in the existing Cloud network namespace.
CLOUD_ENDPOINT_CHECK = """
import socket
import sys
from urllib.parse import urlsplit
sys.path.insert(0, "/opt/hermes")
from hermes_cli.config import get_config_path
from hermes_cli.config_store import ConfigLayer, ConfigStore, OnReadError

store = ConfigStore.for_path(get_config_path())
model = store.read(ConfigLayer.EFFECTIVE, on_error=OnReadError.RAISE, backup=False).get("model")
url = model.get("base_url") if isinstance(model, dict) else None
if not url:
    print("unknown")
else:
    endpoint = urlsplit(url)
    if endpoint.scheme not in ("http", "https") or not endpoint.hostname or endpoint.username or endpoint.password:
        raise ValueError("Invalid endpoint")
    port = endpoint.port or (443 if endpoint.scheme == "https" else 80)
    try:
        with socket.create_connection((endpoint.hostname, port), timeout=3):
            print("reachable")
    except OSError:
        print("unreachable")
"""


CLOUD_REVIEW = """
import contextlib
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit
import ipaddress
import re

sys.path.insert(0, "/opt/hermes")
from hermes_cli.config import get_config_path, load_env
from hermes_cli.config_store import ConfigLayer, ConfigStore, OnReadError
from hermes_constants import set_hermes_home_override, reset_hermes_home_override

CLOUD_PORTS = json.loads(sys.argv[3])

def blocked_category(settings):
    for label, fields in (
        ("fallback", ("fallback_model", "fallback_providers")),
        ("auxiliary", ("auxiliary",)), ("model", ("model",)),
        ("custom", ("providers", "custom_providers", "named_models", "model_profiles")),
    ):
        if cloud_provider_state({key: settings[key] for key in fields if key in settings}, CLOUD_PORTS) == "blocked":
            return label
    return "settings"

def review(names):
    verdict = "absent"
    known_model = None
    for name in names:
        home = Path("/opt/data") / "profiles" / name if name else Path("/opt/data")
        scope = set_hermes_home_override(home)
        try:
            # Explicit paths let Hermes resolve the managed overlay without
            # initializing or repairing the read-only profile home.
            store = ConfigStore.for_path(get_config_path())
            raw = store.read(ConfigLayer.RAW, on_error=OnReadError.RAISE, backup=False)
            effective = store.read(ConfigLayer.EFFECTIVE, on_error=OnReadError.RAISE, backup=False)
            env = dict(os.environ) | load_env()
            provider = env.get("HERMES_INFERENCE_PROVIDER", "")
            additions = {"model": {"provider": provider}, "providers": [
                {"base_url": 'http://' + value if key == 'OLLAMA_HOST' and '://' not in value else value}
                for key, value in env.items()
                if value and (key.endswith(("_BASE_URL", "_API_BASE", "_ENDPOINT"))
                              or key in {"OLLAMA_HOST", "OPENAI_BASE_URL"})
            ]}
            checks = [cloud_provider_state(settings, CLOUD_PORTS) for settings in (raw, effective, additions)]
            for settings, status in zip((raw, effective, additions), checks):
                if status == "blocked":
                    return "blocked:" + ("environment" if settings is additions else blocked_category(settings))
            if "invalid" in checks[1:]:
                return "invalid"
            if "configured" in checks:
                verdict = "configured"
                current = effective.get("model")
                if not name and isinstance(current, dict):
                    selected = provider or current.get("provider")
                    if selected == "ollama":
                        known_model = "ollama"
                    elif selected == "openai-codex":
                        # This inspector has read-only mounts and no network. Only
                        # the fixed local status leaves it, never credential data.
                        try:
                            from hermes_cli.auth import get_codex_auth_status
                            signed_in = get_codex_auth_status().get("logged_in")
                            known_model = "codex_saved" if signed_in is True else "codex_signin" if signed_in is False else "codex_unknown"
                        except Exception:
                            known_model = "codex_unknown"
        finally:
            reset_hermes_home_override(scope)
    return verdict + ":" + known_model if known_model is not None else verdict

class BlockedDestination(Exception):
    pass

def model_servers(names):
    # Ask Hermes itself which address each model provider resolves to. A setting it ignores,
    # overrides or uses for something other than a model never appears here. Hermes prepares a
    # home before it resolves anything, so give it a private copy of the three reviewed files.
    import shutil
    import tempfile
    from hermes_cli.config import load_config
    from hermes_cli.config_providers import get_compatible_custom_providers
    from hermes_cli.fallback_config import get_fallback_chain
    from hermes_cli.runtime_provider import resolve_runtime_provider
    found, local_names = set(), False
    PRIVATE = [ipaddress.ip_network(block) for block in json.loads(sys.argv[2])]

    def use(url):
        nonlocal local_names
        if url and cloud_provider_state({"model": {"base_url": url}}, CLOUD_PORTS) == "blocked":
            raise BlockedDestination
        host = ""
        try:
            endpoint = urlsplit(url if isinstance(url, str) else "")
            host = (endpoint.hostname or "").rstrip(".").lower()
            port = endpoint.port or {"http": 80, "https": 443}[endpoint.scheme]
            address = ipaddress.IPv4Address(host)
        except (KeyError, ValueError):
            local_names |= host != "localhost" and bool(
                re.fullmatch(r"[a-z0-9-]*[a-z][a-z0-9-]*|.+[.](local|lan|home|internal|home[.]arpa)", host))
            return
        if not address.is_loopback and any(address in block for block in PRIVATE):
            found.add((str(address), port))

    def route(provider, url=None):
        if url:
            return use(url)
        try:
            address = resolve_runtime_provider(requested=provider or None).get("base_url")
        except (ImportError, AttributeError, TypeError):
            raise  # This Hermes version answers differently, so nothing was read.
        except Exception:
            return  # Hermes cannot use this provider, so it needs no access.
        use(address)

    copy = Path(tempfile.mkdtemp(dir="/tmp"))
    os.environ["HERMES_HOME"] = str(copy)
    for name in names:
        source, home = (root / "profiles" / name if name else root for root in (Path("/opt/data"), copy))
        home.mkdir(parents=True, exist_ok=True)
        for file in ("config.yaml", ".env", "auth.json"):
            if (source / file).is_file():
                shutil.copyfile(source / file, home / file, follow_symlinks=False)
    for name in names:
        scope = set_hermes_home_override(copy / "profiles" / name if name else copy)
        try:
            config = load_config()
            route(None)
            for entry in get_compatible_custom_providers(config):
                route(entry.get("provider_key") or "custom:" + str(entry.get("name", "")))
            chains = [get_fallback_chain(config)]
            for task, settings in (config.get("auxiliary") or {}).items():
                if isinstance(settings, dict):
                    provider = str(settings.get("provider") or "").strip()
                    url = str(settings.get("base_url") or "").strip()
                    # Hermes uses an address without a provider only when it also has a key.
                    if provider not in ("", "auto"):
                        route(provider, url)
                    elif url and any(settings.get(key) for key in ("api_key", "key_env", "api_key_env")):
                        use(url)
                    chains.append(get_fallback_chain({"fallback_providers": settings.get("fallback_chain")}))
            for entry in sum(chains, []):
                route(entry["provider"], entry.get("base_url"))
        finally:
            reset_hermes_home_override(scope)
    return {"servers": sorted(found), "localNames": local_names}

try:
    with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        verdict = review(json.loads(sys.argv[1]))
        servers = None
        if verdict.split(":")[0] == "configured":
            try:
                servers = model_servers(json.loads(sys.argv[1]))
            except BlockedDestination:
                verdict = "blocked:settings"
            except Exception:
                servers = False  # Without this answer every private server stays closed, and HCM says so.
    print(verdict)
    print(json.dumps(servers))
except Exception as error:
    print("invalid:" + type(error).__name__)
"""


def private_servers(text):
    """Check the reviewed list again outside the container that produced it."""
    try:
        value = json.loads(text or "null")
        unread = value is False
        value = value or {"servers": [], "localNames": False}
        servers = [(str(ipaddress.IPv4Address(address)), port) for address, port in value["servers"]]
        if (set(value) != {"servers", "localNames"} or type(value["localNames"]) is not bool
                or any(type(port) is not int or not 0 < port < 65536 or not private_address(address) for address, port in servers)):
            raise ValueError
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeRefused("The Cloud model server review was not recognized.") from error
    return {"servers": servers, "localNames": value["localNames"], "unread": unread}


class ManagedDocker:
    def __init__(self, owner, installation):
        if type(owner) is not int or owner <= 0 or not re.fullmatch(r"[0-9a-f]{32}", installation):
            raise ValueError("Invalid managed installation identity. Refresh Agents and select the original protected installation.")
        self.owner = owner
        self.installation = installation
        self.agent_versions = {}
        self.cloud_review = None
        # Private model servers in the reviewed settings. For the protected service only, never for a report.
        self.cloud_servers = {"servers": [], "localNames": False, "unread": False}

    def cloud_home(self):
        return self.volume(verify_daemon(self.owner), "cloud-home")

    def inspect_role_config(self, role, script, *args, preview=None):
        home = self.volume(verify_daemon(self.owner), role + "-home")
        return run_engine(
            "run", "--rm", "--network", "none", "--read-only", "--user", f"{AGENT[0]}:{AGENT[1]}",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec",
            "--mount", f"type=bind,src={home},dst=/opt/data,readonly",
            "--mount", f"type=bind,src={preview or POLICY / role},dst=/etc/hermes,readonly",
            "--env", "HOME=/opt/data", "--entrypoint", "/opt/hermes/.venv/bin/python", IMAGE,
            "-I", "-c", script, *args, timeout=24,
        )

    def cloud_provider(self, cloud_ports=()):
        from hcm.managed_inference import cloud_provider_state

        home = self.cloud_home()
        for _ in range(3):
            starting = cloud_policy_fingerprint(home)
            cached = self.cloud_review
            if cached is not None and cached[:2] == (cloud_ports, starting):
                return cached[1:]
            names = [name for name, _ in starting]
            verdict = self.inspect_role_config("cloud", python_inspect.getsource(cloud_provider_state) + "\n" + CLOUD_REVIEW,
                                               json.dumps(names), json.dumps(PRIVATE), json.dumps(cloud_ports)).decode("ascii").strip()
            verdict, _, listed = verdict.partition("\n")
            servers = private_servers(listed)
            detail = None
            if re.fullmatch(r"invalid:[A-Za-z_]+", verdict):
                print("Cloud configuration reader returned " + verdict, file=sys.stderr, flush=True)
                verdict = "invalid"
            elif verdict in {"configured:ollama", "configured:codex_saved", "configured:codex_signin", "configured:codex_unknown"} or re.fullmatch(r"blocked:(fallback|auxiliary|model|custom|environment|settings)", verdict):
                verdict, detail = verdict.split(":")
            if verdict not in {"absent", "configured", "blocked", "invalid"}:
                raise RuntimeRefused("Cloud configuration review did not return a recognized result.")
            if cloud_policy_fingerprint(home) == starting:
                self.cloud_servers = servers
                self.cloud_review = (cloud_ports, starting, verdict, detail)
                return starting, verdict, detail
        raise RuntimeRefused("Cloud provider settings changed during review. Rescan Agents before activating Cloud.")

    def label(self):
        return f"{LABEL}={self.installation}"

    def resolve_image(self, reference, images=None):
        if images is not None and reference in images:
            return images[reference]
        image = inspect("image", reference)
        accepted = {reference, reference.removeprefix("docker.io/")}
        if not accepted.intersection(image.get("RepoDigests", [])) or not HASH.fullmatch(image.get("Id", "")):
            raise RuntimeRefused("The pinned Hermes image could not be verified. Check registry access and Docker storage, then prepare the approved image in Agents.")
        if images is not None:
            images[reference] = image
        return image

    def image(self):
        return self.resolve_image(IMAGE)["Id"]

    def compatible_platform_image(self, current, images=None):
        original = self.resolve_image(IMAGE, images)
        platform = self.resolve_image(platform_image(), images)
        fields = ("Os", "Architecture", "Variant", "Config", "RootFS")
        layers = original.get("RootFS") or {}
        if (original["Id"] != current
                or original.get("Os") != "linux" or not original.get("Architecture")
                or not isinstance(original.get("Config"), dict) or not layers.get("Layers")
                or any(original.get(key) != platform.get(key) for key in fields)):
            raise RuntimeRefused("The platform manifest does not match the indexed image contents. Do not run this image. Rescan Agents and prepare the approved image again.")
        return platform["Id"]

    def volume(self, root, role):
        name = VOLUMES[role]
        volume = inspect("volume", name)
        expected = root / "volumes" / name / "_data"
        if (volume.get("Driver") != "local" or volume.get("Scope") != "local"
                or volume.get("Options") or str(expected) != volume.get("Mountpoint")
                or (volume.get("Labels") or {}).get(LABEL) != self.installation
                or expected.resolve(strict=True) != expected):
            raise RuntimeRefused("A Docker store is absent or has changed identity. Preserve remaining data and review verified backups in Agents before restoring the store.")
        return expected

    def volume_inventory(self, root, keys=tuple(VOLUMES)):
        """Identify whole volume directories, including staged and earlier generations."""
        result = {}
        for key in keys:
            data = self.volume(root, key)
            with descriptor(data.parent, DIRECTORY) as directory:
                info = os.fstat(directory)
                if info.st_uid or info.st_mode & 0o022 or mounts_below(data.parent):
                    raise RuntimeRefused("A Docker volume directory is unsafe or contains another mount. Preserve it for administrator review.")
                for name in set(os.listdir(directory)) - {"_data"}:
                    if not STAGED_GENERATION.fullmatch(name):
                        raise RuntimeRefused("A Docker volume directory contains an unexpected entry. Preserve it for administrator review.")
                    with descriptor(name, DIRECTORY, directory) as wrapper:
                        held = os.fstat(wrapper)
                        if (held.st_uid or stat.S_IMODE(held.st_mode) != 0o700
                                or mount_identity(wrapper) != mount_identity(directory)
                                or set(os.listdir(wrapper)) - {"generation"}):
                            raise RuntimeRefused("A staged storage generation is unsafe. Preserve it for administrator review.")
                with descriptor("_data", DIRECTORY, directory) as live:
                    if mount_identity(live) != mount_identity(directory):
                        raise RuntimeRefused("A Docker volume crosses a mount. Preserve it for administrator review.")
                    result[key] = {"directory": directory_identity(directory), "data": directory_identity(live)}
        identities = [tuple(item[part]) for item in result.values() for part in ("directory", "data")]
        if len(set(identities)) != len(identities):
            raise RuntimeRefused("Two Docker volumes share a directory. Preserve them for administrator review.")
        return result

    def volume_gone(self, root, key):
        names = run_engine("volume", "ls", "--format", "{{.Name}}").decode().splitlines()
        return VOLUMES[key] not in names and not os.path.lexists(root / "volumes" / VOLUMES[key])

    def holders(self, root, keys):
        """Return every container that references a volume by name or path."""
        names = {VOLUMES[key] for key in keys}
        folders = [root / "volumes" / name for name in names]
        found = {}
        for identity in run_engine("container", "ls", "--all", "--no-trunc", "--quiet").decode().split():
            container = inspect("container", identity)
            for mount in container.get("Mounts") or []:
                source = Path(mount.get("Source") or "/nonexistent")
                if mount.get("Name") in names or any(
                        source == folder or folder in source.parents or source in folder.parents for folder in folders):
                    found[identity] = container
        return found

    def archived_role(self, container, image):
        """Verify a stopped runtime left behind by an image migration."""
        named = ARCHIVED_ROLE.fullmatch(container["Name"].removeprefix("/"))
        config, state = container["Config"], container["State"]
        if not named or state["Running"] or state.get("Paused") or (config.get("Labels") or {}).get(LABEL) != self.installation:
            return False
        role = named[1]
        platform = config.get("Image", "").removeprefix("docker.io/") == platform_image().removeprefix("docker.io/")
        mounts = {(entry.get("Type"), entry.get("Name") or entry.get("Source"), entry.get("Destination"), entry.get("RW"))
                  for entry in container["Mounts"]}
        expected = {("volume", VOLUMES[key], target, write) for key, (target, write) in ROLES[role]["volumes"].items()}
        expected.add(("bind", str(POLICY / role), "/etc/hermes", False))
        return (container["Image"] == image or platform) and mounts == expected

    def folder_candidates(self, records):
        """Do not promote ordinary agent-owned folders to assignments at uninstall."""
        expected = dict(records.get(CANDIDATES, {}))
        expected.update((key, value["folder"]) for key, value in records.items() if key != CANDIDATES)
        found = {}
        with self.stores() as stores:
            for role, store in (("cloud", "library"), ("local", "safe")):
                directory = stores[store].root
                for name in sorted(os.listdir(directory)):
                    key = role + "/" + name
                    if not PROFILE_NAME.fullmatch(name) or key not in expected:
                        continue
                    try:
                        with descriptor(name, DIRECTORY, directory) as folder:
                            if directory_identity(folder) == expected[key] and agent_folder(folder, directory):
                                found[key] = expected[key]
                    except OSError:
                        continue
        return found

    def network(self):
        network = inspect("network", CLOUD_NETWORK)
        if (network.get("Driver") != "bridge" or network.get("Internal")
                or network.get("Scope") != "local" or network.get("EnableIPv6")
                or (network.get("Labels") or {}).get(LABEL) != self.installation):
            raise RuntimeRefused("The Cloud network is absent or its configuration changed. Stop Cloud activity and have your administrator restore the approved network without unrelated containers.")
        endpoints = (network.get("Containers") or {}).values()
        if any(endpoint.get("Name") != ROLES["cloud"]["name"] for endpoint in endpoints):
            raise RuntimeRefused("An independent workload is attached to the Cloud network. Stop Cloud activity and have your administrator restore the approved network without unrelated containers.")
        return network["Id"]

    def role(self, role, image, *, images=None):
        policy = ROLES[role]
        container = inspect("container", policy["name"])
        host = container.get("HostConfig", {})
        config = container.get("Config", {})
        selected = container.get("Image")
        if selected != image:
            if (config.get("Image", "").removeprefix("docker.io/") != platform_image().removeprefix("docker.io/")
                    or selected != self.compatible_platform_image(image, images)):
                raise RuntimeRefused("The selected runtime image differs from the reviewed image contents. Do not run this image. Rescan Agents and prepare the approved image again.")
        mounts = {(entry.get("Type"), entry.get("Name") or entry.get("Source"), entry.get("Destination"), entry.get("RW")) for entry in container.get("Mounts", [])}
        expected = {("volume", VOLUMES[key], target, write) for key, (target, write) in policy["volumes"].items()}
        expected.add(("bind", str(POLICY / role), "/etc/hermes", False))
        networks = container.get("NetworkSettings", {}).get("Networks") or {}
        cloud_id = self.network() if role == "cloud" else None
        inherited = inspect("image", selected)["Config"].get("Env") or []
        native = config.get("Cmd") == GATEWAY_ARGS
        overrides = role_environment(role, native=native)
        names = tuple(value.split("=", 1)[0] + "=" for value in overrides)
        expected_env = [entry for entry in inherited if not entry.startswith(names)]
        if sorted(config.get("Env") or []) != sorted(expected_env + overrides):
            raise RuntimeRefused("The selected runtime inherited unapproved settings or store rights. Keep the environment stopped. Review mounts and permissions against the approved installation in Agents before recovery.")
        if (config.get("Labels", {}).get(LABEL) != self.installation
                or config.get("User") != f"{AGENT[0]}:{AGENT[1]}" or config.get("Cmd") not in (GATEWAY_ARGS, LEGACY_GATEWAY_ARGS)
                or config.get("Entrypoint") != [GATEWAY] or not host.get("Init") or host.get("GroupAdd")
                or host.get("NetworkMode") != policy["network"] or set(networks) != {policy["network"]}
                or (cloud_id and networks[policy["network"]].get("NetworkID") not in {"", cloud_id})
                or mounts != expected or len(container.get("Mounts", [])) != len(mounts)
                or host.get("Privileged") or host.get("PortBindings") or host.get("PublishAllPorts")
                or host.get("Devices") or host.get("DeviceRequests") or host.get("VolumesFrom")
                or host.get("IpcMode") != "private" or host.get("PidMode") or host.get("UTSMode")
                or not host.get("ReadonlyRootfs") or set(host.get("CapDrop") or []) != {"ALL"}
                or host.get("CapAdd")
                or set(host.get("SecurityOpt") or []) != {"no-new-privileges"}
                or host.get("RestartPolicy", {}).get("Name") not in {"", "no"}):
            raise RuntimeRefused("The selected Hermes runtime does not match its approved boundary. Keep the environment stopped. Review mounts and permissions against the approved installation in Agents before recovery.")
        expected_tmp = {"/run": "rw,noexec,nosuid,nodev", "/tmp": "rw,noexec,nosuid,nodev"}
        # Cloud containers made before CLOUD_DNS keep their inherited resolver until replaced.
        if (host.get("Dns") or []) not in ([[], list(CLOUD_DNS)] if role == "cloud" else [[]]):
            raise RuntimeRefused("The selected Hermes runtime's name lookup servers changed. Keep the environment stopped. Review its settings against the approved installation in Agents before recovery.")
        if host.get("Tmpfs") != expected_tmp or host.get("Sysctls") != {"net.ipv4.ip_unprivileged_port_start": "1024"}:
            raise RuntimeRefused("The selected Hermes runtime's temporary mounts or socket policy changed. Keep the environment stopped. Review mounts and permissions against the approved installation in Agents before recovery.")
        return container

    def create_role(self, role, image=None, transaction=None):
        policy = ROLES[role]
        arguments = [
            "create", "--name", policy["name"], "--label", self.label(), "--restart", "no",
            "--init", "--user", f"{AGENT[0]}:{AGENT[1]}", "--entrypoint", GATEWAY,
            "--mount", f"type=bind,src={POLICY / role},dst=/etc/hermes,readonly",
            "--network", policy["network"], "--ipc", "private", "--read-only",
            "--security-opt", "no-new-privileges", "--cap-drop", "ALL",
            "--tmpfs", "/run:rw,noexec,nosuid,nodev", "--tmpfs", "/tmp:rw,noexec,nosuid,nodev",
            "--sysctl", "net.ipv4.ip_unprivileged_port_start=1024",
        ]
        if role == "cloud":
            arguments.extend(CLOUD_DNS_ARGS)
        for value in role_environment(role):
            arguments.extend(("--env", value))
        for key, (target, write) in policy["volumes"].items():
            mount = f"type=volume,src={VOLUMES[key]},dst={target},volume-nocopy"
            arguments.extend(("--mount", mount if write else mount + ",readonly"))
        if transaction:
            arguments.extend(("--label", "io.hermes-config-manager.migration=" + transaction))
        run_engine(*arguments, image or IMAGE, *GATEWAY_ARGS)

    def prepare(self, *, retained=False, created=None, remember=None, reuse=False, all_new=False):
        """Create missing resources. After an uninstall, accept only recorded new volumes."""
        root = verify_daemon(self.owner)
        image = self.image()
        print("Checking the two homes and three storage volumes.", flush=True)
        existing = set(run_engine("volume", "ls", "--format", "{{.Name}}").decode().splitlines())
        for key, name in VOLUMES.items():
            tracked = created is not None and (all_new or key in REMOVED_VOLUMES)
            if name not in existing:
                if retained and not tracked:
                    raise RuntimeRefused("A retained volume is missing. Preserve the original data and review the backup before reinstalling.")
                if tracked:
                    if created.get(key):
                        raise RuntimeRefused("A new managed volume disappeared during reinstall. Check Docker storage before retrying.")
                    remember(key, None)
                run_engine("volume", "create", "--driver", "local", "--label", self.label(), name)
            volume = self.volume(root, key)
            if tracked:
                with descriptor(volume, DIRECTORY) as data:
                    found = directory_identity(data)
                    if found not in created.get(key, []):
                        # Adopt a volume only after a recorded, interrupted creation.
                        if key not in created or created[key] or os.listdir(data):
                            raise RuntimeRefused("A managed volume appeared outside this reinstall. Preserve it for review.")
                        remember(key, found)
            if key in {"library", "safe"}:
                self.prepare_file_volume(volume, reuse=reuse)
            elif key.endswith("-home"):
                with descriptor(volume, DIRECTORY) as home:
                    if not reuse and os.fstat(home).st_uid == 0 and not os.listdir(home):
                        os.fchown(home, *AGENT)
                        os.fchmod(home, 0o700)
                    found = os.fstat(home)
                    if (found.st_uid, found.st_gid, stat.S_IMODE(found.st_mode)) != (*AGENT, 0o700):
                        raise RuntimeRefused("A managed Hermes home has unexpected access rights. Keep the environment stopped. Review mounts and permissions against the approved installation in Agents before recovery.")
            elif key == "copy":
                with descriptor(volume, DIRECTORY) as copy:
                    found = os.fstat(copy)
                    if not reuse and found.st_uid == 0 and not os.listdir(copy):
                        os.fchown(copy, *AGENT)
                        os.fchmod(copy, 0o755)
                    found = os.fstat(copy)
                    if (found.st_uid, found.st_gid, stat.S_IMODE(found.st_mode)) != (*AGENT, 0o755):
                        raise RuntimeRefused("The publication directory changed its owner or permissions. Keep the environment stopped. Review mounts and permissions against the approved installation in Agents before recovery.")
        print("Preparing and checking the managed network.", flush=True)
        networks = set(run_engine("network", "ls", "--format", "{{.Name}}").decode().splitlines())
        if CLOUD_NETWORK not in networks:
            run_engine("network", "create", "--driver", "bridge", "--label", self.label(), CLOUD_NETWORK)
        self.network()
        containers = set(run_engine("container", "ls", "--all", "--format", "{{.Names}}").decode().splitlines())
        for role, policy in ROLES.items():
            print(f"Preparing and verifying the {role.title()} container.", flush=True)
            if policy["name"] not in containers:
                self.create_role(role)
            container = self.role(role, image)
            if container.get("State", {}).get("Running"):
                raise RuntimeRefused("Stop the active runtime before applying a new setup.")
        return root

    def copier(self, code, expected_id=None):
        root = verify_daemon(self.owner)
        for store in ("library", "copy"):
            self.volume(root, store)
        image = self.image()
        containers = set(run_engine("container", "ls", "--all", "--format", "{{.Names}}").decode().splitlines())
        if COPIER not in containers:
            if expected_id:
                raise RuntimeRefused("The installed copier is missing. Stop publication and review protected service repair or update in Agents.")
            run_engine(
                "create", "--name", COPIER, "--label", self.label(), "--network", "none",
                "--read-only", "--user", f"{AGENT[0]}:{AGENT[1]}", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--ipc", "private", "--restart", "no",
                "--tmpfs", "/opt/data:rw,noexec,nosuid,nodev", "--entrypoint", COPIER_ENTRY,
                "--mount", f"type=volume,src={VOLUMES['library']},dst=/library,volume-nocopy,readonly",
                "--mount", f"type=volume,src={VOLUMES['copy']},dst=/copy,volume-nocopy",
                "--mount", f"type=bind,src={code},dst=/app,readonly",
                IMAGE, *COPIER_COMMAND,
            )
        container = inspect("container", COPIER)
        if expected_id and container["Id"] != expected_id:
            raise RuntimeRefused("The installed copier was replaced. Stop publication and review protected service repair or update in Agents.")
        config, host = container["Config"], container["HostConfig"]
        mounts = {(entry["Type"], entry.get("Name", entry["Source"]), entry["Destination"], entry["RW"])
                  for entry in container.get("Mounts", [])}
        expected = {("volume", VOLUMES["library"], "/library", False),
                    ("volume", VOLUMES["copy"], "/copy", True), ("bind", str(code), "/app", False)}
        if (container.get("Image") != image or config.get("Labels", {}).get(LABEL) != self.installation
                or config.get("User") != f"{AGENT[0]}:{AGENT[1]}" or config.get("Cmd") != COPIER_COMMAND
                or config.get("Entrypoint") != [COPIER_ENTRY] or mounts != expected
                or len(container["Mounts"]) != len(expected)
                or set(container["NetworkSettings"]["Networks"] or {}) != {"none"}
                or host.get("GroupAdd") or host.get("UTSMode") or host.get("PublishAllPorts")
                or host.get("NetworkMode") != "none" or host.get("Privileged") or host.get("Devices")
                or host.get("DeviceRequests") or host.get("VolumesFrom") or host.get("PidMode")
                or host.get("PortBindings") or host.get("IpcMode") != "private" or not host.get("ReadonlyRootfs")
                or set(host.get("CapDrop") or []) != {"ALL"} or host.get("CapAdd")
                or set(host.get("SecurityOpt") or []) != {"no-new-privileges"}
                or host.get("Tmpfs") != {"/opt/data": "rw,noexec,nosuid,nodev"}
                or host.get("RestartPolicy", {}).get("Name") not in {"", "no"}):
            raise RuntimeRefused("The Library copier does not match its approved sandbox. Stop publication and review protected service repair or update in Agents.")
        if not container.get("State", {}).get("Running"):
            run_engine("start", container["Id"])
        return container["Id"]

    def prepare_file_volume(self, volume, *, reuse=False):
        with descriptor(volume, DIRECTORY) as root:
            for name, uid, gid in (("files", *AGENT), (".staging", 0, 0)):
                created = False
                if not reuse:
                    try:
                        os.mkdir(name, mode=0o700, dir_fd=root)
                        created = True
                    except FileExistsError:
                        pass
                with descriptor(name, DIRECTORY, root) as section:
                    if mount_identity(section) != mount_identity(root):
                        raise RuntimeRefused("A managed file directory crosses a mount. Keep the environment stopped. Review mounts and permissions against the approved installation in Agents before recovery.")
                    found = os.fstat(section)
                    if created:
                        os.fchown(section, uid, gid)
                    elif (found.st_uid, found.st_gid, stat.S_IMODE(found.st_mode)) != (uid, gid, 0o700):
                        raise RuntimeRefused("A managed file directory changed owner or permissions. Keep the environment stopped. Review mounts and permissions against the approved installation in Agents before recovery.")

    @contextmanager
    def stores(self, *, root=None):
        if root is None:
            root = verify_daemon(self.owner)
        with ExitStack() as stack:
            stores = {}
            for key in ("library", "safe"):
                volume = stack.enter_context(descriptor(self.volume(root, key), DIRECTORY))
                files = stack.enter_context(descriptor("files", DIRECTORY, volume))
                staging = stack.enter_context(descriptor(".staging", DIRECTORY, volume))
                if any(mount_identity(fd) != mount_identity(volume) for fd in (files, staging)):
                    raise RuntimeRefused("A protected file directory changed mounts. Keep the environment stopped. Review mounts and permissions against the approved installation in Agents before recovery.")
                stores[key] = StoreFiles(files, staging)
            yield stores

    def status(self):
        root = verify_daemon(self.owner)
        image = self.image()
        records = []
        versions = set()
        for role in ROLES:
            found = self.role(role, image)
            profiles = self.profiles(root, role)
            state = found["State"]
            runtime_image = found["Image"]
            if runtime_image not in self.agent_versions:
                version = installed_agent_version(found)
                if version is not None:
                    self.agent_versions[runtime_image] = version
            versions.add(self.agent_versions.get(runtime_image))
            records.append({"environment": role, "profiles": sorted(profiles),
                            "running": bool(state.get("Running")), "paused": bool(state.get("Paused")),
                            "ready": False, "reason": "Model and client execution have not been qualified. Complete environment setup in Agents and verify the connection in Models before launching clients."})
        publication = {"status": "unverified", "lastVerified": None}
        try:
            worker = inspect("container", COPIER)
            if worker.get("Config", {}).get("Labels", {}).get(LABEL) == self.installation:
                lines = run_engine("logs", "--tail", "1", worker["Id"]).splitlines()
                if lines:
                    freshness = json.loads(lines[0])
                    observed = freshness.get("lastVerified")
                    if type(observed) is int and 0 <= observed <= time.time():
                        current = worker.get("State", {}).get("Running") and time.time() - observed < 20
                        state = "fresh" if current and freshness.get("publication") == "fresh" else "stale"
                        publication = {"status": state, "lastVerified": observed}
        except (RuntimeRefused, ValueError):
            pass
        return {"environments": records, "publication": publication, "image": image,
                "agentVersion": versions.pop() if len(versions) == 1 else None}

    def profiles(self, root, role):
        home = self.volume(root, role + "-home")
        with descriptor(home, DIRECTORY) as state:
            profiles = {"default": directory_identity(state)}
            try:
                with descriptor("profiles", DIRECTORY, state) as directory:
                    if mount_identity(state) != mount_identity(directory):
                        raise RuntimeRefused("The profile directory crosses a mount. Keep the environment stopped. Review mounts and permissions against the approved installation in Agents before recovery.")
                    with os.scandir(directory) as children:
                        for index, child in enumerate(children):
                            if index >= 500:
                                raise RuntimeRefused("The protected profile list exceeds its inspection limit. Review unused profiles in Hermes and reduce the number of profile directories after backing them up.")
                            name = child.name
                            if (name != "default" and re.fullmatch(r"[a-z][a-z0-9-]{0,63}", name)
                                    and child.is_dir(follow_symlinks=False)):
                                with descriptor(name, DIRECTORY, directory) as profile:
                                    if mount_identity(profile) != mount_identity(state):
                                        raise RuntimeRefused("A verified profile crosses a mount. Keep the environment stopped. Review mounts and permissions against the approved installation in Agents before recovery.")
                                    profiles[name] = directory_identity(profile)
            except FileNotFoundError:
                pass
        return profiles

    def assign_folders(self, remember, records):
        """Bind each profile once. Candidates come only from a completed uninstall."""
        root = verify_daemon(self.owner)
        for role in ROLES:
            self.role(role, self.image())
            store = "library" if role == "cloud" else "safe"
            with self.stores() as stores:
                directory = stores[store].root
                for name, identity in self.profiles(root, role).items():
                    key = f"{role}/{name}"
                    prior = records.get(key)
                    if prior is not None and prior["profile"] != identity:
                        raise RuntimeRefused("A profile identity changed. Its original folder has been preserved. Preserve the folder and review the original profile assignment in Agents.")
                    if prior is None:
                        candidate = records.get(CANDIDATES, {}).get(key)
                        try:
                            os.mkdir(name, mode=0o700, dir_fd=directory)
                        except FileExistsError as exc:
                            if candidate is not None:
                                with descriptor(name, DIRECTORY, directory) as folder:
                                    if (directory_identity(folder) == candidate and agent_folder(folder, directory)
                                            and stat.S_IMODE(os.fstat(folder).st_mode) == 0o700):
                                        remember(key, {"profile": identity, "folder": candidate})
                                        continue
                                label = "Cloud Library" if role == "cloud" else "Local Safe"
                                raise RetainedFolderRefused(
                                    f"A folder kept by uninstall changed at {label}/{name}. Preserve it. Have your administrator "
                                    "verify that it is the original agent-owned folder with no mounts, restore mode 0700, "
                                    "then rescan Agents.") from exc
                            raise RuntimeRefused("A profile folder exists without a verified assignment. Preserve the folder and review the original profile assignment in Agents.") from exc
                    with descriptor(name, DIRECTORY, directory) as folder:
                        folder_id = directory_identity(folder)
                        if mount_identity(folder) != mount_identity(directory):
                            raise RuntimeRefused("An assigned folder crosses a mount. Keep the environment stopped. Review mounts and permissions against the approved installation in Agents before recovery.")
                        if prior is not None:
                            if prior["folder"] != folder_id:
                                raise RuntimeRefused("A profile folder changed identity. Review it before continuing.")
                            continue
                        os.fchown(folder, *AGENT)
                        os.fchmod(folder, 0o700)
                        os.fsync(folder)
                        os.fsync(directory)
                        remember(key, {"profile": identity, "folder": folder_id})

    @contextmanager
    def stop_writers(self, store, *, validate=None):
        role = "cloud" if store == "library" else "local"
        image = self.image()
        writer = self.role(role, image)
        state = writer["State"]
        identity = (writer["Id"], state["Pid"], state["StartedAt"])

        def verify(paused, running=True):
            if validate:
                validate()
            current = self.role(role, image)
            current_state = current["State"]
            if ((current["Id"], current_state["Pid"], current_state["StartedAt"]) != identity
                    or current_state["Running"] != running or current_state["Paused"] != paused):
                raise RuntimeRefused("The writer state changed. Review the original runtime in Agents before writing again.")

        if state["Paused"]:
            raise RuntimeRefused("The writer is already paused. Review recovery in Agents before writing again.")
        if not state["Running"]:
            try:
                yield "stopped"
            finally:
                verify(False, running=False)
            return
        if not state["Pid"]:
            raise RuntimeRefused("The writer identity is unavailable. Review the protected runtime in Agents.")
        run_engine("pause", identity[0], timeout=10)
        verify(True)
        try:
            yield "resumed"
        finally:
            verify(True)
            run_engine("unpause", identity[0], timeout=10)
            verify(False)


# Executed by the pin, without a network. Return comparisons, never configuration values.
CHOICE_REVIEW = """
import contextlib, hashlib, json, os, sys
sys.path.insert(0, "/opt/hermes")
def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()
with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
    from hermes_cli.config import get_config_path, load_env
    from hermes_cli.config_store import ConfigLayer, ConfigStore, OnReadError
    store = ConfigStore.for_path(get_config_path())
    choices = []
    for layer in (ConfigLayer.RAW, ConfigLayer.EFFECTIVE):
        value = store.read(layer, on_error=OnReadError.RAISE, backup=False)
        model = value.get("model") or {}
        if not isinstance(model, dict):
            raise ValueError()
        others = {k:v for k,v in value.items() if k in ("providers", "fallback_model", "fallback_providers",
                  "custom_providers", "model_profiles", "named_models", "auxiliary", "plugins")}
        custom = value.get("custom_providers") or []
        represented = any(isinstance(row, dict) and row.get("base_url") == model.get("base_url")
                          and row.get("model") == model.get("default")
                          and row.get("api_mode") == model.get("api_mode")
                          and not any(model.get(k) and model.get(k) != row.get(k)
                                      for k in ("api_key", "key_env", "api_key_env", "api_base"))
                          for row in custom)
        provider = model.get("provider")
        known = provider if provider in ("openrouter", "ollama", "custom", "openai-codex") else "unknown"
        if not model or (provider in (None, "", "auto") and not model.get("default")
                         and not model.get("name")):
            known = "absent"
        choices.append(dict(provider=known, model=fingerprint(model), routes=fingerprint(others),
                       registered=represented, automatic=any(others.get(k) for k in
                       ("fallback_model", "fallback_providers", "named_models", "model_profiles", "auxiliary")),
                       inline=any(model.get(k) for k in ("base_url", "api_base", "api_key", "api_key_env", "key_env"))))
    env = load_env()
    result = dict(choices=choices, env=fingerprint(env), override=any(k in env for k in
                  ("HERMES_INFERENCE_PROVIDER", "OPENROUTER_API_KEY", "OPENROUTER_BASE_URL", "OPENAI_BASE_URL")))
print(json.dumps(result))
"""


def choice_review(home):
    data = run_engine("run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL",
                      "--security-opt", "no-new-privileges", "--user", f"{AGENT[0]}:{AGENT[1]}",
                      "--tmpfs", "/tmp:rw,nosuid,nodev,noexec",
                      "--mount", f"type=bind,src={home},dst=/opt/data,readonly",
                      "--mount", f"type=bind,src={POLICY / 'cloud'},dst=/etc/hermes,readonly",
                      "--env", "HOME=/opt/data", "--entrypoint", "/opt/hermes/.venv/bin/python", IMAGE,
                      "-I", "-c", CHOICE_REVIEW, timeout=30)
    result = json.loads(data)
    if len(result["choices"]) != 2:
        raise RuntimeRefused("Review the Cloud configuration before making a change.")
    return result
