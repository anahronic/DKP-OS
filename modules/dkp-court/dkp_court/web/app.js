/* DKP Court web UI — vanilla JS SPA, trilingual (HE/RU/EN) with full RTL.
   The UI is a thin client over /api/v1; every displayed number/citation
   comes from the deterministic engines. */
"use strict";

const I18N = {
  he: {
    dir: "rtl",
    nav_cases: "התיקים שלי", nav_new: "סכסוך חדש", nav_lawyer: "עורך דין AI",
    nav_library: "ספרייה משפטית", nav_evidence: "ראיות", nav_strategy: "אסטרטגיות",
    nav_court: "בית משפט וירטואלי", nav_compare: "השוואת החלטות",
    nav_negotiate: "משא ומתן", nav_appeal: "ערעורים", nav_privacy: "פרטיות",
    new_hint: "תארו את הבעיה בשפתכם. המערכת תזהה את סוג הסכסוך, תציע שאלות מבהירות, עילות אפשריות ואסטרטגיות.",
    fld_title: "כותרת", fld_desc: "תיאור הבעיה", fld_kind: "סוג הראיה",
    fld_content: "תוכן הראיה (טקסט)", fld_trigger: "עילת הבקשה", fld_newdata: "נתונים חדשים",
    btn_create: "צור תיק", btn_analyze: "נתח תיק", btn_search: "חפש",
    btn_addev: "הוסף ראיה", btn_st: "הפק דוח אסטרטגיות", btn_court: "הרץ סימולציה",
    btn_cp: "השווה מערכות", btn_invite: "הזמן צד ב'", btn_accept: "קבל הזמנה",
    btn_decline: "דחה הזמנה", btn_joint: "עובדות מוסכמות/שנויות",
    btn_propose: "הצע הסכם", btn_confirma: "אשר (צד א')", btn_confirmb: "אשר (צד ב')",
    btn_appeal: "הגש בקשה",
    k_contract: "חוזה", k_invoice: "חשבונית", k_receipt: "קבלה",
    k_bank: "מסמך בנקאי", k_photo: "תמונה", k_corr: "התכתבות",
    k_witness: "עדות", k_gov: "מסמך רשמי", k_other: "אחר",
    t_new: "ראיות קבילות חדשות", t_oracle: "סתירת מקורות מדידה",
    t_scope: "חריגה מתחום החלה", t_meas: "פגם בשלמות המדידה",
    footer: "DKP Court v0.1.0 — אינו ייעוץ משפטי; כל תוצאה היא פלט מנוע דטרמיניסטי ואינה פסק דין.",
    sim_disclaimer: "תדירויות התוצאות בסימולציות משקפות את מרחב התרחישים של המודל, ולא הסתברויות מאומתות של תוצאות בבתי משפט אמיתיים.",
    legend: "הבחנה: עובדה מוכחת / טענת צד / נורמה / תוצאת חישוב / הנחה",
    no_case: "אין תיקים. צרו תיק חדש.",
    select_case: "בחרו תיק",
    nav_login: "כניסה", fld_username: "שם משתמש", fld_password: "סיסמה",
    btn_login: "התחברות", btn_register: "הרשמה", btn_logout: "התנתקות",
  },
  ru: {
    dir: "ltr",
    nav_cases: "Мои дела", nav_new: "Новый спор", nav_lawyer: "ИИ-юрист",
    nav_library: "Юридическая библиотека", nav_evidence: "Доказательства",
    nav_strategy: "Стратегии", nav_court: "Виртуальный суд",
    nav_compare: "Сравнение решений", nav_negotiate: "Переговоры",
    nav_appeal: "Апелляции", nav_privacy: "Конфиденциальность",
    new_hint: "Опишите проблему своими словами. Система определит тип спора, задаст уточняющие вопросы, предложит основания требований и стратегии.",
    fld_title: "Заголовок", fld_desc: "Описание проблемы", fld_kind: "Тип доказательства",
    fld_content: "Содержимое (текст)", fld_trigger: "Основание", fld_newdata: "Новые данные",
    btn_create: "Создать дело", btn_analyze: "Проанализировать", btn_search: "Искать",
    btn_addev: "Добавить доказательство", btn_st: "Отчёт стратегий", btn_court: "Запустить симуляцию",
    btn_cp: "Сравнить системы", btn_invite: "Пригласить сторону Б", btn_accept: "Принять",
    btn_decline: "Отклонить", btn_joint: "Согласованные/спорные факты",
    btn_propose: "Предложить соглашение", btn_confirma: "Подтвердить (А)", btn_confirmb: "Подтвердить (Б)",
    btn_appeal: "Подать",
    k_contract: "Договор", k_invoice: "Счёт", k_receipt: "Квитанция",
    k_bank: "Банковский документ", k_photo: "Фото", k_corr: "Переписка",
    k_witness: "Показания свидетеля", k_gov: "Документ госоргана", k_other: "Другое",
    t_new: "Новые допустимые доказательства", t_oracle: "Противоречие источников",
    t_scope: "Нарушение области применимости", t_meas: "Нарушение целостности измерения",
    footer: "DKP Court v0.1.0 — не юридическая консультация; каждый результат — вывод детерминированного движка, а не судебное решение.",
    sim_disclaimer: "Частоты исходов в симуляциях отражают сценарное пространство модели, а НЕ эмпирически подтверждённые вероятности исходов реального суда.",
    legend: "Различаются: установленный факт / утверждение стороны / норма / результат вычисления / допущение",
    no_case: "Дел нет. Создайте новое дело.",
    select_case: "Выберите дело",
    nav_login: "Вход", fld_username: "Имя пользователя", fld_password: "Пароль",
    btn_login: "Войти", btn_register: "Регистрация", btn_logout: "Выйти",
  },
  en: {
    dir: "ltr",
    nav_cases: "My cases", nav_new: "New dispute", nav_lawyer: "AI lawyer",
    nav_library: "Legal library", nav_evidence: "Evidence", nav_strategy: "Strategies",
    nav_court: "Virtual court", nav_compare: "Decision comparison",
    nav_negotiate: "Negotiations", nav_appeal: "Appeals", nav_privacy: "Privacy",
    new_hint: "Describe the problem in your own words. The system identifies the dispute category, asks clarifying questions, proposes causes of action and strategies.",
    fld_title: "Title", fld_desc: "Problem description", fld_kind: "Evidence kind",
    fld_content: "Content (text)", fld_trigger: "Ground", fld_newdata: "New data",
    btn_create: "Create case", btn_analyze: "Analyze", btn_search: "Search",
    btn_addev: "Add evidence", btn_st: "Strategy report", btn_court: "Run simulation",
    btn_cp: "Compare systems", btn_invite: "Invite party B", btn_accept: "Accept",
    btn_decline: "Decline", btn_joint: "Agreed/disputed facts",
    btn_propose: "Propose agreement", btn_confirma: "Confirm (A)", btn_confirmb: "Confirm (B)",
    btn_appeal: "File",
    k_contract: "Contract", k_invoice: "Invoice", k_receipt: "Receipt",
    k_bank: "Bank document", k_photo: "Photo", k_corr: "Correspondence",
    k_witness: "Witness statement", k_gov: "Government document", k_other: "Other",
    t_new: "New admissible evidence", t_oracle: "Oracle inconsistency",
    t_scope: "Scope violation", t_meas: "Measurement integrity challenge",
    footer: "DKP Court v0.1.0 — not legal advice; every result is a deterministic engine output, not a judgment.",
    sim_disclaimer: "Simulation outcome frequencies reflect the model's scenario space, NOT empirically confirmed probabilities of real court outcomes.",
    legend: "Distinguished: established fact / party assertion / norm / computation result / assumption",
    no_case: "No cases yet. Create a new case.",
    select_case: "Select a case",
    nav_login: "Sign in", fld_username: "Username", fld_password: "Password",
    btn_login: "Log in", btn_register: "Register", btn_logout: "Log out",
  },
};

