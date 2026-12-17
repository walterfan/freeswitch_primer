// fs-agent web UI. No framework; DOM is written with textContent only.
"use strict";

const TOKEN_KEY = "fs-agent-token";
const POLL_MS = 2000;
const state = { selected: null, detail: null, job: null, view: "output", viewLines: [], viewTitle: "Output" };

(function takeToken() {
  const m = /(?:^#|&)token=([A-Za-z0-9_-]{16,})/.exec(location.hash);
  if (m) {
    sessionStorage.setItem(TOKEN_KEY, m[1]);
    history.replaceState(null, "", location.pathname + location.search);
  }
})();

const $ = (id) => document.getElementById(id);

function el(tag, opts = {}, children = []) {
  const n = document.createElement(tag);
  if (opts.text !== undefined) n.textContent = String(opts.text);
  if (opts.cls) n.className = opts.cls;
  if (opts.title) n.title = opts.title;
  if (opts.on) for (const [k, f] of Object.entries(opts.on)) n.addEventListener(k, f);
  for (const c of children) n.appendChild(c);
  return n;
}

async function api(path, body) {
  const headers = { "X-FS-Agent-Token": sessionStorage.getItem(TOKEN_KEY) || "" };
  const init = { headers, cache: "no-store" };
  if (body !== undefined) {
    init.method = "POST";
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const res = await fetch(path, init);
  let data = {};
  try { data = await res.json(); } catch (_) { /* non-JSON error */ }
  if (res.status === 401) { state.unauthorized = true; $("tokenhelp").hidden = false; }
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function say(text, isError) {
  const m = $("message");
  m.textContent = text || "";
  m.classList.toggle("error", !!isError);
}

function shortTime(ts) {
  if (!ts) return "-";
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (s >= 3600) return `${Math.floor(s / 3600)}h ago`;
  if (s >= 60) return `${Math.floor(s / 60)}m ago`;
  return `${s}s ago`;
}

// --- rendering ------------------------------------------------------------------

function renderRuns(data) {
  $("root").textContent = data.root;
  const list = $("runlist");
  list.replaceChildren();
  $("norun").hidden = data.runs.length > 0;
  for (const r of data.runs) {
    const li = el("li", {
      cls: r.id === state.selected ? "selected" : "",
      title: r.error || r.task,
      on: { click: () => select(r.id) },
    }, [
      el("span", { cls: `pill ${r.outcome}`, text: r.outcome }),
      el("div", { cls: "runtext" }, [
        el("div", { cls: "runtask", text: r.task || r.id }),
        el("div", { cls: "muted small", text: `${r.id}  ·  it ${r.iteration}/${r.max_iterations ?? "?"}` }),
      ]),
    ]);
    list.appendChild(li);
  }
  if (!state.selected && data.runs.length) select(data.runs[0].id);
  if (state.selected && !data.runs.some((r) => r.id === state.selected)) {
    state.selected = null;
    state.detail = null;
    renderDetail();
  }
}

function renderDetail() {
  const d = state.detail;
  $("placeholder").hidden = !!d;
  $("run").hidden = !d;
  if (!d) return;
  if (d.error) {
    $("task").textContent = d.id;
    $("outcome").textContent = "error";
    $("outcome").className = "pill error";
    say(d.error, true);
    return;
  }
  const outcome = d.outcome;
  $("outcome").textContent = outcome;
  $("outcome").className = `pill ${outcome}`;
  $("task").textContent = (d.task || "").split("\n")[0];
  $("branch").textContent = d.committed ? `${d.branch}  (committed ${d.committed.slice(0, 12)}, not pushed)` : d.branch;
  $("base").textContent = (d.base || "").slice(0, 12);
  $("worktree").textContent = d.worktree;
  const b = d.budget || {};
  $("iteration").textContent =
    `${d.iteration}/${b.max_iterations ?? "?"}  ·  budget ${b.max_minutes ?? "?"} min, stop after ` +
    `${b.max_repeat_failures ?? "?"} repeats  ·  loop started ${shortTime(d.loop_started_at)}` +
    (d.stop_reason ? `  ·  STOPPED: ${d.stop_reason}` : "");
  const plan = d.plan || {};
  $("plan").textContent = ((plan.files || []).join(", ") || "(no files planned)") +
    (plan.runtime ? "  +sip-runtime" : "");
  $("stale").hidden = d.checked_fingerprint || !!d.committed || !d.gates.length;

  const rows = $("gaterows");
  rows.replaceChildren();
  if (!d.gates.length) {
    rows.appendChild(el("tr", {}, [el("td", { text: "No gates run yet — press Run gates.", cls: "muted" })]))
      .firstChild.colSpan = 6;
  }
  for (const g of d.gates) {
    const tools = el("td", { cls: "rowtools" });
    if (g.has_evidence) tools.appendChild(el("button", { cls: "link", text: "evidence", on: { click: () => showEvidence(g.gate) } }));
    if (g.status !== "skipped") tools.appendChild(el("button", { cls: "link", text: "rerun", on: { click: () => act({ action: "gate", gate: g.gate }) } }));
    rows.appendChild(el("tr", {}, [
      el("td", { text: g.gate, cls: "mono" }),
      el("td", { text: g.required ? "yes" : "no" }),
      el("td", {}, [el("span", { cls: `pill ${g.status}`, text: g.status })]),
      el("td", { text: g.iteration || "-" }),
      el("td", { text: g.reason || "" }),
      tools,
    ]));
  }
  updateButtons();
}

function updateButtons() {
  const d = state.detail;
  const busy = !!(state.job && state.job.running);
  for (const id of ["btn-auto", "btn-discard"]) $(id).disabled = busy || !d || !!d.error;
  $("btn-commit").disabled = busy || !d || !d.complete || !!d.committed;
  $("btn-commit").title = d && d.committed ? "Already committed"
    : d && d.complete ? "Commit the verified change locally" : "Needs every required gate to pass for the current code";
  $("btn-cancel").hidden = !busy;
  document.querySelectorAll(".rowtools button").forEach((b) => {
    if (b.textContent === "rerun") b.disabled = busy;
  });
  const badge = $("jobbadge");
  if (state.job) {
    badge.hidden = false;
    badge.textContent = state.job.running
      ? `${state.job.label} running ${state.job.elapsed}`
      : `${state.job.label}: exit ${state.job.returncode} (${state.job.elapsed})`;
    badge.className = "badge " + (state.job.running ? "running" : state.job.returncode === 0 ? "pass" : "fail");
  } else {
    badge.hidden = true;
  }
}

function renderViewer() {
  const v = $("viewer");
  const lines = state.view === "output" ? (state.job ? state.job.lines : ["(no job has run since the server started)"]) : state.viewLines;
  $("viewtitle").textContent = state.view === "output" ? (state.job ? `Output: ${state.job.label}` : "Output") : state.viewTitle;
  const atBottom = v.scrollTop + v.clientHeight >= v.scrollHeight - 8;
  const frag = document.createDocumentFragment();
  const isDiff = state.view === "diff";
  for (const line of lines) {
    let cls = "";
    if (isDiff) {
      if (line.startsWith("+") && !line.startsWith("+++")) cls = "add";
      else if (line.startsWith("-") && !line.startsWith("---")) cls = "del";
      else if (line.startsWith("@@")) cls = "hunk";
    } else if (/\b(FAIL|error)\b/.test(line)) cls = "del";
    frag.appendChild(el("span", { cls, text: line + "\n" }));
  }
  v.replaceChildren(frag);
  if (state.view === "output" && atBottom) v.scrollTop = v.scrollHeight;
}

// --- data flow ------------------------------------------------------------------

async function select(id) {
  state.selected = id;
  state.view = "output";
  document.querySelectorAll("#runlist li").forEach((li) => li.classList.remove("selected"));
  await refreshDetail();
  await refreshRuns();
}

async function refreshRuns() {
  if (state.unauthorized) return; // reopen the printed URL to get a valid token
  try {
    const data = await api("/api/runs");
    $("tokenhelp").hidden = true;
    const key = JSON.stringify([data, state.selected]);
    if (key === state.runsKey) return; // unchanged: keep DOM (hover, focus, clicks)
    state.runsKey = key;
    renderRuns(data);
  } catch (e) { say(e.message, true); }
}

async function refreshDetail() {
  if (state.unauthorized) return;
  if (!state.selected) { renderDetail(); return; }
  try {
    const detail = await api(`/api/run?id=${encodeURIComponent(state.selected)}`);
    const key = JSON.stringify(detail);
    if (key === state.detailKey && state.detail) { updateButtons(); return; }
    state.detailKey = key;
    state.detail = detail;
  } catch (e) {
    state.detail = null;
    state.detailKey = null;
    say(e.message, true);
  }
  renderDetail();
}

async function refreshJob() {
  if (state.unauthorized) return;
  try {
    const prev = state.job && state.job.running;
    state.job = (await api("/api/job")).job;
    if (prev && state.job && !state.job.running) {
      say(`${state.job.label} finished with exit ${state.job.returncode}`, state.job.returncode !== 0);
      await refreshDetail();
      await refreshRuns();
    }
    updateButtons();
    if (state.view === "output") renderViewer();
  } catch (_) { /* reported by refreshRuns */ }
}

async function showText(kind, path) {
  try {
    const data = await api(path);
    state.view = kind;
    state.viewTitle = data.title;
    state.viewLines = data.lines.length ? data.lines : ["(empty)"];
    renderViewer();
    $("viewer").scrollTop = 0;
  } catch (e) { say(e.message, true); }
}

const q = () => encodeURIComponent(state.selected);
const showEvidence = (gate) => showText("evidence", `/api/evidence?id=${q()}&gate=${encodeURIComponent(gate)}`);

async function act(body) {
  try {
    const res = await api("/api/action", { id: state.selected, ...body });
    say(res.message);
    state.view = "output";
    await refreshJob();
  } catch (e) { say(e.message, true); }
}

// --- wiring ---------------------------------------------------------------------

document.addEventListener("DOMContentLoaded", () => {
  $("btn-auto").addEventListener("click", () => act({ action: "gate", gate: "auto" }));
  $("btn-diff").addEventListener("click", () => showText("diff", `/api/diff?id=${q()}`));
  $("btn-report").addEventListener("click", () => showText("report", `/api/report?id=${q()}`));
  $("btn-output").addEventListener("click", () => { state.view = "output"; renderViewer(); });
  $("btn-cancel").addEventListener("click", () => {
    if (confirm(`Cancel ${state.job ? state.job.label : "the job"}?`)) act({ action: "cancel" });
  });
  $("btn-commit").addEventListener("click", () => {
    $("subject").value = "";
    $("body").value = "";
    $("commitdlg").returnValue = "";
    $("commitdlg").showModal();
  });
  $("commitdlg").addEventListener("close", () => {
    if ($("commitdlg").returnValue !== "ok") return;
    const subject = $("subject").value.trim();
    if (!/^\[[A-Za-z0-9_.+\-/ ]+\] \S.{3,}$/.test(subject)) {
      say("Subject must look like '[mod_x] Summary' (upstream convention)", true);
      return;
    }
    act({ action: "commit", subject, body: $("body").value });
  });
  $("btn-discard").addEventListener("click", () => {
    $("discardid").textContent = state.selected;
    $("discardinput").value = "";
    $("discarddlg").returnValue = "";
    $("discarddlg").showModal();
  });
  $("discarddlg").addEventListener("close", () => {
    if ($("discarddlg").returnValue !== "ok") return;
    act({ action: "discard", confirm: $("discardinput").value.trim() });
  });

  if (!sessionStorage.getItem(TOKEN_KEY)) {
    state.unauthorized = true;
    $("tokenhelp").hidden = false;
  }
  refreshRuns();
  refreshJob();
  setInterval(refreshRuns, POLL_MS * 2);
  setInterval(refreshDetail, POLL_MS * 2);
  setInterval(refreshJob, POLL_MS / 2);
});
