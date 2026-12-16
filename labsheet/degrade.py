"""Image degradation for synthetic scans and phone photos (OpenCV)."""

import cv2
import numpy as np


def _rng(seed: int) -> np.random.Generator:
    return np.random.default_rng(seed)


def scan(page: np.ndarray, seed: int) -> np.ndarray:
    """Make a clean page render look like a flatbed scan: grayscale, slight skew, noise."""
    rng = _rng(seed)
    gray = cv2.cvtColor(page, cv2.COLOR_RGB2GRAY) if page.ndim == 3 else page
    h, w = gray.shape
    angle = rng.uniform(-1.5, 1.5)
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    out = cv2.warpAffine(gray, m, (w, h), borderValue=255)
    out = cv2.GaussianBlur(out, (3, 3), 0.6)
    noise = rng.normal(0, 6, out.shape)
    out = np.clip(out.astype(np.float32) * rng.uniform(0.9, 1.0) + noise + 8, 0, 255).astype(np.uint8)
    return out


def photo(page: np.ndarray, seed: int) -> np.ndarray:
    """Make a page render look like a phone photo of a printout lying on a table.

    Perspective, rotation up to 8 degrees, shadow, glare, blur and sensor noise.
    """
    rng = _rng(seed)
    h, w = page.shape[:2]
    pad_x, pad_y = int(w * 0.12), int(h * 0.08)
    cw, ch = w + 2 * pad_x, h + 2 * pad_y

    # Table background: a smooth brownish/greyish gradient with texture.
    base = np.array(rng.choice([[120, 95, 70], [90, 90, 95], [150, 130, 110]]), dtype=np.float32)
    yy, xx = np.mgrid[0:ch, 0:cw].astype(np.float32)
    grad = 0.85 + 0.3 * (xx / cw)
    bg = base[None, None, :] * grad[..., None]
    bg += rng.normal(0, 10, (ch, cw, 1))
    canvas = np.clip(bg, 0, 255).astype(np.uint8)

    # Perspective: move page corners randomly, then rotate the whole quad.
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    jitter = lambda s: rng.uniform(-s, s)  # noqa: E731
    dst = np.float32(
        [
            [pad_x + jitter(w * 0.04), pad_y + jitter(h * 0.03)],
            [pad_x + w + jitter(w * 0.04), pad_y + jitter(h * 0.03)],
            [pad_x + w + jitter(w * 0.05), pad_y + h + jitter(h * 0.03)],
            [pad_x + jitter(w * 0.05), pad_y + h + jitter(h * 0.03)],
        ]
    )
    angle = np.deg2rad(rng.uniform(-8, 8))
    c = np.float32([cw / 2, ch / 2])
    rot = np.float32([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]])
    dst = (dst - c) @ rot.T + c
    scale = min(1.0, 0.98 * min(cw / (dst[:, 0].max() - dst[:, 0].min()), ch / (dst[:, 1].max() - dst[:, 1].min())))
    dst = (dst - c) * scale + c
    mat = cv2.getPerspectiveTransform(src, dst.astype(np.float32))
    warped = cv2.warpPerspective(page, mat, (cw, ch), borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    mask = cv2.warpPerspective(np.full((h, w), 255, np.uint8), mat, (cw, ch))
    out = np.where(mask[..., None] > 0, warped, canvas).astype(np.float32)

    # Shadow: darken one side.
    direction = rng.uniform(0, 2 * np.pi)
    proj = (xx - cw / 2) * np.cos(direction) + (yy - ch / 2) * np.sin(direction)
    proj = (proj - proj.min()) / (proj.max() - proj.min())
    shadow = 1.0 - rng.uniform(0.2, 0.4) * np.clip(proj - 0.4, 0, 1) / 0.6
    out *= shadow[..., None]

    # Glare: a soft bright spot.
    gx, gy = rng.uniform(0.2, 0.8) * cw, rng.uniform(0.2, 0.8) * ch
    sigma = rng.uniform(0.08, 0.15) * cw
    glare = np.exp(-((xx - gx) ** 2 + (yy - gy) ** 2) / (2 * sigma**2))
    out += rng.uniform(40, 80) * glare[..., None]

    # Warm tint, blur, noise.
    out *= np.float32([1.0, 0.98, 0.93])
    out = cv2.GaussianBlur(np.clip(out, 0, 255).astype(np.uint8), (0, 0), rng.uniform(0.6, 1.1)).astype(np.float32)
    out += rng.normal(0, rng.uniform(3, 6), out.shape)
    return np.clip(out, 0, 255).astype(np.uint8)