let LANG = "he";
const cases = {};      // case_id -> { title }
let currentCase = null;
let TOKEN = localStorage.getItem("dkpc_token") || "";

async function api(path, opts = {}) {
  const headers = { "Content-Type": "application/json",
                    ...(opts.headers || {}) };
  if (TOKEN) headers["Authorization"] = "Bearer " + TOKEN;
  const res = await fetch("/api/v1" + path, { ...opts, headers });
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { raw: text }; }
  if (!res.ok) {
    if (res.status === 401) { TOKEN = ""; localStorage.removeItem("dkpc_token"); updateAuthUI(); }
    const msg = data && data.detail ? JSON.stringify(data.detail) : res.statusText;
    throw new Error(msg);
  }
  return data;
}

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

function t(key) { return (I18N[LANG] && I18N[LANG][key]) || I18N.en[key] || key; }

function applyI18n() {
  document.documentElement.lang = LANG;
  document.documentElement.dir = I18N[LANG].dir;
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    el.textContent = t(el.getAttribute("data-i18n"));
  });
  $("langsel").value = LANG;
}



function pre(obj) {
  return `<pre class="code">${esc(JSON.stringify(obj, null, 2))}</pre>`;
}

function badge(cls, text) { return `<span class="badge ${cls}">${esc(text)}</span>`; }

