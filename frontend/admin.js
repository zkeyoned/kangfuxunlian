/* 康师复 · 开发者后台（仅 role=admin）
   独立于 app.js，不读取消息正文、录像、密码哈希或验证码。 */
const API_BASE = ["localhost", "127.0.0.1", "[::1]", ""].includes(location.hostname)
  ? "http://127.0.0.1:8801/api/v1" : "/api/v1";
const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];
let adminToken = sessionStorage.getItem("kangshifu_admin_token") || "";
let adminUser = null;
const userState = {
  patient: { q: "", page: 1, pages: 1, total: 0 },
  therapist: { q: "", page: 1, pages: 1, total: 0 }
};

function escapeHtml(value) {
  return String(value == null ? "" : value).replace(/[&<>"']/g, (char) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;" }[char]
  ));
}

function toast(message) {
  const node = $("#admin-toast");
  node.textContent = message;
  node.classList.add("show");
  setTimeout(() => node.classList.remove("show"), 2600);
}

function clearSession(message) {
  adminToken = "";
  adminUser = null;
  sessionStorage.removeItem("kangshifu_admin_token");
  $("#admin-shell").classList.add("hidden");
  $("#admin-login").classList.remove("hidden");
  $("#admin-login-error").textContent = message || "";
}

async function api(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (options.auth !== false && adminToken) headers.Authorization = `Bearer ${adminToken}`;
  const response = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
    body: options.body && typeof options.body !== "string" ? JSON.stringify(options.body) : options.body
  });
  const payload = await response.json().catch(() => ({}));
  if (response.status === 401) {
    clearSession("登录已过期，请重新登录");
    throw new Error("登录已过期");
  }
  if (!response.ok) throw new Error(payload.error || payload.detail || `请求失败（${response.status}）`);
  return payload;
}

function card(label, value, small) {
  return `<div class="admin-card"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong>${small ? `<small>${escapeHtml(small)}</small>` : ""}</div>`;
}

function fmt(value) { return value == null || value === "" ? "—" : escapeHtml(value); }

function uptimeText(seconds) {
  const s = Number(seconds) || 0;
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h ? `${h} 小时 ${m} 分钟` : `${m} 分钟`;
}

/* ---------- 登录 ---------- */
async function doLogin(username, password) {
  const result = await api("/auth/login", { method: "POST", auth: false, body: { username, password } });
  if (result.user.role !== "admin") {
    await fetch(`${API_BASE}/auth/logout`, {
      method: "POST", headers: { Authorization: `Bearer ${result.token}` }
    }).catch(() => {});
    throw new Error("仅限开发者");
  }
  adminToken = result.token;
  adminUser = result.user;
  sessionStorage.setItem("kangshifu_admin_token", adminToken);
  $("#admin-login").classList.add("hidden");
  $("#admin-shell").classList.remove("hidden");
  $("#admin-who").textContent = `${adminUser.display_name} · ${adminUser.username} · 开发者`;
  $("#admin-login-error").textContent = "";
  await loadOverview();
}

$("#admin-login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.currentTarget.querySelector("button");
  const account = $("#admin-account").value.trim();
  const password = $("#admin-password").value;
  if (!account || !password) { $("#admin-login-error").textContent = "请输入账号和密码"; return; }
  button.disabled = true; button.textContent = "登录中…";
  try {
    await doLogin(account, password);
  } catch (error) {
    $("#admin-login-error").textContent = error.message === "仅限开发者" ? "仅限开发者" : error.message;
  } finally {
    button.disabled = false; button.textContent = "登录";
  }
});

$("#admin-logout").addEventListener("click", async () => {
  try { await api("/auth/logout", { method: "POST" }); } catch (error) { /* 令牌可能已失效 */ }
  clearSession("");
  $("#admin-password").value = "";
});

