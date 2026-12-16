"use strict";

const STATUS_LABEL = { ok: "תקין", warn: "קרוב לחריגה", over: "חריגה", none: "ללא תקציב" };
const ROLE_LABEL = { admin: "מנהל/ת מערכת", manager: "מנהל/ת מחלקה" };
const PROJ_STATUS = { active: "פעיל", closed: "הסתיים" };
const state = { depts: [], settings: { currency: "₪" }, charts: {}, user: null, openProject: null };
const isAdmin = () => state.user?.role === "admin";

// ------------------------------------------------------------------ utils
const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const nf = new Intl.NumberFormat("he-IL", { maximumFractionDigits: 0 });
const money = (v) => `${state.settings.currency}${nf.format(v || 0)}`;
const hf = new Intl.NumberFormat("he-IL", { maximumFractionDigits: 1 }); // hours
const fmtWhen = (s) => String(s || "").replace(/^(\d+)-(\d+)-(\d+) (\d+:\d+).*/, "$3/$2/$1 $4");
const pctTxt = (p) => (p === null || p === undefined ? "—" : `${p.toFixed(1)}%`);
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const signed = (v) => v === null || v === undefined ? '<span class="muted">—</span>'
  : `<span style="color:${v < 0 ? "var(--over)" : "var(--ok)"}">${money(v)}</span>`;
const signedPct = (v) => v === null || v === undefined ? '<span class="muted">—</span>'
  : `<span style="color:${v < 0 ? "var(--over)" : "var(--ok)"}">${pctTxt(v)}</span>`;

async function api(path, opts = {}) {
  const init = { ...opts };
  if (opts.json !== undefined) {
    init.method = init.method || "POST";
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(opts.json);
  }
  const res = await fetch(path, init);
  const body = res.headers.get("content-type")?.includes("json") ? await res.json() : await res.text();
  if (!res.ok) {
    if (res.status === 401 && !path.startsWith("/api/auth/")) showAuth("login");
    let msg = body?.detail ?? body;
    if (Array.isArray(msg)) msg = msg.map((d) => `${d.loc?.slice(-1)[0]}: ${d.msg}`).join(", ");
    throw new Error(msg || `שגיאה ${res.status}`);
  }
  return body;
}

function toast(msg, isError = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = `toast show${isError ? " error" : ""}`;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.className = "toast"), 3500);
}

const guard = (fn) => async (...a) => {
  try { await fn(...a); } catch (e) { toast(e.message, true); }
};

const badge = (s) => `<span class="badge ${s}">${STATUS_LABEL[s]}</span>`;
const bar = (p, s) => `<div class="bar"><span class="${s}" style="width:${Math.min(p ?? 100, 100)}%"></span></div>`;
// Department measures: hours departments in hours, purchasing in money. Saving > 0, overrun < 0.
const unitFmt = (m, v) => (m.unit === "hours" ? `${hf.format(v)} ש'` : money(v));
const savingTxt = (m) => {
  if (!m.budget && !m.actual) return '<span class="muted">—</span>';
  const v = m.saving, txt = v === 0 ? "בדיוק בתקציב" : `${v > 0 ? "חיסכון" : "חריגה"} ${unitFmt(m, Math.abs(v))}`;
  return `<span style="color:${v < 0 ? "var(--over)" : v > 0 ? "var(--ok)" : "inherit"}">${txt}</span>`;
};
function measuresTable(ms, withProjects) {
  const row = (m, part) => `<tr class="${part ? "kit" : ""}"><td>${part ? "&nbsp;&nbsp;&nbsp;" : "<b>"}${esc(m.department)}${part ? "" : "</b>"}</td>
    <td>${part ? "" : m.unit === "hours" ? "שעות" : "תקציב רכש מול רכש בפועל"}</td>
    ${withProjects ? `<td class="num">${part ? "" : m.projects}</td>` : ""}
    <td class="num">${unitFmt(m, m.budget)}</td><td class="num">${unitFmt(m, m.actual)}</td>
    <td>${m.status === "none" ? "" : `${bar(m.pct, m.status)} <small>${pctTxt(m.pct)}</small>`}</td>
    <td class="num">${unitFmt(m, m.forecast)}</td><td class="num">${savingTxt(m)}</td>
    <td class="num">${m.budget ? signedPct(m.saving_pct) : '<span class="muted">—</span>'}</td></tr>`;
  return `<thead><tr><th>מחלקה</th><th>נמדדת לפי</th>${withProjects ? '<th class="num">פרויקטים</th>' : ""}
      <th class="num">מתוכנן</th><th class="num">בפועל</th><th>ניצול</th><th class="num">תחזית לסיום</th>
      <th class="num">חיסכון / חריגה</th><th class="num">%</th></tr></thead>
    <tbody>${ms.map((m) => row(m) + (m.parts || []).map((p) => row(p, true)).join("")).join("")}</tbody>`;
}
const MEASURES_HELP = "הנדסה, ייצור הרכבות וייצור כבילה נמדדות בשעות: שעות מתוכננות מול שעות בפועל ממקאנו. " +
  "הרכש נמדד בכסף: תקציב רכש הנדסה, מכאניקה וחשמל מול מה שנקנה בפועל (מכאניקה וחשמל מקובצי BOM, הנדסה מוקלד ידנית). " +
  "תחזית לסיום = המתוכנן, או הבפועל אם כבר עבר אותו. בפרויקט שהסתיים התחזית היא הבפועל, ולכן שם רואים חיסכון אמיתי. " +
  "שעות של עובדים שלא שויכו למחלקה לא נספרות.";

const projBadge = (s) => `<span class="badge ${s === "closed" ? "off" : "role"}">${PROJ_STATUS[s]}</span>`;

function fillLookups() {
  for (const el of $$(".dept-select")) {
    const v = el.value;
    el.innerHTML = state.depts.map((d) => `<option value="${d.id}">${esc(d.name)}</option>`).join("");
    if (v) el.value = v;
  }
}

async function loadLookups() {
  [state.depts, state.settings] = await Promise.all([api("/api/departments"), api("/api/settings")]);
  fillLookups();
}

function chart(id, config) {
  state.charts[id]?.destroy();
  state.charts[id] = new Chart($(`#${id}`), config);
}

function chartDefaults() {
  Chart.defaults.color = css("--muted");
  Chart.defaults.borderColor = css("--border");
  Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
}

// ------------------------------------------------------------------ auth
function showAuth(mode) {
  state.user = null;
  document.body.classList.add("signed-out");
  $("#login-form").classList.toggle("hidden", mode !== "login");
  $("#setup-form").classList.toggle("hidden", mode !== "setup");
  $$(".auth-error").forEach((e) => (e.textContent = ""));
  $(`#${mode}-form input`)?.focus();
}

function applyRoles() {
  const role = state.user.role;
  $$("[data-roles]").forEach((el) => el.classList.toggle("role-hidden", !el.dataset.roles.split(" ").includes(role)));
  $("#me-name").textContent = state.user.full_name || state.user.username;
  $("#me-role").textContent = ROLE_LABEL[role] ?? role;
}

async function enterApp(user) {
  state.user = user;
  document.body.classList.remove("signed-out");
  applyRoles();
  await loadLookups();
  state.openProject = null;
  show(isAdmin() ? "projects" : "hours"); // admins start at the projects list
}

async function startup() {
  const s = await api("/api/auth/status");
  if (s.needs_setup) return showAuth("setup");
  if (!s.user) return showAuth("login");
  await enterApp(s.user);
}

