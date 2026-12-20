#!/bin/bash
# Run only on a disposable hosted Ubuntu runner. Uses public model data.
set -euo pipefail

sudo apt-get update -qq
sudo apt-get install -y -qq libatomic1
owner=hcm-real-llmster
sudo useradd --create-home --shell /bin/bash "$owner"
home=$(getent passwd "$owner" | cut -d: -f6)
candidate="$home/candidate"
sudo install -d -m 0755 -o "$owner" -g "$owner" "$candidate"
sudo cp -R hcm "$candidate/"
binary="$home/.lmstudio/bin/lms"

vendor() {
    sudo -u "$owner" -H timeout 300 "$binary" "$@"
}
trap 'if test -x "$binary"; then vendor server stop >/dev/null 2>&1 || true; vendor daemon down >/dev/null 2>&1 || true; fi' EXIT

sudo -u "$owner" -H curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    --max-time 90 -o "$home/official-installer.sh" https://lmstudio.ai/install.sh
sudo -u "$owner" -H env PYTHONPATH="$candidate" python3 -c '
from pathlib import Path
from hcm.models import run_installer
from hcm.versions import llmster_release
home = Path.home()
state = home / "hcm-test-state"
state.mkdir(mode=0o700)
source = (home / "official-installer.sh").read_bytes()
assert llmster_release(source.decode("utf-8")), "Official installer version could not be verified."
run_installer(home, state, source)
'
vendor --version
vendor daemon up
vendor get 'qwen/qwen2.5-1.5b-instruct-gguf@q4_k_m' --gguf </dev/null
sudo -u "$owner" -H find "$home/.lmstudio/models" -iname '*q4_k_m.gguf' -size +100M -print -quit | grep -qi 'qwen2.5-1.5b'
vendor load 'qwen2.5-1.5b-instruct' --identifier hcm-qwen --context-length 2048 --gpu off --yes </dev/null
vendor server start --bind 127.0.0.1 --port 1234
python3 - <<'PY'
from http.client import HTTPConnection
import json

with_request = {"model": "hcm-qwen", "messages": [{"role": "user", "content": "What is two plus two?"}],
                "temperature": 0, "max_tokens": 24}
connection = HTTPConnection("127.0.0.1", 1234, timeout=60)
try:
    connection.request("POST", "/v1/chat/completions", json.dumps(with_request), {"Content-Type": "application/json"})
    with connection.getresponse() as response:
        assert response.status == 200, response.status
        result = json.load(response)
    assert result["model"] == "hcm-qwen"
    assert result["choices"][0]["message"]["content"].strip()
    assert result["usage"]["completion_tokens"] > 0
finally:
    connection.close()
print("PASS the official llmster runtime generated with Qwen2.5-1.5B-Instruct Q4_K_M on CPU")
print("Vendor endpoint smoke check only. Dedicated API authentication and the protected HCM route need separate qualification.")
PY
