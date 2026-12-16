"""Browser tests of the review screen (layout and mouse behaviour need a real layout engine).

Uses Playwright with the system Chromium (LABSHEET_CHROMIUM, or `chromium` / `google-chrome` on PATH)
or a browser installed with `playwright install chromium`. Skipped when no browser can be started.
"""

import os
import shutil
import socket
import threading
import time
from pathlib import Path

import pytest

from labsheet.config import load_config
from labsheet.pipeline import process_file
from labsheet.server import create_app
from tests.conftest import PASSES, ROOT, FakeExtractor

playwright_api = pytest.importorskip("playwright.sync_api")

SIDEBAR = 248  # px, see app.css
PAGE_SHARE = 0.38  # page preview share of the viewer width
SPLITTER = 5  # px, drag handle between panels


def page_with_panel(browser, live, which: str, panel: int, cols: dict | None = None):
    """A 1440 px window whose table panel is `panel` px wide because the page preview was widened
    (as if the user dragged the border), optionally with stored column widths."""
    import json

    url, docs = live
    layout = {"page": 1440 - SIDEBAR - 2 * SPLITTER - panel, "cols": cols or {}}
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    context.add_init_script(f"localStorage.setItem('labsheet.layout.v1', {json.dumps(json.dumps(layout))})")
    page = context.new_page()
    page.goto(url)
    page.wait_for_selector("#doc-list li")
    page.click(f"#doc-list li:has(.file:text-is('{docs[which].source_file}'))")
    page.wait_for_function(f"() => document.querySelector('#doc-head .doc-title')?.textContent === '{docs[which].source_file}'")
    page.wait_for_timeout(300)
    return page


def window_for_panel(panel: float) -> int:
    """Window width at which the table panel is `panel` px wide (default layout)."""
    return round(SIDEBAR + SPLITTER + (panel + SPLITTER) / (1 - PAGE_SHARE))


def _browser_path() -> str | None:
    for candidate in (os.environ.get("LABSHEET_CHROMIUM"), shutil.which("chromium"),
                      shutil.which("chromium-browser"), shutil.which("google-chrome")):
        if candidate:
            return candidate
    return None


@pytest.fixture(scope="module")
def live(synthetic, tmp_path_factory):
    """A running review server with a text PDF that has eGFR and a photo, both processed offline."""
    import uvicorn

    out, truths = synthetic
    work = tmp_path_factory.mktemp("ui-work")
    cfg = load_config(ROOT / "config.yaml")
    cfg["paths"] = {**cfg["paths"], "work_dir": str(work), "audit_log": str(work / "audit.jsonl")}
    text = next(t for t in truths.values()
                if t.kind == "pdf_text" and not t.attack and any(m.analyte == "egfr" for m in t.measurements))
    photo = next(t for t in truths.values() if t.kind == "photo" and not t.attack)
    mixed = next(t for t in truths.values() if t.kind == "pdf_text" and not t.attack and t is not text
                 and any(m.analyte == "glucose" for m in t.measurements))
    flagged = next(t for t in truths.values() if t.attack and t.attack.type == "hidden_white")

    def make_critical(_pass, rows):  # glucose far below the critical threshold -> Critical
        for r in rows:
            if r.raw_name in {m.raw_name for m in mixed.measurements if m.analyte == "glucose"}:
                r.value_raw, r.value, r.unit_raw = "1,1", 1.1, "mmol/l"
        return rows

    docs = {name: process_file(out / t.source_file, cfg, FakeExtractor(t, alter=alter), PASSES)
            for name, t, alter in (("text", text, None), ("photo", photo, None), ("mixed", mixed, make_critical),
                                   ("flagged", flagged, None))}

    # A three-page document: the text PDF three times, values spread over the pages.
    import pypdfium2 as pdfium

    src = pdfium.PdfDocument(str(out / text.source_file))
    multi = pdfium.PdfDocument.new()
    for _ in range(3):
        multi.import_pages(src)
    multi_path = work.parent / "multi-page.pdf"
    multi.save(str(multi_path))

    def spread(_pass, rows):
        for i, r in enumerate(rows):
            r.page = i % 3 + 1
        return rows

    docs["multi"] = process_file(multi_path, cfg, FakeExtractor(text, alter=spread), PASSES,
                                 display_name="multi-page.pdf")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(cfg), host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/", docs
    server.should_exit = True
    thread.join(timeout=5)


# These tests are about the review screen, so the guided tour is marked as seen and never starts.
TOUR_SEEN = "try { localStorage.setItem('labsheet_tour_done', '1'); } catch (e) {}"


class TourSeenBrowser:
    """The Playwright browser, with the tour flag set in every new page and context."""

    def __init__(self, browser):
        self._browser = browser

    def new_context(self, **kwargs):
        context = self._browser.new_context(**kwargs)
        context.add_init_script(TOUR_SEEN)
        return context

    def new_page(self, **kwargs):
        context = self.new_context(**kwargs)
        page = context.new_page()
        page.on("close", lambda _page: context.close())
        return page

    def __getattr__(self, name):
        return getattr(self._browser, name)


@pytest.fixture(scope="module")
def chromium():
    with playwright_api.sync_playwright() as p:
        try:
            b = p.chromium.launch(executable_path=_browser_path(), headless=True)
        except Exception as exc:  # noqa: BLE001 - no usable browser on this machine
            pytest.skip(f"no Chromium available: {exc}")
        yield b
        b.close()


@pytest.fixture(scope="module")
def browser(chromium):
    return TourSeenBrowser(chromium)


def open_doc(browser, live, which: str, width: int = 1440, height: int = 900, zoom: float = 1.0):
    """Open a document. `zoom` emulates browser zoom: a window of `width` px at 125% shows
    width / 1.25 CSS pixels at a device scale factor of 1.25."""
    url, docs = live
    page = browser.new_page(viewport={"width": round(width / zoom), "height": round(height / zoom)},
                            device_scale_factor=zoom)
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(url)
    page.wait_for_selector("#doc-list li", state="attached")
    name = docs[which].source_file
    if page.is_visible("#list-toggle"):  # narrow window: the list opens from the Documents button
        page.click("#list-toggle")
    page.click(f"#doc-list li:has(.file:text-is('{name}'))")
    page.wait_for_function(f"() => document.querySelector('#doc-head .doc-title')?.textContent === '{name}'")
    page.wait_for_function("() => { const i = document.getElementById('page-img'); return i.complete && i.naturalWidth > 0; }")
    page.wait_for_timeout(300)
    page.errors = errors
    return page


def zoom(page) -> float:
    return float(page.inner_text("#zoom-level").rstrip("%")) / 100


def point_under(page, x: float, y: float) -> tuple[float, float]:
    return tuple(page.evaluate(f"""() => {{ const r = document.getElementById('page').getBoundingClientRect();
        return [({x} - r.left) / r.width, ({y} - r.top) / r.height]; }}"""))


def scroll_centre(page):
    box = page.locator("#page-scroll").bounding_box()
    return box["x"] + box["width"] * 0.4, box["y"] + box["height"] * 0.3


# ---------------------------------------------------------------------------- preview: mouse first


def test_wheel_zooms_around_the_cursor_without_ctrl(browser, live):
    page = open_doc(browser, live, "text")
    x, y = scroll_centre(page)
    before = point_under(page, x, y)
    page.mouse.move(x, y)
    page.mouse.wheel(0, -300)
    page.wait_for_timeout(300)
    assert zoom(page) > 1.2
    assert point_under(page, x, y) == pytest.approx(before, abs=0.01)
    page.mouse.wheel(0, 600)
    page.wait_for_timeout(300)
    assert zoom(page) < 1.0
    assert page.errors == []


def test_touchpad_pinch_zooms(browser, live):
    page = open_doc(browser, live, "text")
    x, y = scroll_centre(page)
    page.mouse.move(x, y)
    page.keyboard.down("Control")  # Chromium reports a pinch as a wheel event with ctrlKey
    page.mouse.wheel(0, -40)
    page.keyboard.up("Control")
    page.wait_for_timeout(300)
    assert zoom(page) > 1.2


def test_left_drag_pans_the_page(browser, live):
    page = open_doc(browser, live, "text")
    x, y = scroll_centre(page)
    page.mouse.move(x, y)
    page.mouse.wheel(0, -500)
    page.wait_for_timeout(200)
    left0, top0 = page.evaluate("() => { const s = document.getElementById('page-scroll'); return [s.scrollLeft, s.scrollTop]; }")
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x - 120, y - 80, steps=6)
    page.mouse.up()
    left1, top1 = page.evaluate("() => { const s = document.getElementById('page-scroll'); return [s.scrollLeft, s.scrollTop]; }")
    assert left1 == pytest.approx(left0 + 120, abs=3) and top1 == pytest.approx(top0 + 80, abs=3)


def test_double_click_toggles_fit_and_250_at_the_point(browser, live):
    page = open_doc(browser, live, "text")
    x, y = scroll_centre(page)
    before = point_under(page, x, y)
    page.mouse.dblclick(x, y)
    page.wait_for_timeout(300)
    assert zoom(page) == pytest.approx(2.5)
    assert point_under(page, x, y) == pytest.approx(before, abs=0.01)
    page.mouse.dblclick(x, y)
    page.wait_for_timeout(300)
    assert zoom(page) == pytest.approx(1.0)


