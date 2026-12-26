"""Turns a source picture into the character grid (crop to fill, or pad with empty bars)."""
import cv2
import numpy as np

from .common import FORMATS, Grid, apply_filter


def output_aspect(width: int, height: int, fmt: str) -> float:
    ratio = FORMATS[fmt]
    return ratio[0] / ratio[1] if ratio else width / height


def crop_to_aspect(frame, target):
    h, w = frame.shape[:2]
    if w / h > target:
        nw = max(1, round(h * target))
        x = (w - nw) // 2
        return frame[:, x:x + nw]
    nh = max(1, round(w / target))
    y = (h - nh) // 2
    return frame[y:y + nh]


def fit_grid(frame, grid: Grid, aspect: float):
    """Return (small BGR grid, inside mask or None)."""
    opts, cols, rows = grid.opts, grid.cols, grid.rows
    if opts.fit == "crop" or opts.format == "original":
        small = cv2.resize(crop_to_aspect(frame, aspect), (cols, rows), interpolation=cv2.INTER_AREA)
        return apply_filter(small, opts.filter), None
    src = frame.shape[1] / frame.shape[0]
    fw, fh = cols, round(cols / src * grid.cw / grid.ch)
    if fh > rows:
        fh, fw = rows, round(rows * src * grid.ch / grid.cw)
    fw, fh = max(1, min(fw, cols)), max(1, min(fh, rows))
    small = np.zeros((rows, cols, 3), np.uint8)
    y0, x0 = (rows - fh) // 2, (cols - fw) // 2
    region = cv2.resize(frame, (fw, fh), interpolation=cv2.INTER_AREA)
    small[y0:y0 + fh, x0:x0 + fw] = apply_filter(region, opts.filter)
    inside = np.zeros((rows, cols), bool)
    inside[y0:y0 + fh, x0:x0 + fw] = True
    return small, inside
