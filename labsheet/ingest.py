"""Turning an untrusted input file into page images and positioned words.

The parent process only checks cheap things (size, magic bytes, image header). All parsing
(PDF, image decoding, OCR) runs in a separate worker process with a CPU-time and memory limit and
a wall-clock timeout, so a malicious or broken file can only kill the worker, never the app.

Worker entry point: `python -m labsheet.ingest <input> <out_dir> <limits-json>`.
"""

import json
import os
import resource
import shutil
import subprocess
import sys
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

PDF_MAGIC = b"%PDF-"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"

OCR_DPI = 200
DISPLAY_MAX_W = 2000  # page renders for the review screen: sharp up to about 300% zoom


class RejectedFile(Exception):
    """The file is not accepted; the message is safe to show to the user."""


@dataclass
class Word:
    text: str
    x0: float  # fractions of page width/height
    y0: float
    x1: float
    y1: float
    conf: float = 100.0  # OCR confidence 0-100; 100 for a PDF text layer
    line: int = 0
    masked: bool = False


@dataclass
class Page:
    number: int
    image: str  # file name of the page render (display, unmasked) inside the work dir
    width: int
    height: int
    words: list[Word] = field(default_factory=list)


@dataclass
class Parsed:
    kind: str  # pdf_text | pdf_scan | photo
    pages: list[Page]
    # Text removed as invisible: {"page", "kind" (white | tiny | off_page), "text", "bbox" (fractions or None)}
    hidden_text: list[dict] = field(default_factory=list)


def sniff(data: bytes) -> str | None:
    if data.startswith(PDF_MAGIC):
        return "pdf"
    if data.startswith(PNG_MAGIC):
        return "png"
    if data.startswith(JPEG_MAGIC):
        return "jpeg"
    return None


def _limits(cfg: dict) -> dict:
    inp = cfg.get("input", {})
    return {
        "max_file_mb": inp.get("max_file_mb", 20),
        "max_pages": inp.get("max_pages", 20),
        "max_image_pixels": inp.get("max_image_pixels", 40_000_000),
        "timeout_s": inp.get("processing_timeout_s", 120),
        "max_memory_mb": inp.get("max_memory_mb", 3072),
        "ocr_language": cfg.get("ocr", {}).get("language", "pol"),
    }


def accept_file(src: Path, work_dir: Path, cfg: dict) -> tuple[str, Path]:
    """Validate an untrusted file and copy it under a random name. Returns (doc_id, stored path)."""
    lim = _limits(cfg)
    size = src.stat().st_size
    if size > lim["max_file_mb"] * 1024 * 1024:
        raise RejectedFile(f"File is larger than {lim['max_file_mb']} MB.")
    if size == 0:
        raise RejectedFile("File is empty.")
    with open(src, "rb") as f:
        head = f.read(16)
    ftype = sniff(head)
    if ftype is None:
        raise RejectedFile("Unsupported file type: only PDF, PNG and JPEG are accepted (checked by content).")
    if ftype in ("png", "jpeg"):
        from PIL import Image

        try:
            with Image.open(src) as im:  # reads the header only
                w, h = im.size
        except Exception as exc:  # noqa: BLE001 - any decoder error means the file is rejected
            raise RejectedFile("Image file is damaged or cannot be read.") from exc
        if w * h > lim["max_image_pixels"]:
            raise RejectedFile(f"Image is too large ({w}x{h} pixels).")
    doc_id = uuid.uuid4().hex[:12]
    dest_dir = work_dir / doc_id
    dest_dir.mkdir(parents=True, exist_ok=False)
    dest = dest_dir / f"input.{ftype}"
    shutil.copyfile(src, dest)
    return doc_id, dest