/* ---------- 分区切换 ---------- */
$$(".admin-tab").forEach((button) => button.addEventListener("click", () => {
  $$(".admin-tab").forEach((item) => item.classList.toggle("active", item === button));
  $$(".admin-panel").forEach((panel) => panel.classList.toggle("active", panel.id === `panel-${button.dataset.tab}`));
  const tab = button.dataset.tab;
  if (tab === "overview") loadOverview();
  if (tab === "patients") loadUsers("patient");
  if (tab === "therapists") loadUsers("therapist");
  if (tab === "sms") loadSms();
  if (tab === "security") loadSecurity();
  if (tab === "service") loadService();
  if (tab === "audit") loadAudit();
}));

/* ---------- 概览 ---------- */
async function loadOverview() {
  try {
    const data = await api("/admin/overview");
    $("#overview-cards").innerHTML = [
      card("患者数", data.patients), card("康复师数", data.therapists),
      card("停用账号", data.disabled), card("已关联患者-康复师", data.linked_pairs, "对"),
      card("消息条数", data.messages, "只给数量，不展示内容")
    ].join("");
    $("#overview-activity").innerHTML = `<div class="admin-table-wrap"><table class="admin-table"><thead><tr><th>指标</th><th>今天</th><th>最近 7 天</th></tr></thead><tbody>
      <tr><td data-label="指标">新注册</td><td data-label="今天">${data.today.registrations}</td><td data-label="最近 7 天">${data.week.registrations}</td></tr>
      <tr><td data-label="指标">登录过的人数</td><td data-label="今天">${data.today.logins}</td><td data-label="最近 7 天">${data.week.logins}</td></tr>
      <tr><td data-label="指标">训练次数</td><td data-label="今天">${data.today.sessions}</td><td data-label="最近 7 天">${data.week.sessions}</td></tr>
      <tr><td data-label="指标">生成的报告数</td><td data-label="今天">${data.today.reports}</td><td data-label="最近 7 天">${data.week.reports}</td></tr>
    </tbody></table></div>`;
    $("#overview-status").textContent = "";
  } catch (error) { $("#overview-status").textContent = error.message; }
}

/* ---------- 用户列表 ---------- */
async function loadUsers(role) {
  const state = userState[role];
  const status = $(`#${role}-status`);
  status.textContent = "";
  try {
    const data = await api(`/admin/users?role=${role}&q=${encodeURIComponent(state.q)}&page=${state.page}`);
    state.pages = data.pages; state.total = data.total;
    const head = `<thead><tr><th>姓名</th><th>账号</th><th>角色</th><th>注册时间</th><th>最后登录</th><th>${role === "patient" ? "关联康复师" : "名下患者数"}</th><th>训练次数</th><th>状态</th><th>操作</th></tr></thead>`;
    const body = data.items.map((row) => `<tr>
      <td data-label="姓名">${escapeHtml(row.display_name)}</td>
      <td data-label="账号"><span data-phone-cell="${row.id}">${escapeHtml(row.account)}</span>${row.is_phone ? ` <button class="link-button" type="button" data-reveal-phone="${row.id}">查看全号</button>` : ""}</td>
      <td data-label="角色">${row.role === "patient" ? "患者" : "康复师"}</td>
      <td data-label="注册时间">${fmt(row.created_at)}</td>
      <td data-label="最后登录">${fmt(row.last_login_at)}</td>
      <td data-label="${role === "patient" ? "关联康复师" : "名下患者数"}">${role === "patient" ? fmt(row.therapist_name) : row.patient_count}</td>
      <td data-label="训练次数">${row.training_count}</td>
      <td data-label="状态"><span class="admin-pill ${row.is_active ? "on" : "off"}">${row.is_active ? "正常" : "已停用"}</span></td>
      <td data-label="操作"><button class="secondary-button" type="button" data-toggle-user="${row.id}" data-active="${row.is_active}" data-name="${escapeHtml(row.display_name)}">${row.is_active ? "停用" : "启用"}</button></td>
    </tr>`).join("");
    $(`#${role}-table`).innerHTML = data.items.length ? head + `<tbody>${body}</tbody>` : `<tbody><tr><td>没有符合条件的账号。</td></tr></tbody>`;
    $(`#${role}-pager`).innerHTML = `<button class="secondary-button" type="button" data-page="${role}:${Math.max(1, state.page - 1)}" ${state.page <= 1 ? "disabled" : ""}>上一页</button><span>第 ${state.page} / ${data.pages} 页 · 共 ${data.total} 个</span><button class="secondary-button" type="button" data-page="${role}:${Math.min(data.pages, state.page + 1)}" ${state.page >= data.pages ? "disabled" : ""}>下一页</button>`;
  } catch (error) { status.textContent = error.message; }
}