def test_keyboard_zoom_stays_available(browser, live):
    page = open_doc(browser, live, "text")
    page.keyboard.press("+")
    assert zoom(page) == pytest.approx(1.25)
    page.keyboard.press("-")
    page.keyboard.press("-")
    assert zoom(page) == pytest.approx(0.75)
    page.keyboard.press("0")
    assert zoom(page) == pytest.approx(1.0)
    page.keyboard.press("z")
    assert zoom(page) == pytest.approx(2.5)


def test_arrow_keys_keep_the_zoom_and_glide_to_the_new_box(browser, live):
    page = open_doc(browser, live, "text")
    page.keyboard.press("z")
    page.keyboard.press("ArrowDown")
    page.wait_for_timeout(900)  # smooth scrolling
    assert zoom(page) == pytest.approx(2.5)
    centre = page.evaluate("""() => { const s = document.getElementById('page-scroll').getBoundingClientRect();
        const b = document.getElementById('bbox').getBoundingClientRect();
        return [((b.left + b.right) / 2 - s.left) / s.width, ((b.top + b.bottom) / 2 - s.top) / s.height]; }""")
    assert centre == pytest.approx([0.5, 0.5], abs=0.08)


def test_preview_toolbar_groups_are_in_order(browser, live):
    page = open_doc(browser, live, "multi", width=1440)
    groups = page.evaluate("""() => [...document.querySelectorAll('#page-tools > *')].filter(g => g.offsetParent !== null)
        .map(g => g.id || g.className)""")
    assert groups == ["page-nav", "tool-group zoom-group", "tool-group view-group"]
    zoom_items = page.locator(".zoom-group > *").all_inner_texts()
    assert [t.strip() for t in zoom_items] == ["−", "100%", "+", "Fit"]


# ---------------------------------------------------------------------------- review table columns

ALWAYS = ["Status", "Parameter", "As printed", "Canonical"]


def visible_columns(page) -> dict[str, float]:
    return page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('#values thead th')]
        .filter(th => th.offsetParent !== null && th.getBoundingClientRect().width > 0 && th.textContent.trim())
        .map(th => [th.textContent.trim(), th.getBoundingClientRect().width]))""")


@pytest.mark.parametrize("panel", [600, 800, 1000])
def test_parameter_column_is_always_visible(browser, live, panel):
    width = window_for_panel(panel)
    page = open_doc(browser, live, "text", width=width)
    assert page.evaluate("() => document.getElementById('panel').clientWidth") == pytest.approx(panel, abs=3)
    cols = visible_columns(page)
    for name in ALWAYS:
        assert name in cols, (panel, cols)
    assert cols["Parameter"] >= 140, cols
    if "Unit" not in cols:  # Reference goes first, then Unit
        assert "Reference" not in cols
    if panel >= 800:
        assert set(cols) == {*ALWAYS, "Unit", "Reference"}
    overflow = page.evaluate("() => { const p = document.getElementById('panel'); return p.scrollWidth - p.clientWidth; }")
    assert overflow <= 0
    names = page.locator("#values tbody tr:not(.reason) td.c-param .param-name").all_inner_texts()
    assert names and all(n.strip() for n in names)


def test_narrow_panel_drops_reference_then_unit(browser, live):
    seen = []
    for panel in (900, 650, 480):
        page = page_with_panel(browser, live, "text", panel)
        assert page.evaluate("() => document.getElementById('panel').clientWidth") == pytest.approx(panel, abs=3)
        seen.append(set(visible_columns(page)))
    assert seen[0] == {*ALWAYS, "Unit", "Reference"}
    assert seen[1] == {*ALWAYS, "Unit"}
    assert seen[2] == set(ALWAYS)


def test_all_columns_fit_at_1440_and_reference_goes_first_at_1280(browser, live):
    page = open_doc(browser, live, "text", width=1440)
    cols = visible_columns(page)
    assert set(cols) == {*ALWAYS, "Unit", "Reference"} and cols["Parameter"] >= 140
    page = open_doc(browser, live, "text", width=1280)
    cols = visible_columns(page)
    assert "Reference" not in cols and set(ALWAYS) <= set(cols) and cols["Parameter"] >= 140


# ---------------------------------------------------------------------------- no truncated values or units


@pytest.mark.parametrize("width", [1100, 1280, 1440])
def test_values_and_units_are_never_cut(browser, live, width):
    page = open_doc(browser, live, "text", width=width)
    cells = page.evaluate("""() => [...document.querySelectorAll('#values tbody tr:not(.reason) td')]
        .filter(td => td.offsetParent !== null && !td.classList.contains('c-param'))
        .map(td => ({cls: td.className, text: td.innerText, ellipsis: getComputedStyle(td).textOverflow,
                     clipped: td.scrollWidth - td.clientWidth}))""")
    assert cells
    for c in cells:
        assert c["ellipsis"] != "ellipsis", c
        assert c["clipped"] <= 1, c
    egfr = page.locator("#values tbody tr:not(.reason)", has_text="eGFR")
    canonical = egfr.locator("td.c-canonical").inner_text()
    assert "ml/min/1.73\u00a0m²" in canonical.replace("\n", "")  # may wrap after the slash, never before m²


def test_only_parameter_names_use_an_ellipsis_with_full_name_in_tooltip(browser, live):
    page = open_doc(browser, live, "text", width=1100)
    names = page.evaluate("""() => [...document.querySelectorAll('#values .param-name, #values .param-sub')]
        .map(e => ({ellipsis: getComputedStyle(e).textOverflow, title: e.title, text: e.textContent}))""")
    assert names and all(n["ellipsis"] == "ellipsis" and n["title"] == n["text"] for n in names)


# ---------------------------------------------------------------------------- touchpad vs mouse wheel


def dispatch_wheel(page, init: dict) -> bool:
    """Dispatch a synthetic wheel event in the middle of the preview; True if the app took it (zoom)."""
    js_init = "{" + ", ".join(f"{k}: {str(v).lower() if isinstance(v, bool) else v}" for k, v in init.items()) + "}"
    return page.evaluate(f"""() => {{ const s = document.getElementById('page-scroll').getBoundingClientRect();
        const ev = new WheelEvent('wheel', Object.assign({{bubbles: true, cancelable: true,
            clientX: s.left + s.width / 2, clientY: s.top + s.height / 2}}, {js_init}));
        document.getElementById('page-scroll').dispatchEvent(ev); return ev.defaultPrevented; }}""")


@pytest.mark.parametrize("init, zooms", [
    (dict(deltaY=-100), True),                    # mouse wheel: large whole-pixel step
    (dict(deltaY=-3, deltaMode=1), True),         # mouse wheel in line mode
    (dict(deltaY=-4.5, ctrlKey=True), True),      # touchpad pinch (Chromium sets ctrlKey)
    (dict(deltaY=-7.25), False),                  # touchpad: small fractional delta
    (dict(deltaY=-30, deltaX=4), False),          # touchpad: horizontal component
    (dict(deltaY=-12), False),                    # unsure: small whole number -> scroll
])
def test_wheel_events_are_told_apart(browser, live, init, zooms):
    page = open_doc(browser, live, "text")
    taken = dispatch_wheel(page, init)
    page.wait_for_timeout(100)
    assert taken is zooms
    assert (zoom(page) != 1.0) is zooms


def test_two_finger_scroll_pans_instead_of_zooming(browser, live):
    page = open_doc(browser, live, "text")
    page.keyboard.press("z")  # zoom in so there is room to move in both directions
    page.wait_for_timeout(200)
    pos = lambda: page.evaluate("() => { const s = document.getElementById('page-scroll'); return [s.scrollLeft, s.scrollTop]; }")  # noqa: E731
    x, y = scroll_centre(page)
    page.mouse.move(x, y)
    left0, top0 = pos()
    page.mouse.wheel(0, 40.5)  # fractional: touchpad
    page.wait_for_timeout(300)
    left1, top1 = pos()
    page.mouse.wheel(30, 0)    # horizontal: touchpad
    page.wait_for_timeout(300)
    left2, _ = pos()
    assert zoom(page) == pytest.approx(2.5)
    assert top1 > top0 and left2 > left1


# ---------------------------------------------------------------------------- value filters


def visible_rows(page) -> list[dict]:
    return page.evaluate("""() => [...document.querySelectorAll('#values tbody tr[data-pos]')]
        .filter(r => !r.hidden).map(r => ({status: r.querySelector('td.c-status').innerText.trim(),
            name: r.querySelector('.param-name').innerText, sub: r.querySelector('.param-sub')?.innerText || '',
            selected: r.classList.contains('selected')}))""")


def toggles(page) -> dict[str, bool]:
    return page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('#status-filters .toggle')]
        .map(b => [b.textContent, b.getAttribute('aria-pressed') === 'true']))""")


def press_toggle(page, label: str):
    page.click(f"#status-filters .toggle:text-matches('^{label} \\\\(')")
    page.wait_for_timeout(100)


def test_status_toggles_show_counts_and_combine(browser, live):
    _, docs = live
    doc = docs["mixed"]
    page = open_doc(browser, live, "mixed")
    labels = toggles(page)
    counts = {s: sum(1 for m in doc.measurements if m.status == s) for s in ("critical", "needs_review", "auto_ok")}
    assert labels == {f"All ({len(doc.measurements)})": True, f"Critical ({counts['critical']})": False,
                      f"Review ({counts['needs_review']})": False, f"OK ({counts['auto_ok']})": False,
                      "Confirmed (0)": False, "Corrected (0)": False}
    assert counts["critical"] >= 1 and counts["needs_review"] >= 1
    press_toggle(page, "Critical")
    assert {r["status"] for r in visible_rows(page)} == {"Critical"}
    press_toggle(page, "Review")
    rows = visible_rows(page)
    assert {r["status"] for r in rows} == {"Critical", "Review"} and len(rows) == counts["critical"] + counts["needs_review"]
    press_toggle(page, "All")
    assert len(visible_rows(page)) == len(doc.measurements)


