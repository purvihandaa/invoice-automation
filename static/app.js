"use strict";
const $ = (s, el = document) => el.querySelector(s);
const view = $("#view");
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const inrFmt = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", minimumFractionDigits: 2 });
const inr = (v) => (v === null || v === undefined || v === "" ? "—" : inrFmt.format(Number(v)));
const inrShort = (v) => {
  v = Number(v || 0);
  if (v >= 1e7) return "₹" + (v / 1e7).toFixed(2) + " Cr";
  if (v >= 1e5) return "₹" + (v / 1e5).toFixed(2) + " L";
  return inrFmt.format(v);
};
const fmtTime = (iso) => (iso ? new Date(iso).toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "—");
const qtyFmt = (q) => (q === null || q === undefined ? "—" : Number(q).toLocaleString("en-IN"));

const DLABEL = { APPROVED: "Approved", APPROVED_WITH_NOTES: "Approved with notes", ON_HOLD: "On hold", REJECTED: "Rejected", ERROR: "Failed", RETRY: "Extraction needs retry", RUNNING: "Running", QUEUED: "Queued — waiting for the previous invoice" };
const DICON = { APPROVED: "✓", APPROVED_WITH_NOTES: "✓", ON_HOLD: "⚑", REJECTED: "✕", ERROR: "!" };
const SICON = { pass: "✓", warn: "!", hold: "⚑", reject: "✕", error: "!", info: "i", skipped: "–", pending: "", running: "" };
const SLABEL = { pass: "Pass", warn: "Note", hold: "Hold", reject: "Reject", info: "Info", error: "Error", skipped: "Skipped", pending: "Pending", running: "Running" };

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
  toast._t = setTimeout(() => (t.hidden = true), 3200);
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
  if (r.review_status === "approved" || r.review_status === "rejected") label += " · reviewed";
  else if (r.decision === "ON_HOLD") label = "On hold · needs review";
  return `<span class="chip d-${e}">${esc(label)}</span>`;
}

// ------------------------------------------------------------------ routing
function route() {
  if (currentStream) { currentStream.close(); currentStream = null; }
  clearInterval(pollTimer);
  const h = location.hash || "#/process";
  const [, page, arg] = h.split("/");
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.nav === (page === "run" ? "dashboard" : page)));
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
async function renderProcess(runId) {
  view.innerHTML = `
    <div class="page-head"><div><h1>Process an invoice</h1>
      <p>Drop a vendor invoice PDF (text or scanned). Every stage runs live: extraction, validation, vendor and bank checks, duplicate detection, 3-way PO match, then a reasoned decision.</p></div></div>
    <div class="grid-process">
      <div>
        <div class="drop" id="drop" tabindex="0">
          <div class="big">⇪</div><b>Drop an invoice PDF here</b><span class="muted">or click to choose a file</span>
          <input type="file" id="file" accept="application/pdf,.pdf" hidden />
        </div>
        <div class="samples" id="samples"></div>
      </div>
      <div class="card" id="runPanel">${emptyRun()}</div>
    </div>`;
  const drop = $("#drop"), file = $("#file");
  drop.onclick = () => file.click();
  drop.onkeydown = (e) => { if (e.key === "Enter") file.click(); };
  file.onchange = () => file.files[0] && upload(file.files[0]);
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add("over"); };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove("over"); const f = e.dataTransfer.files[0]; if (f) upload(f); };
  renderSamples();
  if (runId) watchRun(runId, $("#runPanel"));
}

function emptyRun() {
  const steps = (CONFIG?.stages || []).map((s, i) => `<span>${i + 1}. ${esc(s.title)}</span>`).join("");
  return `<div class="empty"><div style="font-size:34px">🧾</div><h2 style="margin-top:8px;color:var(--ink)">No invoice running</h2>
    <p>Upload a PDF or run one of the prepared invoices on the left.</p><div class="steps">${steps}</div></div>`;
}

function renderSamples() {
  const box = $("#samples");
  const group = (kind, title) => {
    const items = SAMPLES.filter((s) => s.kind === kind);
    return `<div class="sample-group"><h3>${title}</h3>${items.map((s) => `
      <div class="sample">
        <div class="t">${esc(s.title)}</div>
        <div class="actions"><button class="btn small primary" data-run="${esc(s.file)}">Run ▸</button>
          <a class="muted" style="font-size:12px" href="/api/samples/${encodeURIComponent(s.file)}/file" target="_blank">PDF</a></div>
        <div class="m">${esc(s.vendor)} · ${inr(s.total)} ${s.scanned ? '<span class="tag scan">scan</span>' : ""}</div>
        <details><summary>What this tests</summary><div style="margin-top:6px">${esc(s.story)}</div>
          <div style="margin-top:6px">Expected: ${decisionChip({ decision: s.expected, status: "completed" })}</div></details>
      </div>`).join("")}</div>`;
  };
  box.innerHTML = group("happy", "Happy path") + group("edge", "Edge cases");
  box.querySelectorAll("[data-run]").forEach((b) => (b.onclick = () => runSample(b.dataset.run)));
}

