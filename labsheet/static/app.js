"use strict";
// Review UI. Every string from documents or the model is inserted with textContent, never innerHTML.

// ack: the reviewer ticked "I have checked this document against the original" (flagged documents only).
// tour: id of the guided-tour sandbox while the tour runs (see tour.js); inflight: API calls under way.
const state = { tour: null, inflight: 0, reasonFor: null, pinned: null, csrf: null, docs: [], doc: null, order: [], sel: 0, page: 1, editing: false, ack: false, zoom: 1,
  // The value filter stays when another document is opened, to go through e.g. only Review values.
  filter: { statuses: new Set(), query: "" },
  listFilter: { query: "", toggles: new Set() } };
const $ = (id) => document.getElementById(id);

// Em and en dashes from documents or messages are shown as a plain hyphen.
const plain = (t) => String(t).replace(/[\u2013\u2014]/g, "-");

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined && text !== null) e.textContent = plain(text);
  if (cls) e.className = cls;
  return e;
}

// One message area under the top bar. Success messages disappear after 4 s, errors stay until closed,
// information stays until it is replaced. Everything is cleared when the user changes the view.
let messageTimer = null;
// opts.action = {label, run}: a button in the message (e.g. Undo); opts.timeout overrides 4 s.
let messageAction = null;
function message(text, kind = "success", opts = {}) {
  clearTimeout(messageTimer);
  const box = $("messages");
  $("message-text").textContent = plain(text || "");
  box.className = kind;
  box.hidden = !text;
  $("message-close").hidden = kind !== "error";
  messageAction = opts.action || null;
  const act = $("message-action");
  act.hidden = !messageAction;
  act.textContent = messageAction ? messageAction.label : "";
  // During the guided tour nothing changes on a timer behind the person's back.
  if (kind === "success" && !state.tour) messageTimer = setTimeout(clearMessages, opts.timeout || 4000);
}
function clearMessages() {
  clearTimeout(messageTimer);
  messageAction = null;
  $("messages").hidden = true;
  $("message-text").textContent = "";
  $("message-action").hidden = true;
}

async function api(path, options = {}) {
  const opts = { ...options, headers: { ...(options.headers || {}) } };
  if (opts.method && opts.method !== "GET") opts.headers["X-CSRF-Token"] = state.csrf;
  // During the guided tour every request goes to the tour's own copy of the sample documents.
  if (state.tour && !("X-Tour-Session" in opts.headers)) opts.headers["X-Tour-Session"] = state.tour;
  state.inflight += 1;
  try {
    const res = await fetch(path, opts);
    if (!res.ok) {
      let detail = res.statusText;
      try { detail = (await res.json()).detail || detail; } catch (e) { /* not JSON */ }
      throw new Error(detail);
    }
    return await res.json();
  } finally {
    state.inflight -= 1;
  }
}
// Links and images cannot send headers; during the tour they name the sandbox in the query string.
const tourQuery = (sep) => (state.tour ? `${sep}tour=${encodeURIComponent(state.tour)}` : "");

// Labels shown to people; internal names (auto_ok, pdf_text, image+ocr) never appear in the UI.
const STATUS_LABEL = { critical: "Critical", needs_review: "Review", auto_ok: "OK", confirmed: "Confirmed", corrected: "Corrected" };
const KIND_LABEL = { pdf_text: "PDF", pdf_scan: "Scan", photo: "Photo" };
const SENT_LABEL = { text: "Sent to model: masked text", "image+ocr": "Sent to model: masked image + OCR" };
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
// Case- and accent-insensitive matching: "trojglicerydy" finds "Trójglicerydy".
const fold = (t) => String(t || "").toLowerCase().replace(/ł/g, "l").normalize("NFD").replace(/[\u0300-\u036f]/g, "");
const sentence = (t) => { const s = String(t || "").trim(); return !s || /[.!?]$/.test(s) ? s : `${s}.`; };

// Computed values: fixed decimals from the analyte dictionary (served with each value), dot separator.
function num(x, decimals) {
  if (x === null || x === undefined) return "";
  const s = Number(x).toFixed(decimals);
  return /^-0(\.0+)?$/.test(s) ? s.slice(1) : s;
}

// ---------------------------------------------------------------- document list

// ---------------------------------------------------------------- document list filter
// Search by file name and laboratory; toggles show documents that need attention (Critical or
// Review values), are flagged, or are done (every value confirmed or corrected). Several toggles
// show documents matching any of them.

const LIST_TOGGLES = {
  needs: { label: "Needs attention", test: (d) => (d.counts.critical || 0) + (d.counts.needs_review || 0) > 0 },
  flagged: { label: "Flagged", test: (d) => d.doc_flags.length > 0 },
  done: { label: "Done", test: (d) => {
    const total = Object.values(d.counts).reduce((a, b) => a + b, 0);
    return total > 0 && (d.counts.confirmed || 0) + (d.counts.corrected || 0) === total;
  } },
};

function docMatches(d) {
  const f = state.listFilter;
  const q = fold(f.query.trim());
  if (q && !fold(`${d.source_file} ${d.lab_name || ""}`).includes(q)) return false;
  if (f.toggles.size && ![...f.toggles].some((k) => LIST_TOGGLES[k].test(d))) return false;
  return true;
}

function applyListFilter() {
  const box = $("doc-toggles");
  box.replaceChildren();
  for (const [key, t] of Object.entries(LIST_TOGGLES)) {
    const b = el("button", `${t.label} (${state.docs.filter(t.test).length})`, "toggle");
    b.type = "button";
    b.dataset.key = key;
    b.setAttribute("aria-pressed", String(state.listFilter.toggles.has(key)));
    b.addEventListener("click", () => {
      if (state.listFilter.toggles.has(key)) state.listFilter.toggles.delete(key);
      else state.listFilter.toggles.add(key);
      applyListFilter();
    });
    box.append(b);
  }
  let shown = 0;
  for (const li of $("doc-list").children) {
    const d = state.docs.find((x) => x.id === li.dataset.id);
    li.hidden = !(d && docMatches(d));
    if (!li.hidden) shown += 1;
  }
  $("list-empty").hidden = shown > 0 || !state.docs.length;
  $("list-filters").hidden = !state.docs.length;
}

function clearListFilter() {
  state.listFilter.query = "";
  state.listFilter.toggles.clear();
  $("doc-search").value = "";
  applyListFilter();
}

$("doc-search").addEventListener("input", (ev) => {
  state.listFilter.query = ev.target.value;
  applyListFilter();
});
$("doc-search").addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") { ev.preventDefault(); clearListFilter(); ev.target.blur(); }
  else if (ev.key === "Enter") { ev.preventDefault(); ev.target.blur(); }
});
$("list-clear").addEventListener("click", clearListFilter);

async function loadList(selectId) {
  state.docs = await api("/api/documents");
  const list = $("doc-list");
  list.replaceChildren();
  for (const d of state.docs) {
    const li = el("li");
    li.dataset.id = d.id;
    li.append(el("div", d.source_file, "file"));
    li.append(el("div", [d.lab_name || "Unknown lab", d.collected_at || "No date", KIND_LABEL[d.kind]].join(" · "), "meta"));
    const counts = el("div");
    for (const s of ["critical", "needs_review", "auto_ok", "confirmed", "corrected"]) {
      if (d.counts[s]) counts.append(el("span", `${d.counts[s]} ${STATUS_LABEL[s]}`, `pill ${s}`));
    }
    if (d.doc_flags.length) counts.append(el("span", "Document flagged", "pill critical"));
    li.append(counts);
    li.addEventListener("click", () => { clearMessages(); toggleList(false); openDoc(d.id); });
    list.append(li);
  }
  applyListFilter();
  $("empty").hidden = state.docs.length > 0;
  if (!state.docs.length) { $("viewer").hidden = true; $("compare").hidden = true; }
  if (selectId) openDoc(selectId);
}

// ---------------------------------------------------------------- document view