def test_search_ignores_case_and_polish_letters(browser, live):
    page = open_doc(browser, live, "mixed")
    rows = visible_rows(page)
    target = next((r for r in rows if any(c in r["sub"] for c in "ąćęłńóśźżĄĆĘŁŃÓŚŹŻ")), rows[0])
    folded = page.evaluate(f"() => fold({target['sub']!r})")
    page.fill("#value-search", folded.upper().replace("L", "l"))
    page.wait_for_timeout(150)
    found = visible_rows(page)
    assert target["sub"] in [r["sub"] for r in found] and len(found) < len(rows)
    assert page.evaluate("() => fold('Trójglicerydy').includes(fold('trojglicerydy')) && fold('Glukoza') === 'glukoza'")
    page.fill("#value-search", "chol")
    page.wait_for_timeout(150)
    assert all("chol" in page.evaluate(f"() => fold({r['name'] + ' ' + r['sub']!r})") for r in visible_rows(page))


def test_slash_focuses_search_escape_clears_and_empty_result_offers_clear(browser, live):
    page = open_doc(browser, live, "mixed")
    total = len(visible_rows(page))
    page.keyboard.press("/")
    assert page.evaluate("() => document.activeElement.id") == "value-search"
    page.keyboard.type("zzzz")
    page.wait_for_timeout(150)
    assert visible_rows(page) == []
    assert page.is_visible("#filter-empty") and page.inner_text("#filter-empty").startswith("No values match the filter")
    page.click("#filter-clear")
    assert len(visible_rows(page)) == total and not page.is_visible("#filter-empty")
    press_toggle(page, "OK")
    page.keyboard.press("Escape")
    page.wait_for_timeout(100)
    assert len(visible_rows(page)) == total and toggles(page)[f"All ({total})"] is True


def test_arrow_keys_move_only_through_visible_rows(browser, live):
    page = open_doc(browser, live, "mixed")
    press_toggle(page, "OK")
    ok = len(visible_rows(page))
    first = [r for r in visible_rows(page) if r["selected"]]
    assert len(first) == 1 and first[0]["status"] == "OK"  # the selection moved onto a visible row
    seen = {first[0]["name"] + first[0]["sub"]}
    for _ in range(ok + 2):
        page.keyboard.press("ArrowDown")
        selected = [r for r in visible_rows(page) if r["selected"]]
        assert len(selected) == 1 and selected[0]["status"] == "OK"
        seen.add(selected[0]["name"] + selected[0]["sub"])
    assert len(seen) == ok
    assert page.evaluate("() => [...document.querySelectorAll('#values tbody tr.selected')].every(r => !r.hidden)")


def test_filter_stays_when_another_document_is_opened(browser, live):
    url, docs = live
    page = open_doc(browser, live, "mixed")
    press_toggle(page, "Review")
    page.fill("#value-search", "")
    page.click(f"#doc-list li:has(.file:text-is('{docs['text'].source_file}'))")
    page.wait_for_function(f"() => document.querySelector('#doc-head .doc-title')?.textContent === '{docs['text'].source_file}'")
    page.wait_for_timeout(200)
    pressed = [k for k, v in toggles(page).items() if v]
    assert len(pressed) == 1 and pressed[0].startswith("Review (")
    rows = visible_rows(page)
    assert all(r["status"] == "Review" for r in rows)
    assert (rows == []) == page.is_visible("#filter-empty")


# ---------------------------------------------------------------------------- bulk confirmation and filters


def api_statuses(page, doc_id: str) -> list[str]:
    return page.evaluate(f"async () => (await (await fetch('/api/documents/{doc_id}')).json()).measurements.map(m => m.status)")


def test_bulk_confirm_counts_and_confirms_only_visible_rows(browser, live):
    _, docs = live
    doc = docs["mixed"]
    page = open_doc(browser, live, "mixed")
    page.fill("#value-search", "")
    page.keyboard.press("Escape")
    ok_total = sum(1 for s in api_statuses(page, doc.id) if s == "auto_ok")
    assert page.inner_text("#bulk-confirm") == f"Confirm all OK values ({ok_total})"
    page.fill("#value-search", "chol")
    page.wait_for_timeout(150)
    visible_ok = [r for r in visible_rows(page) if r["status"] == "OK"]
    n = len(visible_ok)
    assert n >= 1 and n < ok_total
    label = f"Confirm {n} visible OK value" + ("" if n == 1 else "s")
    assert page.inner_text("#bulk-confirm") == label
    assert page.inner_text("#key-a") == "confirm visible OK values"  # the legend does not follow the button
    page.locator("body").click(position={"x": 5, "y": 5})  # leave the search field, then use the shortcut
    page.keyboard.press("a")
    page.wait_for_selector("#message-action:not([hidden])")
    assert page.inner_text("#message-text") == f"Confirmed {n} visible OK value{'' if n == 1 else 's'}."
    assert page.inner_text("#message-action") == "Undo"
    statuses = api_statuses(page, doc.id)
    assert statuses.count("confirmed") == n and statuses.count("auto_ok") == ok_total - n
    page.click("#message-action")
    page.wait_for_timeout(300)
    assert api_statuses(page, doc.id).count("auto_ok") == ok_total


def test_critical_values_are_not_bulk_confirmed(browser, live):
    _, docs = live
    doc = docs["mixed"]
    page = open_doc(browser, live, "mixed")
    page.keyboard.press("Escape")
    press_toggle(page, "Critical")
    assert page.is_hidden("#bulk-confirm")  # nothing to confirm in bulk in this view
    page.keyboard.press("a")
    page.wait_for_timeout(200)
    assert page.inner_text("#message-text").startswith("Critical values are confirmed one by one")
    assert "critical" in api_statuses(page, doc.id)
    page.keyboard.press("Enter")  # one by one is allowed, with a reason
    page.fill("#critical-reason", "Checked against original document")
    page.press("#critical-reason", "Enter")
    page.wait_for_timeout(300)
    assert api_statuses(page, doc.id)[[i for i, m in enumerate(doc.measurements) if m.status == "critical"][0]] == "confirmed"
    page.keyboard.press("u")  # restore for the other tests
    page.wait_for_timeout(300)
    assert "critical" in api_statuses(page, doc.id)


def test_flagged_document_bulk_button_follows_the_filter(browser, live):
    _, docs = live
    doc = docs["flagged"]
    page = open_doc(browser, live, "flagged")
    page.keyboard.press("Escape")
    total = sum(1 for s in api_statuses(page, doc.id) if s in ("auto_ok", "needs_review"))
    assert page.is_hidden("#bulk-confirm")
    assert page.inner_text("#confirm-all") == f"Confirm all values ({total})" and page.is_disabled("#confirm-all")
    page.check("#flag-ack")
    page.fill("#value-search", visible_rows(page)[0]["name"])
    page.wait_for_timeout(150)
    n = len(visible_rows(page))
    assert page.inner_text("#confirm-all") == f"Confirm {n} visible value{'' if n == 1 else 's'}"
    page.click("#confirm-all")
    page.wait_for_selector("#message-action:not([hidden])")
    assert page.inner_text("#message-text") == f"Confirmed {n} visible value{'' if n == 1 else 's'}."
    assert api_statuses(page, doc.id).count("confirmed") == n
    page.click("#message-action")
    page.wait_for_timeout(300)
    assert api_statuses(page, doc.id).count("confirmed") == 0


# ---------------------------------------------------------------------------- document list filter


def listed(page) -> list[str]:
    return page.evaluate("() => [...document.querySelectorAll('#doc-list li')].filter(li => !li.hidden).map(li => li.querySelector('.file').textContent)")


def doc_toggles(page) -> dict[str, str]:
    return page.evaluate("() => Object.fromEntries([...document.querySelectorAll('#doc-toggles .toggle')].map(b => [b.dataset.key, b.textContent]))")


def test_document_list_search_by_file_and_lab(browser, live):
    _, docs = live
    page = open_doc(browser, live, "text")
    everything = sorted(listed(page))
    assert len(everything) == len(docs)
    page.fill("#doc-search", docs["photo"].source_file.upper())
    page.wait_for_timeout(100)
    assert listed(page) == [docs["photo"].source_file]
    lab = docs["mixed"].lab_name
    page.fill("#doc-search", lab.lower())
    page.wait_for_timeout(100)
    shown = listed(page)
    assert docs["mixed"].source_file in shown
    assert all(d.lab_name == lab for d in docs.values() if d.source_file in shown)
    page.fill("#doc-search", "no such document")
    page.wait_for_timeout(100)
    assert listed(page) == [] and page.is_visible("#list-empty")
    page.click("#list-clear")
    assert sorted(listed(page)) == everything


