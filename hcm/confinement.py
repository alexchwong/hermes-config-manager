"""Inspect declared and observed execution boundaries for managed Hermes profiles."""
from pathlib import Path
import json
import os
import re
import stat

from hcm.discovery import query, safe_load, YAMLError
from hcm.services import ENGINE
from hcm.providers import inference

IMAGE = "nousresearch/hermes-sandbox:desktop"
NAME = re.compile(r"[a-z][a-z0-9]+(?:-[a-z0-9]{2,})?")
WORK = "/workspace/work"
SHARED = "/workspace/shared"
CAPABILITIES = {"DAC_OVERRIDE", "CHOWN", "FOWNER"}
BOUNDING_CAPABILITIES = (1 << 0) | (1 << 1) | (1 << 3)
TEMPORARY_MOUNTS = {"/workspace", "/home", "/root", "/tmp", "/var/tmp", "/run"}
PROFILE_READ_ONLY = {"skills", "cache/documents", "cache/images", "cache/audio", "cache/videos",
                     "cache/screenshots", "cache/web", "cache/delegation", "cache/spillover",
                     "cache/pruned", "cache/generated", "images", "attachments", "composer-pastes"}


def valid_name(name):
    return isinstance(name, str) and len(name) <= 32 and NAME.fullmatch(name) is not None


def mount_paths():
    for record in Path("/proc/self/mountinfo").read_text().splitlines():
        encoded = record.partition(" - ")[0].split()[4]
        yield Path(re.sub(r"\\([0-7]{3})", lambda value: chr(int(value[1], 8)), encoded))


def verify_bind_sources(expected):
    sources = []
    for entry in expected.get("docker_volumes", []):
        source = Path(entry.split(":", 1)[0])
        if source.resolve(strict=True) != source or not source.is_dir():
            raise ValueError("An expected bind source is missing or symlinked. Choose a real folder under ~/hermes-work without links, extra mounts or unsupported path characters.")
        sources.append(source)
    if any(mount == source or source in mount.parents for mount in mount_paths() for source in sources):
        raise ValueError("An expected bind source contains an unqualified host mount. Choose a real folder under ~/hermes-work without links, extra mounts or unsupported path characters.")


def supported_image(image):
    return isinstance(image, str) and re.fullmatch(
        r"(?:ghcr\.io/|docker\.io/)?nousresearch/hermes-sandbox(?::[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}|@sha256:[a-f0-9]{64})",
        image
    ) is not None


def agent_directory(workspace, name, mode):
    if mode not in ("docker", "cloud", "host") or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", name):
        raise ValueError("A known provider and a safe agent name are required. Select a supported provider and a profile with a standard Hermes name.")
    return workspace / ("cloud-agents" if mode == "cloud" else "local-agents") / name


def provider_mode(config):
    locality = inference(config.get("model"))[1]
    return {"Local": "docker", "Cloud": "cloud"}.get(locality)


def require_provider(config, mode):
    expected = provider_mode(config)
    if expected is None or expected != mode:
        raise ValueError("The inference provider and configured workspace access do not match. Review agent access.")


def settings(name, mode, workspace, image=IMAGE):
    own = agent_directory(workspace, name, mode)
    if mode == "host":
        return {"backend": "local", "cwd": str(own)}
    if mode not in {"cloud", "docker"}:
        raise ValueError("Unknown agent execution mode. Review terminal settings and reapply the approved Docker workspace policy before running the agent.")
    if not supported_image(image):
        raise ValueError("The sandbox image is outside the reviewed Hermes image repositories. Select an approved Hermes sandbox image before applying access.")
    # A writable bind is an alias only for this profile's directory. Never
    # expose other files at the workspace root through the read-only views.
    groups = ["cloud-agents"] if mode == "cloud" else ["local-agents", "cloud-agents"]
    if ":" in str(own) or "\n" in str(own):
        raise ValueError("The workspace path cannot be represented as a Docker bind mount. Choose a real folder under ~/hermes-work without links, extra mounts or unsupported path characters.")
    volumes = [f"{own}:{WORK}:rw"]
    volumes.extend(f"{workspace / group}:{SHARED}/{group}:ro" for group in groups)
    return {
        "backend": "docker",
        "cwd": WORK,
        "docker_image": image,
        "docker_volumes": volumes,
        "container_persistent": False,
        "docker_mount_cwd_to_workspace": False,
        "docker_run_as_host_user": True,
        "docker_snap_compat": False,
        "docker_forward_env": [],
        "docker_env": {},
        "docker_extra_args": [],
        "docker_shared_container_key": "",
    }


