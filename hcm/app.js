"use strict";

const token = window.location.hash.slice(1);
window.history.replaceState(null, "", window.location.pathname);
const byId = (id) => document.getElementById(id);
const status = byId("status");
let currentPlan = null;

async function api(path, data) {
    const headers = {"X-HCM-Token": token};
    const request = {headers};
    if (data !== undefined) {
        headers["Content-Type"] = "application/json";
        request.method = "POST";
        request.body = JSON.stringify(data);
    }
    const response = await fetch(path, request);
    const result = await response.json();
    if (!response.ok) {
        throw new Error(result.error || "Request failed.");
    }
    return result;
}

function clearPlan() {
    currentPlan = null;
    byId("preview").hidden = true;
}

function outcomeMessage(result) {
    if (typeof result.completedCount !== "number") return result.message;
    return result.message + " Steps completed: " + result.completedCount + ". Steps remaining: " + result.remainingCount + ".";
}

function report(error) {
    status.textContent = error.message;
}

byId("download-report").addEventListener("click", async () => {
    try {
        const reportData = await api("/api/report");
        const url = URL.createObjectURL(new Blob([JSON.stringify(reportData, null, 2)], {type: "application/json"}));
        const link = document.createElement("a");
        link.href = url;
        link.download = "hermes-config-manager-diagnostics.json";
        link.click();
        window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
        report(error);
    }
});

api("/api/overview").then((overview) => {
    byId("platform").textContent = overview.platform;
    byId("wsl-controls").hidden = !overview.platform.includes("WSL2");
    byId("ssh-controls").hidden = !overview.platform.includes("WSL2");
    for (const id of ["ssh-remove-control", "ssh-remove-package-control", "maintenance-key", "maintenance-key-label",
        "maintenance-key-remove", "windows-removal"]) {
        byId(id).hidden = !overview.platform.includes("WSL2");
    }
    const modelHost = overview.platform.includes("WSL2") ? "wsl" : "native";
    byId("model-source").querySelectorAll("option[data-host]").forEach((option) => {
        if (option.dataset.host !== modelHost) option.remove();
    });
    byId("path").value = overview.defaultPath;
    for (const [name, path] of Object.entries(overview.commands)) {
        const term = document.createElement("dt");
        const definition = document.createElement("dd");
        term.textContent = name;
        definition.textContent = path || "Unavailable on PATH";
        byId("commands").append(term, definition);
    }
    if (overview.pending.length) {
        status.textContent = "Incomplete operations or workspace changes: " + overview.pending.join(", ");
    }
}).catch(report);

let selectedModelPlan = null;
const modelStatus = byId("model-status");
api("/api/models").then((result) => {
    modelStatus.textContent = result.message;
    if (result.settings.source !== "unconfigured") {
        byId("model-source").value = result.settings.source;
        byId("model-name").value = result.settings.model || "";
        byId("model-context").value = result.settings.context || 2048;
    }
}).catch(report);

function clearModelPlan() {
    selectedModelPlan = null;
    byId("model-preview").hidden = true;
}

byId("model-cancel").addEventListener("click", clearModelPlan);
byId("model-form").addEventListener("input", clearModelPlan);
byId("model-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    clearModelPlan();
    try {
        const plan = await api("/api/models/plan", {
            action: event.submitter.name, source: byId("model-source").value, model: byId("model-name").value,
            context: Number(byId("model-context").value), gpu: byId("model-gpu").value,
        });
        byId("model-detail").textContent = [plan.effect, plan.entry.source, plan.entry.model,
            plan.url, plan.windowsCommand, ...(plan.files || []), ...(plan.argv || []).map((args) => args.join(" ")),
            ...(plan.lms || []).map((args) => args.join(" ")), "Plan " + plan.code.slice(0, 12)].filter(Boolean).join("\n");
        selectedModelPlan = plan;
        byId("model-preview").hidden = false;
    } catch (error) {
        modelStatus.textContent = error.message;
    }
});
byId("model-confirm").addEventListener("click", async () => {
    if (!selectedModelPlan) return;
    const plan = selectedModelPlan;
    clearModelPlan();
    try {
        await api("/api/models/apply", {code: plan.code});
        modelStatus.textContent = "Applying the model plan.";
        const timer = window.setInterval(async () => {
            try {
                const result = await api("/api/models/result");
                if (result.status !== "pending") {
                    window.clearInterval(timer);
                    modelStatus.textContent = [result.message, plan.windowsCommand].filter(Boolean).join("\n");
                }
            } catch (error) {
                window.clearInterval(timer);
                modelStatus.textContent = error.message;
            }
        }, 1000);
    } catch (error) {
        modelStatus.textContent = error.message;
    }
});