// ------------------------------------------------------------------ navigation
const loaders = {};
let current = null;
function show(view) {
  current = view;
  $$("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${view}`));
  guard(loaders[view] || (async () => {}))();
}

function openProject(id) {
  state.openProject = id;
  show("projects");
}

// ------------------------------------------------------------------ dashboard: all projects together
loaders.dashboard = async () => {
  const d = await api("/api/overview");
  state.settings = { ...state.settings, ...d.settings };
  const t = d.totals, oh = d.settings.overhead_pct;

  $("#grand").innerHTML = `
    <div class="grand-title">סה"כ כל הפרויקטים · ${t.projects} פרויקטים (${t.active} פעילים)</div>
    <div class="grand-row">
      <div><span>הכנסות</span><b>${money(t.revenue)}</b></div>
      <div><span>תקציב עלויות + ${oh}% תקורות</span><b>${money(t.plan_total)}</b></div>
      <div><span>תחזית עלות לסיום (כולל תקורות)</span><b>${money(t.forecast_total)}</b></div>
      <div><span>רווח צפוי</span><b class="${t.forecast_profit < 0 ? "neg" : ""}">${money(t.forecast_profit)} · ${pctTxt(t.forecast_margin)}</b></div>
    </div>
    <div class="grand-sub">עלות בפועל עד היום: ${money(t.cost)} מתוך תקציב ${money(t.budget)} (${pctTxt(t.cost_pct)})</div>
    <div class="bar grand-bar">${t.cost_pct === null ? "" : `<span class="${t.cost_status}" style="width:${Math.min(t.cost_pct, 100)}%"></span>`}</div>`;

  const notes = [];
  if (t.without_revenue.length) notes.push(`בפרויקטים האלה עדיין לא הוזנה הכנסה, ולכן הם לא נכללים ברווח: ${t.without_revenue.map(esc).join(", ")}.`);
  $("#dash-notice").innerHTML = notes.map((n) => `<p>${n}</p>`).join("");
  $("#dash-notice").classList.toggle("hidden", !notes.length);

  const overCount = d.alerts.filter((a) => a.status === "over").length;
  const cards = [
    ["רווח מתוכנן (לפי תקציב)", money(t.plan_profit), pctTxt(t.plan_margin), t.plan_profit < 0 ? "over" : ""],
    ["רווח צפוי (לפי תחזית)", money(t.forecast_profit), pctTxt(t.forecast_margin), t.forecast_profit < t.plan_profit ? "warn" : "ok"],
    [`תקורות ${oh}%`, money(t.forecast_overhead), "על תחזית העלות לסיום", ""],
    ["שעות עבודה", hf.format(t.hours), `מתוך ${hf.format(t.hours_budget)} מתוכננות`, ""],
    ["התראות", d.alerts.length, `${overCount} בחריגה`, overCount ? "over" : "ok"],
  ];
  $("#kpis").innerHTML = cards.map(([l, v, s, c]) =>
    `<div class="kpi ${c || ""}"><div class="label">${l}</div><div class="value">${v}</div><div class="sub">${s}</div></div>`).join("");

  // Charts
  chartDefaults();
  const depts = d.by_department.filter((x) => x.saving_pct !== null);
  chart("ch-dept", {
    type: "bar",
    data: {
      labels: depts.map((x) => `${x.department} (${x.unit === "hours" ? "שעות" : "כסף"})`),
      datasets: [{ label: "% חיסכון / חריגה", data: depts.map((x) => x.saving_pct), borderRadius: 4,
        backgroundColor: depts.map((x) => (x.saving_pct < 0 ? css("--over") : css("--ok"))) }],
    },
    options: { indexAxis: "y", maintainAspectRatio: false, scales: { x: { reverse: true, ticks: { callback: (v) => `${v}%` } }, y: { position: "right" } },
      plugins: { legend: { display: false }, tooltip: { callbacks: { label: (c) => `${pctTxt(c.parsed.x)}` } } } },
  });
  const projs = d.projects.filter((p) => p.budget || p.forecast);
  chart("ch-proj", {
    type: "bar",
    data: {
      labels: projs.map((p) => p.name),
      datasets: [
        { label: "תקציב עלויות", data: projs.map((p) => p.budget), backgroundColor: css("--primary-soft"), borderColor: css("--primary"), borderWidth: 1, borderRadius: 4 },
        { label: "תחזית לסיום", data: projs.map((p) => p.forecast), borderRadius: 4,
          backgroundColor: projs.map((p) => (p.forecast > p.budget ? css("--over") : css("--primary"))) },
      ],
    },
    options: { maintainAspectRatio: false, scales: { y: { ticks: { callback: (v) => nf.format(v) } }, x: { reverse: true } },
      plugins: { tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${money(c.parsed.y)}` } } } },
  });

  // Department profitability table
  $("#dept-profit").innerHTML = measuresTable(d.by_department, true);
  $("#dept-profit-help").textContent = MEASURES_HELP;

  // Projects table
  $("#dash-projects").innerHTML = `<thead><tr><th>פרויקט</th><th>סטטוס</th><th class="num">הכנסה</th><th class="num">תקציב + תקורות</th>
      <th class="num">עלות בפועל</th><th>ניצול תקציב</th><th class="num">תחזית + תקורות</th><th class="num">רווח צפוי</th><th class="num">%</th></tr></thead>
    <tbody>${d.projects.map((p) => `<tr class="clickable" data-open="${p.id}"><td>${esc(p.name)}</td><td>${projBadge(p.status)}</td>
      <td class="num">${p.has_revenue ? money(p.revenue) : '<span class="muted">לא הוזנה</span>'}</td>
      <td class="num">${money(p.plan_total)}</td><td class="num">${money(p.cost)}</td>
      <td>${p.cost_status === "none" ? badge("none") : `${bar(p.cost_pct, p.cost_status)} <small>${pctTxt(p.cost_pct)}</small>`}</td>
      <td class="num">${money(p.forecast_total)}</td>
      <td class="num">${p.has_revenue ? signed(p.forecast_profit) : '<span class="muted">—</span>'}</td>
      <td class="num">${p.has_revenue ? signedPct(p.forecast_margin) : '<span class="muted">—</span>'}</td></tr>`).join("")
      || '<tr><td colspan="9" class="muted">אין פרויקטים עדיין. מוסיפים במסך "פרויקטים ורוה"ס" או בקליטת BOM.</td></tr>'}</tbody>`;

  // Alerts
  $("#alerts-count").textContent = d.alerts.length ? `(${d.alerts.length})` : "";
  $("#alerts").innerHTML = d.alerts.length
    ? d.alerts.map((a) => `
      <div class="alert-item clickable" data-open="${a.project_id}">
        ${badge(a.status)}
        <div class="what">${esc(a.project)} · ${esc(a.line)}
          <small>${a.kind === "hours"
            ? `שעות: ${hf.format(a.actual)} מתוך ${hf.format(a.budget)} שתוכננו`
            : `עלות: ${money(a.actual)} מתוך תקציב ${a.budget ? money(a.budget) : "שלא הוגדר"}`}</small></div>
        <div class="pct">${pctTxt(a.pct)}</div>
      </div>`).join("")
    : `<p class="muted">אין מחלקות בחריגה או קרובות לחריגה 🎉</p>`;
};

// ------------------------------------------------------------------ projects + P&L
loaders.projects = async () => {
  const d = await api("/api/overview");
  state.overview = d;
  // Projects home: one card per project (active first).
  const order = [...d.projects].sort((a, b) => (a.status === "closed") - (b.status === "closed"));
  $("#proj-cards").innerHTML = order.map((p) => `<div class="proj-card" data-open="${p.id}">
      <h3><span>${esc(p.name)}</span>${projBadge(p.status)}</h3>
      ${p.code || p.customer ? `<div class="muted">${[p.code && `מס' ${esc(p.code)}`, p.customer && esc(p.customer)].filter(Boolean).join(" · ")}</div>` : ""}
      <div class="facts">
        <div><span>תקציב עלויות</span>${money(p.budget)}</div>
        <div><span>עלות בפועל</span>${money(p.cost)}</div>
        <div><span>הכנסה</span>${p.has_revenue ? money(p.revenue) : '<i class="muted">לא הוזנה</i>'}</div>
        <div><span>רווח צפוי</span>${p.has_revenue ? `${signed(p.forecast_profit)} · ${signedPct(p.forecast_margin)}` : "—"}</div>
      </div>
      ${p.cost_status === "none" ? "" : `<div>${bar(p.cost_pct, p.cost_status)} <small class="muted">ניצול תקציב ${pctTxt(p.cost_pct)}</small></div>`}
    </div>`).join("")
    || '<div class="proj-card empty">עדיין אין פרויקטים. לוחצים על "+ פתיחת פרויקט חדש".</div>';
  renderProjectDetail();
};

function renderProjectDetail() {
  const d = state.overview, card = $("#proj-detail");
  const p = d.projects.find((x) => x.id === state.openProject);
  if (!p) state.openProject = null;
  card.classList.toggle("hidden", !p);
  $("#proj-list").classList.toggle("hidden", !!p);
  if (!p) return;
  const s = d.settings, oh = s.overhead_pct;
  $("#pd-kpis").innerHTML = [
    ["הכנסה", p.has_revenue ? money(p.revenue) : "לא הוזנה", ""],
    ["תקציב עלויות", money(p.budget), `+ ${oh}% תקורות = ${money(p.plan_total)}`],
    ["עלות בפועל עד היום", money(p.cost), p.budget ? `${pctTxt(p.cost_pct)} מהתקציב` : "", p.cost_status === "none" ? "" : p.cost_status],
    ["רווח צפוי", p.has_revenue ? money(p.forecast_profit) : "—", p.has_revenue ? pctTxt(p.forecast_margin) : "", p.has_revenue ? (p.forecast_profit < 0 ? "over" : "ok") : ""],
  ].map(([l, v, sub, c]) => `<div class="kpi ${c || ""}"><div class="label">${l}</div><div class="value">${v}</div><div class="sub">${sub}</div></div>`).join("");
  $("#pd-title").innerHTML = `${esc(p.name)} ${projBadge(p.status)}`;
  const f = $("#pd-fields");
  $('[data-pfield="revenue"]', f).value = p.revenue || "";
  $('[data-pfield="status"]', f).value = p.status;
  for (const k of ["code", "customer", "manager", "start_date", "end_date"]) $(`[data-pfield="${k}"]`, f).value = p[k] || "";
  $("#pd-meta").innerHTML = [
    p.code && `מס' פרויקט <b>${esc(p.code)}</b>`, p.customer && `לקוח: <b>${esc(p.customer)}</b>`,
    p.manager && `מנהל/ת פרויקט: <b>${esc(p.manager)}</b>`,
    (p.start_date || p.end_date) && `תקופה: <b>${dmy(p.start_date) || "?"} – ${dmy(p.end_date) || "?"}</b>`,
  ].filter(Boolean).join(" · ");
  $("#pd-printed").textContent = `· הופק ${new Date().toLocaleDateString("he-IL")}`;
  renderStatusLight(p);
  renderProjectCharts(p);

  // The six budget lines of the project.
  const cellBar = (pct, st, actual) => st === "none" ? (actual ? badge("over") : "") : `${bar(pct, st)} <small>${pctTxt(pct)}</small>`;
  const num = (lid, field, v, ph = "0") =>
    `<input class="bud" type="number" min="0" step="any" data-line="${lid}" data-field="${field}" value="${v ?? ""}" placeholder="${ph}">`;
  $("#pd-lines").innerHTML = `<thead><tr><th>שורת תקציב</th><th class="num">שעות מתוכננות</th><th class="num">מחיר לשעה</th>
      <th class="num">תקציב</th><th class="num">שעות בפועל</th><th class="num">עלות בפועל</th><th>ניצול</th><th class="num">תחזית לסיום</th></tr></thead>
    <tbody>${p.lines.map((r) => {
      const isHours = r.kind === "hours";
      const file = r.manual ? '<span class="src-tag">עלות בפועל מוקלדת ידנית</span>'
        : r.last_file ? `<span class="src-tag">קובץ: ${esc(r.last_file.filename)} · ${fmtWhen(r.last_file.imported_at)}</span>`
        : !isHours ? '<span class="src-tag">עדיין לא נקלט BOM</span>' : "";
      return `<tr>
        <td><b>${esc(r.name)}</b> <span class="muted">· ${esc(r.department)}</span>${file}</td>
        <td class="num">${isHours ? num(r.line_id, "hours", r.hours_budget || "") : '<span class="muted">—</span>'}</td>
        <td class="num">${isHours ? num(r.line_id, "rate", r.own_rate, r.default_rate != null ? `${nf.format(r.default_rate)}` : "מחיר") : '<span class="muted">—</span>'}</td>
        <td class="num">${isHours ? money(r.budget) : num(r.line_id, "budget", r.budget || "")}</td>
        <td class="num">${isHours ? (r.hours ? `<button class="link" data-hours="${p.id}">${hf.format(r.hours)}</button>` : "0") : '<span class="muted">—</span>'}</td>
        <td class="num">${r.manual ? num(r.line_id, "actual", r.cost || "") : money(r.cost)}</td>
        <td>${cellBar(isHours ? r.hours_pct : r.cost_pct, isHours ? r.hours_status : r.cost_status, isHours ? r.hours : r.cost)}</td>
        <td class="num">${money(r.forecast)}</td></tr>`;
    }).join("")}</tbody>
    <tfoot><tr><td>סה"כ פרויקט</td><td class="num">${hf.format(p.hours_budget)}</td><td></td><td class="num">${money(p.budget)}</td>
      <td class="num">${hf.format(p.hours)}</td><td class="num">${money(p.cost)}</td><td>${cellBar(p.cost_pct, p.cost_status, p.cost)}</td>
      <td class="num">${money(p.forecast)}</td></tr></tfoot>`;
  $("#pd-lines-help").textContent = `רכש מכאניקה ורכש חשמל: מקלידים תקציב בשקלים, והעלות בפועל היא סכום קובץ ה-BOM של אותה שורה. ` +
    `רכש הנדסה: אין קובץ BOM, ולכן מקלידים גם את התקציב וגם את העלות בפועל. ` +
    `שורות שעות: מקלידים כמות שעות ומחיר לשעה (ריק = המחיר מההגדרות), והתקציב מחושב שעות × מחיר. ` +
    `השעות בפועל מגיעות מדוח מקאנו לפי המחלקה של כל עובד, ומתומחרות באותו מחיר לשעה.`;

  // Department measures (hours / purchasing).
  $("#pd-depts").innerHTML = measuresTable(p.measures, false);

  // P&L: plan vs forecast to completion
  const line = (label, plan, fc, cls = "") => `<tr class="${cls}"><td>${label}</td><td class="num">${plan}</td><td class="num">${fc}</td></tr>`;
  $("#pd-pnl").innerHTML = `<thead><tr><th></th><th class="num">לפי תקציב</th><th class="num">תחזית לסיום</th></tr></thead><tbody>
    ${line("הכנסה", money(p.revenue), money(p.revenue))}
    ${line("עלויות (רכש + שעות)", money(p.budget), money(p.forecast))}
    ${line(`תקורות ${oh}%`, money(p.plan_overhead), money(p.forecast_overhead))}
    ${line("עלות כוללת", `<b>${money(p.plan_total)}</b>`, `<b>${money(p.forecast_total)}</b>`)}
    ${line("רווח", p.has_revenue ? signed(p.plan_profit) : "—", p.has_revenue ? signed(p.forecast_profit) : "—", "total")}
    ${line("% רווח", p.has_revenue ? signedPct(p.plan_margin) : "—", p.has_revenue ? signedPct(p.forecast_margin) : "—")}
    </tbody>`
    + `<tfoot><tr><td colspan="3" class="muted" style="font-weight:normal">עד היום בפועל: רכש ${money(p.purchases)} · שעות ${hf.format(p.hours)} (${money(p.labor_cost)}) · תקורות ${money(p.actual_overhead)} · סה"כ ${money(p.actual_total)}</td></tr></tfoot>`;
}

// "Traffic light": one sentence on where the project stands, and why.
function renderStatusLight(p) {
  const over = [], warn = [], notes = [];
  for (const r of p.lines) {
    const isH = r.kind === "hours";
    const st = isH ? r.hours_status : r.cost_status, pct = isH ? r.hours_pct : r.cost_pct;
    if (st === "over") over.push(pct === null ? `${r.name} (בלי תקציב)` : `${r.name} ${pctTxt(pct)}`);
    else if (st === "warn") warn.push(`${r.name} ${pctTxt(pct)}`);
  }
  if (p.has_revenue && p.forecast_profit < 0) over.unshift(`הפרויקט צפוי להפסד של ${money(-p.forecast_profit)}`);
  if (p.status !== "closed" && p.end_date && p.end_date < new Date().toISOString().slice(0, 10)) warn.push("תאריך הסיום המתוכנן עבר");
  if (!p.budget) notes.push("עדיין לא הוזן תקציב");
  if (!p.has_revenue) notes.push("לא הוזנה הכנסה, ולכן אין חישוב רווח");
  const level = over.length ? "over" : warn.length ? "warn" : "ok";
  const head = { ok: "הפרויקט בתקציב", warn: "דורש תשומת לב", over: "יש חריגה" }[level];
  const parts = [over.length && `חריגה: ${over.join(" · ")}`, warn.length && `קרוב לחריגה: ${warn.join(" · ")}`,
    !over.length && !warn.length && p.has_revenue && `רווח צפוי ${money(p.forecast_profit)} (${pctTxt(p.forecast_margin)})`, ...notes].filter(Boolean);
  $("#pd-status").className = `status-light ${level}`;
  $("#pd-status").innerHTML = `<span class="dot"></span><div><b>${head}</b><div>${parts.map(esc).join("<br>")}</div></div>`;
}

function renderProjectCharts(p) {
  chartDefaults();
  const lines = p.lines.filter((r) => r.budget || r.cost);
  chart("ch-pd-lines", {
    type: "bar",
    data: {
      labels: lines.map((r) => r.name),
      datasets: [
        { label: "תקציב", data: lines.map((r) => r.budget), backgroundColor: css("--primary-soft"), borderColor: css("--primary"), borderWidth: 1, borderRadius: 4 },
        { label: "בפועל", data: lines.map((r) => r.cost), borderRadius: 4,
          backgroundColor: lines.map((r) => css(`--${(r.kind === "hours" ? r.hours_status : r.cost_status) === "over" ? "over" : (r.kind === "hours" ? r.hours_status : r.cost_status) === "warn" ? "warn" : "primary"}`)) },
      ],
    },
    options: { maintainAspectRatio: false, scales: { y: { ticks: { callback: (v) => nf.format(v) } }, x: { reverse: true } },
      plugins: { tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${money(c.parsed.y)}` } } } },
  });
  guard(async () => {
    const w = await api(`/api/projects/${p.id}/weekly`);
    if (state.openProject !== p.id) return;
    $("#pd-weekly-note").textContent = w.weeks.length
      ? `לפי הנוכחות השבועית ממקאנו. הקו המקווקו הוא תקציב השעות (${money(w.labor_budget)}).`
      : "עדיין לא נקלטה נוכחות לפרויקט הזה.";
    chart("ch-pd-weekly", {
      type: "line",
      data: {
        labels: ["התחלה", ...w.weeks.map((x) => `שבוע ${dmy(x.week).slice(0, 5)}`)],
        datasets: [
          { label: "עלות שעות מצטברת", data: [0, ...w.weeks.map((x) => x.cum_cost)], borderColor: css("--primary"),
            backgroundColor: css("--primary-soft"), fill: true, tension: 0.25 },
          { label: "תקציב שעות", data: [0, ...w.weeks].map(() => w.labor_budget), borderColor: css("--over"), borderDash: [6, 4], pointRadius: 0 },
        ],
      },
      options: { maintainAspectRatio: false, scales: { y: { beginAtZero: true, ticks: { callback: (v) => nf.format(v) } }, x: { reverse: true } },
        plugins: { tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${money(c.parsed.y)}` } } } },
    });
  })();
}

// Presentation mode: full screen, no edit fields. Printing uses the same clean layout (print CSS).
function setPresent(on) {
  document.body.classList.toggle("present", on);
  if (on && document.documentElement.requestFullscreen && !document.fullscreenElement) {
    document.documentElement.requestFullscreen().catch(() => {});
  } else if (!on && document.fullscreenElement) {
    document.exitFullscreen().catch(() => {});
  }
  Object.values(state.charts).forEach((c) => c.resize());
}

async function showProjectHours(pid) {
  const p = state.overview.projects.find((x) => x.id === +pid);
  const rows = await api(`/api/projects/${pid}/hours`);
  const d = (s) => (/^\d{4}-\d\d-\d\d$/.test(s || "") ? s.split("-").reverse().join("/") : esc(s || ""));
  $("#pd-hours-wrap").classList.remove("hidden");
  $("#pd-hours-title").textContent = `שעות לפי עובד · ${p.name} · ${hf.format(p.hours)} שעות`;
  $("#pd-hours").innerHTML = `<thead><tr><th>עובד</th><th>מחלקה</th><th class="num">שורות</th><th class="num">שעות</th><th>מתאריך</th><th>עד תאריך</th></tr></thead>
    <tbody>${rows.map((r) => `<tr><td>${esc(r.employee || "ללא שם")}</td><td>${r.department ? esc(r.department) : '<span class="badge warn">לא שויך · לא נספר</span>'}</td>
      <td class="num">${r.days}</td><td class="num">${hf.format(r.hours)}</td><td>${d(r.first)}</td><td>${d(r.last)}</td></tr>`).join("")
      || '<tr><td colspan="6" class="muted">לא נקלט דוח מקאנו לפרויקט הזה</td></tr>'}</tbody>`;
  $("#pd-hours-wrap").scrollIntoView({ behavior: "smooth" });
}

function initProjects() {
  $("#proj-cards").addEventListener("click", (e) => {
    const card = e.target.closest("[data-open]");
    if (!card) return;
    state.openProject = +card.dataset.open;
    $("#pd-hours-wrap").classList.add("hidden");
    renderProjectDetail();
    window.scrollTo({ top: 0 });
  });
  $("#pd-present").addEventListener("click", () => setPresent(true));
  $("#pd-present-exit").addEventListener("click", () => setPresent(false));
  document.addEventListener("fullscreenchange", () => { if (!document.fullscreenElement) setPresent(false); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && document.body.classList.contains("present")) setPresent(false); });
  $("#pd-print").addEventListener("click", () => {
    const p = state.overview.projects.find((x) => x.id === state.openProject);
    const old = document.title;
    document.title = `דוח פרויקט - ${p.name}`; // the PDF file name
    window.print();
    document.title = old;
  });
  $("#pd-back").addEventListener("click", () => {
    setPresent(false);
    state.openProject = null;
    renderProjectDetail();
    window.scrollTo({ top: 0 });
  });
  const addForm = $("#proj-add");
  $("#proj-new-btn").addEventListener("click", () => { addForm.classList.remove("hidden"); addForm.name.focus(); });
  $("#proj-add-cancel").addEventListener("click", () => { addForm.reset(); addForm.classList.add("hidden"); });
  addForm.addEventListener("submit", guard(async (e) => {
    e.preventDefault();
    const f = e.target;
    const r = await api("/api/projects", { json: { name: f.name.value.trim(), revenue: +f.revenue.value || 0,
      code: f.code.value.trim(), customer: f.customer.value.trim(), manager: f.manager.value.trim() } });
    f.reset();
    f.classList.add("hidden");
    state.openProject = r.id;
    toast("הפרויקט נפתח. עכשיו מקלידים את התקציב בכל שורה.");
    await loaders.projects();
    window.scrollTo({ top: 0 });
  }));
  $("#pd-fields").addEventListener("change", guard(async (e) => {
    const field = e.target.dataset.pfield;
    if (!field) return;
    const raw = e.target.value.trim();
    const body = field === "revenue" ? { revenue: +raw || 0 } : { [field]: raw };
    await api(`/api/projects/${state.openProject}`, { method: "PUT", json: body });
    toast("נשמר");
    await loaders.projects();
  }));
  $("#pd-rename").addEventListener("click", guard(async () => {
    const p = state.overview.projects.find((x) => x.id === state.openProject);
    const name = prompt("שם חדש לפרויקט", p.name);
    if (!name || name.trim() === p.name) return;
    await api(`/api/projects/${p.id}`, { method: "PUT", json: { name: name.trim() } });
    await loaders.projects();
  }));
  $("#pd-delete").addEventListener("click", guard(async () => {
    const p = state.overview.projects.find((x) => x.id === state.openProject);
    if (!confirm(`למחוק את הפרויקט "${p.name}"? יימחקו גם ה-BOM, השעות והתקציבים שלו. אי אפשר לבטל.`)) return;
    await api(`/api/projects/${p.id}`, { method: "DELETE" });
    state.openProject = null;
    toast("הפרויקט נמחק");
    await loaders.projects();
  }));
  $("#pd-lines").addEventListener("change", guard(async (e) => {
    const { line, field } = e.target.dataset;
    if (!line) return;
    const raw = e.target.value.trim();
    const body = field === "rate" && raw === "" ? { clear_rate: true } : { [field]: +raw || 0 };
    await api(`/api/projects/${state.openProject}/lines/${line}`, { method: "PUT", json: body });
    toast("נשמר");
    await loaders.projects();
  }));
  $("#pd-lines").addEventListener("click", guard(async (e) => {
    if (e.target.dataset.hours) await showProjectHours(e.target.dataset.hours);
  }));
}

