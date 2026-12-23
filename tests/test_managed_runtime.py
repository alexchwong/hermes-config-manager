from copy import deepcopy
from io import BytesIO
import tarfile
import unittest
from unittest.mock import patch

from hcm.managed_runtime import (
    GATEWAY, POLICY, LABEL, RuntimeRefused, ManagedDocker, ROLES, VOLUMES,
    installed_agent_version, platform_image, role_environment,
)


class RuntimeInspectionTest(unittest.TestCase):
    def test_move_checks_writer_identity_before_releasing_a_pause(self):
        runtime = ManagedDocker(1000, "1" * 32)
        state = {"Pid": 0, "StartedAt": "first", "Running": False, "Paused": False}
        with patch.object(runtime, "image", return_value="image"), \
             patch.object(runtime, "role", return_value={"State": state, "Id": "local"}), \
             patch("hcm.managed_runtime.run_engine") as engine:
            with runtime.stop_writers("safe") as writer:
                self.assertEqual(writer, "stopped")
            with self.assertRaises(RuntimeRefused), runtime.stop_writers("safe"):
                state.update(Running=True, Pid=1)
            state["Paused"] = True
            with self.assertRaises(RuntimeRefused), runtime.stop_writers("safe"):
                self.fail("Entered a foreign pause")
            engine.assert_not_called()
            state["Paused"] = False
            engine.side_effect = lambda action, *args, **kwargs: state.update(Paused=action == "pause")
            with self.assertRaises(RuntimeRefused), runtime.stop_writers("safe"):
                state.update(StartedAt="replacement")
            engine.assert_called_once_with("pause", "local", timeout=10)

    def test_installed_version_falls_back_to_reviewed_container_metadata(self):
        container = {"Image": "fixture-image", "Id": "fixture-container"}
        archive = BytesIO()
        metadata = b'{"baseVersion":"10.2.5","commit":"' + b"a" * 40 + b'"}'
        with tarfile.open(fileobj=archive, mode="w") as output:
            entry = tarfile.TarInfo("install-stamp.json")
            entry.size = len(metadata)
            output.addfile(entry, BytesIO(metadata))
        with patch("hcm.managed_runtime.inspect", return_value={"Config": {}}), \
             patch("hcm.managed_runtime.run_engine", return_value=archive.getvalue()) as engine:
            self.assertEqual(installed_agent_version(container), "10.2.5")
            engine.assert_called_once_with("cp", "fixture-container:/opt/hermes/install-stamp.json", "-")
            engine.return_value = b"not a metadata archive"
            self.assertIsNone(installed_agent_version(container))

    def test_role_creation_keeps_safe_and_docker_socket_out_of_cloud(self):
        controller = ManagedDocker(1000, "a" * 32)
        for role, network, volumes in (
            ("cloud", ROLES["cloud"]["network"], {"cloud-home": ("/opt/data", True), "library": ("/library", True)}),
            ("local", "none", {"local-home": ("/opt/data", True), "copy": ("/copy", False), "safe": ("/safe", True)}),
        ):
            with self.subTest(role=role), patch("hcm.managed_runtime.run_engine") as engine:
                controller.create_role(role)
                args = engine.call_args.args
                self.assertEqual(args[args.index("--network") + 1], network)
                self.assertEqual(args[args.index("--user") + 1], "10000:10000")
                mounts = {args[i + 1] for i, arg in enumerate(args) if arg == "--mount"}
                expected = {f"type=bind,src={POLICY / role},dst=/etc/hermes,readonly"}
                for name, (destination, writable) in volumes.items():
                    expected.add(f"type=volume,src={VOLUMES[name]},dst={destination},volume-nocopy"
                                 + ("" if writable else ",readonly"))
                self.assertEqual(mounts, expected)
                self.assertNotIn("--privileged", args)
                self.assertNotIn("--group-add", args)
                servers = [args[i + 1] for i, arg in enumerate(args) if arg == "--dns"]
                self.assertEqual(servers, ["9.9.9.9", "149.112.112.112"] if role == "cloud" else [])

    def test_exact_volume_scope_and_network_policy(self):
        controller = ManagedDocker(1000, "a" * 32)
        image = "sha256:" + "b" * 64
        local = ROLES["local"]
        runtime = {
            "Image": image,
            "Config": {"User": "10000:10000", "Env": ["HOME=/opt/data", "HERMES_WRITE_SAFE_ROOT=/opt/data:/safe/files"], "Entrypoint": [GATEWAY], "Cmd": ["gateway", "run"], "Labels": {LABEL: controller.installation}},
            "NetworkSettings": {"Networks": {"none": {}}},
            "HostConfig": {
                "NetworkMode": "none", "ReadonlyRootfs": True, "IpcMode": "private",
                "CapDrop": ["ALL"], "CapAdd": [], "Init": True,
                "SecurityOpt": ["no-new-privileges"], "RestartPolicy": {"Name": "no"},
                "Tmpfs": {"/run": "rw,noexec,nosuid,nodev", "/tmp": "rw,noexec,nosuid,nodev"},
                "Sysctls": {"net.ipv4.ip_unprivileged_port_start": "1024"},
            },
            "Mounts": [{"Type": "volume", "Name": VOLUMES[name], "Destination": destination,
                        "RW": write} for name, (destination, write) in local["volumes"].items()],
        }
        runtime["Mounts"].append({"Type": "bind", "Source": str(POLICY / "local"),
                                  "Destination": "/etc/hermes", "RW": False})
        with patch("hcm.managed_runtime.inspect", return_value=runtime):
            self.assertEqual(controller.role("local", image), runtime)

        alternative = deepcopy(runtime)
        manifest_id = "sha256:" + "c" * 64
        alternative["Image"] = manifest_id
        alternative["Config"]["Image"] = platform_image()
        with patch("hcm.managed_runtime.inspect", return_value=alternative), \
             patch.object(controller, "compatible_platform_image", return_value=manifest_id) as verify:
            self.assertEqual(controller.role("local", image), alternative)
            verify.assert_called_once_with(image, None)
            alternative["Config"]["Image"] = "unapproved:latest"
            with self.assertRaises(RuntimeRefused):
                controller.role("local", image)

        wrong = []
        for section, key, value in [("Config", "User", "root"), ("Config", "Env", ["HERMES_WRITE_SAFE_ROOT=/opt/data:/library/files"]), ("HostConfig", "CapAdd", ["CAP_CHOWN"]),
                                    ("Config", "Entrypoint", ["/bin/sh"]), ("HostConfig", "Init", False)]:
            modified = deepcopy(runtime)
            modified[section][key] = value
            wrong.append(modified)
        writable_copy = deepcopy(runtime)
        next(mount for mount in writable_copy["Mounts"] if mount["Destination"] == "/copy")["RW"] = True
        wrong.append(writable_copy)
        extra_network = deepcopy(runtime)
        extra_network["NetworkSettings"]["Networks"]["bridge"] = {}
        wrong.append(extra_network)
        socket_mount = deepcopy(runtime)
        socket_mount["Mounts"].append({"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/engine"})
        wrong.append(socket_mount)
        lookups = deepcopy(runtime)
        lookups["HostConfig"]["Dns"] = ["9.9.9.9", "149.112.112.112"]
        wrong.append(lookups)
        agent_socket = deepcopy(runtime)
        agent_socket["HostConfig"]["Sysctls"]["net.ipv4.ip_unprivileged_port_start"] = "0"
        wrong.append(agent_socket)
        for changed in wrong:
            with patch("hcm.managed_runtime.inspect", return_value=changed), self.assertRaises(RuntimeRefused):
                controller.role("local", image)

        cloud = deepcopy(runtime)
        cloud["Config"]["Env"] = role_environment("cloud", native=False)
        cloud["NetworkSettings"]["Networks"] = {ROLES["cloud"]["network"]: {"NetworkID": "d" * 64}}
        cloud["HostConfig"]["NetworkMode"] = ROLES["cloud"]["network"]
        cloud["Mounts"] = [{"Type": "volume", "Name": VOLUMES[name], "Destination": destination, "RW": write}
                           for name, (destination, write) in ROLES["cloud"]["volumes"].items()]
        cloud["Mounts"].append({"Type": "bind", "Source": str(POLICY / "cloud"), "Destination": "/etc/hermes", "RW": False})
        with patch("hcm.managed_runtime.inspect", side_effect=lambda kind, name: cloud if kind == "container" else {"Config": {}}), \
             patch.object(controller, "network", return_value="d" * 64):
            for servers, accepted in ((None, True), ([], True), (["9.9.9.9", "149.112.112.112"], True),
                                      (["192.168.1.1"], False), (["9.9.9.9"], False)):
                cloud["HostConfig"]["Dns"] = servers
                with self.subTest(servers=servers):
                    if accepted:
                        self.assertEqual(controller.role("cloud", image), cloud)
                    else:
                        with self.assertRaises(RuntimeRefused):
                            controller.role("cloud", image)


