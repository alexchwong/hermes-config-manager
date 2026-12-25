"""Exercise confirmation and eligibility through the loopback UI with disposable records."""

import base64
import copy
import hashlib
import json
import os
import shutil
import stat
import threading
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from hcm import (
    desktop_client,
    discovery,
    inventory,
    versions,
)
from hcm.server import LocalServer


@patch.dict(os.environ, HCM_UI="preserved")
def check_decisions():

    def release(v):
        bs = b"fake package"
        arch = "arm64" if os.uname().machine == "aarch64" else "x86_64"
        return dict(
            version=v,
            architecture=arch,
            sha512=base64.b64encode(hashlib.sha512(bs).digest()).decode(),
            size=len(bs),
            url=f"https://{versions.HERMES_ASSETS}/releases/tag/v{v}/HermesBundled-{v}-linux-{arch}.AppImage",
        )

    with ExitStack() as stack, TemporaryDirectory() as t, sync_playwright() as pw:
        home = Path(t)
        state = home / "state"
        checkout = home / "demo"
        launcher = home / ".local/bin/hermes"
        command = checkout / ".venv/bin/hermes"
        launcher.parent.mkdir(parents=True)
        command.parent.mkdir(parents=True)
        command.touch()
        launcher.symlink_to(command)
        with (
            patch.dict(os.environ, WSL_DISTRO_NAME="Ubuntu"),
            LocalServer(home, state, "WSL2 Ubuntu") as server,
            patch("hcm.hermes_assets.query", return_value="https://github.com/nousresearch/hermes-agent.git"),
            patch("hcm.hermes_assets.require_paused"),
            patch("hcm.ssh_setup.managed_port", return_value=2222),
            patch("hcm.server.sudo_terminal"),
            patch("hcm.versions.linux_desktop_release", return_value=release("1.10.0")),
        ):
            (checkout / ".git").mkdir()
            names = ["legacy-unit-" + v * 32 + ".service" for v in "abc"]
            for name in names:
                path = state / name
                path.touch(mode=0o600)
            from hcm import maintenance, models

            units = home / ".config/systemd/user"
            units.mkdir(parents=True)
            gateway = units / "hermes-gateway.service"
            gateway.write_text("ExecStart=hermes gateway run")
            gateway.chmod(0o600)
            for key, content in models.unit_files(state).items():
                path = models.unit_path(home, key)
                path.write_text(content)
                path.chmod(0o600)

            def system(args):
                if "FragmentPath" in args:
                    return str(gateway)
                if "DropInPaths" in args:
                    return ""
                if "ActiveState" in args:
                    return "inactive"
                if "is-enabled" in args:
                    return "disabled"

            stack.enter_context(patch.object(maintenance, "query", side_effect=system))
            stack.enter_context(
                patch.object(
                    maintenance, "gateway_names", side_effect=lambda user=False: [gateway.name] if user else []
                )
            )

            url = "http://" + server.authority + "/#" + server.token
            threading.Thread(target=server.serve_forever, daemon=True).start()
            browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
            p = browser.new_page()
            p.set_default_timeout(12000)
            errors = []
            p.on("pageerror", lambda err: errors.append(str(err)))
            calls = []
            overview = dict(clientIsolation=True, desktopDisplay="wayland", x11IsolationRequired=False)
            status = dict(environments=[])
            extra = {}
            record = outcome = None
            cached_inventory = None

            def intercept(route):
                nonlocal cached_inventory
                req = route.request
                endpoint = req.url.split("/api/")[1]
                if endpoint == "managed/result" and outcome == "poll":
                    return route.fulfill(status=409, json=dict(error="Poll failed."))
                if endpoint == "overview":
                    return route.fulfill(json=dict(route.fetch().json(), **overview))
                if endpoint == "inventory":
                    if cached_inventory is None:
                        cached_inventory = route.fetch().json()
                    data = copy.deepcopy(cached_inventory)
                    if extra:
                        data["parts"]["docker"] = extra
                    return route.fulfill(json=data)
                if endpoint.startswith("files/status"):
                    return route.fulfill(json=status)
                if endpoint == "models":
                    return route.fulfill(
                        json={"settings": {"source": "wsl", "context": 2048, "model": "test", "gpu": "off"}}
                    )
                if endpoint == "maintenance/plan":
                    plan = route.fetch().json()
                    if plan.get("action") == "backups":
                        plan["files"] = dict.fromkeys(plan["files"], "private-metadata-sentinel")
                    return route.fulfill(json=plan)
                if req.method == "POST":
                    payload = req.post_data_json
                    calls.append((endpoint, payload.get("operation")))
                    if endpoint == "managed/confirm-delete":
                        return route.continue_()
                    if endpoint.endswith("/apply"):
                        if endpoint == "managed/apply" and outcome == "refusal":
                            return route.continue_()
                        if endpoint == "managed/apply" and outcome == "lost":
                            return route.abort()
                        if endpoint == "managed/apply" and outcome == "poll":
                            return route.fulfill(status=202, json=dict(status="pending"))
                        if endpoint == "managed/apply" and outcome == "malformed":
                            return route.fulfill(status=409, json=dict(error=["Invalid reply"]))
                        if endpoint == "managed/apply" and record and calls[-2][1] == "inspect-recovery":
                            return route.fulfill(
                                json=dict(status="verified", recovery=record, message="Checked fixture.")
                            )
                        if endpoint == "managed/apply" and outcome and calls[-2][1] == "update":
                            if outcome != "failed":
                                overview["serviceVersion"] = "current"
                                if outcome == "verified":
                                    status["uninstall"] = {
                                        "reference": "b" * 64,
                                        "running": [],
                                        "snapshots": [],
                                        "archives": [],
                                    }
                                    status["capabilities"] = ["uninstall-v1"]
                                if outcome in ("failed-refresh", "failed-status"):
                                    p.route(
                                        "**/api/overview" if outcome == "failed-refresh" else "**/api/files/status?*",
                                        lambda r: r.fulfill(status=409, json=dict(error="Synthetic refresh failure.")),
                                        times=1,
                                    )
                            return route.fulfill(
                                json=dict(
                                    status="failed" if outcome == "failed" else "verified",
                                    message="Simulated update outcome.",
                                )
                            )
                        errors.append("Unexpected apply.")
                        return route.abort()
                    if not endpoint.endswith("/plan") and endpoint != "versions/check":
                        errors.append("Unexpected request " + endpoint)
                        return route.abort()
                return route.continue_()

            p.route("**/api/**", intercept)

            def click(s):
                p.get_by_role("button", name=s, exact=True).or_(
                    p.locator(".hc-detail button").filter(has=p.get_by_text(s, exact=True))
                ).first.click()

            def select(s):
                p.locator(".hc-list button").filter(has_text=s).first.click()

            def goto():
                p.goto("about:blank")
                p.goto(url)
                p.get_by_role("button", name="Components", exact=True).wait_for()

            def review():
                view = p.locator(".hc-review").first
                view.wait_for()
                return view.inner_text(), view.text_content()

            def backups():
                click("Checks")
                click("Recovery")
                select("Maintenance backups")
                for x in ("file0", "file1"):
                    p.locator("[name=" + x + "]").check()
                click("Review removal")
                text, alltext = review()
                plan = server.plans["maintenance"][1]
                assert "private-metadata-sentinel" not in alltext
                assert len(plan["files"]) == 2 and "REMOVE BACKUPS" in text
                assert all(name in text for name in plan["files"])
                assert all(name not in alltext for name in set(names) - plan["files"].keys())
                click("Cancel")

            def hermes(include_checkout):
                click("Components")
                select("Independent Hermes")
                click("Uninstall")
                if include_checkout:
                    p.locator("[name=checkout]").check()
                click("Review removal")
                text, alltext = review()
                paths = server.plans["maintenance"][1]["files"]
                assert len(paths) == 1 + include_checkout and all(path in text for path in paths)
                click("Cancel")
                click("Back")

            def ssh():
                click("Components")
                click("Support")
                select("Desktop keys")
                pub = "ssh-ed25519 " + base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0 " + b"x" * 32).decode()
                p.locator("[name=key]").fill(pub)
                click("Authorize key")
                text, alltext = review()
                plan = server.plans["ssh-key"][1]
                assert plan["target"] in text and plan["fingerprint"] in text and pub not in alltext
                click("Cancel")

            def installed():
                overview.update(
                    managedDesktop=True,
                    managedServiceInstalled=True,
                    managedInstallation="Installed",
                    serviceVersion="different",
                    managedRetained=None,
                    managedRemovalMode=None,
                )
                status.update(
                    reference="a" * 64,
                    environments=[
                        dict(environment=e, profiles=[], assigned=[], dispatch=[]) for e in ("cloud", "local")
                    ],
                )

            def review_targets():
                goto()
                backups()
                hermes(False)
                hermes(True)
                ssh()
                click("Components")
                select("Independent Hermes")
                click("Gateway")
                click("Uninstall")
                click("Review removal")
                text, alltext = review()
                paths = server.plans["maintenance"][1]["files"]
                assert paths and all(path in text for path in paths)
                click("Cancel")
                click("Back")
                select("LM Studio & llmster")
                click("Model services")
                click("Uninstall")
                text, alltext = review()
                paths = server.plans["maintenance"][1]["files"]
                assert paths and all(path in text for path in paths)
                click("Cancel")

            def docker(
                *, api=None, package="absent", snap="absent", socket=None, cli=False, restricted=False, ce="absent"
            ):
                listing = None if package == "unknown" else "\n".join(
                    f"{name} {value}" for name, value in (("docker.io", package), ("docker-ce", ce)) if value != "absent"
                )
                paths = {"/usr/bin/snap"}
                if cli:
                    paths.add("/usr/local/bin/docker")
                elif api or restricted or package == "installed":
                    paths.add("/usr/bin/docker")
                socket = socket or ("valid" if api or restricted else "absent")

                def inspect(path):
                    if path == discovery.DOCKER_SOCKET:
                        if socket == "absent":
                            return None
                        return SimpleNamespace(st_mode=stat.S_IFSOCK if socket == "valid" else stat.S_IFREG, st_uid=0)
                    return True if str(path) in paths else None

                with (
                    patch.object(discovery, "path_state", side_effect=inspect),
                    patch.object(discovery, "query", side_effect=[listing, None if snap == "unknown" else ""]),
                ):
                    evidence = discovery.docker_evidence()
                evidence.update(
                    containerCounts={"active": 3, "inactive": 2} if api else None,
                    version="25.0" if api else None,
                    engineApi=api,
                    compatibility=inventory.docker_compatibility(api),
                    connection="restricted" if restricted else None if api else "unreachable",
                )
                evidence["absence"] = discovery.docker_absence(evidence)
                evidence["status"] = (
                    "Not detected" if evidence["absence"] == "absent" else "Installed" if api else "Unknown"
                )
                return evidence

            def check_docker():
                nonlocal extra
                managed = "Review installation"
                install = "Review Docker installation"
                for width in (1340, 420):
                    p.set_viewport_size(dict(width=width, height=800))
                    for case, extra, expected, button in [
                        ("cli", docker(cli=True), "/usr/local/bin/docker", None),
                        ("engine", docker(package="installed"), "Engine is unreachable", None),
                        ("snap", docker(api="1.44", package="installed", snap="unknown"), "snap list", managed),
                        ("dpkg", docker(api="1.44", package="unknown"), "dpkg", managed),
                        ("both", docker(api="1.45", package="unknown", snap="unknown"), "dpkg", managed),
                        ("old", docker(api="1.43"), "below the minimum", None),
                        ("old-snap", docker(api="1.43", snap="unknown"), "snap list", None),
                        ("supported", docker(api="1.44"), "Meets API baseline", managed),
                        ("unknown", docker(package="config-files", snap="unknown"), "snap list", None),
                        ("invalid", docker(api="1.44", socket="invalid"), "/run/docker.sock", None),
                        ("ce", docker(api="1.47", ce="installed", package="config-files"), "Meets API baseline", managed),
                        ("ce-snap", docker(api="1.47", ce="installed", snap="unknown"), "snap list", managed),
                        ("ce-both", docker(api="1.47", ce="installed", package="config-files", snap="unknown"),
                         "snap list", managed),
                        ("silent", docker(ce="installed", socket="valid", package="config-files", snap="unknown"),
                         "snap list", None),
                        ("unfinished", docker(package="half-configured"), "docker.io", None),
                        ("unfinished", docker(api="1.44", package="half-installed"), "docker.io", None),
                        ("socket", docker(socket="valid"), "systemctl status docker", None),
                        ("other", docker(ce="config-files"), "docker-ce", None),
                        ("residue", docker(package="config-files"), "Purging can delete Docker", None),
                        ("clean", docker(), "Install Docker", install),
                        (
                            "restricted",
                            docker(package="installed", restricted=True),
                            "Unverified from this account",
                            managed,
                        ),
                    ]:
                        count = len(calls)
                        goto()
                        panel = p.get_by_role("region", name="Setup step")
                        assert expected in panel.inner_text(), (case, panel.inner_text())
                        for name in ("Review installation", "Review Docker installation"):
                            assert panel.get_by_role("button", name=name, exact=True).count() == int(button == name), (
                                case
                            )
                        setup_text = panel.inner_text()
                        assert ("purge docker.io" in setup_text) == (case == "residue")
                        expect(p.get_by_role("button", name="Rescan", exact=True).first).to_be_visible()
                        assert len(calls) == count
                        if case.startswith("ce"):
                            click(managed)
                            review()
                            click("Cancel")
                            assert calls[count:] == [("managed/plan", None)]
                            count = len(calls)
                        if case == "both":
                            assert "snap list" in panel.inner_text()
                            p.route(
                                "**/api/inventory",
                                lambda route: route.fulfill(status=409, json={"error": "Rescan failed"}),
                                times=1,
                            )
                            click("Rescan")
                            expect(panel.get_by_role("button", name="Review installation", exact=True)).to_have_count(0)
                            goto()
                        click("Components")
                        select("Docker & sandbox")
                        detail = p.locator(".hc-detail").inner_text()
                        assert expected in detail, (case, detail)
                        assert ("purge docker.io" in detail) == (case == "residue")
                        expect(p.locator(".hc-detail").get_by_role("button", name="Check again").first).to_be_visible()
                        for text in (setup_text, detail):
                            if case == "unfinished":
                                assert extra["packageStates"]["docker.io"] in text and "dpkg --audit" in text
                            if case == "invalid":
                                assert "service" in text and "integration" in text
                        counts = p.locator(".hc-kv").filter(has_text="containers · local engine").locator("dd")
                        expect(counts).to_have_text(
                            ["3", "2"] if extra["containerCounts"] else ["Unavailable", "Unavailable"]
                        )
                        if case == "residue":
                            p.evaluate(
                                "Object.defineProperty(navigator, 'clipboard', {value:{writeText: async v => window.copied = v}})"
                            )
                            click("Copy Run manually in Ubuntu")
                            assert p.evaluate("window.copied") == "sudo apt-get purge docker.io"
                        if case in ("engine", "cli"):
                            assert expected in p.locator(".hc-detail").inner_text()
                        assert len(calls) == count
                extra = {}
                p.set_viewport_size(dict(width=1340, height=800))

            def check_desktop():
                directory = state / "desktop-packages"
                directory.mkdir(mode=0o700, exist_ok=True)
                for v, label, effect in [
                    ("1.11.0", "Review Desktop downgrade", "Downgrade Desktop from 1.11.0 to 1.10.0"),
                    ("1.10.0", "Review same-version Desktop repair", "same Desktop version"),
                    ("1.9.0", "Review Desktop update", "1.10.0"),
                    (None, "Review Desktop repair (version comparison unknown)", "comparison unknown"),
                ]:
                    meta = release(v or "1.9.0")
                    (directory / desktop_client.package_name(meta)).write_bytes(b"fake package")
                    path = directory / "current.json"
                    path.write_text(json.dumps(meta) if v else "invalid")
                    path.chmod(0o600)
                    goto()
                    click("Components")
                    select("Managed Hermes")
                    click("Linux Desktop")
                    click("Check official Linux release")
                    click(label)
                    assert effect in review()[0]
                    click("Cancel")

            def check_prompts():
                overview.update(
                    managedDesktop=False,
                    managedRetained="removing",
                    managedServiceInstalled=False,
                    managedRemovalMode=None,
                )
                goto()
                click("Review remaining items")
                text, alltext = review()
                assert "REMOVE" in text
                click("Cancel")
                overview.update(managedRetained="retained")
                goto()
                click("Review reinstall")
                assert "REINSTALL" in review()[0]
                click("Cancel")
                installed()
                status.pop("reference")
                goto()
                click("Agents")
                click("Manage")
                click("Backup and recovery")
                for button, phrase in [
                    ("Review compatible service repair", "REPAIR"),
                    ("Review interrupted maintenance", "ROLLBACK"),
                ]:
                    click(button)
                    assert phrase in review()[0]
                    click("Cancel")

            def check_updates():
                nonlocal record

                def versions_view():
                    goto()
                    click("Agents")
                    click("Manage")
                    click("Versions and updates")
                    click("Go to Managed Hermes")
                    return p.locator(".hc-detail").get_by_role("button", name="Review service update", exact=True)

                for comparison in ("current", "unverified", "incompatible", "different"):
                    installed()
                    overview["serviceVersion"] = comparison
                    for reference in (None, "a" * 64):
                        status["reference"] = reference
                        enabled = comparison == "different" and bool(reference)
                        assert bool(versions_view().count()) == enabled
                for blocker in ("incident", "updateCleanup", "updateVerification"):
                    status[blocker] = True
                    assert not versions_view().count()
                    del status[blocker]
                status["environments"][0]["paused"] = True
                assert not versions_view().count()
                installed()
                overview["managedUpdatePending"] = True
                assert not versions_view().count()
                overview["managedUpdatePending"] = False
                update = versions_view()
                count = len(calls)
                status["reference"] = "c" * 64
                update.click()
                expect(p.get_by_text("The protected service changed.", exact=False).first).to_be_visible()
                assert len(calls) == count
                installed()
                for label in [
                    "installed",
                    "maintenance",
                    "incident",
                    "unstarted",
                    "removed",
                    "legacy-removing",
                    "update",
                    "cleanup",
                    "removing",
                    "incomplete",
                    "absent",
                    "legacy-removed",
                    "folderIssue",
                    "review-required",
                ]:
                    count = len(calls)
                    status["folderIssue"] = label == "folderIssue"
                    if label in ("folderIssue", "review-required"):
                        if label == "review-required":
                            overview.update(
                                managedInstallation="Review required",
                                managedServiceInstalled=False,
                                serviceVersion=None,
                            )
                        goto()
                    else:
                        record = {
                            "state": label,
                            "archives": [],
                            "snapshots": [],
                            "mode": "backup",
                            "reference": "b" * 64,
                            "remaining": [],
                        }
                        overview.update(
                            managedRetained="retained",
                            managedRemovalMode="backup",
                            managedServiceInstalled=False,
                            managedInstallation="Missing",
                            serviceVersion=None,
                        )
                        goto()
                        click("Check recovery records")
                        installed()
                        click("Continue in terminal")
                        p.get_by_text("Managed backup and restore", exact=False).first.wait_for()
                    click("Agents")
                    click("Manage")
                    click("Versions and updates")
                    click("Go to Managed Hermes")
                    view = p.locator(".hc-detail")
                    offered = view.get_by_role("button", name="Review service update", exact=True).count()
                    assert bool(offered) == (label in ("installed", "folderIssue")), label
                    if offered:
                        click("Review service update")
                        text, alltext = review()
                        click("Cancel")
                    assert (("managed/plan", "update") in calls[count:]) == bool(offered)

            detail = p.locator(".hc-detail")

            def recovery():
                click("Checks")
                click("Recovery")
                select("Managed backup and restore")

            def versions_view():
                click("Agents")
                click("Manage")
                click("Versions and updates")
                click("Go to Managed Hermes")
                return detail.get_by_role("button", name="Review service update", exact=True)

            def confirm():
                p.get_by_role("button", name="Continue in terminal", exact=True).or_(
                    p.get_by_role("button", name="Confirm", exact=True)
                ).first.click()

            def check_record_changes():
                nonlocal record, outcome
                actions = ("Back up both environments", "Restore a private backup", "Review removal")

                def inspect():
                    click("Check recovery records")
                    overview["managedUpdatePending"] = record["state"] == "update"
                    confirm()
                    expect(detail.get_by_role("heading", name="Backup and recovery")).to_be_visible()

                for state, action, operation, result in [
                    ("incident", "Review incident", "recheck", "verified"),
                    ("installed", "Review service update", "update", "interrupted"),
                    ("removing", "Continue uninstall", "resume-removal", "failed"),
                ]:
                    installed()
                    overview["managedUpdatePending"] = state == "installed"
                    record = dict(state=state, mode="backup", reference="c" * 64,
                                  remaining=["previous item"], archives=[], snapshots=[])
                    if state == "incident":
                        status.pop("reference")
                        status.update(incident="b" * 64, capabilities=["uninstall-v1"], backups=[dict(backup="d" * 32, reference="e" * 64, created=123456)])
                    if state == "removing":
                        overview.update(managedServiceInstalled=False, managedInstallation="Missing",
                                        managedRetained="removing", managedRemovalMode="backup")
                        status.clear()
                        status.update(environments=[])
                    goto()
                    if state != "removing":
                        recovery()
                    inspect()
                    if state == "incident":
                        click("View Checks")
                    elif state == "installed":
                        expect(versions_view()).to_be_visible()
                    else:
                        count = len(calls)
                        click(action)
                        review()
                        click("Cancel")
                        assert calls[count:] == [("managed/plan", operation)]
                        # A refused continuation must retain the checked removal and its blocker.
                        outcome = "refusal"
                        click(action)
                        review()
                        server.plans.clear()
                        confirm()
                        expect(p.get_by_text("Review this plan before confirming.", exact=False).first).to_be_visible()
                        outcome = None
                        expect(detail).to_contain_text("previous item")
                    count = len(calls)
                    click(action)
                    review()
                    if state == "incident":
                        p.locator("[name=confirmation]").fill("REVIEWED")
                        status.pop("incident")
                        status["reference"] = "a" * 64
                    elif state == "installed":
                        overview["managedUpdatePending"] = True
                        record.update(state="update", saved=False)
                    else:
                        record.update(remaining=["current item"])
                    record["reference"] = "d" * 64

                    def finish(route):
                        calls.append(("managed/apply", None))
                        route.fulfill(json=dict(status=result, message="Operation fixture finished."))

                    p.route("**/api/managed/apply", finish, times=1)
                    confirm()
                    expect(p.get_by_text("Operation fixture finished.", exact=False).first).to_be_visible()
                    recovery()
                    text = detail.inner_text()
                    assert all((label in text) == (state == "incident") for label in actions), text
                    for stale in ("Protection incident", "previous item", "Continue uninstall",
                                  "No interrupted uninstall or update was found."):
                        assert stale not in text, text
                    if state != "incident":
                        expect(detail.get_by_role("button", name="Check recovery records")).to_be_visible()
                    if state == "installed":
                        # Even without the hint an uncertain result still requires a new check.
                        overview["managedUpdatePending"] = False
                        click("Rescan")
                    assert bool(versions_view().count()) == (state == "incident")
                    assert calls[count:] == [("managed/plan", operation), ("managed/apply", None)]
                    if state != "incident":
                        recovery()
                        inspect()
                        expect(detail).to_contain_text("current item" if state == "removing" else "Service update interrupted")
                        assert calls[count + 2:] == [("managed/plan", "inspect-recovery"), ("managed/apply", None)]

            def check_apply_boundary():
                nonlocal extra, outcome, record
                extra = docker(api="1.47")
                status.update(capabilities=["uninstall-v1"],
                              uninstall=dict(reference="b" * 64, running=[], archives=[], snapshots=[]))
                for case, message in [
                    ("delete", "The deletion confirmation expired or was already used. Review the uninstall again."),
                    ("install", "Review this plan before confirming."),
                    ("update", "Review this plan before confirming."),
                    ("failed-refresh", "Inventory refresh failed. Rescan before repeating the operation."),
                    ("lost", "HCM is unreachable."),
                    ("poll", "Poll failed."),
                    ("malformed", "Invalid reply"),
                ]:
                    installed()
                    outcome = "refusal" if case in ("delete", "install", "update") else case
                    if case == "install":
                        status.clear()
                        status.update(environments=[])
                        overview.update(managedDesktop=False, managedServiceInstalled=False,
                                        managedInstallation="Missing", serviceVersion=None)
                    goto()
                    if case == "delete":
                        click("Components")
                        select("Managed Hermes")
                        click("Uninstall both environments")
                        with patch("hcm.server.DELETE_CONFIRMATION_SECONDS", 0):
                            click("Uninstall and delete data")
                            expect(p.get_by_role("button", name="Delete permanently")).to_be_enabled()
                        retry = "Uninstall both environments"
                    else:
                        if case == "install":
                            retry = "Review installation"
                            click(retry)
                        else:
                            retry = "Review service update"
                            versions_view().click()
                        review()
                        if outcome == "refusal":
                            server.plans.clear()
                    count = len(calls)
                    if case == "delete":
                        click("Delete permanently")
                    else:
                        confirm()
                    expect(p.get_by_text(message, exact=False).first).to_be_visible()
                    action = p.get_by_role("button", name=retry, exact=True)
                    expect(action).to_have_count(int(outcome == "refusal"))
                    if case == "failed-refresh":
                        recovery()
                        expect(detail).to_contain_text("Rescan")
                        expect(detail.get_by_role("button", name="Back up both environments")).to_have_count(0)
                        expect(detail.get_by_role("button", name="Check recovery records")).to_have_count(0)
                    click("Rescan")
                    expect(p.get_by_text("Local inventory refreshed.", exact=False).first).to_be_visible()
                    expect(action).to_have_count(int(outcome == "refusal"))
                    if case not in ("delete", "install"):
                        if case == "failed-refresh":
                            expect(versions_view()).to_have_count(0)
                            expect(detail).to_contain_text("Service files are current.")
                        recovery()
                        expect(detail.get_by_role("button", name="Back up both environments")).to_have_count(
                            int(case in ("update", "failed-refresh"))
                        )
                    assert calls[count:] == [("managed/apply", None)], (case, calls[count:])
                    if case in ("lost", "poll", "malformed"):
                        outcome = "refusal"
                        click("Check recovery records")
                        review()
                        server.plans.clear()
                        confirm()
                        expect(p.get_by_text("Review this plan before confirming.", exact=False).first).to_be_visible()
                        expect(versions_view()).to_have_count(0)
                        recovery()
                        outcome = None
                        record = dict(state="installed", archives=[], snapshots=[])
                        click("Check recovery records")
                        confirm()
                        expect(detail).to_contain_text("No interrupted uninstall or update was found.")
                        expect(versions_view()).to_be_visible()
                        assert calls[count + 1:] == [("managed/plan", "inspect-recovery"), ("managed/apply", None)] * 2
                extra = {}
                outcome = None

            def check_unreachable():
                installed()
                p.route("**/api/files/status?*", lambda r: r.fulfill(status=409, json={"error": "Offline"}))
                checks = []
                def release_check(route):
                    checks.append(route.request.post_data_json)
                    route.fulfill(json=dict(status="Update available", latest="1.2.3"))
                p.route("**/api/versions/check", release_check)
                for width in (1340, 420):
                    p.set_viewport_size({"width": width, "height": 800})
                    count = len(calls)
                    for via_agents in (False, True):
                        goto()
                        if via_agents:
                            versions_view()
                        else:
                            click("Components")
                            select("Managed Hermes")
                        for label in ("Hermes Agent", "Protected service", "Hermes Desktop", "HCM package",
                                      "eligibility could not be verified"):
                            expect(detail).to_contain_text(label)
                        for label in ("Setup", "Backup and restore"):
                            expect(detail.get_by_role("button", name=label, exact=True)).to_be_visible()
                        for label in ("Review protected setup", "Review service update", "Migrate storage",
                                      "Replace containers, same Agent version", "Uninstall both environments"):
                            expect(detail.get_by_role("button", name=label)).to_have_count(0)
                        detail.get_by_role("button", name="Check HCM release").press("Enter")
                        expect(detail.get_by_role("button", name="Update HCM")).to_be_visible()
                        assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    assert len(calls) == count
                assert checks == [{"app": "hcm"}] * 4
                p.unroute("**/api/versions/check")
                p.unroute("**/api/files/status?*")

            def check_removal_return():
                nonlocal outcome
                for width in (1340, 420):
                    p.set_viewport_size({"width": width, "height": 800})
                    for case in ("blocked", "verified", "failed-refresh", "back", "item", "Rescan"):
                        installed()
                        outcome = "failed-refresh" if case == "failed-refresh" else "verified"
                        status["capabilities"] = []
                        status.pop("uninstall", None)
                        if case == "blocked":
                            overview["serviceVersion"] = "incompatible"
                        count = len(calls)
                        goto()
                        recovery()
                        expect(detail).to_contain_text("cannot uninstall with a verified backup")
                        expect(detail.get_by_role("button", name="Review removal")).to_have_count(0)
                        link = detail.get_by_role("button", name="Go to Managed Hermes")
                        if case == "blocked":
                            expect(link).to_have_count(0)
                            expect(detail).to_contain_text("matching HCM build")
                            assert len(calls) == count
                            continue
                        link.press("Enter")
                        expect(detail.get_by_role("button", name="Review service update")).to_be_visible()
                        if case == "back":
                            click("Checks")
                            click("Components")
                            select("Managed Hermes")
                        elif case == "item":
                            if width == 420:
                                detail.locator(".hc-mobile .hc-back").first.click()
                            select("Independent Hermes")
                            if width == 420:
                                detail.locator(".hc-mobile .hc-back").first.click()
                            select("Managed Hermes")
                        elif case == "Rescan":
                            click("Rescan")
                            expect(p.locator(".hc-banner")).to_contain_text("refreshed")
                        assert len(calls) == count
                        click("Review service update")
                        review()
                        assert server.plans["managed"][1]["reference"] == status["reference"]
                        confirm()
                        expected = [("managed/plan", "update"), ("managed/apply", None)]
                        if case == "verified":
                            expect(p.get_by_role("button", name="Uninstall and back up data")).to_be_visible()
                            assert server.plans["managed"][1]["reference"] == "b" * 64
                            expected.append(("managed/plan", "remove-managed"))
                        elif case == "failed-refresh":
                            expect(p.locator("body")).to_contain_text("Inventory refresh failed")
                        else:
                            expect(detail).to_contain_text("Matches this HCM")
                            expect(p.get_by_role("button", name="Uninstall and back up data")).to_have_count(0)
                        assert calls[count:] == expected, calls[count:]
                        assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")

            def check_legacy_uninstall():
                nonlocal outcome
                for outcome in ("verified", "failed", "incapable", "failed-refresh", "failed-status"):
                    count = len(calls)
                    installed()
                    status["capabilities"] = []
                    status.pop("uninstall", None)
                    goto()
                    click("Components")
                    select("Managed Hermes")
                    click("Uninstall both environments")
                    text, alltext = review()
                    assert "older service" in p.locator(".hc-detail").inner_text()
                    click("Confirm")
                    if outcome == "verified":
                        p.get_by_role("button", name="Uninstall and back up data").wait_for()
                        assert server.plans["managed"][1]["reference"] == "b" * 64
                    else:
                        reason = {
                            "failed": "Simulated update outcome",
                            "incapable": "could not verify removal",
                            "failed-refresh": "Inventory refresh failed",
                            "failed-status": "Inventory refresh failed",
                        }[outcome]
                        expect(p.get_by_text(reason, exact=False).first).to_be_visible()
                        assert not p.get_by_role("button", name="Uninstall and back up data").count()
                    expected_calls = [("managed/plan", "update"), ("managed/apply", None)]
                    if outcome == "verified":
                        expected_calls.append(("managed/plan", "remove-managed"))
                    if outcome in ("failed-refresh", "failed-status"):
                        click("Rescan")
                        expect(p.get_by_role("button", name="Uninstall both environments", exact=True)).to_be_visible()
                        expect(p.get_by_role("button", name="Uninstall and back up data")).to_have_count(0)
                    assert calls[count:] == expected_calls, calls[count:]

            try:
                review_targets()
                check_docker()
                check_desktop()
                check_prompts()
                check_updates()
                check_record_changes()
                check_apply_boundary()
                check_legacy_uninstall()
                check_unreachable()
                check_removal_return()
                assert not errors, errors
                print("PASS review targets, setup, prompts, Desktop and service recovery")
            finally:
                browser.close()
                server.shutdown()


