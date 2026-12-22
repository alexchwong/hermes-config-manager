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

sudo -u "$owner" -H env PYTHONPATH="$candidate" python3 -c '
from pathlib import Path
from hcm.models import run_installer
home = Path.home()
state = home / "hcm-test-state"
state.mkdir(mode=0o700)
run_installer(home, state)
'
vendor --version
vendor server start --help
vendor daemon up
model_directory="$home/.lmstudio/models/bartowski/granite-3.1-1b-a400m-instruct-GGUF"
model_file="$model_directory/granite-3.1-1b-a400m-instruct-Q4_K_M.gguf"
sudo -u "$owner" -H mkdir -p "$model_directory"
sudo -u "$owner" -H curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    --max-time 300 --max-filesize 2147483648 -o "$model_file" \
    'https://huggingface.co/bartowski/granite-3.1-1b-a400m-instruct-GGUF/resolve/main/granite-3.1-1b-a400m-instruct-Q4_K_M.gguf'
test "$(head -c 4 "$model_file")" = GGUF
test "$(stat --format %s "$model_file")" -gt 100000000
vendor load 'granite-3.1-1b-a400m-instruct' --identifier hcm-granite --context-length 2048 --gpu off --yes </dev/null
vendor server start --bind 127.0.0.1 --port 1234
python3 - <<'PY'
from http.client import HTTPConnection
import json

with_request = {"model": "hcm-granite", "messages": [{"role": "user", "content": "What is two plus two?"}],
                "temperature": 0, "max_tokens": 24}
connection = HTTPConnection("127.0.0.1", 1234, timeout=60)
try:
    connection.request("POST", "/v1/chat/completions", json.dumps(with_request), {"Content-Type": "application/json"})
    with connection.getresponse() as response:
        assert response.status == 200, response.status
        result = json.load(response)
    assert result["model"] == "hcm-granite"
    assert result["choices"][0]["message"]["content"].strip()
    assert result["usage"]["completion_tokens"] > 0
finally:
    connection.close()
print("PASS the official llmster runtime generated with Granite-3.1-1B-A400M-Instruct Q4_K_M on CPU")
print("Vendor endpoint smoke check only. Dedicated API authentication and the protected HCM route need separate qualification.")
PY