def private_text(path, limit):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, encoding="utf-8", newline="") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > limit:
            raise ValueError("Unsupported owner, type or size for the profile file. Check that the configuration is a normal file owned by you, without links in its path.")
        return stream.read(limit + 1)


def load_config(path):
    if path.parent.resolve(strict=True) != path.parent:
        raise ValueError("Profile configuration uses a symlinked parent. Check that the configuration is a normal file owned by you, without links in its path.")
    contents = private_text(path, 262144)
    try:
        config = json.loads(contents)
    except json.JSONDecodeError:
        if not safe_load:
            raise ValueError("A supported YAML parser is unavailable for this file. Run sudo apt install python3-yaml in Ubuntu and restart HCM.") from None
        try:
            config = safe_load(contents)
        except (YAMLError, RecursionError) as error:
            raise ValueError("Profile configuration could not be parsed. Back up the file and correct indentation and duplicate keys. Use named YAML settings, not a list.") from error
    if not isinstance(config, dict):
        raise ValueError("Profile configuration must contain a top-level mapping. Back up the file and correct indentation and duplicate keys. Use named YAML settings, not a list.")
    return config


def check_declared(config, env_text, expected):
    terminal = config.get("terminal")
    if not isinstance(terminal, dict):
        raise ValueError("Terminal settings are missing. Review terminal settings and reapply the approved Docker workspace policy before running the agent.")
    for key, value in expected.items():
        if type(terminal.get(key)) is not type(value) or terminal[key] != value:
            raise ValueError(f"Terminal setting {key} differs from the recorded policy. Review terminal settings and reapply the approved Docker workspace policy before running the agent.")
    if re.search(r"(?m)^\s*(?:export\s+)?(?:TERMINAL_[A-Za-z0-9_]+|DOCKER_(?:HOST|CONTEXT))\s*=", env_text):
        raise ValueError("Profile environment contains a terminal or Docker override. Review profile and shell settings for conflicting overrides and restart HCM after correcting them.")
    if terminal.get("credential_files"):
        raise ValueError("The profile requests extra credential file mounts. Review and remove unapproved credential mounts before enabling the sandbox.")
    if any(key in terminal for key in ("docker_network", "docker_persist_across_processes")):
        # These settings may narrow execution, but require a separate recorded policy.
        if terminal.get("docker_network", True) is not True or terminal.get("docker_persist_across_processes", True) is not True:
            raise ValueError("The Docker networking or reuse setting differs from the recorded policy. Review terminal settings and reapply the approved Docker workspace policy before running the agent.")


def verify_global_policy(home):
    if Path("/etc/hermes").exists() or os.environ.get("HERMES_MANAGED_DIR"):
        raise ValueError("A centrally managed Hermes configuration needs separate qualification. Ask your administrator to check system-wide overrides before applying profile access.")
    if any(key.startswith("TERMINAL_") or key in {"DOCKER_HOST", "DOCKER_CONTEXT"} for key in os.environ):
        raise ValueError("The current process has a terminal or Docker override. Review profile and shell settings for conflicting overrides and restart HCM after correcting them.")
    try:
        root_env = private_text(home / ".hermes/.env", 262144)
    except FileNotFoundError:
        return
    if re.search(r"(?m)^\s*(?:export\s+)?(?:TERMINAL_[A-Za-z0-9_]+|DOCKER_(?:HOST|CONTEXT))\s*=", root_env):
        raise ValueError("The default Hermes environment contains a terminal or Docker override. Review profile and shell settings for conflicting overrides and restart HCM after correcting them.")


