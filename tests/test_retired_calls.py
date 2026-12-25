"""Removable in-process controls. Never read or execute the retirement archive."""
from contextlib import ExitStack, contextmanager
from functools import wraps
from unittest.mock import patch
import json
import sys
from types import ModuleType
import unittest

import hcm

import test_server
from hcm import dispatch, hermes_assets, maintenance, models, privilege, profile_management, server, services

# Former module lookups. None of these whole functions had retained import aliases.
WHOLE = {
    "services": "cleanup_desktop_tools gateway_config launch_desktop publish_gateway_unit "
                "replacement_gateway_unit restore_gateway_backup save_gateway_backup verify_gateway_listener",
    "dispatch": "edit_list service_action verify_effective list_from configuration",
    "access": "preview run",
    "folders": "preview apply",
    "privacy": "read_env profiles credential_plan run checks",
    "confinement": "inventory",
    "agents": "cloud_credential_sources sandbox_image_id",
    "profile_management": "pause_default_gateway",
    "maintenance": "hermes_version recorded_docker_profiles refresh_docker_images update_hermes",
    "vendor": "install install_prepared installer_plan local_upgrade_plan plan prepared_installer "
              "run_upgrade_terminal upgrade upgrade_plan",
    "hermes_assets": "restore_configuration",
}


@contextmanager
def guarded(test, session, *, control=False):
    hits = []

    def reject(symbol):
        message = "HCM_RETIRED_CALL " + symbol
        hits.append(message)
        raise ValueError(message)

    def trap(symbol):
        return lambda *args, **kwargs: reject(symbol)

    with ExitStack() as bindings:
        def branch(module, name, retired):
            original = getattr(module, name)

            @wraps(original)
            def checked(*args, **kwargs):
                if retired(*args, **kwargs):
                    reject(module.__name__ + "." + name)
                return original(*args, **kwargs)

            bindings.enter_context(patch.object(module, name, checked))

        if control:
            bindings.enter_context(patch.object(services, "read_state", trap("hcm.services.read_state")))
        else:
            # The deleted parent module exists only during this guarded journey.
            privacy = ModuleType("hcm.privacy")
            bindings.enter_context(patch.dict(sys.modules, {"hcm.privacy": privacy}))
            bindings.enter_context(patch.object(hcm, "privacy", privacy, create=True))
            for module, names in WHOLE.items():
                for name in names.split():
                    symbol = f"hcm.{module}.{name}"
                    bindings.enter_context(patch(symbol, trap(symbol), create=True))
            # Check action selection only after HTTP refusal gates. The public
            # refusal paths and direct negative tests must remain callable.
            branch(dispatch, "preview", lambda home, names: True)
            branch(dispatch, "run", lambda home, state, plan, record: True)
            branch(services, "preview", lambda home, kind: kind in ("engine", "desktop"))
            branch(maintenance, "preview", lambda home, state, data:
                   data.get("action") in ("image", "hermes-update", "hermes-replace"))
            branch(models, "preview", lambda home, state, platform, data:
                   data.get("action") in ("configure-profile", "verify-profile"))
            branch(profile_management, "preview", lambda home, state, action, data: action == "delete")
            branch(hermes_assets, "preview", lambda home, state, data: data.get("action") == "hermes-replace")
            for module in (privilege, server):
                branch(module, "legacy_gateway_plan",
                       lambda state, nonce, unit_name=None, remove_only=False: remove_only is not True)
        try:
            yield
        finally:
            if session.server.vendor_job:
                worker, _ = session.server.vendor_job
                worker.join(5)
                test.assertFalse(worker.is_alive())
            if hits:
                test.fail(hits[0])


class RetirementControl(unittest.TestCase):
    def setUp(self):
        self.session = test_server.LocalSessionTest()
        self.addCleanup(self.session.doCleanups)
        self.session.setUp()
        self.unit = self.session.home / ".config/systemd/user/hermes-gateway.service"
        self.unit.parent.mkdir(parents=True)
        self.unit.write_text("owner fixture")
        self.execute = self.enterContext(patch.object(services, "run_bounded", return_value=(0, "")))

    def post(self, route, **data):
        return self.session.request("/api/" + route, "POST", data, **self.session.auth())

    def test_caught_hits_fail_the_guard_even_in_a_worker(self):
        marker = "^HCM_RETIRED_CALL hcm[.]services[.]read_state$"
        with guarded(self, self.session, control=True):
            self.assertEqual(self.post("service/plan", kind="gateway-start")[0], 409)
        with self.assertRaisesRegex(AssertionError, marker), guarded(self, self.session, control=True):
            refused = self.post("service/plan", kind="gateway-stop")
        self.assertEqual(refused[0], 409)
        with patch.object(services, "read_state", return_value=str(self.unit)):
            status, plan = self.post("service/plan", kind="gateway-stop")
            self.assertEqual(status, 200)
        with self.assertRaisesRegex(AssertionError, marker), guarded(self, self.session, control=True):
            accepted = self.post("service/apply", code=plan["code"])
        self.assertEqual(accepted[0], 202)
        self.execute.assert_not_called()

    def test_deleted_module_trap_is_scoped(self):
        marker = "^HCM_RETIRED_CALL hcm[.]privacy[.]checks$"
        with self.assertRaisesRegex(AssertionError, marker), guarded(self, self.session):
            from hcm.privacy import checks
            with self.assertRaises(ValueError):
                checks()
        self.assertNotIn("hcm.privacy", sys.modules)
        self.assertFalse(hasattr(hcm, "privacy"))

    def test_supported_worker_and_retired_routes(self):
        with patch.object(services, "read_state",
                          side_effect=[str(self.unit), str(self.unit), "inactive"]), guarded(self, self.session):
            for kind in ("access", "folders", "credentials"):
                for operation in ("plan", "apply"):
                    self.assertEqual(self.post(f"agents/{kind}/{operation}", code="old")[0], 410)
            for route, data, expected in (
                ("hermes", {}, 410), ("hermes-upgrade", {}, 410),
                ("service", {"kind": "desktop"}, 409), ("service", {"kind": "engine"}, 409),
                ("agents/dispatch", {}, 410), ("agents/delete", {}, 410),
                ("legacy-gateway-migrate", {"remove": False}, 410),
                ("maintenance", {"action": "hermes-replace"}, 409),
                ("maintenance", {"action": "hermes-update"}, 409),
                ("maintenance", {"action": "image"}, 409),
                ("models", {"action": "configure-profile"}, 409),
                ("models", {"action": "verify-profile"}, 409),
            ):
                self.assertEqual(self.post(route + "/plan", **data)[0], expected, route)
            status, plan = self.post("service/plan", kind="gateway-stop")
            self.assertEqual(status, 200)
            self.assertEqual(self.post("service/apply", code=plan["code"])[0], 202)
        self.execute.assert_called_once()
        self.assertEqual(json.loads(self.session.server.vendor_job[1].read_text())["status"], "verified")
