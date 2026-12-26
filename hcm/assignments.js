// Both interfaces submit only changes bound to the same protected observation.
function createAssignmentEditor() {
  "use strict";
  let draftReview, draftRoles = {};
  let startupOpen = false, helpOpen = false, snapshot, sequence = 0;
  function startup(ui) {
    const {api, data, available, paint, button, desc, line, managed, userStartup} = ui;
    const toggle = (label, action, selector) => button(label, () => {
      action();
      paint();
      document.querySelector(selector + " button")?.focus();
    });
    const inspect = async () => {
      const generation = ++sequence;
      snapshot = null;
      paint();
      try {
        const report = await api("models/startup");
        if (generation === sequence) snapshot = report;
      } catch {
        if (generation === sequence) snapshot = {error: true};
      }
      if (generation === sequence) paint();
    };
    let html = '<div data-provider-startup>' + line("Advanced", "Provider startup") +
      toggle(startupOpen ? "Close provider startup" : "Provider startup", () => {
        startupOpen = !startupOpen;
        snapshot = undefined;
        helpOpen = false;
        sequence++;
      }, "[data-provider-startup]");
    if (!startupOpen) return html + "</div>";
    html += desc("Startup changes apply at the next event. The server can run while HCM is closed. No server starts or stops now. Assignments stay unchanged.") +
      '<div data-startup-help>' + line("LM Studio", "Configure in LM Studio") +
      toggle(helpOpen ? "Close startup help" : "How to enable startup", () => {
        helpOpen = !helpOpen;
      }, "[data-startup-help]");
    if (helpOpen) html += desc("Open Settings (Ctrl+,) in LM Studio. Enable running the LLM server on login. Check that LM Link is disabled.") +
      desc("In Developer, leave Serve on Local Network off. Require Authentication is optional. If enabled, enter the key only in the private terminal when asked.") +
      desc("Turn on Just in Time Model Loading to load on request. Set idle unload to free memory. Start the server so LM Studio can restore its running state at sign-in. Check the tray after login. Sign-in happens after boot.") +
      desc("Return here and rescan servers. Detection alone cannot confirm a working route.");
    html += "</div>" + button("Check startup settings", inspect, "scan");
    const report = snapshot;
    if (report === null) html += desc("Checking startup settings…");
    if (report?.error) html += desc("Check the installed service and try again.");
    if (report?.rows) {
      if (data.platform?.includes("WSL2") && !report.paired)
        html += desc("Pair the Windows helper again to check Windows sign-in settings.");
      if (!report.rows.length)
        html += desc("Start Ollama or llama.cpp on loopback outside HCM, then check startup settings again.");
      for (const row of report.rows) {
        const event = row.host === "windows" ? "At sign-in" : row.host === "user" ? "At user manager start" :
          row.host === "system" ? (data.platform?.includes("WSL2") ? "At WSL distribution start" : "At system boot") : "Ubuntu";
        const label = row.product + " · " + row.port;
        const known = typeof row.enabled === "boolean";
        html += line(label, event) + (row.unit ? line("Service", row.unit) : "") +
          line("Startup", known ? row.enabled ? "On · Scheduled" : "Off" : "Unknown or externally managed") +
          line("Server", row.listening ? "Running · Listening" : row.running ? "Running · Check listener" : "No confirmed listener") +
          line("Assignment", (row.pending ? "Pending · " : "") + row.role) +
          line("Serving", row.active && known ? row.mode === "single" ? "Active · Single model" : "Ready on request" : "Readiness unknown");
        if (!known) {
          html += desc(row.host === "windows" ? "Check the paired window, provider program and Windows startup policy." :
            "Check the active user manager, service ownership and overrides. Use a loopback server without command-line secrets.");
          continue;
        }
        if (row.mode === "single") html += desc("This model normally loads at startup and occupies memory until the server stops.");
        const current = () => available() && report === snapshot;
        if (!current()) continue;
        const title = (row.enabled ? "Turn off startup" : "Turn on startup") + " · " + label;
        const fields = {reference: row.reference, assignments: {[row.host === "system" ? row.unit : row.server]: !row.enabled}};
        html += row.host === "user" ? userStartup(title, {action: "provider-startup", server: row.server,
          enable: !row.enabled, reference: row.reference}, current) :
          managed(title, row.host + "-startup", fields, {current, note: ""});
      }
    }
    return html + "</div>";
  }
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
    return html + button("Rescan servers", () => { snapshot = undefined; sequence++; return refresh(); }, "scan") + startup(ui);
  }
  function applied(plan) {
    if (plan.action === "provider-startup" || ["system-startup", "windows-startup"].includes(plan.operation)) {
      sequence++;
      snapshot = undefined;
    }
  }
  return { render, applied, reset() { draftRoles = {}; snapshot = undefined; sequence++; } };
}