async function openDoc(id, keepSel) {
  const doc = await api(`/api/documents/${encodeURIComponent(id)}`);
  state.doc = doc;
  state.order = doc.review_order;
  if (!keepSel) state.sel = 0;
  state.editing = false;
  $("compare").hidden = true;
  $("viewer").hidden = false;
  for (const li of $("doc-list").children) li.classList.toggle("active", li.dataset.id === id);
  const meta = [doc.lab_name || "Unknown lab", doc.collected_at ? `Collected ${doc.collected_at}` : "No collection date",
    KIND_LABEL[doc.kind], SENT_LABEL[doc.input_sent_to_model] || "Nothing sent to model"];
  // One line of metadata; when it does not fit, the laboratory name is shortened with an ellipsis.
  const metaLine = el("div", undefined, "doc-meta");
  meta.forEach((part, i) => {
    if (i) metaLine.append(el("span", "·", "meta-sep"));
    const span = el("span", part, i === 0 ? "meta-lab" : "meta-part");
    span.title = plain(part);
    metaLine.append(span);
  });
  $("doc-head").replaceChildren(el("h2", doc.source_file, "doc-title"), metaLine);
  state.ack = false;
  toggleFullscreen(false);
  setZoom(1);
  // The legend describes the key, not the button state; only the kind of document changes it.
  $("key-a").textContent = doc.warning ? "confirm visible values (after the check above)" : "confirm visible OK values";
  renderWarning(doc.warning);
  $("page-nav").hidden = doc.pages <= 1;  // one page: no page navigation
  $("page-count").textContent = `/ ${doc.pages}`;
  renderTable();
  select(state.sel);
}

// Warning above a flagged document: what was found and where, what was sent, what it means.
function renderWarning(w) {
  const box = $("doc-flags");
  box.replaceChildren();
  if (!w) return;
  const banner = el("div", undefined, "banner");
  banner.append(el("div", "This document is flagged.", "banner-title"));
  const list = el("ul");
  for (const item of w.items) {
    const li = el("li");
    li.append(el("span", item.title, "banner-item"));
    for (const d of item.details) li.append(el("div", d, "banner-detail"));
    list.append(li);
  }
  banner.append(list);
  banner.append(el("p", w.sent));
  banner.append(el("p", w.consequence, "banner-consequence"));
  // Confirming everything at once is possible only after the reviewer says they checked the original.
  const actions = el("div", undefined, "banner-actions");
  const label = el("label", undefined, "ack");
  const check = el("input");
  check.type = "checkbox";
  check.id = "flag-ack";
  check.checked = state.ack;
  label.append(check, el("span", "I have checked this document against the original"));
  const button = el("button", "Confirm all values");
  button.type = "button";
  button.id = "confirm-all";
  button.disabled = !state.ack;
  check.addEventListener("change", () => {
    state.ack = check.checked;
    updateBulk();
    if (check.checked) clearMessages();
  });
  button.addEventListener("click", () => confirmAllFlagged().catch((e) => message(sentence(e.message), "error")));
  actions.append(label, button);
  banner.append(actions);
  box.append(banner);
}

const ackQuery = () => (state.doc && state.doc.warning && state.ack ? "?acknowledged=true" : "");

async function confirmAllFlagged() {
  if (!state.ack) {
    message("First tick “I have checked this document against the original” in the warning above the table; "
      + "then press A or use the confirm button there.", "info");
    return;
  }
  const targets = bulkTargets();
  const filtered = filterActive();
  if (!targets.length) {
    nothingToBulkConfirm(filtered ? "There are no visible values to confirm." : "There are no values left to confirm.");
    return;
  }
  const res = await api(`/api/documents/${state.doc.id}/confirm-all`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ acknowledged: true, indices: targets }),
  });
  await refreshAfterChange(0);
  bulkDone(res, filtered ? "visible value" : "value", filtered ? "visible values" : "values",
    filtered ? "There are no visible values to confirm." : "There are no values left to confirm.");
}

// Dashed boxes where hidden text sits on the current page (different from the value box).
function renderHiddenBoxes() {
  const layer = $("hidden-boxes");
  layer.replaceChildren();
  const w = state.doc && state.doc.warning;
  if (!w) return;
  for (const b of w.boxes) {
    if (b.page !== state.page) continue;
    const [x0, y0, x1, y1] = b.bbox;
    const d = el("div", undefined, "hidden-box");
    d.title = "Hidden text";
    d.style.left = `${x0 * 100}%`;
    d.style.top = `${y0 * 100}%`;
    d.style.width = `${Math.max(x1 - x0, 0.01) * 100}%`;
    d.style.height = `${Math.max(y1 - y0, 0.006) * 100}%`;
    layer.append(d);
  }
}

// Page navigation like on web pages: ‹  2 / 6  ›. The counter always shows the page on screen.
function updatePager() {
  const pages = state.doc ? state.doc.pages : 1;
  $("page-input").value = String(state.page);
  $("page-prev").disabled = state.page <= 1;
  $("page-next").disabled = state.page >= pages;
}

function goToPage(n) {
  if (!state.doc) return;
  const target = Math.min(state.doc.pages, Math.max(1, Math.round(n)));
  if (Number.isFinite(target)) showPage(target);
  updatePager();
}

$("page-prev").addEventListener("click", () => goToPage(state.page - 1));
$("page-next").addEventListener("click", () => goToPage(state.page + 1));
$("page-input").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter") {
    ev.preventDefault();
    const n = parseInt(ev.target.value, 10);
    if (Number.isFinite(n)) goToPage(n); else updatePager();
    ev.target.select();
  } else if (ev.key === "Escape") {
    ev.preventDefault();
    updatePager();
    ev.target.blur();
  }
});
$("page-input").addEventListener("blur", updatePager);
// PageUp / PageDown as an extra when the preview has focus; everything also works with the mouse.
$("page-scroll").addEventListener("keydown", (ev) => {
  if (ev.key === "PageDown") { ev.preventDefault(); goToPage(state.page + 1); }
  else if (ev.key === "PageUp") { ev.preventDefault(); goToPage(state.page - 1); }
});

function showPage(n) {
  // The tour copy has the same document ids, so the source (real or tour) is part of the key.
  const source = `${state.doc.id}${tourQuery("?")}`;
  if (state.page === n && $("page-img").dataset.doc === source) { renderHiddenBoxes(); updatePager(); return; }
  state.page = n;
  const img = $("page-img");
  img.dataset.doc = source;
  img.src = `/api/documents/${encodeURIComponent(state.doc.id)}/pages/${n}${tourQuery("?")}`;
  renderHiddenBoxes();
  updatePager();
}

// ---------------------------------------------------------------- value filter

const FILTER_STATUSES = ["critical", "needs_review", "auto_ok", "confirmed", "corrected"];
const filterActive = () => state.filter.statuses.size > 0 || state.filter.query.trim() !== "";

function matches(idx) {
  if (idx === state.pinned) return true;  // the row whose status Enter just changed stays in view
  const m = state.doc.measurements[idx];
  const f = state.filter;
  if (f.statuses.size && !f.statuses.has(m.status)) return false;
  const q = fold(f.query.trim());
  if (!q) return true;
  const disp = state.doc.display[idx];
  return fold(disp.name).includes(q) || fold(disp.raw_name).includes(q);
}

const visiblePositions = () => state.order.map((idx, pos) => (matches(idx) ? pos : -1)).filter((p) => p >= 0);

function renderFilters() {
  const box = $("status-filters");
  box.replaceChildren();
  const counts = {};
  for (const m of state.doc.measurements) counts[m.status] = (counts[m.status] || 0) + 1;
  const toggle = (label, pressed, onClick) => {
    const b = el("button", label, "toggle");
    b.type = "button";
    b.setAttribute("aria-pressed", String(pressed));
    b.addEventListener("click", onClick);
    box.append(b);
  };
  toggle(`All (${state.doc.measurements.length})`, state.filter.statuses.size === 0, () => {
    state.filter.statuses.clear();
    applyFilter();
  });
  for (const s of FILTER_STATUSES) {
    toggle(`${STATUS_LABEL[s]} (${counts[s] || 0})`, state.filter.statuses.has(s), () => {
      if (state.filter.statuses.has(s)) state.filter.statuses.delete(s);
      else state.filter.statuses.add(s);
      applyFilter();
    });
  }
  const search = $("value-search");
  if (search.value !== state.filter.query) search.value = state.filter.query;
}

function applyFilter() {
  state.pinned = null;
  applyFilterRows();
  select(state.sel);
}

// ---------------------------------------------------------------- bulk confirmation
// A and the bulk buttons confirm exactly the rows the reviewer can see. Critical values are never
// confirmed in bulk, only one by one.

