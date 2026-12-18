"""Local browser entry point and confirmed workspace operations."""
import argparse
import hashlib
import hmac
import json
import fcntl
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from hcm import access, folders, inventory, versions
from hcm import agent_tooling, agents, confinement, dispatch, maintenance, models, privacy, profile_management, services, ssh_setup, vendor
from hcm.discovery import asset, diagnostic_report, discover, pending_operations, windows_status, wsl_hardening
from hcm.privilege import agent_sandbox_plan, code_for, current_plan, docker_plan, docker_remove_plan, legacy_gateway_plan, legacy_model_plan, prerequisite_plan, ssh_plan, ssh_remove_plan, write_record, wsl_plan, wsl_restore_plan
from hcm.workspace import Workspace, private_directory


class LocalServer(ThreadingHTTPServer):
    def __init__(self, home, state, platform):
        self.token = secrets.token_urlsafe(32)
        self.workspace = Workspace(home, state)
        self.platform = platform
        self.lock = threading.Lock()
        self.plans = {}
        self.popup = None
        self.vendor_job = None
        super().__init__(("127.0.0.1", 0), Handler)
        self.authority = f"127.0.0.1:{self.server_port}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        # Request paths and headers can contain private values.
        pass

    def reply(self, status, value, mime="application/json"):
        data = json.dumps(value).encode() if mime == "application/json" else value
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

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
            self.reply(403, {"error": "Request refused."})
            return
        assets = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
                  "/style.css": ("style.css", "text/css")}
        if self.path in assets:
            filename, mime = assets[self.path]
            self.reply(200, Path(__file__).with_name(filename).read_bytes(), mime + "; charset=utf-8")
        elif self.path == "/hermes-config-manager-windows.ps1" and "WSL2" in self.server.platform:
            path = Path(__file__).resolve().parent.parent / "hermes-config-manager-windows.ps1"
            self.reply(200, path.read_bytes(), "application/octet-stream")
        elif self.path in ("/api/docker/result", "/api/wsl/result", "/api/wsl-restore/result",
                           "/api/ssh/result", "/api/prerequisite/result", "/api/agent-sandbox/result", "/api/docker-remove/result", "/api/ssh-remove/result", "/api/legacy-model-migrate/result", "/api/legacy-gateway-migrate/result"):
            job = self.server.popup
            if job is None:
                self.reply(404, {"error": "No installation started in this session."})
                return
            process, record = job
            result = json.loads(record.read_text())
            if process.poll() is not None and result["status"] == "pending":
                result.update(status="interrupted", message="Terminal closed before the result was verified.")
            initial_steps = result.get("plan", {}).get("actions", [])
            self.reply(200, {"status": result["status"], "message": result.get("message", "Terminal is running."),
                             "completedCount": len(result.get("completed", [])),
                             "remainingCount": len(result.get("remaining", initial_steps))})
        elif self.path in ("/api/hermes/result", "/api/hermes-upgrade/result", "/api/service/result", "/api/agents/result", "/api/models/result", "/api/maintenance/result", "/api/studio-upgrade/result"):
            job = self.server.vendor_job
            if job is None:
                self.reply(404, {"error": "No user operation started in this session."})
                return
            result = json.loads(job[1].read_text())
            self.reply(200, {"status": result["status"], "message": result.get("message", "The operation is running.")})
        elif self.path == "/api/report":
            self.reply(200, diagnostic_report(self.server.workspace.state, self.server.platform))
        elif self.path == "/api/discovery":
            entries = discover(self.server.workspace.home, self.server.platform, self.server.workspace.state)
            if "WSL2" in self.server.platform:
                entries.append(asset("Windows helper", "WSL status", windows_status(self.server.workspace.state)))
                entries.extend(wsl_hardening())
            self.reply(200, {"assets": entries})
        elif self.path == "/api/agents/confinement":
            self.reply(200, {"profiles": confinement.inventory(self.server.workspace.home, self.server.workspace.state)})
        elif self.path == "/api/inventory":
            try:
                self.reply(200, inventory.scan(self.server.workspace.home, self.server.workspace.state,
                                               self.server.platform))
            except (OSError, ValueError, RuntimeError):
                self.reply(409, {"error": "The installation inventory could not be read. Check directory permissions."})
        elif self.path == "/api/maintenance/assets":
            self.reply(200, maintenance.detected_assets(self.server.workspace.home, self.server.workspace.state))
        elif self.path == "/api/maintenance":
            try:
                self.reply(200, {"backups": maintenance.inventory(self.server.workspace.state)})
            except (OSError, ValueError):
                self.reply(409, {"error": "The backup inventory could not be read."})
        elif self.path == "/api/models":
            try:
                self.reply(200, models.status(self.server.workspace.state))
            except (OSError, ValueError):
                self.reply(409, {"error": "The selected model source could not be read."})
        elif self.path == "/api/agents/dispatch":
            try:
                self.reply(200, {"profiles": dispatch.configuration(self.server.workspace.home)})
            except ValueError as error:
                self.reply(409, {"error": str(error)})
        elif self.path == "/api/agents/privacy":
            home, state = self.server.workspace.home, self.server.workspace.state
            self.reply(200, {"profiles": privacy.profiles(home, state),
                             "checks": privacy.checks(home, state, self.server.server_port, "WSL2" in self.server.platform)})
        elif self.path == "/api/overview":
            self.reply(200, {
                "platform": self.server.platform,
                "commands": {name: shutil.which(name) for name in ("hermes", "docker", "systemctl")},
                "defaultPath": str(self.server.workspace.home / "hermes-work"),
                "pending": self.server.workspace.pending() + pending_operations(self.server.workspace.state),
            })
        else:
            self.reply(404, {"error": "Unknown route."})

    def do_POST(self):
        if not self.allowed(api=True):
            self.reply(403, {"error": "Request refused."})
            return
        if not self.server.lock.acquire(blocking=False):
            self.reply(409, {"error": "Another change is in progress."})
            return
        try:
            if self.server.popup and self.server.popup[0].poll() is None:
                self.reply(409, {"error": "A privileged terminal is running."})
                return
            if self.server.vendor_job and self.server.vendor_job[0].is_alive():
                self.reply(409, {"error": "A user operation is in progress."})
                return
            length = int(self.headers.get("Content-Length", "0"))
            if not (0 < length <= 8192) or self.headers.get("Content-Type") != "application/json":
                raise ValueError("Expected a small JSON request.")
            request = json.loads(self.rfile.read(length))
            if not isinstance(request, dict):
                raise ValueError("Expected a JSON object.")
            if self.path in ("/api/versions/check", "/api/models/detect"):
                if "WSL2" in self.server.platform:
                    raise ValueError("Available on native Ubuntu only.")
                if self.path == "/api/versions/check":
                    app = request.get("app")
                    release = versions.check(app, request.get("installed"))
                    if app == "llm" and release["status"] == "Newer version available":
                        try:
                            models.upgrade_layout(self.server.workspace.home, self.server.workspace.state)
                        except (OSError, ValueError) as error:
                            release["upgradeReason"] = str(error) if isinstance(error, ValueError) else "HCM could not verify the managed llmster layout."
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
                    self.reply(200, models.detect(self.server.workspace.home))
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
            elif self.path in ("/api/studio-upgrade/plan", "/api/studio-upgrade/apply",
                               "/api/hermes-upgrade/plan", "/api/hermes-upgrade/apply"):
                if "WSL2" in self.server.platform:
                    raise ValueError("Available on native Ubuntu only.")
                home, state = self.server.workspace.home, self.server.workspace.state
                route = self.path.split("/")[2]
                planner, worker_fn = ((versions.studio_plan, versions.apply_studio) if route == "studio-upgrade"
                                      else (vendor.upgrade_plan, vendor.upgrade))
                if self.path.endswith("/plan"):
                    plan = planner(home, request.get("targetVersion"))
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
                    worker = threading.Thread(target=worker_fn, args=(home, plan, record))
                    self.server.vendor_job = (worker, record)
                    worker.start()
                    self.reply(202, {"status": "pending"})
            elif self.path == "/api/workspace/plan":
                plan = self.server.workspace.preview(request.get("path"))
                plan_id = secrets.token_urlsafe(24)
                code = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
                self.server.plans.clear()
                self.server.plans[plan_id] = (code, plan)
                self.reply(200, {"id": plan_id, "code": code, **plan})
            elif self.path == "/api/agents/folders/plan":
                plan = folders.preview(self.server.workspace.home, self.server.workspace.state, request)
                code = code_for(plan)
                self.server.plans.clear()
                self.server.plans["folders"] = (code, plan)
                self.reply(200, {"code": code, **plan})
            elif self.path == "/api/agents/folders/apply":
                approved = self.server.plans.pop("folders", None)
                if not approved or request.get("code") != approved[0]:
                    raise ValueError("Review the folder assignments before confirming.")
                self.reply(200, folders.apply(self.server.workspace.home, self.server.workspace.state, approved[1]))
            elif self.path == "/api/maintenance/plan":
                plan = maintenance.preview(self.server.workspace.home, self.server.workspace.state, request)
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
                state = self.server.workspace.state
                pending = state / f"service-{code}.json"
                write_record(pending, {"status": "pending", "plan": plan})
                worker = threading.Thread(target=maintenance.run,
                                          args=(self.server.workspace.home, state, plan, pending))
                self.server.vendor_job = (worker, pending)
                worker.start()
                self.reply(202, {"status": "pending"})
            elif self.path == "/api/models/plan":
                plan = models.preview(self.server.workspace.home, self.server.workspace.state, self.server.platform, request)
                code = code_for(plan)
                self.server.plans.clear()
                self.server.plans["model"] = (code, plan)
                self.reply(200, {"code": code, **plan})
            elif self.path == "/api/models/apply":
                approved = self.server.plans.get("model")
                if approved is None or request.get("code") != approved[0]:
                    raise ValueError("Review the model plan before confirming.")
                code, plan = self.server.plans.pop("model")
                state = self.server.workspace.state
                pending = state / f"model-operation-{code}.json"
                write_record(pending, {"status": "pending", "plan": plan})
                worker = threading.Thread(target=models.apply, args=(self.server.workspace.home, state,
                                                                      self.server.platform, plan, pending))
                self.server.vendor_job = (worker, pending)
                worker.start()
                self.reply(202, {"status": "pending"})
            elif self.path in ("/api/agents/access/plan", "/api/agents/create/plan", "/api/agents/tooling/plan",
                               "/api/agents/credentials/plan", "/api/agents/dispatch/plan",
                               "/api/agents/modify/plan", "/api/agents/delete/plan",
                               "/api/agents/sandbox-prepare/plan"):
                kind = self.path.split("/")[3]
                home, state = self.server.workspace.home, self.server.workspace.state
                if kind == "access":
                    plan = access.preview(home, state, request)
                elif kind == "create":
                    plan = agents.profile_plan(home, state, request)
                elif kind == "tooling":
                    plan = agent_tooling.preview(home, state)
                elif kind == "credentials":
                    plan = privacy.credential_plan(home, state, request)
                elif kind == "dispatch":
                    plan = dispatch.preview(home, request.get("names"))
                else:
                    plan = profile_management.preview(home, state, kind, request)
                code = code_for(plan)
                self.server.plans.clear()
                self.server.plans[kind] = (code, plan)
                self.reply(200, {"code": code, **plan})
            elif self.path in ("/api/agents/access/apply", "/api/agents/create/apply", "/api/agents/tooling/apply",
                               "/api/agents/credentials/apply", "/api/agents/dispatch/apply",
                               "/api/agents/modify/apply", "/api/agents/delete/apply",
                               "/api/agents/sandbox-prepare/apply"):
                kind = self.path.split("/")[3]
                approved = self.server.plans.get(kind)
                if approved is None or not hmac.compare_digest(approved[0], str(request.get("code", ""))):
                    raise ValueError("Review the agent plan before confirming.")
                code, plan = approved
                if kind in ("delete", "sandbox-prepare") and request.get("confirmation") != plan["name"]:
                    raise ValueError("Type the profile name exactly to confirm deletion.")
                del self.server.plans[kind]
                home, state = self.server.workspace.home, self.server.workspace.state
                pending = state / f"agent-operation-{code}.json"
                write_record(pending, {"status": "pending", "plan": plan})
                task = {"access": access.run, "create": agents.run, "tooling": agent_tooling.run,
                        "credentials": privacy.run, "dispatch": dispatch.run,
                        "modify": profile_management.run, "delete": profile_management.run,
                        "sandbox-prepare": profile_management.run}[kind]
                worker = threading.Thread(target=task, args=(home, state, plan, pending))
                self.server.vendor_job = (worker, pending)
                worker.start()
                self.reply(202, {"status": "pending"})
            elif self.path == "/api/workspace/apply":
                plan_id, code = request.get("id"), request.get("code")
                if not isinstance(plan_id, str) or not isinstance(code, str):
                    raise ValueError("Invalid confirmation.")
                approved = self.server.plans.get(plan_id)
                if approved is None or approved[0] != code:
                    raise ValueError("Preview this change again before confirming.")
                del self.server.plans[plan_id]
                self.reply(200, self.server.workspace.apply(approved[1], code))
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
                    raise ValueError("The active WSL SSH port changed after preview.")
                self.reply(200, ssh_setup.apply_key(self.server.workspace.home, self.server.workspace.state, plan, code))
            elif self.path == "/api/service/plan":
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
            elif self.path == "/api/hermes/plan":
                plan = vendor.plan(self.server.workspace.home)
                code = code_for(plan)
                self.server.plans.clear()
                self.server.plans["hermes"] = (code, plan)
                self.reply(200, {"code": code, **plan})
            elif self.path == "/api/hermes/apply":
                approved = self.server.plans.get("hermes")
                if approved is None or request.get("code") != approved[0]:
                    raise ValueError("Preview the installer again before confirming.")
                code, plan = approved
                del self.server.plans["hermes"]
                record = self.server.workspace.state / f"vendor-{code}.json"
                write_record(record, {"status": "pending", "plan": plan})
                worker = threading.Thread(target=vendor.install, args=(self.server.workspace.home, plan, record))
                self.server.vendor_job = (worker, record)
                worker.start()
                self.reply(202, {"status": "pending"})
            elif self.path in ("/api/docker/plan", "/api/wsl/plan", "/api/wsl-restore/plan",
                               "/api/ssh/plan", "/api/prerequisite/plan", "/api/agent-sandbox/plan", "/api/docker-remove/plan", "/api/ssh-remove/plan", "/api/legacy-model-migrate/plan", "/api/legacy-gateway-migrate/plan"):
                if not shutil.which("xterm"):
                    raise ValueError("A working xterm popup is required for sudo.")
                kind = self.path.split("/")[2]
                nonce = secrets.token_hex(16)
                if kind == "wsl":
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
                elif kind == "legacy-model-migrate":
                    plan = legacy_model_plan(self.server.workspace.state, nonce)
                elif kind == "ssh-remove":
                    plan = ssh_remove_plan(request.get("package"), nonce)
                elif kind == "docker-remove":
                    plan = docker_remove_plan(request.get("package"), nonce, request.get("replace", False))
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
                self.reply(200, {"code": code, **plan})
            elif self.path in ("/api/docker/apply", "/api/wsl/apply", "/api/wsl-restore/apply",
                               "/api/ssh/apply", "/api/prerequisite/apply", "/api/agent-sandbox/apply", "/api/docker-remove/apply", "/api/ssh-remove/apply", "/api/legacy-model-migrate/apply", "/api/legacy-gateway-migrate/apply"):
                kind = self.path.split("/")[2]
                approved = self.server.plans.get(kind)
                if approved is None or request.get("code") != approved[0]:
                    raise ValueError("Review this plan before confirming.")
                code, plan = approved
                if kind == "docker-remove" and request.get("confirmation") != plan["package"]:
                    raise ValueError("Type the package name exactly to confirm removal.")
                if kind == "ssh-remove" and plan["package"] and request.get("confirmation") != "openssh-server":
                    raise ValueError("Type openssh-server exactly to confirm package removal.")
                if kind == "agent-sandbox" and request.get("confirmation") != plan["name"]:
                    raise ValueError("Type the profile name exactly to confirm the sandbox removal.")
                del self.server.plans[kind]
                if current_plan(self.server.workspace.state, plan) != plan:
                    raise ValueError("Target state changed. Review a new plan.")
                terminal = shutil.which("xterm")
                if not terminal:
                    raise ValueError("The terminal popup is unavailable.")
                state = self.server.workspace.state
                record = state / f"privilege-{code}.json"
                write_record(record, {"status": "pending", "plan": plan})
                process = subprocess.Popen([terminal, "-T", "Hermes Config Manager",
                                            "-e", sys.executable, "-m", "hcm.privilege", str(state), code])
                self.server.popup = (process, record)
                self.reply(202, {"status": "pending"})
            else:
                self.reply(404, {"error": "Unknown route."})
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
            message = str(error) if isinstance(error, ValueError) else "Filesystem operation failed. Check pending changes."
            self.reply(409, {"error": message})
        finally:
            self.server.lock.release()


