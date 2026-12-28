/* APE Web Dashboard v2.1 — Zero-dependency Vanilla JS.
   Talks only to Backend REST API + WebSocket. No fake data: anything
   not exposed by the API is marked "unavailable". */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const STORAGE_TOKEN = "ape_token";
const STORAGE_PROJECT = "ape_current_project";

const FSM_STATES = [
  "PENDING", "READY", "RUNNING", "TESTING", "REVIEWING",
  "VERIFYING", "COMPLETED", "FAILED", "BLOCKED", "RECOVERING", "CANCELLED",
];
const ACTIVE_STATES = new Set([
  "RUNNING", "TESTING", "REVIEWING", "VERIFYING", "RECOVERING",
]);
const REFRESH_EVENT_KINDS = new Set([
  "task_state", "decompose", "control_applied", "run_finished", "manual_unblock",
]);

let TOKEN = localStorage.getItem(STORAGE_TOKEN) || "";
let currentProject = localStorage.getItem(STORAGE_PROJECT) || "";
let projects = [];
let liveTasks = [];
let liveDetail = null;
let liveEvents = [];
let lastEventId = 0;
let liveTaskView = "table"; // "table" | "dag"
let ws = null;
let wsReconnectTimer = null;
let wsClosingForToken = false;

/* ---------------------------------------------------------------- API */
async function api(method, path, body, tokenOverride) {
  const tok = tokenOverride !== undefined ? tokenOverride : TOKEN;
  const res = await fetch(path, {
    method,
    headers: { "X-APE-Token": tok, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  let payload = null;
  try { payload = text ? JSON.parse(text) : null; } catch { payload = { raw: text }; }
  if (!res.ok) {
    throw Object.assign(
      new Error(payload?.error || `HTTP ${res.status}`),
      { status: res.status, payload }
    );
  }
  return payload;
}
const GET = (p, tok) => api("GET", p, undefined, tok);
const POST = (p, b) => api("POST", p, b ?? {});
const PUT = (p, b) => api("PUT", p, b);

/* ---------------------------------------------------------------- DOM */
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on") && typeof v === "function") {
      node.addEventListener(k.slice(2).toLowerCase(), v);
    } else if (v === true) node.setAttribute(k, "");
    else node.setAttribute(k, String(v));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

function svgEl(tag, attrs = {}, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null) continue;
    node.setAttribute(k, String(v));
  }
  for (const child of children.flat()) {
    if (!child) continue;
    node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

function statusBadge(status) {
  const s = String(status || "PENDING").toUpperCase();
  const known = FSM_STATES.includes(s) ? s : "PENDING";
  const pulse = ACTIVE_STATES.has(known) ? " pulse" : "";
  return el("span", { class: `badge badge-${known}${pulse}`, text: s });
}

function table(headers, rows, rowOptsFn) {
  const thead = el("thead", {}, el("tr", {}, ...headers.map((h) => el("th", { text: h }))));
  const tbody = el("tbody", {}, ...rows.map((r, i) => {
    const opts = rowOptsFn ? rowOptsFn(i) : {};
    return el("tr", opts, ...r.map((c) => (c instanceof Node ? c : el("td", { text: String(c ?? "—") }))));
  }));
  return [thead, tbody];
}

function setTable(tbl, headers, rows, rowOptsFn) {
  tbl.replaceChildren(...table(headers, rows, rowOptsFn));
}

function card(k, v, sub) {
  return el("div", { class: "card" },
    el("div", { class: "k", text: k }),
    el("div", { class: "v", text: v }),
    sub ? el("div", { class: "sub", text: sub }) : null);
}

function fillCards(root, cards) {
  root.replaceChildren(...cards);
}

function meter(label, used, limit, unitText) {
  const pct = limit > 0 ? Math.min(100, Math.round((used / limit) * 1000) / 10) : 0;
  const cls = pct >= 90 ? "err" : pct >= 70 ? "warn" : "ok";
  return el("div", { class: "meter" },
    el("div", { class: "meter-head" },
      el("span", { class: "meter-label", text: label }),
      el("span", { class: "meter-value", text: unitText ?? `${used} / ${limit} (${pct}%)` })),
    el("div", { class: "meter-track" },
      el("div", { class: `meter-fill ${cls}`, style: `width:${pct}%` })));
}

function formatBytes(bytes) {
  if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0) return "unavailable";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let val = bytes / 1024;
  let i = 0;
  while (val >= 1024 && i < units.length - 1) { val /= 1024; i += 1; }
  return `${val.toFixed(val >= 100 ? 0 : val >= 10 ? 1 : 2)} ${units[i]}`;
}

function toast(message, kind = "info", durationMs = 3800) {
  const container = $("#toast-container");
  const node = el("div", { class: `toast ${kind}`, text: message });
  container.appendChild(node);
  setTimeout(() => { node.remove(); }, durationMs);
}

function msg(node, text, err = false, ok = false) {
  if (!node) return;
  node.textContent = text;
  node.className = err ? "msg err" : ok ? "msg ok" : "msg";
}

function setCurrentProject(pid) {
  currentProject = pid || "";
  if (currentProject) localStorage.setItem(STORAGE_PROJECT, currentProject);
  else localStorage.removeItem(STORAGE_PROJECT);
  updateProjectPill();
  for (const id of ["live-project", "code-project", "settings-project"]) {
    const sel = $(`#${id}`);
    if (sel && [...sel.options].some((o) => o.value === currentProject)) {
      sel.value = currentProject;
    }
  }
}

function updateProjectPill() {
  const pill = $("#active-project-pill");
  const name = $("#active-project-name");
  if (!currentProject) {
    pill.classList.add("hidden");
    return;
  }
  const proj = projects.find((p) => p.id === currentProject);
  name.textContent = proj ? `${proj.name} (${proj.id})` : currentProject;
  pill.classList.remove("hidden");
}

function updateGatewayPill(strata) {
  const dot = $("#gateway-dot");
  const lbl = $("#gateway-label");
  if (!strata) {
    dot.className = "dot unknown";
    lbl.textContent = "gateway";
    return;
  }
  if (strata.status === "ok" || strata.available === true) {
    dot.className = "dot up";
    lbl.textContent = strata.model ? `gw: ${strata.model}` : "gw: ok";
  } else {
    dot.className = "dot down";
    lbl.textContent = "gw: down";
  }
}

/* --------------------------------------------------------- token modal */
function openTokenModal(reason = "") {
  const modal = $("#token-modal");
  $("#token-input").value = TOKEN || "";
  msg($("#token-msg"), reason, Boolean(reason));
  modal.classList.remove("hidden");
  setTimeout(() => $("#token-input").focus(), 20);
}

function closeTokenModal() {
  $("#token-modal").classList.add("hidden");
}

$("#token-btn").addEventListener("click", () => openTokenModal());
$("#token-modal-close").addEventListener("click", closeTokenModal);
$("#token-cancel-btn").addEventListener("click", closeTokenModal);
$("#token-modal").addEventListener("click", (e) => {
  if (e.target === $("#token-modal")) closeTokenModal();
});

$("#token-clear-btn").addEventListener("click", () => {
  TOKEN = "";
  localStorage.removeItem(STORAGE_TOKEN);
  wsClosingForToken = true;
  if (ws) { try { ws.close(); } catch { /* ignore */ } ws = null; }
  $("#conn").textContent = "no token";
  $("#conn").className = "conn down";
  msg($("#token-msg"), "Token cleared.");
  toast("API token cleared", "warn");
});

$("#token-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const candidate = $("#token-input").value.trim();
  if (!candidate) {
    msg($("#token-msg"), "Please paste a token.", true);
    return;
  }
  const btn = $("#token-save-btn");
  btn.disabled = true;
  msg($("#token-msg"), "Verifying against /api/projects…");
  try {
    await GET("/api/projects", candidate);
    TOKEN = candidate;
    localStorage.setItem(STORAGE_TOKEN, TOKEN);
    msg($("#token-msg"), "Verified & saved.", false, true);
    toast("API token verified and saved", "ok");
    closeTokenModal();
    await refreshAll();
    connectWs();
    showView((location.hash || "#overview").slice(1) || "overview");
  } catch (e) {
    msg($("#token-msg"), `Verification failed: ${e.message}`, true);
  } finally {
    btn.disabled = false;
  }
});