// ------------------------------------------------------------------ hours view (department managers see only this)
loaders.hours = async () => {
  const d = await api("/api/hours-view");
  const admin = isAdmin();
  $("#hours-intro").textContent = admin
    ? "כך רואים מנהלי המחלקות את המערכת: שעות ואחוזי ניצול בלבד, בלי סכומי כסף. כמנהל/ת מערכת את/ה רואה את כל המחלקות."
    : `המחלקות שלך: ${(d.departments || []).join(", ") || "לא שויכו מחלקות"}. מוצגים שעות ואחוזי ניצול בלבד.`;
  const active = d.rows.filter((r) => r.project_status !== "closed");
  const hrs = active.filter((r) => r.kind === "hours");
  const hb = hrs.reduce((a, r) => a + r.hours_budget, 0), h = hrs.reduce((a, r) => a + r.hours, 0);
  const over = active.filter((r) => r.hours_status === "over" || r.cost_status === "over").length;
  $("#hours-kpis").innerHTML = [
    ["פרויקטים פעילים", new Set(active.map((r) => r.project)).size, ""],
    ["שעות מתוכננות", hf.format(hb), "בפרויקטים פעילים"],
    ["שעות בפועל", hf.format(h), hb ? `${pctTxt((h / hb) * 100)} מהמתוכנן` : ""],
    ["בחריגה", over, "שעות או תקציב", over ? "over" : "ok"],
  ].map(([l, v, s, c]) => `<div class="kpi ${c || ""}"><div class="label">${l}</div><div class="value">${v}</div><div class="sub">${s}</div></div>`).join("");
  const cell = (pct, st) => st === "none" ? '<span class="muted">לא תוכנן</span>' : `${bar(pct, st)} <small>${pctTxt(pct)}</small>`;
  $("#hours-table").innerHTML = `<thead><tr><th>פרויקט</th><th>שורת תקציב</th><th class="num">שעות מתוכננות</th><th class="num">שעות בפועל</th>
      <th class="num">נשארו</th><th>% ניצול שעות</th><th>% ניצול תקציב</th><th>מצב</th></tr></thead>
    <tbody>${d.rows.map((r) => {
      const isHours = r.kind === "hours";
      const st = [r.hours_status, r.cost_status];
      const worst = st.includes("over") ? "over" : st.includes("warn") ? "warn" : r.hours_status === "none" && r.cost_status === "none" ? "none" : "ok";
      const left = isHours ? r.hours_budget - r.hours : null;
      return `<tr class="${r.project_status === "closed" ? "dim" : ""}"><td>${esc(r.project)}${r.project_status === "closed" ? ' <span class="muted">(הסתיים)</span>' : ""}</td><td>${esc(r.line)}</td>
      <td class="num">${isHours ? hf.format(r.hours_budget) : "—"}</td><td class="num">${isHours ? hf.format(r.hours) : "—"}</td>
      <td class="num" style="color:${left < 0 ? "var(--over)" : "inherit"}">${isHours && r.hours_budget ? hf.format(left) : "—"}</td>
      <td>${isHours ? cell(r.hours_pct, r.hours_status) : '<span class="muted">רכש לפי BOM</span>'}</td><td>${cell(r.cost_pct, r.cost_status)}</td><td>${badge(worst)}</td></tr>`;
    }).join("") || '<tr><td colspan="8" class="muted">אין עדיין נתונים למחלקות שלך</td></tr>'}</tbody>`;
};