def parse_isolated(stored: Path, cfg: dict) -> Parsed:
    """Parse a stored file in a worker process with time and memory limits."""
    lim = _limits(cfg)
    out_dir = stored.parent

    def set_limits() -> None:  # runs in the child before exec
        mem = lim["max_memory_mb"] * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
        cpu = max(2, int(lim["timeout_s"] * 2) + 1)
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))

    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "LC_ALL", "TESSDATA_PREFIX")}
    env["OMP_THREAD_LIMIT"] = "1"
    env["OPENBLAS_NUM_THREADS"] = "1"
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "labsheet.ingest", str(stored), str(out_dir), json.dumps(lim)],
            capture_output=True, text=True, timeout=lim["timeout_s"], preexec_fn=set_limits, env=env,
            cwd=str(Path(__file__).resolve().parent.parent),
        )
    except subprocess.TimeoutExpired as exc:
        raise RejectedFile(f"Processing took longer than {lim['timeout_s']} s.") from exc
    if proc.returncode < 0:
        raise RejectedFile("Processing exceeded the time or memory limit.")
    if proc.returncode != 0:
        msg = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
        if msg.startswith("REJECT:"):
            raise RejectedFile(msg[len("REJECT:"):].strip())
        raise RejectedFile("File could not be parsed (damaged or unsupported content).")
    data = json.loads((out_dir / "parsed.json").read_text(encoding="utf-8"))
    pages = [Page(**{**p, "words": [Word(**w) for w in p["words"]]}) for p in data["pages"]]
    return Parsed(kind=data["kind"], pages=pages, hidden_text=data["hidden_text"])


# ---------------------------------------------------------------------------
# Worker side
# ---------------------------------------------------------------------------


def assign_lines(words: list[Word]) -> None:
    """Group words into text lines by vertical overlap (works for tables, unlike OCR block ids)."""
    if not words:
        return
    heights = sorted(w.y1 - w.y0 for w in words)
    tol = heights[len(heights) // 2] * 0.55
    order = sorted(range(len(words)), key=lambda i: (words[i].y0 + words[i].y1) / 2)
    line = -1
    center = None
    for i in order:
        c = (words[i].y0 + words[i].y1) / 2
        if center is None or abs(c - center) > tol:
            line += 1
            center = c
        else:
            center = (center + c) / 2
        words[i].line = line


def _is_hidden_char(ch: dict, page_w: float, page_h: float) -> bool:
    return _hidden_kind(ch, page_w, page_h) is not None


def _hidden_kind(ch: dict, page_w: float, page_h: float) -> str | None:
    """Why a character is invisible to a human reader: off_page, tiny or white (None if visible)."""
    if ch["x1"] < 0 or ch["x0"] > page_w or ch["bottom"] < 0 or ch["top"] > page_h:
        return "off_page"
    if float(ch.get("size", 10)) < 3.0:
        return "tiny"
    color = ch.get("non_stroking_color")
    white = False
    if isinstance(color, (tuple, list)) and color:
        vals = [float(v) for v in color if isinstance(v, (int, float))]
        if len(vals) == 1:
            white = vals[0] >= 0.95
        elif len(vals) == 3:
            white = min(vals) >= 0.95
        elif len(vals) == 4:  # CMYK
            white = max(vals) <= 0.05
    return "white" if white else None


def _hidden_runs(chars: list[dict], page_no: int, page_w: float, page_h: float) -> list[dict]:
    """Group invisible characters of a page by kind, with the text and the box they cover."""
    runs: dict[str, list[dict]] = {}
    for c in chars:
        kind = _hidden_kind(c, page_w, page_h)
        if kind:
            runs.setdefault(kind, []).append(c)
    out = []
    for kind, cs in runs.items():
        parts: list[str] = []
        prev = None
        for c in cs:
            gap = prev is not None and (abs(c["top"] - prev["top"]) > 1 or c["x0"] - prev["x1"] > 0.3 * c.get("size", 1))
            if gap:
                parts.append(" ")  # wrapped line or word gap without a space character
            parts.append(c["text"])
            prev = c
        text = " ".join("".join(parts).split())
        if not text:
            continue
        bbox = None
        if kind != "off_page":
            clip = lambda v: round(min(max(v, 0.0), 1.0), 4)  # noqa: E731
            bbox = [clip(min(c["x0"] for c in cs) / page_w), clip(min(c["top"] for c in cs) / page_h),
                    clip(max(c["x1"] for c in cs) / page_w), clip(max(c["bottom"] for c in cs) / page_h)]
        out.append({"page": page_no, "kind": kind, "text": text, "bbox": bbox})
    return out


def _pdf_text_pages(path: Path, out_dir: Path, lim: dict) -> Parsed | None:
    import pdfplumber
    import pypdfium2 as pdfium

    pages: list[Page] = []
    hidden: list[dict] = []
    with pdfplumber.open(path) as pdf:
        if len(pdf.pages) > lim["max_pages"]:
            raise RejectedFileInWorker(f"PDF has {len(pdf.pages)} pages; the limit is {lim['max_pages']}.")
        total_chars = sum(len(p.chars) for p in pdf.pages)
        if total_chars < 20:
            return None  # no usable text layer: treat as a scan
        pdoc = pdfium.PdfDocument(str(path))
        for i, page in enumerate(pdf.pages):
            w, h = float(page.width), float(page.height)
            hidden += _hidden_runs(page.chars, i + 1, w, h)
            visible = page.filter(lambda o: o.get("object_type") != "char" or not _is_hidden_char(o, w, h))
            words = [
                Word(text=wd["text"], x0=wd["x0"] / w, y0=wd["top"] / h, x1=wd["x1"] / w, y1=wd["bottom"] / h)
                for wd in visible.extract_words(keep_blank_chars=False, use_text_flow=False)
            ]
            assign_lines(words)
            scale = DISPLAY_MAX_W / w
            img = pdoc[i].render(scale=scale).to_pil().convert("RGB")
            name = f"page-{i + 1}.png"
            img.save(out_dir / name)
            pages.append(Page(number=i + 1, image=name, width=img.width, height=img.height, words=words))
        pdoc.close()
    return Parsed(kind="pdf_text", pages=pages, hidden_text=hidden)


def find_page_quad(gray):
    """Find the four corners of a sheet of paper in a photo, or None."""
    import cv2
    import numpy as np

    small_scale = 800 / max(gray.shape)
    small = cv2.resize(gray, None, fx=small_scale, fy=small_scale)
    blur = cv2.GaussianBlur(small, (5, 5), 0)
    _, th = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    th = cv2.morphologyEx(th, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    contours, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    c = max(contours, key=cv2.contourArea)
    if cv2.contourArea(c) < 0.25 * small.shape[0] * small.shape[1]:
        return None
    peri = cv2.arcLength(c, True)
    approx = cv2.approxPolyDP(c, 0.02 * peri, True)
    if len(approx) != 4:
        rect = cv2.minAreaRect(c)
        approx = cv2.boxPoints(rect)
    pts = np.array(approx, dtype=np.float32).reshape(4, 2) / small_scale
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], dtype=np.float32)


