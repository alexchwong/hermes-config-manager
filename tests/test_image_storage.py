"""Exercise the storage guard without pulling, pruning or changing a Docker daemon."""
import unittest
from unittest.mock import patch

from image_storage import GIB, check, preflight


class ImageStorageTest(unittest.TestCase):
    def test_rejects_vfs_even_on_a_cache_hit(self):
        for cached in (False, True):
            with self.assertRaisesRegex(RuntimeError, "VFS"):
                check("vfs", 32 * GIB, cached=cached)
        check("vfs", 32 * GIB, local_copy=True)
        with self.assertRaisesRegex(RuntimeError, "20 GiB"):
            check("vfs", 19 * GIB, local_copy=True)

    def test_overlay_budget_includes_unpack_and_fixture_space(self):
        for driver in ("overlay2", "overlayfs"):
            for cached, budget in ((False, 9), (True, 3)):
                check(driver, budget * GIB, cached=cached)
                with self.assertRaisesRegex(RuntimeError, "larger disposable"):
                    check(driver, budget * GIB - 1, cached=cached)

    def test_standalone_wsl_trial_checks_before_download(self):
        from f1_trial import check_image_storage

        with patch("f1_trial.run", return_value="vfs /var/lib/docker"), self.assertRaises(SystemExit):
            check_image_storage()
        with patch("f1_trial.run", return_value="overlay2 /var/lib/docker"), patch("f1_trial.shutil.disk_usage") as space:
            space.return_value.free = 9 * GIB - 1
            with self.assertRaises(SystemExit):
                check_image_storage()
            space.return_value.free += 1
            check_image_storage()

    def test_guard_never_pulls_and_only_inspects_approved_digest(self):
        from hcm.managed_runtime import IMAGE

        with (patch("image_storage.subprocess.check_output", return_value="overlay2 /var/lib/docker\n"),
              patch("image_storage.shutil.disk_usage") as space,
              patch("image_storage.subprocess.run") as docker):
            docker.return_value.returncode = 1
            space.return_value.free = GIB
            with self.assertRaises(RuntimeError):
                preflight()
            docker.assert_called_once()
            self.assertEqual(docker.call_args.args[0], ["docker", "image", "inspect", IMAGE])
            space.assert_called_once_with("/var/lib/docker")
