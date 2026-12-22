"""Select only explicitly requested long tests; never evaluate commit text as code."""
import json
import os
from pathlib import Path
import re


GROUPS = {
    "browser", "worker", "desktop", "installed-ubuntu", "installed-wsl",
    "linux-llmster", "linux-studio", "windows-llmster", "windows-vendors-wsl",
}
PARTS = ("files", "lifecycle", "desktop", "recovery")
INSTALLED = ("installed-ubuntu", "installed-wsl")
CHOICES = GROUPS | {f"{group}/{part}" for group in INSTALLED for part in PARTS}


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
    if set(requested) - CHOICES:
        raise ValueError("Invalid long test. Choose from: " + ", ".join(sorted(CHOICES)))
    return sorted(set(requested))


def matrix(selected, group):
    """A whole group runs every part. A part name runs only that part."""
    return [part for part in PARTS if group in selected or f"{group}/{part}" in selected]


if __name__ == "__main__":
    payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    selected = select(os.environ["GITHUB_EVENT_NAME"], payload)
    ubuntu, wsl = (matrix(selected, group) for group in INSTALLED)
    if "windows-vendors-wsl" in selected:
        wsl.append("vendors")
    print("Long tests:", ", ".join(selected) or "none")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print("selected=" + json.dumps(selected), file=output)
        print("ubuntu=" + json.dumps(ubuntu), file=output)
        print("wsl=" + json.dumps(wsl), file=output)