class FolderAssignmentTest(unittest.TestCase):
    def test_empty_folders_preserve_documents_and_refuse_profile_reuse(self):
        from contextlib import nullcontext
        import os
        from pathlib import Path
        import tempfile
        from hcm.store_files import DIRECTORY, StoreFiles

        runtime = ManagedDocker(1000, "a" * 32)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            homes = {}
            for role in ("cloud", "local"):
                home = root / (role + "-home")
                homes[role + "-home"] = home
                for name in ("one", "two"):
                    (home / "profiles" / name).mkdir(parents=True, exist_ok=True)
            stores = {}
            opened = []
            for key in ("library", "safe"):
                files, stage = root / key, root / (key + "-stage")
                files.mkdir(mode=0o700)
                stage.mkdir(mode=0o700)
                handles = os.open(files, DIRECTORY), os.open(stage, DIRECTORY)
                opened.extend(handles)
                stores[key] = StoreFiles(*handles)
            records = {}
            try:
                with patch("hcm.managed_runtime.verify_daemon", return_value=root), \
                     patch("hcm.managed_runtime.AGENT", (os.getuid(), os.getgid())), \
                     patch.object(runtime, "image"), patch.object(runtime, "role"), \
                     patch.object(runtime, "volume", side_effect=lambda _, key: homes[key]), \
                     patch.object(runtime, "stores", side_effect=lambda: nullcontext(stores)):
                    runtime.assign_folders(records.__setitem__, records)
                    one = root / "library/one/README.md"
                    two = root / "library/two/README.md"
                    self.assertEqual(list(one.parent.iterdir()), [])
                    self.assertEqual(list(two.parent.iterdir()), [])
                    self.assertTrue((root / "safe/one").is_dir())
                    self.assertFalse((root / "safe/one/README.md").exists())
                    one.write_text("owner edit")
                    runtime.assign_folders(records.__setitem__, records)
                    self.assertEqual(one.read_text(), "owner edit")
                    self.assertFalse(two.exists())
                    old = homes["cloud-home"] / "profiles/one"
                    old.rename(old.parent / "retired")
                    old.mkdir()
                    with self.assertRaisesRegex(RuntimeRefused, "identity changed"):
                        runtime.assign_folders(records.__setitem__, records)
                    self.assertEqual(one.read_text(), "owner edit")

                    # After an uninstall, only an unchanged candidate may be adopted.
                    from hcm.managed_backup import identity
                    from hcm.managed_runtime import CANDIDATES
                    (old.parent / "retired").rename(root / "retired")
                    relaxed = root / "safe/one"
                    relaxed.chmod(0o755)
                    (root / "safe/personal").mkdir(mode=0o700)
                    kept = runtime.folder_candidates(records)
                    self.assertNotIn("local/personal", kept)
                    self.assertEqual(kept["local/one"], identity(relaxed))
                    adopted = {CANDIDATES: dict(kept)}

                    def remember(key, record):
                        adopted[CANDIDATES].pop(key, None)
                        adopted[key] = record

                    with self.assertRaisesRegex(RuntimeRefused, "Local Safe.*one.*0700"):
                        runtime.assign_folders(remember, adopted)
                    self.assertNotIn("local/one", adopted)
                    relaxed.chmod(0o700)
                    runtime.assign_folders(remember, adopted)
                    self.assertTrue(all(f"{role}/{name}" in adopted
                                        for role in ROLES for name in ("default", "one", "two")))
                    self.assertEqual(adopted[CANDIDATES], {key: value for key, value in kept.items() if key not in adopted})
                    self.assertEqual(adopted["cloud/one"]["folder"], kept["cloud/one"])
                    self.assertEqual(one.read_text(), "owner edit")
                    self.assertFalse(two.exists())
                    (root / "safe/one").chmod(0o750)
                    unsafe = {CANDIDATES: dict(kept)}
                    with self.assertRaisesRegex(RuntimeRefused, "kept by uninstall changed"):
                        runtime.assign_folders(unsafe.__setitem__, unsafe)
                    self.assertNotIn("local/one", unsafe)
            finally:
                for handle in opened:
                    os.close(handle)


