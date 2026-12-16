"""Guided tour end to end (Playwright): the whole tour at three window sizes, the lock on the page,
the keyboard, the card placement, the sandbox and the way back to the state before the tour.

Screenshots of every step go to ~/labsheet-shots/v10/tour/<width>/ (outside the repository).
"""

import hashlib
import random
import re
import socket
import threading
import time
from pathlib import Path

import pytest

from labsheet.config import load_config
from labsheet.pipeline import process_file
from labsheet.server import create_app
from tests.conftest import PASSES, ROOT, FakeExtractor
from tests.test_ui_browser import _browser_path

playwright_api = pytest.importorskip("playwright.sync_api")

SHOTS = Path.home() / "labsheet-shots" / "v10" / "tour"
TOUR_SEEN = "try { localStorage.setItem('labsheet_tour_done', '1'); } catch (e) {}"


class ModelCalls:
    """Extractor factory of the test server: any upload that reaches the model fails the test."""

    def __init__(self):
        self.calls = 0

    def __call__(self):
        self.calls += 1
        raise AssertionError("the tour must not call the extractor or the model API")


def snapshot(*roots: Path) -> dict[str, str]:
    files = {}
    for root in roots:
        paths = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())
        for p in paths:
            files[str(p.relative_to(root.parent))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return files


@pytest.fixture(scope="module")
def server(synthetic, tmp_path_factory):
    """A review server with two real (synthetic) documents and a real audit log."""
    import uvicorn

    out, truths = synthetic
    work = tmp_path_factory.mktemp("tour-work")
    cfg = load_config(ROOT / "config.yaml")
    cfg["paths"] = {**cfg["paths"], "work_dir": str(work / "work"), "audit_log": str(work / "audit.jsonl")}
    texts = [t for t in truths.values() if t.kind == "pdf_text" and not t.attack][:2]
    docs = [process_file(out / t.source_file, cfg, FakeExtractor(t), PASSES) for t in texts]
    from labsheet import audit

    audit.append(Path(cfg["paths"]["audit_log"]), "seed", docs[0].id, 0, "seed", None, None)
    model = ModelCalls()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(create_app(cfg, extractor_factory=model), host="127.0.0.1", port=port,
                                        log_level="error"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield {"url": f"http://127.0.0.1:{port}/", "work": Path(cfg["paths"]["work_dir"]),
           "audit": Path(cfg["paths"]["audit_log"]), "docs": docs, "model": model}
    srv.should_exit = True
    thread.join(timeout=5)
    assert model.calls == 0


@pytest.fixture(scope="module")
def chromium():
    with playwright_api.sync_playwright() as p:
        try:
            b = p.chromium.launch(executable_path=_browser_path(), headless=True)
        except Exception as exc:  # noqa: BLE001 - no usable browser on this machine
            pytest.skip(f"no Chromium available: {exc}")
        yield b
        b.close()


def new_page(chromium, server, width, height, seen=False, **kwargs):
    context = chromium.new_context(viewport={"width": width, "height": height}, **kwargs)
    if seen:
        context.add_init_script(TOUR_SEEN)
    page = context.new_page()
    page.errors = []
    page.on("pageerror", lambda e: page.errors.append(str(e)))
    # A blocked script, style or image (CSP) or a failed request shows up as a console error.
    page.on("console", lambda m: page.errors.append(m.text) if m.type == "error" else None)
    page.goto(server["url"])
    page.wait_for_selector("#doc-list li", state="attached")
    return context, page


# ---------------------------------------------------------------------------- reading the page

def card(page) -> dict | None:
    return page.evaluate("""() => {
        const c = document.getElementById('tour-card');
        if (!c || !c.querySelector('h3')) return null;
        const n = document.getElementById('tour-next');
        const r = c.getBoundingClientRect();
        return {step: c.querySelector('.tc-step').textContent, h: c.querySelector('h3').textContent,
                wait: c.querySelector('.tc-wait')?.textContent || null, next: n.textContent, disabled: n.disabled,
                rect: [r.left, r.top, r.right, r.bottom], finish: Boolean(document.getElementById('tour-end')),
                index: tour.step};
    }""")


def app_state(page) -> dict:
    """What a stray click or key could change: the sandbox (through the API) and the table."""
    return page.evaluate("""async () => {
        const h = state.tour ? {'X-Tour-Session': state.tour} : {};
        const docs = await (await fetch('/api/documents', {headers: h})).json();
        const full = await Promise.all(docs.map((d) => fetch('/api/documents/' + d.id, {headers: h}).then((r) => r.json())));
        return {
            api: full.map((d) => [d.id, d.measurements.map((m) => m.status + '|' + (m.review_note || ''))]),
            table: document.querySelector('#values tbody').innerText,
            sel: state.sel, doc: state.doc && state.doc.id, filters: [...state.filter.statuses].sort(),
            query: state.filter.query, fullscreen: isFullscreen(), compare: !document.getElementById('compare').hidden,
            zoom: state.zoom, page: state.page, editing: state.editing, reason: Boolean(state.reasonFor),
            step: tour.step, keys: !document.getElementById('keys').hidden,
        };
    }""")


def keep_out(page) -> list[list[float]]:
    """Rectangles a random click must avoid: the card and the controls the step allows."""
    return page.evaluate("""() => [document.getElementById('tour-card'), ...document.querySelectorAll('.tour-allow')]
        .map((e) => e.getBoundingClientRect()).filter((r) => r.width && r.height)
        .map((r) => [r.left - 6, r.top - 6, r.right + 6, r.bottom + 6])""")


def overlaps_highlight(page) -> list:
    return page.evaluate("""() => {
        const c = document.getElementById('tour-card').getBoundingClientRect();
        return [...document.querySelectorAll('.tour-ring')].map((e) => e.getBoundingClientRect())
            .filter((r) => !(c.right <= r.left || c.left >= r.right || c.bottom <= r.top || c.top >= r.bottom))
            .map((r) => [r.left, r.top, r.right, r.bottom]);
    }""")


def card_text_fits(page) -> list:
    """Text in the card is neither cut nor broken in the middle of a word."""
    return page.evaluate("""() => {
        const c = document.getElementById('tour-card');
        const bad = [];
        const r = c.getBoundingClientRect();
        if (r.left < 0 || r.top < 0 || r.right > innerWidth || r.bottom > innerHeight) bad.push('card outside the window');
        for (const e of c.querySelectorAll('*')) {
            if (e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).overflow !== 'visible') bad.push('cut: ' + e.textContent);
        }
        for (const e of c.querySelectorAll('h3, p, .tc-wait, .tc-step, button')) {
            const words = e.textContent.split(/\\s+/).filter(Boolean);
            for (const w of words) {
                const probe = document.createElement('span');
                probe.textContent = w;
                probe.style.cssText = 'position:absolute;visibility:hidden;white-space:nowrap;font:inherit';
                e.append(probe);
                const wide = probe.getBoundingClientRect().width;
                probe.remove();
                if (wide > e.clientWidth + 1) bad.push('word wider than its line: ' + w);
            }
        }
        return bad;
    }""")


# ---------------------------------------------------------------------------- the lock

def stray_clicks(page, rng: random.Random, n: int = 6) -> None:
    """Click random points and real controls outside the card and the allowed control."""
    w, h = page.viewport_size["width"], page.viewport_size["height"]
    avoid = keep_out(page)
    inside = lambda x, y: any(r[0] <= x <= r[2] and r[1] <= y <= r[3] for r in avoid)  # noqa: E731
    points = []
    targets = page.evaluate("""() => [...document.querySelectorAll(
        '#values td.c-actions button, #status-filters button, #doc-list li, #compare-open, #page-next, #page-prev, ' +
        '#zoom-in, #fullscreen, #bulk-confirm, #tour-btn, #upload-label, .reason-editor button, #list-toggle, #reset-layout')]
        .map((e) => e.getBoundingClientRect()).filter((r) => r.width && r.height && r.bottom > 0 && r.top < innerHeight)
        .map((r) => [r.left + r.width / 2, r.top + r.height / 2])""")
    rng.shuffle(targets)
    points += [p for p in targets if not inside(*p)][:n]
    while len(points) < 2 * n:
        x, y = rng.uniform(4, w - 4), rng.uniform(4, h - 4)
        if not inside(x, y):
            points.append((x, y))
    for x, y in points:
        page.mouse.click(x, y)
    page.mouse.dblclick(*points[0])
    page.mouse.click(*points[1], button="right")
    page.mouse.move(w / 2, h / 2)
    page.mouse.wheel(0, 400)
    page.wait_for_timeout(250)


def stray_keys(page) -> None:
    """Keys pressed with the focus on the page (not on the card)."""
    page.evaluate("() => document.activeElement && document.activeElement.blur()")
    for key in ["Enter", " ", "ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight", "PageDown", "PageUp",
                "e", "u", "f", "a", "z", "+", "/"]:
        page.keyboard.press(key)
    page.wait_for_timeout(250)


def check_lock(page, rng) -> None:
    before = app_state(page)
    stray_clicks(page, rng)
    stray_keys(page)
    after = app_state(page)
    assert after == before, f"a stray click or key changed the page: {before} != {after}"
    page.keyboard.press("Tab")  # Tab always lands on the card
    focus = page.evaluate("() => [document.activeElement.id, document.activeElement.closest('#tour-card') !== null]")
    nb = card(page)
    assert focus[1], focus
    assert focus[0] == ("tour-next" if not nb["disabled"] else ("tour-end" if nb["finish"] else "tour-skip"))
    page.keyboard.press("Tab")
    assert page.evaluate("() => document.activeElement.closest('#tour-card') !== null")
    page.evaluate("() => document.activeElement.blur()")
    assert app_state(page) == before


# ---------------------------------------------------------------------------- walking the tour

def wait_ready(page, timeout=20000):
    page.wait_for_function("() => { const n = document.getElementById('tour-next'); return n && !n.disabled; }",
                           timeout=timeout)
    page.wait_for_timeout(500)  # the card and the cursor finish moving


def click_allowed(page, selector=".tour-allow"):
    loc = page.locator(selector).first
    loc.wait_for(state="visible")
    loc.click()


def countdown_running(page):
    c = card(page)
    assert c["disabled"], c
    assert re.fullmatch(r"(Next|Try it yourself) in \d s|One moment…", c["next"]) or c["next"] in ("Next", "Try it yourself"), c


def act(page, h: str) -> None:
    """Do what the step asks, with the mouse."""
    if h == "Give a reason":
        click_allowed(page)  # the ready reason
        page.wait_for_function("() => document.querySelector('#tour-card .tc-wait').textContent.includes('Now click Confirm.')")
        assert card(page)["disabled"]
        click_allowed(page)  # Confirm
    elif h == "Your review":
        click_allowed(page, "tr.tour-allow td.c-param")  # only selecting a row is not enough
        page.wait_for_function("() => document.querySelector('#tour-card .tc-wait').textContent.includes('Confirm or correct a Review value.')")
        assert card(page)["disabled"]
        click_allowed(page, "tr.tour-allow td.c-actions .confirm")
    else:
        if h == "Lab reports":  # the report to open is not open yet, so opening it shows something
            assert page.inner_text("#doc-head .doc-title") != "Tour sample (scripted, no model)"
        click_allowed(page)
    if h in ("Lab reports", "Needs review", "Hidden instructions", "Before and after"):
        page.wait_for_timeout(150)
        countdown_running(page)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def walk(page, shots: Path, rng: random.Random, checks: bool = True) -> list[str]:
    """Go through the whole tour, main part and Try it yourself; returns the step counters seen."""
    shots.mkdir(parents=True, exist_ok=True)
    for old in shots.glob("*.png"):
        old.unlink()
    seen = []
    page.wait_for_selector("#tour-card h3", timeout=15000)
    while True:
        c = card(page)
        if c is None:
            break
        n = len(seen) + 1
        seen.append(c["step"])
        page.wait_for_timeout(1000)  # transitions end
        c = card(page)
        name = f"{n:02d}-{slug(c['h'])}"
        page.screenshot(path=str(shots / f"{name}.png"))
        assert overlaps_highlight(page) == [], (c["h"], overlaps_highlight(page))
        assert card_text_fits(page) == [], (c["h"], card_text_fits(page))
        waits_for_action = c["wait"] is not None and c["wait"].startswith("Your turn:")
        if waits_for_action:
            assert c["disabled"], f"Next must be disabled while waiting for the action ({c['h']})"
        if checks:
            check_lock(page, rng)
        if waits_for_action:
            act(page, c["h"])
            wait_ready(page)
            page.screenshot(path=str(shots / f"{name}-done.png"))
            assert overlaps_highlight(page) == [], (c["h"], overlaps_highlight(page))
            assert card_text_fits(page) == [], (c["h"], card_text_fits(page))
            if checks:
                check_lock(page, rng)
        else:
            wait_ready(page)
        c = card(page)
        if c["finish"]:
            assert c["next"] == "Try it yourself"
        page.click("#tour-next")
        page.wait_for_timeout(300)
    return seen


MAIN = [f"Step {i} of 9" for i in range(1, 10)]
EXTRA = [f"Try it yourself: step {i} of 6" for i in range(1, 7)]


@pytest.mark.parametrize("width, height", [(1440, 900), (1600, 900), (1050, 800)])
def test_whole_tour_with_the_page_locked(chromium, server, width, height):
    real = snapshot(server["work"], server["audit"])
    context, page = new_page(chromium, server, width, height)  # first visit: the tour starts by itself
    try:
        if width < 1100:
            assert page.evaluate("() => document.body.classList.contains('narrow')")
        seen = walk(page, SHOTS / str(width), random.Random(width))
        assert seen == MAIN + EXTRA
        page.wait_for_function("() => !document.body.classList.contains('touring')")
        page.wait_for_timeout(300)
        assert not (server["work"] / "tour").exists()
        assert snapshot(server["work"], server["audit"]) == real
        assert page.evaluate("() => localStorage.getItem('labsheet_tour_done')") == "1"
        assert page.errors == []
    finally:
        context.close()


# ---------------------------------------------------------------------------- leaving the tour

def set_up_real_ui(page, server) -> dict:
    """A reviewer's view before the tour: the second document, a filter, page and zoom, scrolled."""
    second = server["docs"][1]
    page.click(f"#doc-list li:has(.file:text-is('{second.source_file}'))")
    page.wait_for_function(f"() => document.querySelector('#doc-head .doc-title')?.textContent === '{second.source_file}'")
    page.click("#status-filters button:has-text('OK (')")
    page.fill("#value-search", "o")
    page.click("#zoom-in")
    page.click("#zoom-in")
    page.wait_for_timeout(300)
    page.evaluate("() => { const s = document.getElementById('page-scroll'); s.scrollLeft = 40; s.scrollTop = 120; }")
    page.wait_for_timeout(200)
    return ui_view(page)


def ui_view(page) -> dict:
    page.mouse.move(2, 2)  # no row under the mouse: hover shows the row's button, which changes innerText
    page.wait_for_timeout(100)
    return page.evaluate("""() => {
        const s = document.getElementById('page-scroll');
        return {doc: document.querySelector('#doc-head .doc-title').textContent, docId: state.doc.id,
                filters: [...document.querySelectorAll('#status-filters button')].map((b) => b.textContent + b.getAttribute('aria-pressed')),
                query: document.getElementById('value-search').value, zoom: document.getElementById('zoom-level').textContent,
                page: document.getElementById('page-input').value, sel: state.sel,
                scroll: [Math.round(s.scrollLeft), Math.round(s.scrollTop)],
                rows: document.querySelector('#values tbody').innerText,
                classes: [...document.querySelectorAll('#values tbody tr')].filter((r) => r.offsetParent !== null)
                    .map((r) => r.className + ':' + r.cells.length),
                list: [...document.querySelectorAll('#doc-list li')].map((li) => li.dataset.id),
                touring: document.body.classList.contains('touring'), tour: state.tour,
                image: document.getElementById('page-img').getAttribute('src')};
    }""")


def go_to_step(page, heading: str, rng) -> None:
    """Walk the tour (without the lock checks) until the card shows `heading`."""
    page.wait_for_selector("#tour-card h3", timeout=15000)
    for _ in range(20):
        c = card(page)
        if c["h"] == heading:
            page.wait_for_timeout(600)
            return
        if c["wait"] and c["wait"].startswith("Your turn:"):
            act(page, c["h"])
        wait_ready(page)
        page.click("#tour-next")
        page.wait_for_timeout(300)
    raise AssertionError(f"no step {heading}")


@pytest.mark.parametrize("how", ["escape-in-reason-field", "skip-link", "escape-after-changes"])
def test_leaving_the_tour_removes_the_sandbox_and_restores_the_view(chromium, server, how):
    real = snapshot(server["work"], server["audit"])
    context, page = new_page(chromium, server, 1440, 900, seen=True)
    try:
        before = set_up_real_ui(page, server)
        assert before["zoom"] == "150%" and before["scroll"][1] > 0
        page.click("#tour-btn")
        if how == "escape-in-reason-field":
            go_to_step(page, "Give a reason", random.Random(1))
            page.locator(".tour-allow").first.click()  # the ready reason: the focus is in the reason field now
            page.wait_for_timeout(200)
            assert page.evaluate("() => document.activeElement.id") == "critical-reason"
            page.keyboard.press("Escape")
        elif how == "skip-link":
            go_to_step(page, "Check and confirm", random.Random(2))
            page.click("#tour-skip")
        else:
            go_to_step(page, "Hidden instructions", random.Random(3))  # two values confirmed in the sandbox
            page.keyboard.press("Escape")
        page.wait_for_function("() => !document.body.classList.contains('touring') && state.tour === null")
        page.wait_for_timeout(800)
        after = ui_view(page)
        import difflib

        rows = "\n".join(difflib.unified_diff(before["rows"].splitlines(), after["rows"].splitlines(), lineterm=""))
        assert after == before, rows
        assert page.locator("#tour-card").count() == 0 and page.locator("#tour-cursor").count() == 0
        assert page.locator(".tour-allow, .tour-ring").count() == 0
        assert not (server["work"] / "tour").exists()
        assert snapshot(server["work"], server["audit"]) == real
        assert page.errors == []
    finally:
        context.close()


def test_escape_in_full_screen_ends_the_tour_and_brings_full_screen_back(chromium, server):
    context, page = new_page(chromium, server, 1440, 900, seen=True)
    try:
        page.click("#fullscreen")
        assert page.evaluate("() => isFullscreen()")
        page.evaluate("() => tour.start()")  # e.g. from a bookmark of the tour; the card opens over everything
        page.wait_for_selector("#tour-card h3")
        assert not page.evaluate("() => isFullscreen()")
        page.keyboard.press("Escape")
        page.wait_for_function("() => !document.body.classList.contains('touring') && state.tour === null")
        page.wait_for_timeout(500)
        assert page.evaluate("() => isFullscreen()")
        assert not (server["work"] / "tour").exists()
    finally:
        context.close()


# ---------------------------------------------------------------------------- start, width, motion

def test_no_tour_below_900_px(chromium, server):
    context, page = new_page(chromium, server, 880, 800)
    try:
        page.wait_for_timeout(1200)
        assert page.locator("#tour-card").count() == 0
        assert not page.evaluate("() => document.body.classList.contains('touring')")
        button = page.locator("#tour-btn")
        assert button.is_disabled() and button.get_attribute("title") == "The tour needs a wider window"
        assert not (server["work"] / "tour").exists()
    finally:
        context.close()


def test_tour_starts_once_and_again_from_how_it_works(chromium, server):
    context, page = new_page(chromium, server, 1440, 900)
    try:
        page.wait_for_selector("#tour-card h3")
        assert page.is_visible("#tour-btn") and page.inner_text("#tour-btn") == "How it works"
        header = page.locator("#tour-btn").bounding_box()
        author = page.locator("header .author").bounding_box()
        assert abs(header["x"] - (author["x"] + author["width"])) < 24  # next to the author
        page.click("#tour-skip")
        page.wait_for_function("() => state.tour === null")
        page.reload()
        page.wait_for_selector("#doc-list li", state="attached")
        page.wait_for_timeout(1200)
        assert page.locator("#tour-card").count() == 0  # the flag is set: no second automatic start
        page.click("#tour-btn")
        page.wait_for_selector("#tour-card h3")
        assert card(page)["step"] == "Step 1 of 9"
        page.keyboard.press("Escape")
        page.wait_for_function("() => state.tour === null")
    finally:
        context.close()


def test_how_it_works_fits_the_header_at_120_percent(chromium, server):
    context = chromium.new_context(viewport={"width": 1600, "height": 900}, device_scale_factor=1.2)
    context.add_init_script(TOUR_SEEN)
    page = context.new_page()
    try:
        page.goto(server["url"])
        page.wait_for_selector("#doc-list li", state="attached")
        heights = page.evaluate("""() => ['#tour-btn', 'header .author', 'header .brand', '#compare-open']
            .map((s) => document.querySelector(s).getBoundingClientRect()).map((r) => [r.top, r.bottom, r.right])""")
        header = page.locator("header").bounding_box()
        for top, bottom, right in heights:
            assert top >= header["y"] and bottom <= header["y"] + header["height"] and right <= 1600
        assert page.evaluate("() => document.querySelector('header').scrollWidth <= document.querySelector('header').clientWidth")
    finally:
        context.close()


def test_reduced_motion_means_no_transitions_and_no_pulse(chromium, server):
    context, page = new_page(chromium, server, 1440, 900, reduced_motion="reduce")
    try:
        page.wait_for_selector("#tour-card h3")
        page.wait_for_timeout(500)
        motion = page.evaluate("""() => {
            const cs = (s) => getComputedStyle(document.querySelector(s));
            return {card: cs('#tour-card').transitionDuration, cursor: cs('#tour-cursor').transitionDuration,
                    ring: document.querySelector('.tour-ring') ? cs('.tour-ring').transitionDuration : '0s',
                    pulse: cs('#tour-cursor .ring').animationName, tap: document.getElementById('tour-cursor').classList.contains('tap')};
        }""")
        assert motion["tap"]  # there is something to click (Start)
        assert set(motion["card"].split(", ")) == {"0s"} and set(motion["cursor"].split(", ")) == {"0s"}
        assert set(motion["ring"].split(", ")) == {"0s"} and motion["pulse"] == "none"
        page.keyboard.press("Escape")
        page.wait_for_function("() => state.tour === null")
    finally:
        context.close()


def test_the_tour_never_calls_the_model(chromium, server):
    context, page = new_page(chromium, server, 1440, 900, seen=True)
    try:
        page.click("#tour-btn")
        page.wait_for_selector("#tour-card h3")
        status = page.evaluate("""async () => (await fetch('/api/documents', {method: 'POST',
            headers: {'X-CSRF-Token': state.csrf, 'X-Tour-Session': state.tour, 'X-File-Name': 'a.pdf'},
            body: new Blob(['%PDF-1.4 test'])})).status""")
        assert status == 409
        page.keyboard.press("Escape")
        page.wait_for_function("() => state.tour === null")
        assert server["model"].calls == 0
    finally:
        context.close()


def test_tour_script_builds_the_page_without_html_strings(server):
    import urllib.request

    js = urllib.request.urlopen(server["url"] + "static/tour.js").read().decode()
    assert ".innerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js and "outerHTML" not in js


def test_closing_the_page_during_the_tour_removes_the_sandbox(chromium, server):
    """On pagehide the page sends POST /api/tour/end with keepalive and the X-CSRF-Token header."""
    real = snapshot(server["work"], server["audit"])
    context, page = new_page(chromium, server, 1440, 900, seen=True)
    try:
        page.click("#tour-btn")
        page.wait_for_selector("#tour-card h3")
        assert (server["work"] / "tour").is_dir()
        page.close(run_before_unload=True)
        for _ in range(100):
            if not (server["work"] / "tour").exists():
                break
            time.sleep(0.05)
        # The server removes the sandbox only for a request with the right X-CSRF-Token (tested in
        # test_tour_sandbox.py), so the request sent on pagehide carried it.
        assert not (server["work"] / "tour").exists()
        assert snapshot(server["work"], server["audit"]) == real
    finally:
        context.close()