function bulkTargets() {
  const flagged = Boolean(state.doc.warning);
  const allowed = flagged ? ["auto_ok", "needs_review"] : ["auto_ok"];
  return visiblePositions().map((pos) => state.order[pos])
    .filter((idx) => allowed.includes(state.doc.measurements[idx].status));
}

function bulkLabel() {
  const n = bulkTargets().length;
  const filtered = filterActive();
  if (state.doc.warning) {
    if (!n) return filtered ? "No visible values to confirm" : "No values to confirm";
    return filtered ? `Confirm ${plural(n, "visible value", "visible values")}` : `Confirm all values (${n})`;
  }
  if (!n) return filtered ? "No visible OK values to confirm" : "No OK values to confirm";
  return filtered ? `Confirm ${plural(n, "visible OK value", "visible OK values")}` : `Confirm all OK values (${n})`;
}

// Bulk button: the count of what it will confirm; "All values reviewed" when nothing is left;
// hidden when there is nothing to confirm in the current view (e.g. only Critical values shown).
function updateBulk() {
  if (!state.doc) return;
  const label = bulkLabel();
  const n = bulkTargets().length;
  const allReviewed = state.doc.measurements.every((m) => ["confirmed", "corrected"].includes(m.status));
  const hasCritical = visiblePositions().some((pos) => state.doc.measurements[state.order[pos]].status === "critical");
  const note = hasCritical ? "Critical values are confirmed one by one." : "";
  for (const button of [$("bulk-confirm"), $("confirm-all")]) {
    if (!button) continue;
    const isBanner = button.id === "confirm-all";
    const unusable = isBanner ? !state.doc.warning : Boolean(state.doc.warning);
    button.textContent = n ? label : "All values reviewed";
    button.hidden = unusable || (!n && !allReviewed);
    button.disabled = !n || (isBanner && !state.ack);
    button.title = note;
  }
}

$("bulk-confirm").addEventListener("click", () => confirmAllAutoOk().catch((e) => message(sentence(e.message), "error")));

function clearFilters() {
  state.filter.statuses.clear();
  state.filter.query = "";
  $("value-search").value = "";
  applyFilter();
}

$("value-search").addEventListener("input", (ev) => {
  state.filter.query = ev.target.value;
  applyFilter();
});
$("value-search").addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") { ev.preventDefault(); clearFilters(); ev.target.blur(); }
  else if (ev.key === "Enter" || ev.key === "ArrowDown") { ev.preventDefault(); ev.target.blur(); }
});
$("filter-clear").addEventListener("click", clearFilters);

function renderTable() {
  const tbody = $("values").tBodies[0];
  tbody.replaceChildren();
  state.order.forEach((idx, pos) => {
    const m = state.doc.measurements[idx];
    const tr = el("tr", undefined, m.status);
    tr.dataset.pos = pos;
    const status = el("td", undefined, "status c-status");
    const label = el("span", STATUS_LABEL[m.status], `pill ${m.status}`);
    const why = reasonsFor(idx);
    if (why.length) label.title = plain(why[0]);  // short reason; the full list is shown under the selected row
    status.append(label);
    tr.append(status);
    const disp = state.doc.display[idx];
    tr.append(paramCell(disp.name, disp.in_dictionary ? disp.raw_name : "not in dictionary"));
    tr.append(cell(m.value_raw, "num c-printed"));
    tr.append(cell(disp.unit || "", "c-unit"));
    // A non-breaking space keeps the number with its unit; the unit may break only after a slash.
    tr.append(cell(m.value_canonical !== null ? `${num(m.value_canonical, disp.decimals)}\u00a0${disp.canonical_unit || ""}`.trim() : "", "num c-canonical"));
    tr.append(cell(disp.reference, "c-ref"));
    // Edit and Confirm, or Undo once a person has decided, sit in the row itself (shown for the
    // selected row and on hover). A reviewed value can still be edited with E.
    const actions = el("td", undefined, "c-actions");
    tr.tabIndex = -1;  // focus returns here after the reason field is cancelled
    const edit = document.createElement("button");
    edit.type = "button";
    edit.className = "edit";
    edit.title = "Edit value (E)";
    edit.setAttribute("aria-label", "Edit value");
    edit.append(pencilIcon());
    edit.addEventListener("click", (ev) => {  // the same as E, so a Critical value still needs a reason
      ev.stopPropagation();
      if (state.editing) return;
      select(pos, { scroll: false });
      startEdit();
    });
    if (!["confirmed", "corrected"].includes(m.status)) {
      const ok = document.createElement("button");
      ok.type = "button";
      ok.className = "confirm";
      ok.title = m.status === "critical" ? "Confirm with a reason (Enter)" : "Confirm (Enter)";
      ok.setAttribute("aria-label", "Confirm");
      ok.append(checkIcon());
      ok.addEventListener("click", (ev) => {
        ev.stopPropagation();
        select(pos, { scroll: false });
        toggleSelected().catch((e) => message(sentence(e.message), "error"));
      });
      actions.append(edit, ok);
    } else {
      const undo = el("button", "Undo", "undo");
      undo.type = "button";
      undo.title = "Undo this decision (U)";
      undo.addEventListener("click", (ev) => {
        ev.stopPropagation();
        select(pos);
        undoSelected().catch((e) => message(sentence(e.message), "error"));
      });
      actions.append(undo);
    }
    tr.append(actions);
    tr.addEventListener("click", () => {
      if (state.pinned !== null && state.pinned !== undefined && state.order[pos] !== state.pinned) {
        state.pinned = null;
        applyFilterRows();
      }
      select(pos);
    });
    tbody.append(tr);
  });
  fitStatusColumn();
  applyFilterRows();
  applyColumns();
}

// The Status column is as wide as the longest label (in the current font and zoom), so a label such
// as "Confirmed" never breaks.
function fitStatusColumn() {
  const th = document.querySelector("#values th.c-status");
  if (!th) return;
  const probe = el("span", undefined, "pill");
  probe.style.position = "absolute";
  probe.style.visibility = "hidden";
  document.body.append(probe);
  let widest = 0;
  for (const label of Object.values(STATUS_LABEL)) {
    probe.textContent = label;
    widest = Math.max(widest, probe.getBoundingClientRect().width);
  }
  probe.remove();
  const td = document.querySelector("#values td.c-status");
  const cs = getComputedStyle(td || th);
  const extra = parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight) + parseFloat(cs.borderLeftWidth || "0");
  state.statusWidth = Math.ceil(widest + extra + 4);
}
window.addEventListener("resize", () => { if (state.doc) fitStatusColumn(); });

// ---------------------------------------------------------------- resizable layout
// Panel widths (document list, page preview) and column widths are dragged with the mouse and kept
// in localStorage. Parameter takes the rest of the table and keeps at least PARAM_MIN; Status is at
// least as wide as its longest label. Storage errors fall back to the default layout.

const LAYOUT_KEY = "labsheet.layout.v1";
const PARAM_MIN = 140, COL_MIN = 48, SIDEBAR_MIN = 180, SIDEBAR_MAX = 480, PAGE_MIN = 240, PANEL_MIN = 420;
const RESIZABLE = ["c-status", "c-printed", "c-unit", "c-canonical", "c-ref"];

function loadLayout() {
  try {
    const raw = JSON.parse(localStorage.getItem(LAYOUT_KEY) || "{}");
    const num = (v) => (typeof v === "number" && Number.isFinite(v) && v > 0 ? v : null);
    const cols = {};
    for (const [k, v] of Object.entries(raw.cols || {})) if (RESIZABLE.includes(k) && num(v)) cols[k] = v;
    return { sidebar: num(raw.sidebar), page: num(raw.page), cols };
  } catch (e) {
    return { sidebar: null, page: null, cols: {} };
  }
}

function saveLayout() {
  try { localStorage.setItem(LAYOUT_KEY, JSON.stringify(state.layout)); } catch (e) { /* storage unavailable */ }
}

state.layout = loadLayout();

const NARROW = 1100;  // CSS px; below this the document list folds away (960 px, or 1280 px at 125%)
const NARROW_PAGE = 260;  // default page preview width in a narrow window

