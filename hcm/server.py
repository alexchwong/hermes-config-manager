"""Local browser entry point and confirmed workspace operations."""
import argparse
from contextlib import contextmanager
import errno
import hmac
import json
import fcntl
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from hcm import inventory, versions
from hcm import managed_files
from hcm import maintenance, models, profile_management, services, ssh_setup, vendor
from hcm.cloud_boundary import NFT
from hcm.discovery import asset, diagnostic_report, discover, pending_operations, windows_status, wsl_hardening
from hcm.privilege import DOCKER_REMOVAL_RETIRED, agent_sandbox_plan, code_for, current_plan, docker_plan, legacy_gateway_plan, managed_plan, plan_change, prerequisite_plan, ssh_plan, ssh_remove_plan, write_record, wsl_plan, wsl_restore_plan
from hcm.workspace import Workspace, private_directory


DELETE_CONFIRMATION_SECONDS = 120
MANAGED_REVIEW_SECONDS = 600


def retention_request(request, job):
    """Project only the last inspected keep operation. The root entry rechecks the reference."""
    if request.get("operation") not in {"resume-removal", "reinstall"} or not job:
        return request
    from hcm.confinement import private_text
    try:
        result = json.loads(private_text(job[1], 512 * 1024))
    except (ValueError, OSError):
        return request
    if not isinstance(result, dict) or result.get("status") != "verified":
        return request
    record = result.get("recovery")
    if not isinstance(record, dict) or record.get("mode") != "keep":
        return request
    operation = {"legacy-removing": "resume-removal", "legacy-removed": "reinstall"}.get(record.get("state"))
    if (operation != request["operation"] or not isinstance(record.get("reference"), str)
            or not re.fullmatch("[0-9a-f]{64}", record["reference"])):
        raise ValueError("Check recovery and review the remaining keep-data action.")
    fields = {"removalMode": "keep"} if operation == "resume-removal" else {"choice": "reuse"}
    bound = {"operation": operation, "reference": record["reference"], **fields}
    if any(key not in bound or value != bound[key] for key, value in request.items()):
        raise ValueError("The retained data review changed. Check recovery again.")
    return bound


def recovery_overview(installation, marker, result):
    """Project the last inspection for display only. A hint alone requests another inspection."""
    review = ("Review required", None, None)
    if not result or result.get("status") != "verified":
        return review if marker is not None else (installation, None, None)
    detail = result.get("detailState")
    if detail in {"uncertain", "incompatible", "backups-only"}:
        return review
    if detail == "incomplete":
        return ("Incomplete", None, None) if installation == "Incomplete" else review
    record = result.get("recovery", {})
    if not record and detail in {"removed", "legacy-removed"}:
        record = {"state": detail, "mode": result.get("removalMode")}
    status = {"removed": "retained", "legacy-removed": "retained",
              "removing": "removing", "legacy-removing": "removing"}.get(record.get("state"))
    if record.get("clientPending"):
        status = "removing"
    if not status:
        return review if marker is not None else (installation, None, None)
    mode = record.get("mode")
    if (not isinstance(marker, dict) or marker.get("status") != status or marker.get("mode") != mode
            or mode not in (None, "backup", "delete", "keep")):
        return review
    return installation, status, mode if mode in ("backup", "delete") else None


def sudo_terminal():
    terminal = shutil.which("xterm")
    if not terminal:
        raise ValueError("HCM cannot find xterm for the sudo password prompt. "
                         "In an Ubuntu terminal run sudo apt install xterm, then retry this operation.")
    return terminal


def choose_desktop_appimage():
    try:
        result = subprocess.run([
            "/usr/bin/zenity", "--file-selection", "--title=Select Hermes Desktop AppImage",
            "--file-filter=AppImages | *.AppImage *.appimage", "--file-filter=All files | *",
        ], capture_output=True, timeout=300)
    except FileNotFoundError:
        raise ValueError("Install the file chooser with sudo apt install zenity, or use Review download.") from None
    except subprocess.TimeoutExpired:
        raise ValueError("The file chooser timed out. Select a local AppImage again.") from None
    if result.returncode == 1:
        return None
    source = os.fsdecode(result.stdout.removesuffix(b"\n"))
    if result.returncode or not Path(source).is_absolute() or not Path(source).is_file():
        raise ValueError("Check the Ubuntu display and select an accessible local AppImage again.")
    return source


WINDOWS_POWERSHELL = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"


