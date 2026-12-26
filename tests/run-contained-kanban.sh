#!/bin/sh
# Use a disposable Docker engine and the pinned Hermes image, or a local copy.
set -eu
cd "$(dirname "$0")/.."
PYTHONPATH=. python3 tests/image_storage.py
fixture=$(mktemp -d)
volume=hcm-worker-test-$$
agent=$volume-agent
model=$volume-model
cleanup() {
    status=$?
    if [ "$status" -ne 0 ]; then
        cat "$fixture/task.log" 2>/dev/null || true
        docker exec "$agent" sh -c 'tail -30 /opt/data/kanban/logs/*.log' 2>/dev/null || true
        docker logs "$model" 2>/dev/null || true
    fi
    docker stop --timeout 1 "$agent" "$model" >/dev/null 2>&1 || true
    docker volume rm "$volume" >/dev/null 2>&1 || true
}
trap cleanup EXIT
mkdir -m 0755 "$fixture/policy" "$fixture/policy/channel" "$fixture/hcm"
install -m 0644 hcm/*.py "$fixture/hcm"
install -m 0644 tests/kanban_model_fixture.py "$fixture/model.py"
image=${HCM_TEST_HERMES_IMAGE:-$(python3 -c 'from hcm.managed_runtime import IMAGE; print(IMAGE)')}
set_dispatch() {
    python3 - "$fixture/policy" "$@" <<'PY'
import json
import sys
from pathlib import Path

from hcm.managed_inference import server_policy

directory = Path(sys.argv[1])
staged = directory / "new-config"
staged.write_text(json.dumps(server_policy({"default", "research"}, sys.argv[2:],
                                      [("hcm-0123456789abcdef", "LM Studio", 12345)])))
staged.chmod(0o644)
staged.replace(directory / "config.yaml")
PY
}
set_dispatch
docker volume create "$volume" >/dev/null
docker run --detach --rm --name "$model" --network none --read-only --cap-drop ALL \
    --volume "$fixture/model.py:/fixture.py:ro" --volume "$volume:/channel" \
    python:3.12-slim python /fixture.py >/dev/null
docker run --detach --rm --name "$agent" --network none --cap-drop ALL --user 10000:10000 --read-only \
    --security-opt no-new-privileges --tmpfs /tmp:rw,noexec,nosuid,nodev \
    --tmpfs /opt/data:uid=10000,gid=10000,mode=700 --volume "$fixture/hcm:/app/hcm:ro" \
    --volume "$fixture/policy:/etc/hermes:ro" --volume "$volume:/etc/hermes/channel:ro" \
    --env API_SERVER_KEY=hcm-fixture-only --env API_SERVER_PORT=8675 --env API_SERVER_HOST=127.0.0.1 \
    --env CUSTOM_API_KEY=local --env HOME=/opt/data --env HERMES_WRITE_SAFE_ROOT=/opt/data \
    --entrypoint /opt/hermes/.venv/bin/hermes "$image" gateway run >/dev/null
docker exec --detach "$agent" /opt/hermes/.venv/bin/python -I -c \
    "$(python3 -c 'from hcm.managed_inference import BRIDGE; print(BRIDGE)')" 12345 channel/model.sock
docker exec "$agent" sh -ec '
    test "$(id -u)" = 10000
    test "$(ls /sys/class/net)" = lo
    test ! -e /var/run/docker.sock
    umask 077
    hermes profile create research
    printf "%s\n" "{\"model\":{\"provider\":\"custom:hcm-0123456789abcdef\",\"default\":\"qwen-fixture\"}}" > /opt/data/profiles/research/config.yaml
    hermes kanban create "Contained worker completion" --assignee research \
        --body "Mark your task complete with the kanban_complete tool."
'
docker exec "$agent" hermes kanban dispatch --json >"$fixture/empty.json"
python3 - "$fixture/empty.json" <<'PY'
import json
import sys
from pathlib import Path
report = json.loads(Path(sys.argv[1]).read_bytes())
assert not report["spawned"] and len(report["skipped_nonspawnable"]) == 1, report
PY
set_dispatch research
docker exec "$agent" hermes kanban dispatch --json >"$fixture/allowed.json"
task=$(python3 - "$fixture/allowed.json" <<'PY'
import json
import sys
from pathlib import Path
spawned = json.loads(Path(sys.argv[1]).read_bytes())["spawned"]
assert len(spawned) == 1 and spawned[0]["assignee"] == "research", spawned
print(spawned[0]["task_id"])
PY
)
attempt=0
while [ "$attempt" -lt 35 ]; do
    docker exec "$agent" hermes kanban show "$task" >"$fixture/task.log"
    if grep -Eq 'status:[[:space:]]+done' "$fixture/task.log" &&
        grep -q 'HCM synchronized worker handoff' "$fixture/task.log" &&
        grep -q '/opt/data/profiles/research/state.db' "$fixture/task.log"; then
        docker logs "$model" | grep -q 'received an accepted synthetic request'
        cat "$fixture/task.log"
        echo "PASS named worker completed through the contained model bridge"
        exit 0
    fi
    attempt=$((attempt + 1))
    sleep 2
done
exit 1
