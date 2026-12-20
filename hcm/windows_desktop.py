"""Portable verification of the Windows Desktop stable release receipt."""
import hashlib
import json
import re

RELEASE = r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}"
HERMES_ASSETS = "hermes-assets.nousresearch.com"


def windows_desktop_package(release, arch, read):
    """Read the package integrity record published with the official stable tag."""
    project = "/repos/NousResearch/hermes-agent"
    refused = "The Windows Desktop package could not be verified from the official stable release receipt."
    tag = release["tag_name"]
    if arch not in ("x64", "arm64") or not re.fullmatch(rf"v{RELEASE}", tag):
        raise ValueError(refused)
    ref = json.loads(read("api.github.com", project + "/git/ref/tags/" + tag))["object"]
    if ref["type"] != "tag" or not re.fullmatch(r"[a-f0-9]{40}", ref["sha"]):
        raise ValueError(refused)
    annotation = json.loads(read("api.github.com", project + "/git/tags/" + ref["sha"]))
    if annotation["tag"] != tag or annotation["object"]["type"] != "commit":
        raise ValueError(refused)
    receipt = json.loads(annotation["message"])
    version = tag.removeprefix("v")
    archive = receipt["archive"]
    if (receipt["schema"] != 1 or receipt["releaseId"] != release["id"] or receipt["version"] != version
            or receipt["commit"] != annotation["object"]["sha"] or archive != f"releases/tag/{receipt['claimTag']}/"
            or not re.fullmatch(r"releases/tag/[A-Za-z0-9.-]+/", archive)):
        raise ValueError(refused)
    data = read(HERMES_ASSETS, "/" + archive + "release-candidates.json").encode("utf-8")
    if hashlib.sha256(data).hexdigest() != receipt["candidateManifestSha256"]:
        raise ValueError(refused)
    manifest = json.loads(data)
    if (manifest["schema"], manifest["tag"], manifest["commit"], manifest["archive"]) != (
        2, tag, receipt["commit"], receipt["claimTag"],
    ):
        raise ValueError(refused)
    candidates = [item["artifact"] for item in manifest["packages"] if item["platform"] == "windows" and item["arch"] == arch]
    origin = "https://" + HERMES_ASSETS + "/" + archive
    if len(candidates) != 1:
        raise ValueError(refused)
    package = candidates[0]
    if (not re.fullmatch(re.escape(origin) + r"[A-Za-z0-9.-]+\.msixbundle", package["url"])
            or not re.fullmatch(r"[a-f0-9]{64}", package["sha256"])):
        raise ValueError(refused)
    return {"version": version, "architecture": arch, "url": package["url"], "sha256": package["sha256"]}