function legendBar() {
  const l = t("legend").split("/");
  return `<div class="legend">
    ${badge("fact", l[0])} ${badge("assert", l[1])} ${badge("norm", l[2])}
    ${badge("result", l[3])} ${badge("assum", l[4])}
  </div>`;
}

function refreshCaseSelectors() {
  const ids = Object.keys(cases);
  for (const selId of ["lawyer-case", "ev-case", "st-case", "cs-case", "cp-case", "ng-case", "ap-case"]) {
    const sel = $(selId);
    if (!sel) continue;
    sel.innerHTML = `<option value="">${esc(t("select_case"))}</option>` +
      ids.map((id) => `<option value="${esc(id)}">${esc(cases[id].title)} (${esc(id)})</option>`).join("");
    if (currentCase) sel.value = currentCase;
  }
}

function updateAuthUI() {
  const ind = document.getElementById("auth-indicator");
  const btnL = document.getElementById("btn-logout");
  if (ind) ind.textContent = TOKEN ? "\u2713" : "\u26a0";
  if (btnL) btnL.hidden = !TOKEN;
}

async function doLogin(register) {
  const u = document.getElementById("in-username").value.trim();
  const p = document.getElementById("in-password").value;
  const out = document.getElementById("auth-out");
  try {
    const data = await api("/auth/" + (register ? "register" : "login"), {
      method: "POST",
      body: JSON.stringify({ username: u, password: p }),
    });
    TOKEN = data.session_token;
    localStorage.setItem("dkpc_token", TOKEN);
    updateAuthUI();
    out.innerHTML = "<span style='color:var(--ok)'>✓ " + esc(data.username) + "</span>";
    loadCases();
  } catch (e) {
    out.innerHTML = "<span style='color:var(--bad)'>" + esc(e.message) + "</span>";
  }
}

async function loadCases() {
  if (!TOKEN) { document.getElementById("cases-list").innerHTML =
    "<p class='hint'>" + esc(t("nav_login")) + "…</p>"; return; }
  // case list is reconstructed from localStorage refs + a direct API probe
  const stored = JSON.parse(localStorage.getItem("dkpc_cases") || "{}");
  Object.assign(cases, stored);
  const list = $("cases-list");
  const ids = Object.keys(cases);
  if (!ids.length) {
    list.innerHTML = `<p class="hint">${esc(t("no_case"))}</p>`;
  } else {
    list.innerHTML = ids.map((id) => `
      <div class="card" data-case="${esc(id)}">
        <h3>${esc(cases[id].title)}</h3>
        <div class="meta">${esc(id)} · ${esc(cases[id].category || "")}</div>
      </div>`).join("");
    list.querySelectorAll(".card").forEach((el) => {
      el.onclick = () => {
        currentCase = el.getAttribute("data-case");
        switchView("lawyer");
        $("lawyer-case").value = currentCase;
        analyzeCase();
      };
    });
  }
  refreshCaseSelectors();
}