let pendingAgentPlan = null;
function clearAgentPlan() {
    pendingAgentPlan = null;
    byId("agent-plan").hidden = true;
}

async function previewAgentPlan(action, request) {
    clearAgentPlan();
    try {
        const root = action === "agent-sandbox";
        const endpoint = root ? "/api/agent-sandbox" : "/api/agents/" + action;
        const plan = await api(endpoint + "/plan", request);
        let details;
        switch (action) {
        case "create":
            details = [plan.name, plan.exposure, plan.role, plan.profile, plan.folder,
                "Model: " + plan.model.default, ...(plan.terminal.docker_volumes || []),
                ...(plan.disabled.length ? ["Disabled toolsets: " + plan.disabled.join(", ")] : [])];
            break;
        case "dispatch":
            details = ["Eligible profiles: " + (plan.names.join(", ") || "None"),
                ...plan.warnings, ...Object.keys(plan.files), ...plan.actions.map((argv) => argv.join(" "))];
            break;
        case "credentials":
            details = [plan.effect, plan.path, "Keys: " + plan.keys.join(", "),
                "Matching keys in the default profile: " + (plan.defaultKeysPresent.join(", ") || "None")];
            break;
        case "modify":
        case "delete":
            details = [plan.effect, plan.profile, plan.workspacePath || plan.workspace,
                ...plan.gateway, ...plan.containers.map((item) => "Container " + item.id)];
            if (action === "modify") details.push(plan.mode, plan.role, plan.rules);
            if (plan.gatewayActions) details.push(...plan.gatewayActions.map((argv) => argv.join(" ")));
            break;
        case "sandbox-prepare":
            details = [plan.effect, plan.sandbox, ...plan.containers.map((item) => "Container " + item.id)];
            break;
        case "agent-sandbox":
            details = [plan.effect, plan.target, ...plan.diagnostics.map((argv) => argv.join(" "))];
            break;
        default:
            details = [plan.effect, plan.workspace, ...plan.files];
        }
        if (plan.argv) details.push(...(root ? plan.argv.map((argv) => argv.join(" ")) : [plan.argv.join(" ")]));
        byId("agent-plan-details").textContent = [...details, "Plan " + plan.code.slice(0, 12)].join("\n");
        pendingAgentPlan = {action, code: plan.code, name: plan.name, endpoint, root};
        byId("agent-plan").hidden = false;
        byId("agent-confirm").focus();
    } catch (error) {
        report(error);
    }
}

byId("agent-tooling").addEventListener("click", () => previewAgentPlan("tooling", {}));
byId("agent-create").addEventListener("input", clearAgentPlan);
byId("agent-create").addEventListener("submit", (event) => {
    event.preventDefault();
    previewAgentPlan("create", {name: byId("agent-name").value,
        mode: byId("agent-mode").value, role: byId("agent-role").value});
});
byId("agent-cancel").addEventListener("click", clearAgentPlan);
byId("agent-confirm").addEventListener("click", async () => {
    if (!pendingAgentPlan) return;
    const {action, code, name, endpoint, root} = pendingAgentPlan;
    const destructive = ["delete", "sandbox-prepare", "agent-sandbox"].includes(action);
    const confirmation = destructive ? window.prompt("Type " + name + " to confirm this profile operation.") : undefined;
    if (destructive && confirmation !== name) return;
    clearAgentPlan();
    try {
        await api(endpoint + "/apply", {code, confirmation});
        status.textContent = "Applying the confirmed agent plan.";
        const timer = window.setInterval(async () => {
            try {
                const result = await api(root ? endpoint + "/result" : "/api/agents/result");
                if (result.status !== "pending") {
                    window.clearInterval(timer);
                    status.textContent = outcomeMessage(result);
                }
            } catch (error) {
                window.clearInterval(timer);
                report(error);
            }
        }, 1000);
    } catch (error) {
        report(error);
    }
});

