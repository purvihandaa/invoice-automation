"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));
const view = $("#view");
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const inrFmt = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", minimumFractionDigits: 2 });
const inr = (v) => (v === null || v === undefined || v === "" ? "—" : inrFmt.format(Number(v)));
const inrShort = (v) => {
  v = Number(v || 0);
  if (v >= 1e7) return "₹" + (v / 1e7).toFixed(2) + " Cr";
  if (v >= 1e5) return "₹" + (v / 1e5).toFixed(2) + " L";
  return "₹" + Math.round(v).toLocaleString("en-IN");
};
const fmtTime = (iso) => (iso ? new Date(iso).toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) : "—");
const qtyFmt = (q) => (q === null || q === undefined ? "—" : Number(q).toLocaleString("en-IN"));
const ago = (iso) => {
  if (!iso) return "";
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
};

const DLABEL = { APPROVED: "Approved", APPROVED_WITH_NOTES: "Approved with notes", ON_HOLD: "On hold", REJECTED: "Rejected", ERROR: "Failed", RETRY: "Needs retry", RUNNING: "Running", QUEUED: "Queued" };
const STAMP = { APPROVED: "Approved", APPROVED_WITH_NOTES: "Approved", ON_HOLD: "On hold", REJECTED: "Rejected", ERROR: "Failed", RETRY: "Not read" };
const SICON = { pass: "✓", warn: "!", hold: "!", reject: "✕", error: "!", info: "i", skipped: "–", pending: "", running: "" };
const SLABEL = { pass: "Pass", warn: "Note", hold: "Hold", reject: "Reject", info: "Info", error: "Error", skipped: "Skipped", pending: "Pending", running: "Running" };
const DCOLOR = { APPROVED: "var(--pass)", APPROVED_WITH_NOTES: "var(--note)", ON_HOLD: "var(--hold)", REJECTED: "var(--reject)" };
const SHORT = { ingest: "Receive", extract: "Read", normalise: "Identify", validate: "Validate", vendor: "Vendor & bank", duplicate: "Duplicates", match: "PO & GRN match", decide: "Decide", record: "Record" };

let CONFIG = null;
let SAMPLES = [];
let currentStream = null;
let pollTimer = null;

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch (_) {}
    throw new Error(msg);
  }
  return r.json();
}

function toast(msg, err = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (err ? " err" : "");
  t.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.hidden = true), 3400);
}

function effective(r) {
  if (r.status === "queued") return "QUEUED";
  if (r.status === "running") return "RUNNING";
  if (r.review_status === "approved") return "APPROVED";
  if (r.review_status === "rejected") return "REJECTED";
  return r.decision || "QUEUED";
}
function decisionChip(r) {
  const e = effective(r);
  let label = DLABEL[e] || e;
  if (r.review_status === "approved" || r.review_status === "rejected") label += " by reviewer";
  else if (r.decision === "ON_HOLD") label = "On hold, needs review";
  return `<span class="chip d-${e}">${esc(label)}</span>`;
}

// ------------------------------------------------------------------ routing
function route() {
  if (currentStream) { currentStream.close(); currentStream = null; }
  clearInterval(pollTimer);
  const h = location.hash || "#/process";
  const [, page, arg] = h.split("/");
  $$("nav a").forEach((a) => a.classList.toggle("active", a.dataset.nav === (page === "run" ? "dashboard" : page || "process")));
  window.scrollTo(0, 0);
  if (page === "dashboard") return renderDashboard();
  if (page === "review") return renderReview();
  if (page === "master") return renderMaster();
  if (page === "run" && arg) return renderRunPage(arg);
  return renderProcess(arg);
}
window.addEventListener("hashchange", route);

async function refreshBadge() {
  try {
    const s = await api("/api/stats");
    const b = $("#reviewBadge");
    b.textContent = s.pending_review;
    b.hidden = !s.pending_review;
  } catch (_) {}
}

// ------------------------------------------------------------------ process page
const PROC = { showLauncher: false, activeSample: null };

async function renderProcess(runId) {
  const collapsed = runId && !PROC.showLauncher;
  view.innerHTML = `
    <div class="page-head"><div><h1>Process an invoice</h1>
      <p>Drop in a vendor invoice PDF, text or scanned. You'll see each check run, then a payment decision with its reasons.</p></div></div>
    <div id="launcherWrap"></div>
    <div id="workspace"></div>`;
  paintLauncher(collapsed);
  if (runId) mountRun($("#workspace"), runId);
  else $("#workspace").innerHTML = idleWorkspace();
}

function paintLauncher(collapsed) {
  const wrap = $("#launcherWrap");
  if (collapsed) {
    wrap.innerHTML = `<div class="launcher-bar"><button class="btn primary" id="showLauncher"><svg viewBox="0 0 16 16"><path d="M8 3v10M3 8h10"/></svg>Run another invoice</button>
      <span class="muted">Pick a prepared invoice or upload your own.</span><a class="btn ghost small" style="margin-left:auto" href="#/dashboard">All runs</a></div>`;
    $("#showLauncher").onclick = () => { PROC.showLauncher = true; paintLauncher(false); };
    return;
  }
  const group = (kind, title, note) => {
    const items = SAMPLES.filter((s) => s.kind === kind);
    return `<div class="scen-group ${kind}"><h2>${title}<span>${note}</span></h2><div class="scen-list">${items.map((s) => `
      <div class="scen x-${esc(s.expected)} ${PROC.activeSample === s.file ? "active" : ""}">
        <div class="top"><span class="num-id">#${esc(s.file.slice(0, 2))}</span>${decisionChip({ decision: s.expected, status: "completed" })}</div>
        <div class="t">${esc(s.title)}</div>
        <div class="m">${esc(s.vendor)} · <b style="color:var(--ink2)">${inr(s.total)}</b> ${s.scanned ? '<span class="tag">Scanned</span>' : ""}</div>
        <details><summary>What this tests</summary><div class="story">${esc(s.story)}</div></details>
        <div class="go"><button class="btn small primary" data-run="${esc(s.file)}"><svg viewBox="0 0 16 16"><path d="M5 3.5v9l7-4.5z" fill="currentColor" stroke="none"/></svg>Run</button>
          <a class="icon-link" href="/api/samples/${encodeURIComponent(s.file)}/file" target="_blank" rel="noopener" title="Open the PDF">View PDF</a></div>
      </div>`).join("")}</div></div>`;
  };
  wrap.innerHTML = `<div class="launcher">
      <div class="drop" id="drop" tabindex="0" role="button" aria-label="Upload an invoice PDF">
        <span class="drop-icon"><svg viewBox="0 0 24 24"><path d="M12 15V4M7.5 8.5 12 4l4.5 4.5M5 14v5h14v-5" /></svg></span>
        <div><b>Drop a vendor invoice PDF here</b><span class="muted">Text or scanned, up to 20 pages and 15 MB. Or run one of the prepared invoices below.</span></div>
        <span class="btn">Choose file</span>
        <input type="file" id="file" accept="application/pdf,.pdf" hidden />
      </div>
      <div class="scenarios">${group("happy", "Happy path", "should be paid")}${group("edge", "Edge cases", "should be stopped or flagged")}</div>
    </div>`;
  const drop = $("#drop"), file = $("#file");
  drop.onclick = () => file.click();
  drop.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); file.click(); } };
  file.onchange = () => file.files[0] && upload(file.files[0]);
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add("over"); };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove("over"); const f = e.dataTransfer.files[0]; if (f) upload(f); };
  $$("[data-run]", wrap).forEach((b) => (b.onclick = () => runSample(b.dataset.run, b)));
}