/* ------------------------------------------------------------- drawer */
function openDrawer(subtitle, title, bodyNodes) {
  $("#inspector-subtitle").textContent = subtitle;
  $("#inspector-title").textContent = title;
  $("#inspector-body").replaceChildren(...bodyNodes.filter(Boolean));
  $("#inspector-backdrop").classList.remove("hidden");
  $("#inspector-drawer").classList.remove("hidden");
}

function closeDrawer() {
  $("#inspector-backdrop").classList.add("hidden");
  $("#inspector-drawer").classList.add("hidden");
}

$("#inspector-close").addEventListener("click", closeDrawer);
$("#inspector-backdrop").addEventListener("click", closeDrawer);

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (!$("#inspector-drawer").classList.contains("hidden")) closeDrawer();
    else if (!$("#token-modal").classList.contains("hidden")) closeTokenModal();
  }
});

function inspectEvent(ev) {
  const payload = ev.payload ?? {};
  const stdout = typeof payload === "object" && payload !== null ? payload.stdout : null;
  const stderr = typeof payload === "object" && payload !== null ? payload.stderr : null;
  const nodes = [
    el("div", { class: "cards" },
      card("Event ID", `#${ev.id}`),
      card("Kind", ev.kind || "—"),
      card("Task", ev.task_id || "—"),
      card("Timestamp", ev.at || "—")),
  ];
  if (stdout) {
    nodes.push(el("div", { class: "drawer-section" },
      el("h4", { text: "stdout" }),
      el("pre", { class: "output stdout", text: String(stdout) })));
  }
  if (stderr) {
    nodes.push(el("div", { class: "drawer-section" },
      el("h4", { text: "stderr" }),
      el("pre", { class: "output stderr", text: String(stderr) })));
  }
  nodes.push(el("div", { class: "drawer-section" },
    el("h4", { text: "Full Payload (JSON)" }),
    el("pre", { class: "output", text: JSON.stringify(payload, null, 2) })));
  openDrawer("EVENT INSPECTOR", `#${ev.id} · ${ev.kind}`, nodes);
}

async function inspectTask(pid, tid) {
  openDrawer("TASK INSPECTOR", tid, [el("p", { class: "muted", text: "Loading task details…" })]);
  let data = null;
  try {
    data = await GET(`/api/projects/${pid}/tasks/${tid}`);
  } catch {
    const fallback = liveTasks.find((t) => t.id === tid);
    if (!fallback) {
      openDrawer("TASK INSPECTOR", tid, [el("p", { class: "msg err", text: "Failed to load task details." })]);
      return;
    }
    data = { task: fallback, deps: fallback.deps || [], transitions: [], evidence: [], error_signatures: [], inference_calls: [] };
  }
  const t = data.task || {};
  const deps = data.deps || t.deps || [];
  const transitions = data.transitions || [];
  const evidence = data.evidence || [];
  const errors = data.error_signatures || [];
  const inf = data.inference_calls || [];

  const nodes = [
    el("div", { class: "cards" },
      card("Task ID", t.id || tid),
      el("div", { class: "card" }, el("div", { class: "k", text: "Status" }), el("div", { class: "v" }, statusBadge(t.status))),
      card("Role", t.role || "—"),
      card("Depth", String(t.depth ?? 0))),
  ];
  if (t.status === "BLOCKED" || t.status === "FAILED") {
    nodes.push(el("div", { class: "drawer-section" },
      el("button", {
        class: "btn unblock sm",
        type: "button",
        text: "Unblock task (→ READY)",
        onclick: async () => {
          await unblockTask(pid, t.id || tid);
          inspectTask(pid, t.id || tid);
        },
      })));
  }
  if (t.objective || t.description || t.title) {
    nodes.push(el("div", { class: "drawer-section" },
      el("h4", { text: "Title / Objective" }),
      el("pre", { class: "output", text: t.objective || t.description || t.title })));
  }
  nodes.push(el("div", { class: "drawer-section" },
    el("h4", { text: `Dependencies (${deps.length})` }),
    el("div", { class: "muted", text: deps.length ? deps.join(", ") : "None" })));

  if (transitions.length) {
    const tbl = el("table");
    setTable(tbl, ["from", "to", "reason", "at"],
      transitions.map((tr) => [tr.from_state || tr.frm || "—", tr.to_state || tr.to || "—", tr.reason || "—", tr.at || "—"]));
    nodes.push(el("div", { class: "drawer-section" }, el("h4", { text: `Transitions (${transitions.length})` }), el("div", { class: "table-wrap" }, tbl)));
  }
  if (evidence.length) {
    const tbl = el("table");
    setTable(tbl, ["kind", "passed", "summary", "at"],
      evidence.map((e) => [e.kind, e.passed ? "yes" : "no", e.summary || "—", e.at || "—"]));
    nodes.push(el("div", { class: "drawer-section" }, el("h4", { text: `Evidence (${evidence.length})` }), el("div", { class: "table-wrap" }, tbl)));
  }
  if (errors.length) {
    nodes.push(el("div", { class: "drawer-section" },
      el("h4", { text: `Error Signatures (${errors.length})` }),
      el("pre", { class: "output stderr", text: JSON.stringify(errors, null, 2) })));
  }
  if (inf.length) {
    const tbl = el("table");
    setTable(tbl, ["role", "model", "prompt_tok", "comp_tok", "latency_ms", "at"],
      inf.map((c) => [c.role || "—", c.model || "—", c.prompt_tokens ?? "—", c.completion_tokens ?? "—", c.latency_ms ?? "—", c.at || "—"]));
    nodes.push(el("div", { class: "drawer-section" }, el("h4", { text: `Recent Inference Calls (${inf.length})` }), el("div", { class: "table-wrap" }, tbl)));
  }

  openDrawer("TASK INSPECTOR", `${t.id || tid}: ${t.title || ""}`, nodes);
}

