"""Select only explicitly requested long tests; never evaluate commit text as code."""
import json
import os
from pathlib import Path
import re


GROUPS = {
    "browser", "worker", "desktop", "installed-ubuntu", "installed-wsl",
    "linux-llmster", "linux-studio", "windows-llmster", "windows-vendors-wsl",
}
WSL = {"installed-wsl": "desktop", "windows-vendors-wsl": "vendors"}


def select(event, payload):
    if event == "workflow_dispatch":
        requested = [key for key, value in payload.get("inputs", {}).items() if value == "true"]
    elif event == "push":
        message = (payload.get("head_commit") or {}).get("message", "")
        trailers = re.findall(r"^Long-Tests:(.*)$", message, re.MULTILINE | re.IGNORECASE)
        if not trailers:
            return []
        if len(trailers) != 1:
            raise ValueError("Use one Long-Tests: line with comma-separated names.")
        requested = [name.strip() for name in trailers[0].split(",")]
    else:
        return []
    if set(requested) - GROUPS:
        raise ValueError("Invalid long test. Choose from: " + ", ".join(sorted(GROUPS)))
    return sorted(set(requested))


if __name__ == "__main__":
    payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    selected = select(os.environ["GITHUB_EVENT_NAME"], payload)
    routes = [WSL[name] for name in selected if name in WSL]
    print("Long tests:", ", ".join(selected) or "none")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print("selected=" + json.dumps(selected), file=output)
        print("routes=" + json.dumps(routes), file=output)