const HOW = {
  ingest: "PDF accepted and stored",
  extract: "Vision model reads every page, cites values",
  normalise: "Dates, numbers, vendor resolved",
  validate: "Arithmetic, GST, required fields",
  vendor: "Vendor status, GSTIN, bank account",
  duplicate: "Same invoice seen before?",
  match: "3-way match: PO, receipt, billed so far",
  decide: "Fixed policy turns findings into a decision",
  record: "Routed to a queue with a next step",
};
function idleWorkspace() {
  const steps = (CONFIG?.stages || []).map((s, i) => `<div class="how-step ${s.key === "extract" ? "ai" : ""}"><div class="n">${i + 1}</div>
    <b>${esc(SHORT[s.key] || s.title)}</b><span>${esc(HOW[s.key] || "")}</span></div>`).join("");
  return `<div class="ws how"><div class="eyebrow">How each invoice is processed</div>
    <h2 style="margin-top:4px">Nine stages, run live. Only the reading step uses AI. The rules decide.</h2>
    <div class="how-grid">${steps}</div>
    <div class="how-foot"><span><i class="ai"></i>AI model</span><span><i></i>Deterministic rules</span><span>Run an invoice above to watch it happen.</span></div></div>`;
}

async function runSample(name, btn) {
  if (btn) btn.disabled = true;
  try {
    const { id } = await api(`/api/runs/sample/${encodeURIComponent(name)}`, { method: "POST" });
    PROC.activeSample = name;
    startWatching(id);
  } catch (e) { toast(e.message, true); if (btn) btn.disabled = false; }
}

async function upload(f) {
  if (!/\.pdf$/i.test(f.name) && f.type !== "application/pdf") return toast("That file isn't a PDF. Choose a PDF invoice.", true);
  const fd = new FormData();
  fd.append("file", f);
  try {
    const { id } = await api("/api/runs", { method: "POST", body: fd });
    PROC.activeSample = null;
    startWatching(id);
  } catch (e) { toast(e.message, true); }
}

function startWatching(id) {
  PROC.showLauncher = false;
  history.replaceState(null, "", `#/process/${id}`);
  paintLauncher(true);
  mountRun($("#workspace"), id);
  $("#workspace").scrollIntoView({ behavior: "smooth", block: "start" });
}

// ------------------------------------------------------------------ run workspace
const UI = {}; // per-run UI state

function mountRun(host, id) {
  const st = (UI[id] = UI[id] || { open: new Set(), tab: "pipeline", autoOpen: true, verdictKey: null, sawRunning: false });
  st.verdictKey = null;
  host.innerHTML = `<div class="ws" data-run-id="${esc(id)}">
      <div class="ws-head"><div id="wsHead"><div class="ws-title">Loading run…</div></div><div class="stamp-slot" id="stampSlot"></div></div>
      <div class="rail" id="rail"></div>
      <div class="ws-body">
        <div class="doc"><div class="doc-inner">
          <div class="doc-bar"><span>Invoice as received</span><a href="/api/runs/${encodeURIComponent(id)}/file" target="_blank" rel="noopener">Open in new tab</a></div>
          <div class="pages" id="docPages"><div class="empty"><p>Loading the invoice…</p></div></div>
        </div></div>
        <div class="side"><div id="verdictBox"></div><div class="tabs" role="tablist" id="tabs"></div><div class="tab-body" id="tabBody"></div></div>
      </div></div>`;
  loadPages(host, id);
  watchRun(id, host);
}

async function loadPages(host, id) {
  const box = $("#docPages", host);
  try {
    const { pages } = await api(`/api/runs/${encodeURIComponent(id)}/pages`);
    if (!pages) throw new Error("no pages");
    box.innerHTML = Array.from({ length: pages }, (_, i) =>
      `<img src="/api/runs/${encodeURIComponent(id)}/pages/${i + 1}.png" alt="Invoice page ${i + 1} of ${pages}" loading="${i ? "lazy" : "eager"}" />`).join("");
  } catch (_) {
    box.innerHTML = `<iframe src="/api/runs/${encodeURIComponent(id)}/file#view=FitH" title="Invoice PDF"></iframe>`;
  }
}

function watchRun(id, host) {
  if (currentStream) currentStream.close();
  const es = new EventSource(`/api/runs/${id}/stream`);
  currentStream = es;
  es.onmessage = (ev) => updateRun(host, JSON.parse(ev.data));
  es.addEventListener("end", () => { es.close(); refreshBadge(); });
  es.onerror = async () => {
    es.close();
    try { updateRun(host, await api(`/api/runs/${id}`)); }
    catch (e) { host.innerHTML = `<div class="ws"><div class="empty"><h2>Run not found</h2><p>${esc(e.message)}</p></div></div>`; }
  };
}

function updateRun(host, run) {
  const ws = $(".ws", host);
  if (!ws || ws.dataset.runId !== run.id) return;
  const st = UI[run.id];
  const running = run.status === "running" || run.status === "queued";
  if (running) { st.sawRunning = true; st.t0 = st.t0 || Date.now(); }
  const prevStatus = st.stageStatus || {};
  st.justDone = new Set(run.stages.filter((s) => prevStatus[s.key] === "running" && s.status !== "running").map((s) => s.key));
  st.stageStatus = Object.fromEntries(run.stages.map((s) => [s.key, s.status]));
  if (run.status === "completed" && st.autoOpen) {
    run.stages.forEach((s) => { if (["warn", "hold", "reject"].includes(s.status) && s.key !== "decide") st.open.add(s.key); });
    st.autoOpen = false;
  }
  $("#wsHead", host).innerHTML = headHTML(run);
  $("#rail", host).innerHTML = run.stages.map((s, i) => `<button class="rail-step ${s.status}" data-goto="${s.key}" title="${esc(s.title)}: ${esc(SLABEL[s.status] || s.status)}">
      <i>${railIcon(s.status, i)}</i><span>${esc(SHORT[s.key] || s.title)}</span><small>${s.duration_ms != null ? (s.duration_ms / 1000).toFixed(1) + "s" : s.status === "running" ? "…" : ""}</small></button>`).join("");
  tickTimer(host, st, running);
  $$("[data-goto]", host).forEach((b) => (b.onclick = () => {
    st.tab = "pipeline"; st.open.add(b.dataset.goto); paintTabs(host, run);
    $(`[data-stage-row="${b.dataset.goto}"]`, host)?.scrollIntoView({ behavior: "smooth", block: "center" });
  }));

  if (running) $("#stampSlot", host).innerHTML = stampHTML(run, false);
  const vkey = JSON.stringify([run.status, run.decision, run.review_status, run.reviewed_at, run.summary]);
  if (vkey !== st.verdictKey) {
    const fresh = st.verdictKey !== null || st.sawRunning;
    st.verdictKey = vkey;
    $("#stampSlot", host).innerHTML = stampHTML(run, fresh && !running);
    $("#verdictBox", host).innerHTML = verdictHTML(run);
    wireReview(host, run);
    const retry = $("#retryBtn", host);
    if (retry) retry.onclick = async () => {
      retry.disabled = true;
      try {
        await api(`/api/runs/${run.id}/retry`, { method: "POST" });
        st.autoOpen = true; st.sawRunning = true; st.t0 = null;
        watchRun(run.id, host);
      } catch (e) { retry.disabled = false; toast(e.message, true); }
    };
  }
  paintTabs(host, run);
}

const ICON = {
  pass: '<svg viewBox="0 0 16 16"><path d="M3.5 8.5l3 3 6-7"/></svg>',
  info: '<svg viewBox="0 0 16 16"><path d="M3.5 8.5l3 3 6-7"/></svg>',
  warn: '<svg viewBox="0 0 16 16"><path d="M8 3.5v5.5M8 12.2v.3"/></svg>',
  hold: '<svg viewBox="0 0 16 16"><path d="M6 4v8M10 4v8"/></svg>',
  reject: '<svg viewBox="0 0 16 16"><path d="M4.5 4.5l7 7M11.5 4.5l-7 7"/></svg>',
  error: '<svg viewBox="0 0 16 16"><path d="M8 3.5v5.5M8 12.2v.3"/></svg>',
  skipped: '<svg viewBox="0 0 16 16"><path d="M4.5 8h7"/></svg>',
};
function railIcon(status, i) { return ICON[status] || String(i + 1); }