byId("agent-maintenance").addEventListener("input", clearAgentPlan);
byId("agent-maintenance").addEventListener("submit", (event) => {
    event.preventDefault();
    const repair = event.submitter.name === "repair-mounts";
    previewAgentPlan(repair ? "modify" : event.submitter.name, {
        repair, name: byId("maintenance-name").value, mode: byId("maintenance-mode").value,
        role: byId("maintenance-role").value || null, rules: byId("maintenance-rules").value || null,
        workspace: byId("maintenance-workspace").checked,
    });
});

function checkbox(value, text, checked = false) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = value;
    input.checked = checked;
    label.append(input, document.createTextNode(" " + text));
    return label;
}

const selectedValues = (id) => Array.from(byId(id).querySelectorAll("input:checked"), (input) => input.value);

byId("dispatch-load").addEventListener("click", async () => {
    try {
        const {profiles} = await api("/api/agents/dispatch");
        const fields = byId("dispatch-profiles");
        fields.querySelectorAll("label").forEach((item) => item.remove());
        if (!profiles.length || profiles.some((profile) => profile.unknown)) {
            status.textContent = "One or more gateway homes have unavailable dispatch settings.";
            byId("dispatch-form").hidden = true;
            return;
        }
        const selected = profiles.find((profile) => profile.name === "default").selected;
        for (const profile of profiles) {
            fields.append(checkbox(profile.name, profile.name + (profile.cloud ? " · cloud" : ""),
                selected === null || selected.includes(profile.name)));
        }
        byId("dispatch-form").hidden = false;
    } catch (error) {
        report(error);
    }
});
byId("dispatch-form").addEventListener("input", clearAgentPlan);
byId("dispatch-form").addEventListener("submit", (event) => {
    event.preventDefault();
    previewAgentPlan("dispatch", {names: selectedValues("dispatch-profiles")});
});

let credentialProfiles = [];
function showCredentialKeys() {
    clearAgentPlan();
    const target = byId("credential-keys");
    target.querySelectorAll("label").forEach((item) => item.remove());
    const selected = credentialProfiles.find((profile) => profile.name === byId("credential-profile").value);
    if (selected) {
        for (const key of selected.keys) target.append(checkbox(key, key));
    }
}

byId("privacy-load").addEventListener("click", async () => {
    try {
        const {profiles, checks} = await api("/api/agents/privacy");
        const list = byId("privacy-results");
        list.replaceChildren();
        const entries = [...checks.map((item) => [item.name, item.result + " · " + item.detail]),
            ...profiles.map((item) => [item.name, item.keys === null ? "Keys unavailable" : item.keys.join(", ") || "No keys"])];
        for (const [name, detail] of entries) {
            const term = document.createElement("dt");
            const description = document.createElement("dd");
            term.textContent = name;
            description.textContent = detail;
            list.append(term, description);
        }
        credentialProfiles = profiles.filter((item) => (item.mode === "cloud" || item.provider === "openai-codex") && item.keys?.length);
        byId("credential-profile").replaceChildren(...credentialProfiles.map((profile) => {
            const option = document.createElement("option");
            option.value = option.textContent = profile.name;
            return option;
        }));
        byId("credential-form").hidden = !credentialProfiles.length;
        showCredentialKeys();
    } catch (error) {
        report(error);
    }
});
byId("credential-profile").addEventListener("change", showCredentialKeys);
byId("credential-keys").addEventListener("input", clearAgentPlan);
byId("credential-form").addEventListener("submit", (event) => {
    event.preventDefault();
    previewAgentPlan("credentials", {name: byId("credential-profile").value, keys: selectedValues("credential-keys")});
});

byId("agents-check").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    const results = byId("agent-check-results");
    button.disabled = true;
    try {
        const {profiles} = await api("/api/agents/confinement");
        results.replaceChildren();
        for (const profile of profiles) {
            const term = document.createElement("dt");
            const detail = document.createElement("dd");
            term.textContent = profile.name;
            detail.textContent = profile.result + " · " + profile.detail;
            results.append(term, detail);
        }
        if (!profiles.length) {
            const detail = document.createElement("dd");
            detail.textContent = "No named profiles found.";
            results.append(detail);
        }
    } catch (error) {
        report(error);
    } finally {
        button.disabled = false;
    }
});

