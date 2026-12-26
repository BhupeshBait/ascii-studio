"""Shared renderer for images, videos and text. Colours are BGR (OpenCV order)."""
import html
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .. import config

RAMP = " .'`^\",:;Il!i><~+_-?][}{1)(|/tfjrxnuvczXYUJCLQ0OZmwqpdbkhao*#MW&8%B@$"
FONT_PATH = str(Path(__file__).parent / "fonts" / "DejaVuSansMono.ttf")
FORMATS = {"original": None, "reels": (9, 16), "story": (9, 16), "youtube": (16, 9),
           "landscape": (4, 3), "square": (1, 1), "portrait": (4, 5)}
FITS = ("crop", "pad")
PALETTES = ("vivid", "natural", "mono", "matrix", "amber", "custom")
FILTERS = ("none", "grayscale", "sepia", "negative", "contrast", "edges", "soft", "warm",
           "cool", "vintage", "posterize")
BACKGROUND = {"dark": 12, "light": 255}
TINTS = {  # palette -> (on dark, on light)
    "mono": ((245, 245, 245), (16, 16, 16)),
    "matrix": ((110, 255, 80), (40, 120, 20)),
    "amber": ((20, 184, 255), (0, 100, 180)),
}


class ConversionError(Exception):
    """An error whose message is safe to show to the user."""


@lru_cache(maxsize=32)
def font(size: int):
    return ImageFont.truetype(FONT_PATH, size)


def cell_size(size: int) -> tuple[int, int]:
    return max(1, int(round(font(size).getlength("M")))), size + 2


def pick_font_size(cols: int, aspect: float) -> int:
    """Largest glyphs that keep the output within MAX_LONG_SIDE."""
    for size in range(22, 7, -1):
        cw, ch = cell_size(size)
        rows = max(1, round(cols / aspect * cw / ch))
        if max(cols * cw, rows * ch) <= config.MAX_OUTPUT_SIDE:
            return size
    return 7


class Grid:
    """Character grid plus pre-drawn glyphs for one output size and one set of options."""

    def __init__(self, aspect: float, opts):
        if not 0.2 <= aspect <= 5:
            raise ConversionError("This shape is too extreme to convert")
        self.opts = opts
        self.cols = opts.cols
        size = pick_font_size(self.cols, aspect)
        self.cw, self.ch = cell_size(size)
        self.rows = max(1, round(self.cols / aspect * self.cw / self.ch))
        if self.rows > 500:
            raise ConversionError("Too many rows. Lower the detail or choose another shape.")
        word = [c for c in opts.charset if not c.isspace()]
        self.custom = bool(word)
        chars = [" "] + word if word else list(RAMP)
        atlas = np.zeros((len(chars), self.ch, self.cw), np.float32)
        for i, c in enumerate(chars):
            img = Image.new("L", (self.cw, self.ch), 0)
            ImageDraw.Draw(img).text((0, 0), c, fill=255, font=font(size))
            atlas[i] = np.asarray(img, np.float32) / 255.0
        if self.custom:                                 # word fill: keep the word readable
            self.atlas, self.chars = atlas, np.array(chars)
        else:                                           # order by real ink coverage
            order = np.argsort(atlas.mean(axis=(1, 2)), kind="stable")
            self.atlas, self.chars = atlas[order], np.array(chars)[order]
            density = self.atlas.mean(axis=(1, 2))
            targets = np.linspace(0, density[-1], 256)
            self.lookup = np.abs(density[None, :] - targets[:, None]).argmin(axis=1)

    @property
    def size(self) -> tuple[int, int]:
        """Output pixels, rounded down to even numbers for H.264."""
        w, h = self.cols * self.cw, self.rows * self.ch
        return w - w % 2, h - h % 2


def apply_filter(img: np.ndarray, name: str) -> np.ndarray:
    if name == "none":
        return img
    if name == "grayscale":
        return cv2.cvtColor(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    if name == "negative":
        return 255 - img
    if name == "contrast":
        return cv2.convertScaleAbs(img, alpha=1.6, beta=-76)
    if name == "edges":
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        edges = cv2.dilate(cv2.Canny(gray, 50, 130), np.ones((2, 2), np.uint8))
        return cv2.bitwise_and(img, img, mask=edges) if edges.any() else np.zeros_like(img)
    if name == "soft":
        return cv2.GaussianBlur(img, (0, 0), 1.2)
    if name == "posterize":
        return (img // 64) * 64 + 32
    f = img.astype(np.float32)
    if name == "sepia":
        f = f @ np.array([[.131, .168, .189], [.534, .686, .769], [.272, .349, .393]], np.float32)
    elif name == "warm":
        f *= np.array([0.82, 1.0, 1.18], np.float32)
    elif name == "cool":
        f *= np.array([1.2, 1.0, 0.82], np.float32)
    elif name == "vintage":
        f = f * np.array([0.78, 0.92, 1.05], np.float32) * 0.85 + 30
    return np.clip(f, 0, 255).astype(np.uint8)


def _hex_bgr(value: str) -> tuple[int, int, int]:
    return int(value[5:7], 16), int(value[3:5], 16), int(value[1:3], 16)


def cell_colors(small: np.ndarray, opts):
    """Foreground and background colour for every character cell."""
    light = opts.background == "light"
    base = BACKGROUND[opts.background]
    bg = np.full(small.shape, base, np.float32)
    if opts.palette == "custom" or opts.palette in TINTS:
        tint = _hex_bgr(opts.custom_color) if opts.palette == "custom" else TINTS[opts.palette][light]
        fg = np.empty(small.shape, np.float32)
        fg[:] = tint
        return fg, bg
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV).astype(np.float32)
    sat, gamma, fill = (1.35, 0.55, 0.22) if opts.palette == "vivid" else (1.08, 0.75, 0.16)
    hsv[..., 1] = np.clip(hsv[..., 1] * sat, 0, 255)
    v = hsv[..., 2] / 255.0
    hsv[..., 2] = v * 190 if light else np.power(v, gamma) * 255
    fg = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR).astype(np.float32)
    if not light:                      # faint fill keeps shapes and hues solid
        bg = bg + small.astype(np.float32) * fill
    return fg, bg