/* ----------------------------------------------------- control actions */
async function sendControl(pid, command) {
  if (!pid) return;
  try {
    await POST(`/api/projects/${pid}/control`, {
      command,
      source: "web",
      reason: `dashboard ${command} button`,
    });
    toast(`Control '${command}' sent to ${pid}`, "ok");
    await refreshCurrentProjectViews();
  } catch (e) {
    toast(`Control '${command}' failed: ${e.message}`, "err");
  }
}

async function sendRecover(pid) {
  if (!pid) return;
  try {
    await POST(`/api/projects/${pid}/recover`, {});
    toast(`Recovery triggered for ${pid}`, "ok");
    await refreshCurrentProjectViews();
  } catch (e) {
    toast(`Recover failed: ${e.message}`, "err");
  }
}

async function unblockTask(pid, tid) {
  if (!pid || !tid) return;
  try {
    await POST(`/api/projects/${pid}/tasks/${tid}/unblock`, {});
    toast(`Task ${tid} unblocked`, "ok");
    await refreshLive();
  } catch (e) {
    toast(`Unblock ${tid} failed: ${e.message}`, "err");
  }
}

function buildControlToolbar(pid, detail) {
  const ctrl = detail?.control || {};
  const desired = ctrl.desired_state || "idle";
  const active = Boolean(detail?.active_execution);
  const status = detail?.project?.status || "";
  const isPaused = desired === "paused" || status === "paused";
  const isStopped = desired === "stopped" || status === "stopped";
  const canStart = !active && !isPaused;
  const canPause = active && !isPaused;
  const canResume = isPaused || (isStopped && !active);
  const canStop = active || isPaused;

  return el("div", { class: "control-toolbar-inner", style: "display:flex;flex-wrap:wrap;gap:8px;align-items:center;width:100%" },
    el("button", { class: "btn primary sm", type: "button", text: "Start", disabled: !canStart, onclick: () => sendControl(pid, "start") }),
    el("button", { class: "btn warn sm", type: "button", text: "Pause", disabled: !canPause, onclick: () => sendControl(pid, "pause") }),
    el("button", { class: "btn sm", type: "button", text: "Resume", disabled: !canResume, onclick: () => sendControl(pid, "resume") }),
    el("button", { class: "btn danger sm", type: "button", text: "Stop", disabled: !canStop, onclick: () => sendControl(pid, "stop") }),
    el("button", { class: "btn ghost sm", type: "button", text: "Recover", onclick: () => sendRecover(pid) }),
    el("span", { class: "control-meta" },
      el("span", { text: `desired=${desired}` }),
      el("span", { text: `gen=${ctrl.generation ?? 0}` }),
      el("span", { text: `active=${active ? "yes" : "no"}` })));
}

/* ------------------------------------------------------------- router */
const VIEWS = ["overview", "projects", "live", "code", "monitor", "settings"];

function showView(name) {
  const target = VIEWS.includes(name) ? name : "overview";
  for (const v of VIEWS) {
    $(`#view-${v}`).classList.toggle("active", v === target);
    $(`#nav a[data-view="${v}"]`).classList.toggle("active", v === target);
  }
  refreshView(target);
}

window.addEventListener("hashchange", () => showView((location.hash || "#overview").slice(1)));

function refreshView(name) {
  if (!TOKEN) return;
  if (name === "overview") return refreshOverview();
  if (name === "projects") return refreshProjects();
  if (name === "live") return refreshLive();
  if (name === "code") return refreshCode();
  if (name === "monitor") return refreshMonitor();
  if (name === "settings") return refreshSettings();
}

async function refreshCurrentProjectViews() {
  const view = (location.hash || "#overview").slice(1);
  if (view === "live") await refreshLive();
  else if (view === "projects" && currentProject) await openProject(currentProject, false);
  else await refreshOverview();
}

async function refreshAll() {
  await refreshOverview();
  await refreshProjects();
  fillProjectSelects();
  if (!currentProject && projects.length) setCurrentProject(projects[0].id);
  else updateProjectPill();
}

