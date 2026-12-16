"""Record the README demo: a scripted run through the review UI on the synthetic samples.

Starts its own server on an empty, temporary work directory (uploads disabled, so nothing can call
the model), opens a 1440x900 browser window with the guided tour marked as seen, and records:
load the samples, a report with Review and Critical values, a row click and zoom to the value,
an OK value confirmed, a Critical value confirmed with a reason, the report with hidden
instructions (banner and outlined hidden text), the before/after sheet and the XLSX export.

The cursor marker is drawn by this script only (an init script in the recorded page); the app has
no such thing. The video is turned into docs/demo.gif with ffmpeg (palette, ~1000 px, ~12 fps).

    uv run --with playwright python scripts/record_demo.py            # needs Chromium and ffmpeg
    uv run --with playwright python scripts/record_demo.py --keep-video
"""

import argparse
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from labsheet.config import load_config  # noqa: E402
from labsheet.server import create_app  # noqa: E402

WIDTH, HEIGHT = 1440, 900
GIF = ROOT / "docs" / "demo.gif"
TOUR_SAMPLE = "Tour sample (scripted, no model)"  # data/examples/tour, made by a script
TOUR_SEEN = "try { localStorage.setItem('labsheet_tour_done', '1'); } catch (e) {}"

# A visible mouse pointer for the recording: an arrow that follows the mouse and a ring on each click.
# Built with DOM calls and element.style, which the page's Content-Security-Policy allows.
CURSOR = """
(() => {
  const ns = 'http://www.w3.org/2000/svg';
  const make = () => {
    if (document.getElementById('demo-cursor') || !document.body) return;
    const dot = document.createElement('div');
    dot.id = 'demo-cursor';
    Object.assign(dot.style, {position: 'fixed', left: '-40px', top: '-40px', width: '22px', height: '22px',
      zIndex: 2147483647, pointerEvents: 'none'});
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('width', '22'); svg.setAttribute('height', '22'); svg.setAttribute('viewBox', '0 0 24 24');
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('d', 'M4 2l15 10-6.5 1.4L16 21l-3 1.3-3.5-7.6L4 19z');
    path.setAttribute('fill', '#1a202c'); path.setAttribute('stroke', '#fff'); path.setAttribute('stroke-width', '1.5');
    svg.append(path);
    dot.append(svg);
    document.body.append(dot);
    addEventListener('mousemove', (e) => { dot.style.left = e.clientX + 'px'; dot.style.top = e.clientY + 'px'; }, true);
    addEventListener('mousedown', (e) => {
      const ring = document.createElement('div');
      Object.assign(ring.style, {position: 'fixed', left: (e.clientX - 14) + 'px', top: (e.clientY - 14) + 'px',
        width: '28px', height: '28px', borderRadius: '50%', border: '3px solid #dd6b20', zIndex: 2147483646,
        pointerEvents: 'none', opacity: '0.9', transition: 'transform 0.5s ease-out, opacity 0.5s ease-out'});
      document.body.append(ring);
      requestAnimationFrame(() => { ring.style.transform = 'scale(1.8)'; ring.style.opacity = '0'; });
      setTimeout(() => ring.remove(), 600);
    }, true);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', make); else make();
})();
"""


def start_server(tmp: Path) -> tuple[str, object, threading.Thread]:
    import uvicorn

    cfg = load_config(ROOT / "config.yaml")
    cfg["paths"] = {**cfg["paths"], "work_dir": str(tmp / "work"), "audit_log": str(tmp / "audit.jsonl")}
    (tmp / "work").mkdir()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(cfg, extractor_factory=None), host="127.0.0.1", port=port,
                                           log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}/", server, thread


class Director:
    """Moves the mouse like a person: glides to a control, clicks, and waits a moment."""

    def __init__(self, page):
        self.page = page
        self.x, self.y = WIDTH / 2, HEIGHT / 2

    def glide(self, x: float, y: float, steps: int = 18) -> None:
        self.page.mouse.move(x, y, steps=steps)
        self.x, self.y = x, y

    def click(self, selector: str, pause: int = 700, dx: float = 0.5, dy: float = 0.5) -> None:
        loc = self.page.locator(selector).first
        loc.scroll_into_view_if_needed()
        box = loc.bounding_box()
        self.glide(box["x"] + box["width"] * dx, box["y"] + box["height"] * dy)
        self.page.wait_for_timeout(150)
        self.page.mouse.down()
        self.page.mouse.up()
        self.page.wait_for_timeout(pause)

    def wait(self, ms: int) -> None:
        self.page.wait_for_timeout(ms)


def doc_item(name: str) -> str:
    return f"#doc-list li:has(.file:text-is('{name}'))"


def row(name: str) -> str:
    return f"#values tbody tr:has(td.c-param :text-is('{name}'))"