function rememberCase(id, title, category) {
  cases[id] = { title, category };
  localStorage.setItem("dkpc_cases", JSON.stringify(cases));
  refreshCaseSelectors();
}

function switchView(name) {
  document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
  $("view-" + name).classList.add("active");
  document.querySelectorAll(".tab").forEach((b) =>
    b.classList.toggle("active", b.getAttribute("data-view") === name));
}

// ---------------- create case ----------------
async function createCase() {
  const btn = $("btn-create");
  btn.disabled = true;
  try {
    const data = await api("/cases", {
      method: "POST",
      body: JSON.stringify({ title: $("in-title").value, description: $("in-desc").value }),
    });
    currentCase = data.case_id;
    rememberCase(data.case_id, $("in-title").value || "Case", data.analysis.category);
    const inj = data.screening.injection_risk;
    $("create-out").innerHTML =
      legendBar() +
      `<div class="panel sep-result">
        ${badge("result", data.case_id)}
        ${badge(data.analysis.category_confidence === "classified" ? "ok" : "assert", data.analysis.category)}
        ${inj ? badge("bad", "injection-attempt-detected") : ""}
        <h3>${esc(t("nav_lawyer"))}</h3>
        <div class="sep-fact">${data.analysis.facts.map((f) => `<p>${esc(f)}</p>`).join("")}</div>
        <h3>💬 ${esc(t("fld_newdata"))}</h3>
        <ol>${data.analysis.clarifying_questions.map((q) => `<li>${esc(q)}</li>`).join("")}</ol>
      </div>` + pre(data.analysis);
    loadCases();
  } catch (e) {
    $("create-out").innerHTML = `<div class="panel"><b style="color:var(--bad)">${esc(e.message)}</b></div>`;
  } finally { btn.disabled = false; }
}

// ---------------- analyze ----------------
async function analyzeCase() {
  const id = $("lawyer-case").value;
  if (!id) return;
  currentCase = id;
  const out = $("analyze-out");
  out.innerHTML = "<p class='hint'>…</p>";
  try {
    const data = await api(`/cases/${encodeURIComponent(id)}/analysis`);
    const a = data.analysis;
    const audit = data.citation_audit;
    out.innerHTML = legendBar() +
      `<div class="panel">
        <h3>${badge("result", a.category)} ${badge(a.language, "assum")}</h3>
        <h3>📋 ${esc(t("nav_lawyer"))}</h3>
        <ul>
          <li>${badge("fact", a.amounts_found.join(", ") || "—")} ${badge("assum", a.dates_found.join(", ") || "—")}</li>
        </ul>
        <h3>💬 ${esc(t("btn_analyze"))}</h3>
        <ol>${a.clarifying_questions.map((q) => `<li>${esc(q)}</li>`).join("")}</ol>
        <h3>⚖ ${esc(t("nav_library"))}</h3>
        <div class="sep-norm">
          ${a.possible_claims.map((c) => `
            <p><b>${esc(c.name)}</b> ${c.amount ? badge("result", c.amount + " ₪") : ""}
            <br>${c.elements.map((e) => `${badge("norm", e.doc_uid + " §" + e.article)} ${esc(e.description)}`).join("<br>")}</p>`).join("")}
        </div>
        <h3>🔍 ${esc(t("btn_search"))}</h3>
        <p>${audit.results.map((r) =>
          badge(r.action === "OK" ? "ok" : (r.resolved ? "assert" : "bad"), r.citation + " → " + r.action)).join(" ")}</p>
      </div>`;
  } catch (e) { out.innerHTML = `<p style="color:var(--bad)">${esc(e.message)}</p>`; }
}