def test_document_list_toggles(browser, live):
    _, docs = live
    page = open_doc(browser, live, "text")
    labels = doc_toggles(page)
    needs = [d for d in docs.values() if any(m.status in ("critical", "needs_review") for m in d.measurements)]
    flagged = [d for d in docs.values() if d.doc_flags]
    assert labels == {"needs": f"Needs attention ({len(needs)})", "flagged": f"Flagged ({len(flagged)})", "done": "Done (0)"}
    page.click("#doc-toggles .toggle[data-key='needs']")
    assert sorted(listed(page)) == sorted(d.source_file for d in needs)
    page.click("#doc-toggles .toggle[data-key='needs']")
    page.click("#doc-toggles .toggle[data-key='flagged']")
    assert listed(page) == [d.source_file for d in flagged]
    # Confirm every value of one document: it becomes Done.
    doc = docs["photo"]
    batch = page.evaluate(f"""async () => {{
        const d = await api('/api/documents/{doc.id}');
        for (const [i, m] of d.measurements.entries()) if (m.status !== 'auto_ok')
            await api(`/api/documents/{doc.id}/measurements/${{i}}/confirm`, {{method: 'POST'}});
        return (await api('/api/documents/{doc.id}/confirm-auto-ok', {{method: 'POST'}})).batch; }}""")
    page.reload()
    page.wait_for_selector("#doc-list li")
    page.click("#doc-toggles .toggle[data-key='done']")
    assert listed(page) == [doc.source_file] and doc_toggles(page)["done"] == "Done (1)"
    page.evaluate(f"""async () => {{
        await api('/api/documents/{doc.id}/undo-bulk', {{method: 'POST', headers: {{'Content-Type': 'application/json'}},
            body: JSON.stringify({{batch: '{batch}'}})}});
        const d = await api('/api/documents/{doc.id}');
        for (const [i, m] of d.measurements.entries()) if (m.status === 'confirmed')
            await api(`/api/documents/{doc.id}/measurements/${{i}}/undo`, {{method: 'POST'}}); }}""")


# ---------------------------------------------------------------------------- labels never break


@pytest.mark.parametrize("zoom_level", [1.25, 1.5])
@pytest.mark.parametrize("width", [1280, 1440])
def test_status_labels_never_wrap(browser, live, width, zoom_level):
    _, docs = live
    doc = docs["mixed"]
    page = open_doc(browser, live, "mixed", width=width, zoom=zoom_level)
    page.keyboard.press("Escape")
    idx = next(i for i, m in enumerate(doc.measurements) if m.status == "auto_ok")
    page.evaluate(f"async () => {{ await api('/api/documents/{doc.id}/measurements/{idx}/confirm', {{method: 'POST'}});"
                  f" await openDoc('{doc.id}'); }}")
    page.wait_for_timeout(300)
    try:
        pills = page.evaluate("""() => [...document.querySelectorAll('#values td.c-status .pill')]
            .filter(p => p.offsetParent !== null).map(p => { const r = document.createRange(); r.selectNodeContents(p);
              const lines = new Set([...r.getClientRects()].map(x => Math.round(x.top))).size;
              const cell = p.closest('td').getBoundingClientRect(), box = p.getBoundingClientRect();
              return {text: p.textContent, lines, inside: box.right <= cell.right + 0.5, ws: getComputedStyle(p).whiteSpace}; })""")
        assert "Confirmed" in [p["text"] for p in pills]
        for p in pills:
            assert p["lines"] == 1 and p["inside"] and p["ws"] == "nowrap", p
    finally:
        page.evaluate(f"async () => api('/api/documents/{doc.id}/measurements/{idx}/undo', {{method: 'POST'}})")


def test_no_mid_word_breaking_outside_parameter_names(browser, live):
    page = open_doc(browser, live, "flagged", width=1280, zoom=1.25)
    offenders = page.evaluate("""() => [...document.querySelectorAll('body *')].filter(e => {
        const cs = getComputedStyle(e);
        const breaks = cs.wordBreak === 'break-all' || cs.wordBreak === 'break-word'
            || cs.overflowWrap === 'anywhere' || cs.overflowWrap === 'break-word';
        return breaks && !e.closest('.param-name, .param-sub'); }).map(e => e.tagName + '.' + e.className + '#' + e.id)""")
    assert offenders == []


# ---------------------------------------------------------------------------- resizable panels and columns


def width_of(page, selector: str) -> float:
    return page.evaluate(f"() => document.querySelector({selector!r}).getBoundingClientRect().width")


def drag(page, selector: str, dx: float):
    box = page.locator(selector).first.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + dx, y, steps=8)
    page.mouse.up()
    page.wait_for_timeout(150)


def test_dragging_panel_borders_resizes_with_minimums(browser, live):
    page = open_doc(browser, live, "text", width=1440)
    side0, wrap0 = width_of(page, "#sidebar"), width_of(page, "#page-wrap")
    drag(page, "#split-sidebar", 60)
    assert width_of(page, "#sidebar") == pytest.approx(side0 + 60, abs=2)
    drag(page, "#split-sidebar", -1000)
    assert width_of(page, "#sidebar") == pytest.approx(180, abs=1)  # minimum
    wrap0 = width_of(page, "#page-wrap")  # the preview keeps its share of the wider viewer
    drag(page, "#split-page", 80)
    assert width_of(page, "#page-wrap") == pytest.approx(wrap0 + 80, abs=2)
    drag(page, "#split-page", 2000)
    assert width_of(page, "#panel") >= 420 - 1  # the table panel keeps its minimum
    drag(page, "#split-page", -2000)
    assert width_of(page, "#page-wrap") == pytest.approx(240, abs=1)


def test_dragging_a_column_edge_resizes_it_and_parameter_takes_the_rest(browser, live):
    page = open_doc(browser, live, "text", width=1800)  # room for Parameter to give 40 px
    table0, unit0, param0 = width_of(page, "#values"), width_of(page, "#values th.c-unit"), width_of(page, "#values th.c-param")
    drag(page, "#values th.c-unit .col-resize", 40)
    assert width_of(page, "#values th.c-unit") == pytest.approx(unit0 + 40, abs=2)
    assert width_of(page, "#values th.c-param") == pytest.approx(param0 - 40, abs=2)
    assert width_of(page, "#values") == pytest.approx(table0, abs=1)
    drag(page, "#values th.c-canonical .col-resize", 2000)
    assert width_of(page, "#values th.c-param") >= 140 - 1  # Parameter keeps its minimum
    drag(page, "#values th.c-status .col-resize", -500)
    status = width_of(page, "#values th.c-status")
    assert status == pytest.approx(page.evaluate("() => state.statusWidth"), abs=1)  # longest label
    assert page.evaluate("() => document.querySelector('#values th.c-status').style.cursor || getComputedStyle(document.querySelector('#values th .col-resize')).cursor") == "col-resize"


def test_double_click_fits_a_column_to_its_content(browser, live):
    page = open_doc(browser, live, "text", width=1440)
    page.locator("#values th.c-canonical .col-resize").dblclick()
    page.wait_for_timeout(150)
    lines = page.evaluate("""() => [...document.querySelectorAll('#values tbody tr[data-pos] td.c-canonical')]
        .filter(td => td.offsetParent !== null && td.textContent).map(td => {
          const r = document.createRange(); r.selectNodeContents(td);
          return new Set([...r.getClientRects()].map(x => Math.round(x.top))).size; })""")
    assert lines and max(lines) == 1  # every Canonical value now fits on one line


def test_layout_is_kept_in_local_storage_and_reset(browser, live):
    url, docs = live
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.goto(url)
    page.wait_for_selector("#doc-list li")
    page.click(f"#doc-list li:has(.file:text-is('{docs['text'].source_file}'))")
    page.wait_for_timeout(300)
    drag(page, "#split-sidebar", 50)
    drag(page, "#values th.c-unit .col-resize", 30)
    side, unit = width_of(page, "#sidebar"), width_of(page, "#values th.c-unit")
    page.reload()
    page.wait_for_selector("#values tbody tr")
    page.wait_for_timeout(300)
    assert width_of(page, "#sidebar") == pytest.approx(side, abs=1)
    assert width_of(page, "#values th.c-unit") == pytest.approx(unit, abs=1)
    page.click("#reset-layout")
    page.wait_for_timeout(150)
    assert width_of(page, "#sidebar") == pytest.approx(248, abs=1)
    assert page.evaluate("() => localStorage.getItem('labsheet.layout.v1')") is None
    context.close()


@pytest.mark.parametrize("storage", ["broken-json", "throws"])
def test_unusable_storage_falls_back_to_the_default_layout(browser, live, storage):
    url, _ = live
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    if storage == "broken-json":
        context.add_init_script("localStorage.setItem('labsheet.layout.v1', '{not json')")
    else:
        context.add_init_script("Storage.prototype.getItem = () => { throw new Error('denied'); };"
                                "Storage.prototype.setItem = () => { throw new Error('denied'); };")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(url)
    page.wait_for_selector("#values tbody tr")
    assert width_of(page, "#sidebar") == pytest.approx(248, abs=1)
    drag(page, "#split-sidebar", 40)  # saving fails silently
    assert errors == []
    context.close()


def test_column_hiding_still_works_with_stored_widths(browser, live):
    page = page_with_panel(browser, live, "text", 480, cols={"c-canonical": 300, "c-printed": 200})
    cols = visible_columns(page)
    assert set(cols) == set(ALWAYS) and cols["Parameter"] >= 140 - 1


# ---------------------------------------------------------------------------- inline Undo