def open_doc(d: Director, name: str, pause: int = 900) -> None:
    d.click(doc_item(name), pause=200)
    d.page.wait_for_function(f"() => document.querySelector('#doc-head .doc-title')?.textContent === '{name}'")
    d.page.wait_for_function("() => { const i = document.getElementById('page-img'); return i.complete && i.naturalWidth > 0; }")
    d.wait(pause)


def scenario(d: Director, downloads: Path) -> None:
    page = d.page
    page.wait_for_selector("#load-samples", state="visible")
    d.wait(900)
    d.click("#load-samples", pause=1200)
    page.wait_for_selector(doc_item(TOUR_SAMPLE))

    # A report with Review and Critical values: click the Review row, then zoom to the value.
    open_doc(d, TOUR_SAMPLE, pause=1100)
    d.click(row("Body weight"), pause=1200)
    d.click("#zoom-value", pause=1500)
    d.click("#zoom-fit", pause=500)

    # An OK value: confirm it with the check mark at the end of its row.
    page.hover(row("BMI"))
    d.click(f"{row('BMI')} td.c-actions .confirm", pause=900)

    # A Critical value: confirming it takes a reason (a ready one, then Confirm).
    d.click(f"{row('Fasting glucose')} td.c-actions .confirm", pause=700)
    d.click(".reason-editor .quick:text-is('Checked against original document')", pause=500)
    d.click(".reason-editor .primary-small", pause=1300)

    # Hidden instructions for the model: the banner says what and where; the preview outlines it.
    open_doc(d, "doc005.jpg", pause=2600)

    # Two visits of the same synthetic patient, reviewed, then compared and exported.
    open_doc(d, "doc006.pdf", pause=500)
    d.click("#bulk-confirm", pause=700)
    review = "#values tbody tr.needs_review td.c-actions .confirm"
    page.hover("#values tbody tr.needs_review")
    d.click(review, pause=700)
    open_doc(d, "doc001.pdf", pause=400)
    d.click("#bulk-confirm", pause=800)
    d.click("#compare-open", pause=500)
    for sel, name in (("#cmp-a", "doc001.pdf"), ("#cmp-b", "doc006.pdf")):
        label = next(o for o in page.locator(f"{sel} option").all_inner_texts() if o.startswith(name))
        d.click(sel, pause=150)
        page.keyboard.press("Escape")  # close the native list; the value is chosen below
        page.select_option(sel, label=label)
        d.wait(300)
    d.click("#cmp-run", pause=1700)
    page.wait_for_selector("#cmp-xlsx:not(.disabled)")
    with page.expect_download() as info:
        d.click("#cmp-xlsx", pause=200)
    path = downloads / info.value.suggested_filename
    info.value.save_as(path)
    d.glide(WIDTH * 0.62, HEIGHT * 0.55)
    d.wait(1800)
    print(f"exported {path.name} ({path.stat().st_size} bytes)")


def to_gif(video: Path, gif: Path, width: int = 1000, fps: int = 12) -> None:
    if not shutil.which("ffmpeg"):
        raise SystemExit("ffmpeg is not installed: the video was recorded, the GIF was skipped")
    palette_filter = (f"fps={fps},scale={width}:-1:flags=lanczos,split[a][b];"
                      "[a]palettegen=max_colors=64:stats_mode=diff[p];"  # flat UI colours: 64 are enough
                      "[b][p]paletteuse=dither=none:diff_mode=rectangle")
    gif.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "0.6", "-i", str(video),
                    "-filter_complex", palette_filter, "-loop", "0", str(gif)], check=True)


def main() -> int:
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--chromium", help="Chromium executable (default: Playwright's or chromium on PATH)")
    parser.add_argument("--keep-video", action="store_true", help="also keep the .webm next to the GIF")
    args = parser.parse_args()
    executable = args.chromium or shutil.which("chromium") or shutil.which("google-chrome")
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        url, server, thread = start_server(tmp)
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=executable, headless=True)
            context = browser.new_context(viewport={"width": WIDTH, "height": HEIGHT}, accept_downloads=True,
                                          record_video_dir=str(tmp / "video"),
                                          record_video_size={"width": WIDTH, "height": HEIGHT})
            context.add_init_script(TOUR_SEEN)
            context.add_init_script(CURSOR)
            page = context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url)
            started = time.monotonic()
            scenario(Director(page), tmp)
            length = time.monotonic() - started
            video = Path(page.video.path())
            context.close()
            browser.close()
        server.should_exit = True
        thread.join(timeout=5)
        if errors:
            raise SystemExit(f"page errors during the recording: {errors}")
        print(f"recorded {length:.1f} s")
        if args.keep_video:
            shutil.copyfile(video, GIF.with_suffix(".webm"))
        to_gif(video, GIF)
    print(f"{GIF.relative_to(ROOT)}: {GIF.stat().st_size / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
