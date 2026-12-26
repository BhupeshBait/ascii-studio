"""Video -> ASCII video, keeping the original audio."""
import os
import subprocess
from pathlib import Path
from typing import Callable

# OpenCV's ffmpeg backend may only open local files (no network access from a video)
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "protocol_whitelist;file")

import cv2
import numpy as np

from ..storage import video_container
from .common import ConversionError, Grid, render, write_thumbnail
from .encoder import Encoder
from .fitting import fit_grid, output_aspect


def convert_video(source: Path, out_dir: Path, opts, progress: Callable[[float], None],
                  max_seconds: int, max_pixels: int) -> tuple[int, int]:
    with open(source, "rb") as f:
        demuxer = video_container(f.read(16))
    if not demuxer:
        raise ConversionError("Not a supported video file")
    out, silent = out_dir / "art.mp4", out_dir / "silent.mp4"
    cap = cv2.VideoCapture(str(source))
    enc = None
    try:
        if not cap.isOpened():
            raise ConversionError("Could not open the video")
        w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        total = max(int(cap.get(cv2.CAP_PROP_FRAME_COUNT)), 1)
        fps = cap.get(cv2.CAP_PROP_FPS)
        fps = fps if fps and 1 <= fps <= 120 else 30.0
        if w <= 0 or h <= 0:
            raise ConversionError("Invalid video dimensions")
        if w * h > max_pixels:
            raise ConversionError("Video resolution is too large")
        max_frames = int(max_seconds * fps)
        too_long = ConversionError(f"Video is longer than {max_seconds // 60} minutes")
        if total > max_frames:
            raise too_long
        aspect = output_aspect(w, h, opts.format)
        grid = Grid(aspect, opts)
        enc = Encoder(str(silent), grid.size, fps)
        lo = hi = None
        count = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if count >= max_frames:
                raise too_long
            small, inside = fit_grid(frame, grid, aspect)
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
            a, b = np.percentile(gray if inside is None else gray[inside], (1, 99))
            # smooth auto-contrast over time so brightness does not flicker
            lo, hi = (a, b) if lo is None else (0.9 * lo + 0.1 * a, 0.9 * hi + 0.1 * b)
            picture, _, _ = render(grid, small, np.clip((gray - lo) / max(hi - lo, 32), 0, 1), inside)
            enc.write(picture)
            if count == min(total // 3, 90):
                write_thumbnail(picture, out_dir / "thumb.webp")
            count += 1
            if count % 15 == 0:
                progress(min(count / total * 95, 95))
        if count == 0:
            raise ConversionError("No frames could be read")
        if not (out_dir / "thumb.webp").exists():
            write_thumbnail(picture, out_dir / "thumb.webp")
        enc.finish()
        r = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(silent),
             "-protocol_whitelist", "file", "-f", demuxer, "-i", str(source),
             "-map", "0:v:0", "-map", "1:a:0?", "-map_metadata", "-1",
             "-c:v", "copy", "-c:a", "aac", "-shortest", "-movflags", "+faststart", str(out)],
            capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise RuntimeError(f"ffmpeg mux failed: {r.stderr[-300:]}")
        return grid.size
    finally:
        cap.release()
        if enc:
            enc.abort()
        silent.unlink(missing_ok=True)
