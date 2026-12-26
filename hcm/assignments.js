// Both interfaces submit only changes bound to the same protected observation.
function createAssignmentEditor() {
  "use strict";
  let draftReview, draftRoles = {};
  function render(ui) {
    const {data, boundary, available, currentReview, desc, line, button, copy,
      esc, paint, actions, managed, refresh} = ui;
    const ref = boundary.serverReview;
    if (draftReview !== ref) {
      draftReview = ref;
      draftRoles = {};
    }
    const current = () => available() && data.serviceVersion === "current" &&
      typeof ref === "string" && /^[a-f0-9]{64}$/.test(ref) && currentReview() === ref &&
      ["local", "cloud"].every((role) => {
        const row = boundary.environments?.find((item) => item.environment === role);
        return row && row.running === (boundary.serverStop?.role === role) && !row.paused;
      });
    let html = desc(
      "Local Hermes works offline. Cloud Hermes has internet access. Only Local can use LM Studio. Approval covers every eligible model on a server, including later additions. Choose the server and model in Hermes.",
    ) + desc(
      "Disable LM Link first. If you turn it on later, prompts could reach other devices for up to two minutes. HCM keeps server tokens outside Hermes. Servers may log requests. Without authentication, other users on this computer may have access.",
    );
    if (boundary.localServers.length)
      html += desc("Hermes may not detect the context window. Check it in the server app and set a matching context budget in Hermes. HCM blocks per-request Ollama options such as num_ctx.");
    if (!current()) html += desc("Check the service and any paused gateway, then rescan before changing access.");
    else if (boundary.serverStop)
      html += desc(`Applying changes stops ${boundary.serverStop.role === "cloud" ? "Cloud" : "Local"} Hermes, its sessions and ${boundary.serverStop.workers} active Kanban tasks. Relaunch manually.`);
    if (!boundary.localServers.length)
      html += desc("No eligible server found. Start a server on loopback and rescan.");
    for (const row of boundary.localServers) {
      const base = `http://127.0.0.1:${row.port}/v1`;
      const product = row.product || "LM Studio";
      const saved = !row.pending && row.role !== "neither";
      const changed = draftRoles[row.id];
      const label = (role) => role[0].toUpperCase() + role.slice(1);
      const select = (role, title) => button(title, () => {
        if (role) draftRoles[row.id] = role;
        else delete draftRoles[row.id];
        paint();
      }, "", "", title + " " + row.id);
      html += line(product + " · " + (row.windows ? "Windows" : data.wslDistro || "Ubuntu"), row.listening ? "Listening" : "Unavailable") +
        `<code>${esc(base)}</code>` +
        (saved ? button("Copy address", (el) => copy(el, base), "copy", "", "copy " + row.id) : "") +
        line("Assignment", (row.pending ? "Pending restart · " : "") + label(row.role) + (changed ? " → " + label(changed) : "")) +
        line("Access", (row.active ? "Active" : "Closed") + " · Model activity " + (row.active && row.modelActivity || "unknown"));
      if (row.pending)
        html += desc(row.restarted ? "The previous processes exited. Review access again." :
          "Restart the server and its workers outside HCM, then rescan. Withdrawing leaves any Ollama cloud change in place.");
      else if (!row.listening) html += desc("Start the saved server and rescan, or withdraw it while offline.");
      if (product === "LM Studio") html += desc("Cloud access is unavailable for LM Studio.");
      if (product === "Ollama")
        html += desc(row.windows ? "Use ollama serve. Local requires Ollama cloud disabled. Confirm any account change in the paired window." : "Set OLLAMA_KV_CACHE_DISK_SIZE=0 before starting Ollama. Local also requires Ollama cloud disabled.");
      if (product === "llama.cpp")
        html += desc("Use a local GGUF file or start an offline router with --offline and --models-dir.");
      if (!current()) continue;
      if (changed) html += select(null, "Undo change");
      else {
        if (row.listening && !row.pending) {
          if (row.role !== "local") html += select("local", "Choose Local");
          if (product !== "LM Studio" && row.role !== "cloud") html += select("cloud", "Choose Cloud");
        }
        if (row.pending && row.restarted) html += select(row.role, "Finish review");
        if (saved || row.pending) html += select("neither", "Choose Neither");
      }
    }
    if (current() && Object.keys(draftRoles).length)
      html += actions(managed("Review assignments", "assign-servers",
        { reference: ref, assignments: { ...draftRoles } },
        { current, note: desc("The service pauses. Both gateways will be stopped. Enter any token only in the private terminal.") },
        "hc-primary"),
        button("Discard changes", () => { draftRoles = {}; paint(); }));
    return html + button("Rescan servers", refresh, "scan");
  }
  return { render, reset() { draftRoles = {}; } };
}