def platform(require_display=True):
    if os.getuid() == 0:
        raise ValueError("Launch as your regular user.")
    release = dict(line.split("=", 1) for line in Path("/etc/os-release").read_text().splitlines() if "=" in line)
    version = tuple(int(x) for x in release["VERSION_ID"].strip('"').split("."))
    if release.get("ID", "").strip('"') != "ubuntu" or version < (24, 4):
        raise ValueError("Ubuntu 24.04 or later is required.")
    kernel = os.uname().release.lower()
    if "microsoft" in kernel and "wsl2" not in kernel:
        raise ValueError("WSL2 is required.")
    if require_display and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise ValueError("A graphical session is required.")
    if require_display and "wsl2" in kernel and not Path("/mnt/wslg").is_dir():
        raise ValueError("WSLg is required.")
    return "Windows 11 / WSL2 Ubuntu" if "wsl2" in kernel else "Native Ubuntu"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-open", action="store_true", help="Print the URL without opening the browser.")
    parser.add_argument("--report", action="store_true", help="Write a sanitized diagnostic report under report/.")
    args = parser.parse_args()
    try:
        label = platform(require_display=not args.report)
        home = Path.home()
        state = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state") / "hermes-config-manager"
        private_directory(state)
        if args.report:
            directory = Path(__file__).resolve().parent.parent / "report"
            private_directory(directory)
            target = directory / "diagnostics.json"
            write_record(target, diagnostic_report(state, label))
            print(target)
            return 0
        with (state / "session.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("Another Config Manager session is active.") from None
            return serve(home, state, label, args.no_open)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(error, file=sys.stderr)
        return 1


def serve(home, state, label, no_open):
    with LocalServer(home, state, label) as server:
        try:
            dispatch.recover_interrupted(home, state)
        except ValueError:
            pass
        url = f"http://{server.authority}/#{server.token}"
        print(url, flush=True)
        wsl = "WSL2" in label
        opener = shutil.which("powershell.exe" if wsl else "xdg-open")
        if opener and not no_open:
            args = ["-NoProfile", "-Command", f"Start-Process '{url}'"] if wsl else [url]
            subprocess.Popen([opener, *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
