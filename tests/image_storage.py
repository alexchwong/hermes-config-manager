"""Guard disposable Docker hosts before pulling the pinned, many-layer Hermes image."""
from pathlib import Path
import shutil
import subprocess
import sys


GIB = 1024**3


def check(driver, free, *, cached=False, local_copy=False):
    if driver == "vfs" and not local_copy:
        raise RuntimeError("Docker VFS copies whole layers and writable containers. Use a disposable overlay2 or "
                           "overlayfs runner for installed tests. For local policy diagnostics only, see tests/README.md.")
    # Reserve unpacking space as well as headroom for test data. These are test budgets.
    minimum = 20 if local_copy else 3 if cached else 9
    if free < minimum * GIB:
        raise RuntimeError(f"Need at least {minimum} GiB free for this test. Use a larger disposable Docker host.")


def preflight(*, local_copy=False):
    from hcm.managed_runtime import IMAGE

    driver, root = subprocess.check_output(
        ["docker", "info", "--format", "{{.Driver}} {{.DockerRootDir}}"], text=True).strip().split(" ", 1)
    if not Path(root).is_absolute():
        raise RuntimeError("Cannot identify the Docker storage location.")
    try:
        free = shutil.disk_usage(root).free
    except PermissionError:
        # A rootless daemon may own an inaccessible private subdirectory on a shared mount.
        mounts = [Path(line.split()[4]) for line in Path("/proc/self/mountinfo").read_text().splitlines()]
        free = shutil.disk_usage(max((path for path in mounts if Path(root).is_relative_to(path)),
                                     key=lambda path: len(path.parts))).free
    cached = subprocess.run(["docker", "image", "inspect", IMAGE], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL).returncode == 0
    print(f"Docker driver {driver}, {free / GIB:.1f} GiB free, pinned image present={cached}", flush=True)
    check(driver, free, cached=cached, local_copy=local_copy)


if __name__ == "__main__":
    try:
        preflight()
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"Docker storage preflight failed. {error}")