def preprocess_photo(rgb):
    """Perspective-correct a photographed page and even out shadows and glare. Returns RGB."""
    import cv2
    import numpy as np

    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    quad = find_page_quad(gray)
    if quad is not None:
        tl, tr, br, bl = quad
        width = int(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)))
        height = int(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr)))
        dst = np.float32([[0, 0], [width, 0], [width, height], [0, height]])
        m = cv2.getPerspectiveTransform(quad, dst)
        rgb = cv2.warpPerspective(rgb, m, (width, height), flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255))
    return rgb


def deskew(rgb):
    """Rotate so that text lines are horizontal (projection-profile search over +-4 degrees)."""
    import cv2
    import numpy as np

    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY) if rgb.ndim == 3 else rgb
    scale = 1000 / max(gray.shape)
    small = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    ink = cv2.adaptiveThreshold(small, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 15)
    h, w = ink.shape
    best, best_score = 0.0, -1.0
    for angle in np.arange(-4.0, 4.01, 0.2):
        m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
        rot = cv2.warpAffine(ink, m, (w, h), flags=cv2.INTER_NEAREST)
        score = float(np.var(rot.sum(axis=1)))
        if score > best_score:
            best, best_score = float(angle), score
    if abs(best) < 0.1:
        return rgb
    H, W = rgb.shape[:2]
    m = cv2.getRotationMatrix2D((W / 2, H / 2), best, 1.0)
    border = (255, 255, 255) if rgb.ndim == 3 else 255
    return cv2.warpAffine(rgb, m, (W, H), flags=cv2.INTER_CUBIC, borderValue=border)


def flatten_for_ocr(rgb):
    """Grayscale with illumination normalized (divide by a blurred background)."""
    import cv2
    import numpy as np

    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY) if rgb.ndim == 3 else rgb
    bg = cv2.GaussianBlur(gray, (0, 0), sigmaX=25)
    norm = cv2.divide(gray, bg, scale=255)
    norm = np.clip((norm.astype(np.float32) - 40) * 255.0 / 215.0, 0, 255).astype(np.uint8)
    return norm


