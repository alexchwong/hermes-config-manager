"""Read the checked-out push, never an interpolated event message."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

REPOSITORY = "alexchwong/hermes-container-manager"
BRANCH = "refs/heads/devel"
PARTS = ("files", "upgrade-maintenance", "restore-reinstall", "deletion-recovery", "desktop", "recovery")
RECOVERY = ("writer-recovery", "cloud-recovery", "model-routing", "server-moves", "cloud-routing", "assignment-recovery")
RECOVERY_PARTS = {"installed-ubuntu": RECOVERY, "installed-wsl": RECOVERY + ("windows-relay", "windows-servers")}
MATRICES = {job: PARTS + parts for job, parts in RECOVERY_PARTS.items()}
MATRICES["installed-wsl"] += ("windows-startup",)
MATRICES["sudo-policy"] = ("24.04", "26.04")
LONG = {"browser", "worker", "desktop", "ubuntu-installers", "wsl-installers", "ubuntu-popup",
        "ssh-activation", "legacy-gateway-removal"} | {
    f"{job}:{part}" for job, parts in MATRICES.items() for part in parts}
PROVIDERS = {job for provider in ("studio", "ollama", "llama-cpp")
             for job in ("linux-" + provider, "windows-" + provider + "-wsl")}
REQUESTS = {"HCM-Long": LONG, "HCM-Providers": PROVIDERS}
RESERVED = re.compile(rb"(?i)^\s*hcm[-_ ]*(?:long|providers?)\b")


def git(*args, data=None):
    return subprocess.run(["git", *args], input=data, stdout=subprocess.PIPE, check=True).stdout


def parse(message):
    paragraphs = re.split(rb"\r?\n[ \t]*\r?\n", message.rstrip(b"\r\n"))
    if len(paragraphs) < 2:
        return []
    lines = paragraphs[-1].splitlines()
    reserved = [line for line in lines if RESERVED.match(line)]
    if not reserved:
        return []
    parsed = git("interpret-trailers", "--parse", data=message).splitlines()
    if len(reserved) != 1 or [line for line in parsed if RESERVED.match(line)] != reserved:
        raise ValueError("Malformed, repeated or mixed HCM trailers")
    key, sep, value = reserved[0].decode("ascii").partition(": ")
    ids = value.split(",")
    if not sep or key not in REQUESTS or len(set(ids)) != len(ids) or not set(ids) <= REQUESTS[key]:
        raise ValueError("Invalid HCM job selection")
    for job, parts in RECOVERY_PARTS.items():
        if f"{job}:recovery" in ids and any(f"{job}:{part}" in ids for part in parts):
            raise ValueError("Select recovery or individual recovery parts on each host, not both")
    if "installed-wsl:files" in ids and "installed-wsl:windows-startup" in ids:
        raise ValueError("WSL files already includes Windows startup")
    return ids


def selection(event, repo, ref, sha):
    if (event, repo, ref) != ("push", REPOSITORY, BRANCH):
        return []
    if not re.fullmatch("[a-f0-9]{40}", sha) or git("rev-parse", "HEAD").strip().decode() != sha:
        raise ValueError("Checkout does not match the event")
    return parse(git("cat-file", "commit", sha).split(b"\n\n", 1)[1])


def current(sha):
    return git("ls-remote", "--exit-code", "origin", BRANCH).split() == [sha.encode(), BRANCH.encode()]


def output(ids):
    result = {"jobs": [job for job in ids if ":" not in job]}
    for job in MATRICES:
        result[job] = []
        for name in ids:
            group, _, part = name.partition(":")
            if group == job:
                if part == "recovery":
                    result[job].extend(RECOVERY_PARTS[job])
                else:
                    result[job].append(part)
                    if name == "installed-wsl:files":
                        result[job].append("windows-startup")
    return json.dumps(result, separators=(",", ":"))


if __name__ == "__main__":
    sha = os.environ["GITHUB_SHA"]
    if sys.argv[1:] == ["--check-head"]:
        if not current(sha):
            sys.exit("Superseded devel candidate")
    else:
        ids = selection(os.environ["GITHUB_EVENT_NAME"], os.environ["GITHUB_REPOSITORY"],
                        os.environ["GITHUB_REF"], sha)
        if ids and not current(sha):
            sys.exit("Superseded devel selection")
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
            print("request=" + (output(ids) if ids else ""), file=stream)