if __name__ == "__main__":
    check_decisions()

@patch.dict(os.environ, HCM_UI="preserved")
def check_session_controls():
    """Exercise the UI against disposable status records without opening a terminal."""
    with TemporaryDirectory() as directory, sync_playwright() as pw:
        home = Path(directory)
        with LocalServer(home, home / "state", "Ubuntu") as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
            page = browser.new_page()
            page.set_default_timeout(5000)
            calls = []
            cloud = dict(environment="cloud", profiles=[], running=True, stopReference="a" * 64)
            local = dict(environment="local", profiles=[], running=False)
            status = dict(reference="c"*64, modelReference="d"*64, environments=[cloud, local])
            listener = dict(state="managed", authentication="required", model="fixture", token="never-render-session")
            unavailable = False
            display = "wayland"
            busy = "A privileged terminal is running. Complete or cancel the operation in the open terminal first."
            timeout = "The operation timed out. Check service status and Activity before repeating it."
            failure = busy
            cache = {}
            platform = "Ubuntu WSL2"
            source = "wsl"
            settings = dict(source="wsl", model="saved", gpu="off", context=4096)

            def intercept(route):
                path = route.request.url.split("/api/")[1]
                if path in ("overview", "inventory"):
                    key = (platform, path)
                    if key not in cache:
                        server.platform = platform
                        cache[key] = route.fetch().json()
                    if path == "inventory":
                        return route.fulfill(json={**cache[key], "source": source})
                    return route.fulfill(json={**cache[key], "desktopDisplay": display, "managedDesktop": True,
                        "managedServiceInstalled": True, "serviceVersion": "current", "clientIsolation": True,
                        "x11IsolationRequired": False, "managedInstallation": "Installed"})
                if path.startswith("files/status?"):
                    calls.append("status")
                    if unavailable:
                        return route.fulfill(status=409, json={"error": "Rescan the protected service."})
                    return route.fulfill(json=status)
                if path == "models":
                    return route.fulfill(json={"listener": listener, "settings": settings})
                if path in ("managed/desktop/stop", "managed/desktop/restart"):
                    calls.append((path, route.request.post_data_json))
                    if path.endswith("restart"):
                        return route.fulfill(status=202, json={"status": "pending"})
                    if failure == "lost":
                        return route.abort()
                    if failure == "malformed":
                        return route.fulfill(body="never-render-invalid-json")
                    if failure == "missing":
                        return route.fulfill(json={"message": "never-render-missing-result"})
                    return route.fulfill(status=409, json={"error": failure})
                if path == "managed/plan":
                    body = route.request.post_data_json
                    calls.append((path, body))
                    return route.fulfill(json={**body, "code": "x", "effect": "Review"})
                if path == "desktop/result":
                    calls.append("result")
                    return route.fulfill(json={"status": "verified"})
                if route.request.method == "POST":
                    calls.append("unexpected")
                    return route.abort()
                return route.continue_()

            page.route("**/api/**", intercept)
            button = lambda label: page.get_by_role("button", name=label, exact=True)
            def check_sources(width):
                nonlocal source, platform
                card = page.locator(".hc-role-local")
                access = page.locator("[data-local-access]")
                cloud["running"] = False
                calls.clear()
                for source, name in (("windows-lmstudio", "LM Studio"), ("windows-llmster", "llmster")):
                    for saved_source, model, expected in (
                        (source, "saved", "saved · 4,096 tokens"),
                        ("wsl", "saved", "Saved for another source"),
                        (source, "", "None saved"),
                    ):
                        settings.update(source=saved_source, model=model)
                        page.reload()
                        for panel in (card, access):
                            if panel == access:
                                button("Inference").click()
                                page.locator(".hc-list button").filter(has_text=name).filter(has_text="Windows").click()
                            expect(panel).to_contain_text(expected)
                            expect(panel.get_by_role("button", name="Load saved model")).to_have_count(0)
                            steps = panel.locator('[aria-label="Expected inputs"]')
                            for prompt in ("Ubuntu password", "Windows helper relay port", "exact loaded model ID",
                                           "in lowercase", "model API token", "Windows pairing code"):
                                expect(steps).to_contain_text(prompt)
                            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                platform, source = "Ubuntu", "native"
                settings.update(source=source, model="saved")
                local.update(modelConfigured=True, modelSource="llmster", model="fixture", modelLocalOnly=False,
                             actionReference="e"*64)
                page.reload()
                expected = "Model access approved · llmster (Ubuntu) · fixture · token"
                expect(card).to_contain_text(expected)
                button("Inference").click()
                page.locator(".hc-list button").filter(has_text="LM Studio").click()
                expect(access).to_contain_text(expected)
                expect(access).not_to_contain_text("Reconnect needed")
                expect(button("Launch Local Hermes")).to_have_count(0)
                assert all(c == "status" for c in calls)
                button("Reconnect Local Hermes").press("Enter")
                expect(page.locator(".hc-review")).to_be_visible()
                assert [c for c in calls if c != "status"] == [("managed/plan", dict(
                    operation="model-reconnect", environment="local", reference=status["modelReference"],
                    modelVendor="lmstudio"))]
                button("Cancel").click()
                if width == 420:
                    page.locator(".hc-detail .hc-mobile .hc-back").first.click()
                page.locator(".hc-list button").filter(has_text="llmster").first.click()
                expect(access).to_contain_text(expected)
                expect(button("Launch Local Hermes")).to_be_visible()
                for field, value in (("model", "other"), ("authentication", "disabled"), ("service", True)):
                    local["reconnectRequired"] = field == "service"
                    listener.update(model=value if field == "model" else "fixture",
                                    authentication=value if field == "authentication" else "required")
                    page.reload()
                    expect(card).to_contain_text("Reconnect needed")
                    expect(button("Launch Local Hermes")).to_have_count(0)
                    expect(button("Retry launch")).to_have_count(int(field == "service"))
                local.clear()
                local.update(environment="local", profiles=[], running=False)
                platform, source = "Ubuntu WSL2", "wsl"
                settings["source"] = source

            try:
                for width in (1340, 420):
                    page.set_viewport_size({"width": width, "height": 800})
                    failure = busy
                    cloud.pop("actionReference", None)
                    cloud["running"] = True
                    cloud["stopReference"] = "a" * 64
                    page.goto("about:blank")
                    page.goto("http://" + server.authority + "/#" + server.token)
                    expect(button("Stop Cloud Hermes")).to_be_visible()
                    expect(button("Restart Cloud Hermes")).to_have_count(0)
                    calls.clear()
                    button("Stop Cloud Hermes").press("Enter")
                    expect(button("Cancel")).to_be_focused()
                    page.keyboard.press("Escape")
                    assert not calls
                    button("Stop Cloud Hermes").click()
                    cloud["stopReference"] = "b" * 64
                    button("Confirm stop").click()
                    banner = page.locator(".hc-banner")
                    expect(banner).to_contain_text("Refused")
                    expect(banner).to_contain_text(busy)
                    assert calls == [("managed/desktop/stop", {"environment": "cloud", "reference": "a" * 64}), "status"]
                    for failure in (timeout, "Check <strong>Activity</strong>.", "lost", "malformed", "missing"):
                        calls.clear()
                        button("Stop Cloud Hermes").click()
                        button("Confirm stop").click()
                        expect(button("Stop Cloud Hermes")).to_be_enabled()
                        expect(banner).to_contain_text("Unverified")
                        if failure not in ("lost", "malformed", "missing"):
                            expect(banner).to_contain_text(failure)
                        else:
                            expect(banner).to_contain_text("Rescan")
                        expect(banner).not_to_contain_text("never-render")
                        assert calls == [("managed/desktop/stop", {"environment": "cloud", "reference": "b" * 64}), "status"]
                    failure = timeout
                    cloud["actionReference"] = "e" * 64
                    page.reload()
                    button("Restart Cloud Hermes").click()
                    calls.clear()
                    button("Confirm restart").click()
                    expect(button("Restart Cloud Hermes")).to_be_enabled()
                    assert calls == [("managed/desktop/restart", {"environment": "cloud", "reference": "b" * 64}),
                                     "result", "status"], calls
                    cloud["running"] = False
                    local.update(running=True, stopReference="9" * 64, actionReference="8" * 64)
                    page.reload()
                    for action in ("Restart", "Stop"):
                        button(action + " Local Hermes").click()
                        expect(page.get_by_role("dialog")).to_contain_text("Local Hermes")
                        calls.clear()
                        button("Confirm " + action.lower()).press("Enter")
                        expect(page.get_by_role("dialog")).to_have_count(0)
                        if action == "Stop":
                            expect(page.locator(".hc-banner")).to_contain_text("Unverified")
                        expect(button("Stop Local Hermes")).to_be_enabled()
                        assert calls == [("managed/desktop/" + action.lower(),
                                          {"environment": "local", "reference": "9" * 64}),
                                         *(["result"] if action == "Restart" else []), "status"], calls
                    local.update(running=False, modelConfigured=True, modelSource="llmster", model="fixture",
                                 modelLocalOnly=True, actionReference="e"*64)
                    page.reload()
                    expect(button("Reconnect model")).to_be_visible()
                    expect(button("Launch Local Hermes")).to_have_count(0)
                    button("Inference").click()
                    if width == 420:
                        page.locator(".hc-list button").first.click()
                    expect(button("Reconnect model")).to_be_visible()
                    expect(page.locator("body")).not_to_contain_text("never-render-session")
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    local.clear()
                    local.update(environment="local", profiles=[], running=False)
                    local["launchReason"] = "Review runtime migration in Agents."
                    page.reload()
                    expect(page.locator(".hc-role-local").get_by_role("button", name="Go to Managed Hermes")).to_be_visible()
                    expect(button("Review model access")).to_have_count(0)
                    del local["launchReason"]
                    status["modelEnvironment"] = "cloud"
                    page.reload()
                    expect(button("Review model stop")).to_be_visible()
                    expect(button("Review model access")).to_have_count(0)
                    del status["modelEnvironment"]
                    cloud["running"] = True
                    page.reload()
                    button("Stop Cloud Hermes").click()
                    unavailable = True
                    button("Confirm stop").click()
                    expect(page.locator(".hc-banner")).to_contain_text("Unverified")
                    expect(button("Stop Cloud Hermes")).to_have_count(0)
                    unavailable = False
                    assert "unexpected" not in calls
                    status["publication"] = {"status": "fresh", "lastVerified": 1710000000}
                    calls.clear()
                    button("Rescan").first.click()
                    card = page.locator(".hc-role-cloud")
                    expect(card.get_by_role("button", name="Stop Cloud Hermes")).to_be_visible()
                    assert calls == ["status"]
                    button("Manage").click()
                    expect(button("Stop Cloud Hermes")).to_have_count(0)
                    cloud.update(providerReference="f"*64, onlineProviderSetup=True, providerState="configured")
                    display = "unavailable"
                    page.reload()
                    expect(card).to_have_count(0)
                    button("Manage").click()
                    controls = ("Stop Cloud Hermes", "Restart Cloud Hermes", "Configure online", "Configure offline")
                    for name in controls:
                        expect(button(name)).to_be_visible()
                    button("Stop Cloud Hermes").press("Enter")
                    expect(button("Cancel")).to_be_focused()
                    page.keyboard.press("Escape")
                    display = "wayland"
                    page.locator("button[data-tab='1']").click()
                    button("Rescan").first.click()
                    for name in controls:
                        expect(card.get_by_role("button", name=name)).to_be_visible()
                    button("Manage").click()
                    for name in controls:
                        expect(button(name)).to_have_count(0)
                    assert not [c for c in calls if c != "status"]
                    page.locator("button[data-tab='1']").click()
                    button("Open Cloud Library").click()
                    access = page.locator(".hc-store-access")
                    expect(access).to_contain_text("Up to date")
                    expect(access).to_contain_text("Last verified")
                    status["publication"]["status"] = "stale"
                    button("Refresh").click()
                    expect(access).to_contain_text("Not current")
                    unavailable = True
                    button("Refresh").click()
                    expect(access).to_contain_text("Last verification unavailable")
                    expect(access).not_to_contain_text("Last verified")
                    unavailable = False
                    page.locator("button[data-tab='1']").click()
                    button("Open Cloud Imports").click()
                    expect(access).to_contain_text("inside an agent folder")
                    check_sources(width)
                print("PASS stop-only, cancellation, captured references, pending restart, lost status and Local approval")
            finally:
                browser.close()
                server.shutdown()