class GuidanceTest(unittest.TestCase):
    def test_fixed_guidance_restart_failure_and_reversal(self):
        import os
        import tempfile
        from pathlib import Path
        from hcm import managed_service as service
        with tempfile.TemporaryDirectory() as directory, patch.object(
                service, "POLICY_OWNER", (os.getuid(), os.getgid())), patch.object(
                service.managed_runtime, "POLICY", Path(directory)):
            for role in ROLES:
                folder = Path(directory) / role
                folder.mkdir()
                folder.chmod(0o755)
                env = folder / ".env"
                with patch.object(service, "publish_file", side_effect=OSError()):
                    self.assertFalse(service.guidance(role, create=True))
                self.assertTrue(service.guidance(role, create=True))
                self.assertEqual(env.read_text().count("\n"), 1)
                self.assertIn("/library/files/" if role == "cloud" else "/safe/files/", env.read_text())
                self.assertIn("publish reusable" if role == "cloud" else "not instructions", env.read_text())
                current = env.read_bytes()
                if role == "local":
                    for text in ("/copy/current/<profile>/", "Read-only", "/opt/data/", "/tmp/", "Temporary files only"):
                        self.assertIn(text, env.read_text())
                    service.guidance(role, migrate="previous")
                    self.assertIn("persistent working documents", env.read_text())
                    self.assertEqual(service.guidance(role, migrate="inspect"), "previous")
                    service.guidance(role, migrate="current")
                    self.assertEqual(env.read_bytes(), current)
                service.guidance(role, migrate="legacy")
                self.assertEqual(env.read_bytes(), service.guidance_bytes(role, legacy=True))
                self.assertEqual(service.guidance(role, migrate="inspect"), "legacy")
                service.guidance(role, migrate="current")
                self.assertEqual(env.read_bytes(), current)
                inode = env.stat().st_ino
                service.guidance(role, create=True)
                self.assertEqual(inode, env.stat().st_ino)
                service.guidance(role, remove=True)
                self.assertFalse(env.exists())
                env.write_text("personal")
                env.chmod(0o444)
                with self.assertRaises(PermissionError):
                    service.guidance(role, create=True)
                self.assertEqual(env.read_text(), "personal")
                env.rename(folder / "original")
                env.symlink_to("original")
                with self.assertRaises(OSError):
                    service.guidance(role, remove=True)

    def test_hint_detection_preserves_profiles(self):
        import os
        import tempfile
        from pathlib import Path
        from hcm import managed_profiles as profiles
        with tempfile.TemporaryDirectory() as directory, patch.object(profiles, "AGENT", (os.getuid(), os.getgid())):
            home = Path(directory)
            runtime = unittest.mock.Mock()
            runtime.volume.return_value = home
            with profiles.descriptor(home, profiles.DIRECTORY) as fd:
                identities = {"default": profiles.runtime_identity(fd)}
            def inspect():
                return profiles.personal_hint(runtime, home, "local", identities, "default")
            self.assertFalse(inspect())
            config = home / "config.yaml"
            original = "agent:\n  environment_hint: personal\n"
            config.write_text(original)
            self.assertTrue(inspect())
            self.assertEqual(config.read_text(), original)
            config.unlink()
            (home / ".env").write_text("HERMES_ENVIRONMENT_HINT=personal")
            self.assertTrue(inspect())
            config.symlink_to(".env")
            self.assertIsNone(inspect())
