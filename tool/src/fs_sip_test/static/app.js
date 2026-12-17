/* No credentials, SIP addresses, raw protocol or DTMF history are persisted here. */
const $ = (id) => document.getElementById(id);
let token = "";
let selected = null;
let authenticated = false;
let polling = false;
const endpoints = new Map();
const stateNames = {
  idle: "空闲", starting: "启动中", ready: "就绪", registering: "注册中", registered: "已注册",
  unregistered: "未注册", calling: "呼叫中", incoming: "呼入", ringing: "振铃中", early: "协商中",
  established: "通话中", disconnected: "已挂断", active: "媒体活跃", held: "保持中",
  stopped: "已停止", failed: "失败", inactive: "媒体未激活",
};
const errors = {
  authentication_required: "访问令牌无效，请重新连接。", missing_env: "服务端缺少环境变量，请按说明配置 SIP 账号或目标变量。",
  native_unavailable: "尚未安装 PJSUA2。请先运行 scripts/build-pjsip.sh。",
  native_error: "原生 SIP 操作失败，请查看事件时间线与 doctor 诊断结果。",
  invalid_config: "配置或场景不合法，请检查字段、步骤顺序和隔离实验选项。",
  invalid_state: "当前状态不支持此动作，请先确认线路、通话和媒体状态。",
  capacity: "已达到端点或通话容量，请先断开空闲端点。", timeout: "等待超时，请检查测试路由和对端状态。",
  registration_rejected: "注册被拒绝，请检查账号授权。", codec_unavailable: "所选 codec 不可用，请重新构建 PJSIP。",
  assertion_failed: "断言未满足，请查看信令与媒体事件。", media_error: "媒体文件或录音操作失败，请检查 WAV 格式与媒体目录。",
  path_rejected: "文件路径或权限不符合要求。", rate_limited: "操作过于频繁，请稍后重试。",
  worker_exited: "原生进程退出，请运行 doctor 并查看构建记录。", cleanup_failed: "清理未确认，服务端注册可能需要等待过期。",
};

function notice(message, error = false) {
  $("notice").textContent = message;
  $("notice").classList.toggle("error", error);
}