byId("path").addEventListener("input", clearPlan);
byId("cancel").addEventListener("click", clearPlan);
byId("workspace-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    clearPlan();
    status.textContent = "";
    const path = byId("path").value;
    const button = event.submitter;
    button.disabled = true;
    try {
        const plan = await api("/api/workspace/plan", {path});
        if (byId("path").value !== path) {
            return;
        }
        currentPlan = plan;
        byId("actions").replaceChildren(...plan.actions.map((action) => {
            const item = document.createElement("li");
            item.textContent = action;
            return item;
        }));
        byId("code").textContent = plan.code.slice(0, 12);
        byId("apply").disabled = plan.actions.length === 0;
        byId("preview").hidden = plan.actions.length === 0;
        if (plan.actions.length === 0) {
            status.textContent = "Workspace already configured.";
        }
    } catch (error) {
        report(error);
    } finally {
        button.disabled = false;
    }
});

byId("apply").addEventListener("click", async () => {
    if (!currentPlan) {
        return;
    }
    const {id, code} = currentPlan;
    clearPlan();
    status.textContent = "Applying confirmed changes.";
    try {
        const result = await api("/api/workspace/apply", {id, code});
        status.textContent = "Workspace verified at " + result.path;
    } catch (error) {
        report(error);
    }
});

let dockerCode = null;
function clearDockerPlan() {
    dockerCode = null;
    byId("docker-preview").hidden = true;
}

byId("docker-cancel").addEventListener("click", clearDockerPlan);
byId("docker-plan").addEventListener("click", async () => {
    clearPlan();
    clearDockerPlan();
    try {
        const plan = await api("/api/docker/plan", {});
        dockerCode = plan.code;
        byId("docker-effect").textContent = plan.effect;
        byId("docker-commands").textContent = [...plan.diagnostics, ...plan.argv]
            .map((argv) => argv.join(" ")).join("\n") + "\nPlan " + plan.code.slice(0, 12);
        byId("docker-preview").hidden = false;
    } catch (error) {
        report(error);
    }
});

byId("docker-apply").addEventListener("click", async () => {
    if (!dockerCode) {
        return;
    }
    const code = dockerCode;
    clearDockerPlan();
    try {
        await api("/api/docker/apply", {code});
        status.textContent = "Complete authentication in the terminal.";
        let result;
        do {
            await new Promise((resolve) => setTimeout(resolve, 1000));
            result = await api("/api/docker/result");
        } while (result.status === "pending");
        status.textContent = outcomeMessage(result);
    } catch (error) {
        report(error);
    }
});

byId("discover").addEventListener("click", async () => {
    const button = byId("discover");
    button.disabled = true;
    try {
        const result = await api("/api/discovery");
        byId("assets").replaceChildren(...result.assets.flatMap((asset) => {
            const term = document.createElement("dt");
            const detail = document.createElement("dd");
            term.textContent = asset.name;
            detail.textContent = asset.status + ". " + asset.detail;
            return [term, detail];
        }));
    } catch (error) {
        report(error);
    } finally {
        button.disabled = false;
    }
});

let hermesCode = null;
function clearHermesPlan() {
    hermesCode = null;
    byId("hermes-preview").hidden = true;
}

byId("hermes-cancel").addEventListener("click", clearHermesPlan);
byId("hermes-plan").addEventListener("click", async () => {
    clearPlan();
    clearDockerPlan();
    clearHermesPlan();
    try {
        const plan = await api("/api/hermes/plan", {});
        hermesCode = plan.code;
        byId("hermes-effect").textContent = plan.effect;
        byId("hermes-commands").textContent = [
            plan.url, "SHA-256 " + plan.sha256, plan.argv.join(" "), ...plan.paths,
        ].join("\n");
        byId("hermes-preview").hidden = false;
    } catch (error) {
        report(error);
    }
});

byId("hermes-apply").addEventListener("click", async () => {
    if (!hermesCode) {
        return;
    }
    const code = hermesCode;
    clearHermesPlan();
    try {
        await api("/api/hermes/apply", {code});
        status.textContent = "Hermes installation is running.";
        let result;
        do {
            await new Promise((resolve) => setTimeout(resolve, 2000));
            result = await api("/api/hermes/result");
        } while (result.status === "pending");
        status.textContent = outcomeMessage(result);
    } catch (error) {
        report(error);
    }
});