async function runSample(name) {
  try {
    const { id } = await api(`/api/runs/sample/${encodeURIComponent(name)}`, { method: "POST" });
    startWatching(id);
  } catch (e) { toast(e.message, true); }
}

async function upload(f) {
  if (!/\.pdf$/i.test(f.name) && f.type !== "application/pdf") return toast("Please choose a PDF file", true);
  const fd = new FormData();
  fd.append("file", f);
  try {
    const { id } = await api("/api/runs", { method: "POST", body: fd });
    startWatching(id);
  } catch (e) { toast(e.message, true); }
}

function startWatching(id) {
  history.replaceState(null, "", `#/process/${id}`);
  watchRun(id, $("#runPanel"));
}

// ------------------------------------------------------------------ live run
const UI = {}; // per-run UI state: open stages, active tab

function watchRun(id, panel) {
  if (currentStream) currentStream.close();
  UI[id] = UI[id] || { open: new Set(), tab: "pipeline", autoOpen: true };
  const es = new EventSource(`/api/runs/${id}/stream`);
  currentStream = es;
  let last = null;
  es.onmessage = (ev) => {
    last = JSON.parse(ev.data);
    paintRun(panel, last);
  };
  es.addEventListener("end", () => { es.close(); refreshBadge(); });
  es.onerror = async () => {
    es.close();
    try { paintRun(panel, await api(`/api/runs/${id}`)); } catch (e) { panel.innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
  };
}

function paintRun(panel, run) {
  const st = UI[run.id] || (UI[run.id] = { open: new Set(), tab: "pipeline", autoOpen: true });
  // auto-expand the stages that raised something, once the run is done
  if (run.status === "completed" && st.autoOpen) {
    run.stages.forEach((s) => { if (["warn", "hold", "reject"].includes(s.status) && s.key !== "decide") st.open.add(s.key); });
    st.autoOpen = false;
  }
  const running = run.status === "running" || run.status === "queued";
  const elapsed = run.duration_ms ? (run.duration_ms / 1000).toFixed(1) + "s" : run.status === "queued" ? "queued…" : running ? "running…" : "";
  const scrollY = window.scrollY;
  panel.innerHTML = `
    <div class="run-head">
      <div><div class="file">${esc(run.filename)}</div>
        <div class="sub">Run <span class="mono">${esc(run.id)}</span> · ${fmtTime(run.created_at)} · ${esc(elapsed)}
        ${run.extraction_method ? " · " + esc(run.extraction_method) : ""}</div></div>
      <div>${decisionChip(run)}</div>
    </div>
    ${decisionBanner(run)}
    <div class="tabs">
      ${["pipeline", "document", "data"].map((t) => `<button data-tab="${t}" class="${st.tab === t ? "active" : ""}">${{ pipeline: "Live pipeline", document: "Document", data: "Extracted data" }[t]}</button>`).join("")}
    </div>
    <div id="tabBody">${tabBody(run, st)}</div>`;
  window.scrollTo(0, scrollY);
  panel.querySelectorAll("[data-tab]").forEach((b) => (b.onclick = () => { st.tab = b.dataset.tab; paintRun(panel, run); }));
  panel.querySelectorAll("[data-stage]").forEach((el) => (el.onclick = () => {
    const k = el.dataset.stage;
    st.open.has(k) ? st.open.delete(k) : st.open.add(k);
    paintRun(panel, run);
  }));
  wireReview(panel, run);
  const retry = $("#retryBtn", panel);
  if (retry) retry.onclick = async () => {
    retry.disabled = true;
    try {
      await api(`/api/runs/${run.id}/retry`, { method: "POST" });
      st.autoOpen = true;
      watchRun(run.id, panel);
    } catch (e) {
      retry.disabled = false;
      toast(e.message, true);
    }
  };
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
      : `<input data-correction="${key}" value="${esc(value ?? "")}"
          ${REVIEW_AMOUNTS.has(key) ? 'type="number" step="any"' : ""} />`;
    return `<label>${label}${control}</label>`;
  }).join("");
  return `<div class="review-fields">${inputs}</div><details><summary>Edit line items and taxes</summary>
    <label>Invoice lines<textarea data-correction="lines" rows="8">${esc(JSON.stringify(fields.lines, null, 2))}</textarea></label>
    <label>Taxes<textarea data-correction="taxes" rows="5">${esc(JSON.stringify(fields.taxes, null, 2))}</textarea></label>
  </details>`;
}