async function api(path, method = "GET", body) {
  if (!token) throw new Error("authentication_required");
  const response = await fetch(path, {
    method, headers: {Authorization: `Bearer ${token}`, "Content-Type": "application/json"},
    credentials: "omit", cache: "no-store", body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) {
    const code = data.error || data.detail;
    throw new Error(Object.hasOwn(errors, code) ? code : "invalid_config");
  }
  return data;
}

function guarded(operation) {
  return async (event) => {
    if (event) event.preventDefault();
    try { await operation(event); }
    catch (error) { notice(errors[error.message] || "操作失败，请确认本地服务仍在运行。", true); }
  };
}

function profile() {
  const data = new FormData($("profile-form"));
  const value = {schema_version: 1};
  for (const key of ["server_host_env", "username_env", "transport", "bind_address", "codec"]) {
    value[key] = String(data.get(key));
  }
  for (const key of ["password_env", "sip_domain_env", "ca_file"]) value[key] = String(data.get(key) || "") || null;
  for (const key of ["server_port", "bind_port", "max_calls", "answer_delay"]) value[key] = Number(data.get(key));
  for (const key of ["register", "auto_answer", "lab_mode"]) value[key] = data.has(key);
  return value;
}

function validEnv(id) {
  const field = $(id);
  if (!/^[A-Z][A-Z0-9_]{0,79}$/.test(field.value)) {
    field.reportValidity(); throw new Error("invalid_config");
  }
  return field.value;
}

function addSession(id) {
  if (!/^[0-9a-f]{16}$/.test(id)) throw new Error("invalid_config");
  if (!endpoints.has(id)) endpoints.set(id, {id, states: {}, directions: {}, events: [], after: -1, exit_code: null});
  selected = id;
  render();
}

function render() {
  $("sessions").replaceChildren();
  for (const session of endpoints.values()) {
    const button = document.createElement("button");
    button.className = `session${session.id === selected ? " active" : ""}`;
    button.textContent = `◉  ${session.id.slice(0, 8)}`;
    const description = document.createElement("small");
    description.textContent = session.exit_code === null ? (stateNames[session.states.registration] || "就绪") : `已结束 · exit ${session.exit_code}`;
    button.append(description);
    button.addEventListener("click", () => { selected = session.id; render(); });
    $("sessions").append(button);
  }
  const session = endpoints.get(selected);
  const slot = $("slot").value;
  const state = session?.states[slot] || "idle";
  const live = authenticated && session && session.exit_code === null;
  $("endpoint-count").textContent = `${[...endpoints.values()].filter((s) => s.exit_code === null).length} / 8`;
  $("selected-label").textContent = selected ? selected.slice(0, 8) : "尚未创建";
  $("reg-state").textContent = stateNames[session?.states.registration] || "—";
  $("call-state").textContent = state;
  $("display-state").textContent = session ? (stateNames[state] || state) : "等待测试端点";
  $("stop-endpoint").disabled = !live;
  $("create-endpoint").disabled = !authenticated;
  document.querySelectorAll("[data-control]").forEach((button) => { button.disabled = !live; });
  $("answer").disabled = !live || session.directions[slot] !== "incoming" || !["incoming", "ringing", "early"].includes(state);
  for (const id of ["hold", "resume", "transfer", "attended-transfer", "play", "record-start"]) {
    $(id).disabled = !live || state !== "established";
  }
  $("hangup").disabled = !live || ["idle", "disconnected"].includes(state);
  const packetEvent = session?.events.findLast((e) => e.type === "media" && e.slot === slot && e.value !== undefined);
  $("packet-count").textContent = packetEvent?.value ?? 0;
  renderLogs();
}

function renderLogs() {
  const session = endpoints.get(selected);
  const all = session?.events || [];
  const filter = $("log-filter").value;
  const events = all.filter((e) => filter === "all" || e.type === filter).slice(-250);
  $("log-count").textContent = `${all.length} EVENTS`;
  const container = $("logs");
  const atBottom = container.scrollHeight - container.scrollTop - container.clientHeight < 40;
  container.replaceChildren();
  if (!events.length) {
    const empty = document.createElement("div"); empty.className = "empty-log";
    empty.textContent = "暂无匹配事件。测试完成后可导出完整报告。"; container.append(empty);
  }
  for (const event of events) {
    const row = document.createElement("div");
    row.className = `log-row${event.type === "error" || event.passed === false ? " error" : ""}`;
    const time = document.createElement("span"); time.className = "time";
    time.textContent = `${(event.time_ms / 1000).toFixed(3)}s`;
    const type = document.createElement("span"); type.className = "log-type"; type.textContent = event.type;
    const detail = document.createElement("span");
    const fields = [event.slot, event.op, event.state, event.code];
    if (event.sip_status !== undefined) fields.push(`SIP ${event.sip_status}`);
    if (event.value !== undefined) fields.push(`value=${event.value}`);
    if (event.step !== undefined) fields.push(`step ${event.step + 1}`);
    if (event.passed !== undefined) fields.push(event.passed ? "PASS" : "FAIL");
    detail.textContent = fields.filter((f) => f !== undefined && f !== null).join(" · ");
    row.append(time, type, detail); container.append(row);
  }
  if (atBottom) container.scrollTop = container.scrollHeight;
}

async function command(op, fields = {}) {
  if (!selected) throw new Error("invalid_state");
  await api(`/api/sessions/${selected}/actions`, "POST", {op, slot: $("slot").value, ...fields});
  notice("动作已提交。请以状态事件与最终协议结果确认完成。");
}

async function refresh() {
  if (!authenticated || polling) return;
  polling = true;
  try {
    for (const session of endpoints.values()) {
      if (session.exit_code !== null) continue;
      const result = await api(`/api/sessions/${session.id}?after=${session.after}`);
      if (!Array.isArray(result.events) || result.events.length > 4096) throw new Error("invalid_config");
      session.states = result.states;
      session.exit_code = result.exit_code;
      for (const event of result.events) {
        session.events.push(event); session.after = event.seq;
        if (event.type === "call" && ["incoming", "calling"].includes(event.state)) {
          session.directions[event.slot] = event.state;
        }
        if (event.code) notice(errors[event.code] || "测试出现错误，请查看日志。", true);
      }
    }
    render();
  } catch (error) { notice(errors[error.message] || "控制台暂时无法连接，请检查本地服务。", true); }
  finally { polling = false; }
}

$("auth-form").addEventListener("submit", guarded(async () => {
  token = $("token").value; $("token").value = "";
  const result = await api("/api/status");
  authenticated = true;
  for (const session of result.sessions) addSession(session.id);
  $("auth-panel").classList.add("hidden");
  $("connection").textContent = "● 控制台已连接"; $("connection").classList.add("connected");
  notice("控制台已连接。配置环境变量引用后即可创建 SIP 端点。"); render();
}));
$("profile-form").addEventListener("submit", guarded(async () => {
  const result = await api("/api/sessions", "POST", profile()); addSession(result.id);
  notice("端点正在启动，注册结果将在时间线中显示。");
}));
$("stop-endpoint").addEventListener("click", guarded(async () => {
  if (selected) await api(`/api/sessions/${selected}`, "DELETE");
  await refresh(); notice("端点已请求断开，清理结果见事件日志。");
}));
$("dial-form").addEventListener("submit", guarded(() => command("dial", {target_env: validEnv("target-env")})));
for (const [id, op] of [["answer", "answer"], ["hangup", "hangup"], ["hold", "hold"], ["resume", "resume"], ["record-start", "record_start"], ["record-stop", "record_stop"], ["attended-transfer", "attended_transfer"]]) {
  $(id).addEventListener("click", guarded(() => command(op)));
}
$("transfer").addEventListener("click", guarded(() => command("transfer", {target_env: validEnv("transfer-target")})));
$("join-route").addEventListener("click", guarded(() => command("dial", {target_env: validEnv("route-target")})));
$("play").addEventListener("click", guarded(() => command("play", {file: $("wav-file").value})));
$("slot").addEventListener("change", render);
$("log-filter").addEventListener("change", renderLogs);
$("clear-log").addEventListener("click", () => {
  const session = endpoints.get(selected); if (session) session.events = []; renderLogs();
});
$("download-report").addEventListener("click", guarded(async () => {
  if (!selected) throw new Error("invalid_state");
  const report = await api(`/api/sessions/${selected}/report`);
  const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], {type: "application/json"}));
  const link = document.createElement("a"); link.href = url; link.download = `sip-report-${selected}.json`;
  link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
}));
for (const [digit, letters] of [["1", ""], ["2", "ABC"], ["3", "DEF"], ["4", "GHI"], ["5", "JKL"], ["6", "MNO"], ["7", "PQRS"], ["8", "TUV"], ["9", "WXYZ"], ["*", ""], ["0", "+"], ["#", ""]]) {
  const button = document.createElement("button"); button.type = "button";
  button.dataset.control = ""; button.textContent = digit;
  const small = document.createElement("small"); small.textContent = letters; button.append(small);
  button.addEventListener("click", guarded(() => command("dtmf", {digits: digit, dtmf_mode: $("dtmf-mode").value})));
  $("keypad").append(button);
}
document.querySelectorAll(".nav").forEach((button) => {
  button.addEventListener("click", () => {
    document.querySelectorAll(".nav").forEach((item) => item.classList.toggle("active", item === button));
    const scenario = button.dataset.view === "scenario";
    $("phone-view").classList.toggle("hidden", scenario); $("scenario-view").classList.toggle("hidden", !scenario);
    $("page-name").textContent = scenario ? "自动化场景" : "电话工作台";
  });
});

