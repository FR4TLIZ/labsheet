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
    docs = {name: process_file(out / t.source_file, cfg, FakeExtractor(t), PASSES)
            for name, t in (("text", text), ("photo", photo))}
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


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        try:
            b = p.chromium.launch(executable_path=_browser_path(), headless=True)
        except Exception as exc:  # noqa: BLE001 - no usable browser on this machine
            pytest.skip(f"no Chromium available: {exc}")
        yield b
        b.close()


def open_doc(browser, live, which: str, width: int = 1440, height: int = 900):
    url, docs = live
    page = browser.new_page(viewport={"width": width, "height": height})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(url)
    page.wait_for_selector("#doc-list li")
    name = docs[which].source_file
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


@pytest.mark.parametrize("width", [1280, 1440])
def test_preview_toolbar_is_one_line(browser, live, width):
    page = open_doc(browser, live, "text", width=width)
    items = page.evaluate("""() => [...document.querySelectorAll('#page-tools button, #zoom-level')]
        .filter(e => e.offsetParent !== null).map(e => { const r = e.getBoundingClientRect();
        return {text: e.textContent, mid: (r.top + r.bottom) / 2, h: r.height}; })""")
    labels = [i["text"] for i in items]
    assert labels[-5:] == ["−", "100%", "+", "Fit", "Zoom to value"]
    assert max(i["mid"] for i in items) - min(i["mid"] for i in items) < 2
    assert max(i["h"] for i in items) < 26  # nothing wraps to a second line