// ---------------- library ----------------
async function librarySearch() {
  const q = $("lib-q").value.trim();
  if (!q) return;
  const out = $("lib-out");
  out.innerHTML = "<p class='hint'>…</p>";
  try {
    const stats = await api("/corpus/stats");
    $("lib-stats").innerHTML = `📚 documents: <b>${stats.documents}</b> · laws: <b>${stats.laws}</b> · full texts: <b>${stats.with_full_text}</b> · verified official: <b>${stats.verified_official}</b>`;
    const data = await api(`/corpus/search?q=${encodeURIComponent(q)}`);
    out.innerHTML = data.hits.map((h) => `
      <div class="panel sep-norm">
        <h3>${badge("norm", h.doc_type)} ${esc(h.title)}</h3>
        <p class="hint">${esc(h.doc_uid)} · ${badge(h.validity_status ? "ok" : "assert", h.validity_status || "?")} · ${esc(h.verification_status)}</p>
        ${h.snippet ? `<p>${esc(h.snippet)}</p>` : ""}
        <p><a class="link" onclick="openDoc('${esc(h.doc_uid)}')">${esc(h.source_url)}</a></p>
      </div>`).join("") || `<p class="hint">—</p>`;
  } catch (e) { out.innerHTML = `<p style="color:var(--bad)">${esc(e.message)}</p>`; }
}

async function openDoc(uid) {
  const d = await api(`/corpus/document/${encodeURIComponent(uid)}`);
  const out = $("lib-out");
  out.insertAdjacentHTML("afterbegin",
    `<div class="panel sep-norm"><h3>📄 ${esc(d.title)}</h3>
     ${pre({ doc_uid: d.doc_uid, type: d.doc_type, validity: d.validity_status,
             from: d.validity_start, to: d.validity_end,
             source: d.source_name, sha256: (d.sha256 || "").slice(0, 16) + "…" })}
     ${d.original_text ? `<details><summary>text</summary>${pre(d.original_text.slice(0, 4000))}</details>` : ""}
     </div>`);
}

// ---------------- evidence ----------------
async function addEvidence() {
  const id = $("ev-case").value;
  if (!id) return;
  try {
    const data = await api("/evidence", {
      method: "POST",
      body: JSON.stringify({
        case_id: id, party: "A", kind: $("ev-kind").value,
        title: $("ev-title").value, content_text: $("ev-text").value,
      }),
    });
    $("ev-out").innerHTML = `<div class="panel sep-assert">
      <h3>${badge("assert", data.evidence_id)}</h3>
      <p>SHA-256: <code style="direction:ltr">${esc((data.sha256 || "").slice(0, 32))}…</code></p>
      <p>${badge(data.admissibility === "ADMISSIBLE" ? "ok" : "assert", data.admissibility)}</p>
      <p class="hint">${esc(data.admissibility_reason || "")}</p>
      <p class="hint">${esc(data.hash_scope)}</p></div>`;
  } catch (e) { $("ev-out").innerHTML = `<p style="color:var(--bad)">${esc(e.message)}</p>`; }
}

// ---------------- strategy ----------------
async function strategyReport() {
  const id = $("st-case").value;
  if (!id) return;
  try {
    const data = await api(`/strategy/${encodeURIComponent(id)}`);
    $("st-out").innerHTML = legendBar() +
      `<div class="panel">
        <h3>🎯 ${esc(t("nav_strategy"))} — Pareto: ${data.pareto_frontier.join(", ")}</h3>
        <div class="tablewrap"><table class="tbl">
          <tr><th>#</th><th>${esc(t("btn_st"))}</th><th>outcome</th><th>₪</th><th>cost</th><th>weeks</th><th>risk</th><th>evidence</th><th>settle%</th></tr>
          ${data.strategies.map((s) => `<tr>
            <td>${badge(data.pareto_frontier.includes(s.strategy_id) ? "ok" : "assum", s.strategy_id)}</td>
            <td>${esc(s.name)}</td><td>${s.criteria.expected_legal_outcome}</td>
            <td>${s.criteria.expected_compensation}</td><td>${s.criteria.cost}</td>
            <td>${s.criteria.duration_weeks}</td><td>${s.criteria.risk_of_loss}</td>
            <td>${s.criteria.evidence_burden}</td><td>${s.criteria.settlement_probability}</td>
          </tr>`).join("")}
        </table></div>
        <p class="hint">${esc(data.note)}</p></div>`;
  } catch (e) { $("st-out").innerHTML = `<p style="color:var(--bad)">${esc(e.message)}</p>`; }
}