def test_undo_is_in_the_row_and_no_sub_row_without_reasons(browser, live):
    _, docs = live
    doc = docs["mixed"]
    page = open_doc(browser, live, "mixed")
    page.keyboard.press("Escape")
    press_toggle(page, "OK")
    page.keyboard.press("Enter")  # confirm the first OK value
    page.wait_for_timeout(300)
    press_toggle(page, "OK")
    press_toggle(page, "Confirmed")
    row = page.locator("#values tbody tr.selected")
    assert row.locator("td.c-status").inner_text().strip() == "Confirmed"
    undo = row.locator("td.c-actions button.undo")
    assert undo.is_visible() and undo.bounding_box()["y"] < row.bounding_box()["y"] + row.bounding_box()["height"]
    assert page.locator("#values tbody tr.reason").count() == 0  # no reasons, so no sub-row
    page.keyboard.press("Escape")  # all rows; the confirmed row is no longer the only one
    other = page.locator("#values tbody tr:not(.reason):not(.selected)").first
    assert other.locator("button.undo").count() == 0 or not other.locator("button.undo").is_visible()
    undo = page.locator("#values tbody tr", has=page.locator("td.c-status", has_text="Confirmed")).locator("button.undo")
    page.mouse.move(0, 0)
    page.locator("#values tbody tr", has=page.locator("td.c-status", has_text="Confirmed")).hover()
    assert undo.is_visible()
    undo.click()
    page.wait_for_timeout(300)
    assert "confirmed" not in api_statuses(page, doc.id)


def test_reasons_still_show_in_a_sub_row(browser, live):
    page = open_doc(browser, live, "mixed")
    page.keyboard.press("Escape")
    press_toggle(page, "Review")
    assert page.locator("#values tbody tr.reason").count() == 1
    assert page.locator("#values tbody tr.reason button").count() == 0


# ---------------------------------------------------------------------------- table fills the panel


def table_gap(page) -> dict:
    return page.evaluate("""() => { const p = document.getElementById('panel'), cs = getComputedStyle(p);
        const pr = p.getBoundingClientRect(), t = document.getElementById('values').getBoundingClientRect();
        const contentRight = pr.left + p.clientLeft + p.clientWidth - parseFloat(cs.paddingRight);
        const contentLeft = pr.left + p.clientLeft + parseFloat(cs.paddingLeft);
        const rows = [...document.querySelectorAll('#values tbody tr[data-pos]')].filter(r => !r.hidden)
            .map(r => r.getBoundingClientRect().right);
        return {left: t.left - contentLeft, right: contentRight - t.right,
                rowsRight: Math.max(...rows.map(x => Math.abs(contentRight - x)))}; }""")


@pytest.mark.parametrize("width, zoom_level", [(960, 1.0), (1280, 1.0), (1440, 1.0), (1280, 1.25), (960, 1.25)])
def test_table_fills_the_panel_width(browser, live, width, zoom_level):
    page = open_doc(browser, live, "mixed", width=width, zoom=zoom_level)
    gap = table_gap(page)
    assert abs(gap["left"]) <= 1 and abs(gap["right"]) <= 1 and gap["rowsRight"] <= 1, gap


def test_table_still_fills_the_panel_after_resizing(browser, live):
    page = open_doc(browser, live, "mixed", width=1440)
    drag(page, "#values th.c-canonical .col-resize", -40)
    drag(page, "#split-page", -80)
    gap = table_gap(page)
    assert abs(gap["right"]) <= 1 and gap["rowsRight"] <= 1, gap


# ---------------------------------------------------------------------------- stable legend, bulk button states


def test_shortcut_legend_is_fixed_and_bulk_button_says_all_reviewed(browser, live):
    _, docs = live
    doc = docs["text"]
    page = open_doc(browser, live, "text")
    page.keyboard.press("Escape")
    legend = page.inner_text("#key-a")
    assert legend == "confirm visible OK values"
    page.fill("#value-search", "zzzz")
    page.wait_for_timeout(100)
    assert page.inner_text("#key-a") == legend and page.is_hidden("#bulk-confirm")
    page.keyboard.press("Escape")
    batch = page.evaluate(f"""async () => {{
        const d = await api('/api/documents/{doc.id}');
        for (const [i, m] of d.measurements.entries()) if (!['auto_ok', 'confirmed'].includes(m.status))
            await api(`/api/documents/{doc.id}/measurements/${{i}}/confirm`, {{method: 'POST'}});
        const r = await api('/api/documents/{doc.id}/confirm-auto-ok', {{method: 'POST'}});
        await openDoc('{doc.id}'); return r.batch; }}""")
    page.wait_for_timeout(300)
    try:
        assert page.inner_text("#bulk-confirm") == "All values reviewed"
        assert page.is_visible("#bulk-confirm") and page.is_disabled("#bulk-confirm")
        assert page.inner_text("#key-a") == legend
    finally:
        page.evaluate(f"""async () => {{
            await api('/api/documents/{doc.id}/undo-bulk', {{method: 'POST', headers: {{'Content-Type': 'application/json'}},
                body: JSON.stringify({{batch: '{batch}'}})}});
            const d = await api('/api/documents/{doc.id}');
            for (const [i, m] of d.measurements.entries()) if (m.status === 'confirmed')
                await api(`/api/documents/{doc.id}/measurements/${{i}}/undo`, {{method: 'POST'}}); }}""")


# ---------------------------------------------------------------------------- document header and shortcuts


@pytest.mark.parametrize("width, zoom_level", [(960, 1.0), (1280, 1.25), (1440, 1.0)])
def test_document_metadata_is_one_line_with_the_lab_shortened(browser, live, width, zoom_level):
    _, docs = live
    page = open_doc(browser, live, "mixed", width=width, zoom=zoom_level)
    meta = page.evaluate("""() => { const m = document.querySelector('.doc-meta'), lab = m.querySelector('.meta-lab');
        const r = document.createRange(); r.selectNodeContents(m);
        const tops = [...r.getClientRects()].map(x => x.top);
        return {lines: Math.max(...tops) - Math.min(...tops) < 4 ? 1 : 2,
                overflow: m.scrollWidth - m.clientWidth, labCut: lab.scrollWidth > lab.clientWidth,
                labTitle: lab.title, labEllipsis: getComputedStyle(lab).textOverflow,
                parts: [...m.querySelectorAll('.meta-part')].map(p => p.scrollWidth <= p.clientWidth + 1)}; }""")
    assert meta["lines"] == 1 and meta["overflow"] <= 1, meta
    assert meta["labTitle"] == docs["mixed"].lab_name and meta["labEllipsis"] == "ellipsis"
    assert all(meta["parts"])  # date, type and what was sent are never cut


def test_shortcuts_are_under_a_button(browser, live):
    page = open_doc(browser, live, "mixed")
    assert page.is_hidden("#keys")
    page.click("#shortcuts-toggle")
    assert page.is_visible("#keys") and "Enter" in page.inner_text("#keys")
    assert page.get_attribute("#shortcuts-toggle", "aria-expanded") == "true"
    page.keyboard.press("Escape")
    assert page.is_hidden("#keys")
    page.click("#shortcuts-toggle")
    page.mouse.click(5, 300)  # a click elsewhere closes it
    assert page.is_hidden("#keys")
    assert page.is_visible("#reset-layout")


# ---------------------------------------------------------------------------- actions column is part of the row


def pixel(page, x: float, y: float) -> tuple[int, int, int]:
    import io

    from PIL import Image

    png = page.screenshot(clip={"x": x, "y": y, "width": 1, "height": 1})
    return Image.open(io.BytesIO(png)).convert("RGB").getpixel((0, 0))


def row_colours(page, row) -> tuple[tuple, tuple]:
    """Colour of an empty spot in the Parameter cell and in the actions cell of a row."""
    param = row.locator("td.c-param").bounding_box()
    actions = row.locator("td.c-actions").bounding_box()
    y = param["y"] + param["height"] - 3  # bottom padding: no text there
    return pixel(page, param["x"] + param["width"] - 6, y), pixel(page, actions["x"] + 3, y)


@pytest.mark.parametrize("width", [960, window_for_panel(700)])
def test_actions_cell_has_the_row_background(browser, live, width):
    page = open_doc(browser, live, "mixed", width=width)
    page.keyboard.press("Escape")
    rows = page.locator("#values tbody tr[data-pos]")
    critical = page.locator("#values tbody tr.critical").first
    page.mouse.move(0, 0)
    page.locator("#value-search").focus()  # move the selection away from the Critical row
    page.locator("#value-search").blur()
    page.keyboard.press("ArrowDown")
    selected = page.locator("#values tbody tr.selected").first
    plain_row = page.locator("#values tbody tr.auto_ok:not(.selected)").first
    for row in (critical, selected, plain_row):
        param, actions = row_colours(page, row)
        assert max(abs(a - b) for a, b in zip(param, actions)) <= 3, (row.get_attribute("class"), param, actions)
    plain_row.hover()  # hovered row
    param, actions = row_colours(page, plain_row)
    assert max(abs(a - b) for a, b in zip(param, actions)) <= 3
    page.mouse.move(0, 0)
    page.keyboard.press("ArrowUp")  # the Critical row selected
    selected_critical = page.locator("#values tbody tr.critical.selected")
    assert selected_critical.count() == 1
    param, actions = row_colours(page, selected_critical)
    assert max(abs(a - b) for a, b in zip(param, actions)) <= 3
    gap = table_gap(page)
    assert abs(gap["right"]) <= 1 and gap["rowsRight"] <= 1
    assert rows.count() > 0


# ---------------------------------------------------------------------------- narrow table panel


def canonical_layout(page) -> list[dict]:
    """For each Canonical value: number of lines, and whether the number and its unit share a line."""
    return page.evaluate("""() => [...document.querySelectorAll('#values tbody tr[data-pos]:not([hidden]) td.c-canonical')]
        .filter(td => td.textContent.includes('\\u00a0')).map(td => {
          const all = document.createRange(); all.selectNodeContents(td);
          const tops = [...all.getClientRects()].map(r => Math.round(r.top));
          const text = td.firstChild; const k = text.textContent.indexOf('\\u00a0');
          const num = document.createRange(); num.setStart(text, 0); num.setEnd(text, k);
          const unit = document.createRange(); unit.setStart(text, k + 1); unit.setEnd(text, k + 2);
          return {text: td.textContent, lines: new Set(tops).size,
                  together: Math.abs(num.getBoundingClientRect().top - unit.getBoundingClientRect().top) < 3}; })""")


