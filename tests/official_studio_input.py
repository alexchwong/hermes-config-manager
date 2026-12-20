"""Verify the actual vendor package using the same release and checks as HCM."""
from pathlib import Path
import re
import sys
import tempfile

from hcm import versions


def verify_package(directory):
    release, artifact = versions.studio_release()
    if release is None or artifact is None:
        raise SystemExit("The official LM Studio Linux download did not provide a supported release URL.")
    checksum = versions.fetch(versions.STUDIO_HOST, artifact + ".sha512").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{128}", checksum):
        raise SystemExit("The official LM Studio AppImage checksum was unavailable.")
    package = directory / Path(artifact).name
    with package.open("xb") as output:
        digest = versions.download_appimage(artifact, output)
    assert digest == checksum, "The official LM Studio AppImage did not match the vendor checksum."
    assert package.stat().st_size > 100_000_000
    with package.open("rb") as source:
        assert source.read(4) == b"\x7fELF"
    package.chmod(0o700)
    print(f"PASS the official LM Studio {release} Linux package matches the publisher checksum ({package.stat().st_size} bytes).")
    return package


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="hcm-studio-", dir=sys.argv[1]) as staged:
        verify_package(Path(staged))