$$("[data-user-search]").forEach((form) => form.addEventListener("submit", (event) => {
  event.preventDefault();
  const role = form.dataset.userSearch;
  userState[role].q = new FormData(form).get("q") || "";
  userState[role].page = 1;
  loadUsers(role);
}));

document.addEventListener("click", async (event) => {
  const pager = event.target.closest("[data-page]");
  if (pager) {
    const [role, page] = pager.dataset.page.split(":");
    userState[role].page = Number(page);
    loadUsers(role);
    return;
  }
  const reveal = event.target.closest("[data-reveal-phone]");
  if (reveal) {
    try {
      const data = await api(`/admin/users/${reveal.dataset.revealPhone}/phone`);
      const cell = document.querySelector(`[data-phone-cell="${reveal.dataset.revealPhone}"]`);
      if (cell) cell.textContent = data.phone;
      reveal.remove();
      toast("已显示完整号码，并记录一条审计");
    } catch (error) { toast(error.message); }
    return;
  }
  const toggle = event.target.closest("[data-toggle-user]");
  if (toggle) {
    const active = toggle.dataset.active === "1";
    const action = active ? "停用" : "启用";
    if (!window.confirm(`确定${action}「${toggle.dataset.name}」吗？${active ? "停用后该账号现有令牌立即失效。" : ""}`)) return;
    toggle.disabled = true;
    try {
      await api(`/admin/users/${toggle.dataset.toggleUser}/status`, { method: "POST", body: { active: !active } });
      toast(`已${action}`);
      loadUsers(toggle.closest(".admin-panel").id.includes("patient") ? "patient" : "therapist");
    } catch (error) { toast(error.message); }
    finally { toggle.disabled = false; }
  }
});

/* ---------- 短信监测 ---------- */
async function loadSms() {
  try {
    const data = await api("/admin/sms");
    $("#sms-cards").innerHTML = [
      card("今天发送", data.today.total, "条"),
      card("成功 / 失败", `${data.today.success} / ${data.today.failed}`, data.today.unknown ? `另有 ${data.today.unknown} 条旧记录未记结果` : "发送结果来自 verify_codes"),
      card("今天估算", `¥${data.today.cost_estimate.toFixed(2)}`, `按 ${data.unit_price} 元/条`),
      card("本月估算", `¥${data.month.cost_estimate.toFixed(2)}`, `本月共 ${data.month.total} 条`)
    ].join("");
    const rows = data.recent.map((row) => `<tr>
      <td data-label="时间">${fmt(row.created_at)}</td>
      <td data-label="手机号">${escapeHtml(row.account)}</td>
      <td data-label="用途">${row.purpose === "register" ? "注册" : "找回密码"}</td>
      <td data-label="结果">${row.send_status === "success" ? "成功" : row.send_status === "failed" ? "失败" : "未记录"}</td>
    </tr>`).join("");
    $("#sms-table").innerHTML = `<thead><tr><th>时间</th><th>手机号</th><th>用途</th><th>发送结果</th></tr></thead><tbody>${rows || "<tr><td>暂无发送记录。</td></tr>"}</tbody>`;
    $("#sms-status").textContent = "";
  } catch (error) { $("#sms-status").textContent = error.message; }
}