function tickTimer(host, st, running) {
  clearInterval(st.timer);
  st.timer = null;
  if (!running) return;
  const paint = () => {
    const el = $(".elapsed", host);
    if (!el || !document.body.contains(el)) { clearInterval(st.timer); return; }
    el.textContent = ((Date.now() - st.t0) / 1000).toFixed(1) + " s";
  };
  paint();
  st.timer = setInterval(paint, 100);
}

function headHTML(run) {
  const n = run.result?.normalised;
  const dur = run.duration_ms ? (run.duration_ms / 1000).toFixed(1) + " s" : run.status === "queued" ? "waiting for the previous invoice" : run.status === "running" ? "running" : "";
  const facts = [
    ["Vendor", run.vendor_name || n?.vendor_name_on_invoice],
    ["Invoice", run.invoice_number],
    ["Amount", run.total != null ? inr(run.total) : null],
    ["PO", run.po_number ? run.po_number + (run.po_inferred ? " (inferred)" : "") : n?.po_number ? n.po_number + " (printed)" : run.status === "completed" ? "None on invoice" : null],
  ].filter(([, v]) => v);
  const live = run.status === "running" || run.status === "queued";
  return `<div class="ws-title">${esc(run.filename)}${live ? `<span class="live-dot">${run.status === "queued" ? "Queued" : "Live"}</span>` : ""}</div>
    ${facts.length ? `<div class="ws-facts">${facts.map(([k, v]) => `<div class="${k === "Amount" ? "big" : ""}"><span>${k}</span><b>${esc(v)}</b></div>`).join("")}</div>` : ""}
    <div class="ws-meta">Run <span class="mono">${esc(run.id)}</span>, received ${fmtTime(run.created_at)}${dur ? `, ${esc(dur)}` : ""}${run.extraction_method ? `. Read by ${esc(run.extraction_method.replace(/^pages \| /, ""))}` : ""}</div>`;
}

function stampHTML(run, fresh) {
  if (run.status === "running" || run.status === "queued") {
    const cur = run.stages.find((s) => s.status === "running");
    const done = run.stages.filter((s) => !["pending", "running"].includes(s.status)).length;
    return `<div class="working"><span class="spinner"></span><span>${run.status === "queued" ? "Queued" : esc(cur ? cur.title : "Starting")}…<span class="sub-line">Stage ${Math.min(done + 1, run.stages.length)} of ${run.stages.length}</span></span><span class="elapsed"></span></div>`;
  }
  let d = run.decision || "ERROR";
  let small = d === "APPROVED_WITH_NOTES" ? "with notes" : d === "ON_HOLD" ? "needs review" : d === "APPROVED" ? "for payment" : d === "RETRY" ? "retry extraction" : "";
  if (run.review_status === "approved") { d = "APPROVED"; small = "by reviewer"; }
  if (run.review_status === "rejected") { d = "REJECTED"; small = "by reviewer"; }
  return `<div class="stamp d-${d}${fresh ? " fresh" : ""}" role="img" aria-label="${esc(STAMP[d] + " " + small)}"><span class="word">${esc(STAMP[d] || d)}</span>${small ? `<span class="small">${esc(small)}</span>` : ""}</div>`;
}

const REVIEW_LABELS = {
  vendor_name: "Supplier name", vendor_gstin: "Supplier GSTIN", buyer_gstin: "Buyer GSTIN",
  invoice_number: "Invoice number", invoice_date: "Invoice date", po_reference: "Printed PO reference",
  currency: "Currency", subtotal: "Subtotal", total: "Invoice total", balance_due: "Balance due",
  bank_account_no: "Account number", bank_ifsc: "IFSC", bank_name: "Bank name",
  tax_inclusive: "Line prices include GST"
};
const REVIEW_AMOUNTS = new Set(["subtotal", "total", "balance_due"]);

function correctionFields(fields) {
  const inputs = Object.entries(REVIEW_LABELS).map(([key, label]) => {
    const value = fields[key];
    const control = key === "tax_inclusive"
      ? `<select data-correction="${key}">${[["", "Unknown"], ["true", "Yes"], ["false", "No"]]
          .map(([v, text]) => `<option value="${v}" ${String(value ?? "") === v ? "selected" : ""}>${text}</option>`).join("")}</select>`
      : `<input data-correction="${key}" value="${esc(value ?? "")}" ${REVIEW_AMOUNTS.has(key) ? 'type="number" step="any"' : ""} />`;
    return `<label>${label}${control}</label>`;
  }).join("");
  return `<div class="review-grid">${inputs}</div>
    <label>Invoice lines (JSON)<textarea data-correction="lines" rows="7">${esc(JSON.stringify(fields.lines, null, 2))}</textarea></label>
    <label>Taxes (JSON)<textarea data-correction="taxes" rows="4">${esc(JSON.stringify(fields.taxes, null, 2))}</textarea></label>`;
}

function verdictHTML(run) {
  if (run.status === "running" || run.status === "queued") return "";
  const d = run.decision || "ERROR";
  let shown = d, title = { APPROVED: "Approved for payment", APPROVED_WITH_NOTES: "Approved for payment, with notes", ON_HOLD: "On hold until someone reviews it", REJECTED: "Rejected, do not pay", RETRY: "The invoice couldn't be read yet", ERROR: "Processing failed" }[d] || d;
  let sum = run.summary || run.error || "";
  if (run.review_status === "approved") { shown = "APPROVED"; title = "Approved after review"; sum = run.result?.review_result?.decision?.summary || sum; }
  if (run.review_status === "rejected") { shown = "REJECTED"; title = "Rejected by reviewer"; sum = "Originally held: " + sum; }

  const findings = (run.result?.review_result?.findings || run.result?.findings || []).filter((f) => ["warn", "hold", "reject"].includes(f.status));
  const reasons = findings.length && !run.review_status?.match(/approved|rejected/)
    ? `<ul class="reasons">${findings.map((f) => `<li><span class="chip s-${f.status}">${SLABEL[f.status]}</span><span><b>${esc(f.title)}.</b> ${esc(f.message)}</span></li>`).join("")}</ul>` : "";
  const route = run.queue && !run.review_status?.match(/approved|rejected/)
    ? `<dl class="route"><dt>Goes to</dt><dd class="queue">${esc(run.queue)}</dd><dt>Next step</dt><dd>${esc(run.next_action)}</dd></dl>` : "";
  const reviewed = run.review_status && run.review_status !== "pending"
    ? `<div class="reviewed">${run.review_status === "approved" ? "Approved" : "Rejected"} by reviewer, ${fmtTime(run.reviewed_at)}${run.review_note ? `: “${esc(run.review_note)}”` : ""}</div>` : "";
  const retry = d === "RETRY" ? `<div style="margin-top:12px"><button class="btn small primary" id="retryBtn">Retry extraction</button></div>` : "";

  const extraction = run.result?.reviewed_extraction || run.result?.extracted;
  const pendingReview = d === "ON_HOLD" && run.review_status === "pending";
  const preview = run.source === "preview";
  const edit = run.status === "completed" && extraction?.fields && !pendingReview
    ? `<div class="review"><details><summary>Edit values and rerun</summary>
      <p>Runs the checks in a preview using your corrections.</p>
      ${correctionFields(extraction.fields)}
      <button class="btn primary" id="rerunBtn">Rerun checks</button>
      </details></div>` : "";
  return `<div class="verdict d-${shown}">
      <h2><span class="v-icon">${{ APPROVED: "✓", APPROVED_WITH_NOTES: "✓", ON_HOLD: "❚❚", REJECTED: "✕" }[shown] || "!"}</span>${esc(preview ? `Preview · ${shown.replaceAll("_", " ").toLowerCase()}` : title)}</h2>
      ${preview ? `<p>Preview only. <a href="#/run/${encodeURIComponent(run.result?.original_run_id || "")}">Open original run</a></p>` : ""}
      <div class="sum">${esc(sum)}</div>
      ${reasons}${preview ? "" : route}${reviewed}${retry}
    </div>${pendingReview ? reviewHTML(run) : edit}`;
}

