"""Manage one loopback model source and its user services."""
import argparse
from copy import deepcopy
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

from hcm import versions
from hcm.agent_tooling import write_file
from hcm.agents import publish, vendor_environment, vendor_python
from hcm.confinement import load_config, private_text
from hcm.discovery import NoRedirect, query, safe_load
from hcm.managed_inference import GENERATION, generation_settings
from hcm.vendor_model import VendorModel
from hcm.privilege import progress, write_record
from hcm.services import USER_SYSTEMCTL, trusted_hermes
from hcm.vendor import run_bounded, tool_path
from hcm.workspace import private_directory

SERVICE = "hermes-config-manager-llmster.service"
WATCHDOG = "hermes-config-manager-llmster-watchdog.service"
TIMER = "hermes-config-manager-llmster-watchdog.timer"
LINUX = {"native", "wsl"}
WINDOWS = {"windows-lmstudio", "windows-llmster"}
INSTALLER_URL = "https://lmstudio.ai/install.sh"
MODEL_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}")
NATIVE_MODEL_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,159}")
CONTEXT_LIMIT = 262144
LOCAL_URL = "http://127.0.0.1:1234/v1"
TUNED_PROVIDER = "hcm-llmster"
INSTALLER_COMMAND = ["/usr/bin/setpriv", "--no-new-privs", "/bin/bash", "<downloaded official installer>"]


class ModelAuthenticationRequired(ValueError):
    """A protected API answered the anonymous health check."""


def request(path, body=None, timeout=3):
    payload = json.dumps(body).encode() if body is not None else None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(urllib.request.Request(
            "http://127.0.0.1:1234" + path, data=payload,
            headers={"Content-Type": "application/json"}), timeout=timeout) as response:
            return json.loads(response.read(262145))
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise ModelAuthenticationRequired("The model API requires authentication. Review Local access in Agents to verify the loaded model.") from None
        raise ValueError(f"Model endpoint returned HTTP {error.code}. Check the local API server, token and loaded model, then repeat the connection test.") from None
    except (OSError, urllib.error.URLError):
        raise ValueError("Model endpoint is unreachable. Start the selected model server, load a model and verify its private API on port 1234.") from None
    except (ValueError, TypeError):
        raise ValueError("Model endpoint returned invalid JSON. Verify that the intended model API owns port 1234, then refresh the model list.") from None


def observed_models():
    result = request("/v1/models")
    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
        raise ValueError("Model listing could not be verified. Verify that the intended model API owns port 1234, then refresh the model list.")
    return [row["id"] for row in result["data"] if isinstance(row, dict)
            and isinstance(row.get("id"), str) and re.fullmatch(r"[A-Za-z0-9._:/@-]{1,200}", row["id"])]


def native_model_list(*, strict=False):
    try:
        result = request("/api/v1/models")
    except ValueError:
        if strict:
            raise
        return []
    models = result.get("models") if isinstance(result, dict) else None
    if strict and not isinstance(models, list):
        raise ValueError("Invalid model listing. Verify that the intended model API owns port 1234, then refresh the model list.")
    return models if isinstance(models, list) else []