function decisionBanner(run) {
  if (run.status === "running" || run.status === "queued") return "";
  const d = run.decision || "ERROR";
  let review = "";
  if (d === "ON_HOLD") {
    if (run.review_status === "pending") {
      const match = run.result?.review_result?.match || run.result?.match;
      const extraction = run.result?.reviewed_extraction || run.result?.extracted;
      const fields = extraction?.fields;
      const issueChecks = (extraction?.reading_issues || []).filter(key => {
        const value = key.split(".").reduce((item, part) => item?.[part], fields);
        return value != null && value !== "" && (!Array.isArray(value) || value.length > 0);
      }).map(key => `<label><input type="checkbox" value="${esc(key)}" data-verified-field />
        Verified ${esc(REVIEW_LABELS[key] || key)} against the PDF</label>`).join("");
      const candidates = match?.candidates || [];
      const poSelect = candidates.length ? `<label>Confirm PO <select id="reviewPO">
        <option value="">Choose a candidate</option>${candidates.map((p) =>
          `<option value="${esc(p.po_number)}" ${match.inferred && match.po_number === p.po_number ? "selected" : ""}>
          ${esc(p.po_number)} (${Math.round(p.score * 100)}%)</option>`).join("")}</select></label>` : "";
      const confirmed = run.result?.review_result?.confirmed_lines || {};
      const lineControls = (match?.lines || []).filter(l => l.candidates?.length).map(l =>
        `<label>${esc(l.invoice_desc)} <select data-review-line="${l.invoice_line}">
          <option value="">Choose a PO line</option>
          ${l.candidates.map(c => `<option value="${c.line_no}" ${confirmed[l.invoice_line] === c.line_no ? "selected" : ""}>
            Line ${c.line_no} · ${esc(c.description)} (${Math.round(c.score * 100)}%)</option>`).join("")}
        </select></label>`).join("");
      review = `<div class="review-box">
        <input id="reviewNote" placeholder="Add a note explaining what you verified" />
        ${poSelect}
        <button class="btn approve small" id="approveBtn">Recheck for approval</button>
        <button class="btn danger small" id="rejectBtn">Reject</button></div>
        ${lineControls ? `<div class="review-fields" aria-label="Confirm PO lines">${lineControls}</div>` : ""}
        ${fields ? `<details class="sec"><summary>Correct extracted fields</summary>
          <div class="review-source">
          <div><p>Edit the value as printed, then add a reviewer note and recheck.</p>
          ${correctionFields(fields)}</div>
          <iframe src="/api/runs/${encodeURIComponent(run.id)}/file#view=FitH" title="Invoice source"></iframe></div>
          ${issueChecks ? `<div class="review-checks">${issueChecks}</div>` : ""}
          ${evidenceDetail(run.result.extracted, run.id)}</details>` : ""}
        ${run.result?.review_result ? findingsList(run.result.review_result.findings.filter(f => ["hold", "reject"].includes(f.status))) : ""}`;
    } else if (run.review_status) {
      review = `<div class="reviewed">${run.review_status === "approved" ? "✓ Approved" : "✕ Rejected"} by reviewer · ${fmtTime(run.reviewed_at)}${run.review_note ? " — “" + esc(run.review_note) + "”" : ""}</div>`;
    }
  }
  let shown = d, label = d === "ON_HOLD" ? "On hold — needs review" : DLABEL[d] || d, sum = run.summary || run.error || "";
  if (run.review_status === "approved") { shown = "APPROVED"; label = "Approved after human review"; sum = run.result?.review_result?.decision?.summary || sum; }
  if (run.review_status === "rejected") { shown = "REJECTED"; label = "Rejected by reviewer"; sum = "Originally held: " + sum; }
  const tone = { APPROVED: "pass", APPROVED_WITH_NOTES: "warn", ON_HOLD: "hold" }[shown] || "reject";
  return `<div class="decision d-${shown} s-${tone}">
    <div class="big">${DICON[shown] || "•"}</div>
    <div class="label">${esc(label)}</div>
    <div class="sum">${esc(sum)}</div>
    ${run.queue && !run.review_status?.match(/approved|rejected/) ? `<div class="route"><b>Routed to:</b> ${esc(run.queue)} · <b>Next:</b> ${esc(run.next_action)}</div>` : ""}
    ${d === "RETRY" ? '<button class="btn small primary" id="retryBtn">Retry extraction</button>' : ""}
    ${review}
  </div>`;
}

function wireReview(panel, run) {
  const go = async (action) => {
    const note = ($("#reviewNote", panel)?.value || "").trim();
    if (action === "approve" && note.length < 3) { toast("Add a short reviewer note to approve", true); $("#reviewNote", panel)?.focus(); return; }
    try {
      const corrections = {};
      const lineChoices = {};
      let po = $("#reviewPO", panel)?.value || null;
      if (action === "approve") {
        const original = (run.result.reviewed_extraction || run.result.extracted).fields;
        for (const input of panel.querySelectorAll("[data-correction]")) {
          const key = input.dataset.correction;
          const raw = input.value.trim();
          let value = raw || null;
          if (key === "lines" || key === "taxes") value = JSON.parse(raw);
          else if (raw && REVIEW_AMOUNTS.has(key)) value = Number(raw);
          else if (raw && key === "tax_inclusive") value = raw === "true";
          if (JSON.stringify(value) !== JSON.stringify(original[key])) corrections[key] = value;
        }
        if ((corrections.po_reference ?? original?.po_reference)) po = null;
        if (!("lines" in corrections || "po_reference" in corrections)) {
          for (const select of panel.querySelectorAll("[data-review-line]")) {
            if (select.value) lineChoices[select.dataset.reviewLine] = Number(select.value);
          }
        }
      }
      const verifiedFields = action === "approve"
        ? Array.from(panel.querySelectorAll("[data-verified-field]:checked"), input => input.value) : [];
      const result = await api(`/api/runs/${run.id}/review`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, note, corrections, po_number: po, line_choices: lineChoices, verified_fields: verifiedFields })
      });
      toast(result.review_status === "approved" ? "Approved and posted to the ledger"
        : result.review_status === "rejected" ? "Rejected" : "Still on hold after recheck");
      const fresh = await api(`/api/runs/${run.id}`);
      paintRun(panel, fresh);
      refreshBadge();
      if (location.hash.startsWith("#/review")) renderReview();
    } catch (e) { toast(e.message, true); }
  };
  const a = $("#approveBtn", panel), r = $("#rejectBtn", panel);
  if (a) a.onclick = () => go("approve");
  if (r) r.onclick = () => go("reject");
}