// ---------------- virtual court ----------------
async function runCourt() {
  const id = $("cs-case").value;
  if (!id) return;
  const n = parseInt($("cs-n").value || "1", 10);
  try {
    const data = await api("/simulation/run", {
      method: "POST", body: JSON.stringify({ case_id: id, n_runs: n }),
    });
    const rows = Object.entries(data.outcome_frequency).map(([k, v]) =>
      `<tr><td>${badge("result", k)}</td><td>${(v * 100).toFixed(0)}%</td></tr>`).join("");
    $("cs-out").innerHTML = legendBar() +
      `<div class="panel sep-result">
        <h3>⚖ ${esc(t("btn_court"))} × ${data.runs}</h3>
        <div class="tablewrap"><table class="tbl"><tr><th>outcome</th><th>freq</th></tr>${rows}</table></div>
        <p class="hint" style="color:var(--warn)">⚠ ${esc(t("sim_disclaimer"))}</p>
      </div>` + pre(data.runs_detail.slice(0, 10));
    const rep = await api(`/dkp-justice/${encodeURIComponent(id)}`);
    $("cs-out").insertAdjacentHTML("beforeend",
      `<div class="panel sep-result"><h3>δίκη DKP Justice</h3>
       ${rep.consequence_vector.domains.map((d) =>
         `<p>${badge(d.triggered ? "result" : "assum", d.domain)} ${esc(d.state)}
          ${d.gap_reason ? `<br><span class="hint">${esc(d.gap_reason)}</span>` : ""}</p>`).join("")}
       <p class="hint">${esc(rep.unit_note || "")}</p></div>`);
  } catch (e) { $("cs-out").innerHTML = `<p style="color:var(--bad)">${esc(e.message)}</p>`; }
}

// ---------------- comparative ----------------
async function compareSystems() {
  const id = $("cp-case").value;
  if (!id) return;
  try {
    const data = await api(`/comparative/${encodeURIComponent(id)}`);
    $("cp-out").innerHTML = legendBar() +
      `<div class="panel">
        <h3>🏛 Legal Court: ${badge(data.legal_court.verdict, "result")}</h3>
        <p>${esc(data.legal_court.reason || "")}</p>
        <h3>δίκη DKP Justice</h3>
        <p>${data.dkp_justice
          ? data.dkp_justice.domains.map((d) => badge(d.triggered ? "result" : "assum",
              d.domain + ":" + d.state)).join(" ")
          : badge("assum", "not computable — see gaps")}</p>
        ${data.dkp_gaps.map((g) => `<p class="hint sep-assert">${esc(g)}</p>`).join("")}
        <h3>📊 dimensions</h3>
        ${Object.entries(data.dimensions).map(([k, v]) =>
          `<p><b>${esc(k)}</b><br><span class="hint">${esc(JSON.stringify(v))}</span></p>`).join("")}
        <h3>⚠ systemic weaknesses</h3>
        ${Object.entries(data.systemic_weaknesses).map(([k, v]) =>
          `<p class="sep-assert"><b>${esc(k)}</b>: ${v.map(esc).join("; ")}</p>`).join("")}
        <p class="hint">${esc(data.neutrality_note)}</p>
      </div>`;
  } catch (e) { $("cp-out").innerHTML = `<p style="color:var(--bad)">${esc(e.message)}</p>`; }
}