function reviewHTML(run) {
  const match = run.result?.review_result?.match || run.result?.match;
  const extraction = run.result?.reviewed_extraction || run.result?.extracted;
  const fields = extraction?.fields;
  const issueChecks = (extraction?.reading_issues || []).filter((key) => {
    const value = key.split(".").reduce((item, part) => item?.[part], fields);
    return value != null && value !== "" && (!Array.isArray(value) || value.length > 0);
  }).map((key) => `<label><input type="checkbox" value="${esc(key)}" data-verified-field />
    I checked ${esc(REVIEW_LABELS[key] || key)} against the PDF</label>`).join("");
  const candidates = match?.candidates || [];
  const poSelect = candidates.length ? `<label>Confirm the PO <select id="reviewPO">
    <option value="">Choose a candidate</option>${candidates.map((p) =>
      `<option value="${esc(p.po_number)}" ${match.inferred && match.po_number === p.po_number ? "selected" : ""}>
      ${esc(p.po_number)}, ${Math.round(p.score * 100)}% match</option>`).join("")}</select></label>` : "";
  const confirmed = run.result?.review_result?.confirmed_lines || {};
  const lineControls = (match?.lines || []).filter((l) => l.candidates?.length).map((l) =>
    `<label>${esc(l.invoice_desc)} <select data-review-line="${l.invoice_line}">
      <option value="">Choose a PO line</option>
      ${l.candidates.map((c) => `<option value="${c.line_no}" ${confirmed[l.invoice_line] === c.line_no ? "selected" : ""}>
        Line ${c.line_no}, ${esc(c.description)} (${Math.round(c.score * 100)}%)</option>`).join("")}
    </select></label>`).join("");
  return `<div class="review">
      <h3>Your review</h3>
      <p>Approving re-runs every check with your input. It only posts if the checks then pass.</p>
      ${poSelect || lineControls ? `<div class="review-grid" style="margin:0 0 12px">${poSelect}${lineControls}</div>` : ""}
      ${issueChecks ? `<div class="review-checks">${issueChecks}</div>` : ""}
      <div class="review-row" style="margin-top:10px">
        <label>Reviewer note<input id="reviewNote" placeholder="What did you check?" /></label>
        <button class="btn approve" id="approveBtn">Recheck and approve</button>
        <button class="btn danger" id="rejectBtn">Reject</button>
      </div>
      ${fields ? `<details><summary>Correct the extracted values</summary>
        <p class="muted" style="font-size:12.5px;margin-top:8px">Type each value as printed on the invoice on the left.</p>
        ${correctionFields(fields)}
        <button class="btn primary" id="rerunBtn">Rerun as preview</button></details>` : ""}
    </div>`;
}

function readCorrections(host, original) {
  const corrections = {};
  for (const input of $$("[data-correction]", host)) {
    const key = input.dataset.correction;
    const raw = input.value.trim();
    let value = raw || null;
    if (key === "lines" || key === "taxes") {
      try { value = JSON.parse(raw); } catch (_) { throw new Error(`${key === "lines" ? "Invoice lines" : "Taxes"} isn't valid JSON`); }
    }
    else if (raw && REVIEW_AMOUNTS.has(key)) value = Number(raw);
    else if (raw && key === "tax_inclusive") value = raw === "true";
    if (JSON.stringify(value) !== JSON.stringify(original[key])) corrections[key] = value;
  }
  return corrections;
}

function wireReview(host, run) {
  const go = async (action) => {
    const note = ($("#reviewNote", host)?.value || "").trim();
    if (action === "approve" && note.length < 3) { toast("Add a short note saying what you checked", true); $("#reviewNote", host)?.focus(); return; }
    try {
      let corrections = {};
      const lineChoices = {};
      let po = $("#reviewPO", host)?.value || null;
      if (action === "approve") {
        const original = (run.result.reviewed_extraction || run.result.extracted).fields;
        corrections = readCorrections(host, original);
        if ((corrections.po_reference ?? original?.po_reference)) po = null;
        if (!("lines" in corrections || "po_reference" in corrections)) {
          for (const select of $$("[data-review-line]", host)) {
            if (select.value) lineChoices[select.dataset.reviewLine] = Number(select.value);
          }
        }
      }
      const verifiedFields = action === "approve" ? $$("[data-verified-field]:checked", host).map((i) => i.value) : [];
      const result = await api(`/api/runs/${run.id}/review`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, note, corrections, po_number: po, line_choices: lineChoices, verified_fields: verifiedFields })
      });
      toast(result.review_status === "approved" ? "Approved and posted to the ledger"
        : result.review_status === "rejected" ? "Rejected" : "Still on hold after the recheck");
      const fresh = await api(`/api/runs/${run.id}`);
      UI[run.id].sawRunning = true;
      updateRun(host, fresh);
      refreshBadge();
    } catch (e) { toast(e.message, true); }
  };
  const rerun = $("#rerunBtn", host);
  if (rerun) rerun.onclick = async () => {
    rerun.disabled = true;
    try {
      const original = (run.result.reviewed_extraction || run.result.extracted).fields;
      const corrections = readCorrections(host, original);
      const verifiedFields = $$("[data-verified-field]:checked", host).map((input) => input.value);
      const { id } = await api(`/api/runs/${run.id}/rerun`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ corrections, verified_fields: verifiedFields })
      });
      location.hash = `#/run/${id}`;
    } catch (e) {
      toast(e.message, true);
      rerun.disabled = false;
    }
  };
  const a = $("#approveBtn", host), r = $("#rejectBtn", host);
  if (a) a.onclick = () => go("approve");
  if (r) r.onclick = () => go("reject");
}

// ------------------------------------------------------------------ tabs
const TABS = [["pipeline", "Checks"], ["fields", "Extracted fields"], ["sources", "Page text"]];

function paintTabs(host, run) {
  const st = UI[run.id];
  const tabs = $("#tabs", host);
  tabs.innerHTML = TABS.map(([k, l]) => `<button role="tab" aria-selected="${st.tab === k}" data-tab="${k}" class="${st.tab === k ? "active" : ""}">${l}</button>`).join("");
  $$("[data-tab]", tabs).forEach((b) => (b.onclick = () => { st.tab = b.dataset.tab; paintTabs(host, run); }));
  const body = $("#tabBody", host);
  body.innerHTML = tabBody(run, st);
  $$("[data-stage]", body).forEach((el) => (el.onclick = () => {
    const k = el.dataset.stage;
    st.open.has(k) ? st.open.delete(k) : st.open.add(k);
    paintTabs(host, run);
  }));
}

function extraction(run) {
  return run.result?.reviewed_extraction || run.result?.extracted || run.stages.find((s) => s.key === "extract")?.data;
}