/* ------------------------------------------------------------ overview */
async function refreshOverview() {
  let health;
  try {
    health = await GET("/api/health");
  } catch (e) {
    return;
  }
  if (health.strata) updateGatewayPill(health.strata);
  const active = health.execution_active || null;
  fillCards($("#overview-cards"), [
    card("Service", health.version ? `ok (${health.version})` : "ok"),
    card("Active execution", active || "none"),
    card("Data dir", health.data_dir || "—"),
    card("Projects", String(projects.length)),
  ]);
  const list = await GET("/api/projects");
  projects = list.projects || [];
  updateProjectPill();
  const rows = projects.map((p) => [
    p.id,
    p.name,
    el("td", {}, statusBadge(p.status)),
    `${p.counts?.total ?? 0} tasks`,
    Object.entries(p.counts?.by_status || {}).map(([k, v]) => `${k}:${v}`).join(" ") || "—",
  ]);
  setTable($("#overview-projects"), ["id", "name", "status", "tasks", "by status"], rows, (i) => ({
    class: "clickable",
    onclick: () => openProject(projects[i].id, true),
  }));
}

/* ------------------------------------------------------------ projects */
async function refreshProjects() {
  const list = await GET("/api/projects");
  projects = list.projects || [];
  fillProjectSelects();
  const rows = projects.map((p) => {
    const by = p.counts?.by_status || {};
    const summary = Object.entries(by).map(([k, v]) => `${k}:${v}`).join(" ");
    return [
      p.id,
      p.name,
      el("td", {}, statusBadge(p.status)),
      p.counts?.total ?? 0,
      summary || "—",
      el("td", {}, el("button", {
        class: "btn sm",
        type: "button",
        text: "open",
        onclick: () => openProject(p.id, false),
      })),
    ];
  });
  setTable($("#project-table"), ["id", "name", "status", "tasks", "by status", ""], rows);
  if (currentProject && projects.some((p) => p.id === currentProject) && !$("#project-detail").classList.contains("hidden")) {
    renderProjectDetail(currentProject);
  }
}

function fillProjectSelects() {
  for (const id of ["live-project", "code-project", "settings-project"]) {
    const sel = $(`#${id}`);
    if (!sel) continue;
    sel.replaceChildren(...projects.map((p) =>
      el("option", { value: p.id, text: `${p.name} (${p.id})` })));
    if (currentProject && [...sel.options].some((o) => o.value === currentProject)) {
      sel.value = currentProject;
    } else if (sel.options.length && !currentProject) {
      setCurrentProject(sel.options[0].value);
    }
  }
}

const promptInput = $("#f-prompt");
const promptCount = $("#f-prompt-count");
function updatePromptCount() {
  if (!promptInput || !promptCount) return;
  const n = promptInput.value.length;
  promptCount.textContent = `${n.toLocaleString()} chars`;
}
if (promptInput) {
  promptInput.addEventListener("input", updatePromptCount);
}
const createForm = $("#create-form");
if (createForm) {
  createForm.addEventListener("reset", () => {
    setTimeout(updatePromptCount, 0);
    msg($("#create-msg"), "");
  });
}

$("#create-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const lines = (v) => v.split("\n").map((s) => s.trim()).filter(Boolean);
  const name = $("#f-name").value.trim();
  const objective = $("#f-objective").value.trim();
  const workspace = $("#f-workspace").value.trim();
  const repoUrl = $("#f-repo").value.trim();
  const prompt = $("#f-prompt").value.trim();
  try {
    const p = await POST("/api/projects", {
      name,
      objective,
      workspace,
      repo_url: repoUrl,
      prompt,
      requirements: lines($("#f-reqs").value),
      acceptance: lines($("#f-acc").value),
    });
    msg($("#create-msg"), `created ${p.id}`, false, true);
    toast(`Project ${p.name} (${p.id}) created`, "ok");
    createForm.reset();
    await refreshProjects();
    openProject(p.id, false);
  } catch (e) {
    msg($("#create-msg"), String(e.message || e), true);
    toast(`Create failed: ${e.message}`, "err");
  }
});

function renderRepoCard(repoUrl) {
  if (!repoUrl) return card("repository", "—");
  const safeHref = /^https?:\/\//i.test(repoUrl);
  return el("div", { class: "card" },
    el("div", { class: "k", text: "repository" }),
    el("div", { class: "v mono-sm" },
      safeHref
        ? el("a", { class: "repo-link", href: repoUrl, target: "_blank", rel: "noopener noreferrer", text: repoUrl })
        : el("span", { text: repoUrl })));
}

async function renderProjectDetail(pid) {
  const detail = await GET(`/api/projects/${pid}`);
  const panel = $("#project-detail");
  panel.classList.remove("hidden");
  const p = detail.project;
  const ctrl = detail.control;
  const blocks = [
    el("h3", { text: `${p.name} (${p.id})` }),
    el("div", { class: "control-toolbar" }, buildControlToolbar(pid, detail)),
    el("div", { class: "cards" },
      el("div", { class: "card" }, el("div", { class: "k", text: "status" }), el("div", { class: "v" }, statusBadge(p.status))),
      card("workspace", p.workspace),
      renderRepoCard(p.repo_url),
      card("control", `${ctrl.desired_state} (gen ${ctrl.generation})`),
      card("active execution", detail.active_execution ? "yes" : "no"),
      card("inference", `${detail.usage?.calls ?? 0} calls`)),
    el("div", { class: "detail-block" },
      el("div", { class: "detail-label", text: "Mô tả app / Objective" }),
      el("pre", { class: "output", text: p.objective })),
  ];
  if (p.prompt) {
    blocks.push(el("div", { class: "detail-block" },
      el("div", { class: "detail-label", text: "Prompt" }),
      el("pre", { class: "output prompt-output", text: p.prompt })));
  }
  panel.replaceChildren(...blocks);
}

async function openProject(pid, navigateToLive = false) {
  setCurrentProject(pid);
  await renderProjectDetail(pid);
  if (navigateToLive) {
    location.hash = "#live";
    showView("live");
  } else {
    location.hash = "#projects";
  }
}