function preset() {
  const kind = $("preset").value;
  const config = profile(); config.lab_mode = true; config.auto_answer = false;
  const steps = config.register ? [{op: "register"}] : [];
  steps.push({op: "dial", target_env: kind === "conference" ? "FS_SIP_CONFERENCE_TARGET" : "FS_SIP_TARGET"},
    {op: "wait_state", state: "established"}, {op: "wait_media"});
  if (kind === "hold" || kind === "attended") steps.push({op: "hold"});
  if (kind === "hold") steps.push({op: "wait", duration: 2.0}, {op: "resume"});
  if (kind === "transfer") steps.push({op: "transfer", target_env: "FS_SIP_TRANSFER_TARGET"});
  if (kind === "attended") {
    config.max_calls = 2;
    steps.push({op: "dial", slot: "consult", target_env: "FS_SIP_TRANSFER_TARGET"},
      {op: "wait_state", slot: "consult", state: "established"}, {op: "attended_transfer"});
  }
  if (kind === "conference") steps.push({op: "assert", metric: "rx_packets", minimum: 20.0});
  steps.push({op: "wait", duration: 3.0});
  if (!["transfer", "attended"].includes(kind)) steps.push({op: "hangup"});
  $("scenario-json").value = JSON.stringify({schema_version: 1, profile: config, timeout: 120.0, steps}, null, 2);
}
$("load-preset").addEventListener("click", preset);
$("check-scenario").addEventListener("click", guarded(async () => {
  await api("/api/scenarios/check", "POST", JSON.parse($("scenario-json").value));
  notice("场景结构检查通过。此操作不会连接 SIP 服务器。");
}));
$("run-scenario").addEventListener("click", guarded(async () => {
  const result = await api("/api/scenarios/run", "POST", JSON.parse($("scenario-json").value));
  addSession(result.id); notice("场景已启动，请查看步骤与断言事件。");
}));
window.addEventListener("pagehide", () => { token = ""; });
setInterval(refresh, 700);
preset(); render();
