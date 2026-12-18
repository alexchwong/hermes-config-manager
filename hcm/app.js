(() => {
  "use strict";
  const box = document.getElementById("hcm-studio"),
    view = box.querySelector("#hc-app"),
    feedback = box.querySelector("#hc-feedback");
  const esc = (v) =>
    String(v ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  const icons = {
    box: "M3 7 12 2l9 5v10l-9 5-9-5z M3 7l9 5 9-5M12 12v10M7.5 4.5l9 5v4",
    people:
      "M14 20v-2a5 5 0 0 0-5-5H7a5 5 0 0 0-5 5v2M8 3a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7M15 3.5a3.5 3.5 0 0 1 0 6.5M21.5 20v-2a5 5 0 0 0-4.5-5",
    cpu: "M7 5h10q2 0 2 2v10q0 2-2 2H7q-2 0-2-2V7q0-2 2-2M9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3M19 9h3m-3 6h3",
    sliders: "M3 7h4m4 0h10M3 17h10m4 0h4M7 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0M13 17a2 2 0 1 0 4 0 2 2 0 1 0-4 0",
    shield: "M12 2 3.5 5v6c0 5 3 8.3 8.5 11 5.5-2.7 8.5-6 8.5-11V5zM8.5 12l2.5 2.5 5-5",
    monitor: "M4 3.5h16q2 0 2 2v10q0 2-2 2H4q-2 0-2-2v-10q0-2 2-2M12 17.5V21m-4 0h8",
    gateway:
      "M12 13v8m-3 0h6M10 10a2 2 0 1 0 4 0 2 2 0 1 0-4 0M7.5 5.5a6.36 6.36 0 0 0 0 9m9-9a6.36 6.36 0 0 1 0 9M4.8 2.7a10 10 0 0 0 0 14.6M19.2 2.7a10 10 0 0 1 0 14.6",
    wave: "M2 10v4m4-7v10m4-14v18m4-14v10m4-12v14m4-9v4",
    server:
      "M4 3h16a1 1 0 0 1 1 1v5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1M4 14h16a1 1 0 0 1 1 1v5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-5a1 1 0 0 1 1-1M6 6.5h1M6 17.5h1",
    terminal: "M4 4h16a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2M6 9l3 3-3 3m6 0h5",
    copy: "M8 10q0-2 2-2h9q2 0 2 2v9q0 2-2 2h-9q-2 0-2-2zM4 16q-1 0-1-2V5q0-2 2-2h9q2 0 2 1",
    down: "m6 9 6 6 6-6",
    right: "m9 5 7 7-7 7",
    back: "M20 12H4m7-7-7 7 7 7",
    plus: "M12 4v16M4 12h16",
    up: "M12 20V4m-6 6 6-6 6 6",
    download: "M12 2v13m-5-5 5 5 5-5M4 15v4q0 2 2 2h12q2 0 2-2v-4",
    update: "M12 15V3m-5 5 5-5 5 5M4 16v3q0 2 2 2h12q2 0 2-2v-3",
    scan: "M21 4v6h-6M3 20v-6h6M4 9a8.5 8.5 0 0 1 14-3l3 4M3 14l3 4a8.5 8.5 0 0 0 14-3",
    check: "M4 12l5 5L20 6",
    x: "M6 6l12 12M18 6 6 18",
    remove: "M3 6h18m-12 0V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7",
    folder: "M2 7V5a2 2 0 0 1 2-2h5l3 3h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2z",
    clock: "M12 2a10 10 0 1 0 .01 0M12 6v6l4 2",
    play: "M6 3l14 9-14 9z",
    stop: "M5 5h14v14H5z",
    edit: "M3 21l5-1L21 7l-4-4L4 16zM14 6l4 4",
    key: "M14 14a6 6 0 1 0-4-4l-8 8v4h4v-3h3zM16 7h.1",
    cloud: "M7 18h12a4 4 0 0 0 0-8 7 7 0 0 0-13.5-1A4.6 4.6 0 0 0 7 18z",
    archive: "M4 8h16v13H4zM2 3h20v5H2zm7 10h6",
    link: "M10 14l4-4M9 7l3-3a5.6 5.6 0 1 1 8 8l-3 3M15 17l-3 3a5.6 5.6 0 1 1-8-8l3-3",
    wrench: "M21 5l-5 5-3-3 5-5a6 6 0 0 0-8 7L3 16a3.5 3.5 0 0 0 5 5l7-7a6 6 0 0 0 6-9",
    layers: "M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5",
    bolt: "M13 2 4 14h7l-1 8 10-13h-8z",
    lock: "M6 10h12q2 0 2 2v7q0 2-2 2H6q-2 0-2-2v-7q0-2 2-2M8 10V7a4 4 0 0 1 8 0v3m-4 4v3",
  };
  const logo = `<svg class="hc-logo" viewBox="0 0 32 32" fill="currentColor" aria-hidden="true"><path d="M1 5h13l-2.5 6H6zM5 13h15l-2.5 6H9zM11 21h6l-3 7H8z"/><path d="M22 5h9l-9.5 22H15z" opacity=".82"/></svg>`;
  const docker = `<svg viewBox="0 0 24 24" width="22" height="22" fill="currentColor" aria-hidden="true"><path d="M1 12.8h16c1.8 0 2.7-1.5 2.7-1.5s-1.4-1.9-.4-4c1.5.7 2.1 2.3 2.1 2.3s1.6-.5 2.6.5c-.5 1.6-2.5 2.1-3.3 2.2C19.1 18.7 14.9 21 9 21c-5.2 0-8-3.5-8-8.2M2 9h3v3H2zm3.7 0h3v3h-3zm3.7 0h3v3h-3zm3.7 0h3v3h-3zM5.7 5.5h3v2.8h-3zm3.7 0h3v2.8h-3zm0-3.5h3v2.8h-3z"/></svg>`;
  const icon = (i) =>
    i === "hermes"
      ? logo
      : i === "docker"
        ? docker
        : i
          ? `<svg class="hc-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="${icons[i] || icons.box}"/></svg>`
          : "";
  const art = `<svg class="hc-art" viewBox="0 0 300 100" preserveAspectRatio="none" fill="none" aria-hidden="true">${Array.from({ length: 32 }, (_, i) => `<path d="M-15 ${66 + i * 0.9} C94 ${-33 + i * 0.7} 99 ${140 - i * 2.5} 202 ${44 - i * 1.2} S309 ${76 - i * 2} 365 ${52 - i * 1.5}" stroke="currentColor" stroke-width=".85" opacity="${0.26 - i * 0.0076}"/>`).join("")}</svg>`;
  const tabs = ["Components", "Agents", "Inference", "Checks"],
    tabIcons = ["box", "people", "cpu", "shield"];
  const groupNames = [["Core", "Support"], ["Profiles", "Kanban", "Privacy"], [], ["Health", "Recovery", "Activity"]];
  const statusTone = (s) =>
    [
      "Installed",
      "Local",
      "Running",
      "Ready",
      "Passed",
      "Verified",
      "Active",
      "On",
      "Connected",
      "Selected",
      "Locked",
      "Listening",
      "Enabled",
    ].includes(s)
      ? "good"
      : s === "Cloud"
        ? "purple"
        : ["Unknown", "Review", "Unset", "Pending", "Unchecked", "Needs review", "Stopped", "Check"].includes(s)
          ? "warn"
          : "dim";
  const status = (s, t) =>
    `<span class="hc-stat ${s === "Update" ? "hc-new" : ""} tone-${t || statusTone(s)}">${s === "Update" ? icon("up") : ""}${esc(s)}</span>`;
  const symbol = (i, t = "accent", initial = "", big = false) =>
    `<span class="hc-symbol ${big ? "hc-big" : ""} tone-${t}">${initial ? esc(initial) : icon(i)}</span>`;
  const act = (fn) => jobs.push(fn) - 1;
  const btn = (text, fn, i = "", cls = "hc-btn", attrs = "") =>
    `<button type="button" class="${cls}" data-job="${act(fn)}" ${attrs}>${icon(i)}${esc(text)}</button>`;
  const primary = (label, fn, i = "") => btn(label, fn, i, "hc-btn hc-primary");
  const actions = (...c) => `<div class="hc-actions">${c.join("")}</div>`;
  const split = (a, b, cls = "") => `<div class="hc-split ${cls}">${a}${b}</div>`;
  const section = (content) => `<div class="hc-section">${content}</div>`;
  const desc = (msg) => `<p class="hc-desc">${esc(msg)}</p>`;
  const small = (msg) => `<span class="hc-small">${esc(msg)}</span>`;
  const msg = (text, cls = "info") => `<div class="hc-${cls}">${esc(text)}</div>`;
  const kv = (k, v) => `<div class="hc-kv"><dt>${esc(k)}</dt><dd>${v}</dd></div>`;
  const info = (...pairs) => `<dl>${pairs.map(([k, v]) => kv(k, v)).join("")}</dl>`;
  const nameValue = (name, sub) =>
    `<span class="hc-grow"><span class="hc-name">${esc(name)}</span>${sub ? `<span class="hc-sub">${esc(sub)}</span>` : ""}</span>`;
  const labelPath = (k, v) =>
    `<div class="hc-pathlabel">${esc(k)}</div><div class="hc-path"><samp>${esc(v)}</samp>${btn("", (el) => copy(el, v), "copy", "", 'aria-label="Copy ' + esc(k) + '"')}</div>`;
  const stack = (...items) => `<div class="hc-block hc-space">${items.join("")}</div>`;
  const title = (i, t, name, sub = "", initial = "") =>
    `${art}${symbol(i, t, initial, true)}<h2 class="hc-title">${esc(name)}</h2>${sub ? desc(sub) : ""}`;
  const textblock = (s) => `<pre class="hc-text">${esc(s)}</pre>`;
  const item = (id, label, sub, i, t, s, initial = "", fn) =>
    `<button type="button" data-job="${act(fn || (() => choose(id)))}" aria-pressed="${focus === id}">${symbol(i, t, initial)}${nameValue(label, sub)}${s ? status(s) : ""}${icon("right")}</button>`;
  const option = (name, fn, i, sub = "", blocked = false, red = false) =>
    `<button type="button" data-job="${act(fn)}" ${blocked ? "disabled" : ""} class="${red ? "hc-danger" : ""}">${icon(i)}${nameValue(name, sub)}${!blocked ? icon("right") : ""}</button>`;
  const options = (...rows) => `<div class="hc-choice">${rows.join("")}</div>`;
  const field = (label, id, value, attrs = "") =>
    `<label class="hc-field">${esc(label)}<input name="${id}" autocomplete="off" value="${esc(value)}" ${attrs}></label>`;
  const select = (label, id, values, value, attrs = "") =>
    `<label class="hc-field">${esc(label)}<select name="${id}" ${attrs}>${values.map((v) => `<option ${v === value ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></label>`;
  const check = (label, id, on, tail = "") =>
    `<label class="hc-check"><input type="checkbox" name="${esc(id)}" ${on ? "checked" : ""}><span>${esc(label)}</span>${tail}</label>`;
  const val = (id) => view.querySelector('[name="' + id + '"]')?.value.trim() || "";
  const checked = (id) => !!view.querySelector('[name="' + id + '"]')?.checked;

  function toast(s) {
    feedback.textContent = s;
    clearTimeout(toastId);
    toastId = setTimeout(() => (feedback.textContent = ""), 2600);
  }
  async function copy(el, v) {
    try {
      await navigator.clipboard.writeText(v);
      toast("Copied");
    } catch {
      const range = document.createRange();
      range.selectNodeContents(el.previousElementSibling);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      try {
        if (document.execCommand("copy")) {
          toast("Copied");
          return;
        }
      } catch {}
      toast("Selected · Use Copy on your device");
    }
  }
  function back(label, fn = () => show("")) {
    return btn(label, fn, "back", "hc-back");
  }
  function formHead(name, help = "") {
    return back("Back") + `<h2>${esc(name)}</h2>` + desc(help);
  }
  function formEnd(label, fn) {
    return actions(
      primary(label, fn),
      btn("Cancel", () => show("")),
    );
  }
  const list = (html) => `<div class="hc-card hc-list">${html}</div>`;
  const footer = (html) => `<div class="hc-listfoot">${html}</div>`;

  let data,
    jobs = [],
    toastId,
    tab = 0,
    group = 0,
    focus = "",
    opened = false,
    mode = "",
    review = null,
    busy = false;
  let detailCache = {},
    result = null,
    instance = 0;
  const tabKey = "hcm-session";
  let token = location.hash.slice(1);
  try {
    if (token) sessionStorage.setItem(tabKey, token);
    else token = sessionStorage.getItem(tabKey) || "";
  } catch {
    /* Private browser storage may be unavailable. */
  }
  history.replaceState(null, "", location.pathname);

  async function api(path, body) {
    const headers = { "X-HCM-Token": token };
    const request = { headers };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      request.method = "POST";
      request.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch("/api/" + path, request);
    } catch {
      throw Error(
        "HCM is unreachable. Check the terminal and reopen the launch URL. Check Activity before retrying a change.",
      );
    }
    if (response.status === 403)
      throw Error("Session disconnected. Open the private launch URL from the running HCM terminal.");
    const payload = await response.json();
    if (!response.ok) throw Error(payload.error || "Request refused.");
    return payload;
  }

  const grid = (...rows) => `<div class="hc-grid">${rows.join("")}</div>`;
  const fold = (name, content) => `<details><summary>${esc(name)}</summary>${content}</details>`;
  const area = (label, id) =>
    `<label class="hc-field">${esc(label)}<textarea name="${id}" maxlength="1024" rows="3"></textarea></label>`;
  const link = (text, url) => `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(text)} ↗</a>`;
  const helper = () => '<a href="/hermes-config-manager-windows.ps1" download>Download Windows helper</a>';
  const paths = (values, label = "Location") =>
    values.map((p, i) => labelPath(values.length > 1 ? label + " " + (i + 1) : label, p)).join("");
  const selected = (entries, prefix) => entries.filter((e, i) => checked(prefix + i));
  const tone = (a) => (a.locality === "Local" ? "accent" : a.locality === "Cloud" ? "purple" : "warn");
  const go =
    (t, g = 0, id = "") =>
    () =>
      move(t, g, id);
  const heading = (name, text) => "<h2>" + esc(name) + "</h2>" + desc(text);
  const reviewBtn = (label, path, body, i = "") =>
    primary(label, () => preview(label, path, typeof body === "function" ? body() : body), i);
  const run = (label, path, body = {}, i = "right", sub = "", danger = false) =>
    option(label, () => preview(label, path, typeof body === "function" ? body() : body), i, sub, false, danger);
  const maintenance = (label, action, opts = {}, i = "wrench", sub = "", danger = false) =>
    run(label, "maintenance", () => ({ action, ...(typeof opts === "function" ? opts() : opts) }), i, sub, danger);
  const manage = () => btn("Manage", () => show("manage"), "down");
  const modelSource = () => (data.wsl ? "wsl" : "native");
  const runtime = (p) =>
    ({
      active: "Running",
      inactive: "Stopped",
      failed: "Failed",
      activating: "Starting",
      deactivating: "Stopping",
    })[p.runtime] || "Unknown";
  const defaultGateway = "hermes-gateway.service";

  function setBusy(message) {
    busy = !!message;
    const area = view.querySelector(".hc-progress");
    if (area) area.textContent = message;
    view.setAttribute("aria-busy", String(busy));
    for (const el of view.querySelectorAll("button,input,select,textarea")) {
      if (busy && !el.disabled) {
        el.dataset.locked = "";
        el.disabled = true;
      } else if (!busy && el.hasAttribute("data-locked")) {
        el.disabled = false;
        delete el.dataset.locked;
      }
    }
  }
  async function task(fn, message = "Checking prerequisites…") {
    if (busy) return;
    const error = view.querySelector(".hc-error");
    if (error) error.textContent = "";
    setBusy(message);
    try {
      await fn();
    } catch (e) {
      const target = view.querySelector(".hc-error");
      if (target && target.parentElement.getClientRects().length) {
        target.textContent = e.message;
        target.scrollIntoView({ block: "nearest" });
      } else {
        result = { status: "failed", message: e.message };
        render();
      }
    } finally {
      setBusy("");
    }
  }

  async function readInventory() {
    const [overview, inventory] = await Promise.all([api("overview"), api("inventory")]);
    data = {
      ...overview,
      ...inventory,
      wsl: overview.platform.includes("WSL2"),
    };
    detailCache = {};
  }
  function sectionRoute() {
    return tab === 1
      ? ["", "agents/dispatch", "agents/privacy"][group]
      : tab === 2
        ? "models"
        : tab === 3
          ? ["", "maintenance", "report"][group]
          : "";
  }
  async function loadSection() {
    const route = sectionRoute();
    if (route && !detailCache[route]) {
      try {
        detailCache[route] = await api(route);
      } catch (e) {
        detailCache[route] = { error: e.message };
      }
    }
  }
  async function scan() {
    await readInventory();
    await loadSection();
    review = null;
    mode = "";
    instance = 0;
    result = { status: "verified", message: "Local inventory refreshed." };
    render();
  }
  async function move(t, g = 0, id = "") {
    tab = t;
    group = g;
    focus = id;
    opened = !!id;
    review = null;
    mode = "";
    result = null;
    instance = 0;
    await loadSection();
    render();
  }
  function choose(id, open = true) {
    focus = id;
    opened = open;
    mode = "";
    result = null;
    review = null;
    instance = 0;
    render();
  }
  function show(next = "") {
    mode = next;
    opened = true;
    result = null;
    review = null;
    render();
  }
  function confirmText(route, plan) {
    if (["agents/delete", "agents/sandbox-prepare", "agent-sandbox"].includes(route)) return plan.name;
    if (route === "docker-remove") return plan.package;
    if (route === "ssh-remove" && plan.package) return "openssh-server";
    if (route === "maintenance" && plan.action === "backups") return "REMOVE BACKUPS";
    return "";
  }
  async function preview(label, route, body = {}) {
    const draft = Array.from(view.querySelectorAll(".hc-detail [name]"), (el) => [el.name, el.value, el.checked]);
    const plan = await api(route + "/plan", body);
    result = null;
    opened = true;
    review = {
      label,
      route,
      plan,
      draft,
      confirmation: confirmText(route, plan),
    };
    render();
  }
  function cancelReview() {
    const draft = review.draft;
    review = null;
    render();
    for (const [name, value, on] of draft) {
      const el = view.querySelector(`.hc-detail [name="${name}"]`);
      if (el) {
        el.value = value;
        el.checked = on;
      }
    }
    if (view.querySelector('[name="contextRange"]')) syncContext();
    syncGpu();
    syncGenerationSliders();
  }
  const shellArg = (word) =>
    /^[a-z0-9./:=_+@-]+$/i.test(word) ? word : "'" + String(word).replaceAll("'", "'\\''") + "'";
  function commands(arr) {
    if (!arr?.length) return "";
    return (Array.isArray(arr[0]) ? arr : [arr]).map((row) => row.map(shellArg).join(" ")).join("\n");
  }
  function planDetails(plan) {
    const lines = [];
    for (const k of ["effect", "exposure", "warning", "warnings", "changes"]) {
      const v = plan[k];
      if (v?.length) lines.push(k === "effect" || k === "exposure" ? desc(v) : msg([v].flat().join(" "), "note"));
    }
    if (Array.isArray(plan.settings)) lines.push(textblock(plan.settings.join("\n")));
    const targets = [
      ...new Set(
        [
          plan.path,
          plan.target,
          plan.workspace,
          plan.folder,
          plan.profile,
          plan.backup,
          plan.workspacePath,
          plan.sandbox,
          plan.source,
          ...(plan.paths || []),
          ...(Array.isArray(plan.files) ? plan.files : Object.keys(plan.files || {})),
        ].filter((v) => typeof v === "string"),
      ),
    ];
    if (targets.length) lines.push(textblock(targets.join("\n")));
    for (const k of [
      "configuration",
      "transaction",
      "name",
      "mode",
      "role",
      "rules",
      "model",
      "terminal",
      "input",
      "output",
      "entry",
      "names",
      "keys",
      "defaultKeysPresent",
      "ids",
      "images",
      "fingerprint",
      "port",
      "unit",
      "sourceUnit",
      "userUnit",
      "package",
      "url",
      "sha256",
      "sha512",
      "installedVersion",
      "targetVersion",
      "stableReleaseSeen",
      "disabled",
      "containers",
      "units",
    ]) {
      const v = plan[k];
      if (v != null && v !== "" && (!Array.isArray(v) || v.length || k === "names"))
        lines.push(info([k, esc(typeof v === "object" ? JSON.stringify(v, null, 2) : v)]));
    }
    if (plan.actions?.length && !Array.isArray(plan.actions[0])) lines.push(textblock(plan.actions.join("\n")));
    for (const [label, key] of [
      ["Policy checks", "diagnostics"],
      ["Commands", "argv"],
      ["User commands", "userActions"],
      ["Model commands", "lms"],
      ["Gateway", "gateway"],
      ["Gateway actions", "gatewayActions"],
      ["Recovery", "recovery"],
      ["Cleanup", "cleanup"],
      ["Rollback", "rollback"],
      ["User rollback", "userRollback"],
    ]) {
      const args = plan[key] || (key === "argv" && Array.isArray(plan.actions?.[0]) ? plan.actions : null);
      if (Array.isArray(args) && args.length) lines.push(grid(small(label), textblock(commands(args))));
    }
    for (const child of ["tooling", "installer", "repair"])
      if (typeof plan[child] === "object" && plan[child]) lines.push(planDetails(plan[child]));
    if (plan.userUnitContent) lines.push(fold("Replacement service definition", textblock(plan.userUnitContent)));
    if (plan.windowsCommand) lines.push(grid(helper(), labelPath("Run in Windows PowerShell", plan.windowsCommand)));
    return lines.join("");
  }
  function previewPanel() {
    const { label, plan, confirmation } = review;
    const guidance = plan.windowsCommand
      ? "The Windows command runs separately in PowerShell."
      : plan.diagnostics
        ? "Enter your password only in the separate terminal window."
        : "Only the reviewed operation will run.";
    return (
      back("Back", cancelReview) +
      heading(label, "Review changes") +
      `<div class="hc-review">${planDetails(plan)}${msg(guidance, plan.diagnostics ? "note" : "info")}${confirmation ? field("Type " + confirmation + " to confirm", "confirmation", "") : ""}</div>` +
      actions(
        btn("Confirm", apply, "check", "hc-btn hc-primary", confirmation ? "disabled" : ""),
        btn("Cancel", cancelReview),
      )
    );
  }
  async function apply() {
    const { route, plan, confirmation } = review;
    const typed = val("confirmation");
    if (confirmation && typed !== confirmation) throw Error("Enter the exact confirmation text.");
    const command = plan.windowsCommand;
    review = null;
    const progress = () => view.querySelector(".hc-progress");
    let response;
    try {
      progress().textContent = plan.diagnostics
        ? "Waiting for the terminal. Enter your password there."
        : "Applying changes…";
      response = await api(route + "/apply", {
        code: plan.code,
        id: plan.id,
        confirmation: typed,
      });
      while (response.status === "pending") {
        await new Promise((resolve) => setTimeout(resolve, 750));
        response = await api((route.startsWith("agents/") ? "agents" : route) + "/result");
        if (response.status === "pending")
          progress().textContent =
            (plan.diagnostics ? "Check the terminal window. " : "") + (response.message || "Working…");
      }
    } catch (e) {
      result = { status: "failed", message: e.message };
      render();
      return;
    }
    const message =
      response.message ||
      (response.host
        ? `Connect as ${response.user} at ${response.host} on port ${response.port}.`
        : "Workspace saved at " + response.path + ".");
    result = {
      status: response.status,
      message,
      command: response.status === "verified" ? command : null,
    };
    if (typeof response.remainingCount === "number")
      result.message += ` ${response.completedCount} completed, ${response.remainingCount} remaining.`;
    mode = "";
    instance = 0;
    if (route === "agents/create" && response.status !== "failed") focus = plan.name;
    if (route === "agents/delete" && response.status === "verified") focus = "";
    if (route === "agents/sandbox-prepare" && response.status === "verified") mode = "sandbox";
    progress().textContent = "Refreshing local inventory…";
    try {
      await readInventory();
      await loadSection();
    } catch (e) {
      result.message += " Inventory refresh failed. " + e.message;
    }
    render();
  }

  const catalog = {
    hermes: ["Hermes Agent", "hermes", "accent", "Runtime & command line"],
    gateway: ["Hermes Gateway", "gateway", "blue", "Optional messaging service"],
    desktop: ["Hermes Desktop", "monitor", "purple", "Optional Linux graphical interface"],
    windesktop: ["Hermes Desktop", "monitor", "purple", "Optional Windows graphical interface"],
    studio: ["LM Studio", "wave", "purple", "Desktop inference"],
    llm: ["llmster", "server", "accent", "Headless inference"],
    winllm: ["llmster", "server", "blue", "Windows inference"],
    docker: ["Docker Engine", "docker", "blue", "Linux containers"],
    image: ["Hermes sandbox", "box", "accent", "Docker image"],
    libatomic: ["libatomic1", "layers", "blue", "Runtime library"],
    compiler: ["build-essential", "terminal", "purple", "Compiler toolchain"],
    setup: ["Agent setup", "terminal", "accent", "hermes-agent-setup"],
    skill: ["Spawn agent", "bolt", "purple", "Default profile skill"],
    units: ["Model services", "clock", "blue", "Service & watchdog"],
    group: ["Docker group", "people", "blue", "Linux account access"],
    linger: ["User linger", "clock", "purple", "Services after sign-out"],
    legacy: ["System services", "server", "warn", "Legacy gateways & model service"],
    xterm: ["xterm", "terminal", "dim", "Password prompt"],
    ssh: ["OpenSSH Server", "lock", "accent", "Windows to WSL"],
    wsl: ["WSL settings", "shield", "blue", "Hardening & restore"],
    connection: ["Desktop connection", "lock", "accent", "Loopback SSH server"],
    keys: ["Desktop keys", "key", "purple", "Windows public key"],
    helper: ["Windows helper", "monitor", "blue", "Startup shortcut"],
  };
  const core = [
    ["Hermes", "Agent, Gateway & Desktop", "hermes", "accent", ["hermes", "gateway", "windesktop", "desktop"]],
    ["LM Studio & llmster", "Local inference", "wave", "purple", ["studio", "llm", "winllm", "units"]],
    ["Docker & sandbox", "Agent isolation", "docker", "blue", ["docker", "image", "group"]],
  ];
  const isWindows = (id) => data.wsl && ["studio", "windesktop", "winllm", "helper"].includes(id);
  const enginePlan = ["service", { kind: "engine" }];
  function partLabel(id) {
    const names = {
      hermes: "Agent",
      gateway: "Gateway",
      desktop: data.wsl ? "Linux Desktop" : "Desktop",
      windesktop: "Windows Desktop",
      studio: data.wsl ? "LM Studio (Windows)" : "LM Studio",
      llm: data.wsl ? "llmster (WSL)" : "llmster",
      winllm: "llmster (Windows)",
    };
    return names[id] || catalog[id][0];
  }
  function components() {
    if (group === 0) {
      const groups = core.map(([name, sub, icon, tone, ids]) => [
        name,
        sub,
        icon,
        tone,
        ids.filter(
          (id) => id === "group" || (data.parts[id] && (id !== "desktop" || !data.wsl || data.parts[id].paths.length)),
        ),
      ]);
      const selected = groups.find((entry) => entry[4].includes(focus)) || groups[0];
      const parts = selected[4];
      if (!parts.includes(focus)) focus = parts[0];
      const rows = groups.map(([name, sub, icon, tone, ids]) =>
        item(ids.includes(focus) ? focus : ids[0], name, sub, icon, tone, "", "", () => choose(ids[0])),
      );
      const selectors = parts.map((id) =>
        btn(
          partLabel(id),
          () => {
            choose(id);
            view.querySelector('.hc-parts [aria-pressed="true"]')?.focus({ preventScroll: true });
          },
          "",
          "",
          `aria-pressed="${id === focus}"`,
        ),
      );
      return [
        list(rows.join("")),
        (mode
          ? ""
          : `<div class="hc-segment hc-mininav hc-parts" role="group" aria-label="${esc(selected[0])} components">${selectors.join("")}</div>`) +
          componentDetail(focus),
      ];
    }
    const ids = [
      "libatomic",
      "compiler",
      "setup",
      "skill",
      "xterm",
      "linger",
      "legacy",
      ...(data.wsl ? ["wsl", "connection", "keys", "helper", "ssh"] : []),
    ];
    if (!ids.includes(focus)) focus = ids[0];
    return [
      list(
        ids
          .map((id) => {
            const [name, i, t, sub] = catalog[id];
            return item(id, name, sub, i, t, data.parts[id]?.status);
          })
          .join(""),
      ),
      componentDetail(focus),
    ];
  }
  function installEligibility(id) {
    const presence = data.parts[id].status;
    if (presence === "Unknown") return "rescan";
    if (!["Not detected", "Not installed"].includes(presence)) return "none";
    // This installer writes both assets; don't offer it as a single-component replacement.
    if (["setup", "skill"].includes(id)) {
      const pair = [data.parts.setup.status, data.parts.skill.status];
      if (pair.includes("Unknown")) return "rescan";
      if (pair.includes("Installed")) return "none";
    }
    if (id === "units" || (id === "desktop" && data.wsl)) return "none";
    return "install";
  }
  function install(id) {
    if (installEligibility(id) !== "install") return;
    const path = {
      hermes: ["hermes", {}],
      gateway: ["service", { kind: "gateway-install" }],
      desktop: ["service", { kind: "desktop" }],
      llm: ["models", { action: "install", source: modelSource() }],
      winllm: ["models", { action: "install", source: "windows-llmster" }],
      docker: ["docker", {}],
      image: enginePlan,
      libatomic: ["prerequisite", { kind: id }],
      compiler: ["prerequisite", { kind: id }],
      setup: ["agents/tooling", {}],
      skill: ["agents/tooling", {}],
    }[id];
    if (path) return preview("Install " + catalog[id][0], ...path);
    if (id === "ssh") return move(0, 1, "connection");
    show("Install");
  }
  function packageRows(p) {
    if (!p.updateState || p.status !== "Installed") return [];
    const messages = {
      newer: "Newer version in local lists · comparison only",
      equal: "No newer version in local lists",
      older: "Local candidate is older · no downgrade offered",
      unknown: "Unavailable",
      not_checked: "Not checked",
    };
    return [
      ["Local APT candidate", esc(p.candidateVersion || "Unavailable")],
      ["Version comparison", esc(messages[p.updateState] || "Unknown")],
    ];
  }
  function processLabel(part) {
    return part.runtime === "running"
      ? "Running — " + (part.runningVersion || "version unknown")
      : part.runtime === "stopped" ? "Stopped" : "Unknown";
  }
  function inferenceObservations() {
    const { scopes } = data.parts.units;
    if (!scopes) return "";
    const { studio, llm } = data.parts;
    let details = section(info(["LM Studio process", esc(processLabel(studio))], ["llmster process", esc(processLabel(llm))]));
    if (studio.runtime === "running" && llm.runtime === "running")
      details += msg("Both LM Studio and llmster were detected running.", "note");
    for (const [scope, heading] of [["system", "System units"], ["user", "HCM user units"]]) {
      const { managerReachable, units } = scopes[scope];
      details += section(info([heading, esc(managerReachable ? "Manager reachable" : "Manager unreachable")],
        ...units.map((unit) => [unit.name, esc(unit.load === "not-found" ? "Missing" :
          [unit.state, unit.subState, unit.load, unit.startup].filter(Boolean).join(" · ") || "Unknown")])) +
        units.map((unit) => unit.path ? labelPath(unit.name, unit.path) : "").join(""));
      if (units[1].state === "active" && (units[0].load === "not-found" || ["inactive", "failed"].includes(units[0].state)))
        details += msg(heading + ": watchdog is active without an active service.", "note");
    }
    return details;
  }
  function releaseAction(id) {
    if (data.wsl || !["studio", "llm", "hermes"].includes(id)) return "";
    const part = data.parts[id], release = part.release;
    if (part.status !== "Installed" || release?.status !== "Newer version available" || !release.latest || release.upgradeReason) return "";
    const targetVersion = release.latest;
    if (id === "hermes")
      return reviewBtn("Upgrade Hermes Agent", "hermes-upgrade", { targetVersion }, "update");
    if (id === "studio")
      return reviewBtn("Upgrade to " + targetVersion, "studio-upgrade", { targetVersion }, "update");
    return reviewBtn("Upgrade to " + targetVersion, "models", { action: "update", source: "native", targetVersion }, "update");
  }

  function releaseGuide(id) {
    if (data.wsl || data.parts[id].release?.status !== "Newer version available") return "";
    const guides = {
      hermes: ["Official Hermes upgrade instructions", "https://hermesagent.com/docs/getting-started/updating"],
      studio: ["Official LM Studio download", "https://lmstudio.ai/download"],
      llm: ["Official llmster upgrade instructions", "https://lmstudio.ai/docs/cli/daemon/daemon-update"],
    };
    return Object.hasOwn(guides, id) ? `<p>${link(...guides[id])}</p>` : "";
  }

  function componentDetail(id) {
    if (["group", "linger", "legacy", "wsl", "connection", "keys", "helper"].includes(id)) return systemDetail(id);
    const p = data.parts[id],
      [name, i, t, sub] = catalog[id],
      installed = p.status === "Installed";
    if (mode === "manage") return lifecycle(id);
    if (mode === "remove") return retirement(id);
    if (mode) return guidance(id, mode);
    let showManage = true;
    const eligibility = installEligibility(id);
    let main = eligibility === "install" ? primary("Install", () => install(id), "download") : "";
    if (eligibility === "rescan") main = isWindows(id)
      ? primary("Check Windows", go(0, 1, "helper"), "scan") : primary("Rescan", scan, "scan");
    else if (id === "gateway" && data.assets.userGateways.includes(defaultGateway)) {
      const stop = p.runtime === "active" || p.startup === "enabled";
      main = reviewBtn(
        stop ? "Stop and disable" : "Start and enable",
        "service",
        { kind: stop ? "gateway-stop" : "gateway-start" },
        stop ? "stop" : "play",
      );
    } else if (id === "gateway" && data.assets.gateways.length)
      main = primary("Review system service", go(0, 1, "legacy"), "wrench");
    else if (id === "gateway" && eligibility === "install") main = primary("Set up gateway service", () => install(id), "gateway");
    else if (id === "image" && installed)
      main = reviewBtn("Refresh images", "maintenance", { action: "image" }, "update");
    else if (id === "image" && eligibility === "install")
      main = primary("Verify & pull image", () => install(id), "shield");
    else if (id === "desktop")
      main = data.wsl
        ? primary("Use Windows Desktop", go(0, 0, "windesktop"), "monitor")
        : installed ? reviewBtn("Launch Desktop", "service", { kind: "desktop" }, "play")
          : primary("Build and launch", () => install(id), "play");
    else if (id === "windesktop" && eligibility === "install") main = primary("Windows setup", () => install(id), "monitor");
    else if (id === "docker" && installed)
      main = primary("View sandbox image", go(0, 0, "image"), "box");
    else if (id === "units") {
      const stop = p.runtime === "active" || p.timer === "active";
      main =
        data.source === modelSource()
          ? reviewBtn(
              stop ? "Stop service" : "Start service",
              "models",
              { action: stop ? "stop" : "start" },
              stop ? "stop" : "play",
            )
          : primary("View source", go(2, 0, modelSource()), "cpu");
    } else if (["llm", "winllm", "studio"].includes(id) && (installed || p.sharedOnly))
      main =
        id === "studio" && !data.wsl
          ? link("Vendor documentation", "https://lmstudio.ai/docs")
          : primary(
              "Model source",
              go(2, 0, id === "studio" ? "windows-lmstudio" : id === "winllm" ? "windows-llmster" : modelSource()),
              "cpu",
            );
    else if (installed) {
      main = primary("Manage", () => show("manage"), "down");
      showManage = false;
    }
    const rows = [
      ["Installation", status(p.status)],
      ["Host", esc(isWindows(id) ? "Windows" : data.wsl ? "Ubuntu on WSL2" : "Ubuntu")],
    ];
    if (id === "gateway" || (id === "units" && !p.scopes)) rows.push(["Service", status(runtime(p))]);
    if (id === "gateway") {
      rows.push(["Start on sign-in", esc(p.startup || "Unknown")], ["User linger", esc(data.linger || "Unknown")]);
    }
    if (id === "units" && !p.scopes) {
      rows.push(["Watchdog timer", esc(p.timer || "Unknown")]);
    }
    if (["studio", "llm", "winllm", "units"].includes(id)) {
      const names = {
        native: "llmster (Ubuntu)",
        wsl: "llmster (WSL Ubuntu)",
        "windows-lmstudio": "LM Studio (Windows)",
        "windows-llmster": "llmster (Windows)",
        cloud: "Cloud only",
      };
      rows.push(["Configured source", esc(Object.hasOwn(names, data.source) ? names[data.source] : "Unknown")]);
    }
    if (p.version) rows.push(["Version", esc(p.version)]);
    rows.push(...packageRows(p));
    const canCheck = installed && !data.wsl && ["studio", "llm", "hermes"].includes(id);
    if (canCheck) {
      const version = id === "hermes" ? p.version : p.newestInstalledVersion;
      if (id !== "hermes" || !version)
        rows.push([id === "hermes" ? "Version" : "Newest installed version", esc(version || "Unknown")]);
      if (p.release) rows.push(["Latest stable", esc(p.release.latest || "Unavailable")]);
      rows.push(["Update availability", esc(p.release?.status || "Not checked")]);
      main += releaseAction(id) + btn(p.release ? "Check again" : "Check for updates", async () => {
        p.release = await api("versions/check", { app: id, installed: version });
        render();
      }, "scan");
    }
    if (!data.wsl && ["desktop", "gateway"].includes(id)) {
      const agent = data.parts.hermes;
      const release = agent.release;
      const inherited = agent.status !== "Installed" ? "Hermes Agent installation not verified" :
        release?.status === "Newer version available" ? "Update available through Hermes Agent" :
        release?.status === "Up to date" ? "Hermes Agent source is up to date" : release?.status || "Managed through Hermes Agent";
      rows.push(["Hermes Agent version", esc(agent.version || "Unknown")]);
      if (release?.latest) rows.push(["Latest stable (Agent)", esc(release.latest)]);
      rows.push(["Source update status", esc(inherited)]);
      main += btn("Hermes Agent details", go(0, 0, "hermes"), "hermes");
    }
    if (id === "docker") {
      if (!p.version) rows.push(["Engine version", "Unknown"]);
      rows.push(["Engine connection", p.version ? "Available" : "Unavailable"],
        ["Server API", esc(p.engineApi || "Unknown")],
        ["HCM compatibility (API 1.44+)", esc(p.compatibility || "Cannot verify")]);
      if (data.assets.docker.length) rows.push(["Packages", esc(data.assets.docker.join(", "))]);
    }
    let note = "";
    if (p.sharedOnly)
      note = msg("Only the shared lms command was found. It cannot identify the installed runtime.", "note");
    else if (eligibility === "rescan" && !isWindows(id))
      note = msg("Installation presence could not be confirmed. Rescan before installing.", "note");
    if (isWindows(id)) note = msg(data.windows, "info");
    if (id === "hermes")
      note += msg(
        "Install Hermes Agent for the runtime and CLI. It includes Gateway and Linux Desktop code. Set up the optional messaging service or build the graphical app when you need them.",
      );
    if (p.release?.upgradeReason) note += msg(p.release.upgradeReason, "note");
    else if (id === "hermes" && p.release?.status === "Newer version available")
      note += msg("The official updater uses your configured channel. The stable version shown is for comparison.");
    if (id === "llm" && p.installations?.length > 1)
      note += msg("Multiple llmster runtimes were detected. HCM does not assume it owns those copies or remove them automatically.", "note");
    if (id === "studio" && p.installations?.some((copy) => copy.trashEligible) && p.runtime !== "stopped")
      note += msg("Close LM Studio and rescan to move individual AppImages to Trash. HCM must be able to verify it is stopped.", "note");
    if (id === "gateway")
      note +=
        msg(
          "Hermes Agent installs without the gateway service. Start and enable verifies the gateway listeners before enabling startup.",
        ) +
        actions(
          btn("User linger", go(0, 1, "linger"), "clock", "hc-link"),
          btn("Other services", go(0, 1, "legacy"), "server", "hc-link"),
          data.wsl ? btn("Hermes Agent details", go(0, 0, "hermes"), "hermes", "hc-link") : "",
        );
    if (id === "units") note += btn("User linger", go(0, 1, "linger"), "clock", "hc-link");
    if (id === "studio" || id === "llm" || id === "winllm")
      note += msg(
        "Choose one server for local inference. Cloud providers need neither." +
          (!data.wsl ? " Use LM Studio to tune models loaded there. HCM manages local inference through llmster." : ""),
      );
    if (id === "docker" || id === "image") {
      note +=
        msg("Docker and the Hermes sandbox enforce which workspace folders agents can read and write.") +
        actions(btn("Agent workspace", go(1, 0, "@workspace"), "folder", "hc-link"));
    }
    if (id === "image")
      note += msg("Image refresh is separate from upgrading Docker Engine. Detection requires access to the local engine.");
    if (id === "skill" || id === "setup")
      note += msg("HCM installs both tools together when neither is detected. They can be removed separately.");
    if (id === "desktop") note += msg("Locations below identify the desktop build. Updating Hermes Agent source does not verify that this build has been refreshed.");
    if (p.versionSource === "APT local package lists") note += msg("Local package lists may be stale. Rescan does not refresh them.");
    if (id === "xterm" && !installed)
      note = msg("Ubuntu requires a terminal for sudo. Use Ubuntu’s package manager to install xterm first.", "note");
    let locations = paths(
      p.paths,
      id === "image" ? "Image reference" : id === "gateway" || id === "units" ? "Unit" : "Location",
    );
    if (p.installations?.length) {
      locations = p.installations.map(({ path, version, trashEligible }) => labelPath(
        (version ? "Installed " + version : "Installed — version unknown") +
          (version && version === p.newestInstalledVersion ? " · Newest installed" : ""), path,
      ) + (id === "studio" && trashEligible && p.runtime === "stopped" ?
        actions(reviewBtn("Move to Trash · " + version, "studio-remove", { path }, "remove")) : "")).join("");
      if (p.sharedOnly === false && id === "llm")
        locations += paths(p.paths.filter((path) => /\/lms$/.test(path)), "Shared CLI");
    }
    if (id === "hermes" && data.assets.hermes.length)
      locations = data.assets.hermes
        .map(
          (v, n) =>
            labelPath("Launcher " + (n + 1), v.launcher) +
            (v.checkout ? labelPath("Source checkout", v.checkout) : small("Source checkout unverified")),
        )
        .join("");
    if (!p.installations && p.paths.length > 4) locations = fold("View all " + p.paths.length + " paths", locations);
    return (
      title(i, t, name, sub) +
      actions(main, showManage ? manage() : "") +
      releaseGuide(id) +
      section(info(...rows)) +
      note +
      (["studio", "llm", "units"].includes(id) ? inferenceObservations() : "") +
      (locations ? section(locations) : desc("No verified location in the supported install paths."))
    );
  }
  function lifecycle(id) {
    const name = catalog[id][0], eligibility = installEligibility(id);
    const menu = [];
    if (eligibility === "install") menu.push(option("Install", () => install(id), "download", "Set up " + name));
    if (eligibility === "rescan") menu.push(isWindows(id)
      ? option("Check Windows", go(0, 1, "helper"), "scan", "Installation presence could not be confirmed")
      : option("Rescan", scan, "scan", "Installation presence could not be confirmed"));
    const guide = () => option("Uninstall", () => show("Uninstall"), "remove", "Guided steps", false, true);
    const uninstall = () =>
      option("Uninstall", () => show("remove"), "remove", "Review selected assets", false, true);
    let intro = "";
    if (id === "hermes") {
      const launchers = data.assets.hermes;
      if (launchers.length > 1)
        intro = select(
          "Installation",
          "launcher",
          launchers.map((a) => a.launcher),
          launchers[instance]?.launcher,
        );
      menu.push(uninstall());
    } else if (id === "gateway") {
      menu.push(
        option("Hermes Agent details", go(0, 0, "hermes"), "hermes", "Gateway code ships with Hermes Agent"),
        maintenance("Repair missing gateway", "gateway-repair"),
        uninstall(),
      );
      if (data.assets.gateways.length) menu.push(option("System gateways", go(0, 1, "legacy"), "gateway"));
    } else if (id === "desktop") {
      if (data.wsl) menu.push(option("Windows Desktop", go(0, 0, "windesktop"), "monitor"));
      menu.push(guide());
    } else if (id === "docker") {
      menu.push(uninstall(), option("Group membership", go(0, 0, "group"), "people"));
    } else if (id === "image") {
      if (data.parts.image.status === "Installed")
        menu.push(maintenance("Refresh images", "image", {}, "update", "Refresh sandbox images, not Docker Engine"));
      menu.push(guide());
    } else if (["libatomic", "compiler"].includes(id)) {
      menu.push(
        run(
          "Uninstall",
          "prerequisite",
          { kind: "remove-" + id },
          "remove",
          "Only if the package can be removed in isolation",
          true,
        ),
      );
    } else if (["skill", "setup"].includes(id)) {
      menu.push(
        maintenance(
          "Uninstall",
          "tooling-remove",
          { ids: [id === "skill" ? "SKILL.md" : "hermes-agent-setup"] },
          "remove",
          "Only " + name,
          true,
        ),
      );
    } else if (id === "units") {
      menu.push(
        option("View source", go(2, 0, modelSource()), "cpu"),
        maintenance("Uninstall", "remove-model-units", {}, "remove", "Keep the runtime and downloaded models", true),
      );
    } else if (id === "ssh") {
      menu.push(
        option("Uninstall", go(0, 1, "connection"), "remove", "Review SSH configuration and package", false, true),
      );
    } else menu.push(guide());
    const versions = packageRows(data.parts[id]);
    if (versions.length) intro += section(info(["Version", esc(data.parts[id].version || "Unknown")], ...versions) +
      small("Local package lists may be stale. Rescan does not refresh them."));
    const upgrade = releaseAction(id);
    if (data.parts[id].release?.upgradeReason) intro += msg(data.parts[id].release.upgradeReason, "note");
    return formHead("Manage " + name, "Choose an action to review.") + intro + (upgrade ? actions(upgrade) : "") + releaseGuide(id) + options(...menu);
  }
  function retirement(id) {
    let body;
    if (id === "hermes") {
      const entry = data.assets.hermes[instance];
      body = entry
        ? grid(
            labelPath("Launcher", entry.launcher),
            check("Also move the source checkout to recovery", "checkout", false),
            reviewBtn("Review removal", "maintenance", () => ({
              action: "hermes-remove",
              launcher: entry.launcher,
              ids: checked("checkout") ? ["launcher", "checkout"] : ["launcher"],
            })),
          )
        : msg("No launcher detected. Rescan after verifying the installation.");
    } else if (id === "gateway") {
      const units = data.assets.userGateways;
      body = units.length
        ? grid(
            select("Stopped user service", "unit", units, units[0]),
            reviewBtn("Review removal", "maintenance", () => ({
              action: "gateway-remove",
              unit: val("unit"),
            })),
          )
        : msg("No user gateway was detected.");
      if (data.assets.gateways.length) body += actions(btn("System gateways", go(0, 1, "legacy"), "gateway"));
    } else {
      const pkgs = data.assets.docker;
      body = pkgs.length
        ? grid(
            select("Package", "package", pkgs, pkgs[0]),
            check("Replace Docker CE or Snap with docker.io", "replace", false),
            reviewBtn("Review change", "docker-remove", () => ({
              package: val("package"),
              replace: checked("replace"),
            })),
          )
        : msg("No supported in-distro package was detected. Check Docker Desktop integration or your installer.");
    }
    return formHead("Uninstall " + catalog[id][0], "Only explicitly selected assets are affected.") + stack(body);
  }
  function guidance(id, verb) {
    const p = data.parts[id],
      remove = verb === "Uninstall";
    let text = "",
      extra = "",
      url = "";
    if (id === "desktop") {
      text = "Close Hermes Desktop. Move only its unpacked desktop build to the Trash using your file manager. Keep your Hermes profile and source checkout.";
    } else if (id === "image") {
      text =
        "Stop containers that use the image and check for dependent profiles. Remove only this tag with Docker. Existing profiles may need it again.";
      extra = labelPath(
        "Terminal command",
        "docker --host unix:///var/run/docker.sock image rm nousresearch/hermes-sandbox:desktop",
      );
    } else if (id === "xterm") {
      text = "Use Ubuntu’s package manager. Removing xterm will prevent HCM from opening a password prompt.";
      extra = labelPath(
        "Terminal command",
        "sudo apt " +
          {
            Install: "install",
            Uninstall: "remove",
          }[verb] +
          " xterm",
      );
    } else if (id === "docker") {
      text =
        "Use the package source that installed Docker. Keep volumes and images. Docker Desktop integration is managed from Windows.";
      url = "https://docs.docker.com/engine/install/ubuntu/";
    } else if (id === "windesktop") {
      text = remove
        ? "Close Desktop and remove Hermes Desktop in Windows Settings → Apps."
        : "Download and run the Windows Desktop installer on the Windows host.";
      url = "https://hermes-agent.nousresearch.com/docs/";
    } else if (id === "llm" || id === "winllm") {
      text = remove
        ? "Stop the daemon and any managed services. Follow the vendor’s removal steps for the runtime. Keep the shared .lmstudio folder and downloaded models."
        : "Use the official llmster installer on Windows. Run the helper afterwards to refresh HCM.";
      url = "https://lmstudio.ai/docs/cli";
      extra =
        id === "llm"
          ? actions(btn("Model services", go(0, 0, "units"), "clock"))
          : actions(btn("Windows helper", go(0, 1, "helper"), "monitor"));
    } else {
      url = "https://lmstudio.ai/download";
      text = isWindows(id)
        ? remove
          ? "Close LM Studio and uninstall it in Windows Settings → Apps. Keep your model files."
          : "Run the official Windows installer, then refresh the Windows helper."
        : remove
          ? "Quit LM Studio. Move only the identified AppImage to the Trash or use the package manager that installed it. Keep .lmstudio and downloaded models."
          : "Download the Ubuntu build. For an AppImage, allow execution in Properties and open the file.";
    }
    return (
      back("Manage", () => show("manage")) +
      heading(verb + " " + catalog[id][0], "Guided steps") +
      msg(text) +
      paths(p.paths) +
      extra +
      actions(url ? link("Open vendor site", url) : "", btn("Rescan", scan, "scan"))
    );
  }

  function workspace() {
    return (
      title(
        "folder",
        "accent",
        "Agent workspace",
        data.workspace ? "Configured" : "Configure the shared agent directories.",
      ) +
      stack(
        labelPath("Workspace directory", data.defaultPath),
        desc(
          "Cloud agents read cloud-agents. Local agents read both groups. Each agent can write only in its own directory. Existing files stay in place.",
        ),
        reviewBtn("Review workspace", "workspace", { path: data.defaultPath }, "folder"),
      ) +
      section(
        options(
          option(
            "Agent setup & skill",
            go(0, 1, "setup"),
            "terminal",
            "Review the default agent tools without changing mounts",
          ),
        ),
      )
    );
  }
  function agentForm(a) {
    const modes = { docker: "Local · Docker", cloud: "Cloud · Docker" };
    const choices = a ? [a.managedMode] : Object.keys(modes);
    return (
      formHead(
        a ? "Edit " + a.name : "Add agent",
        a
          ? "Leave text blank to keep the current value. Folder access follows the inference provider."
          : "Local agents use the default LM Studio model. Cloud agents require an openai-codex template in the cloud profile.",
      ) +
      stack(
        a ? "" : field("Profile name", "name", "", 'maxlength="32" placeholder="researcher"'),
        select(
          "Execution",
          "execution",
          choices.map((k) => modes[k]),
          modes[a?.managedMode || "docker"],
        ),
        area(a ? "Replacement role" : "Role · up to two sentences", "role"),
        a
          ? area("Replacement workspace rules", "rules")
          : small("HCM creates input and output folders. Only this agent’s own folder is writable."),
        formEnd(a ? "Review changes" : "Review agent", () => {
          const execution = choices.find((k) => modes[k] === val("execution"));
          return preview(
            a ? "Edit " + a.name : "Add agent",
            a ? "agents/modify" : "agents/create",
            a
              ? {
                  name: a.name,
                  mode: execution,
                  role: val("role") || null,
                  rules: val("rules") || null,
                  repair: false,
                }
              : { name: val("name"), role: val("role"), mode: execution },
          );
        }),
      )
    );
  }
  function agentPanel(a) {
    const { name, managedMode } = a;
    if (mode === "edit") return agentForm(a);
    if (mode === "io") {
      if (!a.configured)
        return (
          formHead("Input & output", "Select a workspace first.") +
          actions(primary("Configure workspace", () => choose("@workspace"), "folder"))
        );
      return (
        formHead("Edit folders", "Choose two different directory names. Existing content stays where it is.") +
        labelPath("Agent directory", a.folder) +
        stack(
          field("Input folder", "input", a.input),
          field("Output folder", "output", a.output),
          formEnd("Review folders", () =>
            preview("Assign agent folders", "agents/folders", {
              name,
              input: val("input"),
              output: val("output"),
            }),
          ),
        )
      );
    }
    if (mode === "delete")
      return (
        formHead(
          "Delete " + name,
          "Remove this profile and its identified containers. A sandbox must be removed separately before deletion.",
        ) +
        stack(
          managedMode ? check("Also delete this workspace and its contents", "destroy", false) : "",
          labelPath("Profile", a.profile),
          formEnd("Review deletion", () =>
            preview("Delete " + name, "agents/delete", {
              name,
              workspace: checked("destroy"),
            }),
          ),
        )
      );
    if (mode === "manage")
      return (
        formHead(
          "Manage " + name,
          managedMode ? "Managed by HCM" : "Existing profile · execution policy managed outside HCM",
        ) +
        options(
          name !== "default" && ["docker", "cloud"].includes(managedMode)
            ? option("Edit role & rules", () => show("edit"), "edit")
            : "",
          name === "default" ? option("Default model", go(2), "cpu") : "",
          option("Check confinement", go(3, 0, "confine"), "shield"),
          a.supported && a.folder
            ? run(
                "Review Docker access",
                "agents/access",
                { name },
                "lock",
                "Verify and apply provider-specific mounts",
              )
            : "",
          name !== "default" && ["docker", "cloud"].includes(managedMode)
            ? run("Repair mounts", "agents/modify", { name, repair: true }, "wrench")
            : "",
          option("Privacy & credentials", go(1, 2, name), "key"),
          name === "default" || !a.supported
            ? ""
            : option("Sandbox removal", () => show("sandbox"), "box", "Separate preparation and terminal steps"),
          name === "default" || !a.supported
            ? ""
            : option("Delete profile", () => show("delete"), "remove", "", false, true),
        )
      );
    if (mode === "sandbox")
      return (
        formHead(
          "Remove sandbox",
          "Prepare the profile first. After preparation, reopen this panel to remove the verified sandbox in a separate terminal.",
        ) +
        options(
          run("1. Prepare profile", "agents/sandbox-prepare", { name }, "stop"),
          run("2. Remove sandbox", "agent-sandbox", { name }, "remove", "Requires terminal confirmation", true),
        )
      );
    return (
      title("", tone(a), name, a.provider + " · " + a.execution, name.slice(0, 2).toUpperCase()) +
      actions(
        a.folder
          ? primary("Edit folders", () => show("io"), "folder")
          : primary("Check provider", go(1, 2, name), "shield"),
        manage(),
      ) +
      section(
        info(["Inference", status(a.locality)], ["Provider", esc(a.provider)], ["Execution", esc(a.execution)]),
      ) +
      (!a.readable && !data.yaml
        ? msg("For YAML profiles, install python3-yaml in Ubuntu and restart HCM.", "note")
        : "") +
      (!a.folder
        ? msg("Access is unassigned. Identify the inference provider in the profile and rescan.", "note")
        : section(
            split("<h3>Input & output</h3>", status(a.ready ? "Created" : "Proposed", a.ready ? "good" : "dim")) +
              labelPath("Input", a.folder + "/" + a.input) +
              labelPath("Output", a.folder + "/" + a.output),
          ) +
          section(
            split("<h3>Docker access</h3>", status(a.access, a.access === "Configured" ? "good" : "warn")) +
              desc(
                a.locality === "Cloud"
                  ? "Read cloud-agents only. Write inside this agent’s folder."
                  : "Read both agent groups. Write inside this agent’s folder.",
              ) +
              (a.access === "Configured"
                ? btn("Check running container", go(3, 0, "confine"), "shield", "hc-link")
                : msg(
                    a.access === "Unconfined"
                      ? "Host execution can access other folders. Switch to Docker to enforce these limits."
                      : "The required mounts have not been verified.",
                    "note",
                  ) +
                  (a.ready && a.supported
                    ? actions(reviewBtn("Review Docker access", "agents/access", { name }, "lock"))
                    : "")),
          )) +
      section(labelPath("Profile", a.profile))
    );
  }
  function agents() {
    if (group === 1) return dispatch();
    if (group === 2) return privacy();
    let a = data.agents.find((p) => p.name === focus);
    if (!a && focus !== "@workspace") {
      a = data.agents[0];
      focus = a?.name || "@workspace";
    }
    const rows = data.agents
      .map((p) =>
        item(
          p.name,
          p.name,
          p.provider + " · " + p.execution,
          "",
          tone(p),
          p.locality,
          p.name.slice(0, 2).toUpperCase(),
        ),
      )
      .join("");
    const empty = msg("No profiles detected. Configure your workspace and install Hermes to get started.");
    return [
      (rows ? list(rows) : empty) +
        footer(
          split(
            btn("Workspace", () => choose("@workspace"), "folder", "hc-link"),
            small(data.workspace || "Not configured"),
          ),
        ),
      mode === "new" ? agentForm() : a ? agentPanel(a) : workspace(),
    ];
  }
  function dispatch() {
    const { profiles } = detailCache["agents/dispatch"];
    const current = profiles.find((a) => a.name === "default")?.selected;
    const locality = (name) => data.agents.find((a) => a.name === name)?.locality || "Unknown";
    const left =
      list(
        item(
          "dispatch",
          "Dispatch list",
          "Profiles eligible for tasks",
          "layers",
          "accent",
          current == null ? "Review" : "Selected",
        ),
      ) + footer(desc("Each gateway reads its own list. Saving applies one explicit list across all gateway homes."));
    const right =
      title("layers", "accent", "Kanban dispatch", "Choose who can claim new tasks.") +
      (current == null
        ? msg("An unset list allows all eligible profiles. Only known local profiles are proposed below.", "note")
        : "") +
      stack(
        ...profiles.map((p, i) =>
          check(
            p.name,
            "agent" + i,
            current == null ? locality(p.name) === "Local" : current.includes(p.name),
            status(locality(p.name)),
          ),
        ),
        small("Selected cloud agents may receive assigned data. Clearing every box stops new claims."),
        reviewBtn("Review dispatch", "agents/dispatch", () => ({
          names: selected(profiles, "agent").map((p) => p.name),
        })),
        fold(
          "Current gateway settings",
          info(
            ...profiles.map((p) => [
              p.name,
              esc(
                p.unknown
                  ? "Unreadable"
                  : p.selected == null
                    ? "Any eligible profile"
                    : p.selected.join(", ") || "None",
              ),
            ]),
          ),
        ),
      );
    return [left, right];
  }
  const findings = (entries) =>
    grid(
      ...entries.map((v) =>
        grid(
          split(
            "<h3>" + esc(v.name) + "</h3>",
            status(v.result || v.status, { PASS: "good", FAIL: "danger", WARN: "warn" }[v.result]),
          ),
          desc(v.detail),
        ),
      ),
    );
  function privacy() {
    const { profiles, checks } = detailCache["agents/privacy"];
    const a = profiles.find((p) => p.name === focus);
    if (!a) focus = "@privacy";
    const rows =
      item("@privacy", "Privacy checks", "Access & configuration", "shield", "accent", "") +
      profiles
        .map((p) =>
          item(
            p.name,
            p.name,
            p.provider || "Unidentified provider",
            "key",
            "purple",
            p.keys ? String(p.keys.length) + " keys" : "Unknown",
          ),
        )
        .join("");
    if (!a)
      return [
        list(rows),
        title("shield", "accent", "Privacy checks", "Only credential names are shown.") + section(findings(checks)),
      ];
    const keys = a.keys || [];
    return [
      list(rows),
      title("key", "purple", a.name, "Credential names only") +
        (!keys.length
          ? msg(a.keys ? "No copied credential keys detected." : "The credential file could not be read.")
          : a.mode !== "cloud" && a.provider !== "openai-codex"
            ? msg(keys.join(", ")) + desc("Selective key removal requires a managed cloud or OpenAI Codex profile.")
            : stack(
                ...keys.map((k, i) => check(k, "key" + i, false)),
                reviewBtn("Review key removal", "agents/credentials", () => ({
                  name: a.name,
                  keys: selected(keys, "key"),
                })),
              )),
    ];
  }

  const manualModel = "Enter manually";
  const contextCeiling = 262144;
  const tokenCount = (n) => n ? Number(n).toLocaleString("en-US") + " tokens" : "Unknown";
  const generationFields = [
    ["temperature", "Temperature", 0, 1, 0.01, "Higher values make responses less predictable."],
    ["top_p", "Top P", 0.01, 1, 0.01, "Limits sampling to a cumulative probability."],
    ["top_k", "Top K", 1, 200, 1, "Limits sampling to the most likely tokens."],
    ["repeat_penalty", "Repeat penalty", 0.8, 1.5, 0.01, "Values above 1 discourage repetition."],
    ["seed", "Seed", 0, 2147483647, 1, "A fixed seed helps compare runs; it does not guarantee identical output."],
  ];

  function contextControl(context, maximum) {
    const limit = Math.min(maximum || contextCeiling, contextCeiling);
    const shortcuts = [4096, 8192, 16384, 32768, 65536, 131072].filter((n) => n < limit);
    return grid(
      field("Context length (tokens)", "context", context, `type="number" min="1" max="${limit}" step="1"`),
      `<input type="range" class="hc-range" name="contextRange" aria-label="Context length slider" aria-describedby="context-help" aria-valuetext="${tokenCount(Math.min(context, limit))}" min="1" max="${limit}" step="1" value="${Math.min(context, limit)}">`,
      `<div class="hc-small" id="context-help">${!maximum ? "Model maximum unknown. " : maximum > limit ? "Model maximum: " + tokenCount(maximum) + ". " : ""}${!maximum || maximum > limit ? "HCM limit: " : "Maximum: "}${tokenCount(limit)}. Larger contexts use more memory.</div>`,
      actions(...shortcuts.map((n) => btn(n / 1024 + "K", () => setContext(n))), btn("Max", () => setContext(limit))),
    );
  }

  function syncContext() {
    const slider = view.querySelector('[name="contextRange"]');
    if (!slider) return;
    const value = Number(val("context"));
    if (Number.isInteger(value) && value >= 1) {
      slider.value = value;
      slider.setAttribute("aria-valuetext", tokenCount(slider.value));
    }
    const note = view.querySelector("#context-note");
    const loaded = detailCache.models.catalog?.models.find((item) => item.key === val("model"))?.loaded;
    if (note) note.textContent = value > Number(slider.max) ? "Requested context exceeds the limit; choose a new value to save."
      : loaded && value > loaded ? "Requested context exceeds loaded context." : "";
  }

  function setContext(value) {
    view.querySelector('[name="context"]').value = value;
    syncContext();
  }

  function syncGpu() {
    const output = view.querySelector("#gpu-value");
    if (!output) return;
    const gpu = view.querySelector('[name="gpu"]');
    gpu.setAttribute("aria-valuetext", gpu.value + "%");
    output.textContent = gpu.value + "% GPU offload requested";
  }

  function optionalNumber(label, name, value, min, max, step, help) {
    return grid(field(label, name, value ?? "", `type="number" min="${min}" max="${max}" step="${step}" placeholder="Default"`), desc(help));
  }

  function generationControl(label, name, value, min, max, step, help) {
    return grid(
      optionalNumber(label, name, value, min, max, step, help),
      name === "seed" ? "" : `<input class="hc-range" type="range" name="${name}Range" data-generation-range="${name}" aria-label="${label} slider" min="${min}" max="${max}" step="${step}">`,
    );
  }

  function syncGenerationSliders() {
    const custom = view.querySelector("#temperature-custom");
    if (custom) {
      custom.hidden = val("temperatureMode") !== "Custom";
      const value = val("temperature");
      const outOfRange = value && (Number(value) < 0 || Number(value) > 1);
      custom.querySelector("#temperature-warning").textContent = outOfRange
        ? `Temperature ${value} is outside 0–1. Choose Use default or enter a value in range.` : "";
    }
    for (const slider of view.querySelectorAll("[data-generation-range]")) {
      const input = view.querySelector(`[name="${slider.dataset.generationRange}"]`);
      slider.max = input.max;
      const value = input.value;
      slider.value = value || (Number(slider.min) + Number(slider.max)) / 2;
      slider.setAttribute("aria-valuetext", value && Number(value) >= Number(slider.min) && Number(value) <= Number(slider.max)
        ? value : (slider.dataset.generationRange === "temperature" ? "Move to choose a value" : "Default; move to override"));
    }
  }

  async function detectModels(refresh = false) {
    const cache = detailCache.models;
    const previous = refresh ? val("model") : cache.settings.source === "native" ? cache.settings.model : "";
    try {
      cache.catalog = await api("models/detect", {});
    } catch (e) {
      cache.catalog = { models: [], controls: {}, message: e.message };
    }
    cache.key = previous || cache.catalog.models[0]?.key || "";
    show("configure");
  }

  function nativeSettings(configure) {
    const { catalog, key, settings, presets } = detailCache.models;
    const model = catalog.models.find((item) => item.key === key);
    const saved = settings.source === "native" && settings.model === key ? settings
      : presets && Object.hasOwn(presets, key) ? presets[key] : null;
    const limit = Math.min(model?.maximum || contextCeiling, contextCeiling);
    const context = saved?.context ?? (model?.loaded && model.loaded <= limit ? model.loaded : Math.min(2048, limit));
    const tokens = tokenCount;
    const count = model?.instances;
    const gpuPercent = (gpu) => gpu === "off" ? 0 : gpu === "max" ? 100 : Math.round(gpu * 10000) / 100;
    const gpu = saved ? gpuPercent(saved.gpu) : Number(model?.gpu?.split("%")[0]) || 0;
    const controls = catalog.controls || {};
    const generation = controls.generation ? generationFields.map(([id, label, min, max, step, help]) =>
      generationControl(label, id, saved?.generation?.[id], min, max, step, help)) : [];
    const reset = () => {
      setContext(Math.min(model?.loaded || 2048, limit));
      const gpuField = view.querySelector('[name="gpu"]');
      gpuField.value = 0;
      gpuField.dispatchEvent(new Event("input", { bubbles: true }));
      const temperatureMode = view.querySelector('[name="temperatureMode"]');
      if (temperatureMode) temperatureMode.value = "Use default";
      for (const id of ["parallel", ...generationFields.map(([id]) => id)]) {
        const input = view.querySelector(`[name="${id}"]`);
        if (input) input.value = "";
      }
      syncGenerationSliders();
    };
    return formHead("Configure llmster", "Settings apply on the next managed load. Detection does not load models.") +
      stack(
        actions(btn("Refresh models", () => detectModels(true), "scan")),
        catalog.message ? msg(catalog.message) : "",
        catalog.models.length || Object.keys(presets || {}).length ? select("Available model", "availableModel",
          [...new Set([...catalog.models.map((item) => item.key), ...Object.keys(presets || {})]), manualModel],
          model?.key || (saved ? key : manualModel)) : "",
        saved && !model ? msg("Saved model not detected. Its settings are retained.", "note") : "",
        field("Model key", "model", key, model || saved ? "readonly" : ""),
        model ? info(
          ["Model status", count == null ? "Unknown" : count === 0 ? "Not loaded" : count === 1 ? "Loaded" : "Multiple loaded instances"],
          ["Quantization", esc(model.quant || "Unknown")],
          ...(model.format ? [["Format", esc(model.format.toUpperCase())]] : []),
          ["Model maximum", tokens(model.maximum)],
          ["Loaded context", tokens(model.loaded)],
          ...(model.profileContext ? [["Default profile context", tokens(model.profileContext)]] : []),
          ["Current GPU offload", esc(model.gpu || "Unknown")],
          ["Loaded parallel predictions", esc(model.parallel ?? "Unknown")],
          ["Flash attention", model.flash == null ? "Unknown" : model.flash ? "Enabled" : "Disabled"],
          ["GPU KV-cache offload", model.kv == null ? "Unknown" : model.kv ? "Enabled" : "Disabled"],
        ) : "",
        saved ? info(["Saved context", tokens(saved.context)], ["Saved GPU offload", gpuPercent(saved.gpu) + "%"]) : "",
        contextControl(context, model?.maximum),
        `<span class="hc-small" id="context-note">${context > limit ? "Requested context exceeds the limit; choose a new value to save." : model?.loaded && context > model.loaded ? "Requested context exceeds loaded context." : ""}</span>`,
        field("Requested GPU offload", "gpu", gpu, `type="range" class="hc-range" min="0" max="100" step="0.01" aria-valuetext="${gpu}%"`),
        `<span class="hc-small" id="gpu-value">${gpu}% GPU offload requested</span>`,
        ...(controls.generation ? [select("Temperature mode", "temperatureMode", ["Use default", "Custom"],
          saved?.generation?.temperature == null ? "Use default" : "Custom"),
          desc("Use default sends no temperature override. Changes take effect after Apply to default agent and a session restart."),
          `<div id="temperature-custom">${generation[0]}<span class="hc-small" id="temperature-warning"></span></div>`]
          : [desc("Generation overrides need a compatible Hermes runtime.")]),
        fold("Advanced performance settings", (controls.parallel ? optionalNumber("Parallel predictions", "parallel", saved?.parallel, 1, 8, 1,
          "Maximum simultaneous requests; higher values may increase memory use.") : desc("This llmster CLI does not expose parallel predictions.")) +
          desc("Flash attention and KV-cache offload use llmster defaults on this managed CLI load path.")),
        controls.generation ? fold("Advanced generation settings", grid(...generation.slice(1))) : "",
        actions(btn("Reset overrides", reset)),
        formEnd("Review source", configure),
      );
  }

  function inference() {
    const { settings, message } = detailCache.models;
    const sources = {
      [modelSource()]: ["llmster", data.wsl ? "Ubuntu on WSL2" : "Local Linux", "server", "accent"],
      ...(data.wsl
        ? {
            "windows-lmstudio": ["LM Studio", "Windows", "wave", "purple"],
            "windows-llmster": ["llmster", "Windows", "server", "blue"],
          }
        : {}),
      cloud: ["Cloud only", "No local model service", "cloud", "purple"],
    };
    if (!Object.hasOwn(sources, focus))
      focus = Object.hasOwn(sources, settings.source) ? settings.source : modelSource();
    const active = focus === settings.source,
      local = focus === modelSource(),
      cloud = focus === "cloud";
    const [name, host, i, t] = sources[focus],
      component = local ? "llm" : focus === "windows-lmstudio" ? "studio" : "winllm";
    const rows = Object.entries(sources)
      .map(([id, [name, host, i, t]]) => item(id, name, host, i, t, id === settings.source ? "Selected" : ""))
      .join("");
    const left = list(rows) + footer(small(message));
    const configure = () => {
      if (cloud) return preview("Save model source", "models", { action: "configure", source: focus });
      const native = focus === "native";
      const input = view.querySelector('[name="context"]');
      const context = Number(input.value);
      if (!Number.isInteger(context) || context < 1 || context > Number(input.max))
        throw Error("Choose a context between 1 and " + tokenCount(input.max) + ".");
      const previous = native && (settings.model === val("model") && settings.source === "native" ? settings
        : Object.hasOwn(detailCache.models.presets || {}, val("model")) ? detailCache.models.presets[val("model")] : null);
      const controls = detailCache.models.catalog?.controls || {};
      const generation = Object.fromEntries(generationFields.flatMap(([id]) => {
        if (!controls.generation) return Object.hasOwn(previous?.generation || {}, id) ? [[id, previous.generation[id]]] : [];
        if (id === "temperature") {
          if (val("temperatureMode") !== "Custom") return [];
          const value = val(id);
          if (!value || Number(value) < 0 || Number(value) > 1)
            throw Error("Choose Use default or enter a temperature between 0 and 1.");
        }
        return val(id) ? [[id, Number(val(id))]] : [];
      }));
      const gpu = native ? Number(val("gpu")) : null;
      return preview("Save model source", "models", {
        action: "configure",
        source: focus,
        model: val("model"),
        context,
        gpu: native ? gpu === 0 ? "off" : gpu === 100 ? "max" : gpu / 100 : val("gpu"),
        ...(native ? {generation,
          ...(controls.parallel ? (val("parallel") ? {parallel: Number(val("parallel"))} : {})
            : previous?.parallel != null ? {parallel: previous.parallel} : {})} : {}),
      });
    };
    if (mode === "configure" && focus === "native") return [left, nativeSettings(configure)];
    if (mode === "configure")
      return [
        left,
        formHead("Configure " + name, "Use the exact model key from lms ls. Save before starting the source.") +
          stack(
            field("Model key", "model", active ? settings.model : ""),
            contextControl(active ? settings.context : 2048),
            select("GPU offload", "gpu", ["off", "max"], active ? settings.gpu : "off"),
            formEnd("Review source", configure),
          ),
      ];
    const sourceButton = primary(active ? "Edit settings" : "Configure",
      () => focus === "native" ? detectModels() : show("configure"), "sliders");
    let right = title(i, t, name, host);
    if (cloud)
      return [
        left,
        right +
          msg(
            "Use cloud providers configured in each agent profile. Stop the managed Linux service before switching.",
          ) +
          actions(active ? btn("View agents", go(1), "people") : primary("Use cloud only", configure, "cloud")),
      ];
    const running = data.parts.units.runtime === "active" || data.parts.units.timer === "active";
    right +=
      actions(sourceButton, btn("Component", go(0, 0, component), "box")) +
      section(
        info(
          ["Source", status(active ? "Selected" : "Not selected")],
          ["Installation", status(data.parts[component].status)],
          ...(active
            ? [
                ["Model", esc(settings.model)],
                ["Context", esc(settings.context) + " tokens"],
                ["GPU", typeof settings.gpu === "number" ? (settings.gpu * 100).toFixed(2).replace(/\.?0+$/, "") + "%" : esc(settings.gpu)],
              ]
            : []),
          ...(local && !data.parts.units.scopes ? [["Service", status(runtime(data.parts.units))]] : []),
        ),
      );
    if (local) right += inferenceObservations();
    if (active) {
      right += options(
        local
          ? run(
              running ? "Stop source" : "Start source",
              "models",
              { action: running ? "stop" : "start" },
              running ? "stop" : "play",
            )
          : option("Windows helper", go(0, 1, "helper"), "monitor"),
        run("Test generation", "models", { action: "verify" }, "bolt", "Send a fixed prompt to the model endpoint"),
        run(
          "Apply to default agent",
          "models",
          { action: "configure-profile" },
          "people",
          "Back up and update the default profile",
        ),
        run("Test default agent", "models", { action: "verify-profile" }, "shield", "Run one turn through Hermes"),
      );
      if (local && !running && !["active", "inactive"].includes(data.parts.units.runtime))
        right += actions(
          btn("Stop managed services", () => preview("Stop source", "models", { action: "stop" }), "stop"),
        );
    } else right += desc("Save this source to enable generation tests and default agent settings.");
    return [left, right];
  }

  function systemDetail(id) {
    const { linger, member, assets } = data;
    const [name, i, t, sub] = catalog[id];
    let right = title(i, t, name, sub);
    if (id === "group" || id === "linger") {
      const docker = id === "group";
      const enabled = docker ? member : linger === "yes";
      const unknown = !docker && linger == null;
      right +=
        section(info(["Status", status(unknown ? "Unknown" : enabled ? "Enabled" : "Off")])) +
        msg(
          docker
            ? "Docker group membership grants root-equivalent access. Sign out and back in after changing membership."
            : "Linger keeps the user service manager running after sign-out. The gateway and model service depend on it.",
          docker ? "note" : "info",
        ) +
        actions(
          reviewBtn(enabled ? "Disable" : "Enable", "prerequisite", {
            kind: (enabled ? "remove-" : "") + id,
          }),
          unknown
            ? btn("Disable", () =>
                preview("Disable linger", "prerequisite", {
                  kind: "remove-linger",
                }),
              )
            : "",
          docker ? btn("Docker Engine", go(0, 0, "docker"), "docker") : "",
        );
    }
    if (id === "legacy") {
      const named = assets.userGateways.filter((n) => n !== defaultGateway);
      if (named.length)
        right += stack(
          select("Named user gateway", "named", named, named[0]),
          reviewBtn(
            "Remove user gateway",
            "maintenance",
            () => ({ action: "gateway-remove", unit: val("named") }),
            "remove",
          ),
        );
      right += assets.gateways.length
        ? stack(
            select("System gateway", "unit", assets.gateways, assets.gateways[0]),
            options(
              run(
                "Migrate to user service",
                "legacy-gateway-migrate",
                () => ({ unit: val("unit"), remove: false }),
                "gateway",
              ),
              run(
                "Remove system gateway",
                "legacy-gateway-migrate",
                () => ({ unit: val("unit"), remove: true }),
                "remove",
                "Preserve user service",
                true,
              ),
            ),
          )
        : msg("No system gateway identified.");
      right += section(
        paths(data.parts.legacy.paths) +
          actions(
            reviewBtn("Migrate model service", "legacy-model-migrate", {}, "server"),
            btn("Model services", go(0, 0, "units"), "clock"),
          ),
      );
    }
    if (id === "wsl")
      right +=
        section(findings(data.hardening)) +
        msg("Enable systemd and disable drive automount and Windows interop. Restart WSL after applying.", "note") +
        options(
          run("Review hardening", "wsl", {}, "shield"),
          run("Restore previous settings", "wsl-restore", {}, "archive"),
        );
    if (id === "connection") {
      const eligibility = installEligibility("ssh");
      right += stack(
        field("Loopback SSH port", "port", 2222, 'type="number" min="1024" max="65535"'),
        eligibility === "install" ? reviewBtn("Review SSH setup", "ssh", () => ({ port: Number(val("port")) })) :
          eligibility === "rescan" ? options(option("Rescan", scan, "scan", "OpenSSH presence could not be confirmed")) :
            msg("OpenSSH Server is already installed. This setup does not replace an existing installation."),
        data.sshConfig ? labelPath("Configuration", data.sshConfig) : "",
        check("Also uninstall openssh-server", "package", false),
        btn(
          "Review SSH removal",
          () =>
            preview("Remove SSH configuration", "ssh-remove", {
              package: checked("package"),
            }),
          "remove",
        ),
      );
    }
    if (id === "keys")
      right += stack(
        area("Ed25519 public key", "key"),
        small("Paste only the public key copied by the Windows helper."),
        actions(
          reviewBtn("Authorize key", "ssh-key", () => ({ key: val("key") }), "key"),
          btn(
            "Remove key",
            () =>
              preview("Remove key", "maintenance", {
                action: "windows-key-remove",
                key: val("key"),
              }),
            "remove",
          ),
        ),
      );
    if (id === "helper") {
      const command = (action) =>
        ".\\hermes-config-manager-windows.ps1 -" + action + ' -Distro "' + (data.distro || "YOUR-DISTRO") + '"';
      right +=
        section(info(["Installation", status(data.parts.helper.status)]) + paths(data.parts.helper.paths)) +
        msg(data.windows) +
        stack(
          helper(),
          desc(
            "Save the helper in a permanent folder. Run the selected command there in Windows PowerShell. Setup configures mirrored networking and a startup shortcut.",
          ),
          labelPath("Install or refresh", command("Setup")),
          labelPath("Start helper", command("Run")),
          labelPath("Uninstall", command("Uninstall")),
          btn("Rescan", scan, "scan"),
        );
    }
    return right;
  }
  async function examine(id) {
    setBusy("Inspecting local state…");
    detailCache[id] = id === "confine" ? (await api("agents/confinement")).profiles : (await api("discovery")).assets;
    render();
  }
  async function download() {
    const report = await api("report");
    const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: "application/json" }));
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = "hcm-report.json";
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  }
  function checks() {
    if (group === 1) return recovery();
    if (group === 2) {
      const { operations, appVersion } = detailCache.report;
      const row = operations.find((a) => a.id === focus) || operations[0];
      focus = row?.id || "@report";
      const left = list(
        operations.map((a) => item(a.id, a.category, a.id.slice(0, 12), "clock", "accent", a.status)).join("") ||
          item("@report", "Diagnostic report", "No operations recorded", "archive", "accent", ""),
      );
      const right =
        title("clock", "accent", "Activity", "HCM " + appVersion + " · " + data.platform) +
        (row
          ? section(
              info(
                ["Operation", esc(row.category)],
                ["Status", esc(row.status)],
                ["Completed", esc(row.completed ?? "—")],
                ["Remaining", esc(row.remaining ?? "—")],
              ),
            ) + labelPath("Record ID", row.id)
          : "") +
        section(
          desc("Reports include operation IDs and outcomes. Credential values and configuration files are excluded."),
        ) +
        actions(primary("Download report", download, "download"));
      return [left, right];
    }
    const entries = [
      ["discover", "System health", "Components, services & models", "sliders", "blue", ""],
      ["confine", "Agent confinement", "Declared & observed access", "shield", "accent", ""],
      ["privacy", "Privacy", "Access & credentials", "key", "purple", ""],
      ["pending", "Unfinished changes", "Private operation records", "clock", "warn", String(data.pending.length)],
    ];
    const [id, name, sub, i, t] = entries.find((a) => a[0] === focus) || entries[0];
    focus = id;
    let right = title(i, t, name, sub);
    if (id === "privacy") right += actions(primary("View privacy checks", go(1, 2, "@privacy"), "shield"));
    else if (id === "pending")
      right += data.pending.map((v) => msg(v, "note")).join("") || msg("No unfinished operations found.");
    else
      right +=
        actions(primary("Run checks", () => examine(id), "scan")) +
        (detailCache[id]
          ? section(detailCache[id].length ? findings(detailCache[id]) : msg("No named profiles found."))
          : "");
    return [list(entries.map((e) => item(...e)).join("")), right];
  }
  function recovery() {
    const { backups } = detailCache.maintenance;
    const copies = data.assets.recoveries;
    if (focus !== "copies") focus = "backups";
    const left = list(
      item("backups", "Private backups", "Review before removing", "archive", "blue", String(backups.length)) +
        item("copies", "Hermes recovery", "Restore an installation", "folder", "accent", String(copies.length)),
    );
    if (focus === "copies")
      return [
        left,
        title("folder", "accent", "Hermes recovery", "Restore the selected code to its original paths.") +
          (copies.length
            ? stack(
                select("Recovery copy", "recovery", copies, copies[0]),
                reviewBtn("Review restore", "maintenance", () => ({
                  action: "hermes-restore",
                  recovery: val("recovery"),
                })),
              )
            : msg("No recovery copies were identified.")),
      ];
    return [
      left,
      title("archive", "blue", "Private backups", "Choose individual files to permanently delete.") +
        (backups.length
          ? stack(
              ...backups.map((b, i) =>
                grid(
                  check(b.name, "file" + i, false, b.credentialRisk ? status("Review") : ""),
                  small(b.source + " · " + b.date + " · " + b.size + " bytes"),
                  small(b.id),
                ),
              ),
              reviewBtn(
                "Review removal",
                "maintenance",
                () => ({
                  action: "backups",
                  ids: selected(backups, "file").map((b) => b.id),
                }),
                "remove",
              ),
            )
          : msg("No removable private backups.")),
    ];
  }

  function render() {
    jobs = [];
    if (!data) {
      view.innerHTML = grid(
        heading("Hermes Config Manager", "Unable to load local inventory."),
        msg(result?.message || "Reconnect to the running session.", "note"),
        actions(primary("Retry", scan, "scan")),
      );
      return;
    }
    const views = [components, agents, inference, checks];
    const error = detailCache[sectionRoute()]?.error;
    let [left, right] = error ? [msg(error, "note") + actions(btn("Retry", scan, "scan")), ""] : views[tab]();
    if (error) opened = false;
    const groups = groupNames[tab];
    const nav = tabs
      .map((label, i) =>
        btn(label, go(i), tabIcons[i], "", `data-tab="${i}" ${tab === i ? 'aria-current="page"' : ""}`),
      )
      .join("");
    const segments = groups.length
      ? `<div class="hc-segment" role="group" aria-label="${tabs[tab]} views">${groups.map((g, i) => btn(g, go(tab, i), "", "", `aria-pressed="${i === group}"`)).join("")}</div>`
      : "";
    const profiles = tab === 1 && group === 0;
    const tools = profiles ? btn("Add agent", () => show("new"), "plus", "hc-btn") : segments;
    const header = `<header class="hc-header"><div class="hc-top hc-split"><div class="hc-row hc-brand">${logo}<div>Hermes <span>Config Manager</span></div></div><div class="hc-row hc-host">${icon("monitor")}${esc(data.platform)}</div></div><nav class="hc-nav" aria-label="HCM sections">${nav}</nav></header>`;
    const failed = ["failed", "interrupted"].includes(result?.status);
    const notice = result
      ? split(
          `<div class="hc-grow" role="status"><strong>${esc(result.status)}</strong> · ${esc(result.message)}${result.command ? labelPath("Run in Windows PowerShell", result.command) + helper() : ""}</div>`,
          btn(
            "",
            () => {
              result = null;
              render();
            },
            "x",
            "",
            'aria-label="Dismiss"',
          ),
          "hc-banner" + (failed ? " hc-danger" : ""),
        )
      : "";
    const name = tab === 2 ? "Model source" : tabs[tab];
    const total = Object.values(data.parts).filter((p) => p.status === "Installed").length;
    view.innerHTML =
      header +
      notice +
      `<div class="hc-main ${opened ? "hc-open" : ""}">
  <div class="hc-master">${split("<h1>" + name + "</h1>", tools, "hc-head")}${profiles ? `<div class="hc-mininav hc-flex">${segments}</div>` : ""}${left}</div>
  <section class="hc-card hc-detail" aria-label="Selection details">${!review && !mode ? `<div class="hc-mobile">${back(name, () => choose(focus, false))}</div>` : ""}${review ? previewPanel() : right}<div class="hc-error" role="alert"></div><div class="hc-progress" role="status"></div></section>
 </div>` +
      split(
        `<div class="hc-row"><span class="hc-indicator"></span>${data.agents.length} agents · ${total} components installed</div>`,
        btn("Rescan", scan, "scan", "hc-link"),
        "hc-footer",
      );
    if (review)
      for (const el of view.querySelectorAll("button,input,select,textarea"))
        if (!el.closest(".hc-detail")) el.disabled = true;
    syncGenerationSliders();
    if (review || opened || result) window.scrollTo(0, 0);
  }
  view.addEventListener("click", (event) => {
    const el = event.target.closest("button[data-job]");
    if (!el || el.disabled) return;
    const fn = jobs[Number(el.dataset.job)];
    task(() => fn(el));
  });
  view.addEventListener("input", (event) => {
    if (review?.confirmation && event.target.name === "confirmation")
      view.querySelector(".hc-detail .hc-primary").disabled = event.target.value !== review.confirmation;
    if (event.target.name === "launcher") instance = event.target.selectedIndex;
    if (event.target.name === "availableModel") {
      detailCache.models.key = event.target.value === manualModel ? "" : event.target.value;
      render();
    }
    if (event.target.name === "context") syncContext();
    if (event.target.name === "contextRange") setContext(event.target.value);
    if (event.target.name === "gpu") syncGpu();
    if (event.target.dataset.generationRange)
      view.querySelector(`[name="${event.target.dataset.generationRange}"]`).value = event.target.value;
    if (event.target.name === "temperatureMode" && val("temperatureMode") === "Use default")
      view.querySelector('[name="temperature"]').value = "";
    if (event.target.name === "temperatureMode" || event.target.dataset.generationRange ||
        generationFields.some(([id]) => id === event.target.name))
      syncGenerationSliders();
  });
  async function start() {
    try {
      await readInventory();
    } catch (e) {
      result = { status: "failed", message: e.message };
    }
    render();
  }
  start();
})();