/* ---------------------------------------------------------------- live */
function renderProgress(tasks) {
  const root = $("#live-progress");
  const total = tasks.length;
  if (!total) {
    root.replaceChildren(el("div", { class: "muted", text: "No tasks yet." }));
    return;
  }
  const done = tasks.filter((t) => t.status === "COMPLETED").length;
  const active = tasks.filter((t) => ACTIVE_STATES.has(t.status)).length;
  const failed = tasks.filter((t) => t.status === "FAILED").length;
  const blocked = tasks.filter((t) => t.status === "BLOCKED").length;
  const pct = (n) => ((n / total) * 100).toFixed(1);
  root.replaceChildren(
    el("div", { class: "progress-head" },
      el("span", { text: `Completion: ${done} / ${total} (${pct(done)}%)` }),
      el("span", { class: "muted", text: `active: ${active} · blocked: ${blocked} · failed: ${failed}` })),
    el("div", { class: "progress-track" },
      done ? el("div", { class: "progress-fill", style: `width:${pct(done)}%` }) : null,
      active ? el("div", { class: "progress-fill active", style: `width:${pct(active)}%` }) : null,
      blocked ? el("div", { class: "progress-fill blocked", style: `width:${pct(blocked)}%` }) : null,
      failed ? el("div", { class: "progress-fill failed", style: `width:${pct(failed)}%` }) : null));
}

function renderLiveTasksTable(pid, tasks) {
  const rows = tasks.map((t) => {
    const action = (t.status === "BLOCKED" || t.status === "FAILED")
      ? el("td", {}, el("button", {
        class: "btn unblock xs",
        type: "button",
        text: "Unblock",
        onclick: (e) => { e.stopPropagation(); unblockTask(pid, t.id); },
      }))
      : el("td", { text: "" });
    return [
      t.id,
      el("td", {}, statusBadge(t.status)),
      t.role || "—",
      t.depth ?? 0,
      t.title || "—",
      (t.deps || []).join(", ") || "—",
      action,
    ];
  });
  setTable($("#live-tasks"), ["id", "status", "role", "depth", "title", "deps", "actions"], rows, (i) => ({
    class: "clickable",
    onclick: () => inspectTask(pid, tasks[i].id),
  }));
}

function stateStroke(status) {
  const map = {
    COMPLETED: "#3fb950",
    RUNNING: "#39c5cf",
    TESTING: "#56d364",
    REVIEWING: "#d2a8ff",
    VERIFYING: "#79c0ff",
    RECOVERING: "#ffa657",
    READY: "#58a6ff",
    FAILED: "#f85149",
    BLOCKED: "#e3b341",
    CANCELLED: "#6e7681",
    PENDING: "#484f58",
  };
  return map[status] || "#484f58";
}

function renderDag(pid, tasks) {
  const canvas = $("#live-dag-canvas");
  if (!tasks.length) {
    canvas.replaceChildren(el("div", { class: "muted", text: "No tasks to display." }));
    return;
  }
  const byDepth = new Map();
  for (const t of tasks) {
    const d = Number(t.depth ?? 0);
    if (!byDepth.has(d)) byDepth.set(d, []);
    byDepth.get(d).push(t);
  }
  const depths = [...byDepth.keys()].sort((a, b) => a - b);
  const nodeW = 200;
  const nodeH = 58;
  const colGap = 64;
  const rowGap = 20;
  const padX = 24;
  const padY = 24;

  const pos = new Map();
  let maxRows = 1;
  depths.forEach((d, ci) => {
    const col = byDepth.get(d);
    if (col.length > maxRows) maxRows = col.length;
    col.forEach((t, ri) => {
      pos.set(t.id, {
        x: padX + ci * (nodeW + colGap),
        y: padY + ri * (nodeH + rowGap),
        task: t,
      });
    });
  });

  const width = padX * 2 + depths.length * nodeW + Math.max(0, depths.length - 1) * colGap;
  const height = padY * 2 + maxRows * nodeH + Math.max(0, maxRows - 1) * rowGap;

  const defs = svgEl("defs", {},
    svgEl("marker", { id: "dag-arrow", viewBox: "0 0 10 10", refX: "9", refY: "5", markerWidth: "6", markerHeight: "6", orient: "auto-start-reverse" },
      svgEl("path", { d: "M 0 0 L 10 5 L 0 10 z", fill: "#576472" })));

  const edges = [];
  for (const t of tasks) {
    const dst = pos.get(t.id);
    if (!dst) continue;
    for (const depId of (t.deps || [])) {
      const src = pos.get(depId);
      if (!src) continue;
      const x1 = src.x + nodeW;
      const y1 = src.y + nodeH / 2;
      const x2 = dst.x;
      const y2 = dst.y + nodeH / 2;
      const mx = (x1 + x2) / 2;
      edges.push(svgEl("path", {
        class: "dag-edge",
        d: `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`,
        "marker-end": "url(#dag-arrow)",
      }));
    }
  }

  const nodes = tasks.map((t) => {
    const p = pos.get(t.id);
    const title = String(t.title || t.id);
    const shortTitle = title.length > 26 ? `${title.slice(0, 25)}…` : title;
    const stroke = stateStroke(t.status);
    const g = svgEl("g", { class: "dag-node", transform: `translate(${p.x},${p.y})` },
      svgEl("rect", {
        width: nodeW,
        height: nodeH,
        rx: 6,
        fill: "#161c23",
        stroke,
        "stroke-width": ACTIVE_STATES.has(t.status) ? "2" : "1.4",
      }),
      svgEl("text", { x: 10, y: 20, fill: "#dce3ea", "font-size": "11", "font-family": "ui-monospace, monospace", "font-weight": "700" }, t.id),
      svgEl("text", { x: nodeW - 10, y: 20, fill: stroke, "font-size": "10", "font-family": "ui-monospace, monospace", "text-anchor": "end" }, t.status),
      svgEl("text", { x: 10, y: 39, fill: "#aab4be", "font-size": "11", "font-family": "system-ui, sans-serif" }, shortTitle));
    g.addEventListener("click", () => inspectTask(pid, t.id));
    return g;
  });

  const svg = svgEl("svg", { width, height, viewBox: `0 0 ${width} ${height}` }, defs, ...edges, ...nodes);
  canvas.replaceChildren(svg);
}