function applyPanels() {
  const sidebar = $("sidebar");
  const wrap = $("page-wrap");
  const narrow = window.innerWidth < NARROW;
  document.body.classList.toggle("narrow", narrow);
  if (!narrow) document.body.classList.remove("list-open");
  const mainW = document.querySelector("main").clientWidth;
  if (state.layout.sidebar) {
    sidebar.style.width = `${Math.min(SIDEBAR_MAX, Math.max(SIDEBAR_MIN, state.layout.sidebar))}px`;
  } else sidebar.style.width = "";
  if (state.layout.page || narrow) {
    const viewerW = mainW - (narrow ? 0 : sidebar.getBoundingClientRect().width) - 10;
    const max = Math.max(PAGE_MIN, viewerW - PANEL_MIN);
    wrap.style.width = `${Math.min(max, Math.max(PAGE_MIN, state.layout.page || NARROW_PAGE))}px`;
  } else wrap.style.width = "";
}

const visibleHeaders = () => [...document.querySelectorAll("#values thead th")].filter((th) => th.offsetParent !== null);
const colKey = (th) => [...th.classList].find((c) => c.startsWith("c-"));
const colMin = (key) => (key === "c-status" ? state.statusWidth || COL_MIN : COL_MIN);

const DEFAULT_COL = { "c-printed": 84, "c-unit": 84, "c-canonical": 116, "c-ref": 76 };
const PARAM_ROOM = PARAM_MIN + 4;
const ACTIONS_W = 60;  // the actions column: Edit and Confirm, or Undo  // the 3px status bar of the row takes a little of the table width
// Canonical is by default as wide as its widest value on one line, so it does not wrap while
// Reference and Unit can still make room.
function canonicalNatural() {
  let widest = 0;
  for (const td of document.querySelectorAll("#values tbody tr[data-pos]:not([hidden]) td.c-canonical")) {
    if (td.textContent) widest = Math.max(widest, naturalWidth(td));
  }
  const th = document.querySelector("#values th.c-canonical");
  return Math.max(widest, th ? naturalWidth(th) : 0);
}

const colWidth = (key) => {
  if (key === "c-status") return Math.max(state.statusWidth || COL_MIN, state.layout.cols[key] || 0);
  if (key === "c-canonical" && !state.layout.cols[key]) return Math.max(DEFAULT_COL[key], state.canonicalNatural || 0);
  return Math.max(COL_MIN, state.layout.cols[key] || DEFAULT_COL[key]);
};

// Decide which columns fit and set every width explicitly. Parameter keeps at least PARAM_MIN:
// Reference is dropped first, then Unit (the unit is still shown in Canonical), and only then are
// the other columns narrowed.
function applyColumns(remeasure = true) {
  const table = $("values");
  if (remeasure) state.canonicalNatural = canonicalNatural();
  const panel = $("panel");
  const pcs = getComputedStyle(panel);
  const available = panel.clientWidth - parseFloat(pcs.paddingLeft) - parseFloat(pcs.paddingRight);
  const base = ACTIONS_W + ["c-status", "c-printed", "c-canonical"].reduce((sum, k) => sum + colWidth(k), 0);
  const withUnit = base + colWidth("c-unit");
  const hideRef = withUnit + colWidth("c-ref") + PARAM_ROOM > available;
  const hideUnit = hideRef && withUnit + PARAM_ROOM > available;
  table.classList.toggle("hide-ref", hideRef);
  table.classList.toggle("hide-unit", hideUnit);
  const shown = RESIZABLE.filter((k) => !(k === "c-ref" && hideRef) && !(k === "c-unit" && hideUnit));
  const widths = Object.fromEntries(shown.map((k) => [k, colWidth(k)]));
  let deficit = ACTIONS_W + Object.values(widths).reduce((a, b) => a + b, 0) + PARAM_ROOM - available;
  // Narrow the other columns before Canonical, so Canonical is the last to wrap.
  const order = [...shown].sort((a, b) => (a === "c-canonical") - (b === "c-canonical") || widths[b] - widths[a]);
  for (const k of order) {
    if (deficit <= 0) break;
    const shrink = Math.min(deficit, widths[k] - colMin(k));
    if (shrink > 0) { widths[k] -= shrink; deficit -= shrink; }
  }
  for (const th of table.tHead.rows[0].cells) {
    const key = colKey(th);
    if (key in widths) th.style.width = `${widths[key]}px`;
    if (key === "c-actions") th.style.width = `${ACTIONS_W}px`;
  }
}

function setupColumnHandles() {
  for (const th of $("values").tHead.rows[0].cells) {
    if (th.querySelector(".col-resize") || th.classList.contains("c-actions")) continue;
    const handle = el("span", undefined, "col-resize");
    handle.title = "Drag to resize, double click to fit";
    th.append(handle);
    handle.addEventListener("mousedown", (ev) => startColumnDrag(ev, th, handle));
    handle.addEventListener("dblclick", (ev) => { ev.preventDefault(); ev.stopPropagation(); fitColumn(th); });
  }
}

// Dragging a header edge: the column grows or shrinks and Parameter takes up the difference.
// Parameter's own edge moves the boundary with the next visible column.
function startColumnDrag(ev, th, handle) {
  if (ev.button !== 0) return;
  ev.preventDefault();
  ev.stopPropagation();
  const headers = visibleHeaders();
  const key = colKey(th);
  const target = key === "c-param" ? headers[headers.indexOf(th) + 1] : th;
  if (!target) return;
  const tkey = colKey(target);
  const sign = key === "c-param" ? -1 : 1;
  const startX = ev.clientX;
  const startW = target.getBoundingClientRect().width;
  const paramStart = $("values").querySelector("th.c-param").getBoundingClientRect().width;
  handle.classList.add("dragging");
  document.body.classList.add("resizing");
  const onMove = (e) => {
    const dx = (e.clientX - startX) * sign;
    const grow = Math.min(dx, paramStart - PARAM_MIN);  // never squeeze Parameter below its minimum
    const w = Math.max(colMin(tkey), startW + grow);
    target.style.width = `${w}px`;
    state.layout.cols[tkey] = Math.round(w);
  };
  const onUp = () => {
    window.removeEventListener("mousemove", onMove);
    window.removeEventListener("mouseup", onUp);
    handle.classList.remove("dragging");
    document.body.classList.remove("resizing");
    saveLayout();
  };
  window.addEventListener("mousemove", onMove);
  window.addEventListener("mouseup", onUp);
}

// Width of a cell's content on one line, including its padding.
function naturalWidth(cell) {
  const cs = getComputedStyle(cell);
  const pad = parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight) + parseFloat(cs.borderLeftWidth || "0");
  const probe = el("span");
  probe.style.cssText = "position:absolute;visibility:hidden;white-space:nowrap;";
  document.body.append(probe);
  let widest = 0;
  const parts = cell.querySelectorAll(".param-name, .param-sub, .pill");
  for (const part of parts.length ? parts : [cell]) {
    const pcs = getComputedStyle(part);
    probe.style.font = pcs.font;
    probe.style.padding = part === cell ? "0" : `0 ${pcs.paddingRight} 0 ${pcs.paddingLeft}`;
    probe.textContent = part === cell ? cell.textContent : part.textContent;
    widest = Math.max(widest, probe.getBoundingClientRect().width);
  }
  probe.remove();
  return Math.ceil(widest + pad + 2);
}

// Double click on a header edge: fit the column to its widest content.
function fitColumn(th) {
  const key = colKey(th);
  if (!RESIZABLE.includes(key)) return;
  const index = [...th.parentElement.cells].indexOf(th);
  let widest = naturalWidth(th);
  for (const row of $("values").tBodies[0].querySelectorAll("tr[data-pos]")) {
    if (!row.hidden && row.cells[index]) widest = Math.max(widest, naturalWidth(row.cells[index]));
  }
  state.layout.cols[key] = Math.max(colMin(key), widest);
  saveLayout();
  applyColumns();
}

function startPanelDrag(ev, which) {
  if (ev.button !== 0) return;
  ev.preventDefault();
  const splitter = ev.currentTarget;
  const panelEl = which === "sidebar" ? $("sidebar") : $("page-wrap");
  const startX = ev.clientX;
  const startW = panelEl.getBoundingClientRect().width;
  splitter.classList.add("dragging");
  document.body.classList.add("resizing");
  const onMove = (e) => {
    state.layout[which] = Math.round(startW + e.clientX - startX);
    applyPanels();
    state.layout[which] = Math.round(panelEl.getBoundingClientRect().width);  // keep the clamped value
    if (state.doc) applyColumns();
  };
  const onUp = () => {
    window.removeEventListener("mousemove", onMove);
    window.removeEventListener("mouseup", onUp);
    splitter.classList.remove("dragging");
    document.body.classList.remove("resizing");
    saveLayout();
  };
  window.addEventListener("mousemove", onMove);
  window.addEventListener("mouseup", onUp);
}