function tabBody(run, st) {
  if (st.tab === "fields") {
    const ex = extraction(run);
    if (!ex) return `<div class="empty"><p>Fields appear here once the invoice has been read.</p></div>`;
    const rawText = run.stages.find((s) => s.key === "extract")?.data?.raw_text || ex.raw_text || "";
    return fieldsTable(ex, rawText, run.id);
  }
  if (st.tab === "sources") {
    const d = run.stages.find((s) => s.key === "extract")?.data;
    if (!d) return `<div class="empty"><p>Page text appears here once the invoice has been read.</p></div>`;
    const srcs = (d.hint_sources || []).map((s, i) => `page ${i + 1}: ${s === "embedded" ? "embedded text" : s === "ocr" ? "local OCR" : "image only"}`).join(", ");
    return `<p class="legend-line">This is the text the model received alongside each page image (${esc(srcs)}). The model reads the image; this text is a hint and a cross-check.</p><pre class="raw">${esc(d.raw_text || "")}</pre>`;
  }
  return `<ol class="log">${run.stages.map((s) => stageRow(s, st)).join("")}</ol>`;
}

function stageRow(s, st) {
  const open = st.open.has(s.key) && s.data;
  const pop = st.justDone?.has(s.key) ? " just-done" : "";
  const dur = s.duration_ms != null ? (s.duration_ms / 1000).toFixed(2) + " s" : "";
  const summary = s.summary || (s.status === "pending" ? "Waiting" : s.status === "running" ? "Working…" : "");
  return `<li class="stage ${s.status}${open ? " open" : ""}${pop}" data-stage-row="${s.key}">
    <button class="stage-top" data-stage="${s.key}" ${s.data ? "" : "disabled"} aria-expanded="${!!open}">
      <span class="mark">${SICON[s.status] ?? ""}</span>
      <span class="stage-title">${esc(s.title)}${["warn", "hold", "reject", "error"].includes(s.status) ? `<span class="chip s-${s.status}">${SLABEL[s.status]}</span>` : ""}</span>
      <span class="stage-dur">${dur}</span>
      ${s.data ? '<span class="caret"></span>' : "<span></span>"}
    </button>
    <div class="stage-sum">${esc(summary)}</div>
    ${open ? `<div class="stage-detail">${stageDetail(s)}</div>` : ""}</li>`;
}

function findingsList(fs) {
  if (!fs?.length) return "";
  return `<ul class="findings">${fs.map((f) => `<li class="finding"><span><span class="chip s-${f.status}">${SLABEL[f.status]}</span></span>
    <span class="ft">${esc(f.title)}</span><span>${esc(f.message)}</span></li>`).join("")}</ul>`;
}

// --- field-level verification: what backs each extracted value?
const normText = (s) => String(s ?? "").toLowerCase().replace(/[\s,₹]/g, "");
function numberForms(n) {
  const v = Number(n);
  const forms = new Set([v.toFixed(2), String(v)]);
  if (Number.isInteger(v)) forms.add(String(v));
  return [...forms];
}
function inText(value, hay) {
  if (value === null || value === undefined || value === "" || !hay) return false;
  if (typeof value === "number") return numberForms(value).some((f) => hay.includes(f));
  const needle = normText(value);
  return needle.length >= 3 && hay.includes(needle);
}
function fieldCheck(key, value, ex, hay, textKind) {
  if (value === null || value === undefined || value === "") return `<span class="check none">Not on invoice</span>`;
  const issues = new Set(ex.reading_issues || []);
  if (issues.has(key)) return `<span class="check flag">Needs a human check</span>`;
  const cite = (ex.evidence || []).find((e) => e.field === key);
  const found = inText(value, hay);
  if (cite && found) return `<span class="check ok" title="Cited on page ${cite.page}: “${esc(cite.text)}”">Cited p.${cite.page}, matches ${textKind}</span>`;
  if (found) return `<span class="check ok">Matches ${textKind}</span>`;
  if (cite) return `<span class="check cited" title="“${esc(cite.text)}”">Cited p.${cite.page}, image only</span>`;
  return `<span class="check flag">No citation</span>`;
}

function fieldsTable(ex, rawText, runId) {
  const f = ex.fields || {};
  const hay = normText(rawText);
  const kinds = new Set(ex.hint_sources || []);
  const textKind = kinds.has("ocr") && !kinds.has("embedded") ? "OCR text" : "text layer";
  const keys = Object.keys(REVIEW_LABELS).filter((k) => k in f);
  let counted = 0, backed = 0;
  const rows = keys.map((k) => {
    const v = f[k];
    const shown = typeof v === "boolean" ? (v ? "Yes" : "No") : REVIEW_AMOUNTS.has(k) && v != null ? inr(v) : v;
    const check = typeof v === "boolean" ? `<span class="check none">Read from layout</span>` : fieldCheck(k, v, ex, hay, textKind);
    if (v != null && v !== "" && typeof v !== "boolean") { counted++; if (check.includes("check ok")) backed++; }
    return `<tr><td>${esc(REVIEW_LABELS[k])}</td><td class="val ${k.includes("gstin") || k === "bank_account_no" || k === "bank_ifsc" ? "mono" : ""}">${esc(shown ?? "—")}</td><td>${check}</td></tr>`;
  }).join("");
  const lines = (f.lines || []).map((l, i) => {
    const key = `lines.${i}`;
    const issues = new Set(ex.reading_issues || []);
    const cite = (ex.evidence || []).find((e) => e.field === key);
    const amountFound = l.amount != null && inText(l.amount, hay);
    counted++; if (amountFound && !issues.has(key)) backed++;
    const check = issues.has(key) ? `<span class="check flag">Needs a human check</span>`
      : amountFound ? `<span class="check ok">${cite ? `Cited p.${cite.page}, ` : ""}amount in ${textKind}</span>`
      : cite ? `<span class="check cited">Cited p.${cite.page}, image only</span>` : `<span class="check flag">No citation</span>`;
    return `<tr><td class="mono">${esc(l.item_code || "—")}</td><td>${esc(l.description ?? "—")}</td><td class="num">${qtyFmt(l.qty)}</td><td class="num">${inr(l.unit_price)}</td><td class="num">${inr(l.amount)}</td><td>${check}</td></tr>`;
  }).join("");
  const gst = (ex.gstins || []).map((g) => `${g.value} ${g.valid ? "(checksum valid)" : `(invalid: ${g.reason || "checksum"})`}${g.repaired ? ", repaired from " + g.raw : ""}`).join("; ");
  const flagged = (ex.reading_issues || []).length;
  return `${(ex.notes || []).map((n) => `<div class="note">${esc(n)}</div>`).join("")}
    <p class="legend-line"><b>${backed} of ${counted}</b> values are confirmed by the page's ${textKind}${flagged ? `, <b>${flagged}</b> need a human check` : ""}. A value counts as confirmed when the model cited where it read it and the same value appears in the ${textKind}. Arithmetic, GSTIN checksums and the PO match are checked separately in the Checks tab.</p>
    <div class="tbl-wrap"><table class="fields"><tr><th>Field</th><th>Value read</th><th>Backed by</th></tr>${rows}</table></div>
    ${gst ? `<p class="legend-line">GSTINs: <span class="mono">${esc(gst)}</span></p>` : ""}
    <div class="sec"><h3>Line items</h3><div class="tbl-wrap"><table><tr><th>Code</th><th>Description</th><th class="num">Qty</th><th class="num">Rate</th><th class="num">Amount</th><th>Backed by</th></tr>${lines}</table></div></div>
    ${(ex.taxes || []).length ? `<div class="sec"><h3>Taxes</h3><div class="tbl-wrap"><table><tr><th>Type</th><th class="num">Rate</th><th class="num">Amount</th></tr>
      ${ex.taxes.map((t) => `<tr><td>${esc(t.type)}</td><td class="num">${t.rate != null ? t.rate + "%" : "—"}</td><td class="num">${inr(t.amount)}</td></tr>`).join("")}</table></div></div>` : ""}`;
}

