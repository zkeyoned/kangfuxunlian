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

/* ---------- 概览仪表盘 ---------- */
const dash = { days: 30, series: "活跃人数", data: null, timer: null };
const ROLE_CN = { patient: "患者", therapist: "康复师" };

function ago(text) {
  if (!text) return "";
  const t = new Date(text.replace(" ", "T")), s = (Date.now() - t.getTime()) / 1000;
  if (s < 60) return "刚刚";
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`;
  if (s < 86400 * 30) return `${Math.floor(s / 86400)} 天前`;
  return text.slice(0, 10);
}

function spark(values) {
  const w = 120, h = 32, max = Math.max(1, ...values), n = values.length;
  const pts = values.map((v, i) => `${(i / Math.max(1, n - 1) * w).toFixed(1)},${(h - 3 - v / max * (h - 6)).toFixed(1)}`).join(" ");
  return `<svg class="dash-spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true"><polyline points="${pts}" fill="none" stroke="currentColor" stroke-width="1.6" vector-effect="non-scaling-stroke" stroke-linejoin="round"/></svg>`;
}

function delta(now, prev) {
  const d = now - prev;
  if (!now && !prev) return `<span class="dash-delta flat">近两周都没有</span>`;
  const cls = d > 0 ? "up" : d < 0 ? "down" : "flat";
  const arrow = d > 0 ? "↑" : d < 0 ? "↓" : "→";
  return `<span class="dash-delta ${cls}">${arrow} ${Math.abs(d)}</span><span class="dash-delta-note">本周 ${now} · 上周 ${prev}</span>`;
}

function renderKpis(kpis) {
  const notes = ["本周新注册", "本周新注册", "比上周", "比上周"];
  $("#dash-kpis").innerHTML = kpis.map((k, i) => `<div class="dash-kpi">
    <div class="dash-kpi-top"><span>${escapeHtml(k.label)}</span>${spark(k.spark)}</div>
    <strong>${escapeHtml(k.value)}<small>${escapeHtml(k.unit || "")}</small></strong>
    <div class="dash-kpi-foot"><em>${notes[i]}</em>${delta(k.week, k.prev_week)}</div></div>`).join("");
}

function renderChart() {
  const d = dash.data; if (!d) return;
  const names = ["活跃人数", "注册", "训练次数", "短信"];
  $("#dash-series").innerHTML = names.map((n) => `<button type="button" data-series="${n}" class="${n === dash.series ? "on" : ""}">${n}</button>`).join("");
  const days = d.days, n = days.length;
  const stacks = dash.series === "短信" ? [d.series["短信成功"], d.series["短信失败"]] : [d.series[dash.series]];
  const totals = days.map((_, i) => stacks.reduce((s, arr) => s + (arr[i] || 0), 0));
  const max = Math.max(1, ...totals), nice = max <= 4 ? 4 : Math.ceil(max / 4) * 4;
  const W = 720, H = 220, L = 30, B = 24, T = 10, pw = W - L - 6, ph = H - B - T, bw = pw / n;
  let g = "";
  for (let k = 0; k <= 4; k++) {
    const y = T + ph - ph * k / 4;
    g += `<line x1="${L}" x2="${W - 6}" y1="${y}" y2="${y}" class="grid"/><text x="${L - 6}" y="${y + 4}" text-anchor="end" class="ax">${Math.round(nice * k / 4)}</text>`;
  }
  const cls = dash.series === "短信" ? ["bar", "bar bad"] : ["bar"];
  days.forEach((day, i) => {
    let base = T + ph;
    stacks.forEach((arr, si) => {
      const v = arr[i] || 0; if (!v) return;
      const h = ph * v / nice; base -= h;
      g += `<rect x="${(L + i * bw + bw * 0.18).toFixed(1)}" y="${base.toFixed(1)}" width="${(bw * 0.64).toFixed(1)}" height="${h.toFixed(1)}" rx="2" class="${cls[si]}"><title>${day}：${dash.series === "短信" ? (si ? "失败 " : "成功 ") : ""}${v}</title></rect>`;
    });
    const step = n <= 7 ? 1 : n <= 31 ? 5 : 15;
    if (i % step === 0 || i === n - 1) g += `<text x="${(L + i * bw + bw / 2).toFixed(1)}" y="${H - 6}" text-anchor="middle" class="ax">${day.slice(5).replace("-", "/")}</text>`;
  });
  const sum = totals.reduce((a, b) => a + b, 0);
  const legend = dash.series === "短信"
    ? `<span><i class="lg ok"></i>成功</span><span><i class="lg bad"></i>失败</span><span>本月短信约 ¥${d.sms_cost_month}</span>`
    : `<span>${n} 天合计 ${sum}</span>`;
  $("#dash-chart").innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${dash.series}趋势">${g}</svg><div class="dash-legend">${legend}</div>`;
}