// Shortcuts: a small list under the button instead of a legend line above the table.
function toggleShortcuts(open) {
  const keys = $("keys");
  const show = open === undefined ? keys.hidden : open;
  keys.hidden = !show;
  $("shortcuts-toggle").setAttribute("aria-expanded", String(show));
}
$("shortcuts-toggle").addEventListener("click", (ev) => { ev.stopPropagation(); toggleShortcuts(); });
document.addEventListener("click", (ev) => {
  if (!$("keys").hidden && !ev.target.closest("#keys")) toggleShortcuts(false);
});

function toggleList(open) {
  const show = open === undefined ? !document.body.classList.contains("list-open") : open;
  document.body.classList.toggle("list-open", show);
  $("list-toggle").setAttribute("aria-expanded", String(show));
}
$("list-toggle").addEventListener("click", (ev) => { ev.stopPropagation(); toggleList(); });
document.addEventListener("click", (ev) => {
  if (document.body.classList.contains("list-open") && !ev.target.closest("#sidebar, #list-toggle, #tour-card")) toggleList(false);
});

$("split-sidebar").addEventListener("mousedown", (ev) => startPanelDrag(ev, "sidebar"));
$("split-page").addEventListener("mousedown", (ev) => startPanelDrag(ev, "page"));
$("reset-layout").addEventListener("click", () => {
  state.layout = { sidebar: null, page: null, cols: {} };
  try { localStorage.removeItem(LAYOUT_KEY); } catch (e) { /* storage unavailable */ }
  applyPanels();
  if (state.doc) { fitStatusColumn(); applyColumns(); }
  message("The layout was reset.");
});
window.addEventListener("resize", () => { applyPanels(); if (state.doc) applyColumns(); });
setupColumnHandles();
applyPanels();

// Hide rows that the filter excludes (without re-selecting; select() is called by the caller).
function applyFilterRows() {
  for (const r of $("values").tBodies[0].querySelectorAll("tr[data-pos]")) {
    r.hidden = !matches(state.order[Number(r.dataset.pos)]);
  }
  renderFilters();
  $("filter-empty").hidden = visiblePositions().length > 0;
  updateBulk();
}

// Why a value needs a look, as full sentences.
function reasonsFor(idx) {
  return state.doc.display[idx].reasons;
}

// A table cell that wraps instead of cutting. Units may break after a slash ("ml/min/" + "1.73 m²").
function cell(text, cls) {
  const td = el("td", undefined, cls);
  // "1.73 m²" stays together, so the unit breaks after a slash rather than before "m²".
  const parts = plain(text || "").replace(/(\d) (m²)/g, "$1\u00a0$2").split("/");
  parts.forEach((part, i) => {
    td.append(document.createTextNode(i < parts.length - 1 ? `${part}/` : part));
    if (i < parts.length - 1) td.append(document.createElement("wbr"));
  });
  return td;
}

// Parameter: canonical English name, with the name from the document (or a note) below in small grey text.
function paramCell(name, sub) {
  const td = el("td", undefined, "param c-param");
  const main = el("div", name, "param-name");
  main.title = plain(name);
  td.append(main);
  if (sub) {
    const s = el("div", sub, "param-sub");
    s.title = plain(sub);
    td.append(s);
  }
  return td;
}

const rowAt = (pos) => $("values").tBodies[0].querySelector(`tr[data-pos="${pos}"]`);

// Select the visible row at `pos`, or the next visible one after it (or the last visible one).
function select(pos, opts = {}) {
  const scroll = opts.scroll !== false;
  const tbody = $("values").tBodies[0];
  for (const r of tbody.querySelectorAll("tr.reason")) r.remove();
  const visible = visiblePositions();
  if (!visible.length) {
    for (const r of tbody.rows) r.classList.remove("selected");
    $("bbox").style.display = "none";
    showPage(state.page || 1);
    return;
  }
  state.sel = visible.find((p) => p >= pos) ?? visible[visible.length - 1];
  for (const r of tbody.rows) r.classList.toggle("selected", Number(r.dataset.pos) === state.sel);
  const row = rowAt(state.sel);
  const idxSel = state.order[state.sel];
  if (state.reasonFor && state.reasonFor.idx !== idxSel) state.reasonFor = null;  // moved away: close it
  const why = reasonsFor(idxSel);
  const note = state.doc.display[idxSel].review_note;
  if (row && (why.length || note || state.reasonFor)) {
    const tr = el("tr", undefined, `reason ${row.classList.contains("critical") ? "critical" : ""}`);
    const td = el("td");
    td.colSpan = row.cells.length;
    const wrap = el("div", undefined, "reason-body");
    const list = el("ul");
    for (const w of why) list.append(el("li", w));
    if (note) list.append(el("li", `Review note: ${note}`, "review-note"));
    if (list.children.length) wrap.append(list);
    td.append(wrap);
    if (state.reasonFor) td.append(reasonEditor(state.reasonFor));
    tr.append(td);
    row.after(tr);
  }
  if (row && scroll) (row.nextElementSibling && row.nextElementSibling.classList.contains("reason")
    ? row.nextElementSibling : row).scrollIntoView({ block: "nearest" });
  const m = state.doc.measurements[state.order[state.sel]];
  showPage(m.page || 1);
  updateFsBar();
  const box = $("bbox");
  if (m.bbox) {
    const [x0, y0, x1, y1] = m.bbox;
    const pad = 0.006;
    box.style.left = `${(x0 - pad) * 100}%`;
    box.style.top = `${(y0 - pad) * 100}%`;
    box.style.width = `${(x1 - x0 + 2 * pad) * 100}%`;
    box.style.height = `${(y1 - y0 + 2 * pad) * 100}%`;
    box.style.display = "block";
    if (!scroll) { /* the same value stays selected: leave every view where it is */ }
    else if (state.zoom > 1) centerOn((x0 + x1) / 2, (y0 + y1) / 2, true);  // keep the zoom, glide to the box
    else {
      const scroller = $("page-scroll");
      const target = y0 * $("page-img").clientHeight - scroller.clientHeight / 3;
      scroller.scrollTo({ top: Math.max(0, target), behavior: "smooth" });
    }
  } else {
    box.style.display = "none";
  }
}

// Enter toggles the confirmation of the selected value: Confirm, and Enter again undoes it.
// The selection stays on the same row and nothing scrolls. It uses the same endpoints as the
// buttons, so the server applies the same rules (flag acknowledgement is recorded, nothing is skipped).
async function toggleSelected() {
  const idx = state.order[state.sel];
  if (idx === undefined || !visiblePositions().includes(state.sel)) return;
  const m = state.doc.measurements[idx];
  if (m.status === "corrected") {
    message("This value was corrected by hand; press U to undo the correction.", "info");
    return;
  }
  if (m.status === "critical") {  // a Critical value is confirmed only with a written reason
    openReason({ idx, mode: "confirm" });
    return;
  }
  const action = m.status === "confirmed" ? "undo" : `confirm${ackQuery()}`;
  await api(`/api/documents/${state.doc.id}/measurements/${idx}/${action}`, { method: "POST" });
  await refreshInPlace(idx);
}

// ---------------------------------------------------------------- reason for Critical values
// Confirming or correcting a Critical value asks for a short written reason in the row itself.
// The server checks it too (5 to 300 characters) and keeps it in the audit log and the export.

const REASON_MIN = 5, REASON_MAX = 300;
const QUICK_REASONS = ["Checked against original document", "Value matches the printed lab result"];
// A check mark icon, built with DOM calls (the UI never uses innerHTML).
function checkIcon() {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  for (const [k, v] of Object.entries({ width: "14", height: "14", viewBox: "0 0 14 14", "aria-hidden": "true", focusable: "false" })) {
    svg.setAttribute(k, v);
  }
  const path = document.createElementNS(ns, "path");
  for (const [k, v] of Object.entries({ d: "M2.5 7.5 5.5 10.5 11.5 3.5", fill: "none", stroke: "currentColor",
    "stroke-width": "1.7", "stroke-linecap": "round", "stroke-linejoin": "round" })) path.setAttribute(k, v);
  svg.append(path);
  return svg;
}