function stageDetail(s) {
  const d = s.data || {};
  switch (s.key) {
    case "ingest": return `<div class="kv"><div><div class="k">File size</div><div class="v">${(d.bytes / 1024).toFixed(1)} KB</div></div></div>`;
    case "extract": {
      const issues = d.reading_issues || [];
      return `<div class="kv">
        <div><div class="k">Read by</div><div class="v">${esc(d.provider)} (${esc(d.model)})</div></div>
        <div><div class="k">Pages</div><div class="v">${d.pages} (${esc((d.hint_sources || []).join(", "))})</div></div>
        <div><div class="k">Line items</div><div class="v">${(d.lines || []).length}</div></div>
        <div><div class="k">Total read</div><div class="v">${inr(d.total)}</div></div>
        <div><div class="k">Values without a citation</div><div class="v">${issues.length ? esc(issues.join(", ")) : "None"}</div></div></div>
        <p class="legend-line">See the Extracted fields tab for each value and what backs it.</p>`;
    }
    case "normalise": {
      const v = d.vendor || {};
      const rows = [
        ["Vendor", d.vendor_id ? `${d.vendor_name} (${d.vendor_id})` : `${d.vendor_name_on_invoice}, not in master`],
        ["Matched by", v.matched_by || "—"], ["Name similarity", v.name_match ? `${v.name_score}% to ${v.name_match}` : "—"],
        ["Seller GSTIN", v.seller_gstin || "—"], ["Our GSTIN on invoice", v.buyer_gstin_on_invoice || "—"],
        ["Invoice no. (normalised)", d.invoice_number_norm], ["Invoice date", d.invoice_date || "—"],
        ["PO (normalised)", d.po_number || "None"], ["Supply type", d.supply_type || "—"],
        ["GST rate", d.gst_rate != null ? d.gst_rate + "%" : "—"], ["Taxable value", inr(d.subtotal)], ["Total", inr(d.total)],
      ];
      const incl = d.tax_inclusive ? `<div class="sec"><h3>Tax-inclusive prices converted to pre-tax</h3><div class="tbl-wrap"><table><tr><th>Line</th><th class="num">Rate incl. GST</th><th class="num">Rate ex GST</th><th class="num">Amount ex GST</th></tr>
        ${d.lines.map((l) => `<tr><td>${esc(l.description)}</td><td class="num">${inr(l.unit_price)}</td><td class="num">${inr(l.unit_price_ex_tax)}</td><td class="num">${inr(l.amount_ex_tax)}</td></tr>`).join("")}</table></div></div>` : "";
      return `<div class="kv">${rows.map(([k, v]) => `<div><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`).join("")}</div>${incl}`;
    }
    case "duplicate":
      return `${findingsList(d.findings)}<p class="legend-line">Compared normalised number <span class="mono">${esc(d.normalised_number)}</span> with ${d.checked} earlier invoice(s) from this vendor, including invoices paid before go-live.</p>`;
    case "match": return matchDetail(d);
    case "decide": return `<p class="legend-line">Decision policy: any reject finding rejects; any hold holds; any note approves with notes; otherwise approve. The model only reads the invoice. These rules make the decision.</p>`;
    case "record": return `<div class="kv"><div><div class="k">Queue</div><div class="v">${esc(d.queue)}</div></div><div><div class="k">Next step</div><div class="v">${esc(d.next_action)}</div></div></div>`;
    default: return findingsList(d.findings);
  }
}

function matchDetail(d) {
  let html = findingsList(d.findings);
  if (d.candidates?.length) {
    html += `<div class="sec"><h3>Open POs for this vendor, scored</h3><div class="tbl-wrap"><table><tr><th>PO</th><th>Description</th><th class="num">Match</th></tr>
      ${d.candidates.map((c) => `<tr><td class="mono">${esc(c.po_number)}</td><td>${esc(c.description)}</td><td class="num">${(c.score * 100).toFixed(0)}%</td></tr>`).join("")}</table></div></div>`;
  }
  if (d.lines?.length) {
    html += `<div class="sec"><h3>Line-by-line ${d.po_number ? "against " + esc(d.po_number) : ""}</h3><div class="tbl-wrap"><table class="match-tbl">
      <tr><th>Invoice line</th><th>PO line</th><th class="num">Billed now</th><th class="num">Before</th><th class="num">Ordered</th><th class="num">Received</th><th class="num">Price vs PO</th><th>Result</th></tr>
      ${d.lines.map((l) => {
        const m = l.match;
        return `<tr><td>${esc(l.invoice_desc)}<span class="sub-line">${inr(l.unit_price)} × ${qtyFmt(l.qty)}</span></td>
          <td>${m ? `<span class="mono">${esc(m.item_code)}</span><span class="sub-line">${(m.score * 100).toFixed(0)}% match, PO price ${inr(m.po_unit_price)}</span>` : '<span class="muted">No matching PO line</span>'}
          ${l.candidates?.length ? `<span class="sub-line">Candidates: ${l.candidates.map((c) => `line ${c.line_no} (${Math.round(c.score * 100)}%)`).join(", ")}</span>` : ""}</td>
          <td class="num">${qtyFmt(l.qty)}</td><td class="num">${m ? qtyFmt(m.qty_billed_before) : "—"}</td>
          <td class="num">${m ? qtyFmt(m.qty_ordered) : "—"}</td><td class="num">${m ? qtyFmt(m.qty_received) : "—"}</td>
          <td class="num">${l.price_variance_pct != null ? (l.price_variance_pct > 0 ? "+" : "") + l.price_variance_pct.toFixed(2) + "%" : "—"}</td>
          <td><span class="chip s-${l.status}">${esc(l.note || SLABEL[l.status])}</span></td></tr>`;
      }).join("")}</table></div></div>`;
  }
  if (d.po_value) {
    const prev = d.billed_before || 0, after = d.billed_after || 0, now = after - prev;
    const scale = Math.max(after, d.po_value);
    const pPrev = (prev / scale) * 100, pNow = (Math.min(after, d.po_value) - prev) / scale * 100, pOver = Math.max(0, after - d.po_value) / scale * 100;
    html += `<div class="sec"><h3>${esc(d.po_number)} value used: ${d.consumed_pct}%</h3>
      <div class="bar"><i class="prev" style="left:0;width:${pPrev}%"></i><i class="now" style="left:${pPrev}%;width:${Math.max(0, pNow)}%"></i><i class="over" style="left:${pPrev + Math.max(0, pNow)}%;width:${pOver}%"></i>
      <i style="left:${(d.po_value / scale) * 100}%;width:2px;background:var(--ink)"></i></div>
      <div class="bar-legend"><span style="--c:var(--faint)">Billed before, ${d.invoices_before} invoice(s): ${inr(prev)}</span><span style="--c:var(--accent)">This invoice: ${inr(now)}</span>
      ${pOver ? `<span style="--c:var(--reject)">Over the PO: ${inr(after - d.po_value)}</span>` : ""}<span style="--c:var(--ink)">PO value: ${inr(d.po_value)}</span></div></div>`;
  }
  return html;
}

async function renderRunPage(id) {
  view.innerHTML = `<div class="page-head"><div><a class="back" href="#/dashboard">Back to dashboard</a><h1>Run details</h1></div></div><div id="workspace"></div>`;
  mountRun($("#workspace"), id);
}

// ------------------------------------------------------------------ dashboard
const DASH = { filter: "all", q: "" };
async function renderDashboard() {
  view.innerHTML = `<div class="page-head"><div><h1>Dashboard</h1><p>Every invoice processed, what was decided and why. Open a row to replay its checks.</p></div>
    <a class="btn primary" href="#/process">Process an invoice</a></div><div id="dash"></div>`;
  await paintDashboard();
  pollTimer = setInterval(paintDashboard, 3000);
}