// ---------------- negotiations ----------------
async function invite() {
  const id = $("ng-case").value;
  if (!id) return;
  const data = await api("/dispute/invite", {
    method: "POST", body: JSON.stringify({ case_id: id }) });
  $("invite-out").textContent = data.status + " · token: " + data.token;
  $("ng-token").value = data.token;
  loadNegotiation();
}

async function respondInvite(accept) {
  const id = $("ng-case").value;
  if (!id) return;
  const data = await api("/dispute/respond", {
    method: "POST",
    body: JSON.stringify({ case_id: id, token: $("ng-token").value.trim(), accept }) });
  $("ng-out").insertAdjacentHTML("afterbegin",
    `<div class="panel"><h3>${badge(accept ? "ok" : "assert", data.status)}</h3>
     <p class="hint">participation is voluntary; declining is NOT an admission of liability</p></div>`);
  loadNegotiation();
}

async function jointFacts() {
  const id = $("ng-case").value;
  if (!id) return;
  const data = await api(`/dispute/${encodeURIComponent(id)}/joint-facts`);
  const fmt = (list, cls) => list.map((s) =>
    `<li class="sep-${cls}">${badge(cls, s.state)} ${esc(s.text)}</li>`).join("");
  $("ng-out").insertAdjacentHTML("afterbegin",
    `<div class="panel"><h3>🤝 ${esc(t("btn_joint"))}</h3>
     <p><b>✔ agreed</b></p><ul>${fmt(data.agreed_facts, "fact") || "<li>—</li>"}</ul>
     <p><b>✖ disputed</b></p><ul>${fmt(data.disputed_facts, "assert") || "<li>—</li>"}</ul>
     <p><b>? unknown</b></p><ul>${fmt(data.unknown, "assum") || "<li>—</li>"}</ul>
     <p class="hint">${esc(data.method)}</p></div>`);
}

async function proposeSettlement() {
  const id = $("ng-case").value;
  if (!id) return;
  const data = await api("/dispute/settlement/propose", {
    method: "POST",
    body: JSON.stringify({ case_id: id, party: "A", term_ids: ["OPT-schedule"] }) });
  $("ng-out").insertAdjacentHTML("afterbegin",
    `<div class="panel sep-fact"><h3>📜 ${esc(t("btn_propose"))} v${data.version.version}</h3>
     <pre class="code">${esc(data.export)}</pre></div>`);
}

async function confirmSettlement(party) {
  const id = $("ng-case").value;
  if (!id) return;
  const data = await api("/dispute/settlement/confirm", {
    method: "POST", body: JSON.stringify({ case_id: id, party }) });
  $("ng-out").insertAdjacentHTML("afterbegin",
    `<div class="panel"><h3>${data.concluded ? badge("ok", "CONCLUDED") : badge("assert", "pending")}</h3>
     <pre class="code">${esc(data.export)}</pre></div>`);
}

async function loadNegotiation() {
  const id = $("ng-case").value;
  if (!id) return;
  try {
    const data = await api(`/dispute/${encodeURIComponent(id)}/state`);
    const timeline = (data.joint_facts && data.joint_facts.agreed_facts || []);
    $("ng-out").insertAdjacentHTML("afterbegin",
      `<div class="panel"><h3>📋 ${esc(t("nav_negotiate"))}</h3>
       <p class="timeline">${data.negotiation_log.slice(-8).map((l) =>
         `<span class="tl-item"><span class="tl-date">${new Date(l.ts * 1000).toISOString().slice(0, 16).replace("T", " ")}</span>
          <span>${esc(l.actor)} · ${esc(l.action)}</span></span>`).join("")}</p></div>`);
  } catch {}
}

// ---------------- appeals ----------------
async function fileAppeal() {
  const id = $("ap-case").value;
  if (!id) return;
  try {
    const data = await api("/dispute/file", {
      method: "POST",
      body: JSON.stringify({ case_id: id, trigger: $("ap-trigger").value,
                             new_data_summary: $("ap-data").value }) });
    $("ap-out").innerHTML = `<div class="panel sep-result">
      <h3>${badge(data.filed ? "ok" : "assert", data.filed ? "FILED" : "REJECTED")}</h3>
      <p class="hint">${esc(data.note || data.reason || "")}</p>
      ${data.delta ? pre(data.delta) : ""}</div>`;
  } catch (e) { $("ap-out").innerHTML = `<p style="color:var(--bad)">${esc(e.message)}</p>`; }
}