function tabBody(run, st) {
  if (st.tab === "document") return `<iframe class="pdf" src="/api/runs/${encodeURIComponent(run.id)}/file#view=FitH" title="Invoice PDF"></iframe>`;
  if (st.tab === "data") {
    const ex = run.result?.reviewed_extraction || run.stages[1]?.data;
    if (!ex) return `<div class="empty">Not extracted yet.</div>`;
    return `<div class="card-pad">${extractDetail(ex)}${evidenceDetail(run.result?.extracted || ex, run.id)}<div class="sec"><h3>Page text hints</h3><pre class="raw">${esc(ex.raw_text || "")}</pre></div></div>`;
  }
  return `<ol class="timeline">${run.stages.map((s) => stageRow(s, st)).join("")}</ol>`;
}

function stageRow(s, st) {
  const open = st.open.has(s.key) && s.data;
  const dur = s.duration_ms != null ? (s.duration_ms / 1000).toFixed(2) + "s" : s.status === "running" ? "…" : "";
  const summary = s.summary || (s.status === "pending" ? "Waiting" : s.status === "running" ? "Working…" : "");
  return `<li class="stage ${s.status}">
    <div class="dot">${SICON[s.status] ?? ""}</div>
    <div class="stage-box">
      <div class="stage-top" data-stage="${s.key}">
        <span class="caret">${s.data ? (open ? "▾" : "▸") : ""}</span>
        <span class="stage-title">${esc(s.title)}</span>
        ${["pending", "running"].includes(s.status) ? "" : `<span class="chip s-${s.status}">${SLABEL[s.status] || s.status}</span>`}
        <span class="stage-dur">${dur}</span>
      </div>
      <div class="stage-sum">${esc(summary)}</div>
      ${open ? `<div class="stage-detail">${stageDetail(s)}</div>` : ""}
    </div></li>`;
}

function findingsList(fs) {
  if (!fs?.length) return "";
  return `<ul class="findings">${fs.map((f) => `<li class="finding"><span class="chip s-${f.status}">${SLABEL[f.status]}</span>
    <span class="ft">${esc(f.title)}</span><span>${esc(f.message)}</span></li>`).join("")}</ul>`;
}

function confBar(c) {
  if (c === undefined || c === null) return "";
  const cls = c >= 0.8 ? "" : c >= 0.6 ? "mid" : "low";
  return `<div class="conf ${cls}" title="confidence ${(c * 100).toFixed(0)}%"><i style="width:${Math.max(4, c * 100)}%"></i></div>`;
}

function evidenceDetail(ex, id) {
  if (!ex?.evidence?.length) return "";
  return `<div class="sec"><h3>Model citations</h3><div class="tbl-wrap"><table>
    <tr><th>Field</th><th>Source page</th><th>Text cited</th></tr>
    ${ex.evidence.map((e) => `<tr><td>${esc(e.field)}</td><td><a target="_blank" rel="noopener"
      href="/api/runs/${encodeURIComponent(id)}/file#page=${e.page}">Page ${e.page}</a></td>
      <td>${esc(e.text)}</td></tr>`).join("")}</table></div></div>`;
}