let wslCode = null;
let wslAction = null;
function clearWslPlan() {
    wslCode = null;
    byId("wsl-preview").hidden = true;
}
byId("wsl-cancel").addEventListener("click", clearWslPlan);
async function previewWsl(kind) {
    clearPlan();
    clearDockerPlan();
    clearHermesPlan();
    clearWslPlan();
    try {
        const plan = await api("/api/" + kind + "/plan", {});
        wslCode = plan.code;
        wslAction = kind;
        byId("wsl-effect").textContent = plan.effect;
        byId("wsl-commands").textContent = [
            plan.target, ...(plan.settings || []),
            ...(plan.result_hash ? ["SHA-256 " + plan.result_hash] : ["Remove the app-created file"]),
            ...[...plan.diagnostics, ...plan.argv].map((argv) => argv.join(" ")),
            "Plan " + plan.code.slice(0, 12),
        ].join("\n");
        byId("wsl-preview").hidden = false;
    } catch (error) {
        report(error);
    }
}
byId("wsl-plan").addEventListener("click", () => previewWsl("wsl"));
byId("wsl-restore-plan").addEventListener("click", () => previewWsl("wsl-restore"));
byId("wsl-apply").addEventListener("click", async () => {
    if (!wslCode) return;
    const code = wslCode;
    const kind = wslAction;
    clearWslPlan();
    try {
        await api("/api/" + kind + "/apply", {code});
        status.textContent = "Complete authentication in the terminal.";
        let result;
        do {
            await new Promise((resolve) => setTimeout(resolve, 1000));
            result = await api("/api/" + kind + "/result");
        } while (result.status === "pending");
        status.textContent = outcomeMessage(result);
    } catch (error) {
        report(error);
    }
});

let prerequisiteCode = null;
function clearPrerequisitePlan() {
    prerequisiteCode = null;
    byId("prerequisite-preview").hidden = true;
}
byId("prerequisite-cancel").addEventListener("click", clearPrerequisitePlan);
byId("prerequisite-kind").addEventListener("change", clearPrerequisitePlan);
byId("prerequisite-plan").addEventListener("click", async () => {
    clearPrerequisitePlan();
    try {
        const kind = byId("prerequisite-kind").value;
        const plan = await api("/api/prerequisite/plan", {kind});
        if (byId("prerequisite-kind").value !== kind) return;
        prerequisiteCode = plan.code;
        byId("prerequisite-effect").textContent = plan.effect;
        byId("prerequisite-commands").textContent = [...plan.diagnostics, ...plan.argv]
            .map((argv) => argv.join(" ")).join("\n") + "\nPlan " + plan.code.slice(0, 12);
        byId("prerequisite-preview").hidden = false;
    } catch (error) {
        report(error);
    }
});
byId("prerequisite-apply").addEventListener("click", async () => {
    if (!prerequisiteCode) return;
    const code = prerequisiteCode;
    clearPrerequisitePlan();
    try {
        await api("/api/prerequisite/apply", {code});
        status.textContent = "Complete authentication in the terminal.";
        let result;
        do {
            await new Promise((resolve) => setTimeout(resolve, 1000));
            result = await api("/api/prerequisite/result");
        } while (result.status === "pending");
        status.textContent = outcomeMessage(result);
    } catch (error) {
        report(error);
    }
});

let serviceCode = null;
function clearServicePlan() {
    serviceCode = null;
    byId("service-preview").hidden = true;
}
byId("service-cancel").addEventListener("click", clearServicePlan);
byId("service-kind").addEventListener("change", clearServicePlan);
byId("service-plan").addEventListener("click", async () => {
    clearServicePlan();
    try {
        const kind = byId("service-kind").value;
        const plan = await api("/api/service/plan", {kind});
        if (byId("service-kind").value !== kind) return;
        serviceCode = plan.code;
        byId("service-effect").textContent = plan.effect;
        byId("service-commands").textContent = [
            ...plan.argv.map((argv) => argv.join(" ")),
            ...(plan.recovery ? ["If verification fails: " + plan.recovery.join(" ")] : []),
        ].join("\n");
        byId("service-preview").hidden = false;
    } catch (error) {
        report(error);
    }
});
byId("service-apply").addEventListener("click", async () => {
    if (!serviceCode) return;
    const code = serviceCode;
    clearServicePlan();
    try {
        await api("/api/service/apply", {code});
        status.textContent = "Running confirmed operation.";
        let result;
        do {
            await new Promise((resolve) => setTimeout(resolve, 1500));
            result = await api("/api/service/result");
        } while (result.status === "pending");
        status.textContent = outcomeMessage(result);
    } catch (error) {
        report(error);
    }
});