// ------------------------------------------------------------------ employees
loaders.employees = async () => {
  state.lines = await api("/api/budget-lines");
  state.employees = await api("/api/employees");
  const hourDepts = state.lines.filter((l) => l.kind === "hours");
  const opts = (sel) => `<option value="">— בחר/י מחלקה —</option>` +
    hourDepts.map((l) => `<option value="${l.department_id}"${l.department_id === sel ? " selected" : ""}>${esc(l.department)}</option>`).join("");
  const valid = new Set(hourDepts.map((l) => l.department_id));
  $("#emp-table").innerHTML = `<thead><tr><th>עובד</th><th>מחלקה</th><th class="num">שעות</th><th class="num">פרויקטים</th></tr></thead>
    <tbody>${state.employees.map((e) => `<tr class="${valid.has(e.department_id) ? "" : "warn-row"}"><td>${esc(e.name)}</td>
      <td><select data-emp="${e.id}">${opts(e.department_id)}</select></td>
      <td class="num">${hf.format(e.hours)}</td><td class="num">${e.projects}</td></tr>`).join("")
      || '<tr><td colspan="4" class="muted">עדיין לא נקלט דוח מקאנו. העובדים יופיעו כאן אחרי הקליטה הראשונה.</td></tr>'}</tbody>`;
};