async function paintDashboard() {
  let s, runs;
  try { [s, runs] = await Promise.all([api("/api/stats"), api("/api/runs")]); } catch (e) { return; }
  const box = $("#dash");
  if (!box) return;
  const by = {}, valueBy = {};
  runs.filter((r) => r.status === "completed").forEach((r) => {
    const e = effective(r);
    by[e] = (by[e] || 0) + 1;
    valueBy[e] = (valueBy[e] || 0) + (r.total || 0);
  });
  const total = Object.values(by).reduce((a, b) => a + b, 0);
  const filtered = runs.filter((r) => {
    const e = effective(r);
    const f = DASH.filter;
    if (f === "approved" && !["APPROVED", "APPROVED_WITH_NOTES"].includes(e)) return false;
    if (f === "hold" && !(r.decision === "ON_HOLD" && r.review_status === "pending")) return false;
    if (f === "rejected" && e !== "REJECTED") return false;
    const q = DASH.q.toLowerCase();
    return !q || [r.vendor_name, r.invoice_number, r.po_number, r.filename, r.id].some((v) => (v || "").toLowerCase().includes(q));
  });
  const reasons = s.stop_reasons || [];
  const maxR = Math.max(1, ...reasons.map((r) => r.count));
  const active = document.activeElement?.id === "dashSearch";
  const counts = {
    all: runs.length,
    approved: runs.filter((r) => ["APPROVED", "APPROVED_WITH_NOTES"].includes(effective(r))).length,
    hold: runs.filter((r) => r.decision === "ON_HOLD" && r.review_status === "pending").length,
    rejected: runs.filter((r) => effective(r) === "REJECTED").length,
  };
  const KI = {
    docs: '<svg viewBox="0 0 16 16"><path d="M4 2h5l3 3v9H4zM9 2v3h3"/></svg>',
    bolt: '<svg viewBox="0 0 16 16"><path d="M9 1.5 3.5 9H8l-1 5.5L12.5 7H8z"/></svg>',
    clock: '<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="6"/><path d="M8 5v3l2 1.5"/></svg>',
    check: '<svg viewBox="0 0 16 16"><path d="M3.5 8.5l3 3 6-7"/></svg>',
    stop: '<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="6"/><path d="M4 12 12 4"/></svg>',
  };
  const order = ["APPROVED", "APPROVED_WITH_NOTES", "ON_HOLD", "REJECTED"];
  const C = 2 * Math.PI * 52;
  let acc = 0;
  const arcs = total ? order.filter((k) => by[k]).map((k) => {
    const len = (by[k] / total) * C;
    const seg = `<circle cx="70" cy="70" r="52" fill="none" stroke="${DCOLOR[k]}" stroke-width="18" stroke-dasharray="${Math.max(0, len - 2)} ${C}" stroke-dashoffset="${-acc}"><title>${DLABEL[k]}: ${by[k]}</title></circle>`;
    acc += len;
    return seg;
  }).join("") : "";
  box.innerHTML = `
    <div class="kpis">
      <div class="kpi"><div class="k"><i>${KI.docs}</i>Invoices processed</div><div class="v">${s.completed}</div><div class="s">${s.failed ? s.failed + " couldn't be read · " : ""}avg ${s.avg_seconds ?? "—"} s each</div></div>
      <div class="kpi"><div class="k"><i>${KI.bolt}</i>Straight-through</div><div class="v">${s.straight_through_rate ?? "—"}${s.straight_through_rate != null ? "%" : ""}</div><div class="meter"><i style="width:${s.straight_through_rate || 0}%"></i></div><div class="s">paid with no human touch</div></div>
      <div class="kpi k-hold"><div class="k"><i>${KI.clock}</i>Waiting for review</div><div class="v" style="color:var(--hold)">${s.pending_review}</div><div class="s">${inrShort(s.held_value)} on hold</div></div>
      <div class="kpi k-pass"><div class="k"><i>${KI.check}</i>Approved for payment</div><div class="v" style="color:var(--pass)">${inrShort(s.approved_value)}</div><div class="s">including reviewer approvals</div></div>
      <div class="kpi k-reject"><div class="k"><i>${KI.stop}</i>Payments stopped</div><div class="v" style="color:var(--reject)">${inrShort(s.blocked_value)}</div><div class="s">duplicates and rejected invoices</div></div>
    </div>
    <div class="dash-row">
      <div class="panel panel-pad">
        <div class="panel-head"><h2>Outcomes</h2><span class="muted">after any human review</span></div>
        <div class="outcomes">
          <div class="donut"><svg viewBox="0 0 140 140"><circle cx="70" cy="70" r="52" fill="none" stroke="var(--line2)" stroke-width="18"/>${arcs}</svg>
            <div class="c"><div><b>${total}</b><span>decided</span></div></div></div>
          <table class="mix-table">${order.map((k) => `<tr>
            <td><span class="swatch" style="background:${DCOLOR[k]}"></span>${DLABEL[k]}</td><td class="num"><b>${by[k] || 0}</b></td><td class="num v">${inrShort(valueBy[k] || 0)}</td></tr>`).join("")}</table>
        </div>
      </div>
      <div class="panel panel-pad">
        <div class="panel-head"><h2>Why invoices stopped</h2><span class="muted"><span class="swatch" style="background:var(--hold)"></span>held <span class="swatch" style="background:var(--reject);margin-left:8px"></span>rejected</span></div>
        ${reasons.length ? reasons.slice(0, 7).map((r) => `<div class="reason-row"><div>${esc(r.title)}<div class="rbar"><i class="${r.reject ? "rej" : ""}" style="width:${(r.count / maxR) * 100}%"></i></div></div><div class="num">${r.count}</div></div>`).join("")
          : `<p class="muted">Nothing has been held or rejected yet.</p>`}
      </div>
    </div>
    <div class="toolbar">
      <h2 style="margin-right:6px">Run history</h2>
      <div class="filters" role="group" aria-label="Filter runs">${[["all", "All"], ["approved", "Approved"], ["hold", "Needs review"], ["rejected", "Rejected"]].map(([k, l]) => `<button data-f="${k}" class="${DASH.filter === k ? "active" : ""}">${l}<em>${counts[k]}</em></button>`).join("")}</div>
      <input class="search" id="dashSearch" placeholder="Search vendor, invoice or PO" value="${esc(DASH.q)}" aria-label="Search runs" />
      <span class="live-note">Showing ${filtered.length} of ${runs.length} · live</span>
    </div>
    <div class="tbl-wrap"><table class="runs-tbl">
      <tr><th>Received</th><th>Invoice</th><th class="num">Amount</th><th>PO</th><th>Stages</th><th>Outcome</th><th>Goes to</th><th class="num">Time</th></tr>
      ${filtered.map((r) => `<tr class="click" data-id="${esc(r.id)}" tabindex="0">
        <td style="white-space:nowrap">${fmtTime(r.created_at)}<span class="sub-line">${esc(r.source === "preview" ? "Rerun preview" : r.source === "upload" ? "Uploaded" : "Prepared sample")}</span></td>
        <td><b>${esc(r.vendor_name || "Unknown vendor")}</b><span class="sub-line mono">${esc(r.invoice_number || r.filename)}</span></td>
        <td class="num"><b>${inr(r.total)}</b></td>
        <td style="white-space:nowrap"><span class="mono">${esc(r.po_number || "—")}</span>${r.po_inferred ? '<span class="sub-line">inferred</span>' : ""}</td>
        <td><span class="dots">${(r.stage_marks || []).map((m) => `<i class="${esc(m.status)}" title="${esc(SHORT[m.key] || m.key)}: ${esc(SLABEL[m.status] || m.status)}"></i>`).join("")}</span></td>
        <td>${decisionChip(r)}<div class="clamp">${esc(r.summary || r.error || "")}</div></td>
        <td style="font-size:12.5px;max-width:190px">${esc(r.queue || "—")}</td>
        <td class="num mono" style="font-size:12px">${r.duration_ms ? (r.duration_ms / 1000).toFixed(1) + " s" : "…"}</td></tr>`).join("") || `<tr><td colspan="8" class="empty">No runs ${runs.length ? "match this filter" : "yet"}. <a href="#/process">Process an invoice</a></td></tr>`}
    </table></div>`;
  $$("[data-f]", box).forEach((b) => (b.onclick = () => { DASH.filter = b.dataset.f; paintDashboard(); }));
  const search = $("#dashSearch");
  search.oninput = () => { DASH.q = search.value; clearTimeout(paintDashboard._t); paintDashboard._t = setTimeout(paintDashboard, 200); };
  if (active) { search.focus(); search.setSelectionRange(search.value.length, search.value.length); }
  $$("tr[data-id]", box).forEach((tr) => {
    tr.onclick = () => (location.hash = `#/run/${tr.dataset.id}`);
    tr.onkeydown = (e) => { if (e.key === "Enter") location.hash = `#/run/${tr.dataset.id}`; };
  });
  refreshBadge();
}