let sshCode = null;
function clearSshPlan() {
    sshCode = null;
    byId("ssh-preview").hidden = true;
}
byId("ssh-cancel").addEventListener("click", clearSshPlan);
byId("ssh-port").addEventListener("input", clearSshPlan);
byId("ssh-plan").addEventListener("click", async () => {
    clearSshPlan();
    try {
        const port = Number(byId("ssh-port").value);
        const result = await api("/api/ssh/plan", {port});
        if (Number(byId("ssh-port").value) !== port) return;
        sshCode = result.code;
        byId("ssh-commands").textContent = [
            result.effect, result.configuration,
            ...[...result.diagnostics, ...result.argv].map((argv) => argv.join(" ")),
        ].join("\n");
        byId("ssh-preview").hidden = false;
    } catch (error) {
        report(error);
    }
});
byId("ssh-apply").addEventListener("click", async () => {
    if (!sshCode) return;
    const code = sshCode;
    clearSshPlan();
    try {
        await api("/api/ssh/apply", {code});
        status.textContent = "Complete authentication in the terminal.";
        let result;
        do {
            await new Promise((resolve) => setTimeout(resolve, 1000));
            result = await api("/api/ssh/result");
        } while (result.status === "pending");
        status.textContent = outcomeMessage(result);
    } catch (error) {
        report(error);
    }
});

let keyCode = null;
function clearKeyPlan() {
    keyCode = null;
    byId("ssh-key-preview").hidden = true;
}
byId("ssh-key").addEventListener("input", clearKeyPlan);
byId("ssh-key-cancel").addEventListener("click", clearKeyPlan);
byId("ssh-key-plan").addEventListener("click", async () => {
    clearKeyPlan();
    try {
        const key = byId("ssh-key").value;
        const plan = await api("/api/ssh-key/plan", {key});
        if (byId("ssh-key").value !== key) return;
        keyCode = plan.code;
        byId("ssh-key-detail").textContent = "Add " + plan.fingerprint + " to " + plan.target + " for loopback connections.";
        byId("ssh-key-preview").hidden = false;
    } catch (error) {
        report(error);
    }
});
byId("ssh-key-apply").addEventListener("click", async () => {
    if (!keyCode) return;
    const code = keyCode;
    clearKeyPlan();
    try {
        const result = await api("/api/ssh-key/apply", {code});
        byId("ssh-key").value = "";
        status.textContent = "Key verified. Connect Windows Desktop as " + result.user + " to " + result.host + ":" + result.port + ".";
    } catch (error) {
        report(error);
    }
});

let maintenancePlan = null;
const maintenanceStatus = byId("maintenance-status");

function clearMaintenance() {
    maintenancePlan = null;
    byId("maintenance-preview").hidden = true;
}

byId("maintenance-scan").addEventListener("click", async () => {
    clearMaintenance();
    try {
        const assets = await api("/api/maintenance/assets");
        const populate = (id, entries) => {
            const select = byId(id);
            select.replaceChildren();
            for (const [value, label, disabled] of entries) {
                const option = new Option(label, value);
                option.disabled = Boolean(disabled);
                select.add(option);
            }
            if (!select.options.length) select.add(new Option("None discovered", ""));
        };
        populate("maintenance-hermes", assets.hermes.map(({launcher, checkout}) =>
            [launcher, checkout ? launcher + " → " + checkout : launcher + " (unsupported layout)", !checkout]));
        populate("docker-remove-package", assets.docker.map((name) => [name, name === "snap-docker" ? "Docker snap" : name]));
        populate("legacy-gateway-name", assets.gateways.map((unit) => [unit, unit]));
        populate("user-gateway-name", assets.userGateways.map((unit) => [unit, unit]));
        populate("hermes-recovery", assets.recoveries.map((id) => [id, id.split("-")[1].slice(0, 12)]));
        maintenanceStatus.textContent = "Installed assets refreshed.";
    } catch (error) {
        maintenanceStatus.textContent = error.message;
    }
});