def inspect_runtime(record, expected, name, uid, gid, expected_image=None, profile=None):
    config = record.get("Config") or {}
    host = record.get("HostConfig") or {}
    labels = config.get("Labels") or {}
    if labels.get("hermes-agent") != "1" or labels.get("hermes-profile") != name:
        raise ValueError("The container does not have the profile's Hermes identity. Stop the container. Review the image, folder access and isolation settings before recreating the approved sandbox.")
    if config.get("User") != f"{uid}:{gid}" or uid == 0:
        raise ValueError("The Docker container does not use the expected non-root identity. Stop the container. Review the image, folder access and isolation settings before recreating the approved sandbox.")
    if config.get("Image") != expected["docker_image"]:
        raise ValueError("The Docker container uses another image. Stop the container. Review the image, folder access and isolation settings before recreating the approved sandbox.")
    if expected_image is not None and record.get("Image") != expected_image:
        raise ValueError("The running Docker image differs from the verified image. Stop the container. Review the image, folder access and isolation settings before recreating the approved sandbox.")
    if host.get("Privileged") or host.get("Devices") or host.get("DeviceRequests") or host.get("VolumesFrom"):
        raise ValueError("The Docker container has privileged or additional host access. Stop the container. Review the image, folder access and isolation settings before recreating the approved sandbox.")
    capabilities = {item.removeprefix("CAP_") for item in host.get("CapAdd") or []}
    if (set(host.get("CapDrop") or []) != {"ALL"}
            or capabilities != CAPABILITIES
            or set(host.get("SecurityOpt") or []) not in ({"no-new-privileges"}, {"no-new-privileges:true"})):
        raise ValueError("The Docker security options or capabilities differ from policy. Stop the container. Review the image, folder access and isolation settings before recreating the approved sandbox.")
    if (host.get("NetworkMode") not in {"bridge", "default"}
            or any(host.get(key) for key in ("PortBindings", "PublishAllPorts", "Links", "ExtraHosts"))
            or any(host.get(key) == "host" for key in ("IpcMode", "PidMode", "UTSMode", "UsernsMode"))):
        raise ValueError("The Docker container has unexpected namespace or network exposure. Stop the container. Review the image, folder access and isolation settings before recreating the approved sandbox.")
    intended = set()
    for entry in expected["docker_volumes"]:
        source, target, mode = entry.split(":")
        intended.add((source, target, mode == "rw"))
    mounts = set()
    optional = set()
    if profile is not None:
        for item in PROFILE_READ_ONLY:
            source = profile / item
            if source.is_dir() and source.resolve() == source:
                optional.add((str(source), f"/root/.hermes/{item}", False))
    mounted_paths = None
    for mount in record.get("Mounts") or []:
        kind = mount.get("Type")
        if kind == "tmpfs" and mount.get("Destination") in TEMPORARY_MOUNTS:
            continue
        if kind != "bind" or mount.get("Propagation") not in ("rprivate", "private"):
            raise ValueError("The Docker container has an unapproved mount. Stop the container. Review the image, folder access and isolation settings before recreating the approved sandbox.")
        identity = (mount.get("Source"), mount.get("Destination"), mount.get("RW"))
        if identity in optional:
            if mounted_paths is None:
                mounted_paths = list(mount_paths())
            source = Path(identity[0])
            if any(path == source or source in path.parents for path in mounted_paths):
                raise ValueError("A profile-private readonly directory crosses another host mount. Stop the container. Review the image, folder access and isolation settings before recreating the approved sandbox.")
        else:
            mounts.add(identity)
    if mounts != intended:
        raise ValueError("The Docker bind mounts do not match the recorded sources, destinations and modes. Stop the container. Review the image, folder access and isolation settings before recreating the approved sandbox.")


