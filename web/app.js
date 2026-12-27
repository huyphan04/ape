/* APE Web Dashboard — talks only to the Backend REST API + WebSocket.
   No fake data: anything the API does not expose is marked "unavailable". */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

let TOKEN = localStorage.getItem("ape_token") || "";
let projects = [];
let currentProject = "";
let ws = null;

/* ---------------------------------------------------------------- API */
async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: { "X-APE-Token": TOKEN, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  let payload = null;
  try { payload = text ? JSON.parse(text) : null; } catch { payload = { raw: text }; }
  if (!res.ok) throw Object.assign(new Error(payload?.error || `HTTP ${res.status}`), { status: res.status, payload });
  return payload;
}
const GET = (p) => api("GET", p);
const POST = (p, b) => api("POST", p, b ?? {});
const PUT = (p, b) => api("PUT", p, b);

/* ------------------------------------------------------------- tokens */
function ensureToken() {
  if (TOKEN) return true;
  const t = window.prompt("Backend API token (see `ape token` or data/server.token):");
  if (!t) return false;
  TOKEN = t.trim();
  localStorage.setItem("ape_token", TOKEN);
  return true;
}

$("#token-btn").addEventListener("click", () => {
  localStorage.removeItem("ape_token");
  TOKEN = "";
  connectWs();
  refreshAll();
});

/* ---------------------------------------------------------------- DOM */
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else node.setAttribute(k, v);
  }
  for (const child of children.flat()) {
    node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

function table(headers, rows) {
  const thead = el("thead", {}, el("tr", {}, ...headers.map((h) => el("th", { text: h }))));
  const tbody = el("tbody", {}, ...rows.map((r) =>
    el("tr", {}, ...r.map((c) => (c instanceof Node ? c : el("td", { text: String(c ?? "—") }))))));
  return el("table", {}, thead, tbody);
}

function card(k, v) {
  return el("div", { class: "card" }, el("div", { class: "k", text: k }), el("div", { class: "v", text: v }));
}

function fillCards(root, cards) {
  root.replaceChildren(...cards);
}

function msg(node, text, err = false) {
  node.textContent = text;
  node.className = err ? "msg err" : "msg";
}

/* ------------------------------------------------------------- router */
const VIEWS = ["overview", "projects", "live", "code", "monitor", "settings"];

function showView(name) {
  for (const v of VIEWS) {
    const section = $(`#view-${v}`);
    section.classList.toggle("active", v === name);
    $(`#nav a[data-view="${v}"]`).classList.toggle("active", v === name);
  }
  refreshView(name);
}

window.addEventListener("hashchange", () => showView((location.hash || "#overview").slice(1)));

function refreshView(name) {
  if (name === "overview") return refreshOverview();
  if (name === "projects") return refreshProjects();
  if (name === "live") return refreshLive();
  if (name === "code") return refreshCode();
  if (name === "monitor") return refreshMonitor();
  if (name === "settings") return refreshSettings();
}

async function refreshAll() {
  await refreshOverview();
  await refreshProjects();
  fillProjectSelects();
}

/* ------------------------------------------------------------ overview */
async function refreshOverview() {
  let health;
  try { health = await GET("/api/health"); } catch (e) { return; }
  const active = health.execution_active || null;
  fillCards($("#overview-cards"), [
    card("Service", health.version ? `ok (${health.version})` : "ok"),
    card("Active execution", active || "none"),
    card("Data dir", health.data_dir || "—"),
  ]);
  const list = await GET("/api/projects");
  projects = list.projects || [];
  const rows = projects.map((p) => [
    p.id, p.name, el("td", {}, el("span", { class: "st", text: p.status })),
    `${p.counts?.total ?? 0} tasks`,
    Object.entries(p.counts?.by_status || {}).map(([k, v]) => `${k}:${v}`).join(" ") || "—",
  ]);
  const t = $("#overview-projects");
  t.replaceChildren(table(["id", "name", "status", "tasks", "by status"], rows));
}

/* ------------------------------------------------------------ projects */
async function refreshProjects() {
  const list = await GET("/api/projects");
  projects = list.projects || [];
  const rows = projects.map((p) => {
    const by = p.counts?.by_status || {};
    const summary = Object.entries(by).map(([k, v]) => `${k}:${v}`).join(" ");
    return [p.id, p.name, el("td", {}, el("span", { class: "st", text: p.status })),
            p.counts?.total ?? 0, summary || "—",
            el("td", {}, el("button", { class: "btn", text: "open",
              onclick: () => openProject(p.id) }))];
  });
  $("#project-table").replaceChildren(table(["id", "name", "status", "tasks", "by status", ""], rows));
  fillProjectSelects();
}

function fillProjectSelects() {
  for (const id of ["live-project", "code-project", "settings-project"]) {
    const sel = $(`#${id}`);
    const keep = sel.value;
    sel.replaceChildren(...projects.map((p) =>
      el("option", { value: p.id, text: `${p.name} (${p.id})` })));
    if (keep && [...sel.options].some((o) => o.value === keep)) sel.value = keep;
  }
}

$("#create-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const lines = (v) => v.split("\n").map((s) => s.trim()).filter(Boolean);
  try {
    const p = await POST("/api/projects", {
      name: $("#f-name").value,
      objective: $("#f-objective").value,
      workspace: $("#f-workspace").value,
      requirements: lines($("#f-reqs").value),
      acceptance: lines($("#f-acc").value),
    });
    msg($("#create-msg"), `created ${p.id}`);
    await refreshProjects();
    openProject(p.id);
  } catch (e) {
    msg($("#create-msg"), String(e.message || e), true);
  }
});

