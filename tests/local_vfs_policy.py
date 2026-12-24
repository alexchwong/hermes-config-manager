"""Local supplemental probe only. Installed tests and CI require the original image digest."""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile

from hcm.managed_runtime import platform_image
from image_storage import GIB, preflight
from pinned_cloud_policy import check_paths, check_providers


def probe(filesystem, config):
    # VFS copies every preceding layer. Import one merged root for this disposable probe only.
    # Never tag as the official image, change a daemon setting, or delete another image.
    changes = ["WORKDIR " + config["WorkingDir"], *("ENV " + item for item in config["Env"]),
               "LABEL hcm.disposable=" + secrets.token_hex(16)]
    args = [arg for change in changes for arg in ("--change", change)]
    image = subprocess.check_output(["docker", "image", "import", *args, str(filesystem)], text=True).strip()
    try:
        print(f"Local diagnostic only. Merged copy {image} from {platform_image()}", flush=True)
        check_paths(image, timeout=600)
        check_providers(image, reuse=True)
    finally:
        subprocess.run(["docker", "image", "rm", image], check=True)


def main():
    if os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"):
        raise SystemExit("CI requires the original pinned image.")
    preflight(local_copy=True)
    source = platform_image().replace("docker.io/", "registry-1.docker.io/", 1)
    with tempfile.TemporaryDirectory() as directory:
        if shutil.disk_usage(directory).free < 6 * GIB:
            raise SystemExit("Need at least 6 GiB of temporary storage for the merged filesystem.")
        filesystem = Path(directory) / "rootfs.tar"
        config = json.loads(subprocess.check_output(["crane", "config", source]))["config"]
        subprocess.run(["crane", "export", source, str(filesystem)], check=True)
        probe(filesystem, config)


if __name__ == "__main__":
    main()