def listener_identity(home, proc=Path("/proc")):
    listing = query(["/usr/bin/ss", "-H", "-ltnp", "sport = :1234"])
    lines = (listing or "").splitlines()
    if len(lines) != 1 or lines[0].split()[3:4] != ["127.0.0.1:1234"]:
        return None
    pids = re.findall(r"pid=(\d+),", lines[0])
    if len(pids) != 1:
        return None
    process = proc / pids[0]
    try:
        exe = (process / "exe").resolve(strict=True)
        root = home / ".lmstudio"
        if exe != root / "bin/llmster" and not (exe.is_relative_to(root / "llmster") and exe.name == "llmster"):
            return None
        if process.stat().st_uid != os.getuid() or exe.stat().st_uid != os.getuid() or not exe.is_file():
            return None
        return pids[0], exe, (process / "stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, ValueError, IndexError, RuntimeError):
        return None


def tokens(value):
    return value if type(value) is int and 0 < value <= 2**31 - 1 else None


def model_details(row):
    instances = row.get("loaded_instances")
    count = len(instances) if isinstance(instances, list) else None
    config = instances[0].get("config") if count == 1 and isinstance(instances[0], dict) else None
    config = config if isinstance(config, dict) else {}
    quant = row.get("quantization")
    quant = quant.get("name") if isinstance(quant, dict) else None
    kv = config.get("offload_kv_cache_to_gpu")
    # The usual v1 listing reports only KV placement. Never infer layer offload from it.
    gpu = config.get("gpu_offload")
    if type(gpu) in (float, int) and 0 <= gpu <= 1:
        gpu = "0%" if gpu == 0 else "100%" if gpu == 1 else f"{gpu * 100:g}% (partial)"
    elif gpu not in ("off", "max"):
        gpu = None
    return {"key": row["key"], "instances": count, "maximum": tokens(row.get("max_context_length")),
            "loaded": tokens(config.get("context_length")), "gpu": gpu, "kv": kv if type(kv) is bool else None,
            "parallel": tokens(config.get("parallel")),
            "flash": config.get("flash_attention") if type(config.get("flash_attention")) is bool else None,
            "format": row.get("format") if row.get("format") in ("gguf", "mlx") else None,
            "quant": quant if isinstance(quant, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,48}", quant) else None}


def parallel_supported(home):
    try:
        help_text = query([cli(home), "load", "--help"])
    except ValueError:
        return False
    # Probe one known flag, never generate a schema from help text.
    return bool(re.search(r"(?m)^\s+--parallel\s", help_text or ""))


def check_hermes_route(home, entry):
    """Resolve a proposed route without writing it or sending an inference request."""
    checkout, interpreter = vendor_python(home)
    probe = """
import json, sys
from hermes_cli.runtime_provider import frozen_runtime_config, resolve_runtime_provider
config, expected = json.loads(sys.argv[1])
with frozen_runtime_config(config):
    route = resolve_runtime_provider(requested=config['model']['provider'], target_model=config['model']['default'])
ok = (route.get('base_url') == config['model']['base_url'] and route.get('api_mode') == 'chat_completions'
      and route.get('request_overrides', {}).get('extra_body') == expected)
sys.exit(0 if ok else 1)
"""
    payload = {"model": profile_model_settings(entry), "providers": {TUNED_PROVIDER: tuned_provider(entry)}}
    status, _ = run_bounded(["/usr/bin/setpriv", "--no-new-privs", str(interpreter), "-c", probe,
                             json.dumps([payload, entry["generation"]])], home=checkout,
                            env=vendor_environment(home, home / ".hermes"), timeout=15)
    if status:
        raise ValueError("The installed Hermes runtime could not verify the local generation overrides. Use default generation settings or check for a compatible Hermes update.")


def generation_supported(home):
    entry = {"model": "hcm-check", "context": 2048, "generation": {"temperature": 0.5}}
    try:
        check_hermes_route(home, entry)
    except (ValueError, OSError, subprocess.SubprocessError):
        return False
    return True


def cli_inventory(binary, *args):
    raw = query([binary, *args, "--json"])
    rows = json.loads(raw or "null")
    if not isinstance(rows, list):
        raise ValueError("The llmster CLI did not return a model list.")
    return [row for row in rows if isinstance(row, dict) and row.get("deviceIdentifier") is None]


def private_cli_models(home):
    binary = cli(home)
    downloaded = cli_inventory(binary, "ls", "--llm")
    try:
        loaded = cli_inventory(binary, "ps")
    except (ValueError, RecursionError):
        loaded = None
    return [{
        "key": row.get("modelKey"), "type": row.get("type"), "format": row.get("format"),
        "quantization": row.get("quantization"), "max_context_length": row.get("maxContextLength"),
        "loaded_instances": None if loaded is None else [
            {"config": {"context_length": instance.get("contextLength"), "parallel": instance.get("parallel")}}
            for instance in loaded if instance.get("modelKey") == row.get("modelKey")
        ],
    } for row in downloaded]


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


def rescan_engines(home):
    """Discovery evidence is separate from the protected model binding."""
    from hcm.managed_inference import listener_process
    from hcm.model_channel import VerifiedLoopback

    engines = []
    for port, names in ((1234, {"llmster": "llmster", "lm-studio": "lmstudio"}),
                        (11434, {"ollama": "ollama"}), (8080, {"llama-server": "llama.cpp"})):
        row = {"engine": next(iter(names.values())) if len(names) == 1 else "lmstudio",
               "platform": "linux", "serving": "unknown", "version": None, "models": None,
               "detectionOnly": port != 1234}
        engines.append(row)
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
            if executable.name == "llmster" and executable != home / ".lmstudio/bin/llmster" and not (
                    executable.is_relative_to(home / ".lmstudio/llmster")):
                continue
            route = VerifiedLoopback(pid, executable, port, exclusive=True)
            try:
                version = None
                if port == 11434:
                    version = engine_listing(route, "/api/version").get("version")
                    path, collection, field = "/api/tags", "models", "name"
                elif port == 8080:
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
                            and ".." not in entry[field] and (port != 1234 or entry.get("type") == "llm")}
                    row.update(serving="responding", models=sorted(keys)[:256], truncated=len(keys) > 256)
            finally:
                route.close()
        except (OSError, ValueError, IndexError, RuntimeError, http.client.HTTPException):
            continue
    return engines


def detect(home):
    controls = {"parallel": parallel_supported(home), "generation": generation_supported(home)}
    owner = listener_identity(home)
    if not owner:
        return {"models": [], "controls": controls, "message": "No verified local llmster listener. Enter a model key manually."}
    try:
        try:
            rows = native_model_list(strict=True)
        except ModelAuthenticationRequired:
            rows = private_cli_models(home)
    except (ValueError, RecursionError):
        return {"models": [], "controls": controls, "message": "Model list unavailable. Enter a model key manually."}
    if listener_identity(home) != owner:
        return {"models": [], "controls": controls, "message": "The listener changed. Refresh to detect models again."}
    found = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("type") != "llm":
            continue
        key = row.get("key")
        if isinstance(key, str) and NATIVE_MODEL_KEY.fullmatch(key):
            found[key] = model_details(row) if key not in found else None
    available = [item for item in found.values() if item]
    try:
        profile = load_config(home / ".hermes/config.yaml").get("model")
        if (isinstance(profile, dict) and profile.get("provider") in ("lmstudio", f"custom:{TUNED_PROVIDER}") and
                profile.get("base_url") == LOCAL_URL):
            for item in available:
                if item["key"] == profile.get("default"):
                    item["profileContext"] = tokens(profile.get("context_length"))
    except (OSError, ValueError, RuntimeError):
        pass
    return {"models": available, "controls": controls, "message": "" if available else "No supported language models found. Load a language model in LM Studio or llmster, then refresh Models."}


def maximum_context(name):
    matches = [tokens(model.get("max_context_length")) for model in native_model_list()
               if isinstance(model, dict) and model.get("type") == "llm" and model.get("key") == name]
    return matches[0] if len(matches) == 1 else None


def verified_maximum(home, name):
    owner = listener_identity(home)
    if owner is None:
        return None
    limit = maximum_context(name)
    if limit is None:
        try:
            matches = [tokens(row["max_context_length"]) for row in private_cli_models(home)
                       if row["type"] == "llm" and row["key"] == name]
            limit = matches[0] if len(matches) == 1 else None
        except (ValueError, RecursionError):
            pass
    return limit if listener_identity(home) == owner else None


def loaded_context(name):
    try:
        for model in native_model_list():
            for item in model.get("loaded_instances", []):
                if item.get("id") == name or model.get("key") == name:
                    value = item.get("config", {}).get("context_length")
                    if type(value) is int and value > 0:
                        return value
    except (KeyError, TypeError, AttributeError, ValueError):
        pass
    return None


def verify(entry):
    if entry["model"] not in observed_models():
        raise ValueError("The selected model was not listed by the loopback endpoint. Load the selected model or choose one from the refreshed list.")
    result = request("/v1/chat/completions", {
        "model": entry["model"],
        "messages": [{"role": "user", "content": "Reply with exactly OK"}],
    }, timeout=50)
    try:
        reply = result["choices"][0]["message"]["content"]
    except (TypeError, KeyError, IndexError):
        raise ValueError("The generation response was incomplete. Check that loading finished and memory is available, then rerun the test.") from None
    if not isinstance(reply, str) or not reply.strip():
        raise ValueError("The model returned an empty reply. Check the selected model and generation settings, then rerun the test.")
    seen = loaded_context(entry["model"])
    if seen is not None and seen != entry["context"]:
        raise ValueError(f"The model replied. Loaded context is {seen}, expected {entry['context']}. Reload with the requested context or adjust the saved settings to match.")
    return f"The model replied. Loaded context: {seen if seen is not None else 'unknown'}."


def without_output_cap(entry):
    generation = entry.get("generation")
    if isinstance(generation, dict) and "max_tokens" in generation:
        entry = dict(entry)
        overrides = entry.pop("generation")
        remaining = {key: value for key, value in overrides.items() if key != "max_tokens"}
        if remaining:
            entry["generation"] = remaining
    return entry


def source_record(state):
    try:
        record = without_output_cap(json.loads(private_text(state / "model-source.json", 262144)))
    except FileNotFoundError:
        return {"source": "unconfigured"}
    if record.get("source") == "cloud":
        record["source"] = "unconfigured"
    if "presets" in record:
        record["presets"] = {name: without_output_cap(entry) for name, entry in record["presets"].items()}
    return record


def current(state):
    return {key: value for key, value in source_record(state).items() if key != "presets"}


def next_source(record, entry):
    presets = dict(record.get("presets", {}))
    if entry["source"] == "native":
        presets[entry["model"]] = entry
    if record["source"] == "native" and record["model"] not in presets:
        presets[record["model"]] = {key: value for key, value in record.items() if key != "presets"}
    if len(presets) > 256:
        raise ValueError("HCM can save at most 256 native model presets. Update an existing preset or remove unused ones first.")
    return {**entry, **({"presets": presets} if presets else {})}


def public_inventory_status(native, exposed):
    """Describe the listener itself, even when lms ps sees a different daemon."""
    if not isinstance(native, list) or not isinstance(exposed, list):
        return {}
    result = {"authentication": "disabled"}
    if not all(isinstance(row, dict) and isinstance(row.get("loaded_instances"), list) for row in native):
        return result
    loaded = [instance for row in native for instance in row["loaded_instances"]]
    if len(loaded) != 1:
        return {**result, "loadedCount": len(loaded)}
    try:
        model, instance = VendorModel.loaded_instance(native, exposed, linux_llmster=True)
    except (ValueError, RecursionError):
        return result  # Both APIs answered but did not attest a usable language model.
    if NATIVE_MODEL_KEY.fullmatch(model) and ".." not in model:
        result.update(model=model, context=tokens(loaded[0]["config"].get("context_length")),
                      instanceHash=hashlib.sha256(instance.encode()).hexdigest())
    return result


def listener_status(home, state):
    """Read-only hints for source review. Only protected approval authorizes inference."""
    unknown = {"state": "unknown"}
    try:
        addresses = binding()
        if not addresses:
            return {"state": "stopped"}
        if addresses != ["127.0.0.1:1234"]:
            return {"state": "conflict"}
        identity = listener_identity(home)
        if not identity:
            return unknown
        result = {"state": "independent", "authentication": "unknown"}
        try:
            marker = json.loads(private_text(state / "model-daemon.json", 8192))
            if marker == {"pid": int(identity[0]), "startTime": identity[2]} and daemon_identity(cli(home)) == marker:
                result["state"] = "managed"
        except (OSError, ValueError, RecursionError):
            pass
        # Never infer anonymous access from a single endpoint.
        inventories = {}
        challenges = 0
        for path in ("/v1/models", "/api/v1/models"):
            try:
                inventories[path] = request(path)
            except ModelAuthenticationRequired:
                challenges += 1
            except (ValueError, RecursionError):
                continue
        if challenges == 2:
            result["authentication"] = "required"
            # Both APIs are locked. CLI details are hints for the private token review only.
            try:
                rows = cli_inventory(cli(home), "ps")
                if len(rows) != 1:
                    result["loadedCount"] = len(rows)
                else:
                    row = rows[0]
                    model = row.get("identifier")
                    if (row.get("type") == "llm" and isinstance(model, str)
                            and NATIVE_MODEL_KEY.fullmatch(model) and ".." not in model):
                        result.update(model=model, context=tokens(row.get("contextLength")))
            except (OSError, ValueError, RecursionError):
                pass
        elif len(inventories) == 2 and all(isinstance(item, dict) for item in inventories.values()):
            native = inventories["/api/v1/models"].get("models")
            exposed = inventories["/v1/models"].get("data")
            result.update(public_inventory_status(native, exposed))
            if result.get("loadedCount") == 0:
                result["listenerHash"] = hashlib.sha256(str(identity).encode()).hexdigest()
        return result if listener_identity(home) == identity else unknown
    except (OSError, ValueError):
        return unknown


def check_start_port(home):
    if not binding():
        return
    if listener_identity(home):
        raise ValueError("llmster is already running. Choose Review source in Agents to use it without restarting.")
    raise ValueError("Cannot verify the listener on port 1234. Check ss -ltnp 'sport = :1234' and review the source before starting.")


def status(state, home=None):
    record = source_record(state)
    entry = {key: value for key, value in record.items() if key != "presets"}
    message = "Not configured."
    result = {"settings": entry, "presets": record.get("presets", {})}
    if home is not None:
        result["listener"] = listener_status(home, state)
        if (result["listener"].get("loadedCount") == 0 and entry["source"] in LINUX
                and all(key in entry for key in ("model", "context", "gpu"))):
            result["loadCommand"] = shlex.join(load_command("lms", entry))
    if entry["source"] in WINDOWS:
        message = "Use the paired Windows helper to verify this model through Local Hermes."
    elif entry["source"] in LINUX:
        message = "Saved settings are separate from the running model."
    elif result.get("listener", {}).get("state") in {"managed", "independent"}:
        message = "A running server can be approved without saving a preset."
    return {**result, "message": message}


def binding():
    listing = query(["/usr/bin/ss", "-H", "-ltn", "sport = :1234"])
    if listing is None:
        raise ValueError("Unable to inspect port 1234. Run ss -ltnp 'sport = :1234' in Ubuntu. Identify the listener before stopping a conflicting server through its own controls.")
    return [line.split()[3] for line in listing.splitlines() if len(line.split()) >= 4]


def cli(home):
    path = home / ".lmstudio/bin/lms"
    if not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError("Install the official llmster runtime before starting the Linux source.")
    return str(path)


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


def profile_model_settings(entry):
    provider = f"custom:{TUNED_PROVIDER}" if entry.get("generation") else "lmstudio"
    return {"provider": provider, "default": entry["model"],
            "base_url": LOCAL_URL, "context_length": entry["context"],
            **({"api_mode": "chat_completions"} if entry.get("generation") else {}),
            "lmstudio_load_mode": "explicit"}


def tuned_provider(entry):
    return {"base_url": LOCAL_URL, "api_mode": "chat_completions", "model": entry["model"],
            "extra_body": entry["generation"]}


def is_tuned_provider(value):
    return (isinstance(value, dict) and set(value) == {"base_url", "api_mode", "model", "extra_body"}
            and value["base_url"] == LOCAL_URL and value["api_mode"] == "chat_completions"
            and isinstance(value["extra_body"], dict)
            and value["extra_body"].keys() <= (GENERATION.keys() | {"max_tokens"}))


def legacy_output_cap(providers):
    existing = providers.get(TUNED_PROVIDER) if isinstance(providers, dict) else None
    return is_tuned_provider(existing) and "max_tokens" in existing["extra_body"]


def edit_profile_model(raw, original, entry):
    entry = without_output_cap(entry)
    generation_settings(entry.get("generation", {}))
    proposed = edit_mapping(raw, original, "model", profile_model_settings(entry))
    providers = original.get("providers", {})
    if not entry.get("generation"):
        if legacy_output_cap(providers):
            existing = providers[TUNED_PROVIDER]
            cleaned = {**existing, "extra_body": {key: value for key, value in existing["extra_body"].items()
                                                  if key != "max_tokens"}}
            return edit_mapping(proposed, safe_load(proposed), "providers", {TUNED_PROVIDER: cleaned})
        return proposed
    if original.get("model", {}).get("openai_runtime"):
        raise ValueError("Remove the Hermes model openai_runtime override before applying local generation settings.")
    legacy = original.get("custom_providers") or []
    if not isinstance(providers, dict) or not isinstance(legacy, list):
        raise ValueError("The existing Hermes provider configuration is not supported. Back up the configuration and review existing provider names and credentials before migrating the local route.")
    if any(isinstance(item, dict) and any(str(item.get(key, "")).strip().lower().replace(" ", "-") == TUNED_PROVIDER
                                           for key in ("name", "provider_key")) for item in legacy):
        raise ValueError("A legacy Hermes provider conflicts with HCM's local tuning route. Back up the configuration and review existing provider names and credentials before migrating the local route.")
    if any(isinstance(key, str) and key != TUNED_PROVIDER and key.strip().lower().replace(" ", "-") == TUNED_PROVIDER
           for key in providers):
        raise ValueError("An existing Hermes provider conflicts with HCM's local tuning route. Back up the configuration and review existing provider names and credentials before migrating the local route.")
    existing = providers.get(TUNED_PROVIDER)
    if TUNED_PROVIDER in providers and not is_tuned_provider(existing):
        raise ValueError("The existing Hermes provider hcm-llmster is not an HCM tuning route. Back up the configuration and review existing provider names and credentials before migrating the local route.")
    return edit_mapping(proposed, safe_load(proposed), "providers", {TUNED_PROVIDER: tuned_provider(entry)})


def edit_mapping(raw, original, section_key, change):
    if not safe_load:
        raise ValueError("A preserving YAML parser is unavailable. Run sudo apt install python3-yaml in Ubuntu and restart HCM.")
    expected = deepcopy(original)
    if not isinstance(expected.setdefault(section_key, {}), dict):
        raise ValueError(f"The existing {section_key} field does not use a supported mapping. Back up the file and simplify the affected YAML section into a standard mapping before retrying.")
    expected[section_key].update(change)
    marker = list(re.finditer(rf"(?m)^{section_key}:[ \t]*(?:#[^\r\n]*)?\r?$", raw))
    newline = "\r\n" if "\r\n" in raw else "\n"
    if section_key not in original:
        section = ""
        head = raw + ("" if raw.endswith(newline) else newline) + section_key + ":" + newline
        tail = ""
    elif original[section_key] == {} and len(marker) != 1:
        empty = re.compile(rf"(?m)^{section_key}:[ \t]*\{{\}}([ \t]*(?:#[^\r\n]*)?)(\r?)$")
        raw, count = empty.subn(lambda match: section_key + ":" + match[1] + match[2], raw)
        if count == 1:
            return edit_mapping(raw, original, section_key, change)
        raise ValueError(f"The {section_key} section cannot be updated without changing unrelated text. Back up the file and simplify the affected YAML section into a standard mapping before retrying.")
    elif len(marker) == 1:
        start = min(len(raw), marker[0].end() + 1)
        following = re.search(r"(?m)^[^\s#][^\r\n]*:", raw[start:])
        finish = start + following.start() if following else len(raw)
        section = raw[start:finish]
        head, tail = raw[:start], raw[finish:]
    else:
        raise ValueError(f"The {section_key} section cannot be updated without changing unrelated text. Back up the file and simplify the affected YAML section into a standard mapping before retrying.")
    for key, value in change.items():
        replacement = "  " + key + ": " + json.dumps(value)
        if key in original.get(section_key, {}):
            pattern = re.compile(rf"(?m)^  {re.escape(key)}:[ \t]*(?:\"(?:\\.|[^\"\\])*\"|'[^']*'|[^#\r\n]*?)([ \t]*(?:#[^\r\n]*)?)(\r?)$")
            section, count = pattern.subn(lambda match: replacement + match[1] + match[2], section)
            if count != 1:
                raise ValueError(f"The existing {key} setting cannot be preserved safely. Back up the file and simplify the affected YAML section into a standard mapping before retrying.")
        else:
            section = replacement + newline + section
    proposed = head + section + tail
    if safe_load(proposed) != expected:
        raise ValueError("The proposed edit would change unrelated Hermes settings. Back up the file and simplify the affected YAML section into a standard mapping before retrying.")
    return proposed


def load_command(binary, entry):
    options = ["--parallel", str(entry["parallel"])] if "parallel" in entry else []
    return [binary, "load", entry["model"], "--identifier", entry["model"], "--context-length",
            str(entry["context"]), "--gpu", str(entry["gpu"]), *options, "--yes"]


def saved_load_plan(home, state, platform, entry):
    source = "wsl" if "WSL2" in platform else "native"
    model, context, gpu = (entry.get(key) for key in ("model", "context", "gpu"))
    parallel = entry.get("parallel", 1)
    if (entry.get("source") != source or not isinstance(model, str) or ".." in model
            or not (NATIVE_MODEL_KEY if source == "native" else MODEL_KEY).fullmatch(model)
            or type(context) is not int or not 1 <= context <= CONTEXT_LIMIT
            or not (gpu in ("off", "max") or source == "native" and type(gpu) in (int, float) and 0 <= gpu <= 1)
            or type(parallel) is not int or not 1 <= parallel <= 8):
        raise ValueError("Review the saved Linux model, context and GPU settings before loading.")
    binary = cli(home)
    info = Path(binary).stat()
    identity = listener_identity(home)
    if not identity or daemon_identity(binary) != {"pid": int(identity[0]), "startTime": identity[2]}:
        raise ValueError("lms and port 1234 do not identify the same llmster. Check the source under this login.")
    status = listener_status(home, state)
    if (status.get("authentication") != "disabled" or status.get("loadedCount") != 0
            or listener_identity(home) != identity):
        raise ValueError("Cannot verify an empty local-only llmster. Check the running model before loading.")
    return {"action": "load-saved", "entry": entry, "listenerHash": status["listenerHash"],
            "cliIdentity": f"{info.st_dev}:{info.st_ino}:{info.st_ctime_ns}"}


def load_saved(home, state, platform, plan, record):
    entry = plan["entry"]
    identity = listener_identity(home)
    if not identity or saved_load_plan(home, state, platform, current(state)) != plan or listener_identity(home) != identity:
        raise ValueError("The server or preset changed. Review the source again before loading.")
    progress(record, f"Loading {entry['model']} into the running llmster…")
    try:
        process = subprocess.run(load_command(cli(home), entry), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=900)
    except subprocess.TimeoutExpired:
        raise ValueError("Loading timed out. Check whether llmster finished loading before retrying.") from None
    if process.returncode:
        raise ValueError(f"lms load exited with status {process.returncode}. Check that {entry['model']} is installed and review context and GPU settings.")
    progress(record, "Checking the loaded model and context…")
    deadline = time.monotonic() + 30
    while True:
        status = listener_status(home, state)
        if listener_identity(home) != identity or status.get("authentication") != "disabled":
            raise ValueError("The llmster connection changed during loading. Check the source again.")
        if status.get("loadedCount") != 0 or time.monotonic() >= deadline:
            break
        time.sleep(1)
    if (status.get("model") != entry["model"] or status.get("context") != entry["context"]
            or not status.get("instanceHash") or current(state) != entry):
        raise ValueError("Could not verify one loaded model matching the saved identifier and context. Review the source.")
    return status["instanceHash"]


def windows_distro():
    distro = os.environ.get("WSL_DISTRO_NAME", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", distro):
        raise ValueError("The WSL distro name could not be verified. Open the intended distribution from Windows and check wsl --list --verbose in PowerShell.")
    return distro


def verify_managed_units(home, state):
    for name, contents in unit_files(state).items():
        path = unit_path(home, name)
        if private_text(path, 16384) != contents:
            raise ValueError("The model units differ from HCM's managed definitions. Restore the managed definitions before proceeding.")
        raw = query([*USER_SYSTEMCTL, "show", "--property=LoadState,FragmentPath,DropInPaths,NeedDaemonReload", name])
        fields = dict(line.split("=", 1) for line in (raw or "").splitlines() if "=" in line)
        if fields != {"LoadState": "loaded", "FragmentPath": str(path), "DropInPaths": "", "NeedDaemonReload": "no"}:
            raise ValueError("A managed llmster unit has overrides, pending changes, or an unverified definition. Review the unit before proceeding.")


def upgrade_layout(home, state):
    root = home / ".lmstudio"
    if os.path.lexists(home / ".lmstudio-home-pointer"):
        raise ValueError("A custom LM Studio home is outside the managed upgrade path. Review the installation path and use the vendor updater for custom installations.")
    binary = Path(cli(home))
    runtime_root = root / "llmster"
    for path in (root, binary.parent, binary, runtime_root):
        info = path.lstat()
        if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("The llmster installation is not in an owner-controlled layout. Review the installation path and use the vendor updater for custom installations.")
    if current(state)["source"] != "native":
        raise ValueError("HCM can upgrade only its configured native llmster source. Review the installation path and use the vendor updater for custom installations.")
    verify_managed_units(home, state)
    for name in ("lmstudio.service", "lms-watchdog.timer"):
        active = query(["/usr/bin/systemctl", "show", "-p", "ActiveState", "--value", name], returncodes=(0, 1, 4))
        if active != "inactive":
            raise ValueError("An independent system service or watchdog is active or could not be checked. Identify competing services and stop them through their own controls before updating.")
    return str(binary)


def managed_runtime(home):
    root = home / ".lmstudio/llmster"
    if any(os.path.lexists(path) for path in (root / "llmster", root.parent / "bin/llmster", *root.glob("*/*/llmster"))):
        raise ValueError("A nonstandard llmster runtime makes the upgrade target ambiguous. Review the installation path and use the vendor updater for custom installations.")
    entries = []
    for directory in root.iterdir():
        binary = directory / "llmster"
        if not os.path.lexists(binary):
            continue
        for path in (directory, binary):
            info = path.lstat()
            expected_type = stat.S_ISDIR if path == directory else stat.S_ISREG
            if not expected_type(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError("A llmster runtime is not in a verified owner-controlled layout. Review the installation path and use the vendor updater for custom installations.")
        if not re.fullmatch(versions.BUILD, directory.name):
            raise ValueError("The installed llmster version cannot be verified. Test lms --version and review installed runtimes before choosing an update.")
        entries.append(directory.name)
    if not entries:
        raise ValueError("No versioned llmster runtime could be verified. Test lms --version and review installed runtimes before choosing an update.")
    newest = max(entries, key=lambda value: tuple(map(int, re.split(r"[.-]", value))))
    if any(versions.comparison("llm", value, newest) == "Comparison unavailable" for value in entries):
        raise ValueError("Installed llmster versions could not be ordered. Test lms --version and review installed runtimes before choosing an update.")
    return newest


def update_script():
    source = versions.llmster_installer()
    if not versions.llmster_release(source.decode("utf-8")):
        raise ValueError("The official llmster installer did not declare a supported version. Check the vendor release before retrying.")
    return source


def installer_plan(home, state, platform, action, source, target=None, script=None):
    allowed = {"wsl", "windows-llmster"} if "WSL2" in platform else {"native"}
    if not isinstance(source, str) or source not in allowed:
        raise ValueError("Choose the llmster source on the host where you want to install it.")
    if source == "windows-llmster":
        if action != "install":
            raise ValueError("Use the official Windows updater on an existing Windows installation.")
        return {"action": action, "entry": {"source": source}, "url": "https://lmstudio.ai/install.ps1",
                "windowsCommand": f'.\\hermes-config-manager-windows.ps1 -InstallLlmster -Distro "{windows_distro()}"',
                "effect": "Run the Windows helper as your Windows user. It downloads and runs LM Studio’s official PowerShell installer."}
    dependency = query(["/usr/bin/dpkg-query", "--show", "--showformat=${db:Status-Status}", "libatomic1"])
    if dependency != "installed":
        raise ValueError("Install the libatomic1 prerequisite through Hermes Container Manager first.")
    plan = {"action": action, "entry": {"source": source}, "url": INSTALLER_URL,
            "argv": [INSTALLER_COMMAND],
            "effect": "Download and run the official LM Studio installer as your Linux user. This follows the current vendor installer URL."}
    if action == "install":
        if os.path.lexists(home / ".lmstudio/bin/lms"):
            raise ValueError("An lms command already exists in the vendor location. Use the update preview for an existing managed Linux source.")
        return plan
    if source != "native":
        raise ValueError("Use the official upgrade instructions on this host.")
    binary = upgrade_layout(home, state)
    installed = managed_runtime(home)
    script = update_script() if script is None else script
    release = versions.llmster_release(script.decode("utf-8"))
    if release != target or versions.comparison("llm", installed, release) != "Newer version available":
        raise ValueError("The installed or offered llmster version changed. Rescan and check again.")
    if os.path.lexists(home / ".lmstudio/llmster" / release):
        raise ValueError("The target runtime directory already exists. Inspect it before upgrading.")
    before = {}
    for unit in (TIMER, WATCHDOG, SERVICE):
        active = query([*USER_SYSTEMCTL, "show", "-p", "ActiveState", "--value", unit])
        if active not in {"active", "inactive"}:
            raise ValueError(f"Inspect the uncertain state of {unit} before updating.")
        before[unit] = active
    if before[WATCHDOG] != "inactive":
        raise ValueError("The watchdog is running a check. Retry when it is idle.")
    daemon = daemon_identity(binary)
    if daemon is not None:
        try:
            owned = json.loads(private_text(state / "model-daemon.json", 8192))
        except FileNotFoundError:
            owned = None
        if before[SERVICE] != "active" or daemon != owned:
            raise ValueError("Stop the unmanaged llmster daemon before updating.")
    pause = [[*USER_SYSTEMCTL, "stop", unit] for unit in (TIMER, WATCHDOG, SERVICE)]
    restore = [[*USER_SYSTEMCTL, "start", unit] for unit in (SERVICE, TIMER) if before[unit] == "active"]
    plan.update(binary=binary, daemon=daemon, before=before, pause=pause, restore=restore, argv=[*pause, INSTALLER_COMMAND, *restore],
                installedVersion=installed, targetVersion=release, sha256=hashlib.sha256(script).hexdigest(),
                effect="Pause the managed watchdog and service, save a private recovery copy, run the confirmed vendor installer, then verify the prior service state.",
                warning="HCM does not remove previously installed runtime versions after a successful upgrade.")
    return plan


def run_installer(home, state, source=None, *, record=None):
    with tempfile.TemporaryDirectory(prefix="hcm-llmster-", dir=state) as directory:
        root = Path(directory)
        tools = root / "tools"
        tool_path(tools)
        if source is None:
            source = update_script()
        if not source.startswith(b"#!") or len(source) > 1024 * 1024:
            raise ValueError("The official installer did not return a supported shell script. Do not run an unverified download. Check your connection and use a trusted HCM or vendor update.")
        script = root / "install.sh"
        script.write_bytes(source)
        script.chmod(0o600)
        env = {"HOME": str(home), "USER": home.owner(), "LOGNAME": home.owner(),
               "PATH": str(tools), "LC_ALL": "C.UTF-8", "TERM": "dumb"}
        command = [*INSTALLER_COMMAND[:-1], str(script)]
        if record is None:  # headless qualification
            status, _ = run_bounded(command, home=home, env=env, timeout=600)
        else:
            progress(record, "Installing llmster. Follow the popup terminal and keep it open.")
            # xterm exit codes alone do not attest to installer success.
            complete = root / "completed"
            result = subprocess.run([
                "/usr/bin/xterm", "-T", "HCM · Installing llmster", "-e",
                "/usr/bin/env", "-i", *(f"{k}={v}" for k, v in env.items()),
                "/bin/bash", "-c", 'marker=$1; shift; /usr/bin/timeout 600 "$@" </dev/null && : > "$marker"',
                "hcm", str(complete), *command], cwd=home, timeout=620)
            if result.returncode or not complete.is_file():
                raise ValueError("The installer stopped or the terminal closed. Check network access and disk space, then rescan before retrying.")
            status = 0
        if status:
            raise ValueError(f"The official llmster installer exited with status {status}. Check installer output, available storage and installed versions before retrying.")
        progress(record, "Checking the installed llmster command…")
        binary = cli(home)
        call([binary, "--help"], timeout=20)


def replace_runtime(home, state, plan, script, *, verify_services=None, pause_services=None, record=None):
    """Preserve the known runtime and CLI, not model data or unrelated installs."""
    root = home / ".lmstudio"
    previous = root / "llmster" / plan["installedVersion"]
    target = root / "llmster" / plan["targetVersion"]
    cli_path = Path(plan["binary"])
    if os.path.lexists(target):
        raise ValueError("The target runtime directory already exists. No installer ran. Inspect the existing runtime for an unfinished installation before proceeding.")
    if managed_runtime(home) != plan["installedVersion"]:
        raise ValueError("The installed llmster runtime changed. No installer ran. Rescan Models and request a new upgrade preview.")
    recovery = Path(tempfile.mkdtemp(prefix=".hcm-llmster-recovery-", dir=root))
    keep = False
    try:
        progress(record, "Backing up the current runtime and CLI…")
        shutil.copytree(previous, recovery / "runtime", symlinks=True)
        shutil.copy2(cli_path, recovery / "lms")
        restarting = False
        try:
            run_installer(home, state, script, record=record)
            if managed_runtime(home) != plan["targetVersion"]:
                raise ValueError("The confirmed llmster version could not be verified after installation. Keep the service stopped and review recovery files against the previous runtime before retrying.")
            if verify_services is not None:
                restarting = True
                verify_services()
        except (ValueError, OSError, subprocess.SubprocessError) as failure:
            keep = True
            progress(record, "Restoring the previous runtime and CLI…")
            try:
                if restarting:
                    pause_services()
                for path, name in ((target, "failed-target"), (previous, "replaced-runtime"), (cli_path, "replaced-lms")):
                    if os.path.lexists(path):
                        publish(path, recovery / name)
                publish(recovery / "runtime", previous)
                publish(recovery / "lms", cli_path)
                if managed_runtime(home) != plan["installedVersion"]:
                    raise ValueError("The previous runtime version could not be verified. Keep the service stopped and review recovery files against the previous runtime before retrying.")
            except (ValueError, OSError, subprocess.SubprocessError) as recovery_error:
                raise RuntimeRecoveryError(f"Runtime recovery is incomplete. Keep the service stopped and preserve the recovery files: {recovery}") from recovery_error
            raise ValueError(f"llmster replacement failed. The previous runtime and CLI were restored. Verify the version in Models before retrying. Recovery files: {recovery}") from failure
    finally:
        if not keep:
            shutil.rmtree(recovery, ignore_errors=True)


class RuntimeRecoveryError(ValueError):
    pass


def apply_installer(home, state, platform, plan, record=None):
    progress(record, "Checking the llmster installation plan…")
    script = update_script() if plan["action"] == "update" else None
    if installer_plan(home, state, platform, plan["action"], plan["entry"]["source"], plan.get("targetVersion"), script) != plan:
        raise ValueError("The installer or service state changed after preview. Review a new plan.")
    if "windowsCommand" in plan:
        return "Waiting for Windows installation. Run the displayed command in PowerShell, then rescan."
    if record is not None and (not Path("/usr/bin/xterm").is_file() or not os.environ.get("DISPLAY")):
        raise ValueError("Install xterm and check the Ubuntu display before installing llmster.")
    if plan["action"] == "install":
        progress(record, "Downloading the official llmster installer…")
        run_installer(home, state, record=record)
        return "The official installer completed and the lms command responded. Configure the model source when ready."
    def pause():
        progress(record, "Pausing the model service and watchdog…")
        for argv in plan["pause"]:
            call(argv, timeout=160)
        if daemon_identity(plan["binary"]) is not None:
            raise ValueError("An llmster daemon is still running. The installer was not started. Stop the existing instance using its own controls before starting another.")
        upgrade_layout(home, state)

    def restore():
        progress(record, "Restoring and checking the model service and watchdog…")
        problems = []
        for argv in plan["restore"]:
            try:
                call(argv, timeout=165)
            except (ValueError, OSError, subprocess.SubprocessError) as failure:
                problems.append(failure)
        if problems:
            raise ValueError("A managed service or watchdog could not be restarted. Check systemctl --user status and the model watchdog logs before starting another instance.") from problems[0]
        for unit, expected in plan["before"].items():
            if unit == WATCHDOG and plan["before"][TIMER] == "active":
                continue  # A restored timer may already be running a check.
            if query([*USER_SYSTEMCTL, "show", "-p", "ActiveState", "--value", unit]) != expected:
                raise ValueError("The previous service state could not be confirmed. Check systemctl --user status and the model watchdog logs before starting another instance.")
        if plan["before"][SERVICE] == "active":
            entry = current(state)
            if managed_listener_health(home, binary, state, entry["model"]) not in ("ready", "authentication-required"):
                raise ValueError("The restored loopback endpoint or selected model could not be verified. Check the loaded model and private API on port 1234, then repeat the connection test.")

    try:
        pause()
        replace_runtime(home, state, plan, script, verify_services=restore, pause_services=pause, record=record)
    except RuntimeRecoveryError:
        # Do not restart inference against a partially restored runtime.
        raise
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        try:
            restore()
        except (ValueError, OSError, subprocess.SubprocessError) as failure:
            raise ValueError("The update ended with incomplete service recovery. Check the model service and watchdog before retrying.") from failure
        detail = str(error) if isinstance(error, ValueError) else "The official installer or service operation was interrupted."
        raise ValueError(f"{detail} The previous service state was restored.") from error
    return "The official installer completed. The previous model service and watchdog state was restored and checked."


def preview(home, state, platform, data):
    action = data.get("action")
    if action in ("install", "update"):
        return installer_plan(home, state, platform, action, data.get("source"), data.get("targetVersion"))
    active = current(state)
    if action == "load-saved":
        return saved_load_plan(home, state, platform, active)
    if action == "configure-profile":
        if active["source"] == "unconfigured":
            raise ValueError("Select a local model source before changing the default profile.")
        path = home / ".hermes/config.yaml"
        raw = private_text(path, 262144)
        config = load_config(path)
        edit_profile_model(raw, config, active)
        if active.get("generation"):
            check_hermes_route(home, active)
        maximum = maximum_context(active["model"])
        if maximum is not None and active["context"] > maximum:
            raise ValueError(f"The selected model reports a maximum context of {maximum} tokens. Reduce the requested context to this limit or choose a larger model.")
        return {"action": action, "entry": active, "files": [str(path)],
                "before": hashlib.sha256(raw.encode()).hexdigest(),
                **({"warning": "Switch the default Hermes agent to HCM's named local provider at the same loopback URL to apply generation overrides. Restart the agent session afterward."}
                   if active.get("generation") else {}),
                **({"changes": ["Remove the former HCM output token cap from the named local provider."]}
                   if legacy_output_cap(config.get("providers")) else {}),
                "effect": "Set the default profile to the selected loopback model and save a private backup."}
    if action == "verify":
        if active["source"] == "unconfigured":
            raise ValueError("Select a model source first.")
        if active["source"] in WINDOWS:
            raise ValueError("Review Windows model pairing, then test the approved model through Local Hermes.")
        return {"action": action, "entry": active, "effect": "Send the fixed OK prompt to the model endpoint and check the loaded context."}
    if action == "verify-profile":
        if active["source"] == "unconfigured":
            raise ValueError("Configure a local model for the default Hermes agent first.")
        path = home / ".hermes/config.yaml"
        raw = private_text(path, 262144)
        config = load_config(path)
        settings = config.get("model")
        if not isinstance(settings, dict) or any(settings.get(key) != value for key, value in profile_model_settings(active).items()):
            raise ValueError("Apply the selected loopback settings to the default Hermes agent first.")
        if active.get("generation"):
            providers = config.get("providers")
            if not isinstance(providers, dict) or providers.get(TUNED_PROVIDER) != tuned_provider(active):
                raise ValueError("Apply the saved generation settings to the default Hermes agent first.")
            edit_profile_model(raw, config, active)  # Refuse conflicting provider identities.
            check_hermes_route(home, active)
        if config.get("fallback_model") or config.get("fallback_models"):
            raise ValueError("Disable model fallback in Hermes before the local default-agent check.")
        command = ["/usr/bin/setpriv", "--no-new-privs", trusted_hermes(home), "-p", "default",
                   "chat", "--quiet", "--ignore-rules", "--max-turns", "1",
                   "--provider", profile_model_settings(active)["provider"], "--model", active["model"], "--query", "Reply with exactly OK"]
        return {"action": action, "entry": active, "argv": [command],
                "before": hashlib.sha256(raw.encode()).hexdigest(),
                "effect": "Run a single fixed prompt through the default Hermes agent using the selected loopback model."}
    if action in ("start", "stop"):
        if active["source"] not in LINUX:
            raise ValueError("Manage the Windows source through the Windows helper and vendor controls.")
        if action == "start":
            if binding():
                observed = listener_status(home, state)
                if observed.get("model") == active["model"]:
                    return {"action": "start", "entry": active, "alreadyRunning": True,
                            "effect": "llmster is already running with the selected model. No service changes are needed. Choose Review source in Agents for Local access."}
                check_start_port(home)
        binary = cli(home)
        if action == "start" and query(["/usr/bin/loginctl", "show-user", "-p", "Linger", "--value", home.owner()]) != "yes":
            raise ValueError("Enable user linger before starting the managed Linux model source.")
        if action == "start" and query(["/usr/bin/systemctl", "show", "-p", "ActiveState", "--value", "lmstudio.service"]) == "active":
            raise ValueError("An existing system llmster service is active. Migrate it before using this source.")
        if any(not unit_path(home, name).is_file() for name in unit_files(state)):
            raise ValueError("The model service files are unavailable. Configure the source again.")
        argv = [
            [*USER_SYSTEMCTL, "enable", SERVICE, TIMER], [*USER_SYSTEMCTL, "start", SERVICE, TIMER]
        ] if action == "start" else [
            [*USER_SYSTEMCTL, "disable", "--now", TIMER], [*USER_SYSTEMCTL, "disable", "--now", SERVICE]
        ]
        return {"action": action, "entry": active, "argv": argv,
                "lms": ([binary, "daemon", "up"], load_command(binary, active),
                        [binary, "server", "start", "--bind", "127.0.0.1", "--port", "1234"]) if action == "start" else [],
                "effect": "Start the selected Linux model and watchdog." if action == "start" else "Stop the managed watchdog and model service."}
    if action not in ("configure", "save-preset", "apply-reload"):
        raise ValueError("Choose a supported model action.")
    preset_only = action == "save-preset"
    reload = action == "apply-reload"
    source = data.get("source")
    allowed = {"wsl", *WINDOWS} if "WSL2" in platform else {"native"}
    if not isinstance(source, str) or source not in allowed or ((preset_only or reload) and source != "native"):
        raise ValueError("This source is unavailable on the current host. Choose a Linux source in Ubuntu or configure a Windows source through the Windows companion.")
    if not (preset_only or reload) and query([*USER_SYSTEMCTL, "is-active", SERVICE]) == "active":
        raise ValueError("Stop the managed Linux model source before changing it.")
    entry = {"source": source}
    name, context, gpu = data.get("model"), data.get("context"), data.get("gpu")
    pattern = NATIVE_MODEL_KEY if source == "native" else MODEL_KEY
    if not isinstance(name, str) or not pattern.fullmatch(name):
        raise ValueError("Enter the model key displayed by lms.")
    fractional = source == "native" and type(gpu) in (int, float) and 0 <= gpu <= 1
    if type(context) is not int or not 1 <= context <= CONTEXT_LIMIT or (gpu not in ("off", "max") and not fractional):
        raise ValueError("Choose a supported context and GPU setting.")
    if source == "native":
        maximum = verified_maximum(home, name)
        if maximum is not None and context > maximum:
            raise ValueError(f"The selected model reports a maximum context of {maximum} tokens. Reduce the requested context to this limit or choose a larger model.")
        if "parallel" in data:
            parallel = data["parallel"]
            if type(parallel) is not int or not 1 <= parallel <= 8 or not parallel_supported(home):
                raise ValueError("Parallel predictions must be between 1 and 8 on a supported llmster CLI.")
            entry["parallel"] = parallel
        generation = generation_settings(data.get("generation", {}))
        if generation:
            entry["generation"] = generation
    entry.update(model=name, context=context, gpu=gpu)
    record = source_record(state)
    next_source(record, entry)
    plan = {"action": action, "entry": entry, "previous": active,
            "effect": "Save a model preset for later use." if preset_only else
                "Record the selected model source. Starting it is a separate action."}
    if reload:
        if active.get("source") != "native" or active.get("model") != name:
            raise ValueError("Choose the model already running in the managed llmster service. Use Save preset only for other models.")
        plan.update(reload_review(home, state, name))
    if record.get("presets"):
        plan["presetsBefore"] = hashlib.sha256(json.dumps(record["presets"], sort_keys=True).encode()).hexdigest()
    if entry.get("generation") or (source == "native" and active.get("generation")):
        plan["warning"] = "Generation overrides are saved with this preset. Review and test them in Local Hermes after reconnecting."
    if source in LINUX and action == "configure":
        plan["files"] = [str(unit_path(home, name)) for name in unit_files(state)]
    if source in WINDOWS:
        distro = windows_distro()
        if source == "windows-lmstudio":
            plan["effect"] += " In LM Studio on Windows, keep Serve on Local Network off and keep the desktop app available to the helper."

        plan["windowsCommand"] = (f'.\\hermes-config-manager-windows.ps1 -Setup -Distro "{distro}" '
                                  f'-ModelSource {source} -Model "{entry["model"]}" -Context {entry["context"]} -Gpu {entry["gpu"]}')
    return plan


def owned_listener(home, state, binary):
    listener = listener_identity(home)
    if not listener:
        return None
    owned = daemon_identity(binary)
    if not owned or (listener[0], listener[2]) != (str(owned["pid"]), owned["startTime"]):
        return None
    marker = json.loads(private_text(state / "model-daemon.json", 8192))
    return (listener, owned) if owned == marker else None


def owned_model(home, state, model):
    binary = cli(home)
    evidence = owned_listener(home, state, binary)
    if not evidence:
        raise ValueError("The managed llmster listener could not be verified. Check the running service in Inference.")
    listener, owned = evidence
    rows = cli_inventory(binary, "ps")
    if len(rows) != 1 or rows[0].get("type") != "llm" or rows[0].get("identifier") != model:
        raise ValueError("The selected model must be the only model loaded in the verified llmster process.")
    context = tokens(rows[0].get("contextLength")) or loaded_context(model)
    if listener_identity(home) != listener:
        raise ValueError("The listener changed during verification. Refresh Inference and review it again.")
    return {"process": owned, "executable": str(listener[1]), "context": context}


def reload_review(home, state, model):
    if query([*USER_SYSTEMCTL, "is-active", SERVICE]) != "active":
        raise ValueError("Start the verified managed llmster service before applying a reload. You can save the preset for later.")
    timer = query([*USER_SYSTEMCTL, "show", "-p", "ActiveState", "--value", TIMER])
    if timer not in {"active", "inactive"}:
        raise ValueError("Wait for the model watchdog to settle, then review again.")
    try:
        verify_managed_units(home, state)
        before = owned_model(home, state, model)
    except (OSError, json.JSONDecodeError, subprocess.SubprocessError):
        raise ValueError("The owned llmster process and selected model could not be confirmed. Refresh Inference.") from None
    return {"loaded": before, "timer": timer,
            "effect": "Reloading interrupts Local requests. Save current work first. Reconnect Local Hermes after the reload."}


def apply_reload(home, state, plan):
    entry = plan["entry"]
    source = state / "model-source.json"
    updated = next_source(source_record(state), entry)
    saved = {**plan["previous"], "presets": updated["presets"]}
    write_record(source, saved)
    try:
        call([*USER_SYSTEMCTL, "stop", TIMER, WATCHDOG], timeout=45)
        if owned_model(home, state, entry["model"]) != plan["loaded"]:
            raise ValueError("The loaded model changed after review.")
        call([*USER_SYSTEMCTL, "stop", SERVICE], timeout=165)
        if binding():
            raise ValueError("A listener remains on port 1234.")
        write_record(source, updated)
        try:
            call([*USER_SYSTEMCTL, "start", SERVICE], timeout=165)
            live = owned_model(home, state, entry["model"])
            if (live["process"] == plan["loaded"]["process"] or live["executable"] != plan["loaded"]["executable"]
                    or (live["context"] is not None and live["context"] != entry["context"])):
                raise ValueError("The reloaded model or process settings did not match the review.")
        except (OSError, ValueError, subprocess.SubprocessError):
            write_record(source, saved)
            call([*USER_SYSTEMCTL, "stop", SERVICE], timeout=165)
            raise
    except (OSError, ValueError, subprocess.SubprocessError):
        prior = plan["loaded"]["context"]
        observed = "unknown" if prior is None else f"{prior:,} tokens"
        raise ValueError(f"Saved context {entry['context']:,} tokens. Last verified loaded context {observed}. "
                         "The reload could not be verified. Refresh Inference to check the service and watchdog.") from None
    if plan["timer"] == "active":
        try:
            call([*USER_SYSTEMCTL, "start", TIMER])
        except (OSError, ValueError, subprocess.SubprocessError):
            raise ValueError("The model reloaded but the watchdog did not restart. Refresh Inference and review the watchdog before reconnecting.") from None
    observed = "unknown" if live["context"] is None else f"{live['context']:,} tokens"
    return (f"Model reloaded. Saved context {entry['context']:,} tokens. Loaded context {observed}. "
            "Review Reconnect in Agents before using Local Hermes.")


def call(argv, timeout=45):
    process = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, timeout=timeout)
    if process.returncode:
        raise ValueError(f"{Path(argv[0]).name} exited with status {process.returncode}. Review the command output and current model service status before retrying.")


def daemon_identity(binary):
    raw = query([binary, "daemon", "status", "--json"])
    status = json.loads(raw or "{}")
    if not isinstance(status, dict):
        raise ValueError("The llmster daemon identity could not be verified. Identify the current llmster instance and stop it through its own controls before rescanning.")
    if status.get("status") == "not-running":
        return None
    pid = status.get("pid")
    if status.get("status") != "running" or status.get("isDaemon") is not True or type(pid) is not int or pid <= 0:
        raise ValueError("The llmster daemon identity could not be verified. Identify the current llmster instance and stop it through its own controls before rescanning.")
    statline = Path(f"/proc/{pid}/stat").read_text()
    try:
        start_time = statline.rsplit(")", 1)[1].split()[19]
    except IndexError:
        raise ValueError("The llmster daemon identity could not be verified. Identify the current llmster instance and stop it through its own controls before rescanning.") from None
    return {"pid": pid, "startTime": start_time}


def stop_owned_daemon(binary, state):
    marker = state / "model-daemon.json"
    try:
        owner = json.loads(private_text(marker, 8192))
    except FileNotFoundError:
        return
    live = daemon_identity(binary)
    if live is not None:
        if live != owner:
            raise ValueError("The running daemon differs from the one started by the app. Identify the current llmster instance and stop it through its own controls before rescanning.")
        with os.fdopen(os.pidfd_open(live["pid"]), "rb") as process:
            call([binary, "daemon", "down"])
            if not select.select([process], [], [], 15)[0] or daemon_identity(binary) is not None:
                raise ValueError("The managed llmster process did not finish stopping. Refresh its status before starting another process.")
    marker.unlink()


def apply(home, state, platform, plan, record):
    result = {"status": "failed", "message": "Model operation stopped. Refresh Models and check the server and loaded model before repeating the operation."}
    try:
        if plan["action"] in ("install", "update"):
            message = apply_installer(home, state, platform, plan, record)
            if "windowsCommand" in plan:
                result.update(status="waiting", message=message)
                return
        elif plan["action"] == "load-saved":
            result["instanceHash"] = load_saved(home, state, platform, plan, record)
            message = "Saved model and context verified."
        elif plan["action"] in {"configure", "save-preset", "apply-reload"}:
            original = plan["entry"]
            action = plan["action"]
            if preview(home, state, platform, {"action": action, **original}) != plan:
                raise ValueError("The model source changed after preview. Refresh Models and review a new plan using the current selection.")
            if action == "apply-reload":
                message = apply_reload(home, state, plan)
            else:
                if action == "configure" and original["source"] in LINUX:
                    progress(record, "Installing model service and watchdog units…")
                    units = unit_files(state)
                    legacy = unit_files(state, legacy=True)
                    for name, contents in units.items():
                        path = unit_path(home, name)
                        if path.exists() and private_text(path, 16384) not in {contents, legacy[name]}:
                            raise ValueError("An existing model service differs from the managed definition. Review systemd overrides and restore the managed definitions before upgrading.")
                    for name, contents in units.items():
                        write_file(unit_path(home, name), contents.encode(), 0o600)
                    progress(record, "Reloading the model service and watchdog…")
                    call([*USER_SYSTEMCTL, "daemon-reload"])
                updated = next_source(source_record(state), original)
                if action == "save-preset":
                    updated = {**plan["previous"], "presets": updated["presets"]}
                write_record(state / "model-source.json", updated)
                message = "Model preset saved for later use." if action == "save-preset" else "Model source saved."
        elif plan["action"] == "configure-profile":
            if preview(home, state, platform, {"action": "configure-profile"}) != plan:
                raise ValueError("The source or default profile changed after preview. Refresh Models and review a new plan using the current selection.")
            path = Path(plan["files"][0])
            raw = private_text(path, 262144)
            if hashlib.sha256(raw.encode()).hexdigest() != plan["before"]:
                raise ValueError("The default configuration changed before backup. Refresh Models and review a new plan using the current selection.")
            proposed = edit_profile_model(raw, load_config(path), plan["entry"])
            backup = state / (record.stem + "-backup")
            private_directory(backup)
            write_file(backup / "config.yaml", raw.encode(), 0o600)
            try:
                write_file(path, proposed.encode(), 0o600)
                if private_text(path, 262144) != proposed:
                    raise ValueError("The new model settings could not be verified. Check the current profile against its private backup before using the new settings.")
            except (OSError, ValueError):
                write_file(path, raw.encode(), 0o600)
                raise
            message = "Default profile model settings updated and backed up. Restart the profile session to apply them."
        elif plan["action"] == "verify-profile":
            if preview(home, state, platform, {"action": "verify-profile"}) != plan:
                raise ValueError("The default agent or selected model changed after preview. Refresh Models and review a new plan using the current selection.")
            entry = plan["entry"]
            if entry["model"] not in observed_models():
                raise ValueError("The selected model was not listed by the loopback endpoint. Load the selected model or choose one from the refreshed list.")
            status, output = run_bounded(plan["argv"][0], home=home,
                                         env=vendor_environment(home, home / ".hermes"), timeout=90, capture=True)
            if status or not output or not output.strip():
                raise ValueError("The default Hermes agent stopped or returned an empty reply. Check the selected model and generation settings, then rerun the test.")
            seen = loaded_context(entry["model"])
            if seen is not None and seen != entry["context"]:
                raise ValueError(f"Hermes replied. Loaded context is {seen}, expected {entry['context']}. Reload with the requested context or adjust the saved settings to match.")
            message = f"The default Hermes agent replied. Loaded context: {seen if seen is not None else 'unknown'}."
        elif plan["action"] == "verify":
            if current(state) != plan["entry"]:
                raise ValueError("The model selection changed after preview. Refresh Models and review a new plan using the current selection.")
            message = verify(plan["entry"])
        else:
            if preview(home, state, platform, {"action": plan["action"]}) != plan:
                raise ValueError("The model service changed after preview. Refresh Models and review a new plan using the current selection.")
            if plan.get("alreadyRunning"):
                result.update(status="verified", message=plan["effect"])
                return
            try:
                for argv in plan["argv"]:
                    call(argv, timeout=165)
                if plan["action"] == "start":
                    active = plan["entry"]
                    verify_managed_units(home, state)
                    health = managed_listener_health(home, cli(home), state, active["model"])
                    if (health not in {"ready", "authentication-required"}
                            or query([*USER_SYSTEMCTL, "is-active", SERVICE]) != "active"):
                        raise ValueError("The managed listener did not stay available after startup. Check the model service in Inference.")
            except (OSError, ValueError, subprocess.SubprocessError):
                if plan["action"] == "start":
                    subprocess.run([*USER_SYSTEMCTL, "disable", "--now", TIMER, SERVICE], timeout=40, capture_output=True)
                raise
            message = "Managed model and watchdog started." if plan["action"] == "start" else "Managed model and watchdog stopped."
        result.update(status="verified", message=message)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        if type(error) is ValueError:
            result["message"] = str(error)
        elif plan["action"] in ("install", "update"):
            result["message"] = "The official installer download or execution was interrupted. Review the model source state before retrying."
    finally:
        write_record(record, result)


def managed_listener_health(home, binary, state, model):
    evidence = owned_listener(home, state, binary)
    if not evidence:
        return "unreachable"
    try:
        health = "ready" if model in observed_models() else "model-unverified"
    except ModelAuthenticationRequired:
        health = "authentication-required"
    return health if listener_identity(home) == evidence[0] else "unreachable"


def worker(home, state, action):
    entry = current(state)
    if entry["source"] not in LINUX:
        raise ValueError("No Linux model source is selected. Select and configure a Linux source in Models.")
    binary = cli(home)
    if action == "start":
        check_start_port(home)
        # Qualify the daemon state before taking ownership. A responding model
        # daemon cannot be adopted by invoking its global stop command.
        if daemon_identity(binary) is not None:
            raise ValueError("An existing llmster daemon is running. Stop the existing instance using its own controls before starting another.")
        call([binary, "daemon", "up"])
        try:
            started = daemon_identity(binary)
            if started is None:
                raise ValueError("The started daemon did not report a process identity. Identify the current llmster instance and stop it through its own controls before rescanning.")
            write_record(state / "model-daemon.json", started)
            call(load_command(binary, entry), timeout=95)
            call([binary, "server", "start", "--bind", "127.0.0.1", "--port", "1234"])
            for _ in range(10):
                if binding():
                    break
                time.sleep(.2)
            if managed_listener_health(home, binary, state, entry["model"]) not in ("ready", "authentication-required"):
                raise ValueError("The model or loopback-only binding could not be verified. Check that the selected model is loaded and listening only on 127.0.0.1:1234.")
        except (OSError, ValueError, subprocess.SubprocessError):
            stop_owned_daemon(binary, state)
            raise
        write_record(state / "model-watchdog.json", {"failures": 0})
    elif action == "stop":
        stop_owned_daemon(binary, state)
        write_record(state / "model-watchdog.json", {"failures": 0})
    elif action == "watchdog":
        if query([*USER_SYSTEMCTL, "is-enabled", TIMER]) != "enabled":
            return
        counter = state / "model-watchdog.json"
        try:
            previous = json.loads(private_text(counter, 8192))["failures"]
        except FileNotFoundError:
            previous = 0
        try:
            healthy = managed_listener_health(home, binary, state, entry["model"]) in ("ready", "authentication-required")
        except (OSError, ValueError):
            healthy = False
        failures = 0 if healthy else previous + 1
        write_record(counter, {"failures": 0 if failures >= 3 else failures})
        if failures >= 3:
            if binding():
                try:
                    if not owned_listener(home, state, binary):
                        return
                except (OSError, ValueError):
                    return
            call([*USER_SYSTEMCTL, "--no-block", "restart", SERVICE])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("state", type=Path)
    parser.add_argument("action", choices=("start", "stop", "watchdog"))
    args = parser.parse_args()
    try:
        private_directory(args.state)
        worker(Path.home(), args.state, args.action)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(str(error) if type(error) is ValueError else "Model operation failed. Refresh Models and check the server and loaded model before repeating the operation.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