function initEmployees() {
  $("#emp-table").addEventListener("change", guard(async (e) => {
    const id = e.target.dataset.emp;
    if (!id) return;
    await api(`/api/employees/${id}`, { method: "PUT", json: { department_id: e.target.value ? +e.target.value : null } });
    toast("נשמר");
    await loaders.employees();
  }));
}

// ------------------------------------------------------------------ settings
loaders.settings = async () => {
  await loadLookups();
  state.lines = await api("/api/budget-lines");
  const f = $("#settings-form"), s = state.settings;
  for (const k of ["warn_threshold", "over_threshold", "currency", "overhead_pct"]) f[k].value = s[k];
  $("#lines-table").innerHTML = `<thead><tr><th>שורת תקציב</th><th>נמדדת לפי</th><th>מחלקה (לרווחיות)</th><th class="num">מחיר לשעה (ברירת מחדל)</th></tr></thead>
    <tbody>${state.lines.map((l) => `<tr><td>${esc(l.name)}</td><td>${l.kind === "hours" ? "שעות ממקאנו × מחיר לשעה" : l.source === "manual" ? "הקלדה ידנית בדף הפרויקט" : "קובץ BOM"}</td><td>${esc(l.department)}</td>
      <td class="num">${l.kind === "hours" ? `<input class="bud" type="number" min="0" step="0.01" data-line-rate="${l.id}" value="${l.rate ?? ""}" placeholder="לא הוגדר">` : '<span class="muted">—</span>'}</td></tr>`).join("")}</tbody>`;
  const withLines = new Set(state.lines.map((l) => l.department_id));
  $("#dept-table").innerHTML = `<thead><tr><th>שם</th><th>מנהל/ת</th><th></th></tr></thead><tbody>${state.depts.map((d) =>
    `<tr><td>${esc(d.name)}</td><td>${esc(d.manager)}</td>
      <td><button class="link" data-rename-dept="${d.id}">עריכה</button>
      ${withLines.has(d.id) ? "" : `<button class="btn danger" data-del-dept="${d.id}">מחיקה</button>`}</td></tr>`).join("")}</tbody>`;
};

// ------------------------------------------------------------------ purchasing (BOM)
const purOpen = new Set(); // expanded BOMs ("<project>-<line>")

loaders.purchases = async () => {
  const d = await api("/api/purchases/summary");
  state.purchases = d;
  const li = d.last_import;
  $("#pur-last").textContent = li
    ? `קליטה אחרונה: ${li.filename}${li.project ? ` (${li.project}${li.line ? ` · ${li.line}` : ""})` : ""} · ${fmtWhen(li.imported_at)} · ${li.rows} שורות${li.full_name || li.username ? ` · ע"י ${li.full_name || li.username}` : ""}`
    : "עדיין לא נקלט BOM";

  const t = d.totals;
  $("#pur-grand").innerHTML = `
    <div class="grand-title">סה"כ רכש · כל הפרויקטים</div>
    <div class="grand-row">
      <div><span>תקציב רכש</span><b>${money(t.budget)}</b></div>
      <div><span>סה"כ BOM</span><b>${money(t.actual)}</b></div>
      <div><span>נשאר</span><b class="${t.remaining < 0 ? "neg" : ""}">${t.budget ? money(t.remaining) : "—"}</b></div>
      <div><span>ניצול</span><b>${pctTxt(t.pct)}</b></div>
    </div>
    <div class="bar grand-bar">${t.pct === null ? "" : `<span class="${t.status}" style="width:${Math.min(t.pct, 100)}%"></span>`}</div>`;
  $("#pur-lines-kpis").innerHTML = d.by_line.map((l) =>
    `<div class="kpi ${l.status === "none" ? "" : l.status}"><div class="label">${esc(l.line)}</div><div class="value">${money(l.actual)}</div>
      <div class="sub">${l.budget ? `מתוך ${money(l.budget)} · ${pctTxt(l.pct)}` : "ללא תקציב"}</div></div>`).join("");

  const budCell = (attrs, value, hint) =>
    `<input class="bud" type="number" min="0" step="0.01" ${attrs} value="${value || ""}" placeholder="${hint ?? "ללא"}">`;
  const cells = (r) => `<td class="num">${money(r.actual)}</td>
    <td class="num" style="color:${r.remaining < 0 && r.status !== "none" ? "var(--over)" : "inherit"}">${r.status === "none" ? "—" : money(r.remaining)}</td>
    <td class="num">${pctTxt(r.pct)}</td><td>${r.status === "none" ? "" : bar(r.pct, r.status)}</td><td>${badge(r.status)}</td>`;

  let body = "", lastProject = null;
  for (const b of d.boms) {
    if (b.project !== lastProject) {
      body += `<tr class="group"><td colspan="8">${esc(b.project)} ${b.status === "closed" ? '<span class="muted">(הסתיים)</span>' : ""}</td></tr>`;
      lastProject = b.project;
    }
    const open = purOpen.has(b.key);
    body += `<tr class="proj${open ? " open" : ""}" data-bom="${b.key}"><td>&nbsp;&nbsp;${esc(b.line)} <span class="muted">(${b.kits.length} ערכות${b.kits_over ? ` · <span style="color:var(--over)">${b.kits_over} בחריגה</span>` : ""})</span>
      ${b.last_file ? `<span class="src-tag">קובץ: ${esc(b.last_file.filename)} · ${fmtWhen(b.last_file.imported_at)}</span>` : '<span class="src-tag">עדיין לא נקלט BOM</span>'}</td>
      <td class="num">${budCell(`data-bom-budget="${b.key}"`, b.own_budget, b.budget_from_kits ? nf.format(b.kits_budget) : "ללא")}${b.budget_from_kits ? '<span class="from-kits">לפי סכום הערכות</span>' : ""}</td>
      ${cells(b)}<td>${b.kits.length ? `<button class="link" data-lines-bom="${b.key}">פירוט</button>` : ""}</td></tr>`;
    if (open) {
      body += b.kits.map((k) => `<tr class="kit"><td>${esc(k.name)}</td><td class="num">${budCell(`data-kit="${k.id}"`, k.budget)}</td>${cells(k)}
        <td><button class="link" data-lines-kit="${k.id}">פירוט</button></td></tr>`).join("");
    }
  }
  $("#pur-table").innerHTML = `<thead><tr><th>פרויקט / BOM / ערכה</th><th class="num">תקציב</th><th class="num">רכש</th><th class="num">נשאר</th><th class="num">% ניצול</th><th></th><th>מצב</th><th></th></tr></thead>
    <tbody>${body || `<tr><td colspan="8" class="muted">עדיין לא נקלט BOM. לוחצים על "קליטת קובץ BOM" למעלה.</td></tr>`}</tbody>
    ${d.boms.length ? `<tfoot><tr><td>סה"כ כללי</td><td class="num">${money(t.budget)}</td>${cells(t)}<td></td></tr></tfoot>` : ""}`;
};

async function showPurchaseLines(query, title) {
  const lines = await api(`/api/purchases?${query}`);
  $("#pur-lines-card").classList.remove("hidden");
  $("#pur-lines-title").textContent = `${title} · ${lines.length} שורות · ${money(lines.reduce((a, l) => a + l.amount, 0))}`;
  $("#pur-lines").innerHTML = `<thead><tr><th>ערכה</th><th>פריט</th><th>ספק</th><th>הזמנה</th><th>תאריך</th><th class="num">כמות</th><th class="num">מחיר יחידה</th><th class="num">סכום</th></tr></thead>
    <tbody>${lines.map((l) => `<tr><td>${esc(l.kit)}</td><td>${esc(l.item)}</td><td>${esc(l.supplier)}</td><td>${esc(l.order_no)}</td>
      <td>${esc(/^\d{4}-\d\d-\d\d$/.test(l.date) ? l.date.split("-").reverse().join("/") : l.date)}</td>
      <td class="num">${l.quantity ?? ""}</td><td class="num">${l.unit_price != null ? money(l.unit_price) : ""}</td><td class="num">${money(l.amount)}</td></tr>`).join("")}</tbody>`;
  $("#pur-lines-card").scrollIntoView({ behavior: "smooth" });
}

function initPurchases() {
  const findBom = (key) => state.purchases.boms.find((b) => b.key === key);
  $("#pur-table").addEventListener("click", guard(async (e) => {
    const { linesBom, linesKit } = e.target.dataset;
    if (linesBom) {
      const b = findBom(linesBom);
      return showPurchaseLines(`project_id=${b.project_id}&line_id=${b.line_id}`, `${b.project} · ${b.line}`);
    }
    if (linesKit) {
      const b = state.purchases.boms.find((x) => x.kits.some((k) => k.id === +linesKit));
      const k = b.kits.find((x) => x.id === +linesKit);
      return showPurchaseLines(`kit_id=${k.id}`, `${b.project} · ${b.line} · ${k.name}`);
    }
    if (e.target.closest("input")) return;
    const row = e.target.closest("tr.proj");
    if (!row) return;
    const key = row.dataset.bom;
    purOpen.has(key) ? purOpen.delete(key) : purOpen.add(key);
    await loaders.purchases();
  }));
  $("#pur-table").addEventListener("change", guard(async (e) => {
    const { bomBudget, kit } = e.target.dataset;
    if (!bomBudget && !kit) return;
    const budget = +e.target.value || 0;
    if (bomBudget) {
      const b = findBom(bomBudget);
      await api(`/api/projects/${b.project_id}/lines/${b.line_id}`, { method: "PUT", json: { budget } });
    } else {
      await api(`/api/kits/${kit}/budget`, { method: "PUT", json: { budget } });
    }
    toast("התקציב נשמר");
    await loaders.purchases();
  }));
}

