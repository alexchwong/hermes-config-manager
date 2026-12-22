"""Authenticated vendor model inventory and the paired Windows transport."""
from contextlib import contextmanager
import hashlib
from http.client import HTTPConnection, HTTPException
import json
import re
import socket
import ssl


MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/@-]{0,159}\Z")
DISCOVERY_LIMIT = 512 * 1024
TOKEN_REFUSED_EXIT = 5


class ModelRefused(ValueError):
    """A request or model service is outside the approved connection."""


class ApprovalChanged(ModelRefused):
    """A verified change requires a new owner review."""


class ModelTokenRefused(ApprovalChanged):
    """The verified vendor endpoint refused the supplied credential."""


def valid_vendor_token(secret):
    # Vendor tokens are opaque. Require one safe HTTP header value, including
    # the punctuation used by current LM Studio permission tokens.
    return isinstance(secret, str) and re.fullmatch(r"[\x21-\x7e]{16,512}", secret) is not None


def llmster_identity(key, instance):
    """Bind the loaded model and all load settings, excluding runtime telemetry."""
    stable = {"id": instance["id"], "config": instance["config"]}
    return json.dumps([key, stable], sort_keys=True, allow_nan=False)


class VendorModel:
    """A fixed vendor API with one approved authentication mode and loaded instance."""

    local_only = False
    linux_llmster = False

    def listing(self, path, authorized):
        with self.transport() as client:
            headers = {"Connection": "close"}
            if authorized:
                headers["Authorization"] = "Bearer " + self.secret
            client.sock.settimeout(6)
            client.request("GET", path, headers=headers)
            with client.getresponse() as response:
                if not authorized and not self.local_only:
                    if response.status not in {401, 403}:
                        raise ModelRefused("API authentication could not be verified. Check both model APIs and review access again.")
                    return None
                if self.local_only and response.status in {401, 403}:
                    raise ApprovalChanged("API authentication changed. Reconnect the model and review access again.")
                if response.status in {401, 403}:
                    raise ModelTokenRefused("The authenticated native model API rejected the token.")
                if response.status != 200 or response.headers.get_content_type() != "application/json":
                    raise ModelRefused("The native model inventory was refused. Check the model server and review access again.")
                data = response.read(DISCOVERY_LIMIT + 1)
                if len(data) > DISCOVERY_LIMIT:
                    raise ModelRefused("The model inventory exceeds the inspection limit. Load only the selected model and refresh the server inventory.")
                record = json.loads(data)
                if not isinstance(record, dict):
                    raise ModelRefused("The model inventory is invalid. Check the model server and review access again.")
                return record

    def probe(self):
        try:
            return self.inventory()
        except HTTPException as error:
            raise ModelRefused("The native model server returned an invalid HTTP response. Check the model server and review access again.") from error

    def inventory(self):
        paths = ("/api/v1/models", "/v1/models")
        if not self.local_only:
            for path in paths:
                self.listing(path, authorized=False)
        native, exposed = (self.listing(path, authorized=not self.local_only) for path in paths)
        model, instance = self.loaded_instance(native.get("models"), exposed.get("data"), linux_llmster=self.linux_llmster)
        if model != self.model:
            raise ApprovalChanged("The loaded model changed. Review model access again.")
        return instance

    @staticmethod
    def loaded_instance(native, exposed, *, linux_llmster=False):
        if not isinstance(native, list) or not isinstance(exposed, list):
            raise ModelRefused("The model inventories are invalid. Check the model server and review access again.")
        # Some vendor releases list downloaded models too. The channel exposes
        # only the approved loaded model and rejects all other requested IDs.
        loaded = []
        for row in native:
            if not isinstance(row, dict) or not isinstance(row.get("loaded_instances"), list):
                raise ModelRefused("The native model inventory does not attest loaded instances. Load only the selected model and refresh the server inventory.")
            loaded.extend((row, instance) for instance in row["loaded_instances"])
        if len(loaded) != 1:
            raise ModelRefused("The native server must have exactly one loaded model instance. Load only the selected model and refresh the server inventory.")
        row, instance = loaded[0]
        if (row.get("type") != "llm" or not isinstance(row.get("key"), str)
                or not isinstance(instance, dict) or not isinstance(instance.get("id"), str)
                or not isinstance(instance.get("config"), dict)):
            raise ModelRefused("Native inventory did not identify the selected loaded model. Load only the selected model and refresh the server inventory.")
        model = instance["id"]
        if sum(isinstance(row, dict) and row.get("id") == model for row in exposed) != 1:
            raise ModelRefused("The server must publish the exact selected model instance. Load only the selected model and refresh the server inventory.")
        if linux_llmster:
            return model, llmster_identity(row["key"], instance)
        return model, json.dumps([row["key"], instance], sort_keys=True, allow_nan=False)

    @contextmanager
    def connection(self):
        if self.probe() != self.instance:
            raise ApprovalChanged("The selected model instance changed after approval. Refresh Models and approve the current instance again.")
        with self.transport() as client:
            yield client