async function openProject(pid) {
  currentProject = pid;
  for (const id of ["live-project", "code-project", "settings-project"]) {
    const sel = $(`#${id}`);
    if ([...sel.options].some((o) => o.value === pid)) sel.value = pid;
  }
  const detail = await GET(`/api/projects/${pid}`);
  const panel = $("#project-detail");
  panel.classList.remove("hidden");
  const p = detail.project;
  const ctrl = detail.control;
  panel.replaceChildren(
    el("h3", { text: `${p.name} (${p.id})` }),
    el("div", { class: "cards" },
       card("status", p.status),
       card("workspace", p.workspace),
       card("control", `${ctrl.desired_state} (gen ${ctrl.generation})`),
       card("active execution", detail.active_execution ? "yes" : "no"),
       card("inference", `${detail.usage.calls} calls`)),
    el("pre", { class: "output", text: `objective: ${p.objective}` }),
  );
  showView("projects");
  location.hash = "#projects";
}

/* ---------------------------------------------------------------- live */
async function refreshLive() {
  if (!currentProject && projects.length) currentProject = projects[0].id;
  const pid = currentProject || $("#live-project").value;
  if (!pid) return;
  const detail = await GET(`/api/projects/${pid}`);
  const tasks = (await GET(`/api/projects/${pid}/tasks`)).tasks || [];
  const running = tasks.filter((t) => ["RUNNING", "TESTING", "REVIEWING", "VERIFYING", "RECOVERING"].includes(t.status));
  const cur = running[running.length - 1];
  fillCards($("#live-cards"), [
    card("project status", detail.project.status),
    card("current role", cur ? cur.role : "—"),
    card("current task", cur ? `${cur.id}: ${cur.title}` : "—"),
    card("control", `${detail.control.desired_state} (gen ${detail.control.generation})`),
  ]);
  $("#live-tasks").replaceChildren(table(
    ["id", "status", "role", "depth", "title", "deps"],
    tasks.map((t) => [t.id, el("td", {}, el("span", { class: "st", text: t.status })),
                      t.role, t.depth, t.title, (t.deps || []).join(", ") || "—"])));
  await refreshLiveEvents(pid);
}

async function refreshLiveEvents(pid, after = 0) {
  const ev = await GET(`/api/projects/${pid}/events?after=${after}&limit=100`);
  const rows = (ev.events || []).map((e) => [
    `#${e.id}`, e.at, e.task_id || "—", e.kind,
    el("td", {}, el("code", { text: JSON.stringify(e.payload).slice(0, 200) })),
  ]);
  $("#live-events").replaceChildren(table(["id", "at", "task", "kind", "payload"], rows));
}