// ------------------------------------------------------------------ file import (BOM per project / weekly Meckano for all projects)
const pf = { preview: null, projects: [] };
const isWeekly = () => $("#pf-kind").value === "hours";
const pfMode = () => (isWeekly() ? "weekly" : $("#pf-project").value); // "weekly" | "" | "<id>" | "new" | "multi"
const dmy = (s) => (/^\d{4}-\d\d-\d\d$/.test(s || "") ? s.split("-").reverse().join("/") : esc(s || ""));

async function loadPfProjects() {
  [pf.projects, state.lines] = await Promise.all([api("/api/projects"), api("/api/budget-lines")]);
  const kind = $("#pf-kind").value, sel = $("#pf-project"), cur = sel.value;
  const lineSel = $("#pf-line"), curLine = lineSel.value;
  lineSel.innerHTML = `<option value="">— בחר/י —</option>` + state.lines.filter((l) => l.kind === "purchases" && l.source === "bom")
    .map((l) => `<option value="${l.id}">BOM ${esc(l.name)}</option>`).join("");
  if (curLine) lineSel.value = curLine;
  $("#pf-line-wrap").classList.toggle("hidden", isWeekly());
  $("#pf-project-wrap").classList.toggle("hidden", isWeekly());
  $("#pf-intro").innerHTML = isWeekly()
    ? `דוח הנוכחות של מקאנו נקלט <b>פעם בשבוע, קובץ אחד לכל הפרויקטים</b>. בקובץ צריכות להיות עמודות של פרויקט, עובד, תאריך ושעות.
       כל שבוע מתווסף לשבועות הקודמים. השעות של כל פרויקט נכנסות לפי שם הפרויקט בקובץ, ולכן השם צריך להיות זהה לשם הפרויקט במערכת.`
    : `קובץ BOM נקלט לפרויקט אחד ול-BOM אחד (הנדסה, מכאניקה או חשמל). המערכת לומדת את מבנה הקובץ וזוכרת אותו לפעם הבאה.
       <b>קליטה מחליפה רק את אותו BOM של אותו פרויקט.</b>`;
  sel.innerHTML = `<option value="">— בחר/י פרויקט —</option>` +
    pf.projects.map((p) => `<option value="${p.id}">${esc(p.name)}${p.learned.includes(kind) ? "  ✓ מבנה מוכר" : ""}</option>`).join("") +
    `<option value="new">+ פרויקט חדש…</option><option value="multi">קובץ עם כמה פרויקטים (לפי עמודת פרויקט)</option>`;
  if ([...sel.options].some((o) => o.value === cur)) sel.value = cur;
}

async function loadHoursImports() {
  const rows = await api("/api/files/hours-imports");
  $("#hi-table").innerHTML = `<thead><tr><th>תקופה</th><th>קובץ</th><th class="num">שעות שנקלטו</th><th class="num">פרויקטים</th>
      <th>לא נקלטו (שם פרויקט לא מוכר)</th><th>נקלט</th><th></th></tr></thead>
    <tbody>${rows.map((r) => `<tr><td><b>${dmy(r.date_from)} – ${dmy(r.date_to)}</b></td><td>${esc(r.filename)}</td>
      <td class="num">${hf.format(r.hours)}</td><td class="num">${r.projects}</td>
      <td>${r.not_imported.length ? r.not_imported.map((u) => `<span class="badge warn">${esc(u.project)} · ${hf.format(u.hours)} ש'</span>`).join(" ") : '<span class="muted">—</span>'}</td>
      <td class="muted">${fmtWhen(r.imported_at)}${r.user_name ? ` · ${esc(r.user_name)}` : ""}</td>
      <td><button class="link" data-undo-week="${r.id}" data-range="${dmy(r.date_from)} – ${dmy(r.date_to)}">ביטול הקליטה</button></td></tr>`).join("")
      || '<tr><td colspan="7" class="muted">עדיין לא נקלט דוח נוכחות.</td></tr>'}</tbody>`;
}

async function pfPreview() {
  const file = $("#pf-file").files[0];
  $("#pf-new-wrap").classList.toggle("hidden", pfMode() !== "new");
  if (!file) return;
  const fd = new FormData();
  fd.append("kind", $("#pf-kind").value);
  if (/^\d+$/.test(pfMode())) fd.append("project_id", pfMode());
  fd.append("file", file);
  pf.preview = await api("/api/files/preview", { method: "POST", body: fd });
  renderPfMapping();
  $("#pf-map").classList.remove("hidden");
}

function renderPfMapping() {
  const p = pf.preview, weekly = pfMode() === "weekly", withProject = weekly || pfMode() === "multi";
  const proj = pf.projects.find((x) => String(x.id) === pfMode());
  const learnedMsg = weekly
    ? { project: "", default: "✓ זוהה המבנה של דוח הנוכחות מהשבוע הקודם. העמודות כבר מסומנות.",
        auto: "מבנה חדש: המערכת ניחשה לפי שמות העמודות. בדוק/י ותקן/י. בפעם הבאה המבנה כבר יזוהה." }
    : { project: `✓ זוהה המבנה של "${proj?.name ?? ""}" מהקליטה הקודמת. העמודות כבר מסומנות.`,
        default: `✓ זוהה מבנה מוכר${p.learned_from ? ` (כמו בקובץ של "${p.learned_from}")` : " מקליטה קודמת"}. העמודות כבר מסומנות. אחרי הקליטה המבנה יישמר גם לפרויקט הזה.`,
        auto: "מבנה חדש: המערכת ניחשה לפי שמות העמודות. בדוק/י ותקן/י. אחרי הקליטה המבנה יישמר לפרויקט הזה." };
  $("#pf-learned").textContent = learnedMsg[p.mapping_source] || learnedMsg.default;
  $("#pf-learned").className = `learned${p.mapping_source === "auto" ? " auto" : ""}`;
  const opts = (sel) => `<option value="">— אין בקובץ —</option>` +
    p.headers.map((h, i) => `<option value="${i}"${sel === i ? " selected" : ""}>${esc(h)}</option>`).join("");
  const required = p.kind === "purchases" ? ["amount"] : ["hours"];
  if (withProject) required.push("project");
  if (weekly) required.push("employee", "date");
  $("#pf-map-fields").innerHTML = Object.entries(p.fields)
    .filter(([f]) => f !== "project" || withProject)
    .map(([f, label]) => `<label class="${required.includes(f) ? "req" : ""}">${label}${required.includes(f) ? " *" : ""}<select data-field="${f}">${opts(p.mapping[f])}</select></label>`).join("");
  $("#pf-map-info").textContent = `נמצאו ${p.data_rows} שורות נתונים${p.header_row ? ` (שורת הכותרות היא שורה ${p.header_row + 1} בקובץ)` : ""}. ` +
    (p.kind === "purchases" ? "צריך סכום שורה, או כמות + מחיר יחידה. " : "שעות יכולות להיות 8.5 או 8:30. ") +
    "שורות סיכום (\"סה\"כ\") ושורות ריקות ידולגו אוטומטית.";
  const mapped = new Set(Object.entries(p.mapping).filter(([f, v]) => v !== null && (f !== "project" || withProject)).map(([, v]) => v));
  $("#pf-sample").innerHTML = `<thead><tr>${p.headers.map((h, i) => `<th class="${mapped.has(i) ? "mapped" : ""}">${esc(h)}</th>`).join("")}</tr></thead>
    <tbody>${p.sample.map((r) => `<tr>${p.headers.map((_, i) => `<td>${esc(r[i] ?? "")}</td>`).join("")}</tr>`).join("")}</tbody>`;
}

loaders.import = async () => { await loadPfProjects(); await loadHoursImports(); };

// ------------------------------------------------------------------ starting data from the costing calculator
const calc = { preview: null };
const CALC_FIELDS = [["code", "מספר פרויקט"], ["customer", "לקוח"], ["manager", "מנהל/ת פרויקט"],
  ["revenue", "מחיר מכירה (הכנסה)", "number"], ["start_date", "תאריך התחלה", "date"], ["end_date", "תאריך סיום", "date"]];