// A pencil icon for Edit, built the same way.
function pencilIcon() {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  for (const [k, v] of Object.entries({ width: "14", height: "14", viewBox: "0 0 14 14", "aria-hidden": "true", focusable: "false" })) {
    svg.setAttribute(k, v);
  }
  const path = document.createElementNS(ns, "path");
  for (const [k, v] of Object.entries({ d: "M2.5 11.5 3 9 9.5 2.5 11.5 4.5 5 11Z M8.3 3.7 10.3 5.7", fill: "none",
    stroke: "currentColor", "stroke-width": "1.4", "stroke-linecap": "round", "stroke-linejoin": "round" })) path.setAttribute(k, v);
  svg.append(path);
  return svg;
}

const reasonText = (v) => v.trim().replace(/\s+/g, " ");

function openReason(request) {
  state.reasonFor = request;
  select(state.sel, { scroll: false });
  const input = $("critical-reason");
  if (input) { input.focus(); input.scrollIntoView({ block: "nearest" }); }
}

function closeReason(focusRow = true) {
  state.reasonFor = null;
  select(state.sel, { scroll: false });
  const row = rowAt(state.sel);
  if (focusRow && row) row.focus({ preventScroll: true });
}

function reasonEditor(request) {
  const box = el("div", undefined, "reason-editor");
  const label = el("label", request.mode === "correct"
    ? "Reason for correcting this Critical value" : "Reason for confirming this Critical value");
  label.htmlFor = "critical-reason";
  const input = el("input");
  input.id = "critical-reason";
  input.type = "text";
  input.maxLength = REASON_MAX;
  input.autocomplete = "off";
  input.placeholder = `At least ${REASON_MIN} characters`;
  input.value = request.text || "";
  const submit = el("button", request.mode === "correct" ? "Save correction" : "Confirm");
  submit.type = "button";
  submit.className = "primary-small";
  const cancel = el("button", "Cancel");
  cancel.type = "button";
  const valid = () => reasonText(input.value).length >= REASON_MIN && reasonText(input.value).length <= REASON_MAX;
  const update = () => { submit.disabled = !valid(); request.text = input.value; };
  input.addEventListener("input", update);
  const quick = el("div", undefined, "quick-reasons");
  for (const q of QUICK_REASONS) {
    const b = el("button", q, "quick");
    b.type = "button";
    b.addEventListener("click", () => { input.value = q; update(); input.focus(); });
    quick.append(b);
  }
  const send = () => { if (valid()) submitReason(request, reasonText(input.value)).catch((e) => message(sentence(e.message), "error")); };
  submit.addEventListener("click", send);
  cancel.addEventListener("click", () => closeReason());
  box.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); closeReason(); }
    else if (ev.key === "Enter" && ev.target === input) { ev.preventDefault(); ev.stopPropagation(); send(); }
    else ev.stopPropagation();  // typing here never triggers table shortcuts
  });
  const actions = el("div", undefined, "reason-actions");
  actions.append(submit, cancel, el("span", `${REASON_MIN} to ${REASON_MAX} characters.`, "reason-hint"));
  box.append(label, input, quick, actions);
  update();
  return box;
}

async function submitReason(request, reason) {
  const { idx } = request;
  if (request.mode === "correct") {
    await api(`/api/documents/${state.doc.id}/measurements/${idx}/correct${ackQuery()}`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ value_raw: request.value_raw, unit_raw: request.unit_raw, reason }),
    });
    message(`The value of ${state.doc.display[idx].name} was corrected.`);
  } else {
    await api(`/api/documents/${state.doc.id}/measurements/${idx}/confirm${ackQuery()}`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ reason }),
    });
  }
  state.reasonFor = null;
  await refreshInPlace(idx);
  const row = rowAt(state.sel);
  if (row) row.focus({ preventScroll: true });
}

// Re-render after a change to one value without moving the selection or any scroll position.
async function refreshInPlace(idx) {
  const panel = $("panel");
  const scroller = $("page-scroll");
  const keep = { panel: panel.scrollTop, doc: document.scrollingElement.scrollTop,
    left: scroller.scrollLeft, top: scroller.scrollTop, sel: state.sel };
  const doc = await api(`/api/documents/${encodeURIComponent(state.doc.id)}`);
  const order = state.order.slice();
  state.doc = doc;
  state.order = order;
  state.pinned = idx;
  renderTable();
  select(keep.sel, { scroll: false });
  panel.scrollTop = keep.panel;
  document.scrollingElement.scrollTop = keep.doc;
  scroller.scrollLeft = keep.left;
  scroller.scrollTop = keep.top;
  updateListCounts(doc);
}

// Nothing to confirm in bulk: say why (Critical values are only confirmed one by one).
function nothingToBulkConfirm(none) {
  const critical = visiblePositions().some((pos) => state.doc.measurements[state.order[pos]].status === "critical");
  message(critical ? "Critical values are confirmed one by one: select the value and press Enter." : none, "info");
}

async function confirmAllAutoOk() {
  const targets = bulkTargets();
  const filtered = filterActive();
  if (!targets.length) {
    nothingToBulkConfirm(filtered ? "There are no visible OK values to confirm." : "There are no OK values left to confirm.");
    return;
  }
  const res = await api(`/api/documents/${state.doc.id}/confirm-auto-ok`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ indices: targets }),
  });
  await refreshAfterChange(0);
  bulkDone(res, filtered ? "visible OK value" : "OK value", filtered ? "visible OK values" : "OK values",
    filtered ? "There are no visible OK values to confirm." : "There are no OK values left to confirm.");
}

// After a bulk confirmation the message offers Undo for 15 s (or until the view changes).
function bulkDone(res, one, many, none) {
  if (!res.confirmed.length) { message(none, "info"); return; }
  const docId = state.doc.id;
  const critical = res.skipped_critical ? ` ${plural(res.skipped_critical, "Critical value was", "Critical values were")} left for one-by-one review.` : "";
  message(`Confirmed ${plural(res.confirmed.length, one, many)}.${critical}`, "success", {
    timeout: 15000,
    action: { label: "Undo", run: () => undoBulk(docId, res.batch) },
  });
}

async function undoBulk(docId, batch) {
  const res = await api(`/api/documents/${docId}/undo-bulk`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ batch }),
  });
  if (state.doc && state.doc.id === docId) await refreshAfterChange(state.sel);
  message(`Undid the confirmation of ${plural(res.undone.length, "value", "values")}.`);
}

async function undoSelected() {
  const idx = state.order[state.sel];
  const m = state.doc.measurements[idx];
  if (!["confirmed", "corrected"].includes(m.status)) {
    message("There is nothing to undo for this value.", "info");
    return;
  }
  const name = state.doc.display[idx].name;
  const res = await api(`/api/documents/${state.doc.id}/measurements/${idx}/undo`, { method: "POST" });
  await refreshAfterChange(state.sel);
  message(res.action === "revert"
    ? `${name} is back to the extracted value ${res.measurement.value_raw}.`
    : `The confirmation of ${name} was undone.`);
}

async function refreshAfterChange(nextSel) {
  const id = state.doc.id;
  const keepOrder = state.order.slice();
  const doc = await api(`/api/documents/${encodeURIComponent(id)}`);
  state.doc = doc;
  state.order = keepOrder; // keep rows in place while reviewing, so the cursor does not jump
  renderTable();
  select(nextSel);
  updateListCounts(doc);
}

function updateListCounts(doc) {
  const d = state.docs.find((x) => x.id === doc.id);
  if (!d) return;
  d.counts = {};
  for (const m of doc.measurements) d.counts[m.status] = (d.counts[m.status] || 0) + 1;
  loadList().then(() => {
    for (const li of $("doc-list").children) li.classList.toggle("active", li.dataset.id === doc.id);
  });
}