function setLiveTaskView(mode) {
  liveTaskView = mode;
  $("#tab-tasks-table").classList.toggle("active", mode === "table");
  $("#tab-tasks-table").setAttribute("aria-selected", String(mode === "table"));
  $("#tab-tasks-dag").classList.toggle("active", mode === "dag");
  $("#tab-tasks-dag").setAttribute("aria-selected", String(mode === "dag"));
  $("#live-tasks-table-wrap").classList.toggle("hidden", mode !== "table");
  $("#live-dag-wrap").classList.toggle("hidden", mode !== "dag");
  if (mode === "dag" && currentProject) renderDag(currentProject, liveTasks);
}

$("#tab-tasks-table").addEventListener("click", () => setLiveTaskView("table"));
$("#tab-tasks-dag").addEventListener("click", () => setLiveTaskView("dag"));

function updateEventFilters() {
  const taskSel = $("#event-filter-task");
  const kindSel = $("#event-filter-kind");
  const keepTask = taskSel.value;
  const keepKind = kindSel.value;
  const taskIds = [...new Set(liveTasks.map((t) => t.id).concat(liveEvents.map((e) => e.task_id).filter(Boolean)))].sort();
  const kinds = [...new Set(liveEvents.map((e) => e.kind).filter(Boolean))].sort();
  taskSel.replaceChildren(el("option", { value: "", text: "All tasks" }), ...taskIds.map((id) => el("option", { value: id, text: id })));
  kindSel.replaceChildren(el("option", { value: "", text: "All kinds" }), ...kinds.map((k) => el("option", { value: k, text: k })));
  if ([...taskSel.options].some((o) => o.value === keepTask)) taskSel.value = keepTask;
  if ([...kindSel.options].some((o) => o.value === keepKind)) kindSel.value = keepKind;
}

function eventMatchesFilter(e) {
  const taskF = $("#event-filter-task").value;
  const kindF = $("#event-filter-kind").value;
  const q = $("#event-filter-search").value.trim().toLowerCase();
  if (taskF && e.task_id !== taskF) return false;
  if (kindF && e.kind !== kindF) return false;
  if (q) {
    const hay = `${e.kind || ""} ${e.task_id || ""} ${JSON.stringify(e.payload || "")}`.toLowerCase();
    if (!hay.includes(q)) return false;
  }
  return true;
}

function makeEventRow(e) {
  const preview = JSON.stringify(e.payload ?? {});
  return el("tr", { class: "clickable", "data-event-id": String(e.id), onclick: () => inspectEvent(e) },
    el("td", { text: `#${e.id}` }),
    el("td", { text: e.at || "—" }),
    el("td", { text: e.task_id || "—" }),
    el("td", {}, el("span", { class: "st", text: e.kind || "—" })),
    el("td", { class: "payload-cell" }, el("code", { text: preview.slice(0, 180) })));
}

function renderLiveEventsFull() {
  const tbl = $("#live-events");
  const thead = el("thead", {}, el("tr", {}, ...["id", "at", "task", "kind", "payload"].map((h) => el("th", { text: h }))));
  const tbody = el("tbody", {}, ...liveEvents.filter(eventMatchesFilter).map(makeEventRow));
  tbl.replaceChildren(thead, tbody);
  if ($("#follow-logs").checked) {
    const wrap = $("#live-events-wrap");
    wrap.scrollTop = wrap.scrollHeight;
  }
}

function appendLiveEvent(e) {
  const idNum = Number(e.id || 0);
  if (idNum && idNum <= lastEventId) return;
  if (idNum > lastEventId) lastEventId = idNum;
  liveEvents.push(e);
  if (liveEvents.length > 500) liveEvents.shift();

  const kindSel = $("#event-filter-kind");
  if (e.kind && ![...kindSel.options].some((o) => o.value === e.kind)) {
    kindSel.appendChild(el("option", { value: e.kind, text: e.kind }));
  }

  if (!eventMatchesFilter(e)) return;
  let tbody = $("#live-events tbody");
  if (!tbody) { renderLiveEventsFull(); return; }
  tbody.appendChild(makeEventRow(e));
  while (tbody.children.length > 500) tbody.firstElementChild.remove();
  if ($("#follow-logs").checked) {
    const wrap = $("#live-events-wrap");
    wrap.scrollTop = wrap.scrollHeight;
  }
}

async function fetchLiveEvents(pid, { reset = false } = {}) {
  const after = reset ? 0 : lastEventId;
  const taskF = reset ? $("#event-filter-task").value : "";
  const qs = `after=${after}&limit=200${taskF ? `&task=${encodeURIComponent(taskF)}` : ""}`;
  const ev = await GET(`/api/projects/${pid}/events?${qs}`);
  const items = ev.events || [];
  if (reset) {
    liveEvents = items;
    lastEventId = items.reduce((m, x) => Math.max(m, Number(x.id || 0)), 0);
    updateEventFilters();
    renderLiveEventsFull();
  } else {
    for (const item of items) appendLiveEvent(item);
  }
}

async function refreshLive() {
  if (!currentProject && projects.length) setCurrentProject(projects[0].id);
  const pid = currentProject || $("#live-project").value;
  if (!pid) return;
  if (pid !== currentProject) setCurrentProject(pid);

  const [detail, tasksRes] = await Promise.all([
    GET(`/api/projects/${pid}`),
    GET(`/api/projects/${pid}/tasks`),
  ]);
  liveDetail = detail;
  liveTasks = tasksRes.tasks || [];

  $("#live-control-toolbar").replaceChildren(buildControlToolbar(pid, detail));
  const running = liveTasks.filter((t) => ACTIVE_STATES.has(t.status));
  const cur = running[running.length - 1];
  renderProgress(liveTasks);
  fillCards($("#live-cards"), [
    el("div", { class: "card" }, el("div", { class: "k", text: "project status" }), el("div", { class: "v" }, statusBadge(detail.project.status))),
    card("current role", cur ? cur.role : "—"),
    card("current task", cur ? `${cur.id}: ${cur.title}` : "—"),
    card("control", `${detail.control.desired_state} (gen ${detail.control.generation})`),
  ]);
  $("#live-task-count").textContent = `${liveTasks.length} tasks`;
  renderLiveTasksTable(pid, liveTasks);
  if (liveTaskView === "dag") renderDag(pid, liveTasks);

  await fetchLiveEvents(pid, { reset: true });
}