async function calcRender() {
  const r = calc.preview, p = r.project;
  const [lines, projects] = await Promise.all([api("/api/budget-lines"), api("/api/projects")]);
  calc.lines = Object.fromEntries(lines.map((l) => [l.code, l]));
  $("#calc-target").innerHTML = `<label>לשמור ב-<select id="calc-pid">
      <option value="">+ פרויקט חדש</option>
      ${projects.map((x) => `<option value="${x.id}"${r.match?.id === x.id ? " selected" : ""}>עדכון: ${esc(x.name)}</option>`).join("")}
    </select></label>
    <label id="calc-name-wrap">שם הפרויקט <input id="calc-name" value="${esc(p.name || "")}" placeholder="חובה בפרויקט חדש"></label>`;
  const nameVis = () => $("#calc-name-wrap").classList.toggle("hidden", !!$("#calc-pid").value);
  $("#calc-pid").addEventListener("change", nameVis);
  nameVis();
  $("#calc-fields").innerHTML = CALC_FIELDS.map(([k, label, type]) =>
    `<label>${label} <input data-cf="${k}" type="${type || "text"}" ${type === "number" ? 'min="0" step="any"' : ""} value="${esc(p[k] ?? "")}"></label>`).join("");
  const from = (x) => x.rows.length ? `<span class="src-tag">מהקובץ: שורה ${x.rows.join(", ")}</span>` : '<span class="src-tag">לא נמצא בקובץ</span>';
  const inp = (code, f, v, ph = "") => `<input class="bud" type="number" min="0" step="any" data-cl="${code}" data-f="${f}" value="${v ?? ""}" placeholder="${ph}">`;
  $("#calc-lines").innerHTML = `<thead><tr><th>שורת תקציב</th><th class="num">שעות</th><th class="num">מחיר לשעה</th><th class="num">תקציב</th></tr></thead>
    <tbody>${r.lines.map((x) => {
      const l = calc.lines[x.code], isH = l.kind === "hours";
      return `<tr><td><b>${esc(l.name)}</b>${from(x)}</td>
        <td class="num">${isH ? inp(x.code, "hours", x.hours || "") : '<span class="muted">—</span>'}</td>
        <td class="num">${isH ? inp(x.code, "rate", x.rate, l.rate != null ? `${nf.format(l.rate)} (מההגדרות)` : "מחיר") : '<span class="muted">—</span>'}</td>
        <td class="num">${isH ? `<span data-total="${x.code}"></span>` : inp(x.code, "budget", x.budget || "")}</td></tr>`;
    }).join("")}</tbody><tfoot><tr><td>סה"כ תקציב עלויות</td><td class="num" id="calc-th"></td><td></td><td class="num" id="calc-tb"></td></tr></tfoot>`;
  calcTotals();
  const notes = [];
  if (r.match) notes.push(`<p class="learned">הפרויקט "${esc(r.match.name)}" כבר קיים, ולכן נבחר לעדכון. התקציב שלו יוחלף בנתונים מהקובץ.</p>`);
  if (r.unrecognized.length) notes.push(`<p class="muted note">שורות שלא שויכו לאף שורת תקציב (לא נקלטות): ` +
    r.unrecognized.map((u) => `שורה ${u.row} "${esc(u.text)}"${u.amount ? ` ${money(u.amount)}` : ""}${u.hours ? ` ${hf.format(u.hours)} שעות` : ""}`).join(" · ") + "</p>");
  r.warnings.forEach((w) => notes.push(`<p class="muted note">${esc(w)}</p>`));
  $("#calc-notes").innerHTML = notes.join("");
  $("#calc-preview").classList.remove("hidden");
}

function calcValues() {
  const lines = {};
  for (const x of calc.preview.lines) {
    const get = (f) => { const e = $(`[data-cl="${x.code}"][data-f="${f}"]`); return e && e.value !== "" ? +e.value : null; };
    lines[x.code] = calc.lines[x.code].kind === "hours" ? { hours: get("hours") || 0, rate: get("rate") } : { budget: get("budget") || 0 };
  }
  return lines;
}

function calcTotals() {
  const lines = calcValues();
  let total = 0, hours = 0;
  for (const [code, v] of Object.entries(lines)) {
    if (calc.lines[code].kind === "hours") {
      const t = (v.hours || 0) * (v.rate ?? calc.lines[code].rate ?? 0);
      $(`[data-total="${code}"]`).textContent = money(t);
      total += t; hours += v.hours || 0;
    } else total += v.budget || 0;
  }
  $("#calc-th").textContent = hf.format(hours);
  $("#calc-tb").textContent = money(total);
}

