"""Offline Desktop router check in a disposable, networkless pinned runtime."""
import os
from pathlib import Path
import secrets
import subprocess
import sys

sys.path.insert(0, "/opt/hermes")
os.environ.update(HOME="/tmp", HERMES_HOME="/tmp/providers")
home = Path(os.environ["HERMES_HOME"])
assert os.getuid() == 10000
home.mkdir(mode=0o700)

from fastapi import FastAPI
from fastapi.testclient import TestClient
from agent.credential_pool import load_pool
from hermes_cli.config import load_config, read_raw_config
from hermes_cli.web_routers.config_env import router
from hermes_cli.web_routers.models import router as model_router

app = FastAPI()
app.include_router(router)
app.include_router(model_router)
client = TestClient(app)
url = "/api/providers/custom-endpoints"
providers = {}
token = secrets.token_urlsafe(32)
added = subprocess.run(["/opt/hermes/.venv/bin/hermes", "auth", "add", "openrouter", "--type", "api-key",
                        "--label", "synthetic", "--api-key", token], capture_output=True, timeout=30)
assert added.returncode == 0


def check(name, model):
    current = client.get(url).json()["current"]
    assert current["provider"] == name and current["model"] == model
    assert any(entry.access_token == token for entry in load_pool("openrouter").entries())
    for cfg in (load_config(), read_raw_config()):
        assert cfg["model"]["provider"] == name and cfg["model"]["default"] == model
        assert all(cfg["providers"][key]["base_url"] == addr for key, addr in providers.items())
        if name in providers:
            assert cfg["model"]["base_url"] == providers[name]
        else:
            assert not str(cfg["model"].get("base_url", "")).endswith(".invalid/v1")


def original():
    assert client.post("/api/model/set", json=dict(scope="main", provider="openrouter",
                                                  model="openai/gpt-4o-mini")).json()["ok"]
    check("openrouter", "openai/gpt-4o-mini")


original()
for name in ("verifybeta", "verifygamma"):
    providers[name] = f"https://{name}.invalid/v1"
    model = name + "-model"
    body = dict(id=name, name=name, base_url=providers[name], model=model, models=[model],
                api_mode="chat_completions", discover_models=False, make_default=False,
                api_key=secrets.token_urlsafe(32))
    assert client.post(url, json=body).json()["ok"]
    check("openrouter", "openai/gpt-4o-mini")
    assert client.post(url + "/" + name + "/activate").json()["ok"]
    check(name, model)
    original()
print("PASS Desktop provider handlers, add and select B and C, return to A.")
