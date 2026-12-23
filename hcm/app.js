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
  const tabs = ["Components", "Agents", "Inference", "Checks", "File Browser"],
    tabIcons = ["box", "people", "cpu", "shield", "folder"];
  const groupNames = [["Core", "Support"], [], [], ["Health", "Recovery", "Activity"], []];
  const filesTab = tabs.indexOf("File Browser");
  const stores = { imports: "Cloud Imports", library: "Cloud Library", safe: "Local Safe" };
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
  const symbol = (i, t = "accent", initial = "") =>
    `<span class="hc-symbol tone-${t}">${initial ? esc(initial) : icon(i)}</span>`;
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
  async function copy(el, v, source = el.previousElementSibling) {
    try {
      await navigator.clipboard.writeText(v);
      toast("Copied");
    } catch {
      const range = document.createRange();
      range.selectNodeContents(source);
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
    tab = 1,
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
    if (!response.ok) {
      const error = Error(payload?.error || "Request refused. Reopen the current launch URL and check Activity before retrying.");
      if (response.status === 409 && typeof payload?.error === "string" &&
          payload.error.trim() && Object.keys(payload).length === 1) {
        if (path === "managed/apply") error.beforeLaunch = true;
        if (["managed/desktop/stop", "managed/desktop/restart", "desktop/result"].includes(path))
          error.sessionReason = payload.error;
      }
      throw error;
    }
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
    let overview, inventory;
    try {
      [overview, inventory] = await Promise.all([api("overview"), api("inventory")]);
    } catch (error) {
      if (data?.parts?.docker) {
        Object.assign(data.parts.docker, {absence: "unverified", version: null, engineApi: null,
          compatibility: "Cannot verify", containerCounts: null, inspectionFailureOnly: false});
        if (review?.route === "docker" || (review?.route === "managed" && review.setup)) review = null;
        render();
      }
      throw error;
    }
    data = {
      ...overview,
      ...inventory,
      wsl: overview.platform.includes("WSL2"),
    };
    detailCache = {};
  }
  function sectionRoute() {
    return tab === 1 || (tab === 3 && group === 1 && !["backups", "copies"].includes(focus)) ||
      (tab === 0 && group === 0 && (!focus || focus === "managed") && data.managedServiceInstalled)
      ? managedStatusRoute
      : tab === 2
        ? "models"
        : tab === 3
          ? [data.managedServiceInstalled ? managedStatusRoute : "", focus === "backups" ? "maintenance" : "", "report"][group]
          : "";
  }
  async function loadSection() {
    const route = sectionRoute();
    if (tab === 2 && !detailCache[managedStatusRoute]) {
      try { detailCache[managedStatusRoute] = await api(managedStatusRoute); }
      catch { detailCache[managedStatusRoute] = {error: true}; }
    }
    if (tab === 1 && !opened && !detailCache.models && data.managedServiceInstalled) {
      try {
        detailCache.models = await api("models");
      } catch { /* Keep Cloud controls and explicit source review available. */ }
    }
    if (route && !detailCache[route]) {
      try {
        detailCache[route] = await api(route);
      } catch (e) {
        detailCache[route] = { error: e.message };
      }
    }
  }
  async function refreshInventory() {
    await readInventory();
    await loadSection();
    if (needsRescan()) {
      const problem = detailCache[managedStatusRoute]?.error;
      if (data.managedServiceInstalled && problem) throw Error(problem);
      recoveryRecords = null;
    }
  }
  async function scan() {
    updateReturn = null;
    await refreshInventory();
    if (tab === 1 && !opened && setupStep === "model" && !installationPending(detailCache[managedStatusRoute] || {}))
      await showSetup("model", false);
    review = null;
    mode = "";
    instance = 0;
    if (result?.command && result.status === "waiting") {
      if (data.parts.winllm?.status === "Installed")
        result = { status: "verified", message: "Windows llmster detected in the refreshed Windows inventory." };
      else result.message = "Waiting for Windows installation. Finish in PowerShell, then rescan.";
    } else result = { status: "verified", message: "Local inventory refreshed." };
    render();
  }
  async function move(t, g = 0, id = "") {
    updateReturn = null;
    if (tab === filesTab && t !== filesTab) {
      delete detailCache[managedStatusRoute];
      previewJob?.abort();
      fileDrag = null;
    }
    switchReview = null;
    stopReview = null;
    tab = t;
    group = g;
    focus = id;
    opened = !!id;
    review = null;
    mode = "";
    result = null;
    instance = 0;
    await loadSection();
    if (tab === 1 && !opened && setupStep === "model" && !installationPending(detailCache[managedStatusRoute] || {}))
      await showSetup("model", false);
    render();
    if (tab === filesTab && !fileOperation) void openFiles(currentStore);
  }
  function choose(id, open = true) {
    updateReturn = null;
    focus = id;
    opened = open;
    mode = "";
    result = null;
    review = null;
    instance = 0;
    render();
    if (tab === 0 && id === "managed" && data.managedServiceInstalled && !detailCache[managedStatusRoute]) {
      void loadSection().then(() => {
        if (tab === 0 && focus === "managed" && !review) render();
      });
    }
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
    if (route === "managed" && plan.operation === "recheck") return "REVIEWED";
    if (route === "managed" && plan.operation === "remove-profile") return plan.profile;
    if (route === "managed" && plan.operation === "restore") return "RESTORE";
    if (route === "managed" && plan.operation === "remove-managed" && !plan.removalMode) return "REMOVE";
    if (route === "managed" && ["migrate-storage", "migrate-image"].includes(plan.operation)) return "MIGRATE";
    if (route === "ssh-remove" && plan.package) return "openssh-server";
    if (route === "maintenance" && plan.action === "backups") return "REMOVE BACKUPS";
    return "";
  }
  const reviewFields = ":is(.hc-detail, .hc-setup-review) [name]";
  function captureFields() {
    return [...view.querySelectorAll(reviewFields)]
      .filter(el => el.type !== "password" && !/password|token|secret|confirmation/i.test(el.name))
      .map(el => [el.name, el.value, el.checked]);
  }
  function restoreFields(draft) {
    for (const el of view.querySelectorAll(reviewFields)) {
      const field = draft.find(([name]) => name === el.name);
      if (field) {
        el.value = field[1];
        el.checked = field[2];
      }
    }
    if (view.querySelector('[name="contextRange"]')) syncContext();
    syncGpu(true);
    syncGenerationSliders();
  }
  async function preview(label, route, body = {}, afterVerified = null) {
    updateReturn = null;
    const setup = tab === 1 && !opened && (setupStep === "install" || installationPending(detailCache[managedStatusRoute] || {}));
    const draft = captureFields();
    const active = document.activeElement;
    const returnFocus = active instanceof HTMLButtonElement ? active.textContent.trim() : "";
    if (route === "managed" && ["model-bind", "model-reconnect", "cloud-provider", "cloud-provider-online"].includes(body.operation)
        && !detailCache[managedStatusRoute]) {
      detailCache[managedStatusRoute] = await api(managedStatusRoute).catch(error => ({error: error.message}));
    }
    const plan = await api(route + "/plan", body);
    result = null;
    review = {
      label,
      route,
      plan,
      draft,
      returnFocus,
      opened,
      setup,
      afterVerified,
      confirmation: confirmText(route, plan),
    };
    opened = true;
    render();
    if (setup) view.querySelector(".hc-setup-review h2")?.scrollIntoView({ block: "nearest" });
    if (plan.action === "apply-reload") view.querySelector("[data-cancel-reload]")?.focus();
  }
  const localAppImageButton = () => btn("Select a local AppImage", async () => {
    const { source } = await api("desktop/choose", {});
    if (source) await preview("Review matching local copy", "desktop", { source });
  }, "folder");

  function cancelReview() {
    const reload = review.plan.action === "apply-reload";
    const {draft, returnFocus} = review;
    opened = review.opened;
    review = null;
    render();
    restoreFields(draft);
    if (reload) view.querySelector("[data-review-reload]")?.focus();
    else if (returnFocus) Array.from(view.querySelectorAll("button:not([disabled])"))
      .find(button => button.textContent.trim() === returnFocus)?.focus();
  }
  const shellArg = (word) =>
    /^[a-z0-9./:=_+@-]+$/i.test(word) ? word : "'" + String(word).replaceAll("'", "'\\''") + "'";
  function commands(arr) {
    if (!arr?.length) return "";
    return (Array.isArray(arr[0]) ? arr : [arr]).map((row) => row.map(shellArg).join(" ")).join("\n");
  }
  function planDetails(plan, nested = false) {
    const details = [];
    const summary = [];
    for (const key of ["effect", "exposure", "warning", "warnings", "changes"]) {
      const value = plan[key];
      if (typeof value === "string" && value) summary.push(msg(value, key === "effect" ? "info" : "note"));
      if (Array.isArray(value) && value.every(item => typeof item === "string"))
        summary.push(msg(value.join(" "), "note"));
    }
    for (const [key, label] of [
      ["fingerprint", "SSH key fingerprint"], ["folder", "Folder"], ["workspacePath", "Workspace path"],
      ["target", "Target"], ["path", "Path"], ["workspace", "Workspace"], ["profile", "Profile"],
      ["backup", "Backup"], ["source", "Source"], ["output", "Destination"], ["role", "Role"],
      ["package", "Package"], ["unit", "Service"], ["model", "Model"], ["name", "Name"], ["port", "Port"],
      ["installedVersion", "Installed version"], ["targetVersion", "Target version"], ["url", "Official source"],
    ]) {
      if (typeof plan[key] === "string" || typeof plan[key] === "number")
        summary.push(info([label, esc(plan[key])]));
    }
    const targets = new Set();
    for (const group of [plan.files, plan.paths]) {
      if (!group || typeof group !== "object") continue;
      for (const item of Array.isArray(group) ? group : Object.keys(group))
        if (typeof item === "string" && item) targets.add(item);
    }
    for (const item of targets) summary.push(info(["Selected target", esc(item)]));
    if (plan.entry && typeof plan.entry === "object") {
      for (const [key, label] of [["source", "Model source"], ["model", "Model"],
          ["context", "Context tokens"], ["gpu", "GPU offload"], ["parallel", "Parallel predictions"]]) {
        const value = plan.entry[key];
        if (typeof value === "string" || typeof value === "number") summary.push(info([label, esc(value)]));
      }
      if (plan.entry.generation && typeof plan.entry.generation === "object") {
        for (const [key, label] of [["temperature", "Temperature"], ["top_p", "Top P"],
            ["top_k", "Top K"], ["repeat_penalty", "Repeat penalty"], ["seed", "Seed"]]) {
          const value = plan.entry.generation[key];
          if (typeof value === "number") summary.push(info([label, esc(value)]));
        }
      }
    }
    for (const setting of Array.isArray(plan.settings) ? plan.settings : []) {
      if (typeof setting !== "string" || targets.has(setting)) continue;
      const digest = /(?:SHA[- ]?(?:256|512)\s*[:=]?\s*|\bsha256:)?\b(?:[\da-f]{128}|[\da-f]{64})\b|\b[A-Za-z0-9+/]{86}==/ig;
      for (const match of setting.matchAll(digest)) details.push(textblock(match[0]));
      const visible = setting.replace(digest, "").trim();
      if (visible) summary.push(desc(visible));
    }
    for (const [label, key] of [
      ["Policy checks", "diagnostics"], ["Commands", "argv"], ["User commands", "userActions"],
      ["Model commands", "lms"], ["Gateway actions", "gatewayActions"], ["Recovery", "recovery"],
      ["Cleanup", "cleanup"], ["Rollback", "rollback"], ["User rollback", "userRollback"],
    ]) {
      const args = plan[key] || (key === "argv" && Array.isArray(plan.actions?.[0]) ? plan.actions : null);
      if (Array.isArray(args) && args.length && args.flat().every(value => typeof value === "string"))
        details.push(grid(small(label), textblock(commands(args))));
    }
    for (const [label, key] of [["SHA-256", "sha256"], ["SHA-512", "sha512"], ["Service definition", "userUnitContent"]])
      if (typeof plan[key] === "string") details.push(grid(small(label), textblock(plan[key])));
    for (const name of ["installer", "repair"]) {
      if (!plan[name] || typeof plan[name] !== "object") continue;
      const child = planDetails(plan[name], true);
      summary.push(child.summary);
      details.push(child.details);
    }
    if (plan.windowsCommand) summary.push(grid(helper(), labelPath("Run in Windows PowerShell", plan.windowsCommand)));
    if (nested) return {summary: summary.join(""), details: details.join("")};
    return summary.join("") + (details.length ? fold("Technical details", details.join("")) : "");
  }
  function llmsterAuthentication(disabled) {
    const guide = "If you need a new token, stop llmster using its own controls. Open LM Studio under the same Linux login. " +
      "Go to Developer → Server Settings → Require Authentication → Manage Tokens → Create Token. " +
      "Name it HCM Local Hermes, allow model listing and inference, and copy the token. " +
      "Quit LM Studio, restart llmster, load one model and review access again. " +
      "Enter the token only in the private terminal. " +
      '<a href="https://lmstudio.ai/docs/developer/core/authentication" target="_blank" rel="noopener noreferrer">LM Studio authentication guide</a>';
    return disabled ? msg("API authentication is disabled. No token is needed. Other applications on this computer may also access llmster. Cloud Hermes remains isolated.", "note") +
      fold("Set up API authentication (optional)", guide) :
      '<section class="hc-terminal-steps"><strong>API authentication required</strong><p>' + guide + '</p></section>';
  }

  function approvalSteps(plan, expected = false) {
    const {vendor, service} = plan.approval;
    const windows = vendor?.startsWith("windows-");
    const steps = ["Enter your <strong>Ubuntu password</strong> to save the protected connection."];
    if (!vendor) steps.push("Choose your model server and enter the connection details requested in the terminal.");
    if (windows) steps.push("Enter the Windows helper relay port.");
    if (vendor === "lmstudio") steps.push("Enter the listener PID, port and reviewed executable SHA-256.");
    if (!plan.model) steps.push("Enter the exact loaded model ID.");
    if (service !== "current") steps.push(
      'When asked for the environment, type <span><code>local</code>' +
      '<button type="button" class="hc-btn" data-copy-local aria-label="Copy local">Copy</button></span> in lowercase and press Enter.');
    if (plan.approval.authentication !== "disabled") steps.push("Enter your dedicated <strong>model API token</strong>.");
    if (windows || !vendor) steps.push((windows ? "Enter" : "For a Windows server, enter") + " the Windows pairing code.");
    return '<section class="hc-terminal-steps" aria-label="' + (expected ? "Expected inputs" : "Terminal instructions") + '">' +
      (expected ? '<strong>Expected terminal inputs</strong><ol>' : '<strong>What to enter in the private terminal</strong><ol>') +
      steps.map(step => "<li>" + step + "</li>").join("") + "</ol>" +
      (plan.approval.authentication === "disabled" ? "Your password stays hidden as you type. " : "Passwords and tokens stay hidden as you type. ") +
      "Keep the terminal open until it finishes.</section>";
  }

  function canReviewLlmster(listener) {
    return listener?.loadedCount === undefined && (listener?.authentication === "required" ||
      (listener?.authentication === "disabled" && !!listener.model));
  }

  const deviceSignIn = detail => desc("Choose your provider in the terminal and follow its sign-in steps. Hermes keeps the sign-in.") +
    (detail?.startsWith("codex_") ? codexSteps() : fold("Using OpenAI Codex?", codexSteps()));
  const codexSteps = () => '<p class="hc-desc">Choose <strong>OpenAI Codex</strong> in the terminal. ' +
    'No browser opens automatically. When the terminal shows a device code, open ' +
    '<a href="https://auth.openai.com/codex/device" target="_blank" rel="noopener noreferrer">https://auth.openai.com/codex/device</a> ' +
    'in your browser and enter the code there. Return to the terminal to select a model. Keep the code private.</p>';
  const providerPlan = plan => ["cloud-provider", "cloud-provider-online"].includes(plan.operation);

  async function configureAndLaunch(cloud) {
    let pending = true;
    await preview("Configure and launch Cloud", "managed", {
      operation: "cloud-provider-online", environment: "cloud", reference: cloud.providerReference,
    }, () => {
      // Use the approval once, and only while its reviewed impact still holds.
      if (!pending) return;
      pending = false;
      const current = detailCache[managedStatusRoute];
      const row = current?.environments?.find(item => item.environment === "cloud");
      if (current?.incident || installationPending(current || {}) || row?.providerState !== "configured" || !row.actionReference ||
          row.paused || row.switchReference || current.environments.some(item => item.running)) {
        result = { status: "review required", message: "Cloud is configured but was not launched because the environments changed. Choose Launch Cloud Hermes to review the current state." };
        return render();
      }
      finishSetupLaunch("cloud", row);
    });
    review.launch = true;
    render();
  }

  function providerControls(evidence, row) {
    if (row?.environment !== "cloud" || !row.providerReference || evidence.incident || row.paused) return "";
    const repair = ["invalid", "blocked"].includes(row.providerState);
    const route = online => preview(online ? "Configure online" : "Configure offline", "managed", {
      operation: online ? "cloud-provider-online" : "cloud-provider", environment: "cloud", reference: row.providerReference,
    });
    return actions(!repair && row.onlineProviderSetup ? btn("Configure online", () => route(true), "terminal") : "",
      btn("Configure offline", () => route(false), "terminal")) +
      (!repair && !row.onlineProviderSetup ? desc("Online sign-in requires a service update.") +
        (serviceUpdateDecision(evidence) ? desc(serviceUpdateDecision(evidence)) :
          actions(btn("Go to Managed Hermes", () => managedUpdates(() => retryProvider("cloud-provider")), "right"))) : "");
  }

  async function retryProvider(kind) {
    await backToLaunch();
    const current = detailCache[managedStatusRoute];
    const cloud = current?.environments?.find(row => row.environment === "cloud");
    if (current?.incident || !cloud?.providerReference)
      throw Error("Cannot review Cloud setup. Check the protected service in Agents and rescan.");
    if (kind === "launch") {
      if (!cloud.onlineProviderSetup || cloud.providerState !== "absent" || !cloud.actionReference || cloud.paused || cloud.running)
        throw Error("Cloud launch conditions changed. Review the current provider in Agents.");
      return configureAndLaunch(cloud);
    }
    const online = kind === "cloud-provider-online";
    if (online && (!cloud.onlineProviderSetup || ["invalid", "blocked"].includes(cloud.providerState)))
      throw Error("Online setup unavailable. Review the Cloud provider in Agents.");
    await preview(online ? "Configure online" : "Configure offline", "managed", {
      operation: online ? "cloud-provider-online" : "cloud-provider", environment: "cloud", reference: cloud.providerReference,
    });
  }

  function canLoadSaved(source) {
    return source?.settings?.source === modelSource() && source.loadCommand && source.listener?.listenerHash &&
      source.listener.authentication === "disabled" && source.listener.loadedCount === 0;
  }

  function loadSummary({settings, listener}) {
    return desc((listener.state === "independent" ? "Running independently" : "Running") +
      " on 127.0.0.1:1234 with no model loaded. Load without restarting llmster.") +
      info(["Saved model", esc(settings.model)], ["Saved context", tokenCount(settings.context)],
        ["GPU offload", esc(settings.gpu === "max" ? "Maximum" : String(settings.gpu))],
        ...(settings.parallel ? [["Parallel predictions", esc(settings.parallel)]] : []));
  }

  async function editLoadSettings() {
    await reviewSource({modelSource: "llmster"});
    if (focus === "native") await detectModels();
    else show("configure");
  }

  function loadErrorActions() {
    const source = detailCache.models;
    return actions(canLoadSaved(source) ? primary("Retry loading", () => loadSavedModel(source), "play") :
      primary("Review source", () => reviewSource({modelSource: "llmster"}), "scan"),
      btn("Edit settings", editLoadSettings, "sliders"),
      btn("Copy error details", el => copy(el, result.message, view.querySelector("[data-result-message]")), "copy"));
  }

  async function loadSavedModel(source) {
    let plan;
    try {
      plan = await api("models/plan", {action: "load-saved"});
      if (plan.listenerHash !== source.listener.listenerHash ||
          ["source", "model", "context", "gpu", "parallel"].some(key => plan.entry[key] !== source.settings[key]))
        throw Error("The server or saved preset changed. Review the current settings before loading.");
    } catch (error) {
      await reviewSource({modelSource: "llmster"});
      result = {status: "failed", message: error.message, loadFailure: true};
      render();
      return;
    }
    result = null;
    const panel = operationPanel("models", plan, false);
    try {
      await execute(panel, {route: "models", plan, afterVerified: reviewModelChanges}, "");
    } finally {
      panel.stop();
    }
  }

  async function reviewModelChanges(loaded) {
    await backToLaunch();
    const current = detailCache[managedStatusRoute];
    const local = current?.environments?.find(row => row.environment === "local");
    if (!local || current.incident || local.paused || !current.modelReference ||
        current.environments.some(row => row.running) || installationPending(current)) return;
    const {listener} = await api("models");
    if (!canReviewLlmster(listener) || (loaded && (!loaded.instanceHash || listener.instanceHash !== loaded.instanceHash)))
      return reviewSource({modelSource: "llmster"});
    if (local.modelConfigured) return;
    await preview("Review model access", "managed", {
      operation: "model-bind", environment: "local",
      reference: current.modelReference, modelVendor: "llmster", model: listener.model,
    });
  }

  async function launchApprovedModel(plan) {
    await backToLaunch();
    const current = detailCache[managedStatusRoute];
    const local = current?.environments?.find(row => row.environment === "local");
    if (!local?.actionReference || current.incident || installationPending(current) || local.paused ||
        local.reconnectRequired || local.switchReference || !local.modelConfigured || local.desktopConnected ||
        current.environments.some(row => row.environment === "cloud" && row.running) ||
        local.modelSource !== "llmster" || local.model !== plan.model ||
        !!local.modelLocalOnly !== (plan.approval.authentication === "disabled")) return;
    finishSetupLaunch("local", local);
  }

  function serviceUpdateDecision(evidence = {}, overview = data) {
    if (overview.hcmRestartRequired) return "Relaunch HCM before reviewing changes.";
    if (needsRescan()) return "Rescan to check the current installation before updating.";
    if (overview.managedInstallation === "Review required" || overview.managedRetained ||
        overview.managedUpdatePending || evidence.incident ||
        evidence.updateCleanup || evidence.updateVerification || evidence.environments?.some(row => row.paused) ||
        (recoveryRecords && recoveryRecords.state !== "installed"))
      return "Open Backup and recovery to check the protected records before updating.";
    if (!overview.managedServiceInstalled) return "Check Setup or resume the protected installation first.";
    if (overview.serviceVersion === "incompatible") return "Review Checks and use a matching HCM build.";
    if (overview.serviceVersion === "current") return "Service files are current.";
    if (evidence.error || overview.serviceVersion !== "different" || !/^[a-f0-9]{64}$/.test(evidence.reference || ""))
      return "Service update eligibility could not be verified. Rescan and check the protected service.";
    return "";
  }
  let updateReturn = null;
  async function managedUpdates(returnTo = null) {
    await move(0, 0, "managed");
    if (!serviceUpdateDecision(detailCache[managedStatusRoute])) updateReturn = returnTo;
  }
  function launchExplanation(reason) {
    return reason?.includes("migration") ?
      desc("Replace the containers with the same approved Agent version to enable the gateway.") +
      actions(btn("Go to Managed Hermes", () => managedUpdates(), "right")) : desc(reason);
  }
  async function reviewServiceUpdate(evidence, afterVerified = null) {
    const [overview, fresh] = await Promise.all([api("overview"), api(managedStatusRoute)]);
    Object.assign(data, overview);
    detailCache[managedStatusRoute] = fresh;
    const refusal = serviceUpdateDecision(fresh, overview);
    if (refusal || (evidence?.reference && fresh.reference !== evidence.reference))
      throw Error(refusal || "The protected service changed. Rescan and review the current installation.");
    await preview("Review service update", "managed", {operation: "update", reference: fresh.reference}, afterVerified);
  }
  function serviceUpdateAction(evidence) {
    const reason = serviceUpdateDecision(evidence);
    return reason ? msg(reason, "note") : option("Review service update",
      () => {
        const resume = updateReturn;
        updateReturn = null;
        return reviewServiceUpdate(evidence, resume);
      }, "shield");
  }
  async function reviewApprovalUpdate() {
    const previous = review;
    await managedUpdates(async () => {
      // An update invalidates all earlier plans. Never replay the previous confirmation.
      await backToLaunch();
      const current = detailCache[managedStatusRoute];
      const local = current?.environments?.find(row => row.environment === "local");
      if (!previous || !local || local.paused || current.incident || !current.modelReference ||
          current.environments.some(row => row.running) || installationPending(current)) return;
      const reconnect = previous.plan.operation === "model-reconnect";
      if (!!local.modelConfigured !== reconnect) return;
      const {listener} = await api("models");
      if (!["independent", "managed"].includes(listener?.state) || !canReviewLlmster(listener) || listener.model !== previous.plan.model)
        return reviewSource({modelSource: "llmster"});
      await preview(reconnect ? "Reconnect model" : "Review model access", "managed", {
        operation: previous.plan.operation, environment: "local", reference: current.modelReference,
        modelVendor: "llmster", model: listener.model,
      });
    });

  }

  function incompatibleService() {
    return data.serviceVersion === "incompatible";
  }

  function serviceNotice() {
    return msg("The installed service may be newer or incompatible. Review Checks and use a matching HCM package.", "note") +
      actions(btn("View Checks", go(3), "shield"));
  }

  function approvalNotice(service) {
    if (incompatibleService() || service === "incompatible") return serviceNotice();
    const message = {
      legacy: "Your installed service uses the older confirmation prompt. Update it to skip typing local for fully reviewed connections.",
      different: "The installed service differs from this HCM build. Review the update or continue with manual confirmation.",
      unverified: "HCM could not verify the model approval capability. Check the service or continue with supported manual confirmation.",
    }[service];
    return message ? '<section class="hc-approval-notice"><strong>Local model approval</strong><p>' +
      esc(message) + "</p>" + (serviceUpdateDecision(detailCache[managedStatusRoute]) ?
        msg(serviceUpdateDecision(detailCache[managedStatusRoute]), "note") :
        actions(btn("Go to Managed Hermes", reviewApprovalUpdate, "shield"))) + "</section>" : "";
  }

  // Uninstall, reinstall and update recovery. Protected records come from the
  // running service, or from an owner-approved terminal check when it is absent.
  let recoveryRecords = null, archivePage = 0;
  const needsRescan = () => recoveryRecords?.state === "needs-refresh";
  const recoveryPending = () => needsRescan() || recoveryRecords?.state === "needs-check";
  const recoveryAction = variant => needsRescan() ? variant("Rescan", scan, "scan") : checkRecords(variant);
  const when = seconds => seconds ? new Date(seconds * 1000).toLocaleString() : "Date unknown";
  const megabytes = bytes => Number.isFinite(bytes) ? (bytes / 1e6).toLocaleString(undefined, { maximumFractionDigits: 1 }) + " MB" : "Size unknown";

  const uninstallUpdateNote = "This older service cannot uninstall with a verified backup. Update it first, then review the uninstall again.";
  const resumeUninstall = () => reviewUninstall(true);

  function removalAction(evidence) {
    if (!evidence.reference) return "";
    if (evidence.capabilities?.includes("uninstall-v1"))
      return btn("Review removal", () => reviewUninstall(), "remove", "hc-btn hc-danger");
    const reason = serviceUpdateDecision(evidence);
    return msg(uninstallUpdateNote, "note") + (reason ? desc(reason) :
      btn("Go to Managed Hermes", () => managedUpdates(resumeUninstall), "right"));
  }

  async function reviewUninstall(afterUpdate = false) {
    const evidence = detailCache[managedStatusRoute] = await api(managedStatusRoute);
    if (evidence.incident) throw Error("Review the security incident in Checks before uninstalling.");
    if (!evidence.reference)
      throw Error("The protected service could not be verified. Open Backup and recovery and check the recovery records.");
    const supported = evidence.capabilities?.includes("uninstall-v1");
    if (afterUpdate && (!supported || !evidence.uninstall?.reference))
      throw Error("The updated service could not verify removal. Rescan and check Backup and recovery.");
    if (!supported) {
      if (tab !== 0 || focus !== "managed") return render();
      await reviewServiceUpdate(evidence, resumeUninstall);
      review.note = uninstallUpdateNote;
      return render();
    }
    if (!evidence.uninstall?.reference)
      throw Error(evidence.uninstall?.problem || "The uninstall could not be verified. Rescan before trying again.");
    await preview("Uninstall managed Hermes", "managed",
      { operation: "remove-managed", reference: evidence.uninstall.reference, removalMode: "backup" });
    review.removal = evidence.uninstall;
    render();
  }

  // First deliberate action. The warning opens with Cancel focused and deletion locked.
  async function warnDelete(operation, reference) {
    const previous = review || { draft: captureFields(), opened };
    const plan = await api("managed/plan", { operation, reference, removalMode: "delete" });
    const { confirmation: token } = await api("managed/confirm-delete", { code: plan.code });
    result = null;
    const warning = review = { label: "Delete Hermes data", route: "managed", plan, token, setup: false,
      draft: previous.draft, opened: previous.opened, deleting: true };
    opened = true;
    render();
    view.querySelector("[data-cancel-delete]")?.focus();
    setTimeout(() => {
      const button = view.querySelector("[data-delete]");
      if (review === warning && button) button.disabled = false;
    }, 700);
  }

  function cancelDelete() {
    void api("managed/confirm-delete", { cancel: true }).catch(() => {});
    cancelReview();
  }

  function deletePanel() {
    return '<section role="alertdialog" aria-labelledby="hc-delete-title" aria-describedby="hc-delete-text">' +
      '<h2 id="hc-delete-title">Delete both Hermes environments?</h2>' +
      `<div id="hc-delete-text" class="hc-note">${esc(review.plan.warnings[0])}</div>` +
      desc("Ubuntu asks for your password in a separate terminal before anything is removed. Close managed Desktop first.") +
      actions(btn("Cancel", cancelDelete, "", "hc-btn hc-primary", "data-cancel-delete"),
        btn("Delete permanently", apply, "remove", "hc-btn hc-danger", "data-delete disabled")) + "</section>";
  }

  function copiesSummary(inventory) {
    const count = (rows, name) => rows.length ? `${rows.length} · latest ${esc(when(rows[0].created))}` : "None";
    const unusable = [...inventory.archives, ...inventory.snapshots].filter(row => !row.compatible).length;
    const dates = [...inventory.archives.map(row => ["ZIP", row]), ...inventory.snapshots.map(row => ["Snapshot", row])];
    return info(["Permanent ZIPs", count(inventory.archives)], ["Private snapshots", count(inventory.snapshots)],
      ...(unusable ? [["Unavailable or incompatible", String(unusable)]] : []),
      ...(inventory.temporary ? [["Temporary update ZIP", String(inventory.temporary)]] : []),
      ...(inventory.unverified ? [["Unrecognized entries", inventory.unverified + " · Count may be incomplete"]] : [])) +
      (dates.length ? fold("All backup dates", '<ul class="hc-transfer-list">' + dates.map(([kind, row]) =>
        `<li><span>${kind} · ${esc(when(row.created))}</span><strong>${kind === "Snapshot" ? "Stored" : row.compatible ? "Available" : esc(row.reason || "Unavailable")}</strong></li>`).join("") + "</ul>") : "");
  }

  function uninstallPanel() {
    const { plan, removal } = review;
    const running = removal.running.map(role => role === "local" ? "Local Hermes" : "Cloud Hermes");
    return back("Back", cancelReview) + heading("Uninstall managed Hermes", "This removes Local and Cloud together. Nothing stops until you approve.") +
      info(["Running now", running.length ? esc(running.join(", ")) + " · Will stop" : "Nothing"],
        ["Removed", "Both runtimes, homes, Cloud Imports, credentials, the Library copy and their earlier versions"],
        ["Kept", "Cloud Library, Local Safe, models, HCM and existing backups"],
        ...(removal.archivedRuntimes ? [["Earlier runtimes", removal.archivedRuntimes + " · Will be removed"]] : [])) +
      section(heading("Existing backups", "These stay in protected storage and can contain credentials.") + copiesSummary(removal)) +
      msg("Close managed Desktop. Ubuntu asks for your password in a separate terminal.", "note") +
      section(heading("Back up, then uninstall", "HCM saves both homes in a new private ZIP and verifies it first. If that fails, nothing is removed. The ZIP keeps saved credentials and is not encrypted.") +
        actions(primary("Uninstall and back up data", apply, "archive"))) +
      section(heading("Delete without a backup", "HCM shows one more warning before deleting.") +
        actions(btn("Uninstall and delete data", () => warnDelete("remove-managed", plan.reference), "remove", "hc-btn hc-danger"))) +
      actions(btn("Cancel", cancelReview));
  }

  const checkRecords = (variant = primary) => variant("Check recovery records", () => preview("Check recovery records", "managed",
    { operation: "inspect-recovery" }, go(3, 1, "protected-recovery")), "shield");

  function restoreFacts() {
    return msg("A full restore replaces both homes, Cloud Library, its Local copy, Local Safe and both dispatch lists. Older credentials can return. HCM saves the current state first.", "note") +
      desc("The installed service and Local model approval stay unchanged. Approve the same Local model and generation settings first, or keep approval off if none was saved. A mismatch returns you to the current data.");
  }

  function backupDetails(evidence, offered) {
    const inventory = [evidence.uninstall, recoveryRecords].find(item =>
      Array.isArray(item?.archives) && Array.isArray(item.snapshots));
    const location = data.locations?.backups;
    const checked = recoveryRecords?.state === "update" && recoveryRecords.saved;
    const list = entries => entries.length ? entries.map(row => desc(row)).join("") : small("None listed");
    return section(heading("Managed backups", "All three kinds include credentials and are not encrypted.") +
      (location ? labelPath("Backup directory", location) : desc("Backup location unavailable. Rescan.")) +
      (!inventory ? msg("Backup list unavailable. " + (evidence.uninstall?.problem || "Check recovery records."), "note") :
        inventory.unverified ? msg("Unverified entries. The count may be incomplete.", "note") : "")) +
      section(heading("Full snapshot", "Created by Back up both environments and before reviewed maintenance. Size not recorded.") +
        restoreFacts() + (inventory ? list(inventory.snapshots.map(row => when(row.created) + " · Stored")) +
          (inventory.snapshots.length > offered ? desc("HCM offers up to 12 snapshots that match this installation.") : "") : "")) +
      section(heading("Uninstall ZIP", "Uninstall and back up data saves both homes only. Restore a compatible ZIP during reinstall after removal.") +
        (inventory ? list(inventory.archives.map(row => when(row.created) + " · " + megabytes(row.size) +
          " · " + (row.compatible ? "Compatible" : row.reason || "Unavailable"))) : "")) +
      section(heading("Temporary update backup", "A service update saves both homes only for recovery after interruption. HCM deletes the ZIP after verification.") +
        (Number.isInteger(inventory?.temporary) ? desc("Temporary copies: " + inventory.temporary) : desc("Count unavailable")) +
        (checked ? desc(when(recoveryRecords.created) + " · " + megabytes(recoveryRecords.size)) : ""));
  }

  function reinstallChoices(records) {
    const review = choice => () => preview("Review reinstall", "managed", { operation: "reinstall", choice, reference: records.reference });
    const size = 10, pages = Math.max(1, Math.ceil(records.archives.length / size));
    archivePage = Math.min(archivePage, pages - 1);
    const rows = records.archives.slice(archivePage * size, (archivePage + 1) * size);
    const turn = step => () => { archivePage += step; render(); };
    const locked = records.reinstallChoice;
    return heading("Reinstall Hermes", locked ? "An earlier reinstall already restored one choice. Finish that reinstall first."
      : "Choose how to start. Cloud Library and Local Safe stay as they are. Dispatch starts off.") +
      desc("Both choices keep Cloud Library, Local Safe, downloaded models and all backups. Approve a Local model again.") +
      '<div class="hc-reinstall">' +
      section(heading("Start fresh", "Create two empty homes. Set up the Cloud provider again.") +
        (!locked || locked === "fresh" ? actions(btn("Review fresh start", review("fresh"), "box")) : desc("Finish the chosen ZIP restore."))) +
      section(heading("Restore from a ZIP", "Restore both homes including settings, profiles, chats, Cloud Imports and credentials. Review the credentials afterwards. The ZIP is kept.") +
        (!records.archives.some(row => row.compatible) ? desc("No compatible ZIP is available.") : "") +
        '<ul class="hc-transfer-list" data-archives>' + rows.map(row =>
          `<li><span>${esc(when(row.created))} · ${esc(megabytes(row.size))}<small> · ID ${esc(row.id.slice(0, 12))}</small></span>` +
          (row.compatible && (!locked || locked === row.id) ? btn("Review ZIP restore", review(row.id), "", "hc-btn", 'aria-label="Review ZIP restore from ' + esc(when(row.created)) + " " + esc(row.id.slice(0, 8)) + '"')
            : `<strong>${esc(row.reason || "Unavailable")}</strong>`) + "</li>").join("") + "</ul>" +
        (pages > 1 ? actions(btn("Newer", turn(-1), "back", "hc-btn", archivePage ? "" : "disabled"),
          small(`Page ${archivePage + 1} of ${pages}`), btn("Older", turn(1), "right", "hc-btn", archivePage < pages - 1 ? "" : "disabled")) : "")) + "</div>" +
      desc("After installation, full snapshots can be restored in Backup and recovery.") + restoreFacts();
  }

  function recordsPanel(records) {
    const { state, reference } = records;
    if (state === "removed" && !records.clientPending) return reinstallChoices(records);
    if (state === "removed") return heading("Finish uninstalling", "Both environments are removed. Only managed Desktop cleanup remains.") +
      actions(records.mode === "delete" ? primary("Finish uninstall", () => warnDelete("resume-removal", reference), "shield")
        : reviewBtn("Finish uninstall", "managed", { operation: "resume-removal", reference, removalMode: "backup" }, "shield"));
    if (state === "removing" || state === "unstarted") {
      const nothing = state === "unstarted";
      return heading("Uninstall interrupted", nothing ? "Nothing was removed. Withdraw the uninstall, then use service repair to restart Hermes."
        : "Hermes stays blocked until the uninstall finishes. Removed data cannot be recovered from here.") +
        (nothing ? "" : info(["Choice", records.mode === "delete" ? "Delete data" : "Saved in a ZIP"], ["Remaining", esc(records.remaining.join(", ") || "Final checks")])) +
        actions(records.mode === "delete" ? btn(nothing ? "Withdraw uninstall" : "Continue and delete data", () => warnDelete("resume-removal", reference), "remove", "hc-btn hc-danger")
          : reviewBtn(nothing ? "Withdraw uninstall" : "Continue uninstall", "managed", { operation: "resume-removal", reference, removalMode: "backup" }, "shield"));
    }
    if (state === "update") return heading("Service update interrupted", records.saved
      ? "Hermes is stopped. The previous version and a private copy of both homes are kept until you decide."
      : "Hermes is stopped. The update did not change the service or your data.") +
      (records.saved ? info(["Private copy", esc(when(records.created))], ["Size", esc(megabytes(records.size))]) : "") +
      actions(reviewBtn(records.saved ? "Restore previous version and data" : "Restart previous service", "managed",
        { operation: "recover-update", reference }, "shield"),
        records.saved ? btn("Cancel update and delete data", () => warnDelete("uninstall-update", reference), "remove", "hc-btn hc-danger") : "");
    if (state === "cleanup") return heading("Update cleanup remains", "The service and data are verified. Only temporary recovery data is left.") +
      actions(reviewBtn("Retry cleanup", "managed", { operation: "recover-update", reference }, "shield"));
    if (state === "maintenance") return heading("Interrupted maintenance", "Review the recorded change before reopening either environment.") +
      actions(reviewBtn("Review interrupted maintenance", "managed", { operation: "recover-transaction" }, "shield"));
    if (state === "incident") return heading("Protection incident", "Review the incident before any other change.") + actions(btn("View Checks", go(3), "shield"));
    if (state === "legacy-removing") return actions(reviewBtn("Review remaining items", "managed", { operation: "resume-removal" }, "shield"));
    if (state === "legacy-removed") return actions(reviewBtn("Review reinstall", "managed", { operation: "reinstall" }, "shield"));
    if (state === "installed") return msg("No interrupted uninstall or update was found.");
    return msg("No managed installation was found.") + dockerGuidance() + actions(protectedSetupAction());
  }

  function previewPanel() {
    const { label, plan, confirmation, setup } = review;
    if (review.deleting) return deletePanel();
    if (review.removal) return uninstallPanel();
    if (plan.action === "apply-reload") return reloadPanel(plan);
    if (providerPlan(plan)) {
      const current = detailCache[managedStatusRoute] || {};
      const environments = current.environments || [];
      const cloud = environments.find(row => row.environment === "cloud");
      const online = plan.operation === "cloud-provider-online";
      const repair = ["blocked", "invalid"].includes(cloud?.providerState);
      if (review.launch) {
        const active = environments.find(row => row.running);
        return back("Agents", () => choose("", false)) + heading("Configure and launch Cloud",
          "Choose a provider in Hermes's own terminal, then HCM opens Cloud once the setup verifies.") +
          info(["Network", "The setup terminal uses the Cloud network for sign-in"],
            ["Stops now", active ? esc(active.environment === "local" ? "Local Hermes · Cloud replaces it" : "Cloud Hermes · Restarts after setup") : "Nothing"],
            ["Then", "Launch Cloud Hermes and its Desktop"], ["No access to", "Local Safe, the Library or Docker"]) +
          deviceSignIn(cloud?.providerDetail) +
          (active ? msg("Save your work first. Opening the terminal stops the running environment.", "note") : "") +
          desc("If setup is cancelled or cannot be verified, Cloud does not launch.") +
          actions(primary("Open terminal and launch", apply, "terminal"), btn("Cancel", () => choose("", false)));
      }
      const update = !cloud?.onlineProviderSetup;
      return back("Agents", () => choose("", false)) + heading(online ? "Online provider sign-in" : "Configure provider",
        online ? "This terminal uses the Cloud network and private Cloud home. It has no access to Local Safe, the Library or Docker." :
          "Use online sign-in for providers that need it. Offline setup can edit settings without an internet connection.") +
        info(["Environment", "Cloud Hermes"], ["Current provider", cloudRouteLabel(cloud?.providerDetail) || cloudProviderLabel(cloud?.providerState)],
          ["Local model access", "LM Studio and llmster denied"]) +
        (online ? deviceSignIn(cloud?.providerDetail) : "") +
        (environments.some(row => row.running) ? msg("Save your work. Opening the terminal stops the active Hermes environment. Launch it again after setup.", "note") : "") +
        (repair ? msg("Repair the Cloud provider offline before signing in.", "note") : "") +
        (update ? msg("Update the protected service for online sign-in and verified setup results.", "note") : "") +
        desc("Read the result in the terminal, then press Enter to close it.") +
        actions(online ? primary("Open online terminal", apply, "terminal") :
          btn("Open offline terminal", apply, "terminal"),
          update && !repair && !serviceUpdateDecision(current) ?
            btn("Go to Managed Hermes", () => managedUpdates(() => retryProvider("cloud-provider")), "right") : "",
          btn("Back to Agents", () => choose("", false)));
    }
    const modelAccess = ["model-bind", "model-reconnect"].includes(plan.operation);
    if (modelAccess && plan.approval) {
      const {service, vendor, authentication} = plan.approval;
      const localOnly = vendor === "llmster" && authentication === "disabled";
      const notice = approvalNotice(service);
      const canLaunch = vendor === "llmster" && service === "current" && plan.model && data.managedDesktop;
      const approve = localOnly ? "Approve local-only access" : notice ? "Approve with existing service" : "Approve model access";
      const guide = vendor === "llmster" ? llmsterAuthentication(localOnly) : "";
      if (localOnly && service !== "current")
        return back("Back", cancelReview) + heading(label, "Update the protected service to approve local-only access.") +
          guide + (incompatibleService() || service === "incompatible" ? serviceNotice() + actions(btn("Cancel", cancelReview)) :
            (serviceUpdateDecision(detailCache[managedStatusRoute]) ? msg(serviceUpdateDecision(detailCache[managedStatusRoute]), "note") :
              actions(primary("Go to Managed Hermes", reviewApprovalUpdate, "shield"))) + actions(btn("Cancel", cancelReview)));
      return back("Back", cancelReview) + heading(label, "Only Local Hermes receives model access.") +
        (plan.approval.listener ? info(["Linux llmster", plan.approval.listener === "managed" ? "Managed by HCM" : "Running independently"],
          ["Address", "127.0.0.1:1234"], ["Model", esc(plan.model || "Verify in terminal")]) : "") +
        guide + notice + '<div class="hc-review">' + planDetails(plan) + "</div>" + approvalSteps(plan) +
        actions(canLaunch ? primary("Approve access and launch", () => {
          review.afterVerified = () => launchApprovedModel(plan);
          return apply();
        }, "play") : "",
        canLaunch ? btn(approve, () => {
          review.afterVerified = backToLaunch;
          return apply();
        }, "shield") : primary(approve, apply, "shield"), btn("Cancel", cancelReview));
    }
    const guidance = modelAccess
      ? "Ubuntu needs your password to save the protected Local connection. Enter your password and dedicated model API token only in the private terminal."
      : plan.windowsCommand
      ? "The Windows command runs separately in PowerShell."
      : plan.diagnostics
        ? "Enter your password only in the separate terminal window. Keep it open until the operation finishes."
        : "Only the reviewed operation will run.";
    const restrictedSetup = review.route === "managed" && (plan.operation === "install" || !plan.operation) &&
      dockerSetupDecision()[0] === "restricted";
    const terminalWords = plan.operation === "repair-service" ? "REPAIR" :
      plan.operation === "recover-transaction" ? "ROLLBACK" :
      plan.operation === "reinstall" && !plan.choice ? "REINSTALL" :
      plan.operation === "resume-removal" && !plan.removalMode ? "REMOVE" : "";
    const terminalPrompt = terminalWords ? msg("If the terminal asks for confirmation, type " + terminalWords + " there.", "note") : "";
    const dockerReview = restrictedSetup ? msg("Ubuntu needs your password for protected verification. Docker Engine 25 / Server API 1.44 or later is required. To check independently, run the command and read the Server API version.", "note") +
      labelPath("Check Docker Server API", "sudo docker --host unix:///run/docker.sock version") : "";
    const recoveryScope = {
      "recover-transaction": [["Recovery", "Interrupted maintenance"], ["Service and data", "Verify before resuming"]],
      "recover-writer": [["Writer", "Paused · Identity check required"], ["File changes", "Blocked until recovery"]],
      backup: [["Includes", "Both homes and three stores"], ["Settings", "Policies and protected state"],
        ["Credentials", "Included, unencrypted"], ["Destination", esc(data.locations?.backups || "Unavailable")]],
      restore: [["Snapshot", esc(plan.backup || "Unknown")],
        ["Saved", esc(when(detailCache[managedStatusRoute]?.backups?.find(row => row.backup === plan.backup)?.created))], ["Credentials", "Included · review required"],
        ["Current data", "A verified pre-restore snapshot is required"]],
      "remove-managed": [["Stop", "Managed gateways and workers"], ["Remove", "Reviewed runtimes, service and client"],
        ["Keep", "Both homes, all stores, backups and recovery records"]],
    }[plan.operation];
    return (
      back("Back", cancelReview) +
      heading(label, "Review changes") + (review.note ? msg(review.note, "note") : "") +
      `<div class="hc-review">${recoveryScope ? info(...recoveryScope) : ""}${plan.operation === "restore" ? restoreFacts() : ""}${dockerReview}${terminalPrompt}${planDetails(plan)}${msg(guidance, plan.diagnostics ? "note" : "info")}${confirmation ? field("Type " + confirmation + " to confirm", "confirmation", "") : ""}</div>` +
      actions(
        btn(modelAccess ? "Approve model access" : setup && plan.diagnostics ? "Continue in terminal" : "Confirm", apply, "check", "hc-btn hc-primary", confirmation ? "disabled" : ""),
        btn("Cancel", cancelReview),
      )
    );
  }
  function reloadPanel({ entry, loaded, warning, effect }) {
    const gpu = entry.gpu === "off" ? 0 : entry.gpu === "max" ? 100 : entry.gpu * 100;
    const overrides = Object.keys(entry.generation || {}).length;
    return '<section class="hc-stack" aria-labelledby="hc-reload-title">' +
      `<h2 id="hc-reload-title">Apply Local settings?</h2>` +
      info(["Model", esc(entry.model)], ["Loaded context → proposed", tokenCount(loaded.context) + " → " + tokenCount(entry.context)],
        ["GPU offload", gpu.toFixed(2) + "%"], ["Parallel predictions", esc(entry.parallel ?? "Default")],
        ["Generation", overrides === 1 ? "1 override pending" : `${overrides} overrides pending`]) +
      msg(effect, "note") + (warning ? desc(warning) : "") +
      actions(primary("Apply and reload", apply, "check"), btn("Save preset only", async () => {
        await preview("Save model preset", "models", { ...entry, action: "save-preset" });
        await apply();
      }, "archive"), btn("Cancel", cancelReview, "", "hc-btn", "data-cancel-reload")) + "</section>";
  }
  function operationPanel(route, plan, setup) {
    const panel = view.querySelector(setup ? ".hc-setup-review" : plan.action === "load-saved" && tab === 1 ?
      ".hc-role-local" : ".hc-detail");
    const title = plan.action === "load-saved" ? "Loading saved model" : providerPlan(plan) ? "Configuring Cloud provider" : plan.approval ? "Approving Local model access" : { desktop: "Installing Hermes Desktop", docker: "Installing Docker",
      prerequisite: "Installing prerequisite", "studio-upgrade": "Updating LM Studio",
      "hcm-update": "Updating HCM", ssh: "Setting up SSH" }[route] ||
      (route === "managed" && plan.removalMode ? "Uninstalling managed Hermes" :
       route === "managed" && plan.operation === "update" ? "Updating the protected service" :
       route === "managed" && plan.operation === "inspect-recovery" ? "Checking recovery records" :
       route === "managed" && [undefined, "install", "reinstall"].includes(plan.operation) ? "Installing managed Hermes" :
       route === "models" && plan.windowsCommand ? "Windows model setup" :
       route === "models" && ["install", "update"].includes(plan.action) ? "Setting up llmster" : "Applying changes");
    view.querySelector(".hc-progress")?.remove();
    panel.setAttribute("aria-label", title);
    panel.innerHTML = `<h2 tabindex="-1">${title}</h2>
      <div class="hc-progress" role="status"></div>
      <progress aria-label="Current step" class="hc-install-meter"></progress>
      <div class="hc-elapsed"></div>` + (plan.operation === "cloud-provider-online" ? deviceSignIn(detailCache[managedStatusRoute]?.environments?.find(row => row.environment === "cloud")?.providerDetail) : "") +
      (plan.approval ? approvalSteps(plan) : desc(plan.diagnostics ?
      "Follow the popup terminal. Enter your password only there and keep it open until setup finishes." :
      "Keep HCM open until this step finishes.")) +
      (plan.windowsCommand ? labelPath("Run in Windows PowerShell", plan.windowsCommand) : "");
    panel.querySelector("h2").focus();
    panel.scrollIntoView({ block: "nearest" });
    const meter = panel.querySelector("progress"), status = panel.querySelector(".hc-progress");
    const started = performance.now();
    function tick() {
      const seconds = Math.floor((performance.now() - started) / 1000);
      panel.querySelector(".hc-elapsed").textContent = `Elapsed ${Math.floor(seconds / 60)}m ${seconds % 60}s`;
    }
    tick();
    const timer = setInterval(tick, 1000);
    function show({message, bytesDone, bytesTotal, completedCount, remainingCount}) {
      let text = message || "Working…";
      if (Number.isFinite(bytesDone)) {
        const mb = n => (n / 1000000).toLocaleString(undefined, { maximumFractionDigits: 1 }) + " MB";
        text += " · " + mb(bytesDone);
        if (bytesTotal > 0 && bytesDone <= bytesTotal) {
          meter.max = bytesTotal;
          meter.value = bytesDone;
          text += " of " + mb(bytesTotal) + " (" + Math.floor(bytesDone * 100 / bytesTotal) + "%)";
        }
      } else meter.removeAttribute("value");
      if (completedCount + remainingCount > 1)
        text += ` · ${completedCount} of ${completedCount + remainingCount} steps completed`;
      if (status.textContent !== text) status.textContent = text;
    }
    return { show, stop: () => clearInterval(timer) };
  }

  async function apply() {
    const active = review;
    if (!active) return;
    const { route, plan, confirmation, setup } = active;
    const typed = val("confirmation");
    if (confirmation && typed !== confirmation) throw Error(`Type ${confirmation} exactly, including spaces and capitalization.`);
    review = null;
    if (setup || (tab === 1 && !active.opened && plan.operation === "model-bind")) opened = false;
    const panel = operationPanel(route, plan, setup);
    try {
      await execute(panel, active, typed);
    } finally {
      panel.stop();
    }
  }

  async function execute(panel, { route, plan, setup, afterVerified, token: deletion }, typed) {
    const retryRoute = afterVerified ? "launch" : plan.operation;
    const changesLifecycle = route === "managed" &&
      [undefined, "install", "reinstall", "resume-removal", "remove-managed", "update", "recover-update",
        "repair-service", "recover-transaction", "uninstall-update", "recheck"].includes(plan.operation);
    const previousRecords = recoveryRecords;
    const command = plan.windowsCommand;
    const backup = plan.operation === "restore" &&
      detailCache[managedStatusRoute]?.backups?.find(entry => entry.backup === plan.backup);
    let response;
    try {
      panel.show({message: plan.approval ? "Checking the reviewed model connection…" :
        plan.diagnostics ? "Opening the terminal…" : "Starting…"});
      // After dispatch even a lost reply can mean the protected records changed.
      if (changesLifecycle) recoveryRecords = { state: "needs-check" };
      response = await api(route + "/apply", {
        code: plan.code,
        id: plan.id,
        confirmation: deletion ? deletion : plan.operation === "cloud-provider-online" ? "cloud-online" : plan.approval?.authentication === "disabled" ? "local-only" : typed,
      });
      while (response.status === "pending") {
        await new Promise((resolve) => setTimeout(resolve, 750));
        response = await api((route.startsWith("agents/") ? "agents" : route) + "/result");
        if (response.status === "pending")
          panel.show(response);
      }
      if (response.status === "verified" && response.recovery) {
        recoveryRecords = response.recovery;
        archivePage = 0;
      } else if (changesLifecycle && response.status === "verified") {
        recoveryRecords = { state: "needs-refresh" };
      }
    } catch (e) {
      if (changesLifecycle && e.beforeLaunch) recoveryRecords = previousRecords;
      result = { status: "failed", message: e.message, loadFailure: plan.action === "load-saved", retryProvider: providerPlan(plan) && retryRoute, reviewModel: plan.approval?.vendor === "llmster" };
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
      loadFailure: plan.action === "load-saved" && response.status !== "verified",
      retryProvider: providerPlan(plan) && response.status !== "verified" && retryRoute,
      reviewModel: plan.approval?.vendor === "llmster" && ["failed", "interrupted"].includes(response.status),
      message,
      command: response.status === "waiting" || response.status === "verified" ? command : null,
      operation: route === "desktop" ? "desktop-install" : plan.operation,
      rejectedBackup: response.failure?.startsWith("backup-") ? plan.backup : null,
      integrity: { "backup-missing": "Required data missing", "backup-changed": "Contents changed" }[response.failure],
      backupCreated: backup?.created,
    };
    if (!providerPlan(plan) && typeof response.remainingCount === "number")
      result.message += ` ${response.completedCount} completed, ${response.remainingCount} remaining.`;
    mode = "";
    instance = 0;
    if (route === "agents/delete" && response.status === "verified") focus = "";
    if (route === "agents/sandbox-prepare" && response.status === "verified") mode = "sandbox";
    if (tab === 1 && response.status === "verified" && (route === "desktop" ||
        route === "managed" && [undefined, "install", "reinstall", "remove-managed", "resume-removal", "uninstall-update", "cloud-provider", "cloud-provider-online"].includes(plan.operation))) {
      opened = false;
      focus = "";
    }
    panel.show({message: "Refreshing local inventory…"});
    try {
      await refreshInventory();
      if (setup && !installationPending(detailCache[managedStatusRoute] || {})) await showSetup("model", false);
      if (providerPlan(plan) && response.status === "verified") {
        const observed = detailCache[managedStatusRoute]?.environments?.find(row => row.environment === "cloud");
        if (!observed?.onlineProviderSetup || observed.providerState !== "configured") {
          result.status = "review required";
          result.message = "Setup result unverified. Cloud provider settings · " + cloudProviderLabel(observed?.providerState);
          result.retryProvider = retryRoute;
        }
      }
    } catch (e) {
      if (providerPlan(plan)) {
        result.status = "review required";
        result.retryProvider = retryRoute;
      }
      if (result.status === "verified" && afterVerified) result.status = "review required";
      result.message += " Inventory refresh failed. Rescan before repeating the operation. " + e.message;
    }
    render();
    // A provider result can be downgraded by the refresh above. Continue only on the final result.
    if (response.status === "verified" && result.status === "verified" && afterVerified) await afterVerified(response);
  }

  const catalog = {
    managed: ["Managed Hermes", "shield", "accent", "Protected gateways, client and service"],
    hermes: ["Hermes Agent", "hermes", "accent", "Runtime & command line"],
    gateway: ["Hermes Gateway", "gateway", "blue", "Optional messaging service"],
    desktop: ["Hermes Desktop", "monitor", "purple", "Optional Linux graphical interface"],
    windesktop: ["Hermes Desktop", "monitor", "purple", "Independent Windows application"],
    studio: ["LM Studio", "wave", "purple", "Desktop inference"],
    llm: ["llmster", "server", "accent", "Headless inference"],
    winllm: ["llmster", "server", "blue", "Windows inference"],
    docker: ["Docker Engine", "docker", "blue", "Linux containers"],
    image: ["Hermes sandbox", "box", "accent", "Docker image"],
    libatomic: ["libatomic1", "layers", "blue", "Runtime library"],
    compiler: ["build-essential", "terminal", "purple", "Compiler toolchain"],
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
    ["Managed Hermes", "Protected gateways and service", "shield", "accent", ["managed", "desktop"]],
    ["Independent Hermes", "Existing installations", "hermes", "accent", ["hermes", "gateway", "windesktop"]],
    ["LM Studio & llmster", "Local inference", "wave", "purple", ["studio", "llm", "winllm", "units"]],
    ["Docker & sandbox", "Agent isolation", "docker", "blue", ["docker", "image", "group"]],
  ];
  const isWindows = (id) => data.wsl && ["studio", "windesktop", "winllm", "helper"].includes(id);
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
          (id) => id === "group" || id === "managed" || (data.parts[id] && (id !== "windesktop" || data.wsl)),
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
  function dockerSetupDecision() {
    const docker = data.parts.docker || {};
    const failed = [];
    if (["unknown", "invalid"].includes(docker.snapState)) failed.push("Snap (snap list)");
    if (Object.values(docker.packageStates || {}).some(state => ["unknown", "invalid"].includes(state))) failed.push("Ubuntu packages (dpkg --audit)");
    const remedies = [];
    for (const [name, state] of Object.entries(docker.packageStates || {})) {
      if (["half-installed", "half-configured", "unpacked", "triggers-awaited", "triggers-pending"].includes(state))
        remedies.push(name + " is " + state + ". Inspect unfinished packages with dpkg --audit.");
    }
    if (docker.socketState === "invalid")
      remedies.push("The local socket /run/docker.sock is invalid. Check the Docker service or integration.");
    if (failed.length || remedies.length) {
      const ready = !remedies.length && docker.inspectionFailureOnly === true && docker.socketState === "valid" &&
        docker.version && docker.compatibility === "Meets API baseline";
      if (failed.length) remedies.unshift("Could not verify " + failed.join(" and ") + ". Check the listed tools.");
      return [ready ? "ready" : "blocked", remedies.join(" ") + " Scan again."];
    }
    if (docker.absence === "unverified")
      return ["blocked", "Check Docker package, socket and integration status, then scan again."];
    if (docker.version && docker.compatibility === "Below API baseline")
      return ["blocked", "Docker Server API " + (docker.engineApi || "unknown") + " is below the minimum of 1.44. Check Docker before continuing."];
    if (docker.version && docker.socketState === "valid" && docker.compatibility === "Meets API baseline") return ["ready", ""];
    if (docker.absence === "absent" && ["Not installed", "Not detected"].includes(docker.status))
      return ["install", "Install Docker before setting up managed Hermes."];
    if (docker.absence === "docker-io-residue") return ["residue", "Ubuntu still lists saved configuration for docker.io."];
    if (docker.absence === "socket") return ["blocked", "Check systemctl status docker and Docker Desktop integration. If the socket is a confirmed remnant, restart Ubuntu and check again."];
    if (docker.absence === "residue") {
      const packages = Object.entries(docker.packageStates || {}).filter(([, state]) => state === "config-files").map(([name]) => name);
      return ["blocked", "Check the saved package configuration for " + packages.join(", ") + " and any Docker integration, then scan again."];
    }
    const installed = docker.snapState === "installed" || ["docker.io", "docker-ce"].some(
      name => docker.packageStates?.[name] === "installed");
    if (docker.connection === "restricted" && docker.socketState === "valid" &&
        docker.paths?.some(path => path.endsWith("/docker")) &&
        Object.values(docker.packageStates || {}).includes("installed"))
      return ["restricted", "Unverified from this account. Protected setup checks the local Docker service before making changes."];
    if (!installed && docker.paths?.length)
      return ["blocked", "Docker Engine is unverified. Check the installation or integration providing " +
        docker.paths.join(", ") + " and scan again."];
    if (installed && docker.socketState === "absent" && docker.connection === "unreachable")
      return ["blocked", "Docker Engine is unreachable. Check systemctl status docker and scan again."];
    return ["blocked", "Docker presence or Server API could not be verified. Check the package and service status and scan again."];
  }
  function dockerGuidance(decision = dockerSetupDecision()) {
    const [state, reason] = decision;
    return (reason ? msg(reason, state === "ready" ? "info" : "note") : "") +
      (state === "residue" ? msg("Purging can delete Docker configuration and data. Back up anything you need first. Check again before running this yourself in Ubuntu. Stop if Docker has been installed again, APT proposes other changes or you are unsure your data is safe. Check again after manual cleanup.", "note") +
        labelPath("Run manually in Ubuntu", "sudo apt-get purge docker.io") : "");
  }
  function freshDockerAction() {
    const [state] = dockerSetupDecision();
    if (state === "install") return reviewBtn("Review Docker installation", "docker", {}, "shield");
    if (state === "ready" || state === "restricted")
      return reviewBtn("Review installation", "managed", {}, "shield");
    return btn("Check again", scan, "scan");
  }
  function protectedSetupAction() {
    if (data.managedInstallation === "Review required") return checkRecords();
    if (data.managedServiceInstalled || data.managedInstallation === "Incomplete")
      return reviewBtn("Review protected setup", "managed", {}, "shield");
    if (!data.clientIsolation || data.x11IsolationRequired || (data.wsl && data.desktopDisplay === "unavailable"))
      return btn("Review Setup prerequisites", go(1), "shield");
    return freshDockerAction();
  }
  function installEligibility(id) {
    if (["desktop", "windesktop", "hermes", "gateway", "image"].includes(id)) return "none";
    if (id === "docker") return dockerSetupDecision()[0] === "install" ? "install" : "none";
    const presence = data.parts[id].status;
    if (presence === "Unknown") return "rescan";
    if (!["Not detected", "Not installed"].includes(presence)) return "none";
    if (id === "units") return "none";
    return "install";
  }
  function install(id) {
    if (installEligibility(id) !== "install") return;
    const path = {
      llm: ["models", { action: "install", source: modelSource() }],
      winllm: ["models", { action: "install", source: "windows-llmster" }],
      docker: ["docker", {}],
      libatomic: ["prerequisite", { kind: id }],
      compiler: ["prerequisite", { kind: id }],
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
    if (data.wsl || !["studio", "llm"].includes(id)) return "";
    const part = data.parts[id], release = part.release;
    if (part.status !== "Installed" || release?.status !== "Newer version available" || !release.latest || release.upgradeReason) return "";
    const targetVersion = release.latest;
    if (id === "studio")
      return reviewBtn("Upgrade to " + targetVersion, "studio-upgrade", { targetVersion }, "update");
    return reviewBtn("Upgrade to " + targetVersion, "models", { action: "update", source: "native", targetVersion }, "update");
  }

  function releaseGuide(id) {

    const guides = {
      studio: ["Official LM Studio download", "https://lmstudio.ai/download"],
      llm: ["Official llmster upgrade instructions", "https://lmstudio.ai/docs/cli/daemon/daemon-update"],
    };
    return Object.hasOwn(guides, id) ? `<p>${link(...guides[id])}</p>` : "";
  }

  function choiceGroup(title, ...items) {
    return items.some(Boolean) ? section("<h3>" + esc(title) + "</h3>" + options(...items)) : "";
  }

  function managedVersions(evidence) {
    const desktop = data.parts.desktop?.officialRelease;
    const available = release => esc(release ? release.latest || "Unavailable" : "Not checked");
    const download = release => release?.latest && release.url?.startsWith("https://") ? link("Official download", release.url) : "";
    const part = (name, installed, latest, location, source = "") =>
      section("<h3>" + name + "</h3>" + info(["Installed", esc(installed || "Unknown")], ["Available", latest]) +
        (location ? labelPath(name + " location", location) : desc("Location unavailable")) + source);
    return part("Hermes Agent", evidence.agentVersion,
      (managedAgentRelease?.latest ? "Latest upstream release · comparison only · " : "") +
      available(managedAgentRelease), evidence.image, desc("HCM keeps its approved version.")) +
      part("Protected service", ({current: "Matches this HCM", different: "Differs from this HCM",
        incompatible: "Incompatible"})[data.serviceVersion] || "Unverified",
        "Included with HCM " + esc(data.appVersion || "Unknown"), data.locations?.service) +
      part("Hermes Desktop", managedDesktopVersion(), available(desktop), data.desktopPath, download(desktop)) +
      part("HCM package", data.appVersion, available(hcmRelease), data.locations?.hcm, download(hcmRelease));
  }

  async function checkManagedVersion(app) {
    let release;
    try {
      release = await api("versions/check", {app});
    } catch {
      release = {latest: null};
    }
    if (app === "hcm") hcmRelease = release;
    else managedAgentRelease = release;
    render();
  }
  function managedDesktopVersion() {
    if (data.desktopPackageStatus === "unverified") return "Unverified · Review Desktop repair";
    return data.desktopVersion || (data.desktopPackageStatus === "absent" ? "Not installed" : "Unknown");
  }
  function managedDesktopLocation() {
    return data.desktopPath ? labelPath("Managed Desktop location", data.desktopPath) : desc("Managed Desktop location is unverified.");
  }
  function componentDetail(id) {
    if (id === "managed") {
      const observed = detailCache[managedStatusRoute] || {};
      const verified = observed.reference && !data.managedRetained && !recoveryPending() && !observed.incident;
      const reason = serviceUpdateDecision(observed);
      const records = recoveryPending() || data.managedRetained || data.managedUpdatePending;
      return heading("Managed Hermes", "One protected installation for Local and Cloud.") +
        managedVersions(observed) +
        (observed.error ? msg("Managed status is unverified. Rescan or check Backup and restore.", "note") : "") +
        (reason ? desc(reason) : "") +
        (hcmRelease?.status === "No update available" && !data.hcmRestartRequired ? desc("HCM is up to date.") : "") +
        choiceGroup("Actions",
          !reason ? serviceUpdateAction(observed) : "",
          verified ? run("Migrate storage", "managed", {operation: "migrate-storage", reference: observed.reference}, "shield") : "",
          verified && observed.migrationImage ? run("Replace containers, same Agent version", "managed",
            {operation: "migrate-image", reference: observed.reference}, "shield") : "",
          !data.hcmRestartRequired && hcmRelease?.status === "Update available" ? run("Update HCM", "hcm-update", {}, "update") : "",
          records ? recoveryAction(btn) : !verified && !observed.incident && !data.managedServiceInstalled ? protectedSetupAction() : "",
          verified ? option("Uninstall both environments", () => reviewUninstall(), "remove", "", false, true) + desc("Removes both homes and the Library copy.") : "") +
        choiceGroup("Check versions", option("Check HCM release", () => checkManagedVersion("hcm"), "scan"),
          verified ? option("Check Agent release", () => checkManagedVersion("managed-agent"), "scan") : "") +
        choiceGroup("Go to", option("Backup and restore", go(3, 1, "protected-recovery"), "archive"),
          option("Open Desktop details", go(0, 0, "desktop"), "monitor"), option("Open Checks", go(3), "shield"),
          verified ? "" : option("Setup", go(1), "box"), verified ? "" : option("Docker", go(0, 0, "docker"), "box"));
    }
    if (["group", "linger", "legacy", "wsl", "connection", "keys", "helper"].includes(id)) return systemDetail(id);
    const p = data.parts[id],
      [name, i, t, sub] = catalog[id],
      installed = p.status === "Installed";
    if (id === "desktop" && (mode === "reset-local" || mode === "reset-cloud")) {
      const environment = mode.slice(6);
      const name = environment === "local" ? "Local" : "Cloud";
      return formHead(`Reset ${name} Desktop settings?`,
        `Close ${name} Desktop first. This clears its appearance, layout and other saved UI preferences. Chats, agent profiles, files and the other environment are unchanged.`) +
        actions(btn("Reset settings", async () => {
          await api("managed/desktop/reset", { environment, confirm: true });
          show("");
          toast(`${name} Desktop settings reset`);
        }, "remove", "hc-btn hc-danger"), btn("Cancel", () => show("")));
    }
    const desktopLabel = () => {
      const comparison = p.officialRelease?.comparison;
      if (data.desktopPackageStatus === "absent") return "Review Desktop installation";
      if (comparison === "Newer version available") return "Review Desktop update";
      if (comparison === "Installed version is newer") return "Review Desktop downgrade";
      if (comparison === "Up to date") return "Review same-version Desktop repair";
      return p.officialRelease ? "Review Desktop repair (version comparison unknown)" : "Review Desktop package";
    };
    if (mode === "remove") return retirement(id);
    if (mode) return guidance(id, mode);
    const eligibility = installEligibility(id);
    const menu = [], checks = [], guides = [], links = [];
    let selector = "";
    if (eligibility === "install") {
      const rows = id === "ssh" ? links : ["studio", "xterm"].includes(id) ? guides : menu;
      rows.push(option("Install", () => install(id), "download"));
    }
    if (eligibility === "rescan") links.push(isWindows(id)
      ? option("Check Windows", go(0, 1, "helper"), "scan") : option("Rescan", scan, "scan"));
    if (id === "desktop" || id === "windesktop") {
      const windows = id === "windesktop";
      checks.push(option(windows ? "Check official Windows release" :
        p.officialRelease ? "Check Linux release again" : "Check official Linux release", async () => {
        try {
          p.officialRelease = await api("versions/check", {app: windows ? "desktop-windows" : "desktop-linux"});
        } catch { p.officialRelease = {latest: null, status: "Unavailable"}; }
        render();
      }, "scan"));
      if (windows) links.push(option("Check Windows", go(0, 1, "helper"), "scan"));
      else {
        const operation = p.officialRelease?.comparison === "Newer version available" ? "update" :
          data.desktopPackageStatus === "absent" ? "install" : "repair";
        menu.push(run(desktopLabel(), "desktop", {operation}, "download"), localAppImageButton(),
          ...["Local", "Cloud"].map(role => option("Reset " + role + " Desktop settings",
            () => show("reset-" + role.toLowerCase()), "remove", "Clears saved preferences", false, true)));
      }
    } else if (id === "docker") {
      if (installed) links.push(option("View sandbox image", go(0, 0, "image"), "box"));
      links.push(option("Group membership", go(0, 0, "group"), "people"));
      menu.push(option("Check again", scan, "scan"));
    } else if (id === "units") {
      const stop = p.runtime === "active" || p.timer === "active";
      if (p.llmsterListening && !stop) links.push(option("Review source", () => reviewSource({modelSource: "llmster"}), "sliders"));
      else if (data.source === modelSource())
        menu.push(run(stop ? "Stop service" : "Start service", "models", {action: stop ? "stop" : "start"}, stop ? "stop" : "play"));
      links.push(option("View source", go(2, 0, modelSource()), "cpu"), option("User linger", go(0, 1, "linger"), "clock"));
      if (installed || stop) menu.push(maintenance("Uninstall", "remove-model-units", {}, "remove", "Keep the runtime and downloaded models", true));
    } else if (id === "hermes" || id === "gateway") {
      const launchers = data.assets.hermes;
      if (id === "hermes") {
        if (data.assets.retiredFiles?.length) menu.push(maintenance("Remove verified legacy helpers", "retire-copies", {}, "remove", "", true));
        if (launchers.length > 1) selector = select("Installation", "launcher", launchers.map(a => a.launcher), launchers[instance]?.launcher);
      } else {
        links.push(option("User linger", go(0, 1, "linger"), "clock"),
          option("System gateways", go(0, 1, "legacy"), "server"), option("Hermes Agent details", go(0, 0, "hermes"), "hermes"));
      }
      if (id === "hermes" ? launchers.length : data.assets.userGateways.length)
        menu.push(option("Uninstall", () => show("remove"), "remove", "Review selected assets", false, true));
    } else if (["libatomic", "compiler"].includes(id)) {
      if (installed) menu.push(run("Uninstall", "prerequisite", {kind: "remove-" + id}, "remove", "Remove the selected package only", true));
    } else if (id === "ssh") {
      if (installed) links.push(option("Uninstall", go(0, 1, "connection"), "remove", "Review SSH configuration and package"));
    } else if (["llm", "winllm", "studio"].includes(id) && (installed || p.sharedOnly)) {
      links.push(id === "studio" && !data.wsl ? link("Vendor documentation", "https://lmstudio.ai/docs") :
        option("Model source", go(2, 0, id === "studio" ? "windows-lmstudio" : id === "winllm" ? "windows-llmster" : modelSource()), "cpu"));
    }
    if (["studio", "llm", "winllm", "xterm", "desktop", "image"].includes(id))
      guides.push(option(id === "desktop" ? "Remove an independent build" : "Uninstall", () => show("Uninstall"), "remove", "Guided steps"));
    const rows = [
      ["Installation", status(id === "desktop" && data.desktopPackageStatus === "installed" ? "Installed" : p.status)],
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
      rows.push(["Configured source", esc(sourceName(data.source))]);
    }
    if (p.version) rows.push(["Version", esc(p.version)]);
    rows.push(...packageRows(p));
    const canCheck = installed && !data.wsl && ["studio", "llm"].includes(id);
    if (canCheck) {
      const version = p.newestInstalledVersion;
      rows.push(["Newest installed version", esc(version || "Unknown")]);
      if (p.release) rows.push(["Latest stable", esc(p.release.latest || "Unavailable")]);
      rows.push(["Update availability", esc(p.release?.status || "Not checked")]);
      if (p.release?.status === "Check unavailable")
        rows.push(["Next step", "Check your internet connection and repeat the update check."]);
      if (["Comparison unavailable", "Installed version unknown"].includes(p.release?.status))
        rows.push(["Next step", "Check the version in the installed application, then rescan."]);
      menu.push(releaseAction(id));
      checks.push(option(p.release ? "Check again" : "Check for updates", async () => {
        p.release = await api("versions/check", { app: id, installed: version });
        render();
      }, "scan"));
    }
    if (id === "desktop") {
      rows.push(["Managed Desktop version", esc(managedDesktopVersion())]);
      rows.push(["Official Linux release", esc(p.officialRelease ? p.officialRelease.latest || "Unavailable" : "Not checked")]);
      if (p.officialRelease?.architecture) rows.push(["Architecture", esc(p.officialRelease.architecture)]);
      if (p.officialRelease?.comparison)
        rows.push(["Version comparison", esc(p.officialRelease.comparison)]);
      rows.push(["Managed client", esc(p.officialRelease?.status || "Package verification required.")]);
    } else if (id === "windesktop") {
      rows.push(["Observed Windows package", p.desktopPackages?.map(item => esc(item.version) + " · " + esc(item.architecture)).join(", ") || "Not verified"]);
      rows.push(["Official Windows release", esc(p.officialRelease ? p.officialRelease.latest || "Unavailable" : "Not checked")]);
      rows.push(["Managed launch", "Independent only. Managed Desktop runs through WSLg."]);
    }
    if (id === "docker") {
      if (!p.version) rows.push(["Engine version", "Unknown"]);
      rows.push(["Engine connection", p.version ? "Available" : "Unavailable"],
        ["Server API", esc(p.engineApi || "Unknown")],
        ["HCM compatibility (API 1.44+)", esc(p.compatibility || "Cannot verify")]);
      if (data.assets.docker.length) rows.push(["Packages", esc(data.assets.docker.join(", "))]);
      const counts = p.containerCounts;
      rows.push(["Active containers · local engine", Number.isInteger(counts?.active) && counts.active >= 0 ? String(counts.active) : "Unavailable"],
        ["Inactive containers · local engine", Number.isInteger(counts?.inactive) && counts.inactive >= 0 ? String(counts.inactive) : "Unavailable"]);

    }
    let note = id === "docker" ? dockerGuidance() : "";
    if (p.sharedOnly)
      note = msg("Only the shared lms command was found. Check the LM Studio or llmster installation, then rescan.", "note");
    else if (eligibility === "rescan" && !isWindows(id))
      note = msg("Installation presence could not be confirmed. Rescan before installing.", "note");
    if (isWindows(id)) note = msg(data.windows, "info");
    if (id === "hermes")
      note += msg(
        "Prepare the protected Cloud and Local runtimes from Agents. Independent host installations appear here for reviewed removal.",
      );
    if (p.release?.upgradeReason) note += msg(p.release.upgradeReason, "note");
    if (id === "llm" && p.installations?.length > 1)
      note += msg("Multiple llmster runtimes were detected. HCM does not assume it owns those copies or remove them automatically.", "note");
    if (id === "studio" && p.installations?.some((copy) => copy.trashEligible) && p.runtime !== "stopped")
      note += msg("Close LM Studio and rescan to move individual AppImages to Trash. HCM must be able to verify it is stopped.", "note");
    if (id === "studio" || id === "llm" || id === "winllm")
      note += msg(
        "Choose one server for local inference. Cloud providers need neither." +
          (!data.wsl ? " Tune models loaded in LM Studio there. Configure the managed llmster service in Inference." : ""),
      );
    if (id === "docker" || id === "image") {
      note +=
        msg("Docker and the Hermes sandbox enforce which workspace folders agents can read and write.") +
        actions(btn("Agent environments", go(1, 0, "cloud"), "people", "hc-link"));
    }
    if (id === "image")
      note += msg("Image refresh is separate from upgrading Docker Engine. Detection requires access to the local engine.");
    if (id === "desktop") note += msg("Locations below identify the desktop build. Updating Hermes Agent source does not verify that this build has been refreshed.");
    if (p.versionSource === "APT local package lists") note += msg("Local package lists may be stale. Rescan does not refresh them.");
    if (id === "xterm" && !installed)
      note = msg("HCM needs xterm for the sudo prompt. In an Ubuntu terminal run sudo apt install xterm, then rescan.", "note");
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
    if (id === "desktop") locations = managedDesktopLocation() + (locations ? small("Independent installations") + locations : "");
    if (!p.installations && p.paths.length > 4) locations = fold("View all " + p.paths.length + " paths", locations);
    return (
      heading(name, sub) +
      section(info(...rows)) + note + selector +
      choiceGroup("Actions", ...menu) + choiceGroup("Check versions", ...checks) +
      choiceGroup("Guides", ...guides) + releaseGuide(id) + choiceGroup("Go to", ...links) +
      (["studio", "llm", "units"].includes(id) ? inferenceObservations() : "") +
      (locations ? section(locations) : desc("No verified location in the supported install paths."))
    );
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
      return heading("Docker", "Manage installed components.") + actions(btn("Docker details", () => show(), "box"));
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
      return heading("Docker", "Manage installed components.") + actions(btn("Docker details", () => show(), "box"));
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
      back("Back", () => show()) +
      heading(verb + " " + catalog[id][0], "Guided steps") +
      msg(text) +
      paths(p.paths) +
      extra +
      actions(url ? link("Open vendor site", url) : "", btn("Rescan", scan, "scan"))
    );
  }

  let managedAgentRelease, hcmRelease;
  function roleHeading(role, name) {
    const bits = data.desktopMark;
    const mark = /^[01]{1024}$/.test(bits) ?
      '<svg width="28" height="28" viewBox="0 0 32 32" fill="currentColor" aria-hidden="true"><path d="' +
        [...bits].map((bit, i) => bit === "1" ? "M" + i % 32 + " " + Math.floor(i / 32) + "h1v1h-1z" : "").join("") +
        '"/></svg>' : symbol(role === "local" ? "lock" : "cloud", role === "local" ? "accent" : "blue");
    return '<div class="hc-row hc-identity-' + role + '">' + mark + '<h2>' + esc(name) + '</h2></div>';
  }

  function documentPath(role, record, name) {
    if (!record?.assigned?.includes(name)) return name + " · Folder assignment pending or unverified";
    return role === "cloud" ? "Read/write /library/files/" + name + "/ · No Safe access" :
      "Read/write /safe/files/" + name + "/ · Read-only /copy/current/" + name + "/ when published";
  }

  const managedStatusRoute = "files/status?store=library&path=";
  const cloudProviderLabel = (status) => ({
    absent: "None configured", configured: "Configured", blocked: "Prohibited route",
    invalid: "Could not verify settings", unreachable: "Unreachable",
  })[status] || "Unknown";
  const cloudRouteLabel = (detail) => ({
    codex_saved: "OpenAI Codex", codex_signin: "OpenAI Codex", codex_unknown: "OpenAI Codex",
    ollama: "Ollama", fallback: "Fallback provider", auxiliary: "Auxiliary provider", model: "Model settings",
    custom: "Custom provider settings", environment: "Environment override", settings: "Provider settings",
  })[detail];
  const desktopLaunches = new Map();
  let desktopProblem = null;
  let switchReview = null;
  let stopReview = null;
  let checkingDesktop = false;

  async function checkDesktopClosure() {
    const evidence = detailCache[managedStatusRoute];
    const current = () => tab === 1 && !document.hidden && !opened && !busy && !review &&
      !switchReview && !stopReview && !desktopLaunches.size && detailCache[managedStatusRoute] === evidence &&
      view.querySelector(".hc-role-cards");
    if (checkingDesktop || !current()) return;
    const role = evidence?.environments?.find(row => row.desktopConnected)?.environment;
    if (!role) return;
    checkingDesktop = true;
    try {
      const session = await api("managed/desktop/" + role).catch(() => null);
      if (!current() || !["closed", "failed"].includes(session?.status)) return;
      const fresh = await api(managedStatusRoute).catch(() => null);
      if (current() && fresh?.environments?.some(row => row.environment === role && row.desktopConnected === false)) {
        detailCache[managedStatusRoute] = fresh;
        render();
      }
    } finally {
      checkingDesktop = false;
    }
  }
  setInterval(checkDesktopClosure, 3000);
  window.addEventListener("focus", checkDesktopClosure);
  document.addEventListener("visibilitychange", checkDesktopClosure);

  function sourceKey(vendor) {
    return vendor === "lmstudio" ? "native-lmstudio" : vendor === "llmster" ? modelSource() : vendor;
  }

  function sourceName(key) {
    const names = {
      native: "llmster (Ubuntu)", wsl: "llmster (WSL Ubuntu)", "native-lmstudio": "LM Studio (Ubuntu)",
      "windows-lmstudio": "LM Studio (Windows)", "windows-llmster": "llmster (Windows)",
      unconfigured: "Not configured",
    };
    return Object.hasOwn(names, key) ? names[key] : "Unknown";
  }

  async function reviewSource(record = {}) {
    delete detailCache.models;
    const source = sourceKey(record.modelSource) || data.source;
    await move(2, 0, source && source !== "unconfigured" ? source : modelSource());
    view.querySelector("[data-local-access] button")?.focus();
  }

  async function backToLaunch() {
    delete detailCache[managedStatusRoute];
    setupStep = "";
    await move(1);
  }

  async function reviewCloudStop(returnTo) {
    await backToLaunch();
    const evidence = detailCache[managedStatusRoute];
    const cloud = evidence?.environments?.find(row => row.environment === "cloud");
    if (!cloud?.running) return returnTo();
    if (!cloud.stopReference || cloud.paused || evidence.incident) return move(1, 0, "cloud");
    stopReview = {role: "cloud", reference: cloud.stopReference, returnTo};
    render();

  }

  function reconnectVendor(record) {
    // Preserve the vendor choice only. The terminal must establish fresh process and model evidence.
    return ["llmster", "lmstudio", "windows-lmstudio", "windows-llmster"].includes(record?.modelSource)
      ? record.modelSource : undefined;
  }

  function localAccess(evidence, vendor, onCard) {
    const local = evidence?.environments?.find(row => row.environment === "local");
    const cloud = evidence?.environments?.find(row => row.environment === "cloud");
    const source = detailCache.models;
    const saved = source?.settings;
    const here = vendor === "llmster";
    const running = ["independent", "managed"].includes(source?.listener?.state);
    const listener = here ? source?.listener : null;
    const disabled = listener?.authentication === "disabled";
    const observed = here && running;
    const configured = local?.modelConfigured;
    // Only observations of the approved source can invalidate its recorded approval.
    const approved = local?.modelSource === "llmster" && running ? source.listener : null;
    const mismatch = approved && ((approved.model && approved.model !== local.model) ||
      (["required", "disabled"].includes(approved.authentication) &&
       (approved.authentication === "disabled") !== !!local.modelLocalOnly));
    const changed = configured && (vendor !== local.modelSource || mismatch);
    const reconnect = local?.reconnectRequired || changed;
    const ready = local?.actionReference && !reconnect && (!cloud?.running || local.switchReference);
    const preset = saved?.source === sourceKey(vendor) && !!saved.model;
    const model = listener?.model;
    const facts = info(
      ["Saved settings", esc(!saved ? "Unverified" : !saved.model ? "None saved" :
        !preset ? "Saved for another source" : saved.model + (saved.context ? " · " + tokenCount(saved.context) : ""))],
      ["Model server", esc(!here ? "Checked when connecting" : observed ?
        (listener.state === "managed" ? "Managed by HCM" : "Running independently") +
        " · " + (model || (listener.loadedCount === 0 ? "no model loaded" : "Unverified")) +
        (listener.context ? " · " + tokenCount(listener.context) : "") +
        (disabled ? " · Disabled authentication" : listener.authentication === "required" ? " · Token required" : "") :
        listener?.state === "conflict" ? "Port conflict" : listener?.state === "stopped" ? "Stopped" : "Unverified")],
      ["Approval", esc(!local ? "Unverified" : !configured ? "Not approved" :
        (local.reconnectRequired || mismatch ? "Reconnect needed" : "Model access approved") +
        " · " + sourceName(sourceKey(local.modelSource)) + " · " + (local.model || "Unknown") + (local.modelLocalOnly ? " · local-only" : " · token"))]);
    const showSource = () => reviewSource({modelSource: vendor});
    const resume = onCard ? backToLaunch : showSource;
    const action = (name, fn, iconName = "shield") => actions(btn(name, fn, iconName, "hc-btn hc-primary hc-role-launch"));
    const reason = text => desc(text) + (onCard ? actions(btn("Rescan", scan, "scan")) : "");
    const launch = async () => {
      if (!onCard) {
        await backToLaunch();
        const fresh = detailCache[managedStatusRoute];
        const row = fresh?.environments?.find(item => item.environment === "local");
        if (!row || row.actionReference !== local.actionReference || row.switchReference !== local.switchReference ||
            fresh.incident || installationPending(fresh)) return toast("Launch conditions changed. Check Agents.");
      }
      finishSetupLaunch("local", local);
    };
    let needsSource = false;
    function next() {
      if (desktopLaunches.size || review || stopReview) return desc("Session review or launch in progress.");
      if (evidence?.incident) return action("Review incident", go(3, 0, "protected"));
      if (!local || !cloud) return reason("Unverified. Check the protected service.");
      if (local.paused) return pausedActions(local);
      if (local.running) return sessionControls(evidence, local);
      if (local.launchReason?.includes("migration")) return launchExplanation(local.launchReason);
      if (here && preset && listener?.state === "stopped") return action("Start source", () =>
        preview("Start source", "models", {action: "start"}, reviewModelChanges), "start");
      if (here && canLoadSaved(source)) return loadSummary(source) +
        action("Load saved model", () => loadSavedModel(source), "play") +
        (!onCard ? btn("Review model loading", () => show("model-loading"), "sliders") : "");
      if (here && !ready && (!observed || !canReviewLlmster(listener))) {
        needsSource = true;
        const problem = listener?.loadedCount !== undefined ? "Load exactly one language model in llmster." :
          disabled ? "The two model APIs could not verify the same loaded language model." :
          observed ? "Cannot verify both model APIs. Check authentication." : "Review the llmster listener and loaded model.";
        return desc(problem) + (onCard ? action("Review source", showSource) :
          listener?.loadedCount === 0 ? action("Review model loading", () => show("model-loading")) : "");
      }
      if (!ready && disabled && data.serviceVersion !== "current") {
        const refusal = serviceUpdateDecision(evidence);
        return refusal ? reason(refusal) : action("Go to Managed Hermes", () => managedUpdates(backToLaunch));
      }
      if (evidence.modelEnvironment === "cloud") {
        if (!evidence.modelReference || cloud.paused) return reason("Cannot withdraw the former Cloud binding.");
        return desc("Withdraw the former Cloud binding. Ubuntu will ask for your password.") +
          action("Review model stop", () => preview("Review model stop", "managed", {
            operation: "model-stop", environment: "cloud", reference: evidence.modelReference}));
      }
      if (ready) return action(local.switchReference ? "Review switch to Local" : "Launch Local Hermes", launch, "play");
      if (configured && !reconnect) return reason(local.launchReason || "Launch unavailable.");
      if (!evidence.modelReference) return reason("Model approval reference unavailable.");
      if (cloud.running) return cloud.stopReference && !cloud.paused ?
        action("Review stopping Cloud", () => reviewCloudStop(resume)) : reason("Cloud cannot be stopped here.");
      const label = reconnect ? (here ? "Reconnect model" : "Reconnect Local Hermes") : "Review model access";
      const previewAccess = () => {
        if (onCard && reconnect && local.reconnectRequired && !changed) return reviewLocalReconnect(evidence);
        return preview(label, "managed", {operation: reconnect ? "model-reconnect" : "model-bind",
          environment: "local", reference: evidence.modelReference, modelVendor: vendor, model}, onCard ? null : backToLaunch);
      };
      return approvalSteps({model, approval: {vendor, service: observed && model ? data.serviceVersion : null,
        authentication: listener?.authentication}}, true) + action(label, previewAccess) +
        (local.reconnectRequired && !changed && local.actionReference ? btn("Retry launch", launch, "play") : "");
    }
    const step = next();
    return facts + step + (onCard && !needsSource && !desktopLaunches.size && !review && !stopReview ?
      btn("Review source", showSource, "sliders", "hc-link") : "") +
      (!onCard && observed && !ready ? llmsterAuthentication(disabled) : "");
  }

  function pausedActions(row) {
    return desc("Recovery required. The private terminal asks for your Ubuntu password.") + actions(row.pausedWriterReference ? reviewBtn("Review paused writer", "managed", {
      operation: "recover-writer", reference: row.pausedWriterReference, environment: row.environment}, "shield") : "",
      btn("Backup and recovery", go(3, 1, "protected-recovery"), "shield"));
  }

  function reviewLocalReconnect(evidence) {
    const label = "Reconnect and launch Local Hermes";
    return preview(label, "managed", {
      modelVendor: reconnectVendor(evidence.environments.find(row => row.environment === "local")),
      operation: "model-reconnect", environment: "local", reference: evidence.modelReference,
    }, async () => {
      const local = detailCache[sectionRoute()]?.environments?.find(record => record.environment === "local");
      if (local?.actionReference && !local.switchReference && data.managedDesktop) finishSetupLaunch("local", local);
    });
  }

  function openManagedDesktop(role, evidence = {}, switched = false) {
    if (desktopLaunches.size) return;
    if (evidence.switchFrom && !evidence.switchReference) return toast("Rescan before switching environments.");
    if (evidence.switchReference && !switched) {
      switchReview = { role, evidence, trigger: document.activeElement?.textContent.trim() };
      render();
      return;
    }
    switchReview = null;
    desktopProblem = null;
    desktopLaunches.set(role, "Checking the reviewed environment.");
    render();
    void connectManagedDesktop(role, evidence, switched);
  }

  function desktopProgress(role, message) {
    if (desktopLaunches.get(role) === message) return;
    desktopLaunches.set(role, message);
    const status = view.querySelector(`[data-desktop-progress="${role}"]`);
    if (status) status.textContent = message;
  }

  async function connectManagedDesktop(role, evidence, switched) {
    try {
      const started = await api("managed/desktop", {
        environment: role,
        ...(evidence.actionReference ? { actionReference: evidence.actionReference } : {}),
        ...(switched ? { switchReference: evidence.switchReference } : {}),
      });
      if (started.status === "already-open") {
        toast("Desktop is already open for " + (role === "local" ? "Local" : "Cloud") + " Hermes.");
        return;
      }
      desktopProgress(role, "Launch requested. Waiting for the managed gateway.");
      const deadline = Date.now() + 180000;
      while (Date.now() < deadline) {
        const { status } = await api("managed/desktop/" + role);
        if (status === "connected") {
          toast("Hermes Desktop connected to " + (role === "local" ? "Local" : "Cloud") + " Hermes.");
          return;
        }
        if (status === "gateway-ready") desktopProgress(role, "Gateway verified. Waiting for the official Desktop session.");
        if (["failed", "closed"].includes(status)) {
          throw Error("Desktop closed before connecting. Review Checks and retry.");
        }
        await new Promise(resolve => setTimeout(resolve, 1000));
      }
      throw Error("The Desktop connection timed out. Review the observed gateway before retrying.");
    } catch (error) {
      desktopProblem = { role, prior: switched ? evidence.switchFrom : null, message: error.message };
    } finally {
      delete detailCache[managedStatusRoute];
      const fresh = await api(managedStatusRoute).catch(() => null);
      desktopLaunches.delete(role);
      if (fresh) detailCache[managedStatusRoute] = fresh;
      const failed = fresh?.environments?.find(row => row.environment === role);
      if (fresh?.incident || failed?.paused || failed?.desktopConnected) desktopProblem = null;
      else if (desktopProblem?.role === role && failed?.launchFailure && failed.launchAttempt !== evidence.launchAttempt)
        desktopProblem.message = failed.launchFailure;
      if (tab === 1 && !review && !stopReview) render();
    }
  }

  function sessionControls(evidence, row) {
    if (!row?.running || row.paused || !row.stopReference || evidence.incident || desktopLaunches.size) return "";
    const role = row.environment;
    const action = restart => btn((restart ? "Restart " : "Stop ") + (role === "cloud" ? "Cloud" : "Local") + " Hermes", () => {
      stopReview = {role, reference: row.stopReference, restart};
      render();
    }, restart ? "scan" : "stop");
    return actions(action(false), row.actionReference ? action(true) : "") +
      (!row.actionReference ? desc(row.launchReason || "Restart unavailable. Rescan to verify launch.") : "");
  }

  function cancelStop() {
    const resume = stopReview?.returnTo;
    stopReview = null;
    if (resume) return resume();
    render();
  }

  function stopDialog() {
    const {role, restart} = stopReview;
    const row = detailCache[managedStatusRoute]?.environments?.find(item => item.environment === role);
    const workers = Number.isInteger(row?.activeWorkers) ? row.activeWorkers + " active" : "Count unavailable";
    return '<dialog class="hc-card hc-switch-review" aria-labelledby="hc-stop-title">' +
      '<h2 id="hc-stop-title">' + (restart ? "Restart " : "Stop ") + (role === "cloud" ? "Cloud" : "Local") + ' Hermes?</h2>' +
      info(["Kanban workers", workers]) +
      msg("Active work stops and Desktop disconnects. Files and model settings are kept.", "note") +
      actions(primary(restart ? "Confirm restart" : "Confirm stop", confirmStop, "stop"),
        btn("Cancel", cancelStop, "", "hc-btn", "autofocus")) + "</dialog>";
  }

  async function confirmStop() {
    if (!stopReview) return;
    const {role, reference, restart, returnTo} = stopReview;
    stopReview = null;
    view.querySelector("dialog")?.close();
    let outcome, reason;
    try {
      outcome = await api("managed/desktop/" + (restart ? "restart" : "stop"), {environment: role, reference});
      const deadline = Date.now() + 185000;
      while (outcome.status === "pending" && Date.now() < deadline) {
        await new Promise(resolve => setTimeout(resolve, 1000));
        outcome = await api("desktop/result");
      }
    } catch (error) {
      reason = error.sessionReason;
    }
    delete detailCache.models;
    delete detailCache[managedStatusRoute];
    if (returnTo) await returnTo();
    else await move(1);
    const fresh = detailCache[managedStatusRoute];
    const row = fresh?.environments?.find(item => item.environment === role);
    if (!row || outcome?.status !== (restart ? "verified" : "stopped") || (!restart && row.running !== false)) {
      // Only the server's pre-dispatch guards establish refusal. Gateway timeouts also return 409.
      const refused = reason && ["A privileged terminal is running.", "Another change is in progress.",
        "A user operation is in progress."].some(prefix => reason.startsWith(prefix));
      const guidance = "Rescan Agents and check Activity before retrying.";
      result = {status: row && refused ? "Refused" : "Unverified",
        message: row && refused ? reason : [reason, guidance].filter(Boolean).join(" ")};
      render();
    } else if (restart) toast("Gateway restarted. Open Desktop to reconnect.");
  }

  function switchConfirmation() {
    const { role, evidence } = switchReview;
    const destination = role === "local" ? "Local" : "Cloud";
    const source = evidence.switchFrom === "local" ? "Local" : "Cloud";
    const prior = detailCache[managedStatusRoute]?.environments?.find(item => item.environment === evidence.switchFrom);
    const workers = Number.isInteger(prior?.activeWorkers) ? prior.activeWorkers + " active" : "Count unavailable";
    return `<dialog class="hc-card hc-switch-review hc-switch-${role}" aria-labelledby="hc-switch-title">` +
      `<h2 id="hc-switch-title">Switch to ${destination} Hermes?</h2>` +
      info(["Current session", source + " Hermes"], [source + " Kanban workers", workers],
        ["Local model server", "Current state preserved"]) +
      msg(`Save your work. HCM will stop ${source} Hermes and its workers before opening ${destination} Hermes.`, "note") +
      actions(primary(`Stop ${source} and open ${destination}`, () => openManagedDesktop(role, evidence, true), "check"),
        btn("Cancel", cancelSwitch, "", "hc-btn", "autofocus")) + "</dialog>";
  }

  function cancelSwitch() {
    const { role, trigger } = switchReview;
    switchReview = null;
    render();
    const controls = [...view.querySelectorAll(".hc-role-launch, .hc-master button[data-job]")];
    const launch = controls.find(button => button.textContent.trim() === trigger);
    (launch || view.querySelector(`.hc-role-${role} .hc-role-launch`))?.focus();
  }

  function showSwitchDialog() {
    if (stopReview) view.insertAdjacentHTML("beforeend", stopDialog());
    const dialog = view.querySelector(".hc-switch-review, .hc-switch-recovery");
    if (!dialog) return;
    dialog.addEventListener("cancel", event => {
      event.preventDefault();
      if (stopReview) void cancelStop();
      else if (switchReview) cancelSwitch();
      else dismissDesktopProblem();
    });
    dialog.showModal();
  }

  function dismissDesktopProblem() {
    desktopProblem = null;
    render();
  }

  function switchRecovery(evidence) {
    if (!desktopProblem?.prior || switchReview) return "";
    const names = { local: "Local Hermes", cloud: "Cloud Hermes" };
    const previous = evidence.environments?.find(record => record.environment === desktopProblem.prior);
    const target = evidence.environments?.find(record => record.environment === desktopProblem.role);
    const state = (record) => record?.paused ? "Paused" : record?.running === true ? "Running" :
      record?.running === false ? "Stopped" : "Unverified";
    const canReopen = previous?.running === false && target?.running === false && previous.actionReference && !evidence.incident;
    return `<dialog class="hc-card hc-switch-review hc-switch-recovery" aria-labelledby="hc-switch-recovery-title">` +
      `<h2 id="hc-switch-recovery-title">${names[desktopProblem.role]} could not open</h2>` +
      info([names[desktopProblem.prior], state(previous)], [names[desktopProblem.role] + " gateway", state(target)],
        ["Local model service", "Unchanged by the switch"]) +
      msg(desktopProblem.message, "note") + actions(
        canReopen ? primary("Open " + names[previous.environment], () => openManagedDesktop(previous.environment, previous), "play") : "",
        btn("View Checks", go(3), "shield"), btn("Close", dismissDesktopProblem, "", "hc-btn", "autofocus")) + "</dialog>";
  }

  let setupStep = "";
  function installationPending(evidence) {
    return !!data.managedRetained || !evidence.environments?.length || !data.managedDesktop ||
      !data.clientIsolation || data.x11IsolationRequired || (data.wsl && data.desktopDisplay === "unavailable");
  }
  async function showSetup(step, redraw = true) {
    setupStep = step;
    if (step === "model" && !detailCache.models) {
      try {
        detailCache.models = await api("models");
      } catch {
        detailCache.models = { error: true };
      }
    }
    if (redraw) {
      render();
      view.querySelector(".hc-setup-review h2")?.focus();
    }
  }
  function setupShell(evidence, panel, reviewing = false) {
    const pending = installationPending(evidence);
    const steps = [
      ["install", "Install Hermes", "Desktop included", "box"],
      ["model", "On-device model", "Required for Local only", "cpu"],
      ["launch", "Launch Hermes", "Choose an environment", "play"],
    ];
    return split("<h1>Get Hermes running</h1>",
      actions(btn("Manage", go(1, 0, "cloud"), "sliders", "hc-link"), btn("Rescan", scan, "scan", "hc-link")), "hc-head") +
      `<div class="hc-setup-steps"><nav aria-label="Setup steps" class="hc-list">` +
      steps.map(([id, title, detail, iconName]) =>
        `<button type="button" data-job="${act(() => showSetup(id))}" ${(pending ? "install" : setupStep) === id ? 'aria-current="step"' : ""}
          ${id !== "install" && pending ? "disabled" : ""} aria-label="${title}. ${detail}">` +
        symbol(iconName) + nameValue(title, detail) + icon("right") + "</button>").join("") +
      `</nav><section class="hc-card hc-setup-review" aria-label="${reviewing ? "Review setup change" : "Setup step"}">${panel}</section></div>` +
      actions(btn("Open Local Safe", () => openEnvironmentFiles("safe"), "folder", "hc-link"),
        btn("Open Cloud Library", () => openEnvironmentFiles("library"), "folder", "hc-link"), openImports());
  }
  function setupInstallation(evidence) {
      if (recoveryPending()) return recoveryCheckPrompt();
      const wslDisplayMissing = data.wsl && data.desktopDisplay === "unavailable";
      const verified = !!evidence.reference && !!evidence.environments?.length;
      const docker = data.parts.docker;
      const incomplete = data.managedInstallation === "Incomplete" && !verified && !data.managedRetained;
      const needsReview = data.managedInstallation === "Review required";
      if (!data.managedRetained && (needsReview || (evidence.error && data.managedServiceInstalled))) {
        return '<h2 tabindex="-1">Protected service status is unavailable</h2>' +
          info(["Independent Hermes", data.assets.hermes?.length ? "Detected · Leave in place" : "Not detected"],
            ["Managed service", "Unreachable"], ["Installation records", "Present"], ["Protected storage", "Unverified"]) +
          msg(needsReview ? "Installation records could not be verified. Review recovery before continuing."
              : "The service could not be reached. Review recovery to repair it or finish protected setup.", "note") +
          actions(primary("Rescan", scan, "scan"), btn("Review recovery", go(1, 3, "cloud"), "shield"),
            needsReview ? "" : reviewBtn("Review protected setup", "managed", {}, "shield"));
      }
      if (verified && !data.managedRetained && !data.managedDesktop && data.clientIsolation && !data.x11IsolationRequired && !wslDisplayMissing) {
        const failed = result?.operation === "desktop-install" && result.status !== "verified";
        return '<h2 tabindex="-1">Finish Desktop setup</h2>' +
          info(["Managed installation", "Verified"], ["Desktop setup", failed ? "Interrupted · Review required" : "Pending"],
            ["File Browser", "Available"], ["Verified client", "None available for launch"]) +
          msg("Check your connection or use a matching official AppImage.", failed ? "note" : "info") +
          actions(primary(failed ? "Retry Desktop" : "Review Desktop installation", () => preview(
            failed ? "Retry Desktop" : "Review Desktop installation", "desktop"), "download"),
            localAppImageButton());
      }
      const next = wslDisplayMissing ? btn("Check Ubuntu display", go(0, 1, "wsl"), "monitor")
        : data.managedRetained === "removing"
        ? reviewBtn("Review remaining items", "managed", { operation: "resume-removal" }, "shield")
        : data.managedRetained === "retained"
          ? reviewBtn("Review reinstall", "managed", { operation: "reinstall" }, "shield")
          : !data.clientIsolation
        ? reviewBtn("Review bubblewrap installation", "prerequisite", { kind: "bubblewrap" }, "shield")
        : data.x11IsolationRequired
          ? reviewBtn("Review private X11 display installation", "prerequisite", { kind: "xephyr" }, "shield")
        : verified
            ? primary("Continue to model", () => showSetup("model"), "right")
          : incomplete || data.managedServiceInstalled
            ? reviewBtn(incomplete ? "Resume installation" : "Check installation", "managed", {}, "shield")
            : freshDockerAction();
      const retained = data.managedRetained;
      if (retained && data.managedRemovalMode && !wslDisplayMissing) {
        return `<h2 tabindex="-1">${retained === "retained" ? "Hermes is uninstalled" : "Uninstall interrupted"}</h2>` +
          info(["Cloud Library and Local Safe", "Kept"], ["Both homes", retained === "removing" ? "Check required" :
            data.managedRemovalMode === "backup" ? "Saved in a private ZIP" : "Deleted"]) +
          msg(retained === "retained" ? "Check the saved backups, then start fresh or restore one of them." : "Check the recovery records to finish the uninstall.") +
          actions(checkRecords());
      }
      if (retained) {
        return `<h2 tabindex="-1">${retained === "retained" ? "Retained installation found" : "Removal interrupted"}</h2>` +
          info(["Homes and stores", retained === "retained" ? "Retained · Identity check required" : "Verify remaining resources"],
            ["Private backups", "Review in the protected terminal"], ["Protected service", data.managedServiceInstalled ? "Check required" : "Missing"]) +
          msg("HCM will check the saved installation identities. Independent applications and personal files stay in place.") +
          actions(next, btn("Details", go(1, 3, "cloud"), "shield"));
      }
      return `<h2 tabindex="-1">${wslDisplayMissing ? "Restore the Ubuntu display" : incomplete ? "Finish installing Hermes" : "Review installation"}</h2>` +
        info(["Docker Engine", esc(docker?.compatibility || docker?.status || "Unknown")],
          ["Managed Hermes", verified ? "Verified" : incomplete ? "Incomplete" : data.managedServiceInstalled ? "Check required" : "Missing"],
          ["Hermes Desktop", esc(managedDesktopVersion())],
          ["Client isolation", !data.clientIsolation ? "Install bubblewrap" : data.x11IsolationRequired ? "Install Xephyr" : "Ready"]) +
        (data.desktopPath ? managedDesktopLocation() : "") +
        msg(wslDisplayMissing
          ? "Restore WSLg in this Ubuntu distribution to open managed Desktop and private terminals."
          : incomplete ? "Setup started but the protected service is missing. Resume with the original account. HCM checks existing resources before reusing them. Independent Hermes stays in place."
          : "Existing independent software will stay in place.") +
        (!wslDisplayMissing && !incomplete && !verified && !data.managedServiceInstalled &&
          data.clientIsolation && !data.x11IsolationRequired ? dockerGuidance() : "") +
        actions(next, incomplete ? btn("Review recovery", go(1, 3, "cloud"), "shield") :
          btn("Docker details", go(0, 0, "docker"), "box"));
  }
  function agentsHome(evidence) {
    const names = { local: "Local Hermes", cloud: "Cloud Hermes" };
    const active = evidence.environments?.find(record => record.running);
    const manage = btn("Manage", go(1, 0, active?.environment || "cloud"), "sliders", "hc-link");
    if (!evidence.incident && (installationPending(evidence) || setupStep === "install")) {
      return setupShell(evidence, setupInstallation(evidence));
    }
    if (!evidence.incident && setupStep === "model") {
      const models = detailCache.models;
      return setupShell(evidence, '<h2 tabindex="-1">On-device model</h2>' +
        info(["LM Studio", esc(data.parts.studio?.status || "Unknown")],
          ["llmster", esc(data.parts.llm?.status || "Unknown")],
          ["Saved model", esc(models?.error ? "Unverified" : models?.settings?.model || "None selected")],
          ["Saved presets", models && !models.error ? Object.keys(models.presets || {}).length : "Unverified"]) +
        msg("Only Local needs an on-device model. Cloud providers are configured in Hermes.") +
        actions(primary("Choose Local source", go(2), "sliders"),
          btn("Continue to launch", () => showSetup("launch"), "right")));
    }
    const cards = Object.entries(names).map(([role, name]) => {
      const record = evidence.environments?.find(item => item.environment === role) || {};
      const local = role === "local";
      const ready = !evidence.incident && !!record.actionReference && !record.reconnectRequired;
      const starting = desktopLaunches.has(role);
      const reopen = record.running && !record.desktopConnected && (record.gatewayReady || desktopProblem?.role === role);
      const providerRepair = record.providerReference && ["blocked", "invalid"].includes(record.providerState);
      const incident = !!evidence.incident;
      const state = incident ? "Incident" : record.paused ? "Paused" : starting ? "Starting" :
        record.desktopConnected ? "Already open" : record.launchFailure ? "Launch blocked" : providerRepair ? "Provider blocked" :
        record.running ? "Running" : record.providerState === "absent" ? "No provider" : ready ? "Ready" : "Needs review";
      const checkEndpoint = !local && ready && record.running && record.providerState === "configured"
        ? btn("Check Cloud endpoint", async () => {
          const response = await api("managed/check-cloud", { reference: record.actionReference });
          record.endpointStatus = response.status;
          render();
        }, "scan", "hc-link") : "";
      const providerDetails = !local && record.providerState !== "absent" && !incident && cloudRouteLabel(record.providerDetail);
      const setupLaunch = !local && !incident && !starting && !record.paused && !record.desktopConnected && !reopen && ready &&
        record.providerState === "absent" && record.providerReference && record.onlineProviderSetup;
      const vendor = reconnectVendor(record) || (data.source?.startsWith("windows-") ? data.source :
        data.source === "native-lmstudio" ? "lmstudio" : "llmster");
      const launch = (name, fn) => actions(btn(name, fn, "play", "hc-btn hc-primary hc-role-launch"));
      const open = () => finishSetupLaunch(role, record);
      return `<section class="hc-card hc-role-card hc-role-${role}" aria-label="${name}">` +
        split(roleHeading(role, name),
          status(state, ready ? local ? "good" : "blue" : "warn")) +
        desc(local ? "External network off · Safe + read-only Library copy" : "External network on · Library access · No Safe access") +
        (record.launchFailure && !incident ? msg(record.launchFailure, "note") : "") +
        (local && !incident && !record.paused && record.restartReuse === "pending" ?
          desc("Restart reuse pending. You can keep using this llmster process. HCM will retry saving its fingerprint on the next Local start.") : "") +
        (local && !incident && !record.paused && incompatibleService() ? serviceNotice() : "") +
        (local && !record.running && !record.launchReason?.includes("migration") && !serviceUpdateDecision(evidence) &&
          !(vendor === "llmster" && detailCache.models?.listener?.authentication === "disabled" && !ready) ?
          actions(btn("Go to Managed Hermes", () => managedUpdates(backToLaunch), "shield")) : "") +
        (providerDetails ? info([record.providerState === "blocked" ? "Detected route" : "Provider", providerDetails]) : "") +
        (!local && !incident && record.providerDetail?.startsWith("codex_") ?
          desc(record.providerDetail === "codex_saved" ? "Hermes reports a saved sign-in. Send a message in Cloud to verify inference." :
            record.providerDetail === "codex_signin" ? "Sign-in required. Choose Configure online." :
            "Sign-in status unavailable. Review Codex in Configure online.") : "") +
        (providerRepair ? msg(record.providerState === "blocked"
          ? "Cloud launch blocked. Replace LM Studio or llmster in Hermes, then check again."
          : "Cloud settings need attention. Repair the configuration in Hermes or review a backup.", "note") : "") +
        (record.desktopConnected ? desc("Desktop is open. Switch to its window.") : "") +
        (record.running && !record.desktopConnected && ready && !desktopLaunches.size && !record.paused ?
          launch((reopen ? "Reopen " : "Open ") + (reopen ? "Desktop" : name), open) : "") +
        (local ? localAccess(evidence, vendor, true) :
          incident ? actions(btn("Review incident", go(3, 0, "protected"), "shield")) :
          record.paused ? pausedActions(record) : desktopLaunches.size ? "" :
          sessionControls(evidence, record) +
          (!record.running && ready && !providerRepair && (!active || record.switchReference) ?
            setupLaunch ? launch("Configure and launch", () => configureAndLaunch(record)) +
              actions(btn("Launch without a provider", open, "play")) : launch("Launch Cloud Hermes", open) :
            !record.running && record.launchReason ? launchExplanation(record.launchReason) : "") +
          providerControls(evidence, record) +
          (record.endpointStatus === "unreachable" ? desc("Cloud endpoint unreachable. Check the provider in Hermes.") :
           record.endpointStatus === "reachable" ? desc("Cloud endpoint reachable. Authentication and inference unverified.") : "")) +
        (starting ? `<p class="hc-desc" role="status" data-desktop-progress="${role}">${esc(desktopLaunches.get(role))}</p>` : "") +
        actions(btn(local ? "Open Local Safe" : "Open Cloud Library", () => openEnvironmentFiles(local ? "safe" : "library"), "folder", "hc-link"),
          local ? "" : openImports()) +
        checkEndpoint +
        (record.providerState === "invalid" && evidence.backups?.length ? btn("Review restore points", async () => {
          await move(1, 3, "cloud");
          view.querySelector('[data-restore-points] button')?.focus();
        }, "shield", "hc-link") : "") + "</section>";
    });
    const notice = evidence.incident ? "Both environments are blocked. Review the incident in Checks before continuing."
      : active?.paused ? `${names[active.environment]} is paused. Review recovery before continuing.`
      : active?.desktopConnected ? `${names[active.environment]} is running. Desktop is already open. Switch to its window to continue.`
      : active?.running ? `${names[active.environment]} is running.${active.environment === "local" && active.model
        ? " Verified model: " + active.model + "." : ""} Open it to reconnect Desktop.`
      : "Choose one environment. Confirm a switch before HCM stops the current session.";
    const recovery = desktopProblem && !desktopProblem.prior ? section(heading(names[desktopProblem.role] + " Desktop could not connect", desktopProblem.message) +
      actions(btn("View Checks", go(3), "shield"), btn("Dismiss", dismissDesktopProblem))) : "";
    if (!evidence.incident && setupStep === "launch") {
      const local = evidence.environments?.find(row => row.environment === "local");
      const cloud = evidence.environments?.find(row => row.environment === "cloud");
      return setupShell(evidence, '<h2 tabindex="-1">Launch Hermes</h2>' +
        info(["Local model", esc(local?.model || (local?.actionReference ? "Selected" : "Review on launch"))],
          ["Cloud provider", esc(cloudProviderLabel(cloud?.providerState))],
          ["Desktop", esc(managedDesktopVersion())]) +
        `<div class="hc-role-cards">${cards.join("")}</div>` + recovery + (switchReview ? switchConfirmation() : ""));
    }
    return split("<h1>Agents</h1>", manage, "hc-head") +
      `<div class="hc-role-cards">${cards.join("")}</div>` + msg(notice) + recovery + (switchReview ? switchConfirmation() : "");
  }

  function finishSetupLaunch(role, evidence) {
    setupStep = "";
    openManagedDesktop(role, evidence);
  }

  function agents() {
    const evidence = detailCache[sectionRoute()] || {};
    const roles = [
      ["cloud", "Cloud Hermes", "Library read and write. Its agents may send Cloud data to external providers."],
      ["local", "Local Hermes", "Library copy read only and Safe read and write. Local inference requires a verified on-device route."],
    ];
    const selected = roles.find(([role]) => role === focus) || roles[0];
    const record = evidence.environments?.find(({environment}) => environment === selected[0]);
    const fallback = installationPending(evidence) || ["model", "install"].includes(setupStep);
    const names = { local: "Local Hermes", cloud: "Cloud Hermes" };
    const rows = roles.map(([role, name, sub]) => {
      const observed = evidence.environments?.find(({environment}) => environment === role);
      const readiness = observed?.paused ? "Paused" : observed?.running ? "Running" :
        observed?.providerState === "absent" ? "No provider" : observed?.actionReference ? "Ready" :
          observed?.modelReady ? "Model ready" : "Setup required";
      return section(item(role, name, sub, role === "cloud" ? "cloud" : "lock", role === "cloud" ? "blue" : "warn", readiness));
    });
    const sessionPanel =
        (record?.desktopConnected ? roleHeading(selected[0], names[selected[0]]) : "") +
        (record ? section(info(
          ["Gateway", record.paused ? "Paused" : record.gatewayReady ? "Verified" : record.running === false ? "Stopped" : "Unverified"],
          ["Desktop", record.desktopConnected ? "Connected" : "No verified connection"],
          ["Kanban dispatch", record.dispatch?.length ? record.dispatch.length + " selected" :
            Array.isArray(record.dispatch) ? "Off" : "Unverified"])) : "") +
        (!data.managedDesktop ? actions(reviewBtn("Review Desktop installation", "desktop", {}, "download")) : "") +
        (record?.paused || record?.reason || !record ? section(msg(record?.paused
          ? "The writer is paused. Preserve saved files and review the affected runtime before continuing."
          : record?.reason || "The protected service is unavailable. Open Backup and recovery to review this installation.")) : "") +
        (fallback ? sessionControls(evidence, record) + providerControls(evidence, record) : "") +
        (record?.pausedWriterReference ? actions(reviewBtn("Review paused writer recovery", "managed", {
          operation: "recover-writer", reference: record.pausedWriterReference, environment: selected[0],
        }, "shield")) : "") +
        (record?.modelConfigured ? section(info(["Model server", esc(record.modelSource)], ["Loaded model", esc(record.model)])) : "") +
        (evidence.modelReference && record?.modelConfigured && !record.paused && evidence.modelEnvironment === selected[0] ?
          actions(reviewBtn("Review model stop", "managed", {
            operation: "model-stop", reference: evidence.modelReference, environment: selected[0],
          }, "shield")) : "");
    const accessPanel =
        heading("Profiles and access", "Choose an authorised profile in the selected environment.") +
        (record?.retainedCount > 0 ? actions(btn(`Review retained folders (${record.retainedCount})`,
          () => openEnvironmentFiles(selected[0] === "cloud" ? "library" : "safe", true), "folder", "hc-link")) : "") +
        section(desc("Create profiles in Hermes. Agents in the same environment can change one another's files and share credentials.")) +
        section(desc("Owner credentials and administrator access can override ordinary access controls. Windows owners retain control of WSL. Local can act on misleading material published to the Library.")) +
        (evidence.folderIssue ? msg(evidence.folderRecovery || "A profile folder requires review. Its original files were preserved.", "note") : "") +
        (selected[0] === "cloud" || record ? section(info(["Library copy", esc(evidence.publication?.status || "Unverified")],
          ["Last verified", evidence.publication?.lastVerified ? esc(new Date(evidence.publication.lastVerified * 1000).toLocaleString()) : "Unknown"])) : "") +
        section(desc("Use agent runtime folders for documents. Desktop session, home and temporary files are private runtime paths. Allow about five seconds for new folders. Check again before saving.")) +
        (record?.profiles.length ? section(info(...record.profiles.map(name =>
          [esc(name), esc(documentPath(selected[0], record, name))]))) : "") +
        (record?.guidance === "installed" ? desc("HCM folder guidance takes precedence in fresh chats. Personal settings are preserved.") :
          msg(record?.guidance === "recovery" ? "Unexpected protected guidance. Review service recovery in Checks." : "Folder guidance pending. Check after starting this environment.", "note")) +
        (record?.personalHints?.length ? desc("Personal hints superseded by HCM when active · " + esc(record.personalHints.join(", "))) : "") +
        (record?.unverifiedHints?.length ? desc("Personal hints unverified · " + esc(record.unverifiedHints.join(", "))) : "") +
        (record?.removable || []).map(entry => actions(btn("Remove " + entry.name,
          () => preview("Remove " + entry.name, "managed", { operation: "remove-profile",
            profile: entry.name, environment: selected[0], reference: entry.reference }), "remove"))).join("") +
        (record?.credentials || []).map((entry, i) => section(
          heading("Credentials · " + esc(entry.name), entry.keys ? "Select saved keys to remove." : "This file could not be verified.") +
          (entry.keys ? entry.keys.map((key, j) => check(key, "credential" + i + "-" + j, false)).join("") +
            actions(reviewBtn("Review key removal", "managed", () => ({
              operation: "credentials", profile: entry.name, environment: selected[0], reference: entry.reference,
              keys: entry.keys.filter((_, j) => checked("credential" + i + "-" + j)),
            }), "remove")) : "")
        )).join("") +
        (record?.dispatchReference ? section(
          heading("Kanban dispatch", "Clear all profiles to disable dispatch in " + selected[1] + ".") +
          record.profiles.map((name, index) => check(name, "dispatch" + index, record.dispatch.includes(name))).join("") +
          actions(reviewBtn("Review " + selected[1] + " dispatch", "managed", () => ({
            operation: "dispatch", reference: record.dispatchReference, environment: selected[0],
            profiles: record.profiles.filter((_, index) => checked("dispatch" + index)),
          }), "shield"))) : "");
    const versionsPanel = heading("Versions and updates", "Review updates in Components.") +
      managedVersions(evidence) + actions(btn("Go to Managed Hermes", () => managedUpdates(), "right"));
    const recoveryPanel = protectedRecovery(evidence);

    const manageTabs = ["Gateway and CLI", "Profiles and access", "Versions and updates", "Backup and recovery"];
    const manageNav = '<div class="hc-segment" role="group" aria-label="Managed Hermes sections">' +
      manageTabs.map((label, index) => btn(label, go(1, index, selected[0]), "", "",
        `aria-pressed="${group === index}"`)).join("") + '</div>';
    return [
      list(rows.join("")) + actions(btn("Open Local Safe", () => openEnvironmentFiles("safe"), "lock"),
        btn("Open Cloud Library", () => openEnvironmentFiles("library"), "cloud"), openImports()) +
        section(heading("Components and recovery", "Review changes through the existing component controls.") +
          actions(btn("Managed components", go(0, 0, "managed"), "shield"),
            btn("Independent Hermes", go(0, 0, "hermes"), "box"),
            btn("Docker and sandbox", go(0, 0, "docker"), "box"),
            btn("Model settings", go(2), "sliders"), btn("Support tools", go(0, 1), "wrench"),
            btn("Checks and recovery", go(3), "shield"))),
      back("Agents", () => choose("", false)) +
        heading(selected[1], selected[2]) +
        '<div class="hc-mobile">' +
        actions(btn(selected[0] === "cloud" ? "Manage Local Hermes" : "Manage Cloud Hermes",
          () => choose(selected[0] === "cloud" ? "local" : "cloud"), "sliders")) + "</div>" +
        manageNav + [sessionPanel, accessPanel, versionsPanel, recoveryPanel][group],
    ];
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

  function syncGpu(exactChanged = false) {
    const output = view.querySelector("#gpu-value");
    if (!output) return;
    const gpu = view.querySelector('[name="gpu"]');
    const exact = view.querySelector('[name="gpuExact"]');
    if (exactChanged) {
      if (!exact.value || !exact.validity.valid) {
        output.textContent = "Enter an offload percentage from 0 to 100.";
        return;
      }
      gpu.value = exact.value;
    } else {
      exact.value = gpu.value;
    }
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
    const draft = refresh ? captureFields().filter(([name]) => !["availableModel", "model"].includes(name)) : [];
    try {
      cache.catalog = await api("models/detect", {});
    } catch (e) {
      cache.catalog = { models: [], controls: {}, message: e.message };
    }
    cache.key = previous || cache.catalog.models.find(model => model.instances === 1)?.key ||
      cache.catalog.models[0]?.key || "";
    show("configure");
    if (refresh && cache.key === previous) {
      restoreFields(draft);
      view.querySelector('[name="model"]')?.focus({ preventScroll: true });
    }
  }

  function nativeSettings(configure) {
    const { catalog, key, settings, presets } = detailCache.models;
    const model = catalog.models.find((item) => item.key === key);
    const saved = Object.hasOwn(presets || {}, key) ? presets[key] :
      settings.source === "native" && settings.model === key ? settings : null;
    const limit = Math.min(model?.maximum || contextCeiling, contextCeiling);
    const context = saved?.context ?? (model?.loaded && model.loaded <= limit ? model.loaded : Math.min(2048, limit));
    const tokens = tokenCount;
    const count = model?.instances;
    const gpuPercent = (gpu) => gpu === "off" ? 0 : gpu === "max" ? 100 : Math.round(gpu * 10000) / 100;
    const gpu = saved ? gpuPercent(saved.gpu) : Number(model?.gpu?.split("%")[0]) || 0;
    const controls = catalog.controls || {};
    const reload = detailCache.models.listener?.state !== "independent" &&
      settings.source === "native" && key === settings.model && data.parts.units.runtime === "active";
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
        catalog.message ? msg(catalog.message) : "",
        `<div class="hc-inference-fields">` +
        (catalog.models.length || Object.keys(presets || {}).length ? select("Available model", "availableModel",
          [...new Set([...catalog.models.map((item) => item.key), ...Object.keys(presets || {})]), manualModel],
          model?.key || (saved ? key : manualModel)) : "") +
        field("Model key", "model", key, model || saved ? "readonly" : "") + `</div>`,
        !catalog.models.length ? msg("Check API authentication first. Use lms ls to find an existing key. If you need a model, download it in LM Studio, then refresh models.") : "",
        saved && !model ? msg("Saved model not detected. Its settings are retained.", "note") : "",
        model ? '<details open><summary>Detected model details</summary>' + info(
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
        ) + "</details>" : "",
        saved ? small(`Saved preset · ${tokens(saved.context)} · ${gpuPercent(saved.gpu)}% GPU`) : "",
        contextControl(context, model?.maximum),
        `<span class="hc-small" id="context-note">${context > limit ? "Requested context exceeds the limit; choose a new value to save." : model?.loaded && context > model.loaded ? "Requested context exceeds loaded context." : ""}</span>`,
        `<div class="hc-inference-fields">` +
          field("Requested GPU offload", "gpu", gpu, `type="range" class="hc-range" min="0" max="100" step="0.01" aria-valuetext="${gpu}%"`) +
          field("GPU offload (%)", "gpuExact", gpu, 'type="number" min="0" max="100" step="0.01" required') + `</div>`,
        `<span class="hc-small" id="gpu-value">${gpu}% GPU offload requested</span>`,
        ...(controls.generation ? [select("Temperature mode", "temperatureMode", ["Use default", "Custom"],
          saved?.generation?.temperature == null ? "Use default" : "Custom"),
          desc("Use default sends no temperature override. Saving a preset leaves the running agent’s settings in place."),
          `<div id="temperature-custom">${generation[0]}<span class="hc-small" id="temperature-warning"></span></div>`]
          : [desc("Generation overrides need a compatible Hermes runtime.")]),
        fold("Advanced performance settings", (controls.parallel ? optionalNumber("Parallel predictions", "parallel", saved?.parallel, 1, 8, 1,
          "Maximum simultaneous requests; higher values may increase memory use.") : desc("This llmster CLI does not expose parallel predictions.")) +
          desc("Flash attention and KV-cache offload use llmster defaults on this managed CLI load path.")),
        controls.generation ? fold("Advanced generation settings", `<div class="hc-inference-fields">${generation.slice(1).join("")}</div>`) : "",
        actions(btn(reload ? "Review changes" : "Review source", () => configure(reload ? "apply-reload" : "configure"), "check",
          "hc-btn hc-primary", reload ? "data-review-reload" : ""),
          btn("Reset overrides", reset), btn("Refresh models", () => detectModels(true), "scan"),
          btn("Save preset only", () => configure("save-preset"), "archive"), btn("Cancel", () => show())),
      );
  }

  function inference() {
    const { settings, message, managedLocal, modelReference, listener } = detailCache.models;
    const sources = {
      [modelSource()]: ["llmster", data.wsl ? "Ubuntu on WSL2" : "Local Linux", "server", "accent"],
      ...(data.wsl
        ? {
            "windows-lmstudio": ["LM Studio", "Windows", "wave", "purple"],
            "windows-llmster": ["llmster", "Windows", "server", "blue"],
          }
        : { "native-lmstudio": ["LM Studio", "Local Linux", "wave", "purple"] }),
    };
    if (!Object.hasOwn(sources, focus))
      focus = !data.wsl && managedLocal?.modelSource === "lmstudio" ? "native-lmstudio" :
        Object.hasOwn(sources, settings.source) ? settings.source : modelSource();
    const nativeStudio = focus === "native-lmstudio";
    const windowsModel = focus.startsWith("windows-");
    const selected = managedLocal?.modelSource === "llmster" ? modelSource() :
      !data.wsl && managedLocal?.modelSource === "lmstudio" ? "native-lmstudio" : settings.source;
    const active = focus === selected,
      savedSource = focus === settings.source,
      local = focus === modelSource();
    const [name, host, i, t] = sources[focus],
      component = local ? "llm" : nativeStudio || focus === "windows-lmstudio" ? "studio" : "winllm";
    const rows = Object.entries(sources)
      .map(([id, [name, host, i, t]]) => item(id, name, host, i, t, id === selected ? "Selected" : ""))
      .join("");
    const left = list(rows) + footer(small(message));
    if (local && mode === "model-loading") {
      const source = detailCache.models;
      if (canLoadSaved(source))
        return [left, back("Back to source", () => show()) + heading("Review model loading", "After loading, review Local access.") +
          loadSummary(source) + actions(primary("Load saved model", () => loadSavedModel(source), "play"),
            btn("Edit settings", editLoadSettings, "sliders"), btn("Cancel", backToLaunch, "back"), btn("Check again", scan, "scan")) +
          "<details><summary>Technical details</summary>" + labelPath("Load saved model", source.loadCommand) + "</details>"];
      const command = savedSource && source.loadCommand;
      return [left, back("Back to source", () => show()) + heading("Review model loading",
        "Keep llmster running. In a terminal under the same Linux login, run lms ps to check the loaded models.") +
        (command ? info(["Saved model", esc(settings.model)], ["Saved context", tokenCount(settings.context)],
          ["GPU offload", esc(settings.gpu === "max" ? "Maximum" : String(settings.gpu))]) +
          desc("If no model is loaded, run this command to load the saved preset. Wait for loading to finish.") +
          labelPath("Load saved model", command) :
          desc("If no model is loaded, run lms ls to find the installed model key. Run lms load followed by that key.")) +
        desc("If the model is already loaded, skip the load command. Check again to verify the running server.") +
        actions(primary("Check again", scan, "scan"), btn("Back to Local Hermes", backToLaunch, "back"))];
    }
    if (mode === "managed-generation") {
      const activeGeneration = managedLocal?.generation || {};
      const fields = generationFields.map(([id, label, min, max, step, help]) =>
        generationControl(label, id, activeGeneration[id], min, max, step, help));
      return [left, back("Inference", () => show()) +
        formHead("Configure and Test Local Hermes", "Blank generation fields use the model defaults.") +
        info(["Loaded model", esc(managedLocal?.model || "Unknown")],
          ["Saved context", settings.model === managedLocal?.model ? tokenCount(settings.context) : "Unknown"]) +
        `<div class="hc-inference-fields">${fields.join("")}</div>` +
        formEnd("Review overrides", () => preview("Apply default Local generation settings", "managed", {
          operation: "local-generation", environment: "local", reference: modelReference,
          generation: Object.fromEntries(generationFields.flatMap(([id]) => val(id) ? [[id, Number(val(id))]] : [])),
        }))];
    }
    const configure = (action) => {
      const native = focus === "native";
      const input = view.querySelector('[name="context"]');
      const context = Number(input.value);
      if (!Number.isInteger(context) || context < 1 || context > Number(input.max))
        throw Error("Choose a context between 1 and " + tokenCount(input.max) + ".");
      const previous = native && (Object.hasOwn(detailCache.models.presets || {}, val("model")) ? detailCache.models.presets[val("model")] :
        settings.model === val("model") && settings.source === "native" ? settings : null);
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
      const exactGpu = native ? view.querySelector('[name="gpuExact"]') : null;
      if (exactGpu && (!exactGpu.value || !exactGpu.validity.valid)) throw Error("Enter a GPU offload percentage from 0 to 100.");
      const gpu = exactGpu ? Number(exactGpu.value) : null;
      const title = { "apply-reload": "Apply Local settings?", "save-preset": "Save model preset", configure: "Save model source" }[action];
      return preview(title, "models", {
        action,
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
            field("Model key", "model", savedSource ? settings.model : (local && listener?.model) || ""),
            contextControl(savedSource ? settings.context : local && listener?.context || 2048),
            select("GPU offload", "gpu", ["off", "max"], savedSource ? settings.gpu : "off"),
            formEnd("Review source", () => configure("configure")),
          ),
      ];
    const sourceButton = local && !["managed", "independent"].includes(listener?.state) && installEligibility(component) === "install"
      ? primary("Review llmster installation", () => install(component), "download")
      : !local ? "" : primary(focus === settings.source ? "Edit settings" : "Configure",
      () => focus === "native" ? detectModels() : show("configure"), "sliders");
    let right = heading(name, host);
    const running = listener ? listener.state === "managed" :
      data.parts.units.runtime === "active" || data.parts.units.timer === "active";
    right += '<div data-local-access>' + section(heading("Local Hermes access", "Cloud cannot use this model.") +
      localAccess(detailCache[managedStatusRoute], local ? "llmster" : nativeStudio ? "lmstudio" : focus, false) +
      actions(btn("Check again", scan, "scan"), btn("Back to Local Hermes", backToLaunch, "back"))) + "</div>";
    right +=
      actions(sourceButton, btn("Component", go(0, 0, component), "box")) +
      section(
        info(
          ["Source", status(active ? "Selected" : savedSource ? "Saved preset" : "Not selected")],
          ["Installation", status(data.parts[component].status)],
          ...(nativeStudio && active ? [["Model", esc(managedLocal?.model || "Unknown")]] : savedSource
            ? [
                ["Model", esc(settings.model)],
                ["Saved context", esc(settings.context) + " tokens"],
                ["Saved GPU offload", typeof settings.gpu === "number" ? (settings.gpu * 100).toFixed(2).replace(/\.?0+$/, "") + "%" : esc(settings.gpu)],
              ]
            : []),
          ...(local && !data.parts.units.scopes ? [["Service", status(runtime(data.parts.units))]] : []),
        ),
      );
    if (local) right += fold("Processes and service units", inferenceObservations());
    if (nativeStudio) right += section(desc("Load the model in LM Studio. In Model Server settings, bind to loopback, require API authentication, and create a dedicated token. Enter the token in the private HCM terminal."));
    if (windowsModel) {
      const paired = managedLocal?.modelReady && managedLocal.modelSource === focus;
      right += section(heading("Windows model helper", "Start the helper for the selected model server, then review pairing.") +
        info(["Windows helper", esc(data.parts.helper.status)],
          ["Pairing", paired ? "Verified" : "Requires verification"], ["Target", "Local Hermes"], ["Cloud access", "Denied"]) +
        msg("Enter the pairing code and API token in the private terminal.") +
        actions(btn("Windows helper", go(0, 1, "helper"), "monitor"), btn("Rescan", scan, "scan")));
    }
    if (managedLocal?.modelConfigured) {
      right += section(heading("Managed Local default agent", "Blank overrides inherit model defaults. The agent test is optional and uses the protected route.") +
        info(["Loaded model", esc(managedLocal.model || "Unknown")],
          ["Local route", managedLocal.modelReady ? "Verified" : managedLocal.reconnectRequired ? "Reconnect required" : "Configured"],
          ["Applied overrides", esc(Object.entries(managedLocal.generation || {}).map(([key, value]) =>
            key + " " + value).join(", ") || "Model defaults")]) +
        actions(btn("Configure and Test", () => show("managed-generation"), "sliders"),
          ...(managedLocal.actionReference && !managedLocal.switchReference ? [btn("Test Local default agent", async () => {
            let response = await api("models/default-test", { reference: managedLocal.actionReference });
            toast("Testing the Local default agent through the approved model.");
            while (response.status === "pending") {
              await new Promise(resolve => setTimeout(resolve, 1000));
              response = await api("models/result");
            }
            result = response;
            render();
          }, "bolt")] : [])));
    }
    if (savedSource && local) {
      const canStart = !listener || listener.state === "stopped";
      if (running || canStart) right += options(run(running ? "Stop source" : "Start source",
        "models", { action: running ? "stop" : "start" }, running ? "stop" : "play"));
      right += section(heading("Optional diagnostics", "Generation results do not determine launch eligibility.") +
        (listener?.authentication === "required" ? desc("Use Test Local default agent after approval to test authenticated generation.") :
          listener && listener.model !== settings.model ? desc("Check the loaded model before testing this preset.") :
          options(run("Test generation", "models", { action: "verify" }, "bolt", "Send a fixed prompt using server defaults"))));
      if (!running && canStart && !["active", "inactive"].includes(data.parts.units.runtime))
        right += actions(
          btn("Stop managed services", () => preview("Stop source", "models", { action: "stop" }), "stop"),
        );
    } else if (local) right += desc("The Local agent test is optional. No managed preset is needed for an independently running server.");
    return [left, right];
  }

  function systemDetail(id) {
    const { linger, member, assets } = data;
    const [name, i, t, sub] = catalog[id];
    let right = heading(name, sub);
    if (id === "group" || id === "linger") {
      const docker = id === "group";
      const enabled = docker ? member : linger === "yes";
      const unknown = !docker && linger == null;
      right +=
        section(info(["Status", status(unknown ? "Unknown" : enabled ? "Enabled" : "Off")])) +
        msg(
          docker
            ? "Docker group membership grants root-equivalent access. HCM does not change this membership."
            : "Linger keeps the user service manager running after sign-out. The gateway and model service depend on it.",
          docker ? "note" : "info",
        ) +
        actions(
          !docker ? reviewBtn(enabled ? "Disable" : "Enable", "prerequisite", {
            kind: (enabled ? "remove-" : "") + id,
          }) : "",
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
    if (id === "wsl") {
      const display = {
        wayland: "Wayland available", x11: "Private X11 available",
        "x11-needs-xephyr": "Install Xephyr", unavailable: "WSLg unavailable",
      }[data.desktopDisplay] || "Unverified";
      right +=
        section(info(["Selected distribution", esc(data.distro || "Unverified")],
          ["Ubuntu platform", esc(data.platform)],
          ["Protected service", esc(data.managedInstallation || "Unverified")],
          ["Display", display], ["Linux Desktop", data.desktopDisplay === "unavailable" ? "Requires WSLg" : "Via WSLg"]) +
          (data.desktopDisplay === "unavailable" ? msg("Save your work, run wsl --update and wsl --shutdown in Windows PowerShell, then reopen this Ubuntu distribution.", "note") : "") +
          actions(btn("Check again", scan, "scan"), btn("Windows helper", go(0, 1, "helper"), "monitor"))) +
        section(findings(data.hardening)) +
        msg("Enable systemd and disable drive automount and Windows interop. Restart WSL after applying.", "note") +
        options(
          run("Review hardening", "wsl", {}, "shield"),
          run("Restore previous settings", "wsl-restore", {}, "archive"),
        );
    }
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
  function recoveryCheckPrompt() {
    if (needsRescan()) return heading("Rescan required", "The change was verified. Refresh the installation details before continuing.") +
      actions(recoveryAction(primary));
    return heading("Check protected recovery records", "Check what changed before continuing. Ubuntu asks for your password.") +
      actions(checkRecords());
  }
  function protectedRecovery(evidence) {
    if (recoveryPending()) return recoveryCheckPrompt();
    const reviewInterrupted = reviewBtn("Review interrupted maintenance", "managed",
      { operation: "recover-transaction" }, "shield");
    const restoreInterrupted = result?.operation === "restore" && result.status === "interrupted";
    const choices = (evidence.backups || []).filter(entry => entry.backup !== result?.rejectedBackup).slice(0, 12);
    let issue = "";
    if (evidence.incident) {
      issue = section(heading("Protection stopped Hermes", "Review the recorded boundary before starting either environment.") +
        info(["Affected environments", "Local and Cloud"], ["Launch", "Blocked"]) +
        actions(reviewBtn("Review incident", "managed", { operation: "recheck", reference: evidence.incident }, "shield")));
    } else if (result?.rejectedBackup && !result.backupRejectionDismissed) {
      const dismiss = () => {
        result.backupRejectionDismissed = true;
        render();
      };
      return "<h2>Backup verification failed</h2>" +
        info(["Selected", result.backupCreated ? esc(new Date(result.backupCreated * 1000).toLocaleString()) : esc(result.rejectedBackup.slice(0, 8))],
          ["Integrity", result.integrity || "Unverified"], ["Current data", "Unchanged by this restore"]) +
        msg(choices.length ? "Keep the rejected snapshot for inspection and select another backup to review."
          : "Keep the rejected snapshot for inspection. No other backup is listed. Check for another protected copy before retrying.", "note") +
        actions(choices.length ? primary("Choose another backup", () => {
          dismiss();
          requestAnimationFrame(() => view.querySelector("[data-restore-points] button")?.focus());
        }, "archive") : "", btn("Cancel", dismiss));
    } else if ((data.managedServiceInstalled || ["Incomplete", "Review required"].includes(data.managedInstallation)) && !evidence.reference) {
      issue = section(heading(restoreInterrupted ? "Restore interrupted" : "Protected service requires review",
        "Keep both environments stopped until the protected service verifies a complete installation.") +
        info(["Current state", "Unverified"], ["Recovery point", "Check the protected journal in the terminal"]) +
        actions(reviewInterrupted, btn("Operation details", go(3, 2), "clock"),
          reviewBtn("Review compatible service repair", "managed", { operation: "repair-service" }, "shield")));
    }
    const lifecycle = recoveryRecords ? section(recordsPanel(recoveryRecords) + actions(checkRecords(btn))) :
      data.managedUpdatePending || evidence.updateCleanup || evidence.updateVerification || data.managedRemovalMode || !evidence.reference
        ? section(heading(data.managedUpdatePending || evidence.updateCleanup || evidence.updateVerification ? "Service update needs attention" :
          data.managedRetained === "retained" ? "Hermes is uninstalled" : data.managedRetained ? "Uninstall interrupted" : "Protected recovery records",
          "Check the protected records to see saved backups and the safe next step. Ubuntu asks for your password. Nothing changes.") + actions(checkRecords())) : "";
    if (data.managedRemovalMode || (recoveryRecords && !["installed", "maintenance"].includes(recoveryRecords.state)))
      return heading("Backup and recovery", "Review protected storage and interrupted work.") + lifecycle + backupDetails(evidence, 0) +
        actions(btn("Rescan environments", scan, "scan"));
    return heading("Backup and recovery", "Review protected storage and interrupted work.") + lifecycle + issue + backupDetails(evidence, choices.length) +
      (evidence.reference ? section(heading("Back up both environments", "Keep a protected copy of both homes, three stores and their policies.") +
        actions(reviewBtn("Back up both environments", "managed", { operation: "backup", reference: evidence.reference }, "archive"))) : "") +
      (choices.length ? `<div class="hc-section" data-restore-points>` +
        heading("Restore a private backup", "Review the selected backup before replacing both environments.") +
        choices.map(entry => actions(reviewBtn(
          "Review full restore · Size not recorded · " + new Date(entry.created * 1000).toLocaleString() + " · " + entry.backup.slice(0, 8),
          "managed", { operation: "restore", backup: entry.backup, reference: entry.reference }, "shield"))).join("") + "</div>" : "") +
      actions(
        data.managedRetained === "removing" ? reviewBtn("Review remaining items", "managed", { operation: "resume-removal" }, "shield") :
          data.managedRetained === "retained" ? reviewBtn("Review reinstall", "managed", { operation: "reinstall" }, "shield") :
            evidence.reference ? "" : protectedSetupAction(),
        removalAction(evidence),
        btn("Open File Browser", go(filesTab), "folder"), btn("Rescan environments", scan, "scan"));
  }
  function checks() {
    if (group === 1) return recovery();
    if (group === 2) {
      const { operations, appVersion } = detailCache.report;
      const row = operations.find((a) => a.id === focus) || operations[0];
      focus = row?.id || "@report";
      const left = list(
        operations.map((a) => item(a.id, a.operation || a.category,
          a.updatedAt ? new Date(a.updatedAt).toLocaleString() : a.id.slice(0, 12), "clock", "accent", a.status)).join("") ||
          item("@report", "Diagnostic report", "No operations recorded", "archive", "accent", ""),
      );
      const right =
        heading("Activity", "HCM " + appVersion + " · " + data.platform) +
        (row
          ? section(
              info(
                ["Operation", esc(row.operation || row.category)],
                ["Status", esc(row.status)],
                ...(row.environment ? [["Environment", esc(row.environment)]] : []),
                ...(row.reason ? [["Reason", esc(row.reason)]] : []),
                ...(Number.isInteger(row.exitCode) ? [["Exit code", esc(row.exitCode)]] : []),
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
      ["protected", "Health and privacy", "Managed gateways and stores", "shield", "accent", ""],
      ["discover", "System health", "Components, services & models", "sliders", "blue", ""],
      ["confine", "Agent confinement", "Declared & observed access", "shield", "accent", ""],
      ["pending", "Unfinished changes", "Private operation records", "clock", "warn", String(data.pending.length)],
    ];
    const [id, name, sub, i, t] = entries.find((a) => a[0] === focus) || entries[0];
    focus = id;
    let right = heading(name, sub);
    if (id === "protected") {
      const evidence = detailCache[managedStatusRoute] || {};
      const verified = !!evidence.checkedAt && !evidence.incident;
      const state = (role) => {
        const row = evidence.environments?.find(record => record.environment === role);
        return row?.paused ? "Paused" : row?.gatewayReady ? "Verified" :
          row?.running === false ? "Stopped" : "Unverified";
      };
      const paused = evidence.environments?.find(row => row.paused && row.pausedWriterReference);
      if (evidence.incident) {
        right += heading("Protection stopped Hermes", "Both environments require review.") +
          info(["Launch", "Blocked"], ["Affected stores", "Local Safe, Cloud Library and the published copy"]) +
          msg("Review possible exposure and revoke affected credentials before restoring protection.", "note") +
          actions(recoveryPending() ? recoveryAction(primary) : reviewBtn("Review incident", "managed", { operation: "recheck", reference: evidence.incident }, "shield"));
      } else if (paused) {
        right += msg("A writer is paused. Review recovery before changing files in the affected store.", "note") +
          actions(reviewBtn("Review paused writer", "managed", { operation: "recover-writer",
            environment: paused.environment, reference: paused.pausedWriterReference }, "shield"));
      } else if (!verified && data.managedServiceInstalled) {
        right += msg("The protected service could not be verified. Review its status before starting Hermes.", "note") +
          actions(btn("Review protected recovery", go(3, 1, "protected-recovery"), "shield"));
      }
      right += section(info(["Cloud gateway", state("cloud")], ["Local gateway", state("local")],
        ["Local Safe", verified ? "Cloud mount denied" : "Unverified"],
        ["Cloud access to the Local model", verified && evidence.modelEnvironment === "local"
          ? "Denied by protected service" : evidence.modelEnvironment === "cloud" ? "Review former binding" : "No verified Local binding"],
        ["Library publication", esc(verified ? evidence.publication?.status || "Unverified" : "Unverified")])) +
        actions(primary("Check now", scan, "scan"), btn("View activity", go(3, 2), "clock"));
    }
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
    const backups = detailCache.maintenance?.backups || [];
    const copies = data.assets.recoveries;
    if (!["copies", "backups"].includes(focus)) focus = "protected-recovery";
    const left = list(
      item("protected-recovery", "Managed backup and restore", "Managed Hermes", "shield", "accent", "", "", go(3, 1, "protected-recovery")) +
      item("copies", "Independent Hermes recovery", "Restore an installation", "folder", "accent", String(copies.length), "", go(3, 1, "copies")) +
      item("backups", "Maintenance backups", "Review before removing", "archive", "blue", "", "", go(3, 1, "backups")),
    );
    if (focus === "backups" && detailCache.maintenance?.error)
      return [left, msg(detailCache.maintenance.error, "note") + actions(btn("Retry", scan, "scan"))];
    if (focus === "protected-recovery") return [left, protectedRecovery(detailCache[managedStatusRoute] || {})];
    if (focus === "copies")
      return [
        left,
        heading("Hermes recovery", "Restore the selected code to its original paths.") +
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
      heading("Private backups", "Choose individual files to permanently delete.") +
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

  function markdown(text) {
    const output = [];
    let block = [], kind = "";
    function flush() {
      if (kind === "code") output.push("<pre><code>" + esc(block.join("\n")) + "</code></pre>");
      else if (kind === "ul" || kind === "ol")
        output.push("<" + kind + ">" + block.map((line) => "<li>" + esc(line) + "</li>").join("") + "</" + kind + ">");
      else if (block.length) output.push("<p>" + esc(block.join(" ")) + "</p>");
      block = [];
      kind = "";
    }
    for (const line of text.split(/\r?\n/)) {
      if (/^`{3}/.test(line)) {
        if (kind === "code") flush();
        else {
          flush();
          kind = "code";
        }
      } else if (kind === "code") block.push(line);
      else if (!line.trim()) flush();
      else {
        const heading = /^(#{1,6})\s+(.+)$/.exec(line);
        const listItem = /^\s*([-+*]|\d+[.)])\s+(.+)$/.exec(line);
        if (heading) {
          flush();
          const level = Math.min(6, heading[1].length + 2);
          output.push("<h" + level + ">" + esc(heading[2]) + "</h" + level + ">");
        } else {
          const next = listItem ? (/^\d/.test(listItem[1]) ? "ol" : "ul") : "paragraph";
          if (kind !== next) flush();
          kind = next;
          block.push(listItem ? listItem[2] : line);
        }
      }
    }
    flush();
    return output.join("");
  }

  const fileStores = new Map(Object.keys(stores).map(store => [store, {
    folders: new Map(), expanded: new Set([""]), selected: new Set(), active: "", scroll: 0, split: 37,
  }]));
  const rowHeight = 34;
  const fileParent = path => path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
  const fileJoin = (parent, name) => parent ? parent + "/" + name : name;
  const fileName = path => path.split("/").at(-1);
  const fileLimit = 256 * 1024 * 1024;
  const moveLimit = 256 * 1024;
  let currentStore = "library", explorer, filePreview, previewJob, fileNotice = "", fileOperation, fileDrag;

  async function fileApi(action, store, path, options = {}) {
    const target = new URLSearchParams({ store, path });
    const headers = { "X-HCM-Token": token };
    if (options.approval) headers["X-HCM-Upload-Approval"] = options.approval;
    let response, body;
    try {
      response = await fetch("/api/files/" + action + "?" + target, {
        method: options.body === undefined ? "GET" : "POST", headers, body: options.body, signal: options.signal,
      });
      if (response.ok && ["archive", "folder-zip"].includes(action)) return await response.blob();
      if (response.ok && action === "download") {
        const source = response.headers.get("X-HCM-Source");
        if (options.queued && !source) {
          await response.body.cancel();
          throw Object.assign(Error("Review the service update before queuing downloads."), { changed: true });
        }
        if (options.source && source && source !== options.source) {
          await response.body.cancel();
          throw Object.assign(Error("The selected file changed. Refresh and choose it again."), { changed: true });
        }
        return await response.blob();
      }
      body = await response.json();
    } catch (error) {
      if (options.signal?.aborted || error.changed) throw error;
      if (["download", "archive", "folder-zip"].includes(action) && response?.ok)
        throw Error("The file changed or the download was interrupted. Refresh and select it again.");
      if (action === "delete") throw Object.assign(Error("Deletion could not be verified. Refresh and check the selected paths."), { uncertain: true });
      const uncertain = ["upload", "move", "folder"].includes(action);
      throw Object.assign(Error(uncertain
        ? "The write result is unknown. Check both locations before trying again."
        : "The file service could not be reached. Refresh the explorer or check Agents."), { uncertain });
    }
    if (!response.ok || !body || typeof body !== "object") {
      const uncertain = ["upload", "move", "delete"].includes(action) && body?.outcome !== "refused" && response.status !== 503;
      throw Object.assign(Error(body?.error || "The file service returned an incomplete result."), {
        uncertain, recovery: body?.environment === "recovery-required", reviewRequired: !uncertain && body?.reviewRequired === true,
      });
    }
    return body;
  }

  function fileRows(state, path = "", level = 1, expanded = state.expanded, foldersOnly = false) {
    const listed = state.folders.get(path)?.entries || [];
    return listed.flatMap(entry => {
      if (foldersOnly && !entry.directory) return [];
      if (!path && state.retainedOnly && !foldersOnly && entry.folderStatus !== "retained") return [];
      const key = fileJoin(path, entry.name);
      const row = { ...entry, path: key, level };
      return entry.directory && expanded.has(key)
        ? [row, ...fileRows(state, key, level + 1, expanded, foldersOnly)] : [row];
    });
  }

  function showFileNotice(message) {
    fileNotice = message;
    if (explorer?.isConnected) renderFileBrowser();
  }

  async function loadFolder(store, path) {
    const state = fileStores.get(store);
    const pending = { loading: true };
    state.folders.set(path, pending);
    if (store === currentStore) renderFileBrowser();
    try {
      const listed = await fileApi("list", store, path);
      if (state.folders.get(path) === pending) state.folders.set(path, listed);
    } catch (error) {
      if (state.folders.get(path) === pending) state.folders.set(path, { error: error.message });
    }
    if (store === currentStore) renderFileBrowser();
    return state.folders.get(path);
  }

  const openImports = () => btn("Open Cloud Imports", () => openEnvironmentFiles("imports"), "folder", "hc-link");
  async function openEnvironmentFiles(store, retainedOnly = false) {
    if (!fileOperation && !transfers.length) {
      const state = fileStores.get(store);
      state.retainedOnly = retainedOnly;
      state.selected.clear();
      state.active = "";
      state.folders.clear();
    }
    currentStore = fileOperation?.store || transfers[0]?.store || store;
    await move(filesTab);
    if (currentStore !== store)
      showFileNotice(stores[currentStore] + " remains open. Finish the current operation before opening " + stores[store] + ".");
  }

  let fileStatusRead = 0;
  async function refreshFileStatus() {
    const read = ++fileStatusRead;
    const cache = detailCache;
    delete cache[managedStatusRoute];
    renderFileBrowser();
    const status = await api(managedStatusRoute).catch(() => null);
    if (read !== fileStatusRead || tab !== filesTab || cache !== detailCache) return;
    if (status) cache[managedStatusRoute] = status;
    renderFileBrowser();
  }

  function fileAccess(publication, path) {
    const library = currentStore === "library", imports = currentStore === "imports";
    const access = info(["You", library ? "Read-only except retained folders" : imports ? "Read and write inside an agent folder" : "Read and write"],
      ["Cloud agents", library || imports ? "Read and write" : "No access"],
      ["Local agents", library ? "Read-only published copy" : imports ? "No access" : "Read and write"]);
    const state = publication?.status;
    const time = Number.isFinite(publication?.lastVerified) ? "Last verified " + when(publication.lastVerified) : "Last verification unavailable";
    return access + (path ? desc(path) : "") +
      (library ? desc("Publication · " + (state === "fresh" ? "Up to date" : state === "stale" ? "Not current" : "Unverified") +
        " · " + time + ". Later changes may not be published yet.") : "");
  }

  async function openFiles(store, path = "", focusStore = false) {
    if (fileOperation || (transfers.length && store !== currentStore)) return;
    previewJob?.abort();
    currentStore = store;
    filePreview = null;
    fileNotice = "";
    renderFileBrowser();
    if (focusStore) explorer?.querySelector('[aria-pressed="true"][data-store]')?.focus();
    const state = fileStores.get(store);
    // Ask for the files first. The service answers one check at a time and status takes longer.
    const listing = !state.folders.has("") || state.folders.get("").error || state.folders.get("").folderArchives
      ? loadFolder(store, "") : null;
    if (store === "library" || !detailCache[managedStatusRoute]) void refreshFileStatus();
    await listing;
    if (path) {
      state.expanded.add(path);
      await loadFolder(store, path);
    }
    if (store === currentStore && state.selected.size === 1) {
      const row = fileRows(state).find(item => state.selected.has(item.path));
      if (row && !row.directory) await inspectFile(store, row);
    }
  }

  async function inspectFile(store, row) {
    previewJob?.abort();
    const job = new AbortController();
    previewJob = job;
    const isText = /\.(?:md|markdown|txt)$/i.test(row.name);
    filePreview = { row, error: isText ? "Loading preview…" : "Preview supports compatible Markdown and plain text." };
    renderFileBrowser();
    if (!isText) return;
    try {
      const reply = await fileApi("preview", store, row.path, { signal: job.signal });
      if (previewJob !== job || job.signal.aborted || store !== currentStore || tab !== filesTab) return;
      const text = reply.markdown ?? reply.text;
      if (typeof text !== "string") throw Error("The file service returned an unsupported preview.");
      filePreview = { row, text, format: reply.format === "plain" ? "plain" : "markdown" };
    } catch (error) {
      if (previewJob !== job || job.signal.aborted || store !== currentStore || tab !== filesTab) return;
      filePreview = { row, error: error.message };
    }
    renderFileBrowser();
  }

  // The panel can show a draft or be closed while the FIFO keeps running.
  const transfers = [];
  let releaseTransfers, acquiring = false, finishedDuringReview;
  const transferRows = op => op.files || op.items;
  const transferName = op => ({ upload: "Import", download: "Export", archive: "ZIP", delete: "Delete", move: "Move" })[op.type];

  function enqueue(op) {
    if (!op || acquiring || op.stage !== "review" || (op.type === "move" && !op.folderRef) || (op.type === "upload" && !canUpload(op))) return;
    if (transfers.length && op.type === "download" && (!op.items[0].sourceRef ||
        !fileStores.get(op.store).folders.get("")?.capabilities?.includes("download-source-v1"))) {
      showFileNotice("Wait for transfers to finish or review the service update to queue downloads.");
      return;
    }
    if (transfers.length && !fileStores.get(op.store).folders.get("")?.capabilities?.includes("write-results-v1")) {
      showFileNotice("Wait for this older service to finish the current transfer.");
      return;
    }
    const append = () => {
      op.queued = transfers.length > 0;
      op.stage = "waiting";
      if (finishedDuringReview) {
        op.previous = completedRows(finishedDuringReview);
        finishedDuringReview = null;
      }
      transfers.push(op);
      if (op.type !== "download") fileOperation = transfers[0];
      renderFileBrowser();
      if (transfers.length === 1) void processTransfers();
    };
    if (releaseTransfers) return append();
    acquiring = true;
    navigator.locks.request("hcm-file-transfers", { ifAvailable: true }, lock => {
      acquiring = false;
      if (!lock) {
        if (fileOperation === op) fileOperation = null;
        showFileNotice("Transfers are active in another HCM tab. Finish them there first.");
        return;
      }
      return new Promise(resolve => {
        releaseTransfers = resolve;
        append();
      });
    });
  }

  async function saveFile(op) {
    const row = op.items[0];
    try {
      const contents = op.type === "archive" ? await fileApi("archive", op.store, "", { body: op.body })
        : await fileApi("download", op.store, row.path, { source: row.sourceRef, queued: op.queued });
      const address = URL.createObjectURL(contents), link = document.createElement("a");
      link.href = address;
      link.download = row.name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(address), 10000);
      op.results.push([row.path, "Sent to browser"]);
    } catch (error) {
      op.results.push([row.path, "Refused"]);
      op.message = error.message;
    }
    op.index++;
    op.stage = "done";
  }

  async function processTransfers(choice) {
    const op = transfers[0];
    if (!op || op.stage === "working" || op.paused) return;
    const first = op.results.length;
    op.checked = false;
    op.stage = "working";
    renderFileBrowser();
    if (op.type === "upload") await runUpload(op, choice);
    else if (op.type === "move") await runMove(op);
    else if (op.type === "delete") await runDelete(op);
    else await saveFile(op);
    if (op.stage !== "done") {
      if (fileOperation?.stage !== "review") fileOperation = op;
      renderFileBrowser();
      if (fileOperation === op) explorer?.querySelector('[data-fs="skip"],[data-fs="review-upload-again"]')?.focus();
      return;
    }
    const interrupted = op.recovery || op.message || op.results.slice(first).some(([, result]) => result === "Uncertain");
    if (!op.stop && interrupted && (transfers.length > 1 || fileOperation?.stage === "review" || op.index < transferRows(op).length)) {
      op.paused = true;
      if (fileOperation?.stage !== "review") fileOperation = op;
      renderFileBrowser();
      return;
    }
    advanceTransfers(op);
  }

  function completedRows(op) {
    return [...(op.previous || []), ...op.results.map(([name, outcome, reason, type = op.type, target]) =>
      [name, outcome, reason, type, target])];
  }

  function advanceTransfers(op) {
    transfers.shift();
    if (op.stop) {
      for (const job of transfers) {
        for (const row of transferRows(job)) op.results.push([row.path || row.name, "Unstarted", "", job.type]);
      }
      transfers.length = 0;
    }
    const next = transfers[0];
    if (next) {
      next.previous = completedRows(op);
      if (fileOperation === op) fileOperation = next;
      void processTransfers();
    } else {
      releaseTransfers();
      releaseTransfers = null;
      if (op.type === "download" && !fileOperation && !op.previous) {
        fileNotice = op.message || op.items[0].name + " · Sent to browser";
      } else if (fileOperation?.stage === "review") finishedDuringReview = op;
      else fileOperation = op;
      renderFileBrowser();
    }
  }

  function stopTransfers() {
    const op = transfers[0];
    if (!op) return;
    op.stop = true;
    if (op.stage === "working") { renderFileBrowser(); return; }
    op.stage = "done";
    op.paused = false;
    advanceTransfers(op);
  }

  function selectFile(row, event = {}, toggleFolder = false) {
    const state = fileStores.get(currentStore);
    if (!row.path) {
      state.selected.clear();
      fileNotice = "";
      toggleFolder = false;
    } else if (event.shiftKey && state.active) {
      const rows = fileRows(state);
      const ends = [state.active, row.path].map(path => rows.findIndex(entry => entry.path === path));
      if (ends.every(index => index >= 0))
        state.selected = new Set(rows.slice(Math.min(...ends), Math.max(...ends) + 1).map(entry => entry.path));
    } else if (event.ctrlKey || event.metaKey) {
      if (state.selected.has(row.path)) state.selected.delete(row.path);
      else state.selected.add(row.path);
    } else state.selected = new Set([row.path]);
    state.active = row.path;
    previewJob?.abort();
    filePreview = null;
    if (toggleFolder && row.directory) {
      const store = currentStore;
      if (state.expanded.has(row.path)) state.expanded.delete(row.path);
      else {
        state.expanded.add(row.path);
        if (!state.folders.has(row.path)) void loadFolder(store, row.path);
      }
    }
    if (state.selected.size === 1 && state.selected.has(row.path) && !row.directory) {
      explorer?.classList.add("hc-preview-open");
      void inspectFile(currentStore, row);
    } else renderFileBrowser();
  }

  // An empty path means root; null means there is no safe default.
  const importPath = path => {
    const [profile, ...parts] = path.split("/");
    return (profile === "default" ? "/opt/data" : "/opt/data/profiles/" + profile) + "/imports/" + parts.join("/");
  };
  const singleAgent = rows => rows.every(row => row.path.includes("/") &&
    row.path.split("/")[0] === rows[0].path.split("/")[0]);
  const libraryNotice = "Cloud Library is read-only in HCM. Upload files through Cloud Imports instead.";

  function uploadDestination(state, selected) {
    if (currentStore === "imports" && !state.selected.size) return null;
    if (!state.selected.size) return "";
    if (selected.length !== state.selected.size) return null;
    const paths = new Set(selected.map(row => row.directory ? row.path : fileParent(row.path)));
    return paths.size === 1 ? [...paths][0] : null;
  }

  async function beginUpload(files, destination) {
    const store = currentStore, state = fileStores.get(store);
    if (acquiring || fileOperation || !state.folders.get("")?.entries || !files.length) return;
    if (store === "library") return showFileNotice(libraryNotice);
    if (store === "imports" && !destination) return showFileNotice("Select one Cloud agent folder before uploading.");
    if (destination == null) return showFileNotice("Select one destination folder or files in the same folder.");
    if (destination && !state.folders.get("").capabilities?.includes("move-v1"))
      return showFileNotice("Review the service update to upload into folders, or select the store root.");
    if (files.length > 1 && !state.folders.get("").capabilities?.includes("write-results-v1")) {
      showFileNotice("This older service supports one reviewed upload at a time. Review the service update in Components → Managed Hermes.");
      return;
    }
    const names = new Set();
    for (const file of files) {
      const key = file.name;
      if (!file.name || file.name === "." || file.name === ".." || file.name.normalize("NFC") !== file.name
          || /[/\\:\p{C}]/u.test(file.name) || new TextEncoder().encode(file.name).length > 255
          || names.has(key) || file.size > fileLimit) {
        showFileNotice("Choose uniquely named files of at most 256 MiB. Review unsupported characters and names that differ only in case.");
        return;
      }
      names.add(key);
    }
    previewJob?.abort();
    filePreview = null;
    const op = fileOperation = { store, type: "upload", stage: "review", files, destination, index: 0, results: [],
      openFolders: new Set() };
    renderFileBrowser();
    if (state.folders.get("").capabilities?.includes("move-v1")) await selectDestination(destination);
    if (fileOperation !== op) return;
    renderFileBrowser();
    explorer?.querySelector('[data-fs="start-upload"]')?.focus();
  }

  // Root uploads to an older service have no folder reference to compare.
  const canUpload = op => !!op.folderRef || (!op.destination && !op.message &&
    !fileStores.get(op.store).folders.get("")?.capabilities?.includes("move-v1"));

  async function runUpload(op, choice) {
    if (!op || op.type !== "upload") return;
    if (choice === "skip") {
      op.results.push([fileJoin(op.destination, op.files[op.index++].name), "Skipped"]);
      op.ticket = null;
    }
    while (op.index < op.files.length && !op.stop) {
      const file = op.files[op.index], path = fileJoin(op.destination, file.name);
      try {
        if (!op.ticket) {
          const ticket = await fileApi("review", op.store, path, { body: "" });
          if (typeof ticket.approval !== "string" || !ticket.approval || typeof ticket.overwrite !== "boolean")
            throw Error("Incomplete upload review. Check the destination and review the file again.");
          // Older services omit the reference. Accept that for an explicit root upload only.
          if (ticket.folderRef === undefined ? op.destination : ticket.folderRef !== op.folderRef) {
            op.index = op.files.length;
            for (const waiting of op.files.slice(op.results.length)) op.results.push([fileJoin(op.destination, waiting.name), "Refused"]);
            op.message = ticket.folderRef === undefined
              ? "This service cannot verify a folder upload. Upload to the store root or review the service update in Components → Managed Hermes."
              : "The destination folder changed. Nothing was sent. Refresh the store and select the folder again.";
            break;
          }
          op.ticket = ticket;
          if (op.stop) break;
          if (op.ticket.overwrite) {
            op.stage = "conflict";
            renderFileBrowser();
            explorer?.querySelector('[data-fs="skip"]')?.focus();
            return;
          }
        }
        const { approval } = op.ticket;
        const result = await fileApi("upload", op.store, path, { body: file, approval });
        const modern = fileStores.get(op.store).folders.get("")?.capabilities?.includes("write-results-v1");
        if (result.uploaded !== true || (modern && (result.outcome !== "saved" ||
            !["unchanged", "recovery-required"].includes(result.environment)))) throw Object.assign(Error("The upload result is unknown. Refresh the destination."), { uncertain: true });
        if (op.store === "imports") op.folderRef = result.folderRef;
        op.results.push([path, "Saved"]);
        op.index++;
        op.ticket = null;
        renderFileBrowser();
        if (result.environment === "recovery-required") {
          op.recovery = true;
          op.message = "The file was saved. Review the affected writer in Agents before another upload.";
          break;
        }
      } catch (error) {
        if (error.reviewRequired && !op.stop) {
          op.ticket = null;
          op.stage = "review-again";
          op.message = error.message;
          renderFileBrowser();
          explorer?.querySelector('[data-fs="review-upload-again"]')?.focus();
          return;
        }
        op.recovery = error.recovery;
        op.results.push([path, error.uncertain ? "Uncertain" : "Refused"]);
        op.message = error.message;
        op.index++;
        break;
      }
    }
    const saved = op.results.findLast(([, outcome]) => outcome === "Saved");
    const state = fileStores.get(op.store);
    if (saved && fileOperation === op) {
      state.active = saved[0];
      state.selected = new Set([saved[0]]);
    }
    for (let folder = op.destination; folder; folder = fileParent(folder)) state.expanded.add(folder);
    // Writing changes the folder's own entry in its parent, so refresh both.
    await Promise.all([...new Set([op.destination, fileParent(op.destination)])].map(path => loadFolder(op.store, path)));
    op.stage = "done";
  }

  function selectionRoots(state) {
    const selected = state.selected;
    return fileRows(state).filter(row => selected.has(row.path)
      && !row.path.split("/").slice(0, -1).some((_, i) => selected.has(row.path.split("/").slice(0, i + 1).join("/"))));
  }

  function reviewSelection(type, state) {
    if (acquiring || fileOperation || (type === "delete" && transfers.length)) return;
    const items = selectionRoots(state);
    if (!items.length || items.some(row => !row.sourceRef))
      return showFileNotice("Refresh and select the entries again.");
    const body = JSON.stringify({ items: items.map(({ path, sourceRef }) => ({ path, sourceRef })) });
    if (items.length > 100 || new TextEncoder().encode(body).length > moveLimit)
      return showFileNotice("Select a smaller group of at most 100 files or folders.");
    const now = new Date(), pad = n => String(n).padStart(2, "0");
    const name = `${currentStore}-${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}.zip`;
    fileOperation = { store: currentStore, type, items, body, name, stage: "review", results: [], index: 0 };
    renderFileBrowser();
    const input = explorer.querySelector('[name="archiveName"]');
    if (input) {
      input.focus();
      input.setSelectionRange(0, name.length - 4);
    } else explorer.querySelector('[data-fs="cancel"]')?.focus();
  }

  function startArchive(op) {
    const input = explorer.querySelector('[name="archiveName"]');
    const stem = input.value.trim().replace(/\.zip$/i, "").trim();
    const name = stem + ".zip";
    if (!stem || /^\.+$/.test(stem) || /[<>"|?*\/\\:\p{C}]/u.test(name) || new TextEncoder().encode(name).length > 255) {
      input.setCustomValidity("Enter a shorter ZIP name without path separators or special characters.");
      input.reportValidity();
      return;
    }
    // One transfer represents the whole archive. The source selection stays in the request body.
    op.refreshPaths = new Set(op.items.map(row => fileParent(row.path)));
    op.items = [{ name, path: name }];
    enqueue(op);
  }

  async function runDelete(op) {
    const state = fileStores.get(op.store);
    // As with uploads, refresh the containing folder's own entry as well.
    op.refreshPaths = new Set(op.items.flatMap(row => {
      const parent = fileParent(row.path);
      return [parent, fileParent(parent)];
    }));
    previewJob?.abort();
    filePreview = null;
    try {
      const reply = await fileApi("delete", op.store, "", { body: op.body });
      if (!["unchanged", "recovery-required"].includes(reply.environment) || !Array.isArray(reply.results) ||
          reply.results.length !== op.items.length || reply.results.some((row, i) => row?.index !== i ||
            !["deleted", "refused", "unstarted", "uncertain"].includes(row.outcome)))
        throw Object.assign(Error("Deletion could not be verified. Refresh and check the selected paths."), { uncertain: true });
      op.results = reply.results.map(({ index, outcome, reason }) => [op.items[index].path, outcome[0].toUpperCase() + outcome.slice(1), reason]);
      if (reply.environment === "recovery-required") {
        op.recovery = true;
        op.message = "Review the affected writer in Agents before making another change.";
      } else if (reply.results.some(row => row.outcome === "unstarted"))
        op.message = "Check the folders and select a smaller group to finish unstarted deletions.";
    } catch (error) {
      op.results = op.items.map(row => [row.path, error.uncertain ? "Uncertain" : "Refused"]);
      op.message = error.message;
    }
    op.index = op.items.length;
    state.selected.clear();
    state.active = "";
    explorer?.classList.remove("hc-preview-open");
    for (const path of state.folders.keys()) {
      if (op.items.some(item => path === item.path || path.startsWith(item.path + "/"))) {
        state.folders.delete(path);
        state.expanded.delete(path);
      }
    }
    await Promise.all([...op.refreshPaths].map(path => loadFolder(op.store, path)));
    op.stage = "done";
  }

  async function beginMove(destination) {
    const store = currentStore, state = fileStores.get(store);
    if (acquiring || fileOperation || !state.folders.get("")?.capabilities?.includes("move-v1")) return;
    const items = selectionRoots(state).filter(row => row.sourceRef);
    if (!items.length || store === "library") return;
    if (store === "imports" && (!singleAgent(items) || (destination !== undefined &&
        destination.split("/")[0] !== items[0].path.split("/")[0])))
      return showFileNotice("Move files within a single Cloud agent’s imports folder.");
    previewJob?.abort();
    filePreview = null;
    fileOperation = { store, type: "move", stage: "review", destination, items, results: [], index: 0,
      openFolders: new Set([""]), refreshPaths: new Set() };
    renderFileBrowser();
    if (destination !== undefined) {
      const target = await selectDestination(destination);
      if (target && fileOperation?.destination === destination) enqueue(fileOperation);
    } else {
      explorer?.querySelector('[data-fs="destination"]')?.focus();
    }
  }

  async function selectDestination(path) {
    const op = fileOperation, state = fileStores.get(op.store);
    const row = [...fileRows(state), ...fileRows(state, "", 1, op.openFolders, true)]
      .find(entry => entry.path === path && entry.directory);
    op.destination = path;
    op.folderRef = null;
    op.message = "";
    const found = state.folders.get(path);
    const target = found?.folderRef && (!path || found.folderSourceRef === row?.sourceRef)
      ? found : await loadFolder(op.store, path);
    if (fileOperation !== op || op.destination !== path) return false;
    if (!target?.folderRef || (path && target.folderSourceRef !== row?.sourceRef)) {
      op.message = "The destination changed or cannot be verified. Refresh the explorer and select it again.";
      renderFileBrowser();
      return false;
    }
    op.folderRef = target.folderRef;
    renderFileBrowser();
    return true;
  }

  async function runMove(op) {
    const state = fileStores.get(op.store), folderRef = op.folderRef;
    const snapshots = new Set([op.destination]);
    op.refreshPaths = snapshots;
    const encoder = new TextEncoder();
    while (op.index < op.items.length && !op.stop) {
      const batch = [], start = op.index;
      let packed;
      for (const row of op.items.slice(start, start + 100)) {
        if (batch.length && (row.directory || batch[0].directory)) break;
        const trial = [...batch, row];
        const json = JSON.stringify({ folderRef, items: trial.map(({ path, sourceRef }) => ({ path, sourceRef })) });
        if (encoder.encode(json).length > moveLimit) break;
        packed = json;
        batch.push(row);
      }
      if (!batch.length) {
        op.message = "The next move exceeds the request limit. Select a shorter path or move a smaller selection.";
        break;
      }
      for (const row of batch) snapshots.add(fileParent(row.path));
      try {
        const reply = await fileApi("move", op.store, op.destination, { body: packed });
        const tail = reply.results?.findIndex?.(row => row?.outcome === "unstarted") ?? -1;
        if (!["unchanged", "recovery-required"].includes(reply.environment) ||
            !Array.isArray(reply.results) || reply.results.length !== batch.length ||
            reply.results.some((row, i) => !row || row.index !== i || (tail >= 0 && i >= tail && row.outcome !== "unstarted") || !["moved", "skipped", "refused", "unstarted", "uncertain"].includes(row.outcome)))
          throw Object.assign(Error("The move result is unknown. Check both locations."), { uncertain: true });
        for (const result of reply.results) {
          if (result.outcome === "unstarted") break;
          const row = batch[result.index];
          op.results.push([row.path, result.outcome[0].toUpperCase() + result.outcome.slice(1), result.reason, op.type,
            result.outcome === "moved" ? fileJoin(op.destination, row.name) : undefined]);
          if (result.outcome === "refused") op.message = result.reason || "The move was refused.";
          if (result.outcome === "moved" && fileOperation === op) {
            state.selected.delete(row.path);
            const destination = fileJoin(op.destination, row.name);
            state.selected.add(destination);
            if (state.active === row.path) state.active = destination;
          }
        }
        op.index += tail < 0 ? batch.length : tail;
        op.writer = reply.environment === "unchanged" ? reply.writer : null;
        renderFileBrowser();
        if (reply.environment === "recovery-required") {
          op.recovery = true;
          op.message = "Review the affected writer in Agents. Completed moves have been kept.";
          break;
        }
        if (tail === 0) op.message = "No progress in this batch. Check the writer and review a smaller selection.";
        if (op.message || reply.results.some(row => row.outcome === "uncertain")) break;
      } catch (error) {
        for (const row of batch) op.results.push([row.path, error.uncertain ? "Uncertain" : "Refused"]);
        op.index += batch.length;
        op.message = error.message;
        break;
      }
    }
    for (let folder = op.destination; folder; folder = fileParent(folder)) state.expanded.add(folder);
    await Promise.all([...snapshots].map(path => loadFolder(op.store, path)));
    op.stage = "done";
  }

  async function revealTransferFile(path) {
    const op = fileOperation, store = op.store, state = fileStores.get(store);
    const parents = path.split("/").slice(0, -1);
    for (let depth = 0; depth <= parents.length; depth++) {
      const parent = parents.slice(0, depth).join("/");
      state.expanded.add(parent);
      await loadFolder(store, parent);
      if (fileOperation !== op || tab !== filesTab) return;
    }
    const index = fileRows(state).findIndex(row => row.path === path);
    if (index === -1) {
      op.message = "The selected file is no longer visible. Refresh its folder before making another change.";
      renderFileBrowser();
      return;
    }
    closeFileOperation(true);
    state.selected = new Set([path]);
    state.active = path;
    explorer.querySelector(".hc-explorer-tree").scrollTop = (index + 1) * rowHeight;
    renderFileBrowser();
    drawFileRows(path);
  }

  function closeFileOperation(showTree = false) {
    const type = fileOperation.type;
    const head = transfers[0];
    fileOperation = finishedDuringReview || (!showTree && head?.stage !== "working" ? head : null);
    finishedDuringReview = null;
    if (showTree) explorer.classList.remove("hc-preview-open");
    renderFileBrowser();
    explorer.querySelector(type === "move" ? '[data-fs="move"]' : '[name="hcmFile"]')?.focus();
  }

  const fileButton = (name, action, image = "", attrs = "", variant = "") =>
    '<button class="hc-btn ' + variant + '" data-fs="' + action + '" ' + attrs + '>' +
      (image ? icon(image) : "") + esc(name) + '</button>';

  function renderDestinationPicker(op, state) {
    const rows = [{ path: "", name: stores[op.store], level: 0 },
      ...fileRows(state, "", 1, op.openFolders, true)];
    return '<div class="hc-destination-tree" role="group" aria-label="Destination folders">' + rows.map(row => {
      const open = op.openFolders.has(row.path);
      const path = 'data-folder="' + esc(row.path) + '"';
      const unavailable = (op.store === "imports" && row.path.split("/")[0] !== op.items[0].path.split("/")[0]) || op.items.some(item => item.directory &&
        (row.path === item.path || row.path.startsWith(item.path + "/")));
      const expanded = ' aria-expanded="' + open + '"';
      const issue = open ? state.folders.get(row.path)?.error : "";
      return '<div class="hc-destination-row" data-depth="' + row.level + '">' +
        fileButton((open ? "Collapse " : "Expand ") + row.name, "destination-toggle", open ? "down" : "right",
          path + expanded + ' aria-label="' + esc((open ? "Collapse " : "Expand ") + row.name) + '"', "hc-folder-toggle") +
        fileButton(row.name, "destination", "folder", path + ' aria-pressed="' +
          (op.destination === row.path) + '"' + (unavailable ? " disabled" : "")) +
        '</div>' + (issue ? '<p role="status">' + esc(issue) + '</p>' : '');
    }).join("") + '</div>';
  }

  function renderFileOperation() {
    const op = fileOperation;
    const panel = explorer.querySelector(".hc-file-operation");
    panel.hidden = !op;
    if (!op) { panel.innerHTML = ""; return; }
    const focused = panel.contains(document.activeElement) ? document.activeElement.dataset : null;
    const state = fileStores.get(op.store);
    const cancel = fileButton("Cancel", "cancel");
    const stop = op.stop ? fileButton("Stopping…", "stop", "", "disabled") : fileButton("Stop remaining", "stop");
    const isUpload = op.type === "upload";
    const pending = (isUpload ? op.files : op.items).slice(op.index);
    const label = stores[op.store] + " / " + (op.type === "download" ? op.items[0].path : op.destination ?? "");
    const prior = op.previous || [];
    const waiting = transfers.slice(1);
    let title, content, buttons;
    if (op.stage === "review-again") {
      title = "Review " + label + (op.destination ? "/" : "") + op.files[op.index].name + " again";
      content = '<p>Keep completed files and check this destination before continuing.</p>';
      buttons = fileButton("Review destination", "review-upload-again", "scan", "", "hc-primary") + stop;
    } else if (op.stage === "review" && ["archive", "delete"].includes(op.type)) {
      const archive = op.type === "archive";
      title = archive ? "Download as ZIP" : "Delete selected items?";
      content = desc(stores[op.store]) + '<ul class="hc-transfer-list">' + op.items.map(row =>
        '<li>' + esc(row.path) + (row.directory ? "/" : "") + '</li>').join("") + '</ul>' +
        (archive ? '<label>File name<input name="archiveName" value="' + esc(op.name) + '"></label>' + desc("Folders include all their contents.")
          : desc("Selected items and all folder contents will be permanently deleted. This cannot be undone."));
      buttons = cancel + (archive ? fileButton("Download", "start-archive", "download", "", "hc-primary")
        : fileButton("Delete permanently", "start-delete", "remove", "", "hc-danger"));
    } else if (op.stage === "review") {
      title = isUpload ? "Upload to " + label : "Move within " + stores[op.store];
      content = isUpload
        ? '<ul class="hc-transfer-list">' + op.files.map(file => '<li><span>' + esc(fileJoin(op.destination, file.name)) +
          '</span><strong>' + file.size.toLocaleString() + ' bytes</strong></li>').join("") + '</ul>' +
          '<p class="hc-transfer-info">' + esc(op.destination ? "Files go to " + stores[op.store] + " / " + op.destination + "."
            : "Files go to the store root.") + ' Review each existing file separately.</p>'
        : '<ul class="hc-transfer-list">' + op.items.map(item => '<li>' + esc(item.path) + '</li>').join("") +
          '</ul><h3>Move to…</h3>' + renderDestinationPicker(op, state) +
          '<p>' + esc(op.destination === undefined ? "Choose a destination folder." : label) + '</p>' +
          '<p>Existing references may stop working after a move.</p>';
      buttons = (isUpload ? fileButton("Confirm upload", "start-upload", "up", canUpload(op) ? "" : "disabled", "hc-primary")
        : fileButton("Move here", "start-move", "folder", op.folderRef ? "" : "disabled", "hc-primary")) + cancel;
    } else if (op.stage === "conflict") {
      title = "Replace " + op.files[op.index].name + "?";
      content = desc("Import to " + stores[op.store] + (op.destination ? " / " + op.destination : " root") + " · Waiting for your decision");
      buttons = fileButton("Replace", "replace", "check") + fileButton("Skip", "skip", "", "", "hc-primary") + stop;
    } else {
      title = op.paused ? "Transfers stopped" : op.stage === "done" ? "Transfer results" :
        waiting.length || prior.length ? "Transfers · " + stores[op.store] :
        op.type === "delete" ? "Deleting from " + stores[op.store] : op.type === "archive" ? "Creating ZIP" :
        op.type === "download" ? "Exporting from " + label : isUpload ? "Uploading to " + label : "Moving to " + label;
      content = op.stage === "done" || op.type === "move" && (waiting.length || prior.length)
        ? desc(["archive", "delete"].includes(op.type) ? stores[op.store] : op.type === "download" ? "Source · " + label : "Destination · " + label) : "";
      buttons = op.stage === "done" ? fileButton("Close", "cancel") : stop;
    }
    if (op.stage !== "review") {
      const rows = prior.concat(op.results);
      const uncertain = rows.filter(([, outcome]) => outcome === "Uncertain").length;
      const count = rows.filter(([, outcome]) => outcome !== "Unstarted").length - uncertain;
      const total = rows.length + pending.length + waiting.reduce((n, job) => n + transferRows(job).length, 0);
      const active = op.stage === "working" && pending.length;
      const queued = total - rows.length - (active ? 1 : 0);
      if (op.stage === "done" && op.results.some(([, outcome]) => outcome === "Uncertain"))
        title = isUpload ? "Check the destination" : op.type === "delete" ? "Check the selected folders" : "Check both locations";
      content += '<p class="hc-transfer-info" role="status">Transfers · ' + esc(stores[op.store]) +
        ' · ' + count + ' of ' + total + ' finished' + (uncertain ? ' · ' + uncertain + ' uncertain' : '') +
        (active ? ' · 1 working' + (queued ? ' · ' + queued + ' waiting' : '') : '') + '</p>';
      if (op.type === "move") content += desc("Old references may stop working after a move.");
      if (op.type === "move" && op.stage === "working" && op.index && pending.length) {
        content += desc(op.results.filter(([, result]) => result === "Moved").length + " of " +
          op.items.length + " moved. Checking the next group.");
        if (op.writer === "resumed" || op.writer === "stopped")
          content += desc((op.store === "safe" ? "Local" : "Cloud") + " Hermes · " +
            (op.writer === "resumed" ? "Writer resumed" : "Writer remained stopped"));
      }
      const compact = op.type === "move" && active && op.items.length > 12;
      if (compact) content += '<details><summary>' + esc(pending[0].path) + ' · View all files</summary>';
      content += '<ul class="hc-transfer-list">' + rows.map(([name, outcome, reason, type = op.type, target]) =>
        '<li><span>' + (prior.length || waiting.length || type !== op.type ? transferName({ type }) + ' · ' : '') + esc(name) + ' · ' + esc(outcome) + (reason ? '<small>' + esc(reason) + '</small>' : '') +
        '</span>' + (op.stage === "done" && !op.paused && (target || outcome === "Saved" || (type === "move" && outcome === "Skipped"))
          ? fileButton(target || type === "upload" ? "Reveal file" : "Show original", "reveal", "folder",
            'data-file="' + esc(target || name) + '" aria-label="' + esc((target || type === "upload" ? "Reveal " : "Show original ") + (target || name)) + '"')
          : '') + '</li>').join("") +
        pending.map((row, index) => {
          const conflict = op.stage === "conflict" && index === 0;
          const moving = index === 0 && op.stage === "working" && op.type === "move";
          const name = moving ? "Move " + row.path + " → " + (op.destination || "/") : row.path || row.name;
          return '<li' + (conflict ? ' class="hc-transfer-conflict"' : '') + '><span>' + esc(name) + '</span><strong>' +
            (conflict ? 'Already exists' : op.stage === "done" ? 'Unstarted' :
              moving ? "Moving" : index === 0 && op.stage === "working" ? transferName(op) + " in progress" : 'Waiting') + '</strong></li>';
        }).join("") + waiting.map(job => transferRows(job).map(row =>
          '<li><span>' + transferName(job) + ' · ' + esc(row.path || row.name) + (job.type === 'move' ? ' → ' + esc(job.destination || '/') : '') +
          '</span><strong>Waiting</strong></li>').join("")).join("") + '</ul>';
      if (compact) content += '</details>';
      if (op.stage === "working" && op.type === "delete") {
        content += desc("Keep HCM open until deletion finishes.");
        buttons = "";
      } else if (op.stage === "working") {
        content += desc("Keep HCM open. Stop remaining lets the current request finish.");
        buttons = fileButton("Back to files", "hide-transfers", "back") + stop;
      }
      if (op.paused) {
        content += desc("Resolve the issue and refresh before continuing. Only untouched items will run.");
        buttons = fileButton("Back to files", "hide-transfers", "back") +
          fileButton("Continue remaining", "continue", "right", op.checked ? "" : "disabled") + stop;
      }
      if (op.stage === "conflict") {
        const file = op.files[op.index];
        const size = op.ticket.existingBytes;
        content += info(["Existing", Number.isSafeInteger(size) ? size.toLocaleString() + " bytes" : "Size unavailable"],
            ["Incoming", file.size.toLocaleString() + " bytes"]) +
          '<p>Replace overwrites this file. Skip keeps the existing copy.</p>';
      }
      if (op.stage === "done" && op.stop && pending.length)
        content += '<p>Stopped after ' + op.index + ' of ' + (isUpload ? op.files.length : op.items.length) +
          '. Completed files have been kept.</p>';
      if (op.stage === "done" && op.type === "move") {
        const remaining = pending.length + op.results.filter(([, outcome]) => outcome === "Unstarted").length;
        if (remaining && !op.paused) content += msg(remaining + " unstarted. Review the source folders and select a smaller group to continue.", "note");
        if (op.results.some(([, outcome]) => outcome === "Uncertain"))
          content += msg("Check both locations before retrying. A move may already have been saved.", "note");
      }
      if (op.stage === "done" && op.store === "imports") {
        for (const [path, outcome] of rows) if (outcome === "Saved")
          content += '<p class="hc-import-path"><code>' + esc(importPath(path)) + '</code>' +
            fileButton("Copy path", "copy-path", "copy") + '</p>';
      }
    }
    if (op.message && !(op.type === "move" && op.results.some(([, outcome]) => outcome === "Uncertain")))
      content += '<p role="alert">' + esc(op.message) + '</p>';
    if (op.recovery) buttons = fileButton("Review recovery in Agents", "recovery") + buttons;
    if (op.paused || (op.stage === "done" && op.results.some(([, outcome]) => outcome === "Uncertain"))) {
      buttons = fileButton(isUpload ? "Refresh destination" : op.type === "move" ? "Refresh both folders" : "Refresh source", "refresh-transfer") + buttons;
    }
    const html = '<h2 id="hc-transfer-heading">' + esc(title) + '</h2>' + content +
      '<div class="hc-actions">' + buttons + '</div>';
    if (panel.innerHTML === html) return;
    const scroll = panel.scrollTop;
    const expanded = panel.querySelector("details[open]");
    panel.innerHTML = html;
    const details = panel.querySelector("details");
    if (expanded && details) details.open = true;
    for (const row of panel.querySelectorAll("[data-depth]")) row.style.setProperty("--depth", row.dataset.depth);
    panel.scrollTop = scroll;
    if (focused) [...panel.querySelectorAll("[data-fs]")].find(button =>
      button.dataset.fs === focused.fs && button.dataset.folder === focused.folder &&
      button.dataset.file === focused.file)?.focus({ preventScroll: true });
  }

  const folderLabels = { active: "Active", retained: "Retained", unassigned: "Unassigned", review: "Needs review" };

  function folderDialog(row) {
    const store = currentStore, state = fileStores.get(store), root = state.folders.get("");
    const dialog = document.createElement("dialog");
    dialog.className = "hc-card hc-switch-review hc-folder-review";
    dialog.setAttribute("aria-labelledby", "hc-folder-title");
    const button = (title, action, attrs = "") => `<button class="hc-btn" data-folder="${action}" ${attrs}>${esc(title)}</button>`;
    const active = root.entries.filter(item => item.folderStatus === "active");
    const title = row ? `Retained folder · ${row.name}` : "Protected folder archives";
    const options = active.map(item => `<option>${esc(item.name)}</option>`).join("");
    const menu = row ? desc("This folder has no current agent. Choose an action to review.") +
      actions(button("Download ZIP", "download"), button("Archive", "archive"), button("Delete permanently", "delete")) +
      (options ? `<label>Destination agent <select>${options}</select></label>` + actions(button("Reassign to agent", "reassign")) : "") :
      desc("Private ZIPs are not published. Restoring keeps the ZIP and requires the original name to be free.") +
      root.folderArchives.map((item, i) => section(desc(item.name + " · " + new Date(item.created * 1000).toLocaleString()) +
        actions(button("Download ZIP", "zip", `data-index="${i}"`), button("Restore", "restore", `data-index="${i}"`)))).join("");
    const display = content => {
      dialog.innerHTML = `<h2 id="hc-folder-title">${esc(title)}</h2>` + desc(stores[store]) + content +
        '<p role="alert"></p>' + actions(button("Cancel", "cancel", "autofocus"));
    };
    let pending, busy = false;
    display(menu);
    explorer.append(dialog);
    dialog.addEventListener("close", () => dialog.remove());
    dialog.addEventListener("cancel", event => { if (busy) event.preventDefault(); });
    dialog.addEventListener("click", async event => {
      const hit = event.target.closest("[data-folder]");
      if (!hit || busy) return;
      const action = hit.dataset.folder, archive = root.folderArchives[hit.dataset.index];
      if (action === "cancel") return dialog.close();
      if (action === "download") {
        dialog.close();
        selectFile(row);
        return reviewSelection("archive", state);
      }
      busy = true;
      hit.disabled = true;
      try {
        if (action === "zip") {
          const url = URL.createObjectURL(await fileApi("folder-zip", store, archive.id));
          const link = document.createElement("a");
          link.href = url;
          link.download = archive.name + ".zip";
          link.click();
          setTimeout(() => URL.revokeObjectURL(url), 10000);
        } else if (action === "confirm") {
          if (pending.request.action === "delete" && dialog.querySelector("input").value !== pending.name)
            throw Error("Type the folder name exactly to confirm deletion.");
          await fileApi("folder", store, pending.name, { body: JSON.stringify(pending.request) });
          dialog.close();
          state.folders.clear();
          state.expanded = new Set([""]);
          state.active = "";
          state.selected.clear();
          state.retainedOnly = false;
          filePreview = null;
          void refreshFileStatus();
          await loadFolder(store, "");
          showFileNotice("Folder action completed." + (store === "library" ? " Local sees changes after publication." : ""));
        } else {
          const name = row?.name || archive.name;
          const target = action === "reassign" ? dialog.querySelector("select").value : archive?.id || "";
          const review = await fileApi("folder", store, name, { body: JSON.stringify({ action, target }) });
          pending = { name, request: { action, target, approval: review.approval } };
          const effect = { reassign: `Move ${name} into ${target}/${name}/ without merging.`,
            delete: `Permanently delete ${name} and all its contents. This cannot be undone.`,
            restore: `Restore ${name}/ to its original store. Keep the archived ZIP.`,
            archive: `Save and verify a private ZIP of ${name}, then remove the original folder from this store.` }[action];
          display(desc(effect) + desc((review.files === null ? "Archive: " : `${review.files} files · `) +
            review.bytes.toLocaleString() + " bytes") + (store === "library" ? desc("The Local copy changes after publication.") : "") +
            (action === "delete" ? `<label>Type ${esc(name)} to confirm <input autocomplete="off"></label>` : "") +
            actions(button("Confirm " + (action === "reassign" ? "reassignment" : action), "confirm")));
          dialog.querySelector("input, [data-folder=cancel]").focus();
        }
      } catch (error) {
        dialog.querySelector('[role="alert"]').textContent = error.message;
      } finally {
        hit.disabled = false;
        busy = false;
      }
    });
    dialog.showModal();
  }

  function drawFileRows(focusPath) {
    const state = fileStores.get(currentStore);
    const tree = explorer.querySelector(".hc-explorer-tree"), paper = tree.firstElementChild;
    const rows = [{ name: stores[currentStore], path: "", directory: true, level: 0 }, ...fileRows(state)];
    const top = Math.floor(tree.scrollTop / rowHeight);
    const end = top + Math.ceil(tree.clientHeight / rowHeight) + 8;
    const mounted = rows.map((row, i) => ({ row, i })).filter(({ row, i }) =>
      (i >= Math.max(0, top - 6) && i < end) || row.path === state.active || row.path === fileDrag?.target);
    paper.style.height = rows.length * rowHeight + "px";
    const existing = new Map([...paper.children].map(element => [element.dataset.path, element]));
    for (const { row, i } of mounted) {
      const button = existing.get(row.path) || document.createElement("button");
      existing.delete(row.path);
      button.type = "button";
      button.className = "hc-tree-row";
      button.style.top = i * rowHeight + "px";
      button.style.paddingInlineStart = 10 + 16 * row.level + "px";
      button.dataset.path = row.path;
      button.draggable = !!row.path && !fileOperation && currentStore !== "library" && (!row.folderStatus || row.folderStatus === "unassigned") &&
        (currentStore !== "imports" || row.path.includes("/"));
      button.tabIndex = row.path === state.active ? 0 : -1;
      button.setAttribute("role", "treeitem");
      button.setAttribute("aria-level", row.level + 1);
      button.setAttribute("aria-selected", state.selected.has(row.path));
      if (row.directory) button.setAttribute("aria-expanded", state.expanded.has(row.path));
      else button.removeAttribute("aria-expanded");
      // Imports has a virtual root listing only current Cloud profiles.
      const badge = currentStore === "imports" && row.level === 1 && row.directory ? "active" : row.folderStatus;
      const label = (row.directory && row.path ? icon(state.expanded.has(row.path) ? "down" : "right") : "") +
        icon(row.directory ? row.path ? "folder" : currentStore === "safe" ? "lock" : "cloud" : "copy") +
        `<span class="hc-tree-name">${esc(row.name)}</span>` + (folderLabels[badge]
          ? `<small class="hc-folder-status" data-status="${esc(badge)}">${folderLabels[badge]}${badge === "retained" ? " ⋯" : ""}</small>` : "");
      if (button.innerHTML !== label) button.innerHTML = label;
      if (row.path === fileDrag?.target || (fileOperation?.type === "upload" && row.path === fileOperation.destination)) {
        button.classList.add("hc-drop-target");
      }
      if (button.parentElement !== paper) paper.append(button);
    }
    for (const [path, button] of existing) if (path !== fileDrag?.source) button.remove();
    if (focusPath !== undefined) [...paper.children].find(row => row.dataset.path === focusPath)?.focus({ preventScroll: true });
  }

  function renderFileBrowser() {
    if (!explorer?.isConnected || tab !== filesTab) return;
    const state = fileStores.get(currentStore), root = state.folders.get("");
    const folderError = root?.error || state.folders.get(state.active)?.error;
    const tree = explorer.querySelector(".hc-explorer-tree");
    const previousFocus = document.activeElement?.dataset.path;
    const storeChanged = explorer.dataset.store !== currentStore;
    explorer.dataset.store = currentStore;
    explorer.classList.toggle("hc-transfer-open", !!fileOperation);
    explorer.querySelector(".hc-explorer-left").inert = !!fileOperation;
    explorer.style.setProperty("--tree-share", state.split + "%");
    explorer.querySelector(".hc-file-tabs").innerHTML = Object.keys(stores).map(key =>
      fileButton(stores[key], "store", key === "safe" ? "lock" : "cloud",
        'data-store="' + key + '" aria-label="' + stores[key] + '" aria-pressed="' + (key === currentStore) + '"' +
        (fileOperation || transfers.length || acquiring ? " disabled" : ""))).join("");
    const selected = fileRows(state).filter(row => state.selected.has(row.path));
    const file = selected.length === 1 && !selected[0].directory ? selected[0] : null;
    const uploadFolder = uploadDestination(state, selected);
    const uploadLabel = "Upload to " + stores[currentStore] + (uploadFolder ? " / " + uploadFolder : " root");
    const limited = root?.entries && !root.capabilities?.includes("move-v1");
    const writable = currentStore !== "library";
    const protectedRoot = selected.some(row => row.folderStatus && row.folderStatus !== "unassigned");
    const maintenance = !fileOperation && !transfers.length && !acquiring;
    const hasSelection = selected.length && state.selected.size === selected.length &&
      (currentStore !== "imports" || singleAgent(selected));
    const canArchive = root?.capabilities?.includes("archive-v1");
    const canDelete = root?.capabilities?.includes("delete-v1");
    const needsUpdate = hasSelection && (!canDelete || (!file && !canArchive));
    const waitForDownload = transfers.length && file && (!file.sourceRef || !root?.capabilities?.includes("download-source-v1"));
    const toolbar =
      (maintenance && selected.length === 1 && selected[0].folderStatus === "retained" ? fileButton("Manage retained folder", "retained", "folder") : "") +
      (maintenance && root?.folderArchives?.length ? fileButton(`Archives (${root.folderArchives.length})`, "folder-archives", "shield") : "") +
      (state.retainedOnly ? fileButton("Show all folders", "show-all") : "") +
      (transfers.length && !fileOperation ? fileButton("Transfers (" + transfers.length + ")", "transfers", "clock") : "") +
      (writable ? fileButton("Move to…", "move", "folder", root?.capabilities?.includes("move-v1") && hasSelection && !protectedRoot && !fileOperation ? "" : "disabled") : "") +
      fileButton("Download", "download", "download", !hasSelection || fileOperation || waitForDownload ? "disabled" :
        file ? (file.size <= fileLimit ? 'aria-label="Download ' + esc(file.name) + '"' : "disabled") : canArchive ? "" : "disabled") +
      (writable ? fileButton("Delete", "delete", "remove", hasSelection && !protectedRoot && canDelete && !fileOperation && !transfers.length && !acquiring ? "" : "disabled", "hc-danger") +
      (root?.entries && !fileOperation && uploadFolder !== null && !(limited && uploadFolder) ? '<label class="hc-btn hc-primary hc-root-upload" title="' + esc(uploadLabel) + '">' + icon("up") +
        'Upload here<input name="hcmFile" type="file" multiple data-destination="' + esc(uploadFolder) + '" aria-label="' + esc(uploadLabel) + '"></label>' :
        fileButton("Upload here", "upload-disabled", "up", "disabled", "hc-primary")) : "") +
      (folderError && !fileOperation ? fileButton("Backups", "backups", "shield") : "") +
      ((limited || waitForDownload || needsUpdate) && !fileOperation && !serviceUpdateDecision(detailCache[managedStatusRoute]) ? fileButton("Go to Managed Hermes", "service-update", "shield") : "");
    // Keep the file input while its chooser is open. A replaced input loses the selection.
    const toolbarElement = explorer.querySelector(".hc-explorer-actions");
    if (toolbarElement.dataset.content !== toolbar) {
      toolbarElement.innerHTML = toolbar;
      toolbarElement.dataset.content = toolbar;
    }
    const role = currentStore === "safe" ? "local" : "cloud";
    const evidence = detailCache[managedStatusRoute];
    const profile = (selected[0]?.path || state.active || "").split("/")[0];
    const record = evidence?.environments?.find(item => item.environment === role);
    explorer.querySelector(".hc-store-access").innerHTML = fileAccess(evidence?.publication,
      record?.profiles?.includes(profile) ? currentStore === "imports" ? importPath(profile) : documentPath(role, record, profile) : "");
    explorer.querySelector(".hc-retained-help").hidden = currentStore === "imports";
    const location = record?.profiles?.includes(profile) ? documentPath(role, record, profile) :
      role === "cloud" ? "Agent read/write · /library/files/ · No Safe access" : "Agent read/write · /safe/files/ · Published Library read-only";
    explorer.querySelector(".hc-explorer-info").textContent = folderError || fileNotice ||
      (root?.loading ? "Loading files…" : !writable ? libraryNotice : currentStore === "imports" ?
        (uploadFolder ? "Cloud Hermes · " + importPath(uploadFolder) : "Select one Cloud agent folder before uploading.") : uploadFolder === null ? "To upload, select one destination folder or files in the same folder." : waitForDownload
        ? "Wait for transfers to finish or review the service update to queue downloads." : limited
        ? "This service supports browsing, Markdown and one reviewed upload at a time. Moving files and text previews require a service update."
        : root?.entries?.length === 0 ? "This folder is empty." : location);
    const text = filePreview?.text;
    const pane = explorer.querySelector(".hc-file-preview");
    pane.hidden = !!fileOperation;
    const selectedPath = selected.length === 1 ? selected[0].path : "";
    const unsupported = file && filePreview?.error && text === undefined;
    const attachment = unsupported ? info(
      ["File type", /\.pdf$/i.test(file.name) ? "PDF document" : "Original file"],
      ["Size", Number.isFinite(file.size) ? esc(file.size.toLocaleString() + " bytes") : "Unknown"],
      ["Preview", "Unavailable"]) + (file.size > fileLimit ? desc("This file exceeds the transfer limit.") : "") : "";
    pane.innerHTML = '<div class="hc-file-path">' + esc(stores[currentStore] + " / " + selectedPath) +
      (filePreview?.format ? '<small>' + (filePreview.format === "plain" ? "Plain text" : "Markdown") + '</small>' : '') +
      '</div>' + '<div class="hc-preview-body">' +
      (filePreview && text !== undefined ? filePreview.format === "plain" ? '<pre class="hc-plain-text">' + esc(text) + '</pre>' : markdown(text)
        : attachment + desc(filePreview?.error || (selected.length > 1 ? selected.length + " items selected." : "Select a file to preview it."))) + '</div>';
    renderFileOperation();
    if (storeChanged) {
      explorer.classList.remove("hc-preview-open");
      tree.scrollTop = state.scroll;
    }
    drawFileRows(previousFocus);
  }

  function wireExplorer() {
    const tree = explorer.querySelector(".hc-explorer-tree");
    tree.addEventListener("scroll", () => {
      fileStores.get(currentStore).scroll = tree.scrollTop;
      drawFileRows(document.activeElement?.dataset.path);
    });
    explorer.addEventListener("click", event => {
      const hit = event.target.closest("[data-path]");
      const state = fileStores.get(currentStore);
      const rows = fileRows(state);
      if (hit && !fileOperation) {
        const row = rows.find(row => row.path === hit.dataset.path);
        if (row?.folderStatus === "retained" && event.target.closest(".hc-folder-status") && !transfers.length && !acquiring)
          return folderDialog(row);
        if (row || hit.dataset.path === "") selectFile(row || { path: "" }, event, !event.shiftKey && !event.ctrlKey && !event.metaKey);
        return;
      }
      const action = event.target.closest("[data-fs]");
      if (!action || action.disabled) return;
      const kind = action.dataset.fs;
      if (kind === "retained") return folderDialog(rows.find(row => state.selected.has(row.path)));
      if (kind === "folder-archives") return folderDialog();
      if (kind === "show-all") {
        state.retainedOnly = false;
        return renderFileBrowser();
      }
      if (kind === "copy-path") void copy(action, action.previousElementSibling.textContent);
      if (kind === "store") void openFiles(action.dataset.store, "", true);
      if (kind === "move") void beginMove();
      if (kind === "delete") reviewSelection("delete", state);
      if (kind === "start-delete" && !transfers.length) enqueue(fileOperation);
      if (kind === "start-archive" && !acquiring) startArchive(fileOperation);
      if (kind === "download") {
        const row = rows.find(row => state.selected.has(row.path));
        if (row && !row.directory && state.selected.size === 1)
          enqueue({ store: currentStore, type: "download", items: [row], index: 0, results: [], stage: "review" });
        else reviewSelection("archive", state);
      }
      if (kind === "refresh") {
        if (currentStore === "library") void refreshFileStatus();
        const path = state.folders.get("")?.entries && state.folders.get(state.active)?.error ? state.active : "";
        if (!path) state.folders.clear();
        previewJob?.abort();
        filePreview = null;
        fileNotice = "";
        void loadFolder(currentStore, path);
      }
      if (kind === "back") {
        explorer.classList.remove("hc-preview-open");
        drawFileRows(state.active);
      }
      if (kind === "cancel" && !acquiring && fileOperation?.stage !== "working") {
        closeFileOperation();
      }
      if (kind === "destination") void selectDestination(action.dataset.folder);
      if (kind === "destination-toggle") {
        const path = action.dataset.folder, open = fileOperation.openFolders;
        if (open.has(path)) open.delete(path);
        else {
          open.add(path);
          if (!state.folders.get(path)?.entries) void loadFolder(currentStore, path);
        }
        renderFileBrowser();
      }
      if (kind === "reveal") void revealTransferFile(action.dataset.file);

      if (kind === "backups") void task(async () => {
        await move(1, 3, currentStore === "safe" ? "local" : "cloud");
        view.querySelector('[data-restore-points] button')?.focus();
      });
      if (kind === "service-update") void task(() => managedUpdates());
      if (kind === "recovery") void move(1, 0, fileOperation.store === "safe" ? "local" : "cloud");
      if (kind === "refresh-transfer") {
        const op = fileOperation;
        const paths = op.refreshPaths ? [...op.refreshPaths] : op.type === "download" ? [fileParent(op.items[0].path)] : [...new Set([op.destination, fileParent(op.destination)])];
        void Promise.all(paths.map(path => loadFolder(op.store, path))).then(async listings => {
          let ready = listings.every(list => list?.entries);
          if (ready && op.recovery) {
            const status = await api(managedStatusRoute).catch(() => null);
            const role = op.store === "safe" ? "local" : "cloud";
            ready = !status?.incident && status?.environments?.find(row => row.environment === role)?.paused === false;
          }
          op.checked = ready;
          renderFileBrowser();
        });
      }
      if (kind === "transfers") {
        fileOperation = transfers[0];
        renderFileBrowser();
        explorer.querySelector('[data-fs="skip"], [data-fs="refresh-transfer"], [data-fs="hide-transfers"]')?.focus();
      }
      if (kind === "hide-transfers") closeFileOperation(true);
      if (kind === "start-upload" || kind === "start-move") enqueue(fileOperation);
      if (["replace", "skip", "review-upload-again"].includes(kind)) {
        fileOperation.message = "";
        void processTransfers(kind);
      }
      if (kind === "stop") stopTransfers();
      if (kind === "continue") {
        const op = transfers[0];
        if (!op?.paused || !op.checked) return;
        op.paused = false;
        op.message = "";
        op.recovery = false;
        if (op.index === transferRows(op).length) advanceTransfers(op);
        else void processTransfers();
      }
    });
    explorer.addEventListener("input", event => {
      if (event.target.name === "archiveName") {
        event.target.setCustomValidity("");
        fileOperation.name = event.target.value;
      }
    });
    explorer.addEventListener("change", event => {
      if (event.target.name !== "hcmFile") return;
      const files = [...event.target.files], { destination } = event.target.dataset;
      event.target.value = "";
      void beginUpload(files, destination);
    });
    tree.addEventListener("keydown", event => {
      if (fileOperation) return;
      const state = fileStores.get(currentStore), rows = fileRows(state);
      const path = event.target.dataset.path;
      const index = rows.findIndex(row => row.path === path);
      let next;
      if (event.key === "ArrowDown") next = rows[index + 1];
      else if (event.key === "ArrowUp") next = rows[index - 1];
      else if (event.key === "ArrowRight" && rows[index]?.directory) {
        if (state.expanded.has(path)) next = rows[index + 1];
        else { selectFile(rows[index], event, true); event.preventDefault(); return; }
      } else if (event.key === "ArrowLeft") {
        if (rows[index]?.directory && state.expanded.has(path)) { selectFile(rows[index], event, true); event.preventDefault(); return; }
        next = rows.find(row => row.path === fileParent(path || ""));
      } else if (event.key === "Home") next = rows[0];
      else if (event.key === "End") next = rows.at(-1);
      if (!next) return;
      event.preventDefault();
      state.active = next.path;
      const y = (rows.indexOf(next) + 1) * rowHeight;
      if (y < tree.scrollTop || y + rowHeight > tree.scrollTop + tree.clientHeight) tree.scrollTop = y;
      drawFileRows(next.path);
    });
    explorer.addEventListener("dragstart", event => {
      const row = event.target.closest("[data-path]");
      if (!row?.draggable || fileOperation) { event.preventDefault(); return; }
      const state = fileStores.get(currentStore);
      if (!state.selected.has(row.dataset.path)) state.selected = new Set([row.dataset.path]);
      fileDrag = { store: currentStore, marker: crypto.randomUUID(), source: row.dataset.path };
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.clearData();
      event.dataTransfer.setData("application/x-hcm-move", fileDrag.marker);
    });
    let importTarget;
    // A folder row receives the drop. A file row stands for its containing folder.
    const dropFolder = event => {
      const row = event.target.closest?.("[data-path]");
      if (!row) {
        const state = fileStores.get(currentStore);
        return uploadDestination(state, fileRows(state).filter(item => state.selected.has(item.path)));
      }
      return row.hasAttribute("aria-expanded") ? row.dataset.path : fileParent(row.dataset.path);
    };
    explorer.addEventListener("dragover", event => {
      if (fileOperation) return;
      if (currentStore === "library") {
        event.preventDefault();
        event.dataTransfer.dropEffect = "none";
        return;
      }
      const drag = event.dataTransfer, row = event.target.closest('[aria-expanded][data-path]');
      const internal = fileDrag?.store === currentStore && drag.types.includes("application/x-hcm-move");
      // Measure before the destination hint can move the edge. File rows
      // also scroll, but only a folder can accept the drop.
      if (internal && tree.contains(event.target)) {
        const bounds = tree.getBoundingClientRect();
        if (event.clientY < bounds.top + 30) tree.scrollTop -= 12;
        if (event.clientY > bounds.bottom - 30) tree.scrollTop += 12;
      }
      if (internal && !row && fileDrag.target !== undefined) {
        clearTimeout(fileDrag.hover);
        fileDrag.target = undefined;
        explorer.querySelector(".hc-explorer-info").textContent = "Drop on a folder in this store. Esc to cancel.";
        explorer.querySelector(".hc-drop-target")?.classList.remove("hc-drop-target");
      }
      if (internal && row) {
        event.preventDefault();
        drag.dropEffect = "move";
        const path = row.dataset.path;
        if (fileDrag.target !== path) {
          clearTimeout(fileDrag.hover);
          fileDrag.target = path;
          explorer.querySelector(".hc-drop-target")?.classList.remove("hc-drop-target");
          row.classList.add("hc-drop-target");
          explorer.querySelector(".hc-explorer-info").textContent =
            "Move to " + stores[currentStore] + " / " + path + " · Esc to cancel. Existing references may stop working.";
          if (row.getAttribute("aria-expanded") === "false") fileDrag.hover = setTimeout(() => {
            fileStores.get(currentStore).expanded.add(path);
            void loadFolder(currentStore, path);
          }, 650);
        }
      } else if (!internal && drag.types.length === 1 && drag.types.includes("Files")) {
        event.preventDefault();
        drag.dropEffect = "copy";
        explorer.classList.add("hc-import-target");
        const path = dropFolder(event);
        if (importTarget !== path) {
          importTarget = path;
          explorer.querySelector(".hc-drop-target")?.classList.remove("hc-drop-target");
          [...tree.querySelectorAll("[data-path]")].find(item => item.dataset.path === path)?.classList.add("hc-drop-target");
          explorer.querySelector(".hc-explorer-info").textContent = path === null ? "Drop onto a destination folder." : "Upload to " + stores[currentStore] + " / " + path;
        }
      }
    });
    function endDrag() {
      clearTimeout(fileDrag?.hover);
      fileDrag = null;
      importTarget = undefined;
      explorer?.classList.remove("hc-import-target");
      explorer?.querySelector(".hc-drop-target")?.classList.remove("hc-drop-target");
      renderFileBrowser();
    }
    explorer.addEventListener("dragend", endDrag);
    explorer.addEventListener("dragleave", event => {
      if (explorer.contains(event.relatedTarget)) return;
      explorer.classList.remove("hc-import-target");
      if (importTarget !== undefined) endDrag();
    });
    explorer.addEventListener("drop", event => {
      event.preventDefault();
      if (fileOperation) return;
      if (currentStore === "library") return showFileNotice(libraryNotice);
      const drag = event.dataTransfer;
      const folder = event.target.closest('[aria-expanded][data-path]');
      if (folder && fileDrag?.store === currentStore && drag.getData("application/x-hcm-move") === fileDrag.marker) {
        const destination = folder.dataset.path;
        endDrag();
        void beginMove(destination);
      } else if (drag.types.length === 1 && drag.types.includes("Files")
                 && drag.items.length && [...drag.items].every(item => item.kind === "file" && item.webkitGetAsEntry?.()?.isFile)) {
        void beginUpload([...drag.files], dropFolder(event));
      } else showFileNotice("Drop ordinary computer files into the selected store, or move a selection within that store.");
      endDrag();
    });
    explorer.addEventListener("keydown", event => {
      if (event.key !== "Escape") return;
      if (!acquiring && fileOperation?.stage === "review") closeFileOperation();
      else if (fileDrag) endDrag();
    });
    const divider = explorer.querySelector(".hc-explorer-divider");
    function resize(share) {
      const state = fileStores.get(currentStore);
      state.split = Math.max(24, Math.min(65, share));
      divider.setAttribute("aria-valuenow", Math.round(state.split));
      explorer.style.setProperty("--tree-share", state.split + "%");
    }
    divider.addEventListener("keydown", event => {
      if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
      event.preventDefault();
      resize(fileStores.get(currentStore).split + (event.key === "ArrowLeft" ? -3 : 3));
    });
    divider.addEventListener("pointerdown", event => divider.setPointerCapture(event.pointerId));
    divider.addEventListener("pointermove", event => {
      if (!divider.hasPointerCapture(event.pointerId)) return;
      const rect = divider.parentElement.getBoundingClientRect();
      resize(100 * (event.clientX - rect.left) / rect.width);
    });
  }

  function fileBrowser() {
    return '<section class="hc-files" aria-label="File Browser">' +
      '<div class="hc-explorer-toolbar"><div class="hc-file-tabs" role="group" aria-label="File stores"></div>' +
      '<div class="hc-explorer-actions hc-actions"></div></div>' +
      '<div><div class="hc-store-access"></div><details class="hc-retained-help"><summary>Retained folders</summary>' +
      desc("A retained folder belongs to an agent that no longer exists. After review you can download, reassign, archive or delete it, even in the read-only Library. Assigned folders cannot be moved or deleted.") + '</details></div>' +
      '<p class="hc-explorer-info" role="status"></p>' +
      '<div class="hc-explorer-split"><div class="hc-explorer-left"><header>Explorer' +
      fileButton("Refresh", "refresh", "scan") + '</header><div class="hc-explorer-tree" role="tree" aria-label="Store files" aria-multiselectable="true"><div></div></div></div>' +
      '<div class="hc-explorer-divider" role="separator" tabindex="0" aria-label="Resize explorer" aria-orientation="vertical" aria-valuemin="24" aria-valuemax="65" aria-valuenow="37"></div>' +
      '<div class="hc-explorer-right">' + fileButton("Back to explorer", "back", "back") +
      '<section class="hc-file-preview" aria-label="File preview"></section>' +
      '<section class="hc-file-operation" aria-labelledby="hc-transfer-heading" hidden></section></div></div></section>';
  }

  function render() {
    jobs = [];
    if (!data) {
      view.innerHTML = grid(
        heading("Hermes Container Manager", "Unable to load local inventory."),
        msg(result?.message || "Reconnect to the running session.", "note"),
        actions(primary("Retry", scan, "scan")),
      );
      return;
    }
    const views = [components, agents, inference, checks, () => ["", ""]];
    const error = sectionRoute() === managedStatusRoute || (tab === 3 && group === 1) ? "" : detailCache[sectionRoute()]?.error;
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
    const tools = segments;
    const header = `<header class="hc-header"><div class="hc-top hc-split"><div class="hc-row hc-brand">${logo}<div>Hermes <span>Container Manager</span></div></div><div class="hc-row hc-host">${icon("monitor")}${esc(data.platform)}</div></div><nav class="hc-nav" aria-label="HCM sections">${nav}</nav></header>`;
    if (tab === filesTab) {
      if (!explorer?.isConnected) {
        view.innerHTML = header + fileBrowser();
        explorer = view.querySelector(".hc-files");
        wireExplorer();
      } else {
        // Keep the explorer mounted while its data changes. Renew only the main nav handlers.
        explorer.previousElementSibling.outerHTML = header;
      }
      renderFileBrowser();
      return;
    }
    const failed = ["failed", "interrupted"].includes(result?.status);
    const notice = result
      ? split(
          `<div class="hc-grow" role="status"><strong>${esc(result.status)}</strong> · <span data-result-message>${esc(result.message)}</span>${result.loadFailure ? loadErrorActions() : ""}${result.retryProvider ? actions(primary("Retry configuration", () => retryProvider(result.retryProvider), "terminal")) : ""}${result.reviewModel ? actions(primary("Review changes", () => reviewModelChanges(), "shield")) : ""}${result.command ? labelPath("Run in Windows PowerShell", result.command) + helper() : ""}</div>`,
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
    if (tab === 1 && ((!opened && !review) || review?.setup)) {
      const evidence = detailCache[sectionRoute()] || {};
      const home = review?.setup ? setupShell(evidence, previewPanel(), true) : agentsHome(evidence);
      view.innerHTML = header + notice + '<section class="hc-agents-home" aria-label="Agents overview">' +
        home + '<div class="hc-error" role="alert"></div>' +
        '<div class="hc-progress" role="status"></div></section>' + switchRecovery(detailCache[managedStatusRoute] || {});
      if (review)
        for (const el of view.querySelectorAll("button,input,select,textarea"))
          if (!el.closest(".hc-setup-review")) el.disabled = true;
      if (busy) setBusy("Refreshing launch status…");
      showSwitchDialog();
      return;
    }
    const name = tab === 2 ? "Local inference" : tab === 1 ? "Manage" : tab === 3 ? "Checks and recovery" : tabs[tab];
    const returnToSetup = tab === 2 && setupStep === "model" && !review
      ? actions(btn("Return to setup", go(1), "back", "hc-link")) : "";
    view.innerHTML =
      header +
      notice + returnToSetup +
      `<div class="hc-main ${opened ? "hc-open" : ""}">
  <div class="hc-master">${split("<h1>" + name + "</h1>", tools, "hc-head")}${left}</div>
  <section class="hc-card hc-detail" aria-label="Selection details">${!review && !mode ? `<div class="hc-mobile">${back(name, () => choose(focus, false))}</div>` : ""}${review ? previewPanel() : right}<div class="hc-error" role="alert"></div><div class="hc-progress" role="status"></div></section>
 </div>` +
      split(
        `<div class="hc-row"><span class="hc-indicator"></span>${data.managedServiceInstalled ? "Protected service installed" : data.managedInstallation === "Incomplete" ? "Setup incomplete" : "Managed setup required"}</div>`,
        btn("Rescan", scan, "scan", "hc-link"),
        "hc-footer",
      ) + (tab === 1 && !review && !stopReview ? switchRecovery(detailCache[managedStatusRoute] || {}) : "");
    if (review)
      for (const el of view.querySelectorAll("button,input,select,textarea"))
        if (!el.closest(".hc-detail")) el.disabled = true;
    syncGenerationSliders();
    if (review || opened || result) window.scrollTo(0, 0);
    showSwitchDialog();
  }
  view.addEventListener("click", (event) => {
    // Copy only the literal environment name, even while other jobs are locked.
    const localCopy = event.target.closest("button[data-copy-local]");
    if (localCopy) return void copy(localCopy, "local");
    const el = event.target.closest("button[data-job]");
    if (!el || el.disabled) return;
    const fn = jobs[Number(el.dataset.job)];
    if (el.hasAttribute("data-file-job")) void fn(el);
    else task(() => fn(el));
  });
  view.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || busy || (review?.plan.action !== "apply-reload" && !review?.deleting)) return;
    event.preventDefault();
    if (review.deleting) cancelDelete();
    else cancelReview();
  });
  for (const kind of ["dragover", "drop"])
    document.addEventListener(kind, event => {
      if (tab === filesTab || event.dataTransfer.types.includes("application/x-hcm-move")) event.preventDefault();
    });
  view.addEventListener("input", (event) => {
    if (review?.confirmation && event.target.name === "confirmation")
      view.querySelector(":is(.hc-detail, .hc-setup-review) .hc-primary").disabled = event.target.value !== review.confirmation;
    if (event.target.name === "launcher") instance = event.target.selectedIndex;
    if (event.target.name === "availableModel") {
      detailCache.models.key = event.target.value === manualModel ? "" : event.target.value;
      render();
    }
    if (event.target.name === "context") syncContext();
    if (event.target.name === "contextRange") setContext(event.target.value);
    if (event.target.name === "gpu") syncGpu();
    if (event.target.name === "gpuExact") syncGpu(true);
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
      if (tab === 1) await loadSection();
    } catch (e) {
      result = { status: "failed", message: e.message };
    }
    render();
  }
  start();
})();