function extractDetail(ex) {
  const c = ex.confidence || {};
  const vendorG = (ex.gstins || []).map((g) => `${g.value}${g.repaired ? " (OCR-repaired)" : ""}${g.valid ? "" : " ✕"}`).join(", ");
  const fields = [
    ["Vendor (as printed)", ex.vendor_name, c.vendor_name], ["Invoice number", ex.invoice_number, c.invoice_number],
    ["Invoice date", ex.invoice_date, c.invoice_date], ["PO reference", ex.po_reference || "— not on invoice", c.po_reference],
    ["Subtotal", inr(ex.subtotal), c.subtotal], ["Tax", inr(ex.tax_total), c.tax], ["Total", inr(ex.total), c.total],
    ["Balance due", inr(ex.balance_due)], ["Prices include tax", ex.tax_inclusive ? "Yes" : "No"], ["GSTINs found", vendorG || "—"],
    ["Bank account", ex.bank?.account_no || "—", c.bank_account], ["IFSC", ex.bank?.ifsc || "—"],
    ["Read via", ex.source === "ocr" ? `OCR · ${ex.ocr_confidence}% word confidence` : ex.source === "pages" ? `${ex.provider} (${ex.model}), ${ex.pages} page(s)` : "Text layer"],
  ];
  const notes = (ex.notes || []).map((n) => `<div class="note warn">${esc(n)}</div>`).join("");
  const cross = ex.cross_check ? `<div class="sec"><h3>Model vs parser cross-check</h3><div class="tbl-wrap"><table><tr><th>Field</th><th>${esc(ex.provider || "Model")}</th><th>Parser</th><th>Agree</th></tr>
    ${Object.entries(ex.cross_check).map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v.llm)}</td><td>${esc(v.rules)}</td><td>${v.agree ? "✓" : "✕"}</td></tr>`).join("")}</table></div></div>` : "";
  return `${notes}<div class="kv">${fields.map(([k, v, cf]) => `<div><div class="k"><span>${esc(k)}</span>${cf !== undefined ? `<span>${(cf * 100).toFixed(0)}%</span>` : ""}</div><div class="v">${esc(v ?? "—")}</div>${confBar(cf)}</div>`).join("")}</div>
    <div class="sec"><h3>Line items</h3><div class="tbl-wrap"><table><tr><th>Code</th><th>Description</th><th class="num">Qty</th><th class="num">Rate</th><th class="num">Amount</th></tr>
    ${(ex.lines || []).map((l) => `<tr><td class="mono">${esc(l.item_code || "—")}</td><td>${esc(l.description)}</td><td class="num">${qtyFmt(l.qty)}</td><td class="num">${inr(l.unit_price)}</td><td class="num">${inr(l.amount)}</td></tr>`).join("")}
    </table></div></div>${cross}`;
}

function stageDetail(s) {
  const d = s.data || {};
  switch (s.key) {
    case "ingest": return `<div class="kv"><div><div class="k">File size</div><div class="v">${(d.bytes / 1024).toFixed(1)} KB</div></div></div>`;
    case "extract": return extractDetail(d);
    case "normalise": {
      const v = d.vendor || {};
      const rows = [
        ["Vendor", d.vendor_id ? `${d.vendor_name} (${d.vendor_id})` : `${d.vendor_name_on_invoice} — not in master`],
        ["Matched by", v.matched_by || "—"], ["Name similarity", v.name_match ? `${v.name_score}% → ${v.name_match}` : "—"],
        ["Seller GSTIN", v.seller_gstin || "—"], ["Our GSTIN on invoice", v.buyer_gstin_on_invoice || "—"],
        ["Invoice no. (normalised)", d.invoice_number_norm], ["Invoice date", d.invoice_date || "—"],
        ["PO (normalised)", d.po_number || "— none"], ["Supply type", d.supply_type || "—"],
        ["GST rate", d.gst_rate != null ? d.gst_rate + "%" : "—"], ["Taxable value", inr(d.subtotal)], ["Total", inr(d.total)],
      ];
      const incl = d.tax_inclusive ? `<div class="sec"><h3>Tax-inclusive prices converted to pre-tax</h3><div class="tbl-wrap"><table><tr><th>Line</th><th class="num">Rate incl. GST</th><th class="num">Rate ex GST</th><th class="num">Amount ex GST</th></tr>
        ${d.lines.map((l) => `<tr><td>${esc(l.description)}</td><td class="num">${inr(l.unit_price)}</td><td class="num">${inr(l.unit_price_ex_tax)}</td><td class="num">${inr(l.amount_ex_tax)}</td></tr>`).join("")}</table></div></div>` : "";
      return `<div class="kv">${rows.map(([k, v]) => `<div><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`).join("")}</div>${incl}`;
    }
    case "duplicate":
      return `${findingsList(d.findings)}<div class="muted" style="margin-top:8px;font-size:12.5px">Compared normalised number <span class="mono">${esc(d.normalised_number)}</span> against ${d.checked} prior invoice(s) from this vendor (paid history + earlier runs).</div>`;
    case "match": return matchDetail(d);
    case "decide": return findingsList([]) + `<div class="muted">Decision rule: any reject → Rejected; any hold → On hold; any note → Approved with notes; otherwise Approved. The model never decides — only these rules do.</div>`;
    case "record": return `<div class="kv"><div><div class="k">Queue</div><div class="v">${esc(d.queue)}</div></div><div><div class="k">Next action</div><div class="v">${esc(d.next_action)}</div></div></div>`;
    default: return findingsList(d.findings);
  }
}

function matchDetail(d) {
  let html = findingsList(d.findings);
  if (d.candidates?.length) {
    html += `<div class="sec"><h3>PO candidates scored (vendor's open POs)</h3><div class="tbl-wrap"><table><tr><th>PO</th><th>Description</th><th class="num">Match score</th></tr>
      ${d.candidates.map((c) => `<tr><td class="mono">${esc(c.po_number)}</td><td>${esc(c.description)}</td><td class="num">${(c.score * 100).toFixed(0)}%</td></tr>`).join("")}</table></div></div>`;
  }
  if (d.lines?.length) {
    html += `<div class="sec"><h3>Line-by-line match ${d.po_number ? "against " + esc(d.po_number) : ""}</h3><div class="tbl-wrap"><table class="compact">
      <tr><th>Invoice line</th><th>PO line</th><th class="num">Billed now</th><th class="num">Billed before</th><th class="num">Ordered</th><th class="num">Received</th><th class="num">Price vs PO</th><th>Result</th></tr>
      ${d.lines.map((l) => {
        const m = l.match;
        return `<tr><td>${esc(l.invoice_desc)}<div class="muted" style="font-size:12px">${inr(l.unit_price)} × ${qtyFmt(l.qty)}</div></td>
          <td>${m ? `<span class="mono">${esc(m.item_code)}</span> ${esc(m.description)}<div class="muted" style="font-size:12px">match ${(m.score * 100).toFixed(0)}% · PO price ${inr(m.po_unit_price)}</div>` : '<span class="muted">no matching PO line</span>'}
          ${l.candidates?.length ? `<ul>${l.candidates.map(c =>
            `<li>Line ${c.line_no} · ${esc(c.description)} (${Math.round(c.score * 100)}%)</li>`).join("")}</ul>` : ""}</td>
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
    html += `<div class="sec"><h3>PO value consumed — ${esc(d.po_number)} (${d.consumed_pct}%)</h3>
      <div class="bar"><i class="prev" style="left:0;width:${pPrev}%"></i><i class="now" style="left:${pPrev}%;width:${Math.max(0, pNow)}%"></i><i class="over" style="left:${pPrev + Math.max(0, pNow)}%;width:${pOver}%"></i>
      <i style="left:${(d.po_value / scale) * 100}%;width:2px;background:#0f172a"></i></div>
      <div class="bar-legend"><span style="--c:#94a3b8">Billed before (${d.invoices_before} inv) ${inr(prev)}</span><span style="--c:var(--brand)">This invoice ${inr(now)}</span>
      ${pOver ? `<span style="--c:var(--reject)">Over PO ${inr(after - d.po_value)}</span>` : ""}<span style="--c:#0f172a">PO value ${inr(d.po_value)}</span></div></div>`;
  }
  return html;
}

async function renderRunPage(id) {
  view.innerHTML = `<div class="page-head"><div><a href="#/dashboard">← Dashboard</a><h1 style="margin-top:6px">Run details</h1></div></div><div class="card" id="runPanel"></div>`;
  watchRun(id, $("#runPanel"));
}

// ------------------------------------------------------------------ dashboard
const DASH = { filter: "all", q: "" };
async function renderDashboard() {
  view.innerHTML = `<div class="page-head"><div><h1>Dashboard</h1><p>Every run, its status and outcome. Click a row to replay the run stage by stage.</p></div>
    <a class="btn primary" href="#/process">Process an invoice</a></div><div id="dash"></div>`;
  await paintDashboard();
  pollTimer = setInterval(paintDashboard, 3000);
}

async function paintDashboard() {
  const [s, runs] = await Promise.all([api("/api/stats"), api("/api/runs")]);
  const box = $("#dash");
  if (!box) return;
  const by = s.by_decision || {};
  const total = s.completed || 0;
  const seg = (k, color) => (by[k] ? `<i style="width:${(by[k] / total) * 100}%;background:${color}" title="${DLABEL[k]}: ${by[k]}"></i>` : "");
  const filtered = runs.filter((r) => {
    const e = effective(r);
    const f = DASH.filter;
    if (f === "approved" && !["APPROVED", "APPROVED_WITH_NOTES"].includes(e)) return false;
    if (f === "hold" && !(r.decision === "ON_HOLD" && r.review_status === "pending")) return false;
    if (f === "rejected" && e !== "REJECTED") return false;
    const q = DASH.q.toLowerCase();
    return !q || [r.vendor_name, r.invoice_number, r.po_number, r.filename, r.id].some((v) => (v || "").toLowerCase().includes(q));
  });
  const active = document.activeElement?.id === "dashSearch";
  box.innerHTML = `
    <div class="kpis">
      <div class="card kpi"><div class="k">Invoices processed</div><div class="v">${s.completed}</div><div class="s">${s.failed ? s.failed + " failed · " : ""}avg ${s.avg_seconds ?? "—"}s per invoice</div></div>
      <div class="card kpi"><div class="k">Straight-through rate</div><div class="v">${s.straight_through_rate ?? "—"}${s.straight_through_rate != null ? "%" : ""}</div><div class="s">approved with no human touch</div></div>
      <div class="card kpi"><div class="k">Waiting for review</div><div class="v" style="color:var(--hold)">${s.pending_review}</div><div class="s">${inrShort(s.held_value)} on hold</div></div>
      <div class="card kpi"><div class="k">Approved for payment</div><div class="v" style="color:var(--pass)">${inrShort(s.approved_value)}</div><div class="s">incl. reviewer approvals</div></div>
      <div class="card kpi"><div class="k">Payments prevented</div><div class="v" style="color:var(--reject)">${inrShort(s.blocked_value)}</div><div class="s">duplicates & rejected invoices</div></div>
    </div>
    <div class="card card-pad" style="margin-bottom:18px">
      <h2>Decision mix</h2>
      <div class="mix">${total ? seg("APPROVED", "#16a34a") + seg("APPROVED_WITH_NOTES", "#eab308") + seg("ON_HOLD", "#f97316") + seg("REJECTED", "#dc2626") : ""}</div>
      <div class="bar-legend">${["APPROVED", "APPROVED_WITH_NOTES", "ON_HOLD", "REJECTED"].map((k, i) => `<span style="--c:${["#16a34a", "#eab308", "#f97316", "#dc2626"][i]}">${DLABEL[k]} · ${by[k] || 0}</span>`).join("")}</div>
    </div>
    <div class="toolbar">
      <div class="filters">${[["all", "All"], ["approved", "Approved"], ["hold", "Needs review"], ["rejected", "Rejected"]].map(([k, l]) => `<button data-f="${k}" class="${DASH.filter === k ? "active" : ""}">${l}</button>`).join("")}</div>
      <input class="search" id="dashSearch" placeholder="Search vendor, invoice no., PO…" value="${esc(DASH.q)}" />
      <span class="muted" style="margin-left:auto">${filtered.length} of ${runs.length} runs · auto-refreshing</span>
    </div>
    <div class="tbl-wrap"><table>
      <tr><th>Received</th><th>Invoice</th><th>Vendor</th><th class="num">Amount</th><th>PO</th><th>Outcome</th><th>Routed to</th><th>Read via</th><th class="num">Time</th></tr>
      ${filtered.map((r) => `<tr class="click" data-id="${esc(r.id)}">
        <td>${fmtTime(r.created_at)}</td>
        <td><div style="font-weight:600">${esc(r.invoice_number || "—")}</div><div class="muted mono" style="font-size:11.5px">${esc(r.id)}</div></td>
        <td>${esc(r.vendor_name || "—")}</td><td class="num">${inr(r.total)}</td>
        <td class="mono">${esc(r.po_number || "—")}${r.po_inferred ? ' <span class="pill-mini">inferred</span>' : ""}</td>
        <td>${decisionChip(r)}<div class="muted" style="font-size:12px;margin-top:4px;max-width:360px">${esc((r.summary || r.error || "").slice(0, 140))}${(r.summary || "").length > 140 ? "…" : ""}</div></td>
        <td style="font-size:12.5px">${esc(r.queue || "—")}</td>
        <td style="font-size:12px">${esc(r.extraction_method?.startsWith("pages | ")
          ? r.extraction_method.slice(8) : r.extraction_method || "-")}</td>
        <td class="num">${r.duration_ms ? (r.duration_ms / 1000).toFixed(1) + "s" : "…"}</td></tr>`).join("") || `<tr><td colspan="9" class="empty">No runs yet. <a href="#/process">Process an invoice →</a></td></tr>`}
    </table></div>`;
  box.querySelectorAll("[data-f]").forEach((b) => (b.onclick = () => { DASH.filter = b.dataset.f; paintDashboard(); }));
  const search = $("#dashSearch");
  search.oninput = () => { DASH.q = search.value; clearTimeout(paintDashboard._t); paintDashboard._t = setTimeout(paintDashboard, 200); };
  if (active) { search.focus(); search.setSelectionRange(search.value.length, search.value.length); }
  box.querySelectorAll("tr[data-id]").forEach((tr) => (tr.onclick = () => (location.hash = `#/run/${tr.dataset.id}`)));
  refreshBadge();
}

// ------------------------------------------------------------------ review queue
async function renderReview() {
  const runs = (await api("/api/runs")).filter((r) => r.decision === "ON_HOLD" && r.review_status === "pending");
  view.innerHTML = `<div class="page-head"><div><h1>Review queue</h1><p>Invoices the process would not pay on its own. Each one says why, and who should act.</p></div></div>
    ${runs.length ? runs.map((r) => `<div class="card qcard">
      <div><div class="who">${esc(r.vendor_name || "Unknown vendor")} · ${esc(r.invoice_number || "—")} · ${inr(r.total)}</div>
        <div style="margin-top:6px;color:var(--ink2)">${esc(r.summary)}</div>
        <div class="muted" style="margin-top:6px;font-size:12.5px"><b>Queue:</b> ${esc(r.queue)} · <b>Next:</b> ${esc(r.next_action)}</div></div>
      <div style="display:flex;flex-direction:column;gap:6px;align-items:flex-end">${decisionChip(r)}<a class="btn small" href="#/run/${esc(r.id)}">Open & decide →</a></div>
    </div>`).join("") : `<div class="card empty"><div style="font-size:30px">✓</div><h2 style="color:var(--ink)">Nothing waiting</h2><p>Held invoices appear here.</p></div>`}`;
  refreshBadge();
}

// ------------------------------------------------------------------ master data
async function renderMaster() {
  const m = await api("/api/master");
  view.innerHTML = `<div class="page-head"><div><h1>POs & vendors</h1><p>The procurement data the process checks against. PO consumption updates as invoices are approved.</p></div></div>
    <div class="card card-pad" style="margin-bottom:18px"><h2 style="margin-bottom:12px">Purchase orders & goods receipts</h2>
    <div class="tbl-wrap"><table><tr><th>PO</th><th>Vendor</th><th>Description</th><th>Status</th><th class="num">Value</th><th class="num">Billed</th><th style="width:180px">Consumed</th></tr>
    ${m.pos.map((p) => `<tr class="click" data-po="${esc(p.po_number)}"><td class="mono">${esc(p.po_number)}</td><td>${esc(p.vendor_name)}</td><td>${esc(p.description)}</td>
      <td><span class="chip ${p.status === "open" ? "s-pass" : "s-pending"}">${esc(p.status)}</span></td><td class="num">${inr(p.po_value)}</td><td class="num">${inr(p.billed)}<div class="muted" style="font-size:11.5px">${p.invoices} invoice(s)</div></td>
      <td><div class="bar"><i class="${p.consumed_pct > 100 ? "over" : "now"}" style="left:0;width:${Math.min(100, p.consumed_pct)}%"></i></div><div class="muted" style="font-size:11.5px;margin-top:3px">${p.consumed_pct}%</div></td></tr>
      <tr data-lines="${esc(p.po_number)}" hidden><td colspan="7" style="background:#fafbfc"><table><tr><th>#</th><th>Item</th><th>Description</th><th class="num">Unit price</th><th class="num">Ordered</th><th class="num">Received (GRN)</th><th class="num">Billed</th></tr>
      ${p.lines.map((l) => `<tr><td>${l.line_no}</td><td class="mono">${esc(l.item_code)}</td><td>${esc(l.description)}</td><td class="num">${inr(l.unit_price)}</td><td class="num">${qtyFmt(l.qty_ordered)} ${esc(l.uom)}</td><td class="num">${qtyFmt(l.qty_received)}</td><td class="num">${qtyFmt(l.qty_billed)}</td></tr>`).join("")}</table></td></tr>`).join("")}
    </table></div><div class="muted" style="font-size:12.5px;margin-top:8px">Click a PO to see its lines, goods receipts and billed quantities.</div></div>
    <div class="two">
      <div class="card card-pad"><h2 style="margin-bottom:12px">Vendor master</h2><div class="tbl-wrap"><table><tr><th>Vendor</th><th>GSTIN</th><th>Bank</th><th>Status</th></tr>
        ${m.vendors.map((v) => `<tr><td><div style="font-weight:600">${esc(v.name)}</div><div class="muted" style="font-size:12px">${esc(v.vendor_id)} · ${esc(v.category)}</div></td><td class="mono">${esc(v.gstin)}</td><td style="font-size:12.5px">${esc(v.bank_name)} ${esc(v.account_masked)}<div class="muted mono" style="font-size:11.5px">${esc(v.ifsc)}</div></td>
        <td><span class="chip ${v.status === "approved" ? "s-pass" : "s-reject"}">${esc(v.status)}</span></td></tr>`).join("")}</table></div></div>
      <div class="card card-pad"><h2 style="margin-bottom:12px">Invoices paid before go-live</h2><div class="tbl-wrap"><table><tr><th>Invoice</th><th>Vendor</th><th>Date</th><th>PO</th><th class="num">Total</th></tr>
        ${m.history.map((h) => `<tr><td class="mono">${esc(h.invoice_number)}</td><td>${esc(m.vendors.find((v) => v.vendor_id === h.vendor_id)?.name || h.vendor_id)}</td><td>${esc(h.invoice_date)}</td><td class="mono">${esc(h.po_number)}</td><td class="num">${inr(h.total)}</td></tr>`).join("")}</table></div>
        <p class="muted" style="font-size:12.5px">Used for duplicate detection and cumulative PO billing.</p></div>
    </div>`;
  view.querySelectorAll("tr[data-po]").forEach((tr) => (tr.onclick = () => { const l = view.querySelector(`tr[data-lines="${tr.dataset.po}"]`); l.hidden = !l.hidden; }));
}

// ------------------------------------------------------------------ boot
async function boot() {
  try {
    [CONFIG, SAMPLES] = await Promise.all([api("/api/config"), api("/api/samples")]);
    $("#buyerName").textContent = CONFIG.buyer.name;
    $("#engine").textContent = CONFIG.llm_enabled ? `${CONFIG.llm_provider} vision + payment rules` : "Vision provider required";
    $("#tolerances").textContent = `Price +${CONFIG.price_tolerance_pct}% · PO value +${CONFIG.po_value_tolerance_pct}%`;
  } catch (e) { toast("Could not reach the server: " + e.message, true); }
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
