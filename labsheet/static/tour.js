"use strict";
// Guided tour ("How it works"). It is scripted: on every step only the highlighted control can be
// used, and only Next moves on. The tour works on a server-side copy of the sample documents
// (POST /api/tour/start), so nothing a person does here touches real documents or the real audit log.
// Built with createElement and textContent only, like the rest of the UI (no innerHTML).
// Uses app.js globals: state, api, $, el, openDoc, loadList, select, toggleList, toggleFullscreen...

const TOUR_FLAG = "labsheet_tour_done";
const TOUR_MIN_WIDTH = 900;  // CSS px; below this the tour does not start

const tour = (() => {
  const TOUR_DOC = "Tour sample (scripted, no model)";  // two pages, Review and Critical values (data/examples/tour)
  const INJECTION_DOC = "doc005.jpg";  // a sample photo with hidden instructions for the model
  const BEFORE_DOC = "doc001.pdf", AFTER_DOC = "doc006.pdf";  // the same synthetic patient, two dates
  const CORE = 9;
  const NS = "http://www.w3.org/2000/svg";

  // ------------------------------------------------------------ finding things on the page
  const q = (sel) => document.querySelector(sel);
  const docItem = (name) => [...$("doc-list").children].find((li) => li.querySelector(".file")?.textContent === name);
  const docId = (name) => (state.docs.find((d) => d.source_file === name) || {}).id;
  const rowOf = (idx) => {
    const pos = state.order.indexOf(idx);
    return pos < 0 ? null : $("values").tBodies[0].querySelector(`tr[data-pos="${pos}"]`);
  };
  const statusOf = (idx) => state.doc && state.doc.measurements[idx] && state.doc.measurements[idx].status;
  const nameOf = (idx) => (state.doc && state.doc.display[idx] ? state.doc.display[idx].name : "this");
  const confirmButton = (idx) => rowOf(idx)?.querySelector("td.c-actions .confirm") || null;
  const undoButton = (idx) => rowOf(idx)?.querySelector("td.c-actions .undo") || null;
  const rowCells = (idx) => { const r = rowOf(idx); return r ? [...r.cells].filter((c) => !c.classList.contains("c-actions")) : []; };
  const isOpen = (name) => state.doc && state.doc.source_file === name && $("values").tBodies[0].rows.length > 0;
  const imageReady = () => { const i = $("page-img"); return i.complete && i.naturalWidth > 0; };
  const firstIdx = (test) => (state.doc ? state.order.find((idx) => test(state.doc.measurements[idx])) : undefined);
  const statusToggle = (label) => [...$("status-filters").children].find((b) => b.textContent.startsWith(`${label} (`));
  const narrow = () => document.body.classList.contains("narrow");
  // The head of the values table and its first rows: enough to show, and room is left for the card.
  const tableTop = (n) => [$("values").tHead, ...[...$("values").tBodies[0].rows].slice(0, n)];
  const withNote = (idx) => {
    const row = rowOf(idx);
    const sub = row && row.nextElementSibling;
    return [row, sub && sub.classList.contains("reason") ? sub : null];
  };
  // In a narrow window the document list is a drawer; it opens after the click on Next has been
  // handled (the app closes the drawer on clicks outside it).
  const openDrawer = async () => {
    if (!narrow()) return;
    await new Promise((r) => setTimeout(r, 0));
    toggleList(true);
  };

  const mem = {};  // values remembered between steps (the indices of the rows the tour talks about)

  // ------------------------------------------------------------ the steps
  // t: what is highlighted (elements, or none for a centred card); act: what may be clicked;
  // run / after: a short countdown after entering / after the action, until something has happened;
  // done / retry: whether the action worked, and what to say if not.
  const STEPS = [
    { h: "Welcome to LabSheet", next: "Start",
      p: "LabSheet reads lab result PDFs and photos into a before/after sheet and sends uncertain values to a person. All documents here are synthetic. The cursor always shows what to click next." },
    { h: "Lab reports", p: "Each file is one lab report. Open the one with values to check.",
      enter: openDrawer,
      t: (s) => (s.acted ? tableTop(6) : [$("sidebar")]), union: (s) => s.acted,
      act: () => [docItem(TOUR_DOC)], hint: `Click "${TOUR_DOC}".`,
      after: { secs: 2, until: () => isOpen(TOUR_DOC) && imageReady() }, afterWait: "Watch the table: values are loading.",
      ok: "The report is open." },
    { h: "Extracted values", t: () => tableTop(8), union: true,
      p: "Every value from the report lands here with its unit and reference range. OK means it passed every check." },
    { h: "Needs review",
      p: "Review means a check failed, for example two independent readings disagree. Click the row to find the value in the report.",
      enter: () => {
        mem.review = firstIdx((m) => m.status === "needs_review" && m.flags.some((f) => f.code === "DISAGREE"));
        if (mem.review === undefined) mem.review = firstIdx((m) => m.status === "needs_review");
      },
      t: () => [rowOf(mem.review)], act: () => rowCells(mem.review), hint: () => `Click the "${nameOf(mem.review)}" row.`,
      after: { secs: 2, until: () => {
        const m = state.doc.measurements[mem.review];
        return state.order[state.sel] === mem.review && state.page === (m.page || 1) && imageReady()
          && (!m.bbox || $("bbox").style.display === "block");
      } },
      afterWait: "Watch the preview: it jumps to the value.", ok: "The value is outlined in the preview." },
    { h: "Check and confirm", p: "The value is outlined on the page. If it matches, confirm it. Undo is always one click away.",
      t: () => [confirmButton(mem.review) || rowOf(mem.review), $("page-wrap")],
      act: () => [confirmButton(mem.review)], hint: "Click the check mark at the end of the row.",
      done: () => statusOf(mem.review) === "confirmed", retry: "Click the check mark at the end of the row.",
      ok: "Confirmed by a person." },
    { h: "Critical values",
      p: "Values far outside the range are never confirmed in bulk. Confirming one takes a reason, which goes into the audit log.",
      enter: () => { mem.critical = firstIdx((m) => m.status === "critical"); },
      t: () => [rowOf(mem.critical)], act: () => [confirmButton(mem.critical)],
      hint: "Click the check mark in the Critical row.",
      done: () => Boolean(state.reasonFor && state.reasonFor.idx === mem.critical), retry: "Click the check mark in the Critical row.",
      ok: "The reason field is open." },
    { h: "Give a reason", p: "Pick a ready reason, then confirm.",
      // Once confirmed, the reason field closes and the row shows the reason as its review note.
      t: () => (q(".reason-editor") ? [q(".reason-editor")] : withNote(mem.critical)), union: true,
      act: () => {
        const input = $("critical-reason");
        if (input && input.value.trim().length >= 5) return [q(".reason-editor .primary-small")];
        return [[...document.querySelectorAll(".reason-editor .quick")].find((b) => b.textContent === "Checked against original document")];
      },
      hint: 'Click "Checked against original document", then Confirm.',
      done: () => statusOf(mem.critical) === "confirmed", retry: "Now click Confirm.",
      ok: "Confirmed, and the reason is in the audit log." },
    { h: "Hidden instructions",
      p: "This report hides text aimed at the AI model. LabSheet ignores it and asks a person to check the whole document.",
      enter: openDrawer,
      t: (s) => (s.acted ? [$("doc-flags")] : [docItem(INJECTION_DOC)]),
      act: () => [docItem(INJECTION_DOC)], hint: `Click "${INJECTION_DOC}".`,
      after: { secs: 2, until: () => isOpen(INJECTION_DOC) && $("doc-flags").children.length > 0 && imageReady() },
      afterWait: "Watch the panel: a warning appears above the values.",
      ok: "The banner shows the hidden text and where it is." },
    { h: "Before and after",
      p: "Before/after compares two dates for the same patient and exports to XLSX or CSV. Want to review a value yourself?",
      t: (s) => (s.acted ? [q("#compare .compare-controls")] : [$("compare-open")]),
      act: () => [$("compare-open")], hint: 'Click "Before / after".',
      after: { secs: 2, start: () => {
        // Two dates of the same synthetic patient, so the sheet has something to show.
        for (const [sel, name] of [["cmp-a", BEFORE_DOC], ["cmp-b", AFTER_DOC]]) if (docId(name)) $(sel).value = docId(name);
        internal(() => $("cmp-run").click());
      }, until: () => $("cmp-table").tBodies[0].rows.length > 0 },
      afterWait: "Watch the sheet: two dates side by side.", ok: "Export is ready once every value is reviewed.",
      fork: true, next: "Try it yourself" },
    // Try it yourself
    { h: "Filter", p: "Show only values that still need a person.",
      enter: async () => {
        $("compare").hidden = true;
        await openDoc(docId(TOUR_DOC));
      },
      t: () => [$("status-filters")], act: () => [statusToggle("Review")], hint: 'Click "Review".',
      done: () => state.filter.statuses.has("needs_review"), retry: 'Click "Review".',
      ok: "Only Review values are shown." },
    { h: "Your review", p: "Pick any Review value, check it in the preview, then confirm or correct it.",
      enter: () => {
        mem.open = state.order.filter((idx) => state.doc.measurements[idx].status === "needs_review");
        mem.changed = undefined;
      },
      t: () => [$("values")],
      act: () => mem.open.map(rowOf).filter(Boolean),
      keys: ["Enter", "e", "E"],  // a selected row may also be confirmed with Enter or corrected with E
      hint: "Select a Review value, then click its check mark.",
      done: () => {
        mem.changed = mem.open.find((idx) => ["confirmed", "corrected"].includes(statusOf(idx)));
        return mem.changed !== undefined;
      },
      retry: "Confirm or correct a Review value.", ok: "Your decision is saved and logged." },
    { h: "Undo", p: "Changed your mind? Undo brings back the previous status.",
      t: () => [undoButton(mem.changed) || rowOf(mem.changed)], act: () => [undoButton(mem.changed)], hint: 'Click "Undo".',
      done: () => statusOf(mem.changed) === "needs_review", retry: 'Click "Undo".', ok: "The value is back to Review." },
    { h: "Preview controls", t: () => [$("page-tools")],
      p: "Arrows switch pages, the mouse wheel zooms, and Full screen gives the page more room." },
    { h: "New reports", t: () => [$("upload-label")],
      p: "Upload new PDFs or photos here. Reading them needs an API key, the samples don't." },
    { h: "Tour again", t: () => [$("tour-btn")], p: "How it works starts this tour again.", next: "Finish" },
  ];

  // ------------------------------------------------------------ state of the tour
  let i = -1, starting = false, ready = false, acted = false, checking = false;
  let shade = null, shadePath = null, rings = [], card = null, cursor = null;
  let raf = 0, timer = 0, saved = null, bypass = false;
  const st = () => STEPS[i];
  const active = () => i >= 0 || starting;
  const call = (f, ...args) => (typeof f === "function" ? f(...args) : f);
  const list = (x) => (Array.isArray(x) ? x : [x]).filter((e) => e && e.isConnected);
  const actEls = () => { const s0 = st(); return s0 && s0.act && !acted ? list(s0.act()) : []; };
  const targets = () => { const s0 = st(); return s0 && s0.t ? list(s0.t({ acted })) : []; };

  // Clicks the tour itself makes on the page (e.g. Compare after the Before / after step).
  function internal(fn) { bypass = true; try { fn(); } finally { bypass = false; } }

  // ------------------------------------------------------------ the lock: only the card and the allowed control
  const inCard = (node) => Boolean(card && node && card.contains(node));
  const allowed = (node) => Boolean(node && actEls().some((a) => a.contains(node)));
  for (const type of ["pointerdown", "pointerup", "mousedown", "mouseup", "click", "dblclick", "auxclick", "contextmenu", "dragstart"]) {
    document.addEventListener(type, (ev) => {
      if (!active() || bypass || inCard(ev.target) || (allowed(ev.target) && !checking)) return;
      ev.preventDefault();
      ev.stopPropagation();
    }, true);
  }
  // The wheel would zoom the preview or scroll the table; during the tour the tour does the scrolling.
  document.addEventListener("wheel", (ev) => {
    if (active() && !inCard(ev.target) && !allowed(ev.target)) { ev.preventDefault(); ev.stopPropagation(); }
  }, { capture: true, passive: false });
  // A click on the allowed control: check, a moment later, whether it did what the step asks.
  document.addEventListener("click", (ev) => {
    if (i < 0 || acted || bypass || inCard(ev.target) || !allowed(ev.target)) return;
    acted = true;
    setTimeout(afterAct, 60);
  }, true);

  // Keyboard: Esc ends the tour (also in the reason field and in full screen), Tab always goes to
  // Next (or Skip / Finish), and no key reaches the page outside the card and the allowed control.
  window.addEventListener("keydown", (ev) => {
    if (!active()) return;
    if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); end(false); return; }
    if (ev.key === "Tab") {
      ev.preventDefault(); ev.stopPropagation();
      const next = card && card.querySelector("#tour-next:not(:disabled)");
      const other = card && card.querySelector("#tour-skip, #tour-end");
      (next || other)?.focus();
      return;
    }
    const target = ev.target;
    const isButton = target && target.tagName === "BUTTON";
    if (inCard(target)) {
      ev.stopPropagation();  // the page's shortcuts never see keys pressed on the card
      if (!(isButton && (ev.key === "Enter" || ev.key === " "))) ev.preventDefault();
      return;
    }
    const s0 = st();
    if (s0 && allowed(target) && !checking) {
      if (["INPUT", "TEXTAREA"].includes(target.tagName)) { schedule(); return; }  // typing a correction
      if (isButton && (ev.key === "Enter" || ev.key === " ")) return;  // pressing the allowed button
      if (s0.keys && s0.keys.includes(ev.key)) { schedule(); return; }
    }
    ev.preventDefault();
    ev.stopPropagation();
  }, true);
  for (const type of ["keyup", "keypress"]) {
    window.addEventListener(type, (ev) => {
      if (!active() || inCard(ev.target) || ev.key === "Escape") return;
      if (allowed(ev.target) && ["INPUT", "TEXTAREA"].includes(ev.target.tagName)) return;
      if (allowed(ev.target) && ev.target.tagName === "BUTTON") return;
      ev.preventDefault(); ev.stopPropagation();
    }, true);
  }
  // A key on the allowed control (Enter on a row, a correction): check the step a moment later.
  let scheduled = 0;
  function schedule() { clearTimeout(scheduled); scheduled = setTimeout(() => { if (!acted && st() && st().done) { acted = true; afterAct(true); } }, 250); }

  // ------------------------------------------------------------ building the card, the shade and the cursor
  function svg(tag, attrs) {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    return e;
  }
  function build() {
    shade = svg("svg", { id: "tour-shade", "aria-hidden": "true" });
    shadePath = svg("path", { "fill-rule": "evenodd" });
    shade.append(shadePath);
    card = el("div");
    card.id = "tour-card";
    card.setAttribute("role", "dialog");
    card.setAttribute("aria-live", "polite");
    card.setAttribute("aria-label", "Guided tour");
    cursor = el("div");
    cursor.id = "tour-cursor";
    cursor.setAttribute("aria-hidden", "true");
    const arrow = svg("svg", { width: "26", height: "26", viewBox: "0 0 24 24" });
    arrow.append(svg("path", { d: "M4 2l15 10-6.5 1.4L16 21l-3 1.3-3.5-7.6L4 19z", class: "arrow" }));
    cursor.append(el("span", undefined, "ring"), arrow);
    cursor.style.left = `${innerWidth / 2}px`;
    cursor.style.top = `${innerHeight / 2}px`;
    document.body.append(shade, card, cursor);
  }
  function removeUi() {
    for (const e of [shade, card, cursor, ...rings]) if (e) e.remove();
    shade = shadePath = card = cursor = null;
    rings = [];
    for (const e of document.querySelectorAll(".tour-allow")) e.classList.remove("tour-allow");
  }

  function waitLine(text, kind) {
    const w = card.querySelector(".tc-wait");
    if (!w) return;
    w.className = `tc-wait ${kind}`;
    w.replaceChildren();
    if (kind === "you") w.append(el("b", "Your turn:"), document.createTextNode(` ${text}`));
    else w.textContent = text;
  }
  const nextButton = () => card && card.querySelector("#tour-next");

  function render(s0) {
    const needs = Boolean(s0.act || s0.run);
    const counter = i < CORE ? `Step ${i + 1} of ${CORE}` : `Try it yourself: step ${i - CORE + 1} of ${STEPS.length - CORE}`;
    const parts = [el("div", counter, "tc-step"), el("h3", s0.h), el("p", s0.p)];
    if (needs) parts.push(el("div", undefined, "tc-wait"));
    const foot = el("div", undefined, "tc-foot");
    const other = el("button", s0.fork ? "Finish" : "Skip tour", s0.fork ? "tc-finish" : "tc-skip");
    other.type = "button";
    other.id = s0.fork ? "tour-end" : "tour-skip";
    other.addEventListener("click", () => end(Boolean(s0.fork)));
    const next = el("button", s0.next || "Next", "primary");
    next.type = "button";
    next.id = "tour-next";
    next.disabled = needs;
    next.addEventListener("click", () => {
      if (next.disabled) return;
      if (i === STEPS.length - 1) end(true);
      else show(i + 1);
    });
    foot.append(other, next);
    card.replaceChildren(...parts, foot);
    if (needs && !s0.enter) {  // with enter, the hint is written once the step is prepared
      if (s0.act) waitLine(call(s0.hint), "you");
      else waitLine(s0.wait || "", "look");
    }
  }

  function setReady(msg) {
    ready = true;
    const text = call(msg);
    if (card.querySelector(".tc-wait")) waitLine(text || "", "ok");
    const nb = nextButton();
    if (nb) { nb.disabled = false; nb.textContent = st().next || "Next"; }
  }

  // A countdown of a fixed, known length; Next opens when it has run out and the awaited moment has
  // come. If the moment is late, the button says "One moment…" until it comes.
  function play(run, then) {
    clearInterval(timer);
    if (run.start) run.start();
    const t0 = performance.now(), dur = run.secs * 1000;
    const label = st().next || "Next";
    const tick = () => {
      const left = dur - (performance.now() - t0);
      const met = !run.until || run.until();
      const nb = nextButton();
      if (met && left <= 0) { clearInterval(timer); then(); return; }
      if (left <= -15000) { clearInterval(timer); then(); return; }  // never keep a person waiting for ever
      if (nb) nb.textContent = left > 0 ? `${label} in ${Math.ceil(left / 1000)} s` : "One moment…";
    };
    timer = setInterval(tick, 100);
    tick();
  }

  // The action was taken: wait until the app has finished talking to the server, then check it.
  async function afterAct() {
    const s0 = st();
    const step = i;
    checking = true;
    for (let n = 0; state.inflight > 0 && n < 100; n++) await new Promise((r) => setTimeout(r, 50));
    await new Promise((r) => requestAnimationFrame(() => r()));
    checking = false;
    if (step !== i || !card) return;
    if (s0.done && !s0.done()) {
      acted = false;
      waitLine(s0.retry || call(s0.hint), "you");
      return;
    }
    if (s0.after) {
      waitLine(s0.afterWait || "", "look");
      play(s0.after, () => setReady(s0.ok));
    } else setReady(s0.ok);
  }

  async function show(n) {
    clearInterval(timer);
    clearTimeout(scheduled);
    i = n;
    ready = false;
    acted = false;
    const s0 = STEPS[i];
    if (!s0) { end(true); return; }
    clearMessages();  // a message belongs to the previous step's action
    render(s0);
    const nb = nextButton();
    if (s0.enter) {
      if (nb) nb.disabled = true;
      try { await s0.enter(); } catch (e) { /* the step still shows; its checks fail safe */ }
      if (i !== n || !card) return;
      if (nb && !(s0.act || s0.run)) nb.disabled = false;
      if (s0.act) waitLine(call(s0.hint), "you");
    }
    const first = targets()[0];
    if (first) first.scrollIntoView({ block: "center", behavior: reducedMotion() ? "auto" : "smooth" });
    if (s0.run) play(s0.run, () => setReady(s0.ok));
    if (!(s0.act || s0.run)) ready = true;
  }

  // ------------------------------------------------------------ placing everything, every frame
  const reducedMotion = () => window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
  // The part of an element that can be seen: cut by scrolling ancestors and the window.
  function visibleRect(e) {
    let r = e.getBoundingClientRect();
    let left = r.left, top = r.top, right = r.right, bottom = r.bottom;
    for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) {
      const cs = getComputedStyle(p);
      if (cs.overflowX !== "visible" || cs.overflowY !== "visible") {
        const pr = p.getBoundingClientRect();
        left = Math.max(left, pr.left); top = Math.max(top, pr.top);
        right = Math.min(right, pr.right); bottom = Math.min(bottom, pr.bottom);
      }
    }
    left = Math.max(left, 0); top = Math.max(top, 0); right = Math.min(right, innerWidth); bottom = Math.min(bottom, innerHeight);
    if (right - left < 1 || bottom - top < 1) return null;
    return { left, top, right, bottom, width: right - left, height: bottom - top };
  }
  const PAD = 6, GAP = 16, EDGE = 8;
  const grow = (r, d) => ({ left: r.left - d, top: r.top - d, right: r.right + d, bottom: r.bottom + d });
  const hits = (a, b) => !(a.right <= b.left || a.left >= b.right || a.bottom <= b.top || a.top >= b.bottom);

  // The card goes below, above, right or left of the highlight, then anywhere it covers nothing
  // that is highlighted; it never covers what it talks about.
  function cardSpot(rects, cw, ch) {
    const vw = innerWidth, vh = innerHeight;
    const fits = (x, y) => {
      if (x < EDGE || y < EDGE || x + cw > vw - EDGE || y + ch > vh - EDGE) return false;
      const box = { left: x, top: y, right: x + cw, bottom: y + ch };
      return !rects.some((r) => hits(box, grow(r, PAD + 4)));
    };
    const around = (r) => {
      const cx = Math.min(vw - cw - EDGE, Math.max(EDGE, (r.left + r.right) / 2 - cw / 2));
      const sy = Math.min(vh - ch - EDGE, Math.max(EDGE, r.top));
      return [[cx, r.bottom + GAP], [cx, r.top - ch - GAP], [r.right + GAP, sy], [r.left - GAP - cw, sy]];
    };
    const union = rects.reduce((u, r) => ({ left: Math.min(u.left, r.left), top: Math.min(u.top, r.top),
      right: Math.max(u.right, r.right), bottom: Math.max(u.bottom, r.bottom) }));
    const tries = [...around(union), ...rects.flatMap(around)];
    for (const [x, y] of tries) if (fits(x, y)) return [x, y];
    for (let y = EDGE; y + ch <= vh - EDGE; y += 16) {
      for (let x = vw - cw - EDGE; x >= EDGE; x -= 16) if (fits(x, y)) return [x, y];
    }
    return [vw - cw - EDGE, vh - ch - EDGE];
  }

  function markAllowed() {
    const now = actEls();
    for (const e of document.querySelectorAll(".tour-allow")) if (!now.includes(e)) e.classList.remove("tour-allow");
    for (const e of now) e.classList.add("tour-allow");
  }

  function place() {
    if (i < 0 || !card) return;
    markAllowed();
    const vw = innerWidth, vh = innerHeight;
    let rects = targets().map(visibleRect).filter(Boolean);
    // Rows next to each other are outlined together, as one area.
    if (rects.length > 1 && call(st().union, { acted })) {
      const u = rects.reduce((a, r) => ({ left: Math.min(a.left, r.left), top: Math.min(a.top, r.top),
        right: Math.max(a.right, r.right), bottom: Math.max(a.bottom, r.bottom) }));
      rects = [{ ...u, width: u.right - u.left, height: u.bottom - u.top }];
    }
    let d = `M0 0H${vw}V${vh}H0Z`;
    for (const r of rects) {
      const g = grow(r, PAD);
      d += `M${g.left} ${g.top}V${g.bottom}H${g.right}V${g.top}Z`;
    }
    shade.setAttribute("viewBox", `0 0 ${vw} ${vh}`);
    shadePath.setAttribute("d", d);
    while (rings.length > rects.length) rings.pop().remove();
    while (rings.length < rects.length) { const r = el("div", undefined, "tour-ring"); document.body.append(r); rings.push(r); }
    rects.forEach((r, k) => {
      const g = grow(r, PAD);
      Object.assign(rings[k].style, { left: `${g.left}px`, top: `${g.top}px`, width: `${g.right - g.left}px`, height: `${g.bottom - g.top}px` });
    });
    const cw = card.offsetWidth, ch = card.offsetHeight;
    const [x, y] = rects.length ? cardSpot(rects, cw, ch) : [(vw - cw) / 2, (vh - ch) / 2];
    card.style.left = `${Math.round(x)}px`;
    card.style.top = `${Math.round(y)}px`;
    // The cursor shows what to click: the allowed control, or Next once it is open.
    const actEl = checking ? null : actEls().find((e) => visibleRect(e));
    const nb = nextButton();
    const aim = actEl || (nb && !nb.disabled ? nb : null);
    if (aim) {
      const r = visibleRect(aim) || aim.getBoundingClientRect();
      cursor.style.left = `${Math.round(r.left + Math.min(r.width * 0.55, 60))}px`;
      cursor.style.top = `${Math.round(r.top + r.height * 0.6)}px`;
    }
    cursor.classList.toggle("tap", Boolean(aim));
    raf = requestAnimationFrame(place);
  }

  // ------------------------------------------------------------ start and end
  function snapshot() {
    const scroller = $("page-scroll");
    return {
      view: !$("compare").hidden ? "compare" : !$("viewer").hidden ? "viewer" : "empty",
      docId: state.doc ? state.doc.id : null, sel: state.sel, page: state.page, zoom: state.zoom,
      fullscreen: isFullscreen(), listOpen: document.body.classList.contains("list-open"),
      scroll: { left: scroller.scrollLeft, top: scroller.scrollTop, panel: $("panel").scrollTop, list: $("sidebar").scrollTop },
      statuses: [...state.filter.statuses], query: state.filter.query,
      listQuery: state.listFilter.query, listToggles: [...state.listFilter.toggles],
      compare: { a: $("cmp-a").value, b: $("cmp-b").value },
    };
  }

  function resetFilters() {
    state.filter.statuses.clear();
    state.filter.query = "";
    $("value-search").value = "";
    state.listFilter.query = "";
    state.listFilter.toggles.clear();
    $("doc-search").value = "";
    state.pinned = null;
    state.reasonFor = null;
  }

  const imageLoaded = () => new Promise((resolve) => {
    const img = $("page-img");
    if (img.complete) { resolve(); return; }
    const done = () => { img.removeEventListener("load", done); img.removeEventListener("error", done); resolve(); };
    img.addEventListener("load", done);
    img.addEventListener("error", done);
    setTimeout(done, 3000);
  });

  async function restore(s) {
    state.filter.statuses = new Set(s.statuses);
    state.filter.query = s.query;
    $("value-search").value = s.query;
    state.listFilter.query = s.listQuery;
    state.listFilter.toggles = new Set(s.listToggles);
    $("doc-search").value = s.listQuery;
    state.pinned = null;
    state.reasonFor = null;
    state.doc = null;
    $("compare").hidden = true;
    await loadList();
    const exists = s.docId && state.docs.some((d) => d.id === s.docId);
    if (exists) {
      state.sel = s.sel;
      await openDoc(s.docId, true);
      showPage(s.page);
      setZoom(s.zoom);
      await imageLoaded();
      if (s.fullscreen) toggleFullscreen(true);
      const scroller = $("page-scroll");
      scroller.scrollLeft = s.scroll.left;
      scroller.scrollTop = s.scroll.top;
      $("panel").scrollTop = s.scroll.panel;
    } else if (state.docs.length) {
      await openDoc(state.docs[0].id);
    } else {
      $("viewer").hidden = true;
    }
    if (s.view === "compare" && state.docs.length) {
      internal(() => $("compare-open").click());
      for (const k of ["a", "b"]) if ([...$(`cmp-${k}`).options].some((o) => o.value === s.compare[k])) $(`cmp-${k}`).value = s.compare[k];
    }
    $("sidebar").scrollTop = s.scroll.list;
    toggleList(s.listOpen);
  }

  async function start() {
    if (active() || innerWidth < TOUR_MIN_WIDTH || !state.csrf) return;
    starting = true;
    saved = snapshot();
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    document.body.classList.add("touring");
    build();
    card.replaceChildren(el("div", "Guided tour", "tc-step"), el("p", "One moment…"));
    card.style.left = `${(innerWidth - card.offsetWidth) / 2}px`;
    card.style.top = `${(innerHeight - card.offsetHeight) / 2}px`;
    try {
      const res = await api("/api/tour/start", { method: "POST" });
      if (!starting) {  // ended (Esc) while the copy was being made
        api("/api/tour/end", { method: "POST", headers: { "X-Tour-Session": res.id } }).catch(() => {});
        return;
      }
      state.tour = res.id;
      clearMessages();
      toggleFullscreen(false);
      toggleShortcuts(false);
      toggleList(false);
      resetFilters();
      await loadList();
      // An ordinary starting point: any report but the one step 2 asks to open.
      const first = state.docs.find((d) => d.source_file !== TOUR_DOC) || state.docs[0];
      if (first) await openDoc(first.id);
    } catch (e) {
      starting = false;
      removeUi();
      document.body.classList.remove("touring");
      state.tour = null;
      message(`The tour could not start. ${sentence(e.message)}`, "error");
      return;
    }
    if (!starting) return;
    starting = false;
    show(0);
    raf = requestAnimationFrame(place);
  }

  async function end(finished) {
    if (!active()) return;
    const wasStarting = starting && i < 0;
    starting = false;
    clearInterval(timer);
    clearTimeout(scheduled);
    cancelAnimationFrame(raf);
    i = -1;
    removeUi();
    document.body.classList.remove("touring");
    try { localStorage.setItem(TOUR_FLAG, "1"); } catch (e) { /* private mode: the tour may show again */ }
    const id = state.tour;
    state.tour = null;
    clearMessages();
    if (id) {
      try { await api("/api/tour/end", { method: "POST", headers: { "X-Tour-Session": id } }); } catch (e) { /* removed at the next start */ }
    }
    if (saved && !wasStarting) {
      try { await restore(saved); } catch (e) { message(sentence(e.message), "error"); }
    } else if (saved && wasStarting) {
      try { await restore(saved); } catch (e) { /* nothing was changed yet */ }
    }
    saved = null;
    if (finished) $("tour-btn").focus({ preventScroll: true });
  }

  // Leaving the page during the tour removes the copy too (it is also removed at the next start).
  window.addEventListener("pagehide", () => {
    if (!state.tour) return;
    fetch("/api/tour/end", { method: "POST", keepalive: true,
      headers: { "X-CSRF-Token": state.csrf, "X-Tour-Session": state.tour } }).catch(() => {});
  });

  return { start, end, get step() { return i; }, get ready() { return ready; }, get active() { return active(); },
    get acted() { return acted; } };
})();

// "How it works" in the header starts the tour; it needs a window at least 900 px wide.
function updateTourButton() {
  const b = $("tour-btn");
  const tooNarrow = innerWidth < TOUR_MIN_WIDTH;
  b.disabled = tooNarrow;
  b.title = tooNarrow ? "The tour needs a wider window" : "A short guided tour on sample documents";
}
$("tour-btn").addEventListener("click", () => tour.start());
window.addEventListener("resize", updateTourButton);
updateTourButton();

// Called by app.js once the first screen is ready: the tour starts by itself on the first visit.
function tourAutoStart() {
  let seen = false;
  try { seen = localStorage.getItem(TOUR_FLAG) === "1"; } catch (e) { seen = false; }
  if (!seen && innerWidth >= TOUR_MIN_WIDTH) tour.start();
}
