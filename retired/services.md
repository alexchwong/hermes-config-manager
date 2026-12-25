# Retired code from hcm/services.py

Baseline `7ee64dc0aa0a5661411044df5e9fdf341473b0e9` · Reference only

Only managed Desktop launch, engine inspection and reviewed gateway stop or removal remain supported.

## RETIRED · gateway_config

`hcm/services.py:47–70`

```text
def gateway_config(home, allow_profiles=False, profile="default"):
    root = gateway_home(home, profile)
    profiles = root / "profiles"
    if root.resolve() != root or profiles.resolve() != profiles:
        raise ValueError("The gateway configuration tree uses a symlink. Back up the settings and check the original configuration for links or oversized files before continuing.")
    if profile == "default" and not allow_profiles and profiles.exists() and any(profiles.iterdir()):
        raise ValueError("Existing named profiles need a qualified gateway migration plan. Review the intended profile and its gateway assignment in Hermes before migrating.")
    result = {}
    for name in ("config.yaml", ".env"):
        path = root / name
        if path.is_symlink():
            raise ValueError("Gateway configuration uses a symlink. Back up the settings and check the original configuration for links or oversized files before continuing.")
        if path.is_file():
            raw = path.read_bytes()
            if len(raw) > 262144:
                raise ValueError("Gateway configuration exceeds the supported inspection size. Back up the settings and check the original configuration for links or oversized files before continuing.")
            if name == ".env" and re.search(rb"(?m)^\s*(?:export\s+)?(?:API_SERVER_HOST|WEBHOOK_HOST)\s*=", raw):
                raise ValueError("Custom gateway listener overrides require inspection. Keep the gateway stopped until its listening settings are verified as local-only.")
            if name == "config.yaml" and re.search(rb"""(?mi)(?:^|[,{])\s*['"]?(?:host|bind|listen_address|bind_address)['"]?\s*:""", raw):
                raise ValueError("Custom host configuration requires inspection before gateway startup. Keep the gateway stopped until its listening settings are verified as local-only.")
            result[name] = hashlib.sha256(raw).hexdigest()
    return result
```

## RETIRED · replacement_gateway_unit, publish_gateway_unit, verify_gateway_listener

`hcm/services.py:160–200`

```text
def replacement_gateway_unit(home, launcher, profile):
    def quote(text):
        return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'

    root = gateway_home(home, profile)
    argv = [launcher] + (["-p", profile] if profile != "default" else []) + ["gateway", "run"]
    command = " ".join(quote(arg) for arg in argv)
    return ("[Unit]\nDescription=Hermes Agent Gateway\nAfter=network-online.target\n\n"
            "[Service]\nType=simple\n" + f"ExecStart={command}\nWorkingDirectory={quote(root)}\n"
            f"Environment={quote(f'HERMES_HOME={root}')}\nEnvironment=HERMES_SUPERVISED_CHILD=1\n"
            "Restart=on-failure\nRestartSec=5\n\n[Install]\nWantedBy=default.target\n")


def publish_gateway_unit(path, contents):
    if path.resolve() != path:
        raise ValueError("The confirmed user gateway path now uses a symlink. Have the administrator check the original unit and launcher ownership before proceeding.")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(contents)
        stream.flush()
        os.fsync(stream.fileno())


def verify_gateway_listener(unit=GATEWAY_UNIT):
    pid = read_state([*USER_SYSTEMCTL, "show", "-p", "MainPID", "--value", unit])
    sockets = read_state(["/usr/bin/ss", "-H", "-ltnp"])
    if not pid or not pid.isdigit() or pid == "0" or sockets is None:
        raise ValueError("Gateway listener state could not be inspected. Keep the gateway stopped until its listening settings are verified as local-only.")
    for line in sockets.splitlines():
        if f"pid={pid}," not in line:
            continue
        address = line.split()[3].rsplit(":", 1)[0].strip("[]")
        try:
            loopback = ipaddress.ip_address(address.split("%", 1)[0]).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise ValueError("Gateway exposes a non-loopback TCP listener. Keep the gateway stopped until its listening settings are verified as local-only.")
```

## RETIRED · preview

`hcm/services.py:209–237`