/* ---------- 登录安全 ---------- */
async function loadSecurity() {
  try {
    const data = await api("/admin/security");
    $("#security-cards").innerHTML = [
      card("当前锁定", data.locked.length, "账号或 IP"),
      card("最近 24 小时登录失败", data.failed_24h, "来自审计日志")
    ].join("");
    const lockList = data.locked.length ? data.locked.map((item) => `<li>${item.type === "ip" ? "IP" : "账号"}：${escapeHtml(item.target)}<span class="admin-tag">剩余 ${item.remaining_seconds} 秒</span></li>`).join("") : "<li>当前没有被锁定的账号或 IP。</li>";
    const failList = data.failures_window.length ? data.failures_window.map((item) => `<li>${item.type === "ip" ? "IP" : "账号"}：${escapeHtml(item.target)}<span class="admin-tag">${item.count} 次</span></li>`).join("") : "<li>内存窗口内没有失败记录。</li>";
    $("#security-lists").innerHTML = `<div class="admin-kv"><div><span>被锁定的账号 / IP</span><ul class="admin-list">${lockList}</ul></div><div><span>近期失败次数（窗口 ${Math.round(data.window_seconds / 60)} 分钟）</span><ul class="admin-list">${failList}</ul></div></div>`;
    $("#security-status").textContent = "";
  } catch (error) { $("#security-status").textContent = error.message; }
}

/* ---------- 服务状态 ---------- */
async function loadService() {
  try {
    const data = await api("/admin/service");
    $("#service-grid").innerHTML = [
      `<div><span>后端 healthz</span><b>${data.healthz.ok ? "正常" : "异常"} · v${escapeHtml(data.healthz.version)}</b></div>`,
      `<div><span>识别服务 127.0.0.1:8803</span><b>${data.vision.reachable ? escapeHtml(data.vision.status) : "未连接"}</b><span>会话 ${data.vision.sessions == null ? "—" : data.vision.sessions} / 上限 ${data.vision.max_sessions == null ? "—" : data.vision.max_sessions}</span></div>`,
      `<div><span>数据库文件大小</span><b>${escapeHtml(data.database.size_text)}</b></div>`,
      `<div><span>服务启动时间</span><b>${escapeHtml(data.started_at)}</b><span>已运行 ${uptimeText(data.uptime_seconds)}</span></div>`
    ].join("");
    $("#service-status").textContent = "";
  } catch (error) { $("#service-status").textContent = error.message; }
}

/* ---------- 审计日志 ---------- */
async function loadAudit(action = $("#audit-action").value) {
  try {
    const data = await api(`/admin/audit?limit=100${action ? `&action=${encodeURIComponent(action)}` : ""}`);
    const options = ['<option value="">全部操作</option>'].concat(data.actions.map((item) => `<option value="${escapeHtml(item)}" ${item === action ? "selected" : ""}>${escapeHtml(item)}</option>`)).join("");
    $("#audit-action").innerHTML = options;
    const rows = data.logs.map((row) => `<tr>
      <td data-label="时间">${fmt(row.created_at)}</td>
      <td data-label="操作">${escapeHtml(row.action)}</td>
      <td data-label="对象">${fmt(row.target)}</td>
      <td data-label="操作人">${fmt(row.display_name)}</td>
      <td data-label="IP">${fmt(row.ip)}</td>
    </tr>`).join("");
    $("#audit-table").innerHTML = `<thead><tr><th>时间</th><th>操作</th><th>对象</th><th>操作人</th><th>IP</th></tr></thead><tbody>${rows || "<tr><td>暂无日志。</td></tr>"}</tbody>`;
    $("#audit-status").textContent = "";
  } catch (error) { $("#audit-status").textContent = error.message; }
}

$("#audit-filter").addEventListener("submit", (event) => {
  event.preventDefault();
  loadAudit($("#audit-action").value);
});

/* ---------- 启动 ---------- */
(async function bootstrap() {
  if (!adminToken) return;
  try {
    const me = await api("/auth/me");
    if (me.role !== "admin") { clearSession("仅限开发者"); return; }
    adminUser = me;
    $("#admin-login").classList.add("hidden");
    $("#admin-shell").classList.remove("hidden");
    $("#admin-who").textContent = `${me.display_name} · ${me.username} · 开发者`;
    await loadOverview();
  } catch (error) { clearSession(""); }
})();