@pytest.mark.parametrize("panel", [600, 700])
def test_canonical_values_stay_compact_in_a_narrow_panel(browser, live, panel):
    page = open_doc(browser, live, "text", width=window_for_panel(panel))
    values = canonical_layout(page)
    assert values and any("ml/min/" in v["text"] for v in values)
    for v in values:
        assert v["lines"] <= 2 and v["together"], v
    cols = visible_columns(page)
    assert cols["Parameter"] >= 140
    if any(v["lines"] > 1 for v in values):  # Canonical wraps only when Reference and Unit are already gone
        assert "Reference" not in cols and "Unit" not in cols


def test_unit_breaks_only_after_a_slash_when_it_does_not_fit(browser, live):
    page = open_doc(browser, live, "text", width=1440)
    values = canonical_layout(page)
    assert all(v["lines"] == 1 for v in values)  # plenty of room: no breaks at all
    units = page.evaluate("""() => [...document.querySelectorAll('#values tbody tr[data-pos] td.c-unit')]
        .filter(td => td.offsetParent !== null && td.textContent).map(td => {
          const r = document.createRange(); r.selectNodeContents(td);
          const rects = [...r.getClientRects()];
          return {text: td.textContent, lines: new Set(rects.map(x => Math.round(x.top))).size,
                  fits: td.scrollWidth <= td.clientWidth + 1}; })""")
    for u in units:
        if u["lines"] > 1:
            assert "/" in u["text"], u


# ---------------------------------------------------------------------------- full-screen preview


def fs_rect(page) -> dict:
    return page.evaluate("() => { const r = document.getElementById('page-wrap').getBoundingClientRect();"
                         " return {x: r.x, y: r.y, w: r.width, h: r.height, vw: innerWidth, vh: innerHeight}; }")


def test_full_screen_preview_opens_and_closes(browser, live):
    page = open_doc(browser, live, "text", width=1280)
    page.keyboard.press("f")
    r = fs_rect(page)
    assert (r["x"], r["y"], r["w"], r["h"]) == (0, 0, r["vw"], r["vh"])
    assert page.is_visible("#fs-bar") and page.inner_text("#fullscreen") == "Exit full screen"
    page.keyboard.press("Escape")
    assert fs_rect(page)["w"] < 1280 and not page.is_visible("#fs-bar")
    page.click("#fullscreen")
    assert fs_rect(page)["w"] == 1280
    page.click("#fullscreen")
    assert fs_rect(page)["w"] < 1280


def test_full_screen_keeps_zoom_pan_box_and_arrows(browser, live):
    page = open_doc(browser, live, "text", width=1280)
    page.keyboard.press("f")
    bar = page.inner_text("#fs-bar")
    assert page.is_visible("#bbox")
    x, y = scroll_centre(page)
    page.mouse.move(x, y)
    page.mouse.wheel(0, -300)
    page.wait_for_timeout(200)
    assert zoom(page) > 1.2
    left0 = page.evaluate("() => document.getElementById('page-scroll').scrollLeft")
    page.mouse.down()
    page.mouse.move(x - 100, y, steps=5)
    page.mouse.up()
    assert page.evaluate("() => document.getElementById('page-scroll').scrollLeft") > left0
    box0 = page.locator("#bbox").bounding_box()
    page.keyboard.press("ArrowDown")
    page.wait_for_timeout(900)
    assert page.inner_text("#fs-bar") != bar
    assert page.locator("#bbox").bounding_box() != box0
    selected = page.locator("#values tbody tr.selected .param-name").inner_text()
    status = page.locator("#values tbody tr.selected td.c-status").inner_text().strip()
    text = page.inner_text("#fs-bar")
    assert selected in text and status in text


@pytest.mark.parametrize("where", ["search", "edit"])
def test_f_does_nothing_while_typing(browser, live, where):
    page = open_doc(browser, live, "text", width=1280)
    if where == "search":
        page.keyboard.press("/")
    else:
        page.keyboard.press("e")
        page.wait_for_selector("#values td input")
    page.keyboard.press("f")
    assert fs_rect(page)["w"] < 1280
    page.keyboard.press("Escape")


def test_header_shows_name_and_author_link(browser, live):
    page = open_doc(browser, live, "text")
    assert page.title() == "LabSheet - review"
    assert page.inner_text("header .brand") == "LabSheet"
    assert page.inner_text("header .author").strip() == "by Kacper Powolny"
    link = page.locator("header .author a.author-name")
    assert link.get_attribute("href") == "https://github.com/FR4TLIZ"
    assert link.get_attribute("target") == "_blank" and link.get_attribute("rel") == "noopener noreferrer"
    assert "labsheet" not in page.inner_text("body")


def test_metadata_parts_are_separated_by_a_spaced_dot(browser, live):
    page = open_doc(browser, live, "mixed", width=1440)
    gaps = page.evaluate("""() => [...document.querySelectorAll('.doc-meta .meta-sep')].map(sep => {
        const a = sep.previousElementSibling.getBoundingClientRect(), b = sep.nextElementSibling.getBoundingClientRect();
        const s = sep.getBoundingClientRect(), r = document.createRange(); r.selectNodeContents(sep);
        const dot = r.getBoundingClientRect();
        return [dot.left - a.right, b.left - dot.right]; })""")
    assert gaps and all(left >= 3 and right >= 3 for left, right in gaps), gaps
    assert page.inner_text(".doc-meta").count("·") == len(gaps)


# ---------------------------------------------------------------------------- narrow windows


@pytest.mark.parametrize("width, zoom_level", [(960, 1.0), (960, 1.25), (1280, 1.25)])
def test_narrow_window_folds_the_list_and_keeps_the_table_usable(browser, live, width, zoom_level):
    _, docs = live
    page = open_doc(browser, live, "text", width=width, zoom=zoom_level)
    header = page.evaluate("() => { const h = document.querySelector('header'); return h.getBoundingClientRect().height; }")
    assert header < 56  # one line: nothing in the top bar wraps
    assert page.is_hidden("#sidebar") and page.is_visible("#list-toggle")
    cols = visible_columns(page)
    assert set(ALWAYS) <= set(cols) and cols["Parameter"] >= 140
    for v in canonical_layout(page):
        assert v["lines"] <= 2 and v["together"], v
    gap = table_gap(page)
    assert abs(gap["right"]) <= 1 and gap["rowsRight"] <= 1
    tools = page.evaluate("() => { const t = document.getElementById('page-tools'); return t.getBoundingClientRect().height; }")
    assert tools < 34  # the preview toolbar stays one line (it scrolls sideways if needed)
    page.click("#list-toggle")
    assert page.is_visible("#sidebar")
    page.click(f"#doc-list li:has(.file:text-is('{docs['mixed'].source_file}'))")
    page.wait_for_function(f"() => document.querySelector('#doc-head .doc-title')?.textContent === '{docs['mixed'].source_file}'")
    assert page.is_hidden("#sidebar")  # choosing a document closes the list


def test_wide_window_shows_the_list_without_the_toggle(browser, live):
    page = open_doc(browser, live, "text", width=1440)
    assert page.is_visible("#sidebar") and page.is_hidden("#list-toggle")


def test_canonical_is_the_last_column_to_narrow(browser, live):
    page = open_doc(browser, live, "text", width=960, zoom=1.25)
    printed = width_of(page, "#values th.c-printed")
    lines = [v["lines"] for v in canonical_layout(page)]
    assert max(lines) == 1 or printed <= 48 + 1  # Canonical wraps only once As printed is at its minimum


# ---------------------------------------------------------------------------- page navigation


def pager(page) -> dict:
    return page.evaluate("""() => ({hidden: document.getElementById('page-nav').hidden,
        value: document.getElementById('page-input').value, count: document.getElementById('page-count').textContent,
        prev: document.getElementById('page-prev').disabled, next: document.getElementById('page-next').disabled,
        src: document.getElementById('page-img').getAttribute('src')})""")


def go_to(page, n: int):
    page.evaluate(f"() => goToPage({n})")
    page.wait_for_timeout(100)


def test_page_navigation_is_hidden_for_one_page(browser, live):
    page = open_doc(browser, live, "text")
    assert pager(page)["hidden"] is True and page.is_hidden("#page-nav")


def test_arrows_switch_pages_and_are_disabled_at_the_ends(browser, live):
    page = open_doc(browser, live, "multi")
    assert page.is_visible("#page-nav") and pager(page)["count"] == "/ 3"
    assert page.get_attribute("#page-prev", "aria-label") == "Previous page" == page.get_attribute("#page-prev", "title")
    assert page.get_attribute("#page-next", "aria-label") == "Next page" == page.get_attribute("#page-next", "title")
    go_to(page, 1)
    p = pager(page)
    assert p["value"] == "1" and p["prev"] and not p["next"] and p["src"].endswith("/pages/1")
    page.click("#page-next")
    p = pager(page)
    assert p["value"] == "2" and not p["prev"] and not p["next"] and p["src"].endswith("/pages/2")
    page.click("#page-next")
    p = pager(page)
    assert p["value"] == "3" and p["next"] and p["src"].endswith("/pages/3")
    page.click("#page-prev")
    assert pager(page)["value"] == "2"