def check_profile(home, profile, name, mode, workspace, docker=ENGINE, expected_image=None, image=IMAGE):
    if not valid_name(name) or home not in workspace.parents or workspace.resolve() != workspace:
        raise ValueError("The recorded agent identity or workspace is invalid. Review the agent’s original identity and folder assignment before applying access.")
    verify_global_policy(home)
    expected = settings(name, mode, workspace, image=image)
    configured = load_config(profile / "config.yaml")
    try:
        environment = private_text(profile / ".env", 262144)
    except FileNotFoundError:
        environment = ""
    check_declared(configured, environment, expected)
    if mode == "host":
        return "FAIL", "Host execution cannot enforce workspace access. Apply the agent's Docker policy."
    if workspace != home / "hermes-work":
        raise ValueError("The profile still uses a nonstandard workspace. Review agent access.")
    require_provider(configured, mode)
    verify_bind_sources(expected)
    identifiers = query([*docker, "ps", "--no-trunc", "--filter", "label=hermes-agent=1",
                         "--filter", f"label=hermes-profile={name}", "--format", "{{.ID}}"])
    if identifiers is None:
        return "NOT RUN", "The local Docker engine is unavailable. Check systemctl status docker in Ubuntu. If installed but stopped, run sudo systemctl start docker, then rescan."
    containers = identifiers.splitlines()
    if not containers:
        return "NOT RUN", "Configuration matches. No running container has the profile label. Check the profile container status and repeat the confinement check while it is running."
    if len(containers) != 1 or not re.fullmatch(r"[a-f0-9]{64}", containers[0]):
        raise ValueError("A running container could not be identified unambiguously. Review container identities in profile maintenance before changing access.")
    container = containers[0]
    raw = query([*docker, "container", "inspect", "--format", "{{json .}}", container])
    if not raw:
        return "NOT RUN", "The labeled container stopped or could not be inspected. Check the profile container status and repeat the confinement check while it is running."
    inspected = json.loads(raw)
    inspect_runtime(inspected, expected, name, os.getuid(), os.getgid(), expected_image, profile)
    effective = query([*docker, "exec", container, "/usr/bin/id", "-u"])
    if effective is None:
        return "NOT RUN", "The verified container could not report its effective user. Check the profile container status and repeat the confinement check while it is running."
    if effective != str(os.getuid()):
        raise ValueError("The effective container user differs from the recorded policy. Stop the container. Review the image, folder access and isolation settings before recreating the approved sandbox.")
    process_status = query([*docker, "exec", container, "/usr/bin/cat", "/proc/self/status"])
    if process_status is None:
        return "NOT RUN", "The verified container could not report its effective capabilities. Check the profile container status and repeat the confinement check while it is running."
    caps = {name: int(value, 16) for name, value in re.findall(
        r"(?m)^(CapEff|CapBnd):\s*([a-fA-F0-9]+)$", process_status)}
    if caps.get("CapEff") != 0 or caps.get("CapBnd") != BOUNDING_CAPABILITIES:
        raise ValueError("Effective or bounding container capabilities differ from the recorded policy. Stop the container. Review the image, folder access and isolation settings before recreating the approved sandbox.")
    return "PASS", "Configured and running Docker confinement match the recorded profile policy."


def inventory(home, state):
    findings = []
    default = home / ".hermes"
    profiles = [default] if (default / "config.yaml").is_file() else []
    profiles.extend(sorted((default / "profiles").glob("*"))[:128])
    for profile in profiles:
        name = "default" if profile == default else profile.name
        if not valid_name(name) or not profile.is_dir():
            continue
        try:
            record = json.loads(private_text(state / f"agent-{name}.json", 32768))
            if record.get("status") not in {"verified", "login pending"}:
                findings.append({"name": name, "result": "WARN", "detail": "Provisioning is incomplete. Review unfinished setup in Agents before using this profile."})
                continue
            result, detail = check_profile(home, profile, name, record["mode"], Path(record["workspace"]),
                                           expected_image=record.get("imageId"), image=record.get("image", IMAGE))
        except FileNotFoundError:
            if (state / f"agent-{name}.json").exists():
                result, detail = "FAIL", "A managed profile file is missing. Check the original profile folder and restore the file from a verified backup."
            else:
                result, detail = "NOT RUN", "No confinement policy was recorded by the app. Review the profile’s Docker workspace policy before relying on isolation."
        except (OSError, KeyError, ValueError, TypeError, AttributeError) as error:
            result = "FAIL"
            detail = str(error) if type(error) is ValueError else "Recorded policy or profile files could not be inspected. Check access to the original profile directory and rescan."
        findings.append({"name": name, "result": result, "detail": detail})
    return findings