```text
    if kind == "engine":
        socket_path = Path("/var/run/docker.sock")
        if not Path(ENGINE[0]).is_file() or not socket_path.is_socket():
            raise ValueError("A running in-distro Docker Engine is required. Check systemctl status docker and verify that the supported Ubuntu engine owns the local socket.")
        try:
            docker_group = grp.getgrnam("docker")
        except KeyError:
            raise ValueError("The Docker group is unavailable. Check systemctl status docker and verify that the supported Ubuntu engine owns the local socket.") from None
        socket_stat = socket_path.stat()
        if socket_stat.st_uid != 0 or socket_stat.st_gid != docker_group.gr_gid:
            raise ValueError("Docker socket ownership is inconsistent with the Linux engine. Check systemctl status docker and verify that the supported Ubuntu engine owns the local socket.")
        if docker_group.gr_gid not in (*os.getgroups(), os.getgid()):
            raise ValueError("Your current session lacks the Docker group. Re-login before verifying the engine.")
        vendor = read_state(ENGINE + ["info", "--format", "{{.OperatingSystem}}"])
        if vendor is None or not vendor.startswith("Ubuntu"):
            raise ValueError("Docker did not identify a compatible Ubuntu Linux engine on the local socket. Check systemctl status docker and verify that the supported Ubuntu engine owns the local socket.")
        return {"kind": kind, "actions": [ENGINE + ["run", "--rm", "hello-world"],
                                         ENGINE + ["pull", "nousresearch/hermes-sandbox:desktop"]],
                "effect": "Run the vendor smoke container and pull the standard Hermes sandbox image."}
    if kind == "desktop":
        if "wsl2" in os.uname().release.lower():
            raise ValueError("Use managed Linux Desktop through WSLg in Agents.")
        launcher = trusted_hermes(home)
        if shutil.which("gcc", path=HOST_TOOLS) is None:
            raise ValueError("Install the compiler prerequisite before building Desktop.")
        if not any(os.environ.get(key) for key in ("DISPLAY", "WAYLAND_DISPLAY")):
            raise ValueError("Open Hermes Container Manager from a graphical Ubuntu session to launch Desktop.")
        return {"kind": kind, "actions": [[launcher, "desktop"]],
                "effect": "Build and launch Hermes Desktop in your graphical session. On systems that restrict user namespaces, Hermes may launch Electron without its Chromium sandbox."}
```

## RETIRED · save_gateway_backup, restore_gateway_backup

`hcm/services.py:241–276`

```text
def save_gateway_backup(home, record, settings, profile="default"):
    backup = record.parent / (record.stem + "-backup")
    backup.mkdir(mode=0o700, exist_ok=True)
    for name, expected in settings.items():
        if name not in {"config.yaml", ".env"}:
            raise ValueError("Unexpected file in gateway backup plan. Keep gateways stopped and compare the original configuration with a trusted private backup.")
        source = gateway_home(home, profile) / name
        if source.is_symlink():
            raise ValueError("Gateway configuration uses a symlink. Back up the settings and check the original configuration for links or oversized files before continuing.")
        content = source.read_bytes()
        if hashlib.sha256(content).hexdigest() != expected:
            raise ValueError("Gateway configuration changed before backup. Keep gateways stopped and compare the original configuration with a trusted private backup.")
        descriptor = os.open(backup / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "wb") as copy:
            copy.write(content)


def restore_gateway_backup(home, record, expected, modes, profile="default"):
    from hcm.agent_tooling import snapshot, write_file

    backup = record.with_name(record.stem + "-backup")
    for name in ("config.yaml", ".env"):
        target = gateway_home(home, profile) / name
        current = snapshot(target)
        if name in expected:
            saved = snapshot(backup / name)
            if saved is None or hashlib.sha256(saved).hexdigest() != expected[name]:
                raise ValueError("The private gateway configuration backup did not verify. Keep gateways stopped and compare the original configuration with a trusted private backup.")
            if current != saved or target.lstat().st_mode & 0o777 != modes[name]:
                write_file(target, saved, modes[name])
        elif current is not None:
            target.unlink()
    if gateway_config(home, allow_profiles=True, profile=profile) != expected:
        raise ValueError("Restored gateway configuration did not verify. Keep gateways stopped and compare the original configuration with a trusted private backup.")
```

## RETIRED · cleanup_desktop_tools, launch_desktop

`hcm/services.py:311–337`

```text
def cleanup_desktop_tools(process, tools):
    process.wait()
    shutil.rmtree(tools, ignore_errors=True)


def launch_desktop(argv, home, env, record):
    tools = record.parent / (record.stem + "-desktop-tools")
    tool_path(tools)
    cleanup_deferred = False
    try:
        process = subprocess.Popen(argv, cwd=home, env={**env, "PATH": str(tools)},
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            status = process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            threading.Thread(target=cleanup_desktop_tools, args=(process, tools), daemon=True).start()
            cleanup_deferred = True
            return {"status": "running", "message": "Desktop process started. Verify the opened window."}
        if status:
            raise ValueError(f"Desktop launcher exited with status {status}. Review launcher output and verify the graphical session and AppImage before relaunching.")
        return {"status": "launched", "message": "Desktop launcher exited successfully. Verify the opened window."}
    finally:
        if not cleanup_deferred:
            shutil.rmtree(tools, ignore_errors=True)
```

## RETIRED · run

`hcm/services.py:351–353`

```text
            if kind == "desktop":
                result.update(launch_desktop(argv, home, env, record))
                return
```