$("#live-project").addEventListener("change", (e) => {
  setCurrentProject(e.target.value);
  lastEventId = 0;
  liveEvents = [];
  refreshLive();
});
$("#event-filter-task").addEventListener("change", renderLiveEventsFull);
$("#event-filter-kind").addEventListener("change", renderLiveEventsFull);
$("#event-filter-search").addEventListener("input", renderLiveEventsFull);
$("#event-refresh-btn").addEventListener("click", () => {
  if (currentProject) fetchLiveEvents(currentProject, { reset: true });
});

/* ------------------------------------------------------------ websocket */
function connectWs() {
  if (!TOKEN) return;
  if (wsReconnectTimer) { clearTimeout(wsReconnectTimer); wsReconnectTimer = null; }
  if (ws) { wsClosingForToken = true; try { ws.close(); } catch { /* ignore */ } ws = null; }
  wsClosingForToken = false;

  const proto = location.protocol === "https:" ? "wss" : "ws";
  const url = `${proto}://${location.host}/ws?token=${encodeURIComponent(TOKEN)}`;
  const socket = new WebSocket(url);
  ws = socket;

  socket.onopen = () => {
    if (ws !== socket) return;
    $("#conn").textContent = "connected";
    $("#conn").className = "conn up";
    const view = (location.hash || "#overview").slice(1);
    if (view === "live" && currentProject && lastEventId > 0) {
      fetchLiveEvents(currentProject, { reset: false });
    }
  };
  socket.onclose = () => {
    if (ws !== socket) return;
    if (wsClosingForToken) return;
    $("#conn").textContent = "reconnecting…";
    $("#conn").className = "conn down";
    wsReconnectTimer = setTimeout(() => {
      if (TOKEN) connectWs();
    }, 2000);
  };
  socket.onmessage = (ev) => {
    let frame;
    try { frame = JSON.parse(ev.data); } catch { return; }
    if (frame.type !== "event") return;
    const view = (location.hash || "#overview").slice(1);
    if (view === "live" && frame.project_id === currentProject) {
      appendLiveEvent(frame);
      if (REFRESH_EVENT_KINDS.has(frame.kind)) {
        Promise.all([
          GET(`/api/projects/${currentProject}`),
          GET(`/api/projects/${currentProject}/tasks`),
        ]).then(([detail, tasksRes]) => {
          liveDetail = detail;
          liveTasks = tasksRes.tasks || [];
          $("#live-control-toolbar").replaceChildren(buildControlToolbar(currentProject, detail));
          renderProgress(liveTasks);
          renderLiveTasksTable(currentProject, liveTasks);
          if (liveTaskView === "dag") renderDag(currentProject, liveTasks);
        }).catch(() => { /* ignore transient */ });
      }
    }
    if (view === "overview") refreshOverview();
  };
}

/* ---------------------------------------------------------------- code */
async function refreshCode() {
  if (!currentProject && projects.length) setCurrentProject(projects[0].id);
  const pid = currentProject || $("#code-project").value;
  if (!pid) return;
  const view = $("#git-view").value;
  const out = await GET(`/api/projects/${pid}/git?view=${view}`);
  const text = out.view === "status" ? out.status : out.view === "diff" ? out.diff
    : out.view === "log" ? out.log : out.head ?? "(no commit)";
  $("#git-output").textContent = text || "(empty)";
  const evidence = (await GET(`/api/projects/${pid}/evidence`)).evidence || [];
  setTable($("#evidence-table"), ["task", "kind", "passed", "summary", "at"],
    evidence.map((e) => [e.task_id, e.kind, e.passed ? "yes" : "no", e.summary, e.at]));
  const checkpoints = (await GET(`/api/projects/${pid}/checkpoints`)).checkpoints || [];
  setTable($("#checkpoint-table"), ["task", "commit", "reason", "at"],
    checkpoints.map((c) => [c.task_id || "—", c.git_commit || "—", c.reason, c.at]));
}

$("#git-view").addEventListener("change", refreshCode);
$("#code-project").addEventListener("change", (e) => { setCurrentProject(e.target.value); refreshCode(); });

/* ------------------------------------------------------------- monitor */
async function refreshMonitor() {
  const health = await GET("/api/health?strata=1");
  const strata = health.strata || null;
  updateGatewayPill(strata);
  const tel = health.telemetry || health;
  const ramTotal = tel.ram_total_bytes;
  const ramUsed = tel.ram_used_bytes;
  const dbBytes = tel.db_bytes;
  const walBytes = tel.wal_bytes;
  const promptTok = tel.last_prompt_tokens;
  const maxCtx = tel.max_context_tokens;

  const hasRam = typeof ramTotal === "number" && ramTotal > 0 && typeof ramUsed === "number";
  const hasDb = typeof dbBytes === "number";
  const hasCtx = typeof promptTok === "number" && typeof maxCtx === "number" && maxCtx > 0;

  fillCards($("#monitor-cards"), [
    card("APE service", health.version ? `ok (${health.version})` : "ok"),
    card("Strata gateway", strata ? (strata.status === "ok" ? "ok" : (strata.status || "error")) : "unavailable"),
    card("Selected model", strata?.model || "unavailable"),
    card("System RAM", hasRam ? `${formatBytes(ramUsed)} / ${formatBytes(ramTotal)}` : "unavailable"),
    card("DB + WAL size", hasDb ? formatBytes(dbBytes + (walBytes || 0)) : "unavailable",
      hasDb && typeof walBytes === "number" ? `db ${formatBytes(dbBytes)} · wal ${formatBytes(walBytes)}` : null),
    card("Context utilization", hasCtx ? `${((promptTok / maxCtx) * 100).toFixed(1)}%` : "unavailable",
      hasCtx ? `${promptTok.toLocaleString()} / ${maxCtx.toLocaleString()} tokens` : null),
    card("GPU / VRAM", "unavailable (not exposed through the Backend API)"),
  ]);

  const bars = [];
  if (hasRam) bars.push(meter("System RAM", ramUsed, ramTotal, `${formatBytes(ramUsed)} / ${formatBytes(ramTotal)}`));
  if (hasCtx) bars.push(meter("Context Utilization", promptTok, maxCtx, `${promptTok.toLocaleString()} / ${maxCtx.toLocaleString()} tok`));
  if (hasDb) {
    const totalDb = dbBytes + (walBytes || 0);
    bars.push(el("div", { class: "meter" },
      el("div", { class: "meter-head" },
        el("span", { class: "meter-label", text: "SQLite Storage (DB + WAL)" }),
        el("span", { class: "meter-value", text: formatBytes(totalDb) })),
      el("div", { class: "muted", text: `ape.db: ${formatBytes(dbBytes)} · wal: ${formatBytes(walBytes || 0)}` })));
  }
  const barsRoot = $("#monitor-bars");
  if (bars.length) {
    barsRoot.classList.remove("hidden");
    barsRoot.replaceChildren(...bars);
  } else {
    barsRoot.classList.add("hidden");
  }

  $("#monitor-strata").textContent = JSON.stringify(strata || { available: false }, null, 2);
  const pid = currentProject || projects[0]?.id;
  if (pid) {
    const usage = await GET(`/api/projects/${pid}/inference`);
    $("#monitor-usage").textContent = JSON.stringify(usage, null, 2);
  }
}