byId("maintenance-cancel").addEventListener("click", clearMaintenance);
byId("maintenance-form").addEventListener("input", clearMaintenance);
byId("backups-load").addEventListener("click", async () => {
    clearMaintenance();
    try {
        const {backups} = await api("/api/maintenance");
        const list = byId("backup-list");
        list.querySelectorAll("label").forEach((element) => element.remove());
        for (const item of backups) {
            list.append(checkbox(item.id, [item.name, item.source, item.date,
                item.credentialRisk ? "may contain credentials" : ""].filter(Boolean).join(" · ")));
        }
        maintenanceStatus.textContent = backups.length ? "" : "No eligible private backups found.";
    } catch (error) {
        maintenanceStatus.textContent = error.message;
    }
});
byId("maintenance-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    clearMaintenance();
    try {
        const action = event.submitter.name;
        const plan = action === "docker-remove" || action === "docker-replace"
            ? await api("/api/docker-remove/plan", {package: byId("docker-remove-package").value, replace: action === "docker-replace"})
            : ["legacy-gateway-remove", "legacy-gateway-migrate"].includes(action)
                ? await api("/api/legacy-gateway-migrate/plan", {
                    unit: byId("legacy-gateway-name").value.trim(), remove: action === "legacy-gateway-remove"
                })
            : action === "legacy-model-migrate" ? await api("/api/legacy-model-migrate/plan", {})
            : action === "remove-support" ? await api("/api/prerequisite/plan", {kind: byId("maintenance-dependent").value})
            : action === "ssh-remove" ? await api("/api/ssh-remove/plan", {package: byId("ssh-remove-package").checked})
            : await api("/api/maintenance/plan", {action, launcher: byId("maintenance-hermes").value, recovery: byId("hermes-recovery").value, unit: byId("user-gateway-name").value, ids: action === "hermes-remove"
                ? [["launcher", "remove-hermes-launcher"], ["checkout", "remove-hermes-checkout"]]
                    .filter(([, id]) => byId(id).checked).map(([name]) => name)
                : selectedValues(action === "tooling-remove" ? "tooling-remove-list" : "backup-list"), key: byId("maintenance-key").value});
        const details = Array.isArray(plan.files) ? plan.files : plan.ids || plan.tooling?.files || plan.images || [];
        byId("maintenance-details").textContent = [plan.effect, ...details, ...(plan.transaction || []),
            ...(plan.argv || []).map((line) => line.join(" ")), ...(plan.userActions || []).map((line) => line.join(" ")),
            plan.userUnitContent, ...(plan.rollback || []).map((line) => "Manual reactivation " + line.join(" ")), "Plan " + plan.code.slice(0, 12)].filter(Boolean).join("\n");
        maintenancePlan = plan;
        byId("maintenance-preview").hidden = false;
    } catch (error) {
        maintenanceStatus.textContent = error.message;
    }
});
byId("maintenance-apply").addEventListener("click", async () => {
    if (!maintenancePlan) return;
    const {code, kind, action, package: packageName} = maintenancePlan;
    const endpoint = ["ssh-remove", "legacy-model-migrate", "legacy-gateway-migrate"].includes(kind)
        ? "/api/" + kind
        : kind?.startsWith("remove-") ? "/api/prerequisite"
        : packageName ? "/api/docker-remove" : "/api/maintenance";
    const packageToConfirm = typeof packageName === "string" ? packageName
        : kind === "ssh-remove" && packageName ? "openssh-server" : null;
    const requiredText = action === "backups" ? "REMOVE BACKUPS" : packageToConfirm;
    const confirmation = requiredText ? window.prompt("Type " + requiredText + " to confirm removal.") : undefined;
    if (requiredText && confirmation !== requiredText) return;
    clearMaintenance();
    try {
        await api(endpoint + "/apply", {code, confirmation});
        maintenanceStatus.textContent = "Applying maintenance plan.";
        const timer = window.setInterval(async () => {
            try {
                const result = await api(endpoint + "/result");
                if (result.status !== "pending") {
                    window.clearInterval(timer);
                    maintenanceStatus.textContent = outcomeMessage(result);
                }
            } catch (error) {
                window.clearInterval(timer);
                maintenanceStatus.textContent = error.message;
            }
        }, 1000);
    } catch (error) {
        maintenanceStatus.textContent = error.message;
    }
});