function renderFunnel(steps) {
  const top = Math.max(1, steps[0].n);
  $("#dash-funnel").innerHTML = steps.map((s, i) => {
    const pct = Math.round(s.n / top * 100), prev = i ? steps[i - 1].n : null;
    const conv = prev ? `${Math.round(s.n / Math.max(1, prev) * 100)}% 留下 · 流失 ${Math.max(0, prev - s.n)}` : "起点";
    return `<div class="dash-fn"><div class="dash-fn-l"><b>${escapeHtml(s.label)}</b><span>${conv}</span></div>
      <div class="dash-fn-bar"><i style="width:${Math.max(pct, s.n ? 3 : 0)}%"></i></div><strong>${s.n}</strong></div>`;
  }).join("");
}

function renderLists(d) {
  $("#dash-attention").innerHTML = d.attention.length
    ? d.attention.map((a) => `<li class="att ${a.level}" ${a.tab ? `data-goto="${a.tab}"` : ""}><i></i><span>${escapeHtml(a.text)}</span>${a.tab ? "<em>去看 ›</em>" : ""}</li>`).join("")
    : `<li class="att ok"><i></i><span>一切正常：短信、登录、识别服务都没有异常</span></li>`;
  $("#dash-signups").innerHTML = d.signups.length ? d.signups.map((u) => `<li><div><b>${escapeHtml(u.name)}</b><span class="admin-pill">${ROLE_CN[u.role] || u.role}</span>
      ${u.role === "patient" ? `<span class="admin-pill ${u.linked ? "on" : ""}">${u.linked ? "已关联" : "未关联"}</span><span class="admin-pill ${u.trained ? "on" : ""}">${u.trained ? "练过" : "还没练"}</span>` : ""}</div>
      <small>${escapeHtml(u.account)} · ${ago(u.time)}</small></li>`).join("") : `<li><small>还没有人注册</small></li>`;
  $("#dash-feed").innerHTML = d.feed.length ? d.feed.map((f) => `<li><time>${ago(f.time)}</time><b>${escapeHtml(f.name)}</b><span class="admin-pill">${ROLE_CN[f.role] || f.role}</span><span>${escapeHtml(f.text)}</span></li>`).join("") : `<li><small>暂无动态</small></li>`;
}

async function loadOverview() {
  try {
    const d = await api(`/admin/dashboard?days=${dash.days}`);
    dash.data = d;
    $("#dash-time").textContent = `数据截至 ${d.time.slice(5, 16)} · 每分钟自动刷新 · 只统计数量，不含消息内容和密码`;
    renderKpis(d.kpis); renderChart(); renderFunnel(d.funnel); renderLists(d);
    $("#overview-status").textContent = "";
  } catch (error) { $("#overview-status").textContent = error.message; }
  clearTimeout(dash.timer);
  dash.timer = setTimeout(() => { if ($("#panel-overview").classList.contains("active") && adminToken) loadOverview(); }, 60000);
}

$("#dash-range").addEventListener("click", (e) => {
  const b = e.target.closest("[data-days]"); if (!b) return;
  dash.days = Number(b.dataset.days);
  $$("#dash-range button").forEach((x) => x.classList.toggle("on", x === b));
  loadOverview();
});
$("#dash-series").addEventListener("click", (e) => {
  const b = e.target.closest("[data-series]"); if (!b) return;
  dash.series = b.dataset.series; renderChart();
});
$("#dash-attention").addEventListener("click", (e) => {
  const li = e.target.closest("[data-goto]"); if (!li) return;
  const tab = document.querySelector(`.admin-tab[data-tab="${li.dataset.goto}"]`); if (tab) tab.click();
});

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