function startEdit() {
  const row = rowAt(state.sel);
  if (!row) return;
  const idx = state.order[state.sel];
  const m = state.doc.measurements[idx];
  state.editing = true;
  const vIn = el("input");
  vIn.value = m.value_raw;
  const uIn = el("input");
  uIn.value = m.unit_raw || "";
  row.cells[2].replaceChildren(vIn);
  row.cells[3].replaceChildren(uIn);
  vIn.focus();
  vIn.select();
  const finish = async (save) => {
    if (!state.editing) return;
    state.editing = false;
    if (!save) { renderTable(); select(state.sel); return; }
    if (m.status === "critical") {  // a Critical value is corrected only with a written reason
      renderTable();
      openReason({ idx, mode: "correct", value_raw: vIn.value, unit_raw: uIn.value });
      return;
    }
    try {
      await api(`/api/documents/${state.doc.id}/measurements/${idx}/correct${ackQuery()}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ value_raw: vIn.value, unit_raw: uIn.value }),
      });
      message(`The value of ${state.doc.display[idx].name} was corrected.`);
      await refreshAfterChange(state.sel + 1);
    } catch (e) {
      message(`The correction was not saved. ${sentence(e.message)}`, "error");
      renderTable();
      select(state.sel);
    }
  };
  for (const input of [vIn, uIn]) {
    input.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); ev.stopPropagation(); finish(true); }
      if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); finish(false); }
      if (ev.key === "Tab") { ev.stopPropagation(); }
    });
  }
}

// Arrow keys move between visible rows only.
function move(delta) {
  if (state.pinned !== null && state.pinned !== undefined) {
    // Moving on: the pinned row follows the filter again.
    const keep = state.sel;
    state.pinned = null;
    applyFilterRows();
    const visible = visiblePositions();
    const after = visible.filter((p) => (delta > 0 ? p > keep : p < keep));
    if (after.length) select(delta > 0 ? after[0] : after[after.length - 1]);
    else if (visible.length) select(visible.includes(keep) ? keep : visible[0]);
    else select(0);
    return;
  }
  const visible = visiblePositions();
  if (!visible.length) return;
  const i = visible.indexOf(state.sel);
  const next = i < 0 ? 0 : Math.max(0, Math.min(visible.length - 1, i + delta));
  select(visible[next]);
}

document.addEventListener("keydown", async (ev) => {
  if (state.editing || !state.doc || $("viewer").hidden) return;
  if (ev.target && ["INPUT", "SELECT", "TEXTAREA"].includes(ev.target.tagName) && ev.target.type !== "checkbox") return;
  try {
    if (ev.key === "ArrowDown") { ev.preventDefault(); move(1); }
    else if (ev.key === "ArrowUp") { ev.preventDefault(); move(-1); }
    else if (ev.key === "/") { ev.preventDefault(); $("value-search").focus(); $("value-search").select(); }
    else if (ev.key === "Escape") {
      ev.preventDefault();
      if (isFullscreen()) toggleFullscreen(false);
      else if (!$("keys").hidden) toggleShortcuts(false);
      else clearFilters();
    }
    else if (ev.key === "f" || ev.key === "F") { ev.preventDefault(); toggleFullscreen(); }
    else if (ev.key === "Enter") {
      // Enter on a focused button (a filter, Undo, Shortcuts...) only presses that button.
      if (ev.target && ev.target.closest && ev.target.closest("button, a, label")) return;
      ev.preventDefault();
      await toggleSelected();
    }
    else if (ev.key === "e" || ev.key === "E") { ev.preventDefault(); startEdit(); }
    else if (ev.key === "u" || ev.key === "U") { ev.preventDefault(); await undoSelected(); }
    else if (ev.key === "+" || ev.key === "=") { ev.preventDefault(); setZoom(state.zoom + ZOOM_STEP); }
    else if (ev.key === "-" || ev.key === "_") { ev.preventDefault(); setZoom(state.zoom - ZOOM_STEP); }
    else if (ev.key === "0") { ev.preventDefault(); setZoom(1); }
    else if (ev.key === "z" || ev.key === "Z") { ev.preventDefault(); zoomToValue(); }
    else if (ev.key === "a" || ev.key === "A") {
      ev.preventDefault();
      if (state.doc.warning) await confirmAllFlagged();
      else await confirmAllAutoOk();
    }
  } catch (e) {
    message(sentence(e.message), "error");
  }
});

// ---------------------------------------------------------------- zoom
// 100% = page fits the panel width. #page gets a width in % of the scroll area, and the value and
// hidden-text boxes are positioned in % of #page, so they scale with the image.
// Mouse first: the mouse wheel and a touchpad pinch zoom around the cursor, two-finger scrolling
// and dragging pan, a double
// click toggles between fit and 250% at the clicked point. Keys + - 0 Z do the same in steps.

const ZOOM_MIN = 0.5, ZOOM_MAX = 4, ZOOM_STEP = 0.25, ZOOM_VALUE = 2.5;

// Keep the page point under (clientX, clientY), or under the centre of the panel, in place.
// Buttons and keys snap to 25% steps; the wheel and pinch zoom continuously.
function setZoom(z, clientX, clientY, snap = true) {
  const scroller = $("page-scroll");
  const page = $("page");
  if (snap) z = Math.round(z / ZOOM_STEP) * ZOOM_STEP;
  z = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, z));
  const sr = scroller.getBoundingClientRect();
  const cx = clientX === undefined ? scroller.clientWidth / 2 : clientX - sr.left;
  const cy = clientY === undefined ? scroller.clientHeight / 2 : clientY - sr.top;
  const pr = page.getBoundingClientRect();
  const fx = pr.width ? (cx + sr.left - pr.left) / pr.width : 0;
  const fy = pr.height ? (cy + sr.top - pr.top) / pr.height : 0;
  state.zoom = z;
  page.style.width = `${z * 100}%`;
  $("zoom-level").textContent = `${Math.round(z * 100)}%`;
  scroller.classList.toggle("zoomed", z > 1);
  const nr = page.getBoundingClientRect();
  scroller.scrollLeft += nr.left + fx * nr.width - (sr.left + cx);
  scroller.scrollTop += nr.top + fy * nr.height - (sr.top + cy);
}

// Scroll so that the page point (fx, fy) (fractions of the page) is in the middle of the panel.
function centerOn(fx, fy, smooth = false) {
  const scroller = $("page-scroll");
  const sr = scroller.getBoundingClientRect();
  const pr = $("page").getBoundingClientRect();
  const left = scroller.scrollLeft + pr.left + fx * pr.width - (sr.left + scroller.clientWidth / 2);
  const top = scroller.scrollTop + pr.top + fy * pr.height - (sr.top + scroller.clientHeight / 2);
  scroller.scrollTo({ left: Math.max(0, left), top: Math.max(0, top), behavior: smooth ? "smooth" : "auto" });
}

function zoomToValue() {
  const m = state.doc && state.doc.measurements[state.order[state.sel]];
  if (!m || !m.bbox) { message("The selected value has no position on the page to zoom to.", "info"); return; }
  showPage(m.page || 1);  // the value may be on another page than the one on screen
  setZoom(ZOOM_VALUE);
  const [x0, y0, x1, y1] = m.bbox;
  centerOn((x0 + x1) / 2, (y0 + y1) / 2);
}

$("zoom-in").addEventListener("click", () => setZoom(state.zoom + ZOOM_STEP));
$("zoom-out").addEventListener("click", () => setZoom(state.zoom - ZOOM_STEP));
$("zoom-fit").addEventListener("click", () => setZoom(1));
$("zoom-value").addEventListener("click", zoomToValue);

// What a wheel event is. A touchpad pinch arrives with ctrlKey set. A mouse wheel scrolls in lines
// or pages, or in large whole-pixel steps. A touchpad scrolls in small, often fractional pixel deltas
// and often has a horizontal component. Anything unclear is treated as scrolling.
function wheelKind(ev) {
  if (ev.ctrlKey) return "pinch";
  if (ev.deltaMode !== 0) return "mouse";
  if (ev.deltaX !== 0) return "touchpad";
  if (!Number.isInteger(ev.deltaY)) return "touchpad";
  if (Math.abs(ev.deltaY) >= 50) return "mouse";
  return "unsure";
}

// The mouse wheel and a pinch zoom around the cursor; two-finger scrolling pans (native scroll).
$("page-scroll").addEventListener("wheel", (ev) => {
  const kind = wheelKind(ev);
  if (kind !== "mouse" && kind !== "pinch") return;
  ev.preventDefault();
  const dy = ev.deltaMode === 1 ? ev.deltaY * 16 : ev.deltaMode === 2 ? ev.deltaY * 400 : ev.deltaY;
  const factor = Math.exp(-dy * (kind === "pinch" ? 0.01 : 0.0015));
  setZoom(state.zoom * factor, ev.clientX, ev.clientY, false);
}, { passive: false });

// Double click: fit to width, or 250% at the clicked point.
$("page-scroll").addEventListener("dblclick", (ev) => {
  ev.preventDefault();
  if (state.zoom > 1.001) setZoom(1, ev.clientX, ev.clientY);
  else setZoom(ZOOM_VALUE, ev.clientX, ev.clientY);
});

// Dragging with the left button pans the page (the wheel zooms, so this is how to move around).
(() => {
  const scroller = $("page-scroll");
  let drag = null;
  scroller.addEventListener("mousedown", (ev) => {
    if (ev.button !== 0) return;
    drag = { x: ev.clientX, y: ev.clientY, left: scroller.scrollLeft, top: scroller.scrollTop };
    scroller.classList.add("dragging");
    ev.preventDefault();
  });
  window.addEventListener("mousemove", (ev) => {
    if (!drag) return;
    scroller.scrollLeft = drag.left - (ev.clientX - drag.x);
    scroller.scrollTop = drag.top - (ev.clientY - drag.y);
  });
  window.addEventListener("mouseup", () => {
    drag = null;
    scroller.classList.remove("dragging");
  });
})();

// ---------------------------------------------------------------- full-screen preview
// The page preview covers the whole window; zoom, pan, the value box and the arrow keys keep
// working, and a bar on top names the selected value.

function toggleFullscreen(on) {
  const wrap = $("page-wrap");
  const show = on === undefined ? !wrap.classList.contains("fullscreen") : on;
  if (show === wrap.classList.contains("fullscreen")) return;
  wrap.classList.toggle("fullscreen", show);
  const label = show ? "Exit full screen" : "Full screen";
  $("fullscreen").querySelector(".label").textContent = label;  // keep the icon
  $("fullscreen").setAttribute("aria-label", label);
  $("fullscreen").title = show ? "Back to the review (F or Esc)" : "Show the page on the whole window (F)";
  $("fullscreen").setAttribute("aria-pressed", String(show));
  updateFsBar();
  const m = state.doc && state.doc.measurements[state.order[state.sel]];
  if (m && m.bbox && state.zoom > 1) centerOn((m.bbox[0] + m.bbox[2]) / 2, (m.bbox[1] + m.bbox[3]) / 2);
}

const isFullscreen = () => $("page-wrap").classList.contains("fullscreen");

function updateFsBar() {
  const bar = $("fs-bar");
  bar.replaceChildren();
  if (!state.doc || !isFullscreen()) return;
  const idx = state.order[state.sel];
  const m = idx === undefined ? null : state.doc.measurements[idx];
  if (!m || !visiblePositions().includes(state.sel)) { bar.append(el("span", "No value selected.", "fs-name")); return; }
  const disp = state.doc.display[idx];
  bar.append(el("span", STATUS_LABEL[m.status], `pill ${m.status}`));
  bar.append(el("span", disp.name, "fs-name"));
  const canonical = m.value_canonical !== null ? ` (${num(m.value_canonical, disp.decimals)}\u00a0${disp.canonical_unit || ""})` : "";
  bar.append(el("span", `${m.value_raw}${m.unit_raw ? `\u00a0${disp.unit}` : ""}${canonical}`, "fs-value"));
  bar.append(el("span", `${state.doc.source_file} · use ↑ ↓ for other values, Esc to go back`, "fs-hint"));
}

$("fullscreen").addEventListener("click", () => toggleFullscreen());

// ---------------------------------------------------------------- upload

$("upload").addEventListener("change", async (ev) => {
  const file = ev.target.files[0];
  ev.target.value = "";
  if (!file) return;
  message(`Processing ${file.name}. OCR and two model passes usually take 10 to 30 seconds.`, "info");
  try {
    const res = await api("/api/documents", {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream", "X-File-Name": encodeURIComponent(file.name) },
      body: file,
    });
    await loadList(res.id);
    message(`${file.name} was processed.`);
  } catch (e) {
    message(`${file.name} was rejected. ${sentence(e.message)}`, "error");
  }
});

// ---------------------------------------------------------------- before / after

// The sign of the change shows the direction, so there is no separate direction column.
const signed = (s) => (s && !s.startsWith("-") && Number(s) !== 0 ? `+${s}` : s);

// A sheet value with a small grey note when it is outside the reference range of its own lab.
function sheetValue(value, inRange, r) {
  const td = el("td", undefined, "num");
  if (value === null) return td;
  td.append(el("div", `${num(value, r.decimals)}\u00a0${r.unit_display || ""}`.trim()));
  if (inRange === false) td.append(el("div", "out of range", "range-note"));
  return td;
}

function fillSelect(sel) {
  sel.replaceChildren();
  for (const d of state.docs) {
    const o = el("option", `${d.source_file} · ${d.collected_at || "no date"}`);
    o.value = d.id;
    o.title = d.lab_name || "Unknown lab";
    sel.append(o);
  }
}

$("compare-open").addEventListener("click", () => {
  clearMessages();
  $("viewer").hidden = true;
  $("compare").hidden = false;
  $("empty").hidden = true;
  fillSelect($("cmp-a"));
  fillSelect($("cmp-b"));
  if (state.docs.length > 1) $("cmp-b").selectedIndex = 1;
});
$("message-close").addEventListener("click", clearMessages);
$("message-action").addEventListener("click", () => {
  const act = messageAction;
  clearMessages();
  if (act) act.run().catch((e) => message(sentence(e.message), "error"));
});

$("load-samples").addEventListener("click", async () => {
  try {
    const res = await api("/api/samples", { method: "POST" });
    await loadList();
    if (state.docs.length) await openDoc(state.docs[0].id);
    message(res.loaded.length ? `Loaded ${plural(res.loaded.length, "sample document", "sample documents")}.`
      : "The sample documents are already loaded.");
  } catch (e) {
    message(`The sample documents could not be loaded. ${sentence(e.message)}`, "error");
  }
});

$("compare-close").addEventListener("click", () => {
  clearMessages();
  $("compare").hidden = true;
  if (state.doc) $("viewer").hidden = false;
  else $("empty").hidden = state.docs.length > 0;
});

$("cmp-run").addEventListener("click", async () => {
  const a = $("cmp-a").value;
  const b = $("cmp-b").value;
  const tbody = $("cmp-table").tBodies[0];
  tbody.replaceChildren();
  clearMessages();
  for (const id of ["cmp-csv", "cmp-xlsx"]) { $(id).classList.add("disabled"); $(id).href = "#"; }
  try {
    const res = await api(`/api/compare?before=${encodeURIComponent(a)}&after=${encodeURIComponent(b)}`);
    for (const r of res.rows) {
      const tr = el("tr", undefined, r.pending_review ? "pending" : "");
      tr.append(paramCell(r.parameter, r.in_dictionary ? r.raw_names.join(" / ") : "not in dictionary"));
      tr.append(sheetValue(r.before, r.before_in_range, r));
      tr.append(sheetValue(r.after, r.after_in_range, r));
      tr.append(el("td", r.change !== null ? signed(num(r.change, r.decimals)) : "", "num"));
      tr.append(el("td", r.change_pct !== null ? `${signed(num(r.change_pct, 1))}%` : "", "num"));
      tr.append(el("td", r.note || "", "note"));
      tbody.append(tr);
    }
    const notes = [...res.warnings];
    if (res.pending) notes.push(`Export is blocked until all values are reviewed; ${plural(res.pending, "value is", "values are")} still pending.`);
    if (res.warnings.length) message(res.warnings.concat(notes.slice(res.warnings.length)).join(" "), "error");
    else if (notes.length) message(notes.join(" "), "info");
    if (!res.export_blocked) {
      const q = `before=${encodeURIComponent(a)}&after=${encodeURIComponent(b)}${tourQuery("&")}`;
      $("cmp-csv").href = `/api/compare/export.csv?${q}`;
      $("cmp-xlsx").href = `/api/compare/export.xlsx?${q}`;
      for (const id of ["cmp-csv", "cmp-xlsx"]) $(id).classList.remove("disabled");
    }
  } catch (e) {
    message(`The comparison failed. ${sentence(e.message)}`, "error");
  }
});

// ---------------------------------------------------------------- start

(async () => {
  try {
    state.csrf = (await api("/api/session")).csrf_token;
    await loadList();
    if (state.docs.length) await openDoc(state.docs[0].id);
  } catch (e) {
    message(sentence(e.message), "error");
  }
  if (typeof tourAutoStart === "function") tourAutoStart();  // first visit: the guided tour (tour.js)
})();
