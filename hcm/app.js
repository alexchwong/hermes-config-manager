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

function report(error) {
    status.textContent = error.message;
}

api("/api/overview").then((overview) => {
    byId("platform").textContent = overview.platform;
    byId("wsl-controls").hidden = !overview.platform.includes("WSL2");
    byId("ssh-controls").hidden = !overview.platform.includes("WSL2");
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
        status.textContent = result.message;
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
        status.textContent = result.message;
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
        status.textContent = result.message;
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
        status.textContent = result.message;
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
        status.textContent = result.message;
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
byId("ssh-plan").addEventListener("click", async () => {
    clearSshPlan();
    try {
        const result = await api("/api/ssh/plan", {});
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
        status.textContent = result.message;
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