/* ------------------------------------------------------------ websocket */
function connectWs() {
  if (!TOKEN) return;
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const url = `${proto}://${location.host}/ws?token=${encodeURIComponent(TOKEN)}`;
  ws = new WebSocket(url);
  ws.onopen = () => { $("#conn").textContent = "connected"; $("#conn").className = "conn up"; };
  ws.onclose = () => {
    $("#conn").textContent = "reconnecting…"; $("#conn").className = "conn down";
    setTimeout(() => { if (!ensureToken()) return; connectWs(); }, 2000);
  };
  ws.onmessage = (ev) => {
    let frame;
    try { frame = JSON.parse(ev.data); } catch { return; }
    if (frame.type !== "event") return;
    const view = (location.hash || "#overview").slice(1);
    if (view === "live" && frame.project_id === currentProject) {
      refreshLiveEvents(currentProject);
    }
    if (view === "overview") refreshOverview();
  };
}

/* ---------------------------------------------------------------- code */
async function refreshCode() {
  if (!currentProject && projects.length) currentProject = projects[0].id;
  const pid = currentProject || $("#code-project").value;
  if (!pid) return;
  const view = $("#git-view").value;
  const out = await GET(`/api/projects/${pid}/git?view=${view}`);
  const text = out.view === "status" ? out.status : out.view === "diff" ? out.diff
    : out.view === "log" ? out.log : out.head ?? "(no commit)";
  $("#git-output").textContent = text || "(empty)";
  const evidence = (await GET(`/api/projects/${pid}/evidence`)).evidence || [];
  $("#evidence-table").replaceChildren(table(
    ["task", "kind", "passed", "summary", "at"],
    evidence.map((e) => [e.task_id, e.kind, e.passed ? "yes" : "no",
                         e.summary, e.at])));
  const checkpoints = (await GET(`/api/projects/${pid}/checkpoints`)).checkpoints || [];
  $("#checkpoint-table").replaceChildren(table(
    ["task", "commit", "reason", "at"],
    checkpoints.map((c) => [c.task_id || "—", c.git_commit || "—", c.reason, c.at])));
}

$("#git-view").addEventListener("change", refreshCode);
$("#code-project").addEventListener("change", (e) => { currentProject = e.target.value; refreshCode(); });

/* ------------------------------------------------------------- monitor */
async function refreshMonitor() {
  const health = await GET("/api/health?strata=1");
  const strata = health.strata || null;
  fillCards($("#monitor-cards"), [
    card("APE service", "ok"),
    card("Strata gateway", strata ? (strata.status === "ok" ? "ok" : strata.status) : "unavailable"),
    card("Selected model", strata?.model || "unavailable"),
    card("Context utilization", "unavailable (not exposed by the gateway API)"),
    card("GPU / VRAM", "unavailable (not exposed through the Backend API)"),
    card("System RAM", "unavailable (not exposed through the Backend API)"),
  ]);
  $("#monitor-strata").textContent = JSON.stringify(strata || { available: false }, null, 2);
  const pid = currentProject || projects[0]?.id;
  if (pid) {
    const usage = await GET(`/api/projects/${pid}/inference`);
    $("#monitor-usage").textContent = JSON.stringify(usage, null, 2);
  }
}

/* ------------------------------------------------------------- settings */
async function refreshSettings() {
  if (!currentProject && projects.length) currentProject = projects[0].id;
  const pid = currentProject || $("#settings-project").value;
  if (!pid) return;
  const policy = (await GET(`/api/projects/${pid}/policy`)).policy || {};
  $("#policy-table").replaceChildren(table(
    ["key", "value"],
    Object.entries(policy).map(([k, v]) => [k, typeof v === "object" ? JSON.stringify(v) : String(v)])));
}

$("#settings-project").addEventListener("change", (e) => { currentProject = e.target.value; refreshSettings(); });

$("#policy-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const pid = currentProject || $("#settings-project").value;
  let value = $("#f-policy-value").value.trim();
  try { value = JSON.parse(value); } catch { /* keep as string */ }
  try {
    await PUT(`/api/projects/${pid}/policy`, { [$("#f-policy-key").value]: value });
    msg($("#policy-msg"), "policy updated");
    await refreshSettings();
  } catch (e) {
    msg($("#policy-msg"), String(e.message || e), true);
  }
});

/* ---------------------------------------------------------------- boot */
(async function boot() {
  if (!ensureToken()) { alert("token required"); return; }
  await refreshAll();
  connectWs();
  showView((location.hash || "#overview").slice(1));
})();