"""Words -> ASCII art image or animated video."""
import math
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .common import FONT_PATH, ConversionError, Grid, apply_filter, render, write_still, write_thumbnail
from .encoder import Encoder
from .fitting import output_aspect

ANIMATIONS = ("typewriter", "rain", "wave", "zoom", "pulse")
FPS = 24
_NOTDEF = None


def check_glyphs(text: str) -> None:
    """The bundled font covers Latin, Greek, Cyrillic and more, but not every script."""
    f = ImageFont.truetype(FONT_PATH, 32)

    def shape(c):
        mask = f.getmask(c)
        return mask.size, bytes(mask)

    missing = shape("\U0010FFFD")
    bad = sorted({c for c in text if not c.isspace() and shape(c) == missing})
    if bad:
        raise ConversionError(f"The font cannot draw: {' '.join(bad[:8])}")


def wrap(text: str, per_line: int) -> list[str]:
    lines = []
    for raw in text.split("\n"):
        line = ""
        for word in raw.split():
            if line and len(line) + 1 + len(word) > per_line:
                lines.append(line)
                line = word
            else:
                line = f"{line} {word}".strip()
        lines.append(line)
    return [l for l in lines if l] or [" "]


def text_mask(text: str, grid: Grid) -> np.ndarray:
    """(rows, cols) float 0..1: the words drawn as large as they fit."""
    width, height = grid.cols * grid.cw, grid.rows * grid.ch
    base = ImageFont.truetype(FONT_PATH, 100)
    best = None
    for per_line in range(3, max(len(text), 3) + 1):        # choose the wrap that fills most
        lines = wrap(text, per_line)
        w = max(base.getlength(l) for l in lines) or 1
        h = len(lines) * 110
        scale = min(width * 0.92 / w, height * 0.88 / h)
        if best is None or scale > best[0]:
            best = (scale, lines)
    scale, lines = best
    size = max(8, int(100 * scale))
    f = ImageFont.truetype(FONT_PATH, size)
    img = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(img)
    step = size * 1.1
    y = (height - step * len(lines)) / 2
    for line in lines:
        x = (width - f.getlength(line)) / 2
        draw.text((x, y), line, fill=255, font=f, stroke_width=max(1, size // 40), stroke_fill=255)
        y += step
    small = cv2.resize(np.asarray(img), (grid.cols, grid.rows), interpolation=cv2.INTER_AREA)
    return small.astype(np.float32) / 255


def colour_field(grid: Grid, shift: float) -> np.ndarray:
    """A gradient that gives 'vivid' (rainbow) and 'natural' (sunset) their colours."""
    x = np.linspace(0, 1, grid.cols)[None, :].repeat(grid.rows, 0)
    y = np.linspace(0, 1, grid.rows)[:, None].repeat(grid.cols, 1)
    if grid.opts.palette == "natural":
        hue, sat = 4 + 28 * x + 6 * np.sin(2 * math.pi * (y + shift)), np.full_like(x, 190)
    else:
        hue, sat = ((x * 0.75 + y * 0.2 + shift) % 1) * 179, np.full_like(x, 215)
    hsv = np.dstack([hue, sat, np.full_like(x, 235)]).astype(np.uint8)
    return apply_filter(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR), grid.opts.filter)


def frame_at(grid: Grid, mask: np.ndarray, t: float, rng_delay: np.ndarray):
    """One animation frame, t in 0..1. All motion finishes by 0.75 so the words can be read."""
    anim, reveal, m = grid.opts.animation, None, mask
    done = min(t / 0.75, 1.0)
    if anim == "typewriter":
        ys, xs = np.nonzero(mask > 0.1)
        if len(xs):
            limit = xs.min() + (xs.max() - xs.min() + 1) * done
            reveal = np.arange(grid.cols)[None, :].repeat(grid.rows, 0) <= limit
    elif anim == "rain":                                 # columns fall into place
        head = (done * 2 - rng_delay[None, :]) * grid.rows
        reveal = np.arange(grid.rows)[:, None] <= head
    elif anim == "wave":
        amp = max(1.0, grid.rows * 0.06) * (1 - done * 0.7)
        shift = np.round(amp * np.sin(np.linspace(0, 4 * math.pi, grid.cols) + t * 6 * math.pi))
        rows = (np.arange(grid.rows)[:, None] - shift[None, :].astype(int)) % grid.rows
        m = np.take_along_axis(mask, rows, axis=0)
    elif anim == "zoom":
        s = 0.3 + 0.7 * (1 - (1 - done) ** 3)
        mat = cv2.getRotationMatrix2D((grid.cols / 2, grid.rows / 2), 0, s)
        m = cv2.warpAffine(mask, mat, (grid.cols, grid.rows))
    elif anim == "pulse":
        m = mask * (0.6 + 0.4 * (0.5 + 0.5 * math.cos(t * 4 * math.pi)))
    return m, reveal


def convert_text(out_dir: Path, opts, output: str,
                 progress: Callable[[float], None]) -> tuple[int, int]:
    if not opts.text:
        raise ConversionError("Type some words first")
    check_glyphs(opts.text + opts.charset)
    aspect = output_aspect(16, 9, opts.format)
    grid = Grid(aspect, opts)
    mask = text_mask(opts.text, grid)
    if opts.filter == "edges":
        mask = np.clip(mask - cv2.erode(mask, np.ones((3, 3), np.uint8)), 0, 1)
    elif opts.filter == "soft":
        mask = np.clip(cv2.GaussianBlur(mask, (0, 0), 1.0) * 1.2, 0, 1)

    if output == "image":
        picture, idx, colors = render(grid, colour_field(grid, 0.0), mask, ink_from_shape=True)
        write_still(grid, picture, idx, colors, out_dir)
        return grid.size

    total = opts.seconds * FPS
    delay = np.random.default_rng(7).random(grid.cols).astype(np.float32)
    enc = Encoder(str(out_dir / "art.mp4"), grid.size, FPS)
    try:
        for i in range(total):
            t = i / max(total - 1, 1)
            m, reveal = frame_at(grid, mask, t, delay)
            shift = t * 0.5 if opts.palette == "vivid" else 0.0
            picture, _, _ = render(grid, colour_field(grid, shift), m, reveal=reveal,
                                   ink_from_shape=True)
            enc.write(picture)
            if i == int(total * 0.85):
                write_thumbnail(picture, out_dir / "thumb.webp")
            if i % 12 == 11:
                progress(min(i / total * 95, 95))
        enc.finish()
    finally:
        enc.abort()
    return grid.size
