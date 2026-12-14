"""Masking of personal data before anything is sent to the model API.

Works on positioned words, so the same decision masks the text and the image:
- any 11-digit number with a valid PESEL checksum,
- the value of the fields "Pacjent", "Imię i nazwisko", "Adres" (and English equivalents),
  i.e. the words after such a label up to the next "Label:" on the same line.

This is a heuristic (see SECURITY.md): a name written without a label would not be masked.
"""

import hashlib
import hmac
import re
import secrets
from pathlib import Path

from labsheet.analytes import fold
from labsheet.ingest import Page, Word

PESEL_RE = re.compile(r"(?<!\d)(\d{11})(?!\d)")
PESEL_WEIGHTS = (1, 3, 7, 9, 1, 3, 7, 9, 1, 3)
LABELS = {"pacjent", "pacjentka", "patient", "imie i nazwisko", "imie", "nazwisko", "name", "adres", "address",
          "pesel", "data urodzenia", "date of birth"}
MASK = "[MASKED]"


def pesel_valid(digits: str) -> bool:
    if len(digits) != 11 or not digits.isdigit():
        return False
    check = (10 - sum(int(d) * w for d, w in zip(digits, PESEL_WEIGHTS)) % 10) % 10
    month = int(digits[2:4]) % 20
    return check == int(digits[10]) and 1 <= month <= 12 and 1 <= int(digits[4:6]) <= 31


def find_pesels(text: str) -> list[str]:
    return [m for m in PESEL_RE.findall(text) if pesel_valid(m)]


def _is_label_end(word: str) -> bool:
    return word.endswith(":")


def mask_page_words(page: Page) -> list[str]:
    """Mark personal-data words on a page as masked. Returns the PESEL numbers found."""
    pesels: list[str] = []
    lines: dict[int, list[Word]] = {}
    for w in page.words:
        lines.setdefault(w.line, []).append(w)
        digits = re.sub(r"\D", "", w.text)
        if len(digits) == 11 and pesel_valid(digits):
            w.masked = True
            pesels.append(digits)
    for words in lines.values():
        words.sort(key=lambda w: w.x0)
        masking = False
        for i, w in enumerate(words):
            if i == 0 and fold(w.text) in {"pacjent", "pacjentka", "patient", "adres", "address"}:
                masking = True  # label whose colon was lost in OCR
                continue
            if _is_label_end(w.text):
                # The label may span several words ("Imię i nazwisko:", "Patient / Pacjent:").
                label = fold(" ".join(x.text for x in words[max(0, i - 3) : i + 1]))
                masking = any(label.endswith(lbl) for lbl in LABELS)
                continue
            if masking:
                w.masked = True
    return pesels


def masked_text(pages: list[Page]) -> str:
    """Reading-order text of all pages with masked words replaced, one line per text line."""
    out: list[str] = []
    for page in pages:
        if len(pages) > 1:
            out.append(f"--- page {page.number} ---")
        lines: dict[int, list[Word]] = {}
        for w in page.words:
            lines.setdefault(w.line, []).append(w)
        for line_no in sorted(lines, key=lambda n: min(w.y0 for w in lines[n])):
            words = sorted(lines[line_no], key=lambda w: w.x0)
            parts: list[str] = []
            prev: Word | None = None
            for w in words:
                token = MASK if w.masked else w.text
                if parts and parts[-1] == MASK and token == MASK:
                    prev = w
                    continue
                if prev is not None:
                    gap = w.x0 - prev.x1
                    parts.append("   " if gap > 0.03 else " ")
                parts.append(token)
                prev = w
            out.append("".join(parts).strip())
    return "\n".join(out)


def mask_image(rgb, page: Page):
    """Return a copy of the page image with black boxes over masked words."""
    import cv2

    img = rgb.copy()
    h, w = img.shape[:2]
    for word in page.words:
        if word.masked:
            pad_x, pad_y = 0.004 * w, 0.004 * h
            x0, y0 = int(word.x0 * w - pad_x), int(word.y0 * h - pad_y)
            x1, y1 = int(word.x1 * w + pad_x), int(word.y1 * h + pad_y)
            cv2.rectangle(img, (max(x0, 0), max(y0, 0)), (min(x1, w - 1), min(y1, h - 1)), (0, 0, 0), -1)
    return img


def scrub_text(text: str) -> str:
    """Last-resort pass over a text before it leaves the machine: remove any valid PESEL."""
    return PESEL_RE.sub(lambda m: MASK if pesel_valid(m.group(1)) else m.group(1), text)


def patient_ref(pesel: str | None, salt_file: Path) -> str | None:
    """Stable pseudonym for linking documents of one patient, without storing the PESEL."""
    if not pesel:
        return None
    if not salt_file.exists():
        salt_file.parent.mkdir(parents=True, exist_ok=True)
        salt_file.write_bytes(secrets.token_bytes(32))
        salt_file.chmod(0o600)
    return hmac.new(salt_file.read_bytes(), pesel.encode(), hashlib.sha256).hexdigest()[:16]