function initCalculator() {
  const reset = () => { $("#calc-preview").classList.add("hidden"); $("#calc-file").value = ""; calc.preview = null; };
  $("#calc-template").addEventListener("click", () => { window.location.href = "/api/calculator/template"; });
  $("#calc-file").addEventListener("change", guard(async () => {
    $("#calc-result").innerHTML = "";
    const file = $("#calc-file").files[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    try {
      calc.preview = await api("/api/calculator/preview", { method: "POST", body: fd });
    } catch (e) { reset(); throw e; }
    await calcRender();
  }));
  $("#calc-lines").addEventListener("input", calcTotals);
  $("#calc-cancel").addEventListener("click", reset);
  $("#calc-save").addEventListener("click", guard(async () => {
    const pid = $("#calc-pid").value ? +$("#calc-pid").value : null;
    const body = { project_id: pid, name: $("#calc-name").value.trim(), lines: calcValues(), filename: calc.preview.filename };
    for (const [k, , type] of CALC_FIELDS) {
      const v = $(`[data-cf="${k}"]`).value.trim();
      body[k] = type === "number" ? (v === "" ? null : +v) : v;
    }
    if (!pid && !body.name) throw new Error("יש לכתוב שם לפרויקט החדש");
    if (pid && !confirm("התקציב של הפרויקט הקיים יוחלף בנתונים שעל המסך. להמשיך?")) return;
    const r = await api("/api/calculator/apply", { json: body });
    reset();
    $("#calc-result").innerHTML = `<p>✔ נתוני ההתחלה נשמרו בפרויקט <b>${esc(r.project)}</b>.
      <button class="link" id="calc-open">לפתיחת הפרויקט ←</button></p>`;
    $("#calc-open").addEventListener("click", () => openProject(r.project_id));
    toast("נתוני ההתחלה נשמרו");
  }));
}

function initProjectFiles() {
  const closeMap = () => { $("#pf-map").classList.add("hidden"); $("#pf-file").value = ""; pf.preview = null; };
  $("#pf-file").addEventListener("change", guard(async () => { $("#pf-result").innerHTML = ""; await pfPreview(); }));
  $("#pf-kind").addEventListener("change", guard(async () => { await loadPfProjects(); await pfPreview(); }));
  $("#pf-project").addEventListener("change", guard(pfPreview));
  $("#pf-cancel").addEventListener("click", closeMap);
  $("#pf-map-fields").addEventListener("change", (e) => {
    pf.preview.mapping[e.target.dataset.field] = e.target.value === "" ? null : +e.target.value;
    renderPfMapping();
  });
  $("#pf-import").addEventListener("click", guard(async () => {
    const mode = pfMode(), kind = pf.preview.kind, weekly = mode === "weekly";
    const fd = new FormData();
    fd.append("kind", kind);
    const mapping = { ...pf.preview.mapping, header_row: pf.preview.header_row };
    if (weekly) {
      for (const [f, label] of [["project", "פרויקט"], ["employee", "עובד"], ["date", "תאריך"], ["hours", "שעות"]]) {
        if (mapping[f] === null || mapping[f] === undefined) throw new Error(`יש לבחור את עמודת ה${label}`);
      }
      if (!confirm("שעות שכבר נקלטו לתאריכים שבקובץ יוחלפו בשעות מהקובץ (בכל הפרויקטים). שבועות אחרים לא ישתנו. להמשיך?")) return;
    } else {
      if (!mode) throw new Error("יש לבחור לאיזה פרויקט שייך הקובץ");
      if (mode === "new" && !$("#pf-new").value.trim()) throw new Error("יש להקליד שם לפרויקט החדש");
      const lineId = $("#pf-line").value;
      if (!lineId) throw new Error("יש לבחור איזה BOM זה: מכאני או חשמלי");
      const what = `ה-BOM של ${$("#pf-line").selectedOptions[0].text.replace("BOM ", "")}`;
      const target = mode === "multi" ? "של כל הפרויקטים שבקובץ" : mode === "new" ? "" : `של "${pf.projects.find((x) => String(x.id) === mode).name}"`;
      if (mode !== "new" && !confirm(`הקליטה תחליף את ${what} ${target}. להמשיך?`)) return;
      fd.append("line_id", lineId);
      if (/^\d+$/.test(mode)) fd.append("project_id", mode);
      if (mode === "new") fd.append("new_project", $("#pf-new").value.trim());
      if (mode !== "multi") mapping.project = null;
    }
    fd.append("mapping", JSON.stringify(mapping));
    fd.append("file", $("#pf-file").files[0]);
    const r = await api("/api/files/import", { method: "POST", body: fd });
    closeMap();
    $("#pf-new").value = "";
    const errs = r.errors.length ? `<p>${r.errors.length} שורות לא נקלטו:</p><ul>${r.errors.slice(0, 20).map((x) => `<li>שורה ${x.row}: ${esc(x.error)}</li>`).join("")}</ul>` : "";
    const skipped = r.skipped ? `<span class="muted">דולגו ${r.skipped} שורות ריקות או שורות סיכום.</span>` : "";
    if (r.weekly) {
      const unknown = r.not_imported.length
        ? `<div class="notice"><p><b>שעות שלא נקלטו</b> כי שם הפרויקט בקובץ לא קיים במערכת:</p><ul>${r.not_imported.map((u) =>
            `<li>${esc(u.project)}: ${hf.format(u.hours)} שעות (${u.rows} שורות)</li>`).join("")}</ul>
            <p>אם זה פרויקט שלנו, פותחים אותו (או משנים את השם שלו כך שיהיה זהה לשם במקאנו) וקולטים את הקובץ שוב.</p></div>` : "";
      $("#pf-result").innerHTML = `<p>✔ נקלט דוח נוכחות לתקופה <b>${dmy(r.date_from)} – ${dmy(r.date_to)}</b>:
        <b>${hf.format(r.total)}</b> שעות של ${r.detail} עובדים ב-${r.projects.length} פרויקטים (${r.projects.map(esc).join(", ")}). ${skipped}
        <button class="link" data-goto="employees">לבדיקת שיוך העובדים למחלקות ←</button></p>${unknown}${errs}`;
    } else {
      $("#pf-result").innerHTML = `<p>✔ נקלטו <b>${r.imported}</b> שורות בסך <b>${money(r.total)}</b> · פרויקט: ${r.projects.map(esc).join(", ")}. ${skipped}
        <button class="link" data-goto="purchases">לסיכום הרכש ←</button></p>${errs}`;
    }
    await loadPfProjects();
    await loadHoursImports();
    $("#pf-project").value = "";
  }));
  $("#hi-table").addEventListener("click", guard(async (e) => {
    const id = e.target.dataset.undoWeek;
    if (!id) return;
    if (!confirm(`לבטל את קליטת הנוכחות של ${e.target.dataset.range}? כל השעות בתאריכים האלה יימחקו מכל הפרויקטים.`)) return;
    await api(`/api/files/hours-imports/${id}`, { method: "DELETE" });
    toast("הקליטה בוטלה");
    await loadHoursImports();
  }));
  document.addEventListener("click", guard(async (e) => {
    const kind = e.target.dataset?.gotoImport;
    if (!kind) return;
    $("#pf-kind").value = kind;
    show("import");
    $("#pf-card").scrollIntoView({ behavior: "smooth" });
  }));
}

// ------------------------------------------------------------------ users (admin)
loaders.users = async () => {
  await loadLookups();
  state.users = await api("/api/users");
  const deptName = Object.fromEntries(state.depts.map((d) => [d.id, d.name]));
  $("#user-depts div").innerHTML = state.depts.map((d) =>
    `<label class="check"><input type="checkbox" value="${d.id}"> ${esc(d.name)}</label>`).join("");
  $("#users-table").innerHTML = `<thead><tr><th>שם משתמש</th><th>שם מלא</th><th>תפקיד</th><th>מחלקות</th><th>סטטוס</th><th></th></tr></thead>
    <tbody>${state.users.map((u) => `<tr><td>${esc(u.username)}</td><td>${esc(u.full_name)}</td>
      <td><span class="badge role">${ROLE_LABEL[u.role] ?? u.role}</span></td>
      <td>${u.role === "manager" ? u.department_ids.map((id) => esc(deptName[id] ?? "?")).join(", ") : '<span class="muted">הכל</span>'}</td>
      <td>${u.active ? '<span class="badge ok">פעיל</span>' : '<span class="badge off">מושבת</span>'}</td>
      <td><button class="link" data-edit-user="${u.id}">עריכה</button>
        ${u.id !== state.user.id ? `<button class="btn danger" data-del-user="${u.id}">מחיקה</button>` : ""}</td></tr>`).join("")}</tbody>`;
};

function resetUserForm() {
  const f = $("#user-form");
  f.reset();
  f.id.value = "";
  f.password.required = true;
  $("#user-pw-label").textContent = "סיסמה ראשונית";
  $("#user-form-title").textContent = "הוספת משתמש";
  $("#user-cancel").classList.add("hidden");
  syncUserDepts();
}

function syncUserDepts() {
  $("#user-depts").classList.toggle("hidden", $("#user-form").role.value !== "manager");
}

// ------------------------------------------------------------------ wiring
function init() {
  $("#tabs").addEventListener("click", (e) => {
    if (!e.target.dataset.view) return;
    if (e.target.dataset.view === "projects") state.openProject = null; // the tab always opens the projects list
    show(e.target.dataset.view);
  });
  // Generic in-page links: data-goto="<view>", data-open="<project id>" (outside the projects table).
  document.addEventListener("click", (e) => {
    const go = e.target.closest("[data-goto]");
    if (go) return show(go.dataset.goto);
    const open = e.target.closest("#view-dashboard [data-open]");
    if (open) openProject(+open.dataset.open);
  });

  $("#settings-form").addEventListener("submit", guard(async (e) => {
    e.preventDefault();
    const f = e.target;
    state.settings = await api("/api/settings", { method: "PUT", json: {
      warn_threshold: +f.warn_threshold.value, over_threshold: +f.over_threshold.value, currency: f.currency.value || "₪",
      overhead_pct: +f.overhead_pct.value,
    } });
    toast("ההגדרות נשמרו");
    await loaders.settings();
  }));
  $("#lines-table").addEventListener("change", guard(async (e) => {
    const id = e.target.dataset.lineRate;
    if (!id) return;
    const raw = e.target.value.trim();
    await api(`/api/budget-lines/${id}`, { method: "PUT", json: raw === "" ? { clear_rate: true } : { rate: +raw } });
    toast("המחיר לשעה נשמר");
    await loaders.settings();
  }));
  $("#dept-form").addEventListener("submit", guard(async (e) => {
    e.preventDefault();
    await api("/api/departments", { json: Object.fromEntries(new FormData(e.target)) });
    e.target.reset();
    toast("המחלקה נוספה");
    await loaders.settings();
  }));
  $("#view-settings").addEventListener("click", guard(async (e) => {
    const d = e.target.dataset;
    if (d.delDept && confirm("מחיקת המחלקה תמחק גם את התקציבים שלה בכל הפרויקטים, והעובדים שלה יישארו בלי מחלקה. להמשיך?")) {
      await api(`/api/departments/${d.delDept}`, { method: "DELETE" });
    } else if (d.renameDept) {
      const x = state.depts.find((r) => r.id === +d.renameDept);
      const name = prompt("שם המחלקה", x.name);
      if (!name) return;
      const manager = prompt("מנהל/ת", x.manager) ?? x.manager;
      await api(`/api/departments/${x.id}`, { method: "PUT", json: { name, manager } });
    } else return;
    await loaders.settings();
  }));

  // ---- auth
  const authSubmit = (form, fn) => form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const err = $(".auth-error", form);
    err.textContent = "";
    try { await fn(Object.fromEntries(new FormData(form)), form); } catch (ex) { err.textContent = ex.message; }
  });
  authSubmit($("#login-form"), async (d, f) => {
    const user = await api("/api/auth/login", { json: { username: d.username, password: d.password } });
    f.reset();
    await enterApp(user);
  });
  authSubmit($("#setup-form"), async (d, f) => {
    if (d.password !== d.password2) throw new Error("הסיסמאות אינן תואמות");
    const user = await api("/api/auth/setup", { json: { username: d.username, full_name: d.full_name, password: d.password } });
    f.reset();
    await enterApp(user);
  });
  $("#btn-logout").addEventListener("click", guard(async () => {
    await api("/api/auth/logout", { method: "POST" });
    location.reload();
  }));
  $("#btn-password").addEventListener("click", () => { $("#pw-form").reset(); $(".auth-error", $("#pw-form")).textContent = ""; $("#pw-dialog").showModal(); });
  $("#pw-form").addEventListener("submit", async (e) => {
    if (e.submitter?.value !== "save") return; // cancel closes the dialog
    e.preventDefault();
    const f = e.target, err = $(".auth-error", f);
    if (f.new_password.value !== f.new_password2.value) { err.textContent = "הסיסמאות אינן תואמות"; return; }
    try {
      await api("/api/auth/password", { json: { current_password: f.current_password.value, new_password: f.new_password.value } });
      $("#pw-dialog").close();
      toast("הסיסמה עודכנה");
    } catch (ex) { err.textContent = ex.message; }
  });

  // ---- users
  $("#user-form").role.addEventListener("change", syncUserDepts);
  $("#user-cancel").addEventListener("click", resetUserForm);
  $("#user-form").addEventListener("submit", guard(async (e) => {
    e.preventDefault();
    const f = e.target;
    const body = {
      username: f.username.value.trim(), full_name: f.full_name.value.trim(), role: f.role.value, active: f.active.checked,
      department_ids: $$("#user-depts input:checked").map((i) => +i.value),
      password: f.password.value || null,
    };
    const id = f.id.value;
    await api(id ? `/api/users/${id}` : "/api/users", { method: id ? "PUT" : "POST", json: body });
    toast(id ? "המשתמש עודכן" : "המשתמש נוצר");
    resetUserForm();
    if (+id === state.user.id) {
      state.user = (await api("/api/auth/status")).user;
      applyRoles();
    }
    await loaders.users();
  }));
  $("#users-table").addEventListener("click", guard(async (e) => {
    const { editUser, delUser } = e.target.dataset;
    if (editUser) {
      const u = state.users.find((x) => x.id === +editUser);
      const f = $("#user-form");
      f.id.value = u.id; f.username.value = u.username; f.full_name.value = u.full_name;
      f.role.value = u.role; f.active.checked = !!u.active; f.password.value = ""; f.password.required = false;
      $$("#user-depts input").forEach((i) => (i.checked = u.department_ids.includes(+i.value)));
      $("#user-pw-label").textContent = "סיסמה חדשה (ריק = ללא שינוי)";
      $("#user-form-title").textContent = `עריכת משתמש: ${u.username}`;
      $("#user-cancel").classList.remove("hidden");
      syncUserDepts();
      f.scrollIntoView({ behavior: "smooth" });
    }
    if (delUser && confirm("למחוק את המשתמש?")) {
      await api(`/api/users/${delUser}`, { method: "DELETE" });
      toast("המשתמש נמחק");
      await loaders.users();
    }
  }));

  initProjects();
  initPurchases();
  initEmployees();
  initProjectFiles();
  initCalculator();
  resetUserForm();
  guard(startup)();
}

init();