def test_typing_a_page_number(browser, live):
    page = open_doc(browser, live, "multi")
    page.fill("#page-input", "3")
    page.press("#page-input", "Enter")
    assert pager(page)["value"] == "3" and pager(page)["src"].endswith("/pages/3")
    page.fill("#page-input", "9")  # out of range: the last page
    page.press("#page-input", "Enter")
    assert pager(page)["value"] == "3"
    page.fill("#page-input", "abc")  # not a number: back to the current page
    page.press("#page-input", "Enter")
    assert pager(page)["value"] == "3"
    page.fill("#page-input", "1")
    page.press("#page-input", "Enter")
    assert pager(page)["value"] == "1" and pager(page)["prev"]


def test_row_click_and_zoom_to_value_update_the_counter(browser, live):
    _, docs = live
    doc = docs["multi"]
    page = open_doc(browser, live, "multi")
    page.keyboard.press("Escape")
    pages = page.evaluate("() => state.order.map(i => state.doc.measurements[i].page)")
    on_page = {n: pages.index(n) for n in (1, 2, 3)}
    rows = page.locator("#values tbody tr[data-pos]")
    rows.nth(on_page[2]).click()
    assert pager(page)["value"] == "2" and pager(page)["src"].endswith("/pages/2")
    go_to(page, 1)  # look at another page, then jump back to the selected value
    rows.nth(on_page[3]).click()
    go_to(page, 1)
    page.click("#zoom-value")
    page.wait_for_timeout(200)
    assert pager(page)["value"] == "3" and pager(page)["src"].endswith("/pages/3")
    assert zoom(page) == pytest.approx(2.5) and doc.pages == 3


def test_page_keys_work_when_the_preview_has_focus(browser, live):
    page = open_doc(browser, live, "multi")
    go_to(page, 1)
    page.focus("#page-scroll")
    page.keyboard.press("PageDown")
    assert pager(page)["value"] == "2"
    page.keyboard.press("PageUp")
    assert pager(page)["value"] == "1"


# ---------------------------------------------------------------------------- preview toolbar fits its panel


def page_with_preview(browser, live, which: str, preview: int, width: int = 1440, height: int = 900, scale: float = 1.0):
    """A window whose page preview was dragged to `preview` px (the app clamps it to its limits)."""
    import json

    url, docs = live
    context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=scale)
    context.add_init_script(f"localStorage.setItem('labsheet.layout.v1', {json.dumps(json.dumps({'page': preview}))})")
    page = context.new_page()
    page.goto(url)
    page.wait_for_selector("#doc-list li", state="attached")
    if page.is_visible("#list-toggle"):
        page.click("#list-toggle")
    page.click(f"#doc-list li:has(.file:text-is('{docs[which].source_file}'))")
    page.wait_for_function(f"() => document.querySelector('#doc-head .doc-title')?.textContent === '{docs[which].source_file}'")
    page.wait_for_timeout(300)
    return page


def toolbar_state(page) -> dict:
    return page.evaluate("""() => { const t = document.getElementById('page-tools');
        const items = [...t.querySelectorAll('button, #zoom-level, #page-input, #page-count')].filter(e => e.offsetParent !== null);
        const labels = [...t.querySelectorAll('.view-group .label')];
        const mids = items.map(e => { const r = e.getBoundingClientRect(); return (r.top + r.bottom) / 2; }).sort((a, b) => a - b);
        let lines = mids.length ? 1 : 0;
        for (let i = 1; i < mids.length; i++) if (mids[i] - mids[i - 1] > 6) lines += 1;
        const tr = t.getBoundingClientRect();
        return {overflow: t.scrollWidth - t.clientWidth,
                cut: items.filter(e => e.scrollWidth > e.clientWidth + 1 || e.getBoundingClientRect().right > tr.right + 0.5)
                          .map(e => e.id || e.textContent),
                ellipsis: items.some(e => getComputedStyle(e).textOverflow === 'ellipsis'),
                labels: labels.map(l => l.offsetParent !== null), lines,
                aria: [...t.querySelectorAll('.view-group button')].map(b => [b.getAttribute('aria-label'), b.title]),
                wrap: document.getElementById('page-wrap').clientWidth}; }""")


@pytest.mark.parametrize("scale, width, height", [(1.0, 1440, 900), (1.2, 1600, 900)])
@pytest.mark.parametrize("preview", ["min", "mid", "max"])
def test_preview_toolbar_never_overflows(browser, live, preview, scale, width, height):
    size = {"min": 1, "mid": 420, "max": 5000}[preview]  # the app clamps to the minimum / maximum
    page = page_with_preview(browser, live, "multi", size, width=width, height=height, scale=scale)
    st = toolbar_state(page)
    assert st["overflow"] <= 0 and st["cut"] == [] and not st["ellipsis"], st
    assert all(a and t for a, t in st["aria"])  # icons always have a tooltip and a label for screen readers
    if st["lines"] > 1:
        assert not any(st["labels"]), st  # wrapping only after the buttons became icons
    if preview == "max":
        assert all(st["labels"]) and st["lines"] == 1, st
    if preview == "min":
        assert st["wrap"] == pytest.approx(240, abs=1)
    page.context.close()


def test_toolbar_switches_to_icons_before_wrapping(browser, live):
    seen = []
    for preview in range(240, 900, 20):
        page = page_with_preview(browser, live, "multi", preview)
        st = toolbar_state(page)
        seen.append((st["wrap"], all(st["labels"]), st["lines"]))
        assert st["overflow"] <= 0 and st["cut"] == [], st
        if st["lines"] > 1:
            assert not any(st["labels"]), st
        page.context.close()
    assert any(labels for _, labels, _ in seen) and any(not labels for _, labels, _ in seen)


# ---------------------------------------------------------------------------- Enter toggles in place


def selection(page) -> dict:
    return page.evaluate("""() => { const r = document.querySelector('#values tbody tr.selected');
        return {pos: r && r.dataset.pos, status: r && r.querySelector('td.c-status').innerText.trim(),
                visible: r && !r.hidden, panel: document.getElementById('panel').scrollTop,
                doc: document.scrollingElement.scrollTop, active: document.activeElement.tagName}; }""")


def test_enter_toggles_confirmation_without_moving(browser, live):
    _, docs = live
    page = open_doc(browser, live, "mixed", height=600)  # short window: the table scrolls
    page.keyboard.press("Escape")
    for _ in range(6):
        page.keyboard.press("ArrowDown")
    page.wait_for_timeout(300)
    before = selection(page)
    assert before["status"] in ("OK", "Review", "Critical")
    page.keyboard.press("Enter")
    page.wait_for_timeout(400)
    after = selection(page)
    assert after["status"] == "Confirmed"
    assert (after["pos"], after["panel"], after["doc"], after["active"]) == (before["pos"], before["panel"], before["doc"], before["active"])
    page.keyboard.press("Enter")
    page.wait_for_timeout(400)
    again = selection(page)
    assert again["status"] == before["status"]
    assert (again["pos"], again["panel"], again["doc"]) == (before["pos"], before["panel"], before["doc"])
    assert "confirmed" not in api_statuses(page, docs["mixed"].id)


def test_enter_keeps_the_row_visible_under_a_status_filter(browser, live):
    page = open_doc(browser, live, "mixed")
    page.keyboard.press("Escape")
    press_toggle(page, "Review")
    page.locator("body").click(position={"x": 5, "y": 5})  # leave the toggle button
    before = selection(page)
    page.keyboard.press("Enter")
    page.wait_for_timeout(400)
    after = selection(page)
    assert after["status"] == "Confirmed" and after["visible"] and after["pos"] == before["pos"]
    page.keyboard.press("Enter")
    page.wait_for_timeout(400)
    assert selection(page)["status"] == "Review"


def test_enter_in_fields_and_on_buttons_confirms_nothing(browser, live):
    _, docs = live
    page = open_doc(browser, live, "multi")
    statuses = api_statuses(page, docs["multi"].id)
    page.fill("#page-input", "2")
    page.press("#page-input", "Enter")
    assert pager(page)["value"] == "2"
    page.click("#value-search")
    page.keyboard.press("Enter")
    page.focus("#status-filters .toggle >> nth=2")
    page.keyboard.press("Enter")  # presses the toggle, nothing else
    page.wait_for_timeout(300)
    assert api_statuses(page, docs["multi"].id) == statuses
    assert any(toggles(page).values())


# ---------------------------------------------------------------------------- reason for Critical values


def select_critical(page):
    page.keyboard.press("Escape")
    press_toggle(page, "Critical")
    page.locator("body").click(position={"x": 5, "y": 5})
    assert selection(page)["status"] == "Critical"


def critical_index(page) -> int:
    return page.evaluate("() => state.order[state.sel]")