$("#monitor-refresh-btn").addEventListener("click", refreshMonitor);

/* ------------------------------------------------------------- settings */
async function refreshSettings() {
  if (!currentProject && projects.length) setCurrentProject(projects[0].id);
  const pid = currentProject || $("#settings-project").value;
  if (!pid) return;
  const [policyRes, detail] = await Promise.all([
    GET(`/api/projects/${pid}/policy`),
    GET(`/api/projects/${pid}`),
  ]);
  const policy = policyRes.policy || {};
  const counters = detail.counters || {};

  // Budget counters
  const budgetItems = [];
  const projCalls = counters["calls:project"] ?? counters.calls_project ?? detail.usage?.calls ?? 0;
  const projLimit = Number(policy.max_model_calls_per_project ?? 400);
  budgetItems.push(meter("Project Model Calls", Number(projCalls), projLimit));

  const lastPrompt = detail.last_prompt_tokens ?? detail.usage?.last_prompt_tokens;
  const ctxLimit = Number(policy.max_context_tokens ?? 524288);
  if (typeof lastPrompt === "number" && ctxLimit > 0) {
    budgetItems.push(meter("Last Prompt Context", lastPrompt, ctxLimit, `${lastPrompt.toLocaleString()} / ${ctxLimit.toLocaleString()} tok`));
  }
  for (const [k, v] of Object.entries(counters)) {
    if (k === "calls:project" || k === "calls_project") continue;
    const isTaskCall = k.startsWith("calls:task:");
    if (isTaskCall) {
      budgetItems.push(meter(`Calls (${k.replace("calls:task:", "")})`, Number(v), Number(policy.max_model_calls_per_task ?? 12)));
    }
  }
  $("#budget-counters").replaceChildren(...budgetItems);

  // Typed policy inputs with inline Save button
  const rows = Object.entries(policy).map(([k, v]) => {
    let inputEl;
    if (typeof v === "boolean") {
      inputEl = el("input", { type: "checkbox", checked: v });
    } else if (typeof v === "number") {
      inputEl = el("input", { type: "number", step: Number.isInteger(v) ? "1" : "any", value: String(v) });
    } else {
      const strVal = typeof v === "object" ? JSON.stringify(v) : String(v);
      inputEl = el("input", { type: "text", value: strVal });
    }
    const saveBtn = el("button", {
      class: "btn sm",
      type: "button",
      text: "Save",
      onclick: async () => {
        let nextVal;
        if (typeof v === "boolean") nextVal = inputEl.checked;
        else if (typeof v === "number") {
          const parsed = Number(inputEl.value);
          if (!Number.isFinite(parsed)) {
            msg($("#policy-msg"), `Invalid number for ${k}`, true);
            return;
          }
          nextVal = parsed;
        } else {
          const raw = inputEl.value.trim();
          try { nextVal = JSON.parse(raw); } catch { nextVal = raw; }
        }
        saveBtn.disabled = true;
        try {
          await PUT(`/api/projects/${pid}/policy`, { [k]: nextVal });
          msg($("#policy-msg"), `Updated ${k}`, false, true);
          toast(`Policy '${k}' updated`, "ok");
          await refreshSettings();
        } catch (e) {
          msg($("#policy-msg"), String(e.message || e), true);
          toast(`Failed to update '${k}': ${e.message}`, "err");
        } finally {
          saveBtn.disabled = false;
        }
      },
    });
    return [
      el("td", {}, el("span", { class: "st", text: k })),
      el("td", { text: typeof v }),
      el("td", {}, el("div", { class: "policy-input-cell" }, inputEl, saveBtn)),
    ];
  });
  setTable($("#policy-table"), ["key", "type", "value"], rows);
}

$("#settings-project").addEventListener("change", (e) => { setCurrentProject(e.target.value); refreshSettings(); });

$("#policy-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const pid = currentProject || $("#settings-project").value;
  let value = $("#f-policy-value").value.trim();
  try { value = JSON.parse(value); } catch { /* keep as string */ }
  const key = $("#f-policy-key").value.trim();
  try {
    await PUT(`/api/projects/${pid}/policy`, { [key]: value });
    msg($("#policy-msg"), `policy '${key}' updated`, false, true);
    toast(`Policy '${key}' updated`, "ok");
    await refreshSettings();
  } catch (e) {
    msg($("#policy-msg"), String(e.message || e), true);
    toast(`Policy update failed: ${e.message}`, "err");
  }
});

/* ---------------------------------------------------------------- boot */
(async function boot() {
  if (!TOKEN) {
    $("#conn").textContent = "no token";
    $("#conn").className = "conn down";
    openTokenModal("API token required to connect to APE Backend.");
    return;
  }
  try {
    await refreshAll();
    connectWs();
    showView((location.hash || "#overview").slice(1) || "overview");
  } catch (e) {
    if (e.status === 401) {
      openTokenModal("Saved token was rejected (401). Please paste a valid token.");
    } else {
      toast(`Startup error: ${e.message}`, "err");
    }
  }
})();
