"""Photo -> ASCII art (PNG, text and web page)."""
import io
import warnings
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from .common import BACKGROUND, ConversionError, Grid, render, write_still
from .fitting import fit_grid, output_aspect

ALLOWED = {"JPEG", "PNG", "WEBP", "BMP", "GIF"}        # GIF: first frame only
MAX_SIDE = 1600
ORIENTATIONS = {2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180,
                4: Image.Transpose.FLIP_TOP_BOTTOM, 5: Image.Transpose.TRANSPOSE,
                6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE,
                8: Image.Transpose.ROTATE_90}


def validate_image(path: Path, max_pixels: int, max_jpeg_pixels: int) -> None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as img:
                fmt, (w, h) = img.format, img.size
                img.verify()
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ConversionError("This image is too large")
    except Exception:
        raise ConversionError("This file is not a readable image")
    if fmt not in ALLOWED:
        raise ConversionError("Use JPG, PNG, WEBP, BMP or GIF")
    if w * h > (max_jpeg_pixels if fmt == "JPEG" else max_pixels):
        raise ConversionError("This image has too many pixels")


def load_image(data: bytes, background: str) -> np.ndarray:
    """Decode, shrink early (saves memory), apply EXIF rotation, flatten transparency. BGR."""
    with Image.open(io.BytesIO(data)) as img:
        orientation = img.getexif().get(0x0112, 1)
        if img.format == "JPEG":
            img.draft("RGB", (MAX_SIDE, MAX_SIDE))
        if img.mode.startswith("I") or img.mode == "F":
            arr = np.asarray(img, np.float32)
            span = float(arr.max() - arr.min()) or 1.0
            img = Image.fromarray(((arr - arr.min()) * 255 / span).astype(np.uint8), "L")
        alpha = img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info
        target = "RGBA" if alpha else "RGB"
        if img.mode != target:
            img = img.convert(target)
        factor = max(1, max(img.size) // MAX_SIDE)
        if factor > 1:
            img = img.reduce(factor)
        if orientation in ORIENTATIONS:
            img = img.transpose(ORIENTATIONS[orientation])
        if alpha:
            v = BACKGROUND[background]
            canvas = Image.new("RGBA", img.size, (v, v, v, 255))
            canvas.alpha_composite(img)
            img = canvas.convert("RGB")
        return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)


def enhance(gray: np.ndarray) -> np.ndarray:
    """Contrast stretch, local contrast and sharpening so detail survives shrinking."""
    if int(gray.max()) - int(gray.min()) < 8:
        return gray
    low, high = np.percentile(gray, (1, 99))
    if high - low >= 8:
        gray = np.clip((gray - low) * 255.0 / (high - low), 0, 255).astype(np.uint8)
    local = cv2.createCLAHE(clipLimit=1.5, tileGridSize=(8, 8)).apply(gray)
    gray = cv2.addWeighted(gray, 0.6, local, 0.4, 0)
    blur = cv2.GaussianBlur(gray, (0, 0), 1.0)
    return cv2.addWeighted(gray, 1.5, blur, -0.5, 0)


def convert_image(source: Path, out_dir: Path, opts) -> tuple[int, int]:
    frame = load_image(source.read_bytes(), opts.background)
    h, w = frame.shape[:2]
    aspect = output_aspect(w, h, opts.format)
    grid = Grid(aspect, opts)
    small, inside = fit_grid(frame, grid, aspect)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    if opts.filter != "edges":
        gray = enhance(gray)
    picture, idx, colors = render(grid, small, gray.astype(np.float32) / 255, inside)
    write_still(grid, picture, idx, colors, out_dir)
    return grid.size