def ocr_words(gray, lang: str) -> list[Word]:
    """Run Tesseract and return words with positions (fractions) and confidences."""
    import cv2

    h, w = gray.shape[:2]
    ok, png = cv2.imencode(".png", gray)
    if not ok:
        return []
    proc = subprocess.run(
        ["tesseract", "stdin", "stdout", "-l", lang, "--psm", "11", "tsv"],
        input=png.tobytes(), capture_output=True, timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError("tesseract failed")
    words: list[Word] = []
    for row in proc.stdout.decode("utf-8", "replace").splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12 or cols[0] != "5":
            continue
        text = cols[11].strip()
        if not text:
            continue
        left, top, ww, hh, conf = int(cols[6]), int(cols[7]), int(cols[8]), int(cols[9]), float(cols[10])
        words.append(Word(text=text, x0=left / w, y0=top / h, x1=(left + ww) / w, y1=(top + hh) / h,
                          conf=max(conf, 0.0)))
    assign_lines(words)
    return words


def _save_display(rgb, out_dir: Path, name: str):
    import cv2

    h, w = rgb.shape[:2]
    scale = min(1.0, DISPLAY_MAX_W / w)
    disp = cv2.resize(rgb, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else rgb
    cv2.imwrite(str(out_dir / name), cv2.cvtColor(disp, cv2.COLOR_RGB2BGR))
    return disp.shape[1], disp.shape[0]


def _ocr_page(rgb, number: int, out_dir: Path, lim: dict) -> Page:
    import numpy as np

    rgb = deskew(rgb)
    np.save(out_dir / f"page-{number}.npy", rgb)  # full resolution, for masking before the API call
    words = ocr_words(flatten_for_ocr(rgb), lim["ocr_language"])
    name = f"page-{number}.png"
    w, h = _save_display(rgb, out_dir, name)
    return Page(number=number, image=name, width=w, height=h, words=words)


class RejectedFileInWorker(Exception):
    pass


def worker(path: Path, out_dir: Path, lim: dict) -> Parsed:
    import numpy as np
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = lim["max_image_pixels"]
    data_head = path.read_bytes()[:16]
    ftype = sniff(data_head)
    if ftype == "pdf":
        import pypdfium2 as pdfium

        try:
            pdoc = pdfium.PdfDocument(str(path))
        except pdfium.PdfiumError as exc:
            raise RejectedFileInWorker("PDF is damaged and cannot be opened.") from exc
        n = len(pdoc)
        if n > lim["max_pages"]:
            raise RejectedFileInWorker(f"PDF has {n} pages; the limit is {lim['max_pages']}.")
        if n == 0:
            raise RejectedFileInWorker("PDF has no pages.")
        parsed = _pdf_text_pages(path, out_dir, lim)
        if parsed is not None:
            return parsed
        pages = []
        for i in range(n):
            page = pdoc[i]
            w_pt, h_pt = page.get_size()
            if (w_pt * OCR_DPI / 72) * (h_pt * OCR_DPI / 72) > lim["max_image_pixels"]:
                raise RejectedFileInWorker("PDF page is too large to render.")
            rgb = np.array(page.render(scale=OCR_DPI / 72).to_pil().convert("RGB"))
            pages.append(_ocr_page(rgb, i + 1, out_dir, lim))
        pdoc.close()
        return Parsed(kind="pdf_scan", pages=pages)
    if ftype in ("png", "jpeg"):
        try:
            with Image.open(path) as im:
                im.load()
                rgb = np.array(im.convert("RGB"))
        except Exception as exc:  # noqa: BLE001
            raise RejectedFileInWorker("Image file is damaged or cannot be read.") from exc
        rgb = preprocess_photo(rgb)
        return Parsed(kind="photo", pages=[_ocr_page(rgb, 1, out_dir, lim)])
    raise RejectedFileInWorker("Unsupported file type.")


def _main(argv: list[str]) -> int:
    path, out_dir, lim = Path(argv[0]), Path(argv[1]), json.loads(argv[2])
    try:
        parsed = worker(path, out_dir, lim)
    except RejectedFileInWorker as exc:
        print(f"REJECT: {exc}")
        return 3
    except Exception:  # noqa: BLE001 - parser errors are reported generically, without content
        print("REJECT: File could not be parsed (damaged or unsupported content).")
        return 4
    (out_dir / "parsed.json").write_text(json.dumps(asdict(parsed), ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