// ------------------------------------------------------------------ review queue
async function renderReview() {
  const runs = (await api("/api/runs")).filter((r) => r.decision === "ON_HOLD" && r.review_status === "pending");
  const held = runs.reduce((a, r) => a + (r.total || 0), 0);
  view.innerHTML = `<div class="page-head"><div><h1>Review queue</h1><p>Invoices the process would not pay on its own. Each says why it stopped and who should act.</p></div>
    ${runs.length ? `<div class="muted">${runs.length} waiting, ${inrShort(held)}</div>` : ""}</div>
    ${runs.length ? `<div class="queue">${runs.map((r) => `<a class="qrow" href="#/run/${esc(r.id)}">
      <div><div class="who">${esc(r.vendor_name || "Unknown vendor")}, ${esc(r.invoice_number || "no invoice number")}</div>
        <div class="why">${esc(r.summary)}</div>
        <div class="owner"><span class="chip s-info">${esc(r.queue)}</span>${esc(r.next_action)}</div></div>
      <div class="amt">${inr(r.total)}<span class="sub-line" style="font-weight:400">held ${ago(r.finished_at || r.created_at)}</span></div>
      <div style="text-align:right"><span class="btn small primary">Review →</span></div>
    </a>`).join("")}</div>` : `<div class="panel empty"><h2>Nothing waiting</h2><p>Held invoices appear here. <a href="#/process">Process an invoice</a></p></div>`}`;
  refreshBadge();
}

// ------------------------------------------------------------------ master data
async function renderMaster() {
  const m = await api("/api/master");
  view.innerHTML = `<div class="page-head"><div><h1>POs and vendors</h1><p>The procurement records every invoice is checked against. PO usage updates as invoices are approved.</p></div></div>
    <div class="panel panel-pad" style="margin-bottom:16px"><div class="panel-head"><h2>Purchase orders and goods receipts</h2><span class="muted">Select a PO to see its lines</span></div>
    <div class="tbl-wrap"><table><tr><th>PO</th><th>Vendor</th><th>Description</th><th>Status</th><th class="num">Value</th><th class="num">Billed</th><th style="width:170px">Used</th></tr>
    ${m.pos.map((p) => `<tr class="click" data-po="${esc(p.po_number)}" tabindex="0"><td class="mono">${esc(p.po_number)}</td><td>${esc(p.vendor_name)}</td><td>${esc(p.description)}</td>
      <td><span class="chip ${p.status === "open" ? "s-pass" : "s-pending"}">${esc(p.status)}</span></td><td class="num">${inr(p.po_value)}</td><td class="num">${inr(p.billed)}<span class="sub-line">${p.invoices} invoice(s)</span></td>
      <td><div class="bar"><i class="${p.consumed_pct > 100 ? "over" : "now"}" style="left:0;width:${Math.min(100, p.consumed_pct)}%"></i></div><span class="sub-line">${p.consumed_pct}%</span></td></tr>
      <tr class="lines-row" data-lines="${esc(p.po_number)}" hidden><td colspan="7"><table><tr><th>#</th><th>Item</th><th>Description</th><th class="num">Unit price</th><th class="num">Ordered</th><th class="num">Received</th><th class="num">Billed</th></tr>
      ${p.lines.map((l) => `<tr><td>${l.line_no}</td><td class="mono">${esc(l.item_code)}</td><td>${esc(l.description)}</td><td class="num">${inr(l.unit_price)}</td><td class="num">${qtyFmt(l.qty_ordered)} ${esc(l.uom)}</td><td class="num">${qtyFmt(l.qty_received)}</td><td class="num">${qtyFmt(l.qty_billed)}</td></tr>`).join("")}</table></td></tr>`).join("")}
    </table></div></div>
    <div class="two">
      <div class="panel panel-pad"><div class="panel-head"><h2>Vendor master</h2></div><div class="tbl-wrap"><table><tr><th>Vendor</th><th>GSTIN</th><th>Bank</th><th>Status</th></tr>
        ${m.vendors.map((v) => `<tr><td><b>${esc(v.name)}</b><span class="sub-line">${esc(v.vendor_id)}, ${esc(v.category)}</span></td><td class="mono">${esc(v.gstin)}</td><td>${esc(v.bank_name)} ${esc(v.account_masked)}<span class="sub-line mono">${esc(v.ifsc)}</span></td>
        <td><span class="chip ${v.status === "approved" ? "s-pass" : "s-reject"}">${esc(v.status)}</span></td></tr>`).join("")}</table></div></div>
      <div class="panel panel-pad"><div class="panel-head"><h2>Invoices paid before go-live</h2><span class="muted">used for duplicate and PO checks</span></div><div class="tbl-wrap"><table><tr><th>Invoice</th><th>Vendor</th><th>Date</th><th>PO</th><th class="num">Total</th></tr>
        ${m.history.map((h) => `<tr><td class="mono">${esc(h.invoice_number)}</td><td>${esc(m.vendors.find((v) => v.vendor_id === h.vendor_id)?.name || h.vendor_id)}</td><td>${esc(h.invoice_date)}</td><td class="mono">${esc(h.po_number)}</td><td class="num">${inr(h.total)}</td></tr>`).join("")}</table></div></div>
    </div>`;
  $$("tr[data-po]", view).forEach((tr) => {
    const toggle = () => { const l = view.querySelector(`tr[data-lines="${tr.dataset.po}"]`); l.hidden = !l.hidden; };
    tr.onclick = toggle;
    tr.onkeydown = (e) => { if (e.key === "Enter") toggle(); };
  });
}

// ------------------------------------------------------------------ boot
async function boot() {
  try {
    [CONFIG, SAMPLES] = await Promise.all([api("/api/config"), api("/api/samples")]);
    $("#buyerName").textContent = CONFIG.buyer.name;
    $("#engine").textContent = CONFIG.llm_enabled ? `${CONFIG.llm_provider} vision (${CONFIG.llm_model})` : "No model configured. Set an API key.";
    $("#tolerances").textContent = `Price +${CONFIG.price_tolerance_pct}%, PO value +${CONFIG.po_value_tolerance_pct}%`;
  } catch (e) { toast("Can't reach the server: " + e.message, true); }
  $("#resetBtn").onclick = () => { $("#resetConfirm").hidden = false; };
  $("#resetNo").onclick = () => { $("#resetConfirm").hidden = true; };
  $("#resetYes").onclick = async () => {
    await api("/api/admin/reset", { method: "POST" });
    $("#resetConfirm").hidden = true;
    toast("Demo data reset");
    refreshBadge();
    route();
  };
  refreshBadge();
  route();
}
boot();