def glyph_indices(grid: Grid, levels: np.ndarray, reveal=None) -> np.ndarray:
    """levels: 0..1 amount of ink wanted per cell."""
    if grid.custom:
        word = len(grid.atlas) - 1
        idx = (np.arange(levels.size).reshape(levels.shape) % word) + 1
        idx[levels < 0.12] = 0
    else:
        idx = grid.lookup[(np.clip(levels, 0, 1) * 255).astype(np.int32)]
    if reveal is not None:
        idx = np.where(reveal, idx, 0)
    return idx


def render(grid: Grid, small: np.ndarray, gray01: np.ndarray, inside=None, reveal=None,
           ink_from_shape=False):
    """Return (BGR picture, glyph indices, cell colours).

    gray01 is brightness 0..1. On a light background ink follows darkness, except for
    text mode (ink_from_shape) where the letters themselves are always the ink."""
    opts = grid.opts
    levels = gray01 if (opts.background == "dark" or ink_from_shape) else 1.0 - gray01
    if opts.invert:
        levels = 1.0 - levels
    if inside is not None:
        levels = np.where(inside, levels, 0.0)
    idx = glyph_indices(grid, levels, reveal)
    fg, bg = cell_colors(small, opts)
    if ink_from_shape:                 # words stand on a plain background, so they stay readable
        bg = np.full(bg.shape, BACKGROUND[opts.background], np.float32)
    if grid.custom:                    # every letter has similar ink, so shade by colour
        fg = bg + (fg - bg) * (0.3 + 0.7 * np.clip(levels, 0, 1))[..., None]
    if inside is not None:
        fg[~inside] = BACKGROUND[opts.background]
        bg[~inside] = BACKGROUND[opts.background]
    rows, cols = levels.shape
    ch, cw = grid.ch, grid.cw
    mask = grid.atlas[idx].transpose(0, 2, 1, 3).reshape(rows * ch, cols * cw)
    size = (cols * cw, rows * ch)
    big_fg = cv2.resize(fg, size, interpolation=cv2.INTER_NEAREST)
    big_bg = cv2.resize(bg, size, interpolation=cv2.INTER_NEAREST)
    big_fg -= big_bg
    big_fg *= mask[..., None]
    big_fg += big_bg
    w, h = grid.size
    return np.clip(big_fg[:h, :w], 0, 255).astype(np.uint8), idx, fg


def write_thumbnail(picture: np.ndarray, path: Path) -> None:
    h, w = picture.shape[:2]
    scale = min(1.0, 480 / max(w, h))
    small = cv2.resize(picture, (max(1, int(w * scale)), max(1, int(h * scale))),
                       interpolation=cv2.INTER_AREA)
    if not cv2.imwrite(str(path), small, [cv2.IMWRITE_WEBP_QUALITY, 80]):
        raise RuntimeError("Could not write thumbnail")


def write_still(grid: Grid, picture, idx, colors, out_dir: Path) -> None:
    """art.png, art.txt, art.html and a thumbnail."""
    if not cv2.imwrite(str(out_dir / "art.png"), picture):
        raise RuntimeError("Could not write PNG")
    lines = ["".join(row) for row in grid.chars[idx]]
    (out_dir / "art.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    bg = BACKGROUND[grid.opts.background]
    body = []
    for line, row in zip(lines, np.clip(colors, 0, 255).astype(np.uint8)):
        quant = (row // 8) * 8 + 4          # fewer distinct colours -> much smaller file
        start = 0
        for i in range(1, len(line) + 1):
            if i == len(line) or not np.array_equal(quant[i], quant[start]):
                b, g, r = (int(v) for v in quant[start])
                body.append(f'<span style="color:#{r:02x}{g:02x}{b:02x}">'
                            f"{html.escape(line[start:i])}</span>")
                start = i
        body.append("\n")
    (out_dir / "art.html").write_text(
        '<!doctype html><meta charset="utf-8"><title>ASCII art</title>'
        f'<body style="margin:0;background:#{bg:02x}{bg:02x}{bg:02x}">'
        "<pre style=\"font:10px/1.17 'DejaVu Sans Mono',Consolas,Menlo,monospace;padding:12px\">"
        + "".join(body) + "</pre>", encoding="utf-8")
    write_thumbnail(picture, out_dir / "thumb.webp")
