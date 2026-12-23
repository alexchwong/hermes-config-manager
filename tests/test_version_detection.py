import base64
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import official_desktop_inputs
from hcm import desktop_client, inventory, models, vendor, versions


class VersionTest(unittest.TestCase):
    @patch("hcm.versions.platform.machine", return_value="x86_64")
    @patch("hcm.versions.fetch")
    def test_linux_desktop_discovery_uses_only_the_vendor_feed(self, fetch, machine):
        path = "/releases/tag/rc.2-v3.7.1/HermesBundled-3.7.1-linux-x86_64.AppImage"
        digest = base64.b64encode(bytes(64)).decode("ascii")
        feed = f"version: 3.7.1\nfiles:\n- url: {path}\n  sha512: {digest}\n  size: 40\npath: {path}\nsha512: {digest}\n"
        fetch.return_value = feed
        self.assertEqual(versions.linux_desktop_release(), {
            "version": "3.7.1", "architecture": "x86_64", "size": 40, "sha512": digest,
            "url": f"https://{versions.HERMES_ASSETS}{path}",
        })
        wrapped = (feed.replace("- url:", "  - url:").replace("  sha512: ", "    sha512:\n      ")
                   .replace("  size:", "    size:").replace("\nsha512: ", "\nsha512:\n  "))
        fetch.assert_called_once_with("hermes-assets.nousresearch.com", "/releases/linux/stable/stable-linux.yml")
        fetch.reset_mock()
        machine.return_value = "aarch64"
        fetch.return_value = wrapped.replace("x86_64", "arm64")
        arm = versions.linux_desktop_release()
        self.assertEqual((arm["architecture"], arm["sha512"]), ("arm64", digest))
        fetch.assert_called_once_with("hermes-assets.nousresearch.com", "/releases/linux/stable/stable-linux-arm64.yml")
        machine.return_value = "x86_64"
        for different in (feed.replace("rc.2", "rc.3", 1), feed.replace("version: 3.7.1", "version: 3.7.0"),
                          feed.replace("3.7.1", "3.7.1-beta"), feed.replace("x86_64", "arm64"),
                          feed.replace(path, "https://example.org" + path), feed.replace("rc.2-v3.7.1", ".."),
                          feed.replace("size: 40", "size: 0"), feed.replace("size: 40", "size: 2147483649"),
                          feed.replace(digest, "AAAA"), feed.replace(digest, "!" * 88),
                          feed + "version: 3.7.1\n", feed.replace("files:\n", f"files:\n- url: {path}\n")):
            fetch.return_value = different
            with self.subTest(feed=different), self.assertRaises(ValueError):
                versions.linux_desktop_release()

    @patch("platform.system", return_value="Linux")
    @patch("platform.machine", return_value="x86_64")
    def test_linux_staging_and_install_recheck_only_the_vendor_feed(self, machine, system):
        data = b"synthetic AppImage"
        digest = base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")
        path = "/releases/tag/rc.2-v3.7.1/HermesBundled-3.7.1-linux-x86_64.AppImage"
        feed = (f"version: 3.7.1\nfiles:\n- url: {path}\n  sha512: {digest}\n  size: {len(data)}\n"
                f"path: {path}\nsha512: {digest}\n")
        url = "https://hermes-assets.nousresearch.com" + path
        head = io.BytesIO()
        head.url, head.headers = url, {"Content-Length": str(len(data))}
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            source, metadata, result = state / "app", state / "metadata", state / "result"
            with (patch("sys.argv", ["probe", "--verify-linux", str(source), "--metadata", str(metadata)]),
                  patch.object(official_desktop_inputs, "request", side_effect=[io.BytesIO(data), head]) as request,
                  patch.object(versions, "fetch", side_effect=[feed, feed.replace("rc.2", "rc.3")]) as fetch):
                official_desktop_inputs.main()
                self.assertEqual(source.read_bytes(), data)
                plan = {"source": str(source), "release": json.loads(metadata.read_text())}
                desktop_client.install_package(state, plan, result)
            self.assertEqual(request.call_args_list, [call(url), call(url, method="HEAD")])
            self.assertEqual(fetch.call_args_list, [call("hermes-assets.nousresearch.com",
                                                         "/releases/linux/stable/stable-linux.yml")] * 2)
            outcome = json.loads(result.read_text())
            self.assertEqual(outcome["status"], "failed")
            self.assertIn("changed after review", outcome["message"])
            self.assertFalse((state / "desktop-packages").exists())

    def test_stamp_and_legacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "hermes_cli").mkdir()
            (root / "hermes_cli/__init__.py").write_text('raise Exception()\n__version__ = "1.2.3"\n')
            self.assertEqual(versions.hermes_version(root), "1.2.3")
            stamp = root / "install-stamp.json"
            stamp.write_text('{"baseVersion":"1.2.4"}')
            self.assertEqual(versions.hermes_version(root), "1.2.4")
            for value in ("0.0.0", "1.2.4-beta", None):
                stamp.write_text(json.dumps({"baseVersion": value}))
                self.assertIsNone(versions.hermes_version(root))

    @patch("hcm.versions.platform.machine", return_value="x86_64")
    @patch("hcm.versions.fetch")
    def test_release_sources(self, fetch, machine):
        fetch.return_value = "https://installers.lmstudio.ai/linux/x64/0.4.31-10/LM-Studio-0.4.31-10-x64.AppImage"
        self.assertEqual(versions.check("studio", "0.4.31-9")["status"], "Newer version available")
        fetch.assert_called_once_with("lmstudio.ai", "/download/latest/linux/x64", "HEAD")
        self.assertEqual(versions.check("studio", "0.4.31")["status"], "Comparison unavailable")
        fetch.return_value = fetch.return_value.replace("x64.AppImage", "arm64.AppImage")
        self.assertIsNone(versions.latest("studio"))
        installer = SimpleNamespace(stdout=b'#!/bin/bash\nAPP_NAME="llmster"\nAPP_VERSION="0.1.5-1"\n')
        with patch.object(versions.subprocess, "run", return_value=installer):
            self.assertEqual(versions.check("llm", "0.1.5-1")["status"], "Up to date")
            installer.stdout += b'APP_VERSION="0.1.5-2"\n'
            self.assertIsNone(versions.latest("llm"))
        fetch.return_value = '{"tag_name":"v1.2.9","draft":false,"prerelease":false}'
        self.assertEqual(versions.check("hermes", "1.2.10")["status"], "Installed version is newer")
        self.assertEqual(versions.check("hermes", None)["status"], "Installed version unknown")
        fetch.return_value = fetch.return_value.replace("false", "true")
        self.assertIsNone(versions.latest("hermes"))
        fetch.side_effect = TimeoutError
        self.assertEqual(versions.check("hermes", "1.1.1")["status"], "Check unavailable")
        with self.assertRaises(ValueError):
            versions.check("arbitrary", None)


class ConfigureTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    @patch("hcm.models.query")
    def test_listener(self, query):
        proc = self.home / "proc"
        process = proc / "123"
        process.mkdir(parents=True)
        (process / "stat").write_text("123 (test)" + " 1" * 20)
        runtime = self.home / ".lmstudio/llmster/0.1.5-1/llmster"
        runtime.parent.mkdir(parents=True)
        runtime.touch()
        (process / "exe").symlink_to(runtime)
        line = 'LISTEN 0 512 127.0.0.1:1234 0.0.0.0:* users:(("llmster",pid=123,fd=1))'
        query.return_value = line
        self.assertIsNotNone(models.listener_identity(self.home, proc))
        for value in (None, line + "\n" + line, line.replace("127.0.0.1", "0.0.0.0")):
            query.return_value = value
            self.assertIsNone(models.listener_identity(self.home, proc))
        query.return_value = line
        (process / "exe").unlink()
        (process / "exe").symlink_to(process / "stat")
        self.assertIsNone(models.listener_identity(self.home, proc))

    @patch("hcm.models.listener_identity")
    @patch("hcm.models.request")
    def test_detection(self, request, listener):
        listener.return_value = None
        self.assertFalse(models.detect(self.home)["models"])
        request.assert_not_called()
        listener.return_value = (1, "fixture", 10)
        profile = self.home / ".hermes/config.yaml"
        profile.parent.mkdir()
        profile.write_text(json.dumps({"model": {"default": "foo", "provider": "lmstudio", "max_tokens": 512,
                                                "base_url": "http://127.0.0.1:1234/v1", "context_length": 8192}}))
        instance = {"config": {"context_length": 4096, "offload_kv_cache_to_gpu": True}}
        row = {"key": "foo", "type": "llm", "loaded_instances": [instance], "max_context_length": 32768}
        request.return_value = {"models": [None, {"type": "embedding", "key": "bar"}, row]}
        model, = models.detect(self.home)["models"]
        request.assert_called_once_with("/api/v1/models")
        self.assertEqual((model["maximum"], model["loaded"], model["kv"], model["gpu"]), (32768, 4096, True, None))
        self.assertEqual(model["profileContext"], 8192)
        self.assertNotIn("profileOutput", model)
        instance["config"]["gpu_offload"] = 0.5
        self.assertEqual(models.model_details(row)["gpu"], "50% (partial)")
        row["loaded_instances"].append(instance)
        self.assertIsNone(models.model_details(row)["loaded"])
        self.assertIsNone(models.model_details(row)["gpu"])
        listener.side_effect = [1, 2]
        self.assertFalse(models.detect(self.home)["models"])

    @patch("hcm.models.cli_inventory")
    @patch("hcm.models.cli", return_value="/verified/lms")
    @patch("hcm.models.listener_identity", return_value=(1, "fixture", 10))
    @patch("hcm.models.request", side_effect=models.ModelAuthenticationRequired)
    def test_protected_detection_uses_the_local_cli_without_a_token(self, request, listener, cli, inventory):
        model = {"modelKey": "foo", "format": "gguf", "type": "llm", "maxContextLength": 32768}
        inventory.side_effect = [[model], [{**model, "contextLength": 4096, "parallel": 1}]]
        found, = models.detect(self.home)["models"]
        self.assertEqual((found["loaded"], found["maximum"], found["parallel"]), (4096, 32768, 1))
        request.assert_called_once_with("/api/v1/models")

    @patch("hcm.models.query", return_value="inactive")
    @patch("hcm.models.listener_identity", return_value=(1, "fixture", 10))
    @patch("hcm.models.maximum_context")
    def test_context_validation(self, maximum, listener, query):
        entry = dict(action="configure", source="native", model="foo", context=4096, gpu="off")
        maximum.return_value = 2048
        with self.assertRaisesRegex(ValueError, "2048 tokens"):
            models.preview(self.home, self.home, "Ubuntu", entry)
        maximum.return_value = None
        self.assertEqual(models.preview(self.home, self.home, "Ubuntu", entry)["entry"]["context"], 4096)


class UpgradeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def test_studio_pins_release_and_checksum_and_never_overwrites(self):
        previous = self.home / "LM-Studio-0.4.30-2-x64.AppImage"
        previous.write_bytes(b"keep me")
        artifact = "/linux/x64/0.4.31-1/LM-Studio-0.4.31-1-x64.AppImage"
        record = self.home / "record.json"
        with patch.object(inventory, "studio_paths", return_value=[previous]), \
             patch.object(versions, "studio_release", return_value=("0.4.31-1", artifact)), \
             patch.object(versions, "fetch", return_value="a" * 128) as fetch:
            plan = versions.studio_plan(self.home, "0.4.31-1")
            destination = Path(plan["path"])
            with patch.object(versions, "download_appimage", return_value="b" * 128) as download:
                fetch.return_value = "b" * 128
                versions.apply_studio(self.home, plan, record)
                download.assert_not_called()
                fetch.return_value = "a" * 128
                versions.apply_studio(self.home, plan, record)
                self.assertIn("failed checksum", json.loads(record.read_text())["message"])
                self.assertFalse(destination.exists())

                def succeed(path, stream, record):
                    stream.write(b"new appimage")
                    return "a" * 128

                download.side_effect = succeed
                versions.apply_studio(self.home, plan, record)
                self.assertEqual(json.loads(record.read_text())["status"], "verified")
                self.assertEqual(destination.read_bytes(), b"new appimage")
                self.assertEqual(previous.read_bytes(), b"keep me")
                with self.assertRaisesRegex(ValueError, "already exists"):
                    versions.studio_plan(self.home, "0.4.31-1")

    def test_llmster_drift_aborts_before_pause_and_install_failure_restores(self):
        script = b'#!/bin/sh\nAPP_NAME="llmster"\nAPP_VERSION="0.1.6-1"\n'
        with patch.object(models, "upgrade_layout", return_value="/fixture/lms"), \
             patch.object(models, "managed_runtime", return_value="0.1.5-1"), \
             patch.object(models, "update_script", return_value=script) as fetch, \
             patch.object(models, "query", side_effect=lambda args: "installed" if "dpkg-query" in args[0]
                          else "active" if args[-1] == models.TIMER else "inactive"), \
             patch.object(models, "daemon_identity", return_value=None), \
             patch.object(models, "call") as call, \
             patch.object(models, "replace_runtime", side_effect=ValueError("Fixture install failed")) as run:
            plan = models.installer_plan(self.home, self.home, "Ubuntu", "update", "native", "0.1.6-1")
            fetch.return_value += b"# updated script\n"
            with self.assertRaisesRegex(ValueError, "changed after preview"):
                models.apply_installer(self.home, self.home, "Ubuntu", plan)
            call.assert_not_called()
            run.assert_not_called()
            fetch.return_value = script
            with self.assertRaisesRegex(ValueError, "previous service state was restored"):
                models.apply_installer(self.home, self.home, "Ubuntu", plan)
            self.assertEqual(run.call_args.args, (self.home, self.home, plan, script))
            self.assertEqual(call.call_args.args[0], [*models.USER_SYSTEMCTL, "start", models.TIMER])

    def test_studio_trash_checks_runtime_and_identity(self):
        image = self.home / "LM-Studio-0.4.31-1-x64.AppImage"
        image.write_bytes(b"original")
        image.chmod(0o700)
        with patch.object(inventory, "studio_paths", return_value=[image]), \
             patch.object(inventory, "inference_runtime", return_value={"studio": {"runtime": "running"}}) as runtime, \
             patch.object(versions.Path, "is_file", return_value=True):
            with self.assertRaisesRegex(ValueError, "Close LM Studio"):
                versions.studio_remove_plan(self.home, str(image))
            runtime.return_value["studio"]["runtime"] = "stopped"
            plan = versions.studio_remove_plan(self.home, str(image))
            image.write_bytes(b"changed file")
            with patch.object(versions.subprocess, "run") as trash:
                with self.assertRaisesRegex(ValueError, "changed"):
                    versions.apply_studio_remove(self.home, plan)
                trash.assert_not_called()
                plan = versions.studio_remove_plan(self.home, str(image))
                def move(*args, **kwargs):
                    image.rename(self.home / "trashed")
                    return type("Result", (), {"returncode": 0})()
                trash.side_effect = move
                self.assertEqual(versions.apply_studio_remove(self.home, plan)["status"], "verified")
                self.assertEqual((self.home / "trashed").read_bytes(), b"changed file")

    def test_llmster_replacement_failure_restores_runtime_and_cli(self):
        root = self.home / ".lmstudio"
        old = root / "llmster/0.1.5-1"
        old.mkdir(parents=True)
        binary = root / "bin/lms"
        binary.parent.mkdir()
        binary.write_bytes(b"old CLI")
        (old / "llmster").write_bytes(b"old runtime")
        unrelated = root / "models"
        unrelated.touch()
        new = old.with_name("0.1.6-1")

        def install(*args):
            binary.write_bytes(b"new CLI")
            (old / "llmster").unlink()
            new.mkdir()
            (new / "llmster").touch()

        for stage in ("installer", "verification", "restart", "success"):
            with self.subTest(stage=stage):
                def run(*args, record=None):
                    install(*args)
                    if stage == "installer":
                        raise ValueError("installer failed")
                    if stage == "verification":
                        (new / "llmster").unlink()

                verify = Mock(side_effect=ValueError("could not restart") if stage == "restart" else None)
                pause = Mock()
                plan = {"binary": str(binary), "installedVersion": old.name, "targetVersion": new.name}
                with patch.object(models, "run_installer", side_effect=run):
                    if stage == "success":
                        models.replace_runtime(self.home, self.home, plan, b"fixture", verify_services=verify, pause_services=pause)
                        verify.assert_called_once_with()
                        pause.assert_not_called()
                        self.assertTrue((new / "llmster").exists())
                    else:
                        with self.assertRaisesRegex(ValueError, "previous runtime and CLI were restored"):
                            models.replace_runtime(self.home, self.home, plan, b"fixture", verify_services=verify, pause_services=pause)
                        self.assertEqual(pause.call_count, int(stage == "restart"))
                        self.assertEqual(binary.read_bytes(), b"old CLI")
                        self.assertEqual((old / "llmster").read_bytes(), b"old runtime")
                        self.assertFalse(new.exists())
                self.assertTrue(unrelated.exists())

    def test_studio_private_group_destination_and_trash_eligibility(self):
        group, owner = "app-owner", SimpleNamespace(pw_name="app-owner", pw_uid=os.getuid(), pw_gid=os.getgid())
        applications = self.home / "Applications"
        applications.mkdir()
        applications.chmod(0o775)
        image = applications / "LM-Studio-0.4.31-1-x64.AppImage"
        image.touch()
        image.chmod(0o755)
        with patch.object(versions.pwd, "getpwuid", return_value=owner), \
             patch.object(versions.pwd, "getpwall", return_value=[owner]) as accounts, \
             patch.object(versions.grp, "getgrgid", return_value=SimpleNamespace(gr_name=group, gr_mem=[])) as groups, \
             patch.object(versions.os, "getxattr", side_effect=OSError(errno.ENODATA, "no ACL")) as acl:
            self.assertEqual(versions.upgrade_directory(self.home), applications)
            self.assertIsNotNone(versions.studio_copy(self.home, str(image)))
            accounts.return_value = [owner, SimpleNamespace(pw_name="other", pw_uid=os.getuid() + 1, pw_gid=os.getgid())]
            with self.assertRaisesRegex(ValueError, "shared or unverified group"):
                versions.upgrade_directory(self.home)
            self.assertIsNone(versions.studio_copy(self.home, str(image)))
            accounts.return_value = [owner]
            groups.return_value.gr_mem = ["other"]
            with self.assertRaisesRegex(ValueError, "shared or unverified group"):
                versions.upgrade_directory(self.home)
            groups.return_value.gr_mem = []
            acl.side_effect = None
            acl.return_value = b"extended ACL"
            with self.assertRaisesRegex(ValueError, "access ACL"):
                versions.upgrade_directory(self.home)
        applications.chmod(0o777)
        with self.assertRaisesRegex(ValueError, "writable by other users"):
            versions.upgrade_directory(self.home)
        applications.rename(self.home / "Elsewhere")
        applications.symlink_to(self.home / "Elsewhere", target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            versions.upgrade_directory(self.home)
        self.assertIsNone(versions.studio_copy(self.home, str(image)))

    def test_hermes_preview_uses_plain_update_and_warns_about_local_changes(self):
        with patch.object(vendor, "upgrade_checkout", return_value=(self.home / "hermes", self.home, "head", [1], True)), \
             patch.object(vendor, "upgrade_terminal", return_value=["/usr/bin/ptyxis", "--standalone", "--"]), \
             patch.object(versions, "hermes_version", return_value="1.0.4"), \
             patch.object(versions, "latest", return_value="1.0.6"):
            plan = vendor.upgrade_plan(self.home, "1.0.6")
            self.assertEqual(plan["argv"][1:], ["update"])
            self.assertIn("local changes", plan["warning"])
            with self.assertRaisesRegex(ValueError, "changed"):
                vendor.upgrade_plan(self.home, "1.0.5")

    def test_hermes_prefers_ptyxis_with_no_xterm(self):
        with patch.object(vendor.os.path, "realpath", return_value="/usr/bin/ptyxis"), \
             patch.object(vendor.Path, "is_file", autospec=True, side_effect=lambda p: p.name == "ptyxis"), \
             patch.object(vendor.os, "access", return_value=True):
            self.assertEqual(vendor.upgrade_terminal()[0], "/usr/bin/ptyxis")

    def test_hermes_terminal_tracks_child_exit_not_terminal_exit(self):
        with patch.object(vendor.time, "sleep"):
            # Execute the real wrapper without a GUI or vendor command.
            self.assertEqual(vendor.run_upgrade_terminal(self.home, [], ["/bin/sh", "-c", "exit 7"], {}, self.home), 7)
            self.assertIsNone(vendor.run_upgrade_terminal(self.home, ["/bin/true"], ["/bin/false"], {}, self.home))

    def test_hermes_update_outcomes(self):
        record = self.home / "result.json"
        plan = {"path": str(self.home), "installedVersion": "1.0.4", "stableReleaseSeen": "1.0.6",
                "terminal": [], "argv": [str(self.home / "hermes"), "update"]}
        for exit_status, observed, expected in ((0, "1.0.7", "verified"), (0, "1.0.4", "unchanged"),
                                                 (0, None, "failed"), (1, "1.0.4", "failed"),
                                                 (130, "1.0.4", "interrupted"), (None, "1.0.4", "interrupted")):
            with self.subTest(exit_status=exit_status, observed=observed), \
                 patch.object(vendor, "local_upgrade_plan", return_value=plan), \
                 patch.object(vendor, "run_upgrade_terminal", return_value=exit_status), \
                 patch.object(versions, "hermes_version", return_value=observed):
                vendor.upgrade(self.home, plan, record)
                self.assertEqual(json.loads(record.read_text())["status"], expected)

    def test_docker_reports_baseline_without_a_vendor_lookup(self):
        for api, expected in (("1.43", "Below API baseline"), ("1.44", "Meets API baseline"),
                              ("1.100", "Meets API baseline"), ("", "Cannot verify"), ("unknown", "Cannot verify")):
            self.assertEqual(inventory.docker_compatibility(api), expected)