def windows_helper(*, start=False):
    """Describe, or open, HCM's own helper window. No caller supplies a path, option or server."""
    def path(option, value):
        done = subprocess.run(["/usr/bin/wslpath", option, value], capture_output=True, text=True, timeout=5, check=True)
        found = done.stdout.rstrip("\n")
        if not found or not found.isprintable() or '"' in found:
            raise ValueError
        return found

    script = Path(__file__).resolve().parent.parent / "hermes-config-manager-windows.ps1"
    try:
        native = path("-w", str(script))
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"command": None, "opens": False}
    arguments = f'-NoProfile -ExecutionPolicy Bypass -File "{native}" -ManagedModel'
    result = {"command": "powershell " + arguments, "opens": False}
    try:
        interop = Path("/proc/sys/fs/binfmt_misc/WSLInterop").read_text().startswith("enabled")
        program = path("-u", WINDOWS_POWERSHELL)
        result["opens"] = interop and os.access(program, os.X_OK)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    if start:
        if not result["opens"]:
            raise ValueError("Ubuntu cannot start Windows programs here. Copy the shown command into Windows PowerShell instead.")
        quoted = arguments.replace("'", "''")
        # -ExecutionPolicy applies to that one window. No Windows setting changes.
        done = subprocess.run([program, "-NoProfile", "-NonInteractive", "-Command",
                               f"Start-Process -FilePath '{WINDOWS_POWERSHELL}' -ArgumentList '{quoted}' -WorkingDirectory $env:USERPROFILE"],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        if done.returncode:
            raise ValueError("Windows did not open the helper. A company policy may block scripts. Copy the shown command into Windows PowerShell instead.")
        return {"status": "opened"}
    return result


def operation_error(error):
    if isinstance(error, ValueError):
        return str(error)
    if isinstance(error, PermissionError):
        return "Access denied. Check ownership and permissions with the installation owner, then rescan."
    if isinstance(error, FileNotFoundError):
        return "A required file or program is missing. Rescan the installation and check prerequisites."
    if isinstance(error, (TimeoutError, subprocess.TimeoutExpired)):
        return "The operation timed out. Check service status and Activity before repeating it."
    if getattr(error, "errno", None) == errno.ENOSPC:
        return "Storage is full. Check df -h in Ubuntu, free space and rescan before retrying."
    return "The operation failed. Check Activity and rescan the affected component before repeating any steps."


def workflow_status(server):
    """Both store endpoints must report the same protected boundary."""
    previous = None
    for store in ("library", "safe"):
        with server.file_client.request("GET", f"/status?store={store}&path=", server.token) as response:
            status = json.load(response) if response.status == 200 else {}
        if (not status.get("checkedAt") or not status.get("reference")
                or any(status.get(key) for key in ("incident", "folderIssue", "updateCleanup", "updateVerification"))
                or {row["environment"] for row in status["environments"]} != {"local", "cloud"}
                or previous and previous != status["reference"]):
            raise ValueError("Review the managed service, file access and pending recovery before proceeding.")
        previous = status["reference"]
    return status


def workflow_plan(server, operation, nonce):
    from hcm import application_update, desktop_client, discovery, managed_service, managed_runtime
    home, state = server.workspace.home, server.workspace.state
    setup = operation == "setup"
    installation = inventory.managed_installation()
    desktop = desktop_client.installed_package_evidence(state)
    version = managed_service.service_version() if installation == "Installed" else None
    parts = {"service": {"installed": version, "available": code_for(managed_service.digests(managed_service.payload()))},
             "desktop": {"installed": desktop}, "hcm": {"installed": server.app_version},
             "agent": {"pin": managed_runtime.IMAGE, "eligible": False, "reason": "Pinned runtime is unchanged."}}
    result = {"operation": operation, "nonce": nonce, "installation": installation,
              "components": parts, "steps": [], "stage": "review"}
    steps = result["steps"]

    def pause(reason):
        return {**result, "stage": "inspect", "reason": reason, "steps": []}

    if setup:
        problem = desktop_client.display_problem(desktop_client.display_state(os.environ), "WSL2" in server.platform)
        if problem and not problem.startswith("Install the private X11"):
            return pause(problem)
        docker = discovery.docker_evidence()
        absence = discovery.docker_absence(docker)
        if absence == "absent":
            steps.append({**docker_plan(), "nonce": nonce})
        elif absence != "present" or docker.get("socketState") != "valid":
            return pause("Check Docker installation, access and systemd. Resume after the host is ready.")
        if not os.access(desktop_client.BWRAP, os.X_OK):
            steps.append({**prerequisite_plan("bubblewrap"), "nonce": nonce})
        if problem:
            steps.append({**prerequisite_plan("xephyr"), "nonce": nonce})
        if not os.access(NFT, os.X_OK):
            steps.append({**prerequisite_plan("nftables"), "nonce": nonce})
        if steps:
            return result
        if installation != "Installed":
            if installation == "Review required":
                return pause("Inspect recovery records before setup.")
            job = server.popup
            detail = None
            if job and job[0].poll() is not None:
                from hcm.confinement import private_text
                prior = json.loads(private_text(job[1], 512 * 1024))
                if prior.get("status") == "verified":
                    detail = prior.get("detailState")
            if detail in {"absent", "incomplete"}:
                steps.append(managed_plan(state, nonce, "install"))
            elif detail:
                return pause("Review the protected " + detail + " state and choose recovery or reinstall.")
            else:
                steps.append(managed_plan(state, nonce, "inspect-recovery"))
            return result
    else:
        package = application_update.release()
        parts["hcm"].update(available=package["version"], eligible=offers_hcm(server.app_version, package["version"]))
        if parts["hcm"]["eligible"]:
            target = application_update.target(home)
            steps.append({"kind": "hcm", "release": package, "identity": application_update.identity(target),
                          "rescan": True, "target": str(target),
                          "effect": "Replace HCM, preserve the previous package, relaunch and rescan. Review service and Desktop separately."})
            return result
    if installation != "Installed" or version not in {"current", "different"}:
        return pause("Inspect the protected installation and compatible service package.")
    status = workflow_status(server)
    parts["agent"].update(installed=status.get("agentVersion"), image=status.get("image"))
    if not setup:
        try:
            parts["agent"]["available"] = versions.official_hermes_release()[1]
        except (HTTPException, OSError, TypeError, ValueError):
            parts["agent"]["available"] = None
    parts["service"].update(eligible=version == "different" and not setup, reference=status["reference"])
    if version == "different":
        if setup:
            return pause("Review the service upgrade before continuing setup.")
        steps.append(managed_plan(state, nonce, "update", status["reference"]))
    if desktop["status"] == "unverified":
        return pause("Check the Linux Desktop receipt before changing this installation.")
    if not setup or desktop["status"] == "absent":
        release = versions.linux_desktop_release()
        eligible = (desktop["status"] == "absent" if setup else desktop["status"] == "installed" and
                    versions.comparison("hermes", desktop["version"], release["version"]) == "Newer version available")
        parts["desktop"].update(eligible=eligible, available=release["version"])
        if eligible:
            steps.append({"kind": "desktop", "installedPackage": desktop, "release": release,
                          "effect": "Verify the official Linux Desktop and keep the previous package."})
    if not steps:
        result["stage"] = "complete"
    return result


def review_workflow(server, operation):
    server.plans.clear()
    plan = workflow_plan(server, operation, secrets.token_hex(16))
    if plan["steps"]:
        server.managed_deadline = time.monotonic() + MANAGED_REVIEW_SECONDS
        code = code_for(plan)
        server.plans["workflow"] = (code, plan)
        return {**plan, "code": code}
    return plan


def execute_workflow(server, plan, record):
    from hcm import application_update, desktop_client, managed_service
    state = server.workspace.state
    done = []
    try:
        if workflow_plan(server, plan["operation"], plan["nonce"]) != plan:
            raise ValueError("The reviewed installation or release changed. Rescan and review again.")
        for step in plan["steps"]:
            kind = step["kind"]
            name = step.get("operation", kind)
            write_record(record, {"status": "pending", "completed": done, "current": name})
            if kind == "hcm":
                server.restart_required = True
                committed = application_update.install(server.workspace.home, step, record)
                server.restart_required = committed
                if committed and json.loads(record.read_text())["status"] == "verified":
                    server.relaunch = True
                    server.shutdown()
                return
            target = state / ("workflow-step-" + secrets.token_hex(16) + ".json")
            if kind == "desktop":
                workflow_status(server)
                if managed_service.service_version() != "current":
                    raise ValueError("Verify the service update before installing Desktop.")
                desktop_client.check_install_receipt(state, step)
                desktop_client.install_package(state, step, target)
                if desktop_client.installed_version(state) != step["release"]["version"]:
                    raise ValueError("Desktop verification failed. Inspect its receipt and previous package.")
            else:
                if current_plan(state, step) != step:
                    raise ValueError("The protected review changed. Rescan before continuing.")
                code = code_for(step)
                target = state / f"privilege-{code}.json"
                write_record(target, {"status": "pending", "plan": step})
                process = subprocess.Popen([sudo_terminal(), "-T", "Hermes Container Manager",
                                            "-e", sys.executable, "-m", "hcm.privilege", str(state), code])
                server.popup = (process, target)
                process.wait()
            result = json.loads(target.read_text())
            if result["status"] != "verified":
                raise ValueError(result.get("message", "The operation was interrupted. Inspect recovery before retrying."))
            done.append(name)
        next_plan = review_workflow(server, plan["operation"])
        write_record(record, {"status": "verified" if next_plan["stage"] == "complete" else "paused",
                              "completed": done, "next": next_plan})
    except (ValueError, RuntimeError, OSError, HTTPException, KeyError, TypeError, subprocess.SubprocessError) as error:
        write_record(record, {"status": "interrupted", "completed": done, "message": operation_error(error)})


def public_providers(rows):
    providers = ("absent", "openrouter", "openai-codex", "ollama", "custom", "unknown")
    states = ("absent", "blocked", "invalid", "unknown", "saved", "configured", "sign-in-required")
    if not isinstance(rows, list) or any(
            not isinstance(row, dict) or set(row) != {"profile", "raw", "selected", "state"}
            or not isinstance(row["profile"], str) or not re.fullmatch("[a-z][a-z0-9-]{0,63}", row["profile"])
            or row["raw"] not in providers or row["selected"] not in providers or row["state"] not in states
            for row in rows):
        return []
    return rows


class LocalServer(ThreadingHTTPServer):
    def __init__(self, home, state, platform, desktop=None):
        self.token = secrets.token_urlsafe(32)
        self.workspace = Workspace(home, state)
        self.platform = platform
        self.lock = threading.Lock()
        self.plans = {}
        self.managed_deadline = 0
        self.deletion = None
        self.popup = None
        self.vendor_job = None
        self.desktop = desktop
        self.desktop_processes = {}
        self.file_client = managed_files.FileClient(state)
        self.restart_required = False
        self.relaunch = False
        self.workflow = {"status": "idle"}
        source = Path(__file__).resolve().parent
        try:
            self.app_version = (source.parent / "VERSION").read_text().strip()
        except OSError:
            self.app_version = "Unknown"
        manager = os.environ.get("HCM_UI") != "preserved"
        page, script = ("manager.html", "manager.js") if manager else ("index.html", "app.js")
        self.assets = {path: ((source / name).read_bytes(), mime) for path, name, mime in (
            ("/assignments.js", "assignments.js", "text/javascript"),
            ("/", page, "text/html"), ("/" + script, script, "text/javascript"),
            ("/style.css", "style.css", "text/css"),
        )}
        if manager:
            self.assets["/manager.css"] = ((source / "manager.css").read_bytes(), "text/css")
        self.windows_helper = None
        if "WSL2" in platform:
            try:
                self.windows_helper = (source.parent / "hermes-config-manager-windows.ps1").read_bytes()
            except FileNotFoundError:
                pass
        super().__init__(("127.0.0.1", 0), Handler)
        self.authority = f"127.0.0.1:{self.server_port}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        # Request paths and headers can contain private values.
        pass

    def reply(self, status, value, mime="application/json"):
        data = json.dumps(value).encode() if mime == "application/json" else value
        self.reply_headers(status, len(data), mime)
        self.end_headers()
        self.wfile.write(data)

    def reply_headers(self, status, length, mime):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")

    def file_browser(self):
        target = self.path.removeprefix("/api/files")
        try:
            operation, _, _ = managed_files.file_request(self.command, target)
            limit = managed_files.BODY_LIMITS.get(operation, 0)
            length = managed_files.body_size(self.headers, limit) if self.command == "POST" else None
        except ValueError as error:
            self.reply(400, {"error": str(error)})
            return
        approval = managed_files.secret_header(self.headers, "X-HCM-Upload-Approval")
        if operation == "/upload" and not approval:
            self.reply(403, {"error": "Review this upload before applying it."})
            return
        try:
            content = self.rfile if operation in managed_files.BODY_LIMITS else None
            with self.server.file_client.request(self.command, target, self.server.token,
                                                 approval, content, length) as response:
                headers = response.headers
                zipped = operation in ("/archive", "/folder-zip")
                size = managed_files.body_size(headers, managed_files.MAX_ARCHIVE if zipped else managed_files.MAX_UPLOAD)
                transfer = response.status == 200 and (operation == "/download" or zipped)
                mime = "application/octet-stream" if transfer else "application/json"
                if transfer and zipped:
                    mime = "application/zip"
                self.reply_headers(response.status, size, mime)
                if transfer:
                    if headers.get("X-HCM-Source"):
                        self.send_header("X-HCM-Source", headers["X-HCM-Source"])
                    self.send_header("Content-Disposition", headers.get("Content-Disposition", "attachment"))
                self.end_headers()
                try:
                    managed_files.stream(response, self.wfile, size)
                except (OSError, HTTPException):
                    self.close_connection = True
        except managed_files.FileServiceUnavailable:
            self.reply(503, {"error": "The protected file service is unavailable. Check service setup in Agents, then reopen the store."})
        except (OSError, ValueError, HTTPException):
            if operation == "/delete":
                self.reply(504, {"uncertain": True, "error": "Deletion could not be verified. Refresh and check the selected paths before trying again."})
            elif operation in ("/upload", "/move"):
                self.reply(504, {"uncertain": True, "error": "The write result could not be verified. Refresh the destination and check the original location before trying again."})
            else:
                self.reply(503, {"error": "The file service did not respond. Refresh the store or review its status in Agents."})

    def allowed(self, api=False):
        if self.headers.get_all("Host") != [self.server.authority]:
            return False
        origins = self.headers.get_all("Origin", [])
        if origins and origins != [f"http://{self.server.authority}"]:
            return False
        if api:
            tokens = self.headers.get_all("X-HCM-Token", [])
            return (len(tokens) == 1 and tokens[0].isascii()
                    and hmac.compare_digest(tokens[0], self.server.token))
        return True

    def do_GET(self):
        if not self.allowed(self.path.startswith("/api/")):
            self.reply(403, {"error": "Request refused. Reopen the private launch URL from the running HCM terminal."})
            return
        if self.path.startswith("/api/files/"):
            self.file_browser()
            return
        if self.path in self.server.assets:
            data, mime = self.server.assets[self.path]
            self.reply(200, data, mime + "; charset=utf-8")
        elif self.path == "/hermes-config-manager-windows.ps1" and self.server.windows_helper is not None:
            self.reply(200, self.server.windows_helper, "application/octet-stream")
        elif self.path in ("/api/managed/result", "/api/docker/result", "/api/wsl/result", "/api/wsl-restore/result",
                           "/api/ssh/result", "/api/prerequisite/result", "/api/agent-sandbox/result", "/api/ssh-remove/result", "/api/legacy-model-migrate/result", "/api/legacy-gateway-migrate/result"):
            job = self.server.popup
            if job is None:
                self.reply(404, {"error": "No installation started in this session. Rescan the affected components before repeating the operation."})
                return
            process, record = job
            closed = process.poll() is not None
            result = json.loads(record.read_text())
            if not closed and result.get("providerFinished"):
                self.reply(200, {"status": "pending", "message": "Read the private terminal, then press Enter to close it."})
                return
            if closed and result["status"] == "pending":
                result.update(status="interrupted", message="Terminal closed before the result was verified. Some steps may have finished. Rescan and check Activity before retrying.")
            initial_steps = result.get("plan", {}).get("actions", [])
            self.reply(200, {"status": result["status"], "message": result.get("message", "Terminal is running."),
                             "completedCount": len(result.get("completed", [])),
                             "remainingCount": len(result.get("remaining", initial_steps)),
                             **({"detailState": result["detailState"]} if result["status"] == "verified" and "detailState" in result else {}),
                             **({"portable": result["portable"]} if result["status"] == "verified" and "portable" in result else {}),
                             **({"backupSetup": result["backupSetup"]} if result["status"] == "verified" and "backupSetup" in result else {}),
                             **({"providers": public_providers(result["providers"])}
                                if self.path == "/api/managed/result" and result["status"] == "verified"
                                and "providers" in result else {}),
                             **({"storage": result["storage"]} if result["status"] == "verified" and "storage" in result else {}),
                             **({"recovery": result["recovery"]} if result["status"] == "verified" and "recovery" in result else {}),
                             **({"failure": result["failure"]} if result["status"] == "failed" and
                                result.get("failure") in ("backup-rejected", "backup-missing", "backup-changed") else {})})
        elif self.path in ("/api/hermes/result", "/api/hermes-upgrade/result", "/api/service/result", "/api/agents/result", "/api/models/result", "/api/maintenance/result", "/api/studio-upgrade/result", "/api/desktop/result", "/api/hcm-update/result"):
            job = self.server.vendor_job
            if job is None:
                self.reply(404, {"error": "No user operation started in this session. Rescan the affected components before repeating the operation."})
                return
            worker, record = job
            finished = not worker.is_alive()
            result = json.loads(record.read_text())
            if finished and result["status"] == "pending":
                result = {"status": "interrupted", "message": "Operation ended without verification. Rescan before trying again."}
            self.reply(200, {"status": result["status"], "message": result.get("message", "The operation is running."),
                             **{key: result[key] for key in ("bytesDone", "bytesTotal", "instanceHash") if key in result}})
        elif self.path == "/api/report":
            try:
                with self.server.file_client.request("GET", "/status?store=library&path=", self.server.token) as response:
                    evidence = json.loads(response.read(1048577)) if response.status == 200 else {}
                report = diagnostic_report(self.server.workspace.state, self.server.platform, evidence)
            except (OSError, ValueError, HTTPException, TypeError, AttributeError):
                report = diagnostic_report(self.server.workspace.state, self.server.platform)
            self.reply(200, report)
        elif self.path == "/api/discovery":
            entries = discover(self.server.workspace.home, self.server.platform, self.server.workspace.state)
            if "WSL2" in self.server.platform:
                entries.append(asset("Windows helper", "WSL status", windows_status(self.server.workspace.state)))
                entries.extend(wsl_hardening())
            self.reply(200, {"assets": entries})
        elif self.path == "/api/agents/confinement":
            try:
                with self.server.file_client.request("GET", "/status?store=library&path=", self.server.token) as response:
                    payload = json.loads(response.read(262145)) if response.status == 200 else {}
            except (OSError, ValueError, HTTPException):
                payload = {}
            observed = {row["environment"]: row for row in payload.get("environments", [])}
            verified = bool(payload.get("checkedAt") and not payload.get("incident"))
            findings = []
            for role, name in (("cloud", "Cloud Hermes"), ("local", "Local Hermes")):
                row = observed.get(role, {})
                gateway = "Verified" if row.get("gatewayReady") else "Waiting for verification" if row.get("running") else "Stopped"
                findings.append({"name": name, "result": "PASS" if verified and row else "FAIL" if payload.get("incident") else "NOT RUN",
                                 "detail": f"Container identity, network and mounts verified. Gateway {gateway.lower()}." if verified and row
                                 else row.get("reason", "The protected runtime service is unavailable.")})
            if verified:
                publication = payload.get("publication", {}).get("status")
                findings.extend([
                    {"name": "Local Safe", "result": "PASS", "detail": "The verified Cloud container has no Safe mount."},
                    {"name": "Library publication", "result": "PASS" if publication == "fresh" else "WARN",
                     "detail": "The read-only Library copy is current." if publication == "fresh" else "Refresh publication status and review the Library copy in Agents."},
                ])
            self.reply(200, {"profiles": findings})
        elif self.path == "/api/inventory":
            try:
                self.reply(200, inventory.scan(self.server.workspace.home, self.server.workspace.state,
                                               self.server.platform))
            except (OSError, ValueError, RuntimeError):
                self.reply(409, {"error": "The installation inventory could not be read. Check directory permissions. Check that your account can read the installation and HCM settings directories, then rescan."})
        elif self.path == "/api/maintenance/assets":
            self.reply(200, maintenance.detected_assets(self.server.workspace.home, self.server.workspace.state))
        elif self.path == "/api/maintenance":
            try:
                self.reply(200, {"backups": maintenance.inventory(self.server.workspace.state)})
            except (OSError, ValueError):
                self.reply(409, {"error": "The backup inventory could not be read. Check access to the backup directory and review unfinished maintenance before deleting backups."})
        elif self.path == "/api/workflow/result":
            current = self.server.workflow
            self.reply(200, json.loads(current.read_text()) if isinstance(current, Path) else current)
        elif re.fullmatch(r"/api/models/windows-startup/hcm-[a-f0-9]{16}", self.path):
            from hcm.privilege import windows_startup_status
            try:
                self.reply(200, windows_startup_status(self.server.workspace.state, self.path.rsplit("/", 1)[1]))
            except (OSError, RuntimeError, ValueError, HTTPException):
                self.reply(409, {"error": "Check the paired helper and Windows startup settings, then rescan."})
        elif self.path == "/api/models/startup":
            from hcm.provider_startup import startup_rows
            try:
                with self.server.file_client.request("GET", "/status?store=safe&path=", self.server.token) as response:
                    status = json.load(response) if response.status == 200 else {}
                workspace = self.server.workspace
                self.reply(200, startup_rows(workspace.home, workspace.state, status))
            except (OSError, RuntimeError, ValueError, HTTPException, KeyError, TypeError):
                self.reply(409, {"error": "Check the installed service before reviewing provider startup."})
        elif self.path == "/api/models/rescan":
            protected = []
            selected = None
            try:
                with self.server.file_client.request("GET", "/status?store=safe&path=", self.server.token) as response:
                    status = json.load(response) if response.status == 200 else {}
                if not status.get("incident"):
                    protected = status.get("localServers", [])
                    local = next((item for item in status.get("environments", [])
                                  if item.get("environment") == "local" and item.get("modelConfigured")), None)
                    if local:
                        selected = {"source": local.get("modelSource"), "model": local.get("model"),
                                    "active": local.get("modelReady") is True,
                                    "reconnectRequired": local.get("reconnectRequired") is True}
            except (OSError, HTTPException, ValueError):
                pass
            engines = models.rescan_engines(self.server.workspace.home, protected)
            self.reply(200, {"engines": engines, "protectedSelection": selected})
        elif self.path == "/api/models":
            try:
                result = {}
                try:
                    with self.server.file_client.request("GET", "/status?store=safe&path=", self.server.token) as response:
                        status = json.load(response) if response.status == 200 else {}
                    result["managedLocal"] = next((item for item in status.get("environments", [])
                                                   if item["environment"] == "local"), None)
                    result["modelReference"] = status.get("modelReference")
                    result["activeCloud"] = any(item["environment"] == "cloud" and item.get("running")
                                                for item in status.get("environments", []))
                    result["incident"] = bool(status.get("incident"))
                except (OSError, HTTPException, ValueError):
                    pass
                self.reply(200, result)
            except (OSError, ValueError):
                self.reply(409, {"error": "The selected model source could not be read. Check the model installation, then refresh Models and select the source again."})
        elif self.path in ("/api/managed/desktop/local", "/api/managed/desktop/cloud"):
            from hcm.desktop_client import desktop_lock, open_gateway

            role = self.path.rsplit("/", 1)[1]
            process = self.server.desktop_processes.get(role)
            status = "failed" if process and process.poll() not in (None, 0) else "closed"
            try:
                with desktop_lock(self.server.workspace.state, role) as acquired:
                    live = not acquired or (process is not None and process.poll() is None)
                if live:
                    status = "launching"
                    connection, state = open_gateway(role, "status", managed_files.owner_token(self.server.workspace.state))
                    connection.close()
                    if state.get("status") in {"connected", "gateway-ready"}:
                        status = state["status"]
            except (OSError, ValueError):
                pass
            self.reply(200, {"status": status})
        elif self.path in ("/api/agents/dispatch", "/api/agents/privacy"):
            self.reply(410, {"error": "Host profiles are independent. Select a protected environment in Agents."})
        elif self.path == "/api/overview":
            from hcm.confinement import private_text
            from hcm.desktop_client import BWRAP, display_state, installed_mark, installed_package_evidence
            state = self.server.workspace.state
            desktop = installed_package_evidence(state)
            desktop_version = desktop["version"]
            from hcm.managed_service import CODE, STATE, service_version
            managed_installation = inventory.managed_installation()
            marker = result = None
            try:
                marker = json.loads(private_text(state / "managed-retained.json", 128))
                if not isinstance(marker, dict):
                    marker = {}
            except FileNotFoundError:
                pass
            except (OSError, ValueError):
                marker = {}
            # Re-read the terminal result even after a lost HTTP acknowledgement.
            job = self.server.popup
            if job:
                try:
                    result = json.loads(private_text(job[1], 512 * 1024))
                    if not isinstance(result, dict) or not isinstance(result.get("recovery", {}), dict):
                        result = None
                except (OSError, ValueError):
                    pass
            if managed_installation == "Missing" and os.path.lexists(STATE) and marker is None:
                managed_installation = "Review required"
            managed_installation, retained, removal_mode = recovery_overview(managed_installation, marker, result)
            desktop_display = display_state(os.environ)
            self.reply(200, {
                "platform": self.server.platform,
                "appVersion": self.server.app_version,
                "locations": {"hcm": str(Path(__file__).resolve().parent.parent),
                              "service": str(CODE), "backups": str(STATE / "backups")},
                "hcmRestartRequired": self.server.restart_required,
                "managedDesktop": bool(desktop_version or self.server.desktop is not None),
                "desktopVersion": desktop_version,
                "desktopPath": desktop["path"],
                "desktopPackageStatus": desktop["status"],
                "desktopMark": installed_mark(state) if desktop_version else None,
                "clientIsolation": os.access(BWRAP, os.X_OK),
                "desktopDisplay": desktop_display,
                "cloudFirewall": os.access(NFT, os.X_OK),
                "wslDistro": os.environ.get("WSL_DISTRO_NAME") if "WSL2" in self.server.platform else None,
                "windowsHelper": windows_helper() if "WSL2" in self.server.platform else None,
                "x11IsolationRequired": desktop_display == "x11-needs-xephyr",
                "managedServiceInstalled": managed_installation == "Installed",
                "managedInstallation": managed_installation,
                "serviceVersion": service_version() if managed_installation == "Installed" else None,
                "managedRetained": retained,
                "managedRemovalMode": removal_mode,
                "managedUpdatePending": (state / "managed-update.json").is_file(),
                "commands": {name: shutil.which(name) for name in ("hermes", "docker", "systemctl")},
                "defaultPath": str(self.server.workspace.home / "hermes-work"),
                "pending": self.server.workspace.pending() + pending_operations(self.server.workspace.state),
            })
        else:
            self.reply(404, {"error": "Unknown route. Reload the page from the current HCM launch URL."})

    def check_managed_review(self):
        if time.monotonic() >= self.server.managed_deadline:
            self.server.plans.pop("managed", None)
            self.server.deletion = None
            raise ValueError("The managed review expired. Review the current plan again.")

    def do_POST(self):
        if not self.allowed(api=True):
            self.reply(403, {"error": "Request refused. Reopen the private launch URL from the running HCM terminal."})
            return
        if self.path in {"/api/docker-remove/plan", "/api/docker-remove/apply"}:
            self.reply(409, {"error": DOCKER_REMOVAL_RETIRED})
            return
        if self.server.restart_required:
            self.reply(409, {"error": "HCM was updated. Relaunch it from its standard installation path before making changes."})
            return
        if self.path.startswith("/api/files/"):
            self.file_browser()
            return
        # A response can reach a client just before the previous handler
        # releases this lock. Give that handler time to finish its cleanup.
        if not self.server.lock.acquire(timeout=0.2):
            self.reply(409, {"error": "Another change is in progress. Wait for the current operation to finish before starting another."})
            return
        managed_started = False
        try:
            if self.server.popup and self.server.popup[0].poll() is None:
                self.reply(409, {"error": "A privileged terminal is running. Complete or cancel the operation in the open terminal first."})
                return
            if self.server.vendor_job and self.server.vendor_job[0].is_alive():
                self.reply(409, {"error": "A user operation is in progress. Wait for the current operation to finish before starting another."})
                return
            length = int(self.headers.get("Content-Length", "0"))
            if not (0 < length <= 8192) or self.headers.get("Content-Type") != "application/json":
                raise ValueError("Expected a small JSON request. Reload HCM and submit the form again.")
            request = json.loads(self.rfile.read(length))
            if not isinstance(request, dict):
                raise ValueError("Expected a JSON object. Reload HCM and submit the form again.")
            if self.path == "/api/workflow/plan":
                if set(request) != {"operation"} or request["operation"] not in ("setup", "upgrade"):
                    raise ValueError("Choose setup or upgrade.")
                self.server.workflow = review_workflow(self.server, request["operation"])
                self.reply(200, self.server.workflow)
            elif self.path in ("/api/workflow/apply", "/api/workflow/cancel"):
                approved = self.server.plans.pop("workflow", None)
                if (not approved or request != {"code": approved[0]} or time.monotonic() >= self.server.managed_deadline):
                    raise ValueError("Review the current workflow again.")
                if self.path.endswith("/cancel"):
                    self.server.workflow = {"status": "cancelled"}
                    self.reply(200, self.server.workflow)
                else:
                    record = self.server.workspace.state / ("workflow-" + approved[0] + ".json")
                    write_record(record, {"status": "pending"})
                    self.server.workflow = record
                    worker = threading.Thread(target=execute_workflow, args=(self.server, approved[1], record))
                    self.server.vendor_job = (worker, record)
                    worker.start()
                    self.reply(202, {"status": "pending"})
            elif self.path in ("/api/managed/desktop/stop", "/api/managed/desktop/restart"):
                role, reference = request.get("environment"), request.get("reference")
                operation = self.path.rsplit("/", 1)[1]
                if (role not in ("cloud", "local") or set(request) != {"environment", "reference"}
                        or not isinstance(reference, str) or not re.fullmatch(r"[0-9a-f]{64}", reference)):
                    raise ValueError("Review the running environment before confirming the change.")
                from hcm.desktop_client import open_gateway
                state = self.server.workspace.state
                token = managed_files.owner_token(state)
                process = self.server.desktop_processes.get(role)

                def change_environment():
                    connection, result = open_gateway(role, operation, token, action={"actionReference": reference})
                    connection.close()
                    if process is not None and process.poll() is None:
                        process.terminate()
                    return result

                if operation == "stop":
                    self.reply(200, change_environment())
                else:
                    pending = state / f"service-{secrets.token_hex(12)}.json"
                    write_record(pending, {"status": "pending", "message": "Verifying the restarted managed gateway."})

                    def restart():
                        try:
                            if change_environment() != {"status": "verified"}:
                                raise ValueError("Restart result unavailable.")
                        except (OSError, ValueError):
                            write_record(pending, {"status": "failed",
                                                   "message": "Restart was not verified. Rescan Agents and review the current environment before retrying."})
                        else:
                            write_record(pending, {"status": "verified",
                                                   "message": "The managed gateway restarted. Open Desktop to reconnect."})

                    worker = threading.Thread(target=restart)
                    self.server.vendor_job = (worker, pending)
                    worker.start()
                    self.reply(202, {"status": "pending"})
            elif self.path == "/api/managed/desktop/reset":
                from hcm.desktop_client import reset_preferences
                role = request.get("environment")
                if (role not in ("cloud", "local") or set(request) != {"environment", "confirm"}
                        or request["confirm"] is not True):
                    raise ValueError("Choose Local or Cloud and confirm Reset Desktop settings in Components.")
                current = self.server.desktop_processes.get(role)
                if current is not None and current.poll() is None:
                    raise ValueError("Close this environment's Desktop window before resetting its settings.")
                reset_preferences(self.server.workspace.state, role)
                self.reply(200, {"status": "reset"})
            elif self.path == "/api/managed/desktop":
                role = request.get("environment")
                refs = {"actionReference", "switchReference"}
                from hcm.desktop_client import desktop_lock, display_problem, display_state, installed_version, open_gateway
                if (role not in ("cloud", "local") or request.keys() - ({"environment"} | refs)
                        or (self.server.desktop is None and installed_version(self.server.workspace.state) is None)):
                    raise ValueError("Choose an environment and configure the official Hermes Agent Desktop package.")
                if problem := display_problem(display_state(os.environ), "WSL2" in self.server.platform):
                    raise ValueError(problem)
                args = [sys.executable, "-m", "hcm.desktop_client", str(self.server.workspace.state), role]
                if self.server.desktop is not None:
                    args.append(str(self.server.desktop))
                for key, flag in (("actionReference", "--action-reference"), ("switchReference", "--switch-reference")):
                    if key in request:
                        value = request[key]
                        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                            raise ValueError("Rescan and review the current environment before launching.")
                        args.extend((flag, value))
                current = self.server.desktop_processes.get(role)
                with desktop_lock(self.server.workspace.state, role) as acquired:
                    launching = not acquired or (current is not None and current.poll() is None)
                if not launching:
                    self.server.desktop_processes[role] = subprocess.Popen(
                        args, stdin=subprocess.DEVNULL, start_new_session=True)
                else:
                    try:
                        connection, result = open_gateway(role, "status", managed_files.owner_token(self.server.workspace.state))
                        connection.close()
                        if result.get("status") == "connected":
                            self.reply(200, {"status": "already-open"})
                            return
                    except (OSError, ValueError):
                        pass
                self.reply(202, {"status": "launching"})
            elif self.path in ("/api/hcm-update/plan", "/api/hcm-update/apply"):
                from hcm import application_update

                state, home = self.server.workspace.state, self.server.workspace.home
                if self.path.endswith("/plan"):
                    if request:
                        raise ValueError("Review the official HCM release and current installation.")
                    path = application_update.target(home)
                    installed = self.server.app_version
                    try:
                        package = application_update.release()
                    except (OSError, ValueError, HTTPException, KeyError, TypeError):
                        raise ValueError("No verified HCM release is available. Check again after a stable release is published.") from None
                    if not offers_hcm(installed, package["version"]):
                        raise ValueError("No compatible newer HCM package was found for the current installation.")
                    plan = {"release": package, "identity": application_update.identity(path), "target": str(path),
                            "effect": "Install the reviewed HCM package and keep the previous directory. Relaunch HCM after installation.",
                            "settings": [f"{installed} → {package['version']}", "SHA-256 " + package["sha256"]]}
                    code = code_for(plan)
                    self.server.plans.clear()
                    self.server.plans["hcm-update"] = (code, plan)
                    self.reply(200, {"code": code, **plan})
                else:
                    approved = self.server.plans.get("hcm-update")
                    if not approved or approved[0] != request.get("code"):
                        raise ValueError("Review the official HCM package before confirming its update.")
                    code, plan = self.server.plans.pop("hcm-update")
                    pending = state / f"service-{code}.json"
                    write_record(pending, {"status": "pending", "message": "Verifying the official HCM package."})

                    def apply_hcm_update():
                        self.server.restart_required = application_update.install(home, plan, pending)

                    worker = threading.Thread(target=apply_hcm_update)
                    self.server.vendor_job = (worker, pending)
                    self.server.restart_required = True
                    worker.start()
                    self.reply(202, {"status": "pending"})
            elif self.path == "/api/windows-helper/open":
                if request or "WSL2" not in self.server.platform:
                    raise ValueError("Open the helper from HCM in Ubuntu on WSL2.")
                self.reply(200, windows_helper(start=True))
            elif self.path == "/api/desktop/choose":
                self.reply(200, {"source": choose_desktop_appimage()})
            elif self.path in ("/api/desktop/plan", "/api/desktop/apply"):
                from hcm.desktop_client import check_install_receipt, install_package, installed_package_evidence
                state = self.server.workspace.state
                if self.path.endswith("/plan"):
                    source = request.get("source")
                    if request.keys() - {"source", "operation"} or (source and (not isinstance(source, str) or
                            len(source) > 4096 or not Path(source).is_absolute())):
                        raise ValueError("Supply an absolute path to a matching official AppImage, or leave it empty to download.")
                    try:
                        release = versions.linux_desktop_release()
                    except (ValueError, OSError, HTTPException):
                        raise ValueError("The official Linux release metadata could not be verified. Check your connection and retry.") from None
                    desktop = installed_package_evidence(state)
                    comparison = versions.comparison("hermes", desktop["version"], release["version"])
                    operation = ("install" if desktop["status"] == "absent" else
                                 "update" if comparison == "Newer version available" else "repair")
                    if request.get("operation", operation) != operation:
                        raise ValueError("This operation does not match the current versions. Select Check official Linux release and review again.")
                    effect = "Verify and install the packaged Desktop."
                    if operation == "repair":
                        if comparison == "Installed version is newer":
                            effect = f"Downgrade Desktop from {desktop['version']} to {release['version']}."
                        elif comparison == "Up to date":
                            effect = f"Repair the same Desktop version ({release['version']})."
                        else:
                            effect = "Version comparison unknown. Check the installed version before replacing Desktop."
                    plan = {"release": release, "source": source or None, "targetVersion": release["version"],
                            "operation": operation, "comparison": comparison, "installedPackage": desktop,
                            "installedVersion": desktop["version"], "sha512": release["sha512"],
                            "url": release["url"], "settings": [f"{release['architecture']} · {release['size']:,} bytes"],
                            "effect": effect + " Keep the previous package and both Hermes environments."}
                    code = code_for(plan)
                    self.server.plans.clear()
                    self.server.plans["desktop"] = (code, plan)
                    self.reply(200, {"code": code, **plan})
                else:
                    approved = self.server.plans.get("desktop")
                    if not approved or request.get("code") != approved[0]:
                        raise ValueError("Review the exact Desktop package before installing.")
                    code, plan = self.server.plans.pop("desktop")
                    check_install_receipt(state, plan)
                    record = state / f"desktop-{code}.json"
                    write_record(record, {"status": "pending", "message": "Checking the official Desktop release."})
                    worker = threading.Thread(target=install_package, args=(state, plan, record))
                    self.server.vendor_job = (worker, record)
                    worker.start()
                    self.reply(202, {"status": "pending"})
            elif self.path in ("/api/agents/create/plan", "/api/agents/create/apply",
                             "/api/agents/tooling/plan", "/api/agents/tooling/apply"):
                self.server.plans.pop("create", None)
                self.server.plans.pop("tooling", None)
                self.reply(410, {"error": "Create and initialise profiles in Hermes."})
            elif self.path in ("/api/hermes/plan", "/api/hermes/apply",
                               "/api/hermes-upgrade/plan", "/api/hermes-upgrade/apply"):
                self.server.plans.pop("hermes", None)
                self.server.plans.pop("hermes-upgrade", None)
                self.reply(410, {"error": "Prepare protected Hermes runtimes from Agents. Independent host installations are preserved."})
            elif self.path == "/api/legacy-gateway-migrate/plan" and request.get("remove") is not True:
                saved = self.server.plans.get("legacy-gateway-migrate")
                if saved and saved[1].get("removeOnly") is not True:
                    del self.server.plans["legacy-gateway-migrate"]
                self.reply(410, {"error": "Independent gateways are preserved. Only reviewed removal is supported."})
            elif self.path == "/api/prerequisite/plan" and request.get("kind") in ("group", "remove-group"):
                saved = self.server.plans.get("prerequisite")
                if saved and saved[1].get("kind") in ("group", "remove-group"):
                    del self.server.plans["prerequisite"]
                self.reply(410, {"error": "HCM does not change Docker group membership. Existing access is preserved."})
            elif self.path in ("/api/versions/check", "/api/models/detect"):
                app = request.get("app") if self.path == "/api/versions/check" else None
                if "WSL2" in self.server.platform and app not in ("hcm", "managed-agent", "desktop-linux", "desktop-windows"):
                    raise ValueError("Available on native Ubuntu only. Use the Windows companion for Windows changes.")
                if app == "hcm":
                    from hcm import application_update
                    if set(request) != {"app"}:
                        raise ValueError("Choose Check HCM release without extra fields.")
                    try:
                        package = application_update.release()
                    except (OSError, ValueError, HTTPException, KeyError, TypeError):
                        self.reply(200, {"latest": None, "status": "Unavailable", "url": None})
                    else:
                        available = offers_hcm(self.server.app_version, package["version"])
                        self.reply(200, {"latest": package["version"], "url": package["url"],
                                         "status": "Update available" if available else "No update available"})
                elif app == "desktop-linux":
                    if set(request) != {"app"}:
                        raise ValueError("Choose the current Linux Desktop architecture.")
                    try:
                        package = versions.linux_desktop_release()
                    except (OSError, ValueError, HTTPException):
                        self.reply(200, {"latest": None, "status": "Official Linux release metadata unavailable."})
                    else:
                        from hcm.desktop_client import installed_version

                        current = installed_version(self.server.workspace.state)
                        self.reply(200, {"latest": package["version"], "architecture": package["architecture"],
                                         "url": package["url"], "comparison": versions.comparison("hermes", current, package["version"]),
                                         "status": "Official Linux package identified. Verify package bytes before installation."})
                elif app == "desktop-windows":
                    if set(request) != {"app"} or "WSL2" not in self.server.platform:
                        raise ValueError("Check Windows Desktop from its managed WSL2 distribution.")
                    from hcm.windows_desktop import windows_desktop_package

                    arch = {"x86_64": "x64", "aarch64": "arm64"}.get(os.uname().machine)
                    try:
                        release, _ = versions.official_hermes_release()
                        package = windows_desktop_package(release, arch, versions.fetch) if release else None
                    except (OSError, ValueError, HTTPException, KeyError, TypeError):
                        package = None
                    self.reply(200, {"latest": package["version"] if package else None, "architecture": arch,
                                     "status": "Official Windows package identified." if package else "Official Windows release metadata unavailable."})
                elif app == "managed-agent":
                    if set(request) != {"app"}:
                        raise ValueError("Review the current managed runtime before checking available releases.")
                    with self.server.file_client.request("GET", "/status?store=library&path=", self.server.token) as response:
                        installed = json.load(response) if response.status == 200 else {}
                    self.reply(200, {"installed": installed.get("agentVersion"), "image": installed.get("image"),
                                     **versions.check("hermes", installed.get("agentVersion"))})
                elif self.path == "/api/versions/check":
                    app = request.get("app")
                    release = versions.check(app, request.get("installed"))
                    if app == "hermes" and release["status"] == "Newer version available":
                        try:
                            vendor.upgrade_checkout(self.server.workspace.home)
                            vendor.upgrade_terminal()
                        except (OSError, ValueError) as error:
                            release["upgradeReason"] = str(error) if isinstance(error, ValueError) else "HCM could not verify the Hermes checkout."
                    if app == "studio" and release["status"] == "Newer version available":
                        try:
                            versions.upgrade_directory(self.server.workspace.home)
                        except ValueError as error:
                            release["upgradeReason"] = str(error)
                    self.reply(200, release)
                else:
                    raise ValueError("Source management has retired. Rescan Local providers instead.")
            elif self.path in ("/api/studio-remove/plan", "/api/studio-remove/apply"):
                if "WSL2" in self.server.platform:
                    raise ValueError("Available on native Ubuntu only.")
                home = self.server.workspace.home
                if self.path.endswith("/plan"):
                    plan = versions.studio_remove_plan(home, request.get("path"))
                    code = code_for(plan)
                    self.server.plans.clear()
                    self.server.plans["studio-remove"] = (code, plan)
                    self.reply(200, {"code": code, **plan})
                else:
                    approved = self.server.plans.get("studio-remove")
                    if not approved or request.get("code") != approved[0]:
                        raise ValueError("Review the AppImage before confirming.")
                    del self.server.plans["studio-remove"]
                    self.reply(200, versions.apply_studio_remove(home, approved[1]))
            elif self.path in ("/api/studio-upgrade/plan", "/api/studio-upgrade/apply"):
                if "WSL2" in self.server.platform:
                    raise ValueError("Available on native Ubuntu only.")
                home, state = self.server.workspace.home, self.server.workspace.state
                route = self.path.split("/")[2]
                if self.path.endswith("/plan"):
                    plan = versions.studio_plan(home, request.get("targetVersion"))
                    code = code_for(plan)
                    self.server.plans.clear()
                    self.server.plans[route] = (code, plan)
                    self.reply(200, {"code": code, **plan})
                else:
                    approved = self.server.plans.get(route)
                    if approved is None or request.get("code") != approved[0]:
                        raise ValueError("Review the upgrade plan before confirming.")
                    code, plan = self.server.plans.pop(route)
                    record = state / f"vendor-{code}.json"
                    write_record(record, {"status": "pending", "plan": plan})
                    worker = threading.Thread(target=versions.apply_studio, args=(home, plan, record))
                    self.server.vendor_job = (worker, record)
                    worker.start()
                    self.reply(202, {"status": "pending"})
            elif self.path.startswith(("/api/workspace/", "/api/agents/")) and self.path not in (
                    "/api/agents/sandbox-prepare/plan", "/api/agents/sandbox-prepare/apply"):
                slot = self.path.split("/")[3] if self.path.startswith("/api/agents/") else "workspace"
                if slot in ("access", "folders", "credentials", "delete", "modify", "dispatch", "workspace"):
                    self.server.plans.pop(slot, None)
                self.reply(410, {"error": "Host profile changes are retired. Use the protected stores in Agents."})
            elif self.path == "/api/maintenance/plan":
                if request.get("action") in ("hermes-update", "hermes-replace", "image", "gateway-repair"):
                    raise ValueError("The selected action has no verified managed target. Independent host installations are preserved. Rescan Agents and select a protected environment.")
                plan = maintenance.preview(self.server.workspace.home, self.server.workspace.state, request)
                if plan["action"] == "provider-startup":
                    if set(request) != {"action", "server", "enable", "reference"}:
                        raise ValueError("Check startup before reviewing this change.")
                    self.server.startup_deadline = time.monotonic() + 180
                    code = secrets.token_hex(16)
                else:
                    code = code_for(plan)
                self.server.plans.clear()
                self.server.plans["maintenance"] = (code, plan)
                self.reply(200, {"code": code, **plan})
            elif self.path == "/api/maintenance/apply":
                approved = self.server.plans.get("maintenance")
                if approved is None or request.get("code") != approved[0]:
                    raise ValueError("Review the maintenance plan before confirming.")
                code, plan = approved
                if plan["action"] == "backups" and request.get("confirmation") != "REMOVE BACKUPS":
                    raise ValueError("Type REMOVE BACKUPS exactly to confirm permanent removal.")
                del self.server.plans["maintenance"]
                if plan["action"] == "provider-startup" and time.monotonic() >= self.server.startup_deadline:
                    raise ValueError("Startup review expired. Check startup settings again.")
                state = self.server.workspace.state
                pending = state / f"service-{code}.json"
                write_record(pending, {"status": "pending", "plan": plan})
                worker = threading.Thread(target=maintenance.run,
                                          args=(self.server.workspace.home, state, plan, pending))
                self.server.vendor_job = (worker, pending)
                worker.start()
                self.reply(202, {"status": "pending"})
            elif self.path == "/api/models/plan":
                if request.get("action") in ("configure-profile", "verify-profile"):
                    raise ValueError("The selected managed default agent has no verified model route. Configure and test the selected environment’s connection in Models.")
                raise ValueError("Source management has retired. Review LM Studio in Local Hermes.")
            elif self.path == "/api/managed/check-cloud":
                from hcm.desktop_client import open_gateway
                reference = request.get("reference")
                if set(request) != {"reference"} or not isinstance(reference, str) or not re.fullmatch(r"[0-9a-f]{64}", reference):
                    raise ValueError("Rescan Cloud before checking connectivity.")
                connection, result = open_gateway("cloud", "check-cloud", managed_files.owner_token(self.server.workspace.state),
                                                  action={"actionReference": reference})
                connection.close()
                self.reply(200, result)
            elif self.path == "/api/models/default-test":
                reference = request.get("reference")
                if set(request) != {"reference"} or not isinstance(reference, str) or not re.fullmatch(r"[0-9a-f]{64}", reference):
                    raise ValueError("Review the Local route and rescan before testing the default agent.")
                state = self.server.workspace.state
                pending = state / f"local-test-{secrets.token_hex(12)}.json"
                write_record(pending, {"status": "pending", "message": "Testing the default agent through the approved Local model."})

                from hcm.managed_desktop import LocalTestFailed

                def test_default():
                    try:
                        from hcm.desktop_client import open_gateway
                        connection, result = open_gateway("local", "test-local", managed_files.owner_token(state),
                                                          action={"actionReference": reference})
                        connection.close()
                        if result != {"status": "verified"}:
                            raise ValueError("Unverified Local test result.")
                    except LocalTestFailed as error:
                        write_record(pending, {"status": "failed", "message": str(error)})
                    except (OSError, ValueError):
                        write_record(pending, {"status": "failed",
                                               "message": "The Local default-agent test could not be verified. Check the approved model and effective settings in Inference."})
                    else:
                        write_record(pending, {"status": "verified",
                                               "message": "The Local default agent replied through the approved model route."})

                worker = threading.Thread(target=test_default)
                self.server.vendor_job = (worker, pending)
                worker.start()
                self.reply(202, {"status": "pending"})
            elif self.path == "/api/models/apply":
                raise ValueError("This plan has retired. Rescan Local providers.")
            elif self.path == "/api/agents/sandbox-prepare/plan":
                kind = "sandbox-prepare"
                home, state = self.server.workspace.home, self.server.workspace.state
                plan = profile_management.preview(home, state, kind, request)
                code = code_for(plan)
                self.server.plans.clear()
                self.server.plans[kind] = (code, plan)
                self.reply(200, {"code": code, **plan})
            elif self.path == "/api/agents/sandbox-prepare/apply":
                kind = "sandbox-prepare"
                approved = self.server.plans.get(kind)
                if approved is None or not hmac.compare_digest(approved[0], str(request.get("code", ""))):
                    raise ValueError("Review the agent plan before confirming.")
                code, plan = approved
                if request.get("confirmation") != plan["name"]:
                    raise ValueError("Type the profile name exactly to confirm deletion.")
                del self.server.plans[kind]
                home, state = self.server.workspace.home, self.server.workspace.state
                pending = state / f"agent-operation-{code}.json"
                write_record(pending, {"status": "pending", "plan": plan})
                task = profile_management.run
                worker = threading.Thread(target=task, args=(home, state, plan, pending))
                self.server.vendor_job = (worker, pending)
                worker.start()
                self.reply(202, {"status": "pending"})
            elif self.path == "/api/ssh-key/plan":
                if "WSL2" not in self.server.platform:
                    raise ValueError("Windows Desktop keys apply only to WSL2.")
                home = self.server.workspace.home
                port = ssh_setup.managed_port(home.owner())
                plan = ssh_setup.key_plan(home, request.get("key"), port)
                code = code_for(plan)
                self.server.plans.clear()
                self.server.plans["ssh-key"] = (code, plan)
                self.reply(200, {"code": code, "target": plan["target"], "fingerprint": plan["fingerprint"], "port": port})
            elif self.path == "/api/ssh-key/apply":
                approved = self.server.plans.get("ssh-key")
                if approved is None or request.get("code") != approved[0]:
                    raise ValueError("Preview the key again before confirming.")
                code, plan = approved
                del self.server.plans["ssh-key"]
                if ssh_setup.managed_port(self.server.workspace.home.owner()) != plan["port"]:
                    raise ValueError("The active WSL SSH port changed after preview. Refresh SSH settings and preview the key again.")
                self.reply(200, ssh_setup.apply_key(self.server.workspace.home, self.server.workspace.state, plan, code))
            elif self.path == "/api/service/plan":
                if request.get("kind") in ("engine", "desktop", "gateway-install", "gateway-start", "gateway-restart", "gateway-repair"):
                    raise ValueError("The selected action requires a verified managed runtime or engine service. Check Docker and complete protected setup in Agents.")
                plan = services.preview(self.server.workspace.home, request.get("kind"))
                planned = {**plan, "argv": [["/usr/bin/setpriv", "--no-new-privs", *argv] for argv in plan["actions"]]}
                code = code_for(planned)
                self.server.plans.clear()
                self.server.plans["service"] = (code, plan)
                self.reply(200, {"code": code, **planned})
            elif self.path == "/api/service/apply":
                approved = self.server.plans.get("service")
                if approved is None or request.get("code") != approved[0]:
                    raise ValueError("Preview the user operation again before confirming.")
                code, plan = approved
                del self.server.plans["service"]
                record = self.server.workspace.state / f"service-{code}.json"
                write_record(record, {"status": "pending", "plan": plan})
                worker = threading.Thread(target=services.run, args=(self.server.workspace.home, plan, record))
                self.server.vendor_job = (worker, record)
                worker.start()
                self.reply(202, {"status": "pending"})
            elif self.path == "/api/managed/confirm-delete":
                # The first action issues a token for this plan. The second consumes it.
                self.server.deletion = None
                approved = self.server.plans.get("managed")
                if set(request) == {"cancel"}:
                    self.server.plans.pop("managed", None)
                    self.reply(200, {"cancelled": True})
                    return
                if (set(request) != {"code"} or approved is None or request["code"] != approved[0]
                        or approved[1].get("removalMode") != "delete"):
                    raise ValueError("Review the uninstall again before deleting data.")
                self.check_managed_review()
                token = secrets.token_urlsafe(32)
                self.server.deletion = (token, approved[0], time.monotonic() + DELETE_CONFIRMATION_SECONDS)
                self.reply(200, {"confirmation": token})
            elif self.path in ("/api/managed/plan", "/api/docker/plan", "/api/wsl/plan", "/api/wsl-restore/plan",
                               "/api/ssh/plan", "/api/prerequisite/plan", "/api/agent-sandbox/plan", "/api/ssh-remove/plan", "/api/legacy-gateway-migrate/plan"):
                sudo_terminal()
                kind = self.path.split("/")[2]
                nonce = secrets.token_hex(16)
                if kind == "managed":
                    if request.get("operation") in {"inspect-storage", "inspect-cloud"} and set(request) != {"operation"}:
                        raise ValueError("Inspect without selecting a change.")
                    request = retention_request(request, self.server.popup)
                    if request.get("operation") in ("assign-servers", "windows-startup", "system-startup") and set(request) != {"operation", "reference", "assignments"}:
                        raise ValueError("Review only changed server assignments.")
                    vendor = request.get("modelVendor")
                    if vendor == "windows-lmstudio" and "WSL2" not in self.server.platform:
                        raise ValueError("Review Windows model pairing from the managed Ubuntu WSL2 distribution.")
                    plan = managed_plan(self.server.workspace.state, nonce, request.get("operation", "install"),
                                        request.get("reference"), request.get("environment"), request.get("profiles"),
                                        request.get("profile"), request.get("keys"), request.get("backup"),
                                        model=request.get("model"), generation=request.get("generation"),
                                        model_vendor=vendor, mode=request.get("removalMode"), choice=request.get("choice"),
                                        assignments=request.get("assignments"))
                elif kind == "wsl":
                    plan = wsl_plan(self.server.workspace.state, nonce)
                elif kind == "wsl-restore":
                    plan = wsl_restore_plan(self.server.workspace.state, nonce)
                elif kind == "ssh":
                    plan = ssh_plan(self.server.workspace.state, nonce, request.get("port", ssh_setup.PORT))
                elif kind == "docker":
                    plan = {**docker_plan(), "nonce": nonce}
                elif kind == "legacy-gateway-migrate":
                    plan = legacy_gateway_plan(self.server.workspace.state, nonce,
                                               request.get("unit"), request.get("remove", False))
                elif kind == "ssh-remove":
                    plan = ssh_remove_plan(request.get("package"), nonce)
                elif kind == "agent-sandbox":
                    plan = agent_sandbox_plan(self.server.workspace.state, request.get("name"), nonce)
                else:
                    requested = request.get("kind")
                    if not isinstance(requested, str):
                        raise ValueError("Choose a prerequisite.")
                    plan = {**prerequisite_plan(requested), "nonce": nonce}
                code = code_for(plan)
                self.server.plans.clear()
                self.server.plans[kind] = (code, plan)
                if kind == "managed":
                    self.server.deletion = None
                    self.server.managed_deadline = time.monotonic() + MANAGED_REVIEW_SECONDS
                self.reply(200, {"code": code, **plan})
            elif self.path in ("/api/managed/apply", "/api/docker/apply", "/api/wsl/apply", "/api/wsl-restore/apply",
                               "/api/ssh/apply", "/api/prerequisite/apply", "/api/agent-sandbox/apply", "/api/ssh-remove/apply", "/api/legacy-gateway-migrate/apply"):
                kind = self.path.split("/")[2]
                approved = self.server.plans.get(kind)
                if approved is None or request.get("code") != approved[0]:
                    raise ValueError("Review this plan before confirming.")
                if kind == "managed":
                    self.check_managed_review()
                code, plan = approved
                deletion, self.server.deletion = self.server.deletion, None
                if kind == "managed" and plan.get("removalMode") == "delete" and (
                        deletion is None or deletion[1] != code or time.monotonic() >= deletion[2]
                        or not hmac.compare_digest(deletion[0].encode(), str(request.get("confirmation", "")).encode())):
                    self.server.plans.pop(kind)
                    raise ValueError("The deletion confirmation expired or was already used. Review the uninstall again.")
                if kind == "managed" and plan.get("operation") in {"cloud-provider-online", "cloud-add-openrouter"} and request.get("confirmation") != "cloud-online":
                    raise ValueError("Review and confirm network access for Cloud sign-in.")
                if kind == "managed" and plan.get("approval", {}).get("authentication") == "disabled":
                    raise ValueError("This approval is retired. Rescan and review authenticated LM Studio access.")
                if kind == "managed" and plan.get("operation") == "recheck" and request.get("confirmation") != "REVIEWED":
                    raise ValueError("Confirm that exposed authorisations have been reviewed.")
                if kind == "managed" and plan.get("operation") == "remove-profile" and request.get("confirmation") != plan["profile"]:
                    raise ValueError("Type the exact profile name to confirm removal.")
                if kind == "managed" and plan.get("operation") in {"restore", "migrate-storage", "migrate-image"}:
                    confirmation = "RESTORE" if plan["operation"] == "restore" else "MIGRATE"
                    if request.get("confirmation") != confirmation:
                        raise ValueError("Type the exact maintenance confirmation.")
                if kind == "managed" and plan.get("operation") == "remove-managed" and plan.get("removalMode") is None and request.get("confirmation") != "REMOVE":
                    raise ValueError("Type REMOVE to confirm removal of the reviewed managed software.")
                if kind == "ssh-remove" and plan["package"] and request.get("confirmation") != "openssh-server":
                    raise ValueError("Type openssh-server exactly to confirm package removal.")
                if kind == "agent-sandbox" and request.get("confirmation") != plan["name"]:
                    raise ValueError("Type the profile name exactly to confirm the sandbox removal.")
                del self.server.plans[kind]
                current = current_plan(self.server.workspace.state, plan)
                if current != plan:
                    raise ValueError(plan_change(plan, current))
                terminal = sudo_terminal()
                state = self.server.workspace.state
                record = state / f"privilege-{code}.json"
                write_record(record, {"status": "pending", "plan": plan})
                try:
                    process = subprocess.Popen([terminal, "-T", "Hermes Container Manager",
                                                "-e", sys.executable, "-m", "hcm.privilege", str(state), code])
                except OSError:
                    raise ValueError("Could not launch xterm. Test xterm from your Ubuntu desktop terminal. "
                                     "On WSL2 check WSLg, then review a new plan.") from None
                managed_started = kind == "managed"
                self.server.popup = (process, record)
                self.reply(202, {"status": "pending"})
            else:
                self.reply(404, {"error": "Unknown route. Reload the page from the current HCM launch URL."})
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
            # A managed apply 409 guarantees no launch. Never convert a lost acknowledgement to refusal.
            if managed_started:
                raise
            message = operation_error(error)
            self.reply(409, {"error": message})
        finally:
            self.server.lock.release()


def offers_hcm(installed, release):
    current = installed.removesuffix("-dev")
    return (versions.comparison("hermes", current, release) == "Newer version available"
            or (installed.endswith("-dev") and current == release))


def platform(require_display=True):
    if os.getuid() == 0:
        raise ValueError("Launch as your regular user. Restart HCM without sudo.")
    release = dict(line.split("=", 1) for line in Path("/etc/os-release").read_text().splitlines() if "=" in line)
    version = tuple(int(x) for x in release["VERSION_ID"].strip('"').split("."))
    if release.get("ID", "").strip('"') != "ubuntu" or version < (24, 4):
        raise ValueError("Ubuntu 24.04 or later is required. Check your version with lsb_release -ds and use a supported Ubuntu installation.")
    kernel = os.uname().release.lower()
    if "microsoft" in kernel and "wsl2" not in kernel:
        raise ValueError("WSL2 is required. In Windows PowerShell, run wsl --list --verbose. Back up any WSL1 distribution before converting it with wsl --set-version <distribution> 2.")
    if require_display and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise ValueError("A graphical session is required. Start HCM from your Ubuntu desktop terminal, not a text-only console.")
    if require_display and "wsl2" in kernel and not Path("/mnt/wslg").is_dir():
        raise ValueError("WSLg is required. Save all WSL work. In Windows PowerShell run wsl --update and then wsl --shutdown. Reopen Ubuntu.")
    return "WSL2 Ubuntu" if "wsl2" in kernel else "Native Ubuntu"


APPLICATION_ENTRY = "hermes-config-manager.desktop"


def register_menu(home, label):
    """Only the standard native installation owns the manager menu entry."""
    from hcm.application_update import target
    from hcm.desktop_client import register_entries
    if label == "Native Ubuntu":
        try:
            register_entries(home, target(home) / "hermes-config-manager", {APPLICATION_ENTRY: None})
        except (OSError, ValueError):
            return


SESSION_SOCKET = "session.sock"
SESSION_URL = re.compile(r"http://127\.0\.0\.1:[0-9]{1,5}/#[A-Za-z0-9_-]{43}")


@contextmanager
def session_address(state):
    """Reach the private state directory by descriptor. Socket paths have a short length limit."""
    folder = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        yield f"/proc/self/fd/{folder}/{SESSION_SOCKET}"
    finally:
        os.close(folder)


@contextmanager
def session_handoff(state, url):
    """Give the live URL to the same user for as long as this process runs. Never store it."""
    (state / SESSION_SOCKET).unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        with session_address(state) as address:
            listener.bind(address)
        os.chmod(state / SESSION_SOCKET, 0o600)
        listener.listen(4)

        def answer():
            while True:
                try:
                    client, _ = listener.accept()
                except OSError:
                    return
                with client:
                    try:
                        if managed_files.peer(client) == os.getuid():
                            client.settimeout(2)
                            client.sendall(url.encode("ascii"))
                    except OSError:
                        continue

        threading.Thread(target=answer, daemon=True).start()
        try:
            yield
        finally:
            (state / SESSION_SOCKET).unlink(missing_ok=True)


def live_session(state):
    """Ask the process holding the session lock for its URL."""
    for _ in range(20):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client, session_address(state) as address:
                client.settimeout(2)
                client.connect(address)
                if managed_files.peer(client) != os.getuid():
                    break
                url = b""
                while block := client.recv(256):
                    url += block
                    if len(url) > 256:
                        break
                url = url.decode("ascii")
                if SESSION_URL.fullmatch(url):
                    return url
        except (OSError, UnicodeError):
            pass
        # The other process may still be starting.
        time.sleep(0.1)
    raise ValueError("Hermes Container Manager is already running but its session did not answer. "
                     "Close its terminal window, then open it again from the menu.")


def open_browser(url, label):
    wsl = "WSL2" in label
    opener = shutil.which("powershell.exe" if wsl else "xdg-open")
    if not opener:
        print("No browser opener was found. Open the private address above in your browser.", flush=True)
        return
    args = ["-NoProfile", "-Command", f"Start-Process '{url}'"] if wsl else [url]
    try:
        subprocess.Popen([opener, *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        print("The browser could not be opened. Open the private address above in your browser.", flush=True)


def stop_with_window(server):
    """End the session with the Windows console that owns this process's standard input."""
    def wait():
        try:
            while os.read(0, 4096):
                pass
        except OSError:
            pass
        server.shutdown()

    threading.Thread(target=wait, daemon=True).start()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--windows-session", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--no-open", action="store_true", help="Print the URL without opening the browser.")
    parser.add_argument("--report", action="store_true", help="Write a sanitized diagnostic report under report/.")
    parser.add_argument("--desktop", choices=("cloud", "local"), help="Launch the selected contained Hermes Desktop client.")
    parser.add_argument("--desktop-app", type=Path, help="Local copy of the official Hermes Agent Desktop AppImage.")
    parser.add_argument("--desktop-action-reference", help="Reviewed action reference for an explicit Desktop launch.")
    parser.add_argument("--desktop-switch-reference", help="Confirmed reference for stopping the active role.")
    args = parser.parse_args()
    try:
        label = platform(require_display=not (args.report or args.no_open))
        if args.windows_session and "WSL2" not in label:
            raise ValueError("Use the Windows Start menu entry for the configured WSL2 distribution.")
        home = Path.home()
        state = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state") / "hermes-config-manager"
        private_directory(state)
        if not (args.report or args.desktop or args.windows_session or args.no_open):
            register_menu(home, label)
        if args.desktop:
            if args.report:
                raise ValueError("Choose Desktop or the diagnostic report.")
            from hcm.desktop_client import launch
            action = {key: value for key, value in (("actionReference", args.desktop_action_reference),
                                                    ("switchReference", args.desktop_switch_reference)) if value}
            return launch(state, args.desktop, args.desktop_app, action=action)
        if args.report:
            directory = Path(__file__).resolve().parent.parent / "report"
            private_directory(directory)
            target = directory / "diagnostics.json"
            write_record(target, diagnostic_report(state, label))
            print(target)
            return 0
        desktop = args.desktop_app
        with (state / "session.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                url = live_session(state)
                print(url, flush=True)
                if not (args.no_open or args.windows_session):
                    open_browser(url, label)
                return 0
            return serve(home, state, label, args.no_open, desktop, windows=args.windows_session)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(error, file=sys.stderr)
        return 1


def serve(home, state, label, no_open, desktop=None, *, windows=False):
    def end(*_):
        raise KeyboardInterrupt

    # Closing the owning terminal ends the server and its private address.
    for name in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(name, end)
    with LocalServer(home, state, label, desktop) as server:
        from hcm.application_update import resume_upgrade
        try:
            if resume_upgrade(home, state, server.app_version):
                server.workflow = review_workflow(server, "upgrade")
        except (ValueError, OSError, RuntimeError, HTTPException, KeyError):
            server.workflow = {"stage": "inspect", "reason": "Inspect HCM and rescan after the package update."}
        url = f"http://{server.authority}/#{server.token}"
        with session_handoff(state, url):
            print(url, flush=True)
            if windows:
                stop_with_window(server)
            else:
                print("Keep this window open. Closing it ends the session.", flush=True)
                if not no_open:
                    open_browser(url, label)
            server.serve_forever()
        if server.relaunch:
            from hcm.application_update import target
            launcher = str(target(home) / "hermes-config-manager")
            try:
                os.execv(launcher, [launcher, *sys.argv[1:]])
            except OSError:
                (state / "upgrade-rescan.json").unlink(missing_ok=True)
                raise ValueError("HCM changed but relaunch failed. Inspect the standard installation and restart it.") from None
    return 0


if __name__ == "__main__":
    sys.exit(main())