// ---------------- privacy ----------------
async function loadPrivacy() {
  try {
    const m = await api("/system/integration-status");
    $("privacy-body").innerHTML =
      `<div class="panel"><h3>🔐 ${esc(t("nav_privacy"))}</h3>
       <p>${LANG === "ru"
         ? "Данные дел шифруются при хранении (AES-256-GCM, отдельный ключ на каждое дело). По умолчанию обработка локальная и детерминированная — материалы дел не отправляются внешним ИИ-провайдерам без явного разрешения. Журнал доступа фиксирует каждое обращение к материалам дела."
         : LANG === "en"
         ? "Case data is encrypted at rest (AES-256-GCM, per-case derived keys). Processing is local and deterministic by default — case materials are never sent to external AI providers without explicit permission. Every access is journaled."
         : "נתוני התיקים מוצפנים באחסון (AES-256-GCM, מפתח נגזר לכל תיק). העיבוד מקומי ודטרמיניסטי כברירת מחדל — חומרי תיקים אינם נשלחים לספקי AI חיצוניים ללא הרשאה מפורשת. כל גישה נרשמת ביומן."}</p>
       <h3>🔌 integration status</h3>
       ${Object.entries(m).map(([port, s]) =>
         `<p>${badge(s.status === "ACTIVE" ? "ok" : "assert", port)} ${esc(s.status)} — ${esc(s.detail)}</p>`).join("")}
       </div>`;
  } catch (e) { $("privacy-body").innerHTML = `<p style="color:var(--bad)">${esc(e.message)}</p>`; }
}

// ---------------- wiring ----------------
document.addEventListener("DOMContentLoaded", () => {
  LANG = localStorage.getItem("dkpc_lang") || "he";
  applyI18n();
  loadCases();

  $("langsel").onchange = () => {
    LANG = $("langsel").value;
    localStorage.setItem("dkpc_lang", LANG);
    applyI18n();
    loadCases();
  };
  document.querySelectorAll(".tab").forEach((b) => {
    b.onclick = () => {
      switchView(b.getAttribute("data-view"));
      if (b.getAttribute("data-view") === "privacy") loadPrivacy();
    };
  });
  $("btn-login").onclick = () => doLogin(false);
  $("btn-register").onclick = () => doLogin(true);
  $("btn-logout").onclick = async () => {
    try { await api("/auth/logout", { method: "POST" }); } catch {}
    TOKEN = ""; localStorage.removeItem("dkpc_token");
    updateAuthUI();
    document.getElementById("auth-out").textContent = "";
  };
  document.querySelector("#btn-login-tab").onclick = () => switchView("login");
  updateAuthUI();
  $("btn-create").onclick = createCase;
  $("btn-analyze").onclick = analyzeCase;
  $("btn-lib").onclick = librarySearch;
  $("lib-q").addEventListener("keydown", (e) => { if (e.key === "Enter") librarySearch(); });
  $("btn-ev").onclick = addEvidence;
  $("btn-st").onclick = strategyReport;
  $("btn-cs").onclick = runCourt;
  $("btn-cp").onclick = compareSystems;
  $("btn-invite").onclick = invite;
  $("btn-accept").onclick = () => respondInvite(true);
  $("btn-decline").onclick = () => respondInvite(false);
  $("btn-joint").onclick = jointFacts;
  $("btn-propose").onclick = proposeSettlement;
  $("btn-confirm-a").onclick = () => confirmSettlement("A");
  $("btn-confirm-b").onclick = () => confirmSettlement("B");
  $("btn-ap").onclick = fileAppeal;
  window.openDoc = openDoc;
});