class WindowsVendorModel(VendorModel):
    """Use the paired Windows helper through WSL's IPv4 loopback."""

    SOURCES = {"windows-lmstudio", "windows-llmster"}

    def __init__(self, source, port, model, secret, pairing, *, expected=None):
        if (source not in self.SOURCES or type(port) is not int or not 1024 <= port < 65536
                or not MODEL.fullmatch(model) or not valid_vendor_token(secret)):
            raise ModelRefused("Choose a supported Windows source, model and API token.")
        match = re.fullmatch(r"([0-9a-f]{64})[.]([A-Za-z0-9_-]{43})", pairing)
        if not match:
            raise ModelRefused("Paste the pairing code from the verified Windows helper.")
        self.source, self.port, self.model, self.secret = source, port, model, secret
        self.fingerprint, self.key = match.groups()
        self.identity = expected and expected["identity"]
        self.instance = self.probe()
        if expected is not None and self.approval() != expected:
            raise ModelRefused("The approved Windows model process or loaded instance changed. Refresh Models and approve the current instance again.")

    def approval(self):
        return {"port": self.port, "model": self.model, "instance": self.instance, "identity": self.identity}

    def close(self):
        pass

    @contextmanager
    def transport(self):
        # The owner pins the certificate of the ephemeral native helper.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        with socket.create_connection(("127.0.0.1", self.port), timeout=4) as raw:
            with context.wrap_socket(raw, server_hostname="localhost") as sock:
                if hashlib.sha256(sock.getpeercert(binary_form=True)).hexdigest() != self.fingerprint:
                    raise ModelRefused("The Windows helper certificate changed. Verify the Windows companion and the owner of port 1234 before requesting a new pairing code.")
                sock.sendall(("HCM Windows Model 1 " + self.key + "\n").encode("ascii"))
                with sock.makefile("rb", buffering=0) as response:
                    line = response.readline(1024)
                if not line.endswith(b"\n"):
                    raise ModelRefused("The Windows listener did not attest its identity. Verify the Windows companion and the owner of port 1234 before requesting a new pairing code.")
                found = json.loads(line)
                if (not isinstance(found, dict) or set(found) != {"source", "pid", "started", "sha256"}
                        or found["source"] != self.source or type(found["pid"]) is not int or found["pid"] <= 0
                        or not isinstance(found["started"], str) or not re.fullmatch(r"[0-9]{16,20}", found["started"])
                        or not isinstance(found["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", found["sha256"])):
                    raise ModelRefused("The Windows model listener did not identify its approved process. Verify the Windows companion and the owner of port 1234 before requesting a new pairing code.")
                if self.identity is None:
                    self.identity = found
                if found != self.identity:
                    raise ApprovalChanged("The Windows model listener changed after approval. Verify the Windows companion and the owner of port 1234 before requesting a new pairing code.")
                sock.settimeout(420)
                client = HTTPConnection("127.0.0.1", 1234, timeout=420)
                client.sock = sock
                try:
                    yield client
                finally:
                    client.close()