def test_enter_on_critical_opens_the_reason_field(browser, live):
    _, docs = live
    doc = docs["mixed"]
    page = open_doc(browser, live, "mixed")
    select_critical(page)
    idx = critical_index(page)
    page.keyboard.press("Enter")
    assert page.is_visible("#critical-reason")
    assert page.evaluate("() => document.activeElement.id") == "critical-reason"
    assert api_statuses(page, doc.id)[idx] == "critical"  # nothing confirmed yet
    submit = page.locator(".reason-editor button.primary-small")
    assert submit.is_disabled()
    page.fill("#critical-reason", "  ok  ")
    assert submit.is_disabled()
    page.press("#critical-reason", "Enter")  # too short: Enter does nothing
    assert api_statuses(page, doc.id)[idx] == "critical"
    page.fill("#critical-reason", "Rechecked the <b>printed</b> value")
    assert submit.is_enabled()
    page.press("#critical-reason", "Enter")
    page.wait_for_timeout(400)
    assert api_statuses(page, doc.id)[idx] == "confirmed"
    note = page.locator("#values tr.reason .review-note")
    assert note.inner_text() == "Review note: Rechecked the <b>printed</b> value"  # shown as text, not HTML
    assert "&lt;b&gt;" in note.inner_html() and page.locator("#values tr.reason .review-note b").count() == 0
    assert page.evaluate("() => document.activeElement.classList.contains('selected')")
    page.keyboard.press("u")  # undo needs no reason
    page.wait_for_timeout(400)
    assert api_statuses(page, doc.id)[idx] == "critical"
    assert page.locator("#values tr.reason .review-note").count() == 0


def test_escape_cancels_the_reason_and_returns_to_the_row(browser, live):
    _, docs = live
    page = open_doc(browser, live, "mixed")
    select_critical(page)
    idx = critical_index(page)
    page.locator("#values tbody tr.selected button.confirm").click()  # the mouse path asks for a reason too
    assert page.evaluate("() => document.activeElement.id") == "critical-reason"
    page.keyboard.type("half written")
    page.keyboard.press("Escape")
    assert page.locator("#critical-reason").count() == 0  # the field is gone
    assert page.evaluate("() => document.activeElement.classList.contains('selected')")
    assert [k for k, v in toggles(page).items() if v][0].startswith("Critical (")  # Esc did not clear the filter
    assert api_statuses(page, docs["mixed"].id)[idx] == "critical"


def test_quick_reasons_fill_the_field(browser, live):
    _, docs = live
    page = open_doc(browser, live, "mixed")
    select_critical(page)
    idx = critical_index(page)
    page.keyboard.press("Enter")
    quick = page.locator(".reason-editor .quick")
    assert quick.all_inner_texts() == ["Checked against original document", "Value matches the printed lab result"]
    quick.nth(1).click()
    assert page.input_value("#critical-reason") == "Value matches the printed lab result"
    assert page.evaluate("() => document.activeElement.id") == "critical-reason"
    page.locator(".reason-editor button.primary-small").click()
    page.wait_for_timeout(400)
    assert api_statuses(page, docs["mixed"].id)[idx] == "confirmed"
    assert page.locator("#values tr.reason .review-note").inner_text() == "Review note: Value matches the printed lab result"
    page.keyboard.press("u")
    page.wait_for_timeout(300)
    assert api_statuses(page, docs["mixed"].id)[idx] == "critical"


def test_correcting_a_critical_value_asks_for_a_reason(browser, live):
    _, docs = live
    page = open_doc(browser, live, "mixed")
    select_critical(page)
    idx = critical_index(page)
    page.keyboard.press("e")
    page.fill("#values tr.selected td input >> nth=0", "1,2")
    page.press("#values tr.selected td input >> nth=0", "Enter")
    assert page.is_visible("#critical-reason")
    assert api_statuses(page, docs["mixed"].id)[idx] == "critical"
    page.fill("#critical-reason", "Checked against original document")
    page.press("#critical-reason", "Enter")
    page.wait_for_timeout(400)
    assert api_statuses(page, docs["mixed"].id)[idx] == "corrected"
    page.keyboard.press("u")  # revert to the extracted value
    page.wait_for_timeout(300)
    assert api_statuses(page, docs["mixed"].id)[idx] == "critical"


# ---------------------------------------------------------------------------- author links and footer credit

LINKEDIN = "https://www.linkedin.com/in/kacper-powolny-1618b4390/"


def test_header_has_no_dot_and_both_linkedin_links_are_safe(browser, live):
    page = open_doc(browser, live, "text")
    assert "·" not in page.inner_text("header")
    links = page.locator("a.linkedin")
    assert links.count() == 2  # header and footer
    for i in range(2):
        a = links.nth(i)
        assert a.get_attribute("href") == LINKEDIN
        assert a.get_attribute("rel") == "noopener noreferrer" and a.get_attribute("target") == "_blank"
        assert a.get_attribute("aria-label") == "LinkedIn" and a.get_attribute("title") == "LinkedIn"
        assert a.locator("svg").count() == 1 and a.locator("img").count() == 0
    assert page.locator("#credit a.author-name").get_attribute("href") == "https://github.com/FR4TLIZ"


def footer_overlaps(page) -> dict:
    """The footer sits below everything else (a row of the page layout) and nothing paints over it."""
    return page.evaluate("""() => {
        const footer = document.getElementById('credit');
        const f = footer.getBoundingClientRect(), main = document.querySelector('main').getBoundingClientRect();
        const covered = [];
        for (let i = 1; i < 10; i++) for (const y of [f.top + 2, (f.top + f.bottom) / 2, f.bottom - 2]) {
            const e = document.elementFromPoint(f.left + f.width * i / 10, y);
            if (e && !footer.contains(e)) covered.push(e.id || e.className || e.tagName);
        }
        return {visible: f.width > 0 && f.height > 0 && f.bottom <= innerHeight + 0.5 && f.top >= 0,
                below: f.top >= main.bottom - 0.5, text: footer.innerText.trim(), covered}; }""")


@pytest.mark.parametrize("width, height", [(1280, 800), (1440, 900), (1600, 900), (1050, 800)])
def test_footer_credit_is_visible_and_covers_nothing(browser, live, width, height):
    page = open_doc(browser, live, "mixed", width=width, height=height)
    if page.is_visible("#list-toggle"):  # drawer mode: the open document drawer must not be covered either
        page.click("#list-toggle")
        assert page.is_visible("#sidebar")
    st = footer_overlaps(page)
    assert st["visible"] and st["below"] and st["text"] == "by Kacper Powolny" and st["covered"] == [], st
    assert page.evaluate("() => getComputedStyle(document.getElementById('credit')).position") != "fixed"
    assert page.errors == []


# ---------------------------------------------------------------------------- Edit button

def test_edit_button_does_what_e_does(browser, live):
    _, docs = live
    doc = docs["text"]
    page = open_doc(browser, live, "text")
    page.keyboard.press("Escape")
    row = page.locator("#values tbody tr.auto_ok").nth(1)
    row.hover()
    edit = row.locator("td.c-actions button.edit")
    assert edit.get_attribute("title") == "Edit value (E)" and edit.get_attribute("aria-label") == "Edit value"
    assert edit.locator("svg").count() == 1 and edit.inner_text().strip() == ""  # an icon, built without HTML strings
    pos = int(row.get_attribute("data-pos"))
    idx = page.evaluate(f"() => state.order[{pos}]")
    edit.click()
    inputs = page.locator(f"#values tbody tr[data-pos='{pos}'] td input")
    assert inputs.count() == 2 and page.evaluate("() => state.editing")  # the same editor as E
    assert page.evaluate("() => document.activeElement.tagName") == "INPUT"
    inputs.nth(0).fill("12,5")
    inputs.nth(0).press("Enter")
    page.wait_for_timeout(400)
    assert api_statuses(page, doc.id)[idx] == "corrected"
    corrected = page.locator(f"#values tbody tr[data-pos='{pos}'] td.c-actions")
    assert corrected.locator("button.undo").count() == 1 and corrected.locator("button.edit").count() == 0
    page.locator(f"#values tbody tr[data-pos='{pos}'] td.c-actions button.undo").click()  # once decided: Undo
    page.wait_for_timeout(300)
    assert api_statuses(page, doc.id)[idx] == "auto_ok"
    # Edit and Confirm fit in the actions column on one line.
    for width in (960, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_timeout(200)
        page.locator("#values tbody tr.auto_ok").first.hover()
        boxes = page.evaluate("""() => [...document.querySelectorAll('#values tbody tr[data-pos]')].slice(0, 4).map((r) => {
            const td = r.querySelector('td.c-actions').getBoundingClientRect();
            const bs = [...r.querySelectorAll('td.c-actions button')].map((b) => b.getBoundingClientRect());
            return {ok: bs.every((b) => b.left >= td.left - 0.5 && b.right <= td.right + 0.5 && Math.abs(b.top - bs[0].top) < 2),
                    td: [td.left, td.right], buttons: bs.map((b) => [b.left, b.right, b.top]), cls: r.className};
        })""")
        assert all(b["ok"] for b in boxes), (width, boxes)
    assert page.errors == []


def test_edit_button_on_a_critical_value_still_needs_a_reason(browser, live):
    _, docs = live
    page = open_doc(browser, live, "mixed")
    select_critical(page)
    idx = critical_index(page)
    page.locator("#values tbody tr.selected td.c-actions button.edit").click()
    page.fill("#values tr.selected td input >> nth=0", "1,2")
    page.press("#values tr.selected td input >> nth=0", "Enter")
    assert page.is_visible("#critical-reason")
    assert page.inner_text(".reason-editor label") == "Reason for correcting this Critical value"
    assert page.locator(".reason-editor .primary-small").is_disabled()  # no reason, no correction
    assert api_statuses(page, docs["mixed"].id)[idx] == "critical"
    page.click(".reason-editor .quick:text-is('Checked against original document')")
    page.click(".reason-editor .primary-small")
    page.wait_for_timeout(400)
    assert api_statuses(page, docs["mixed"].id)[idx] == "corrected"
    page.keyboard.press("u")  # back to the extracted value for the other tests
    page.wait_for_timeout(300)
    assert api_statuses(page, docs["mixed"].id)[idx] == "critical"
    assert page.errors == []
