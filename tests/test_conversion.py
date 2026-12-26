import io
import json
import subprocess

import numpy as np
import pytest
from PIL import Image

from app import worker
from app.convert.common import FILTERS, PALETTES


def submit(c, source, options, file=None, output="image"):
    files = {"file": file} if file else None
    return c.post("/api/jobs", data={"source": source, "output": output, "options": json.dumps(options)}, files=files)


def finish(c, r):
    assert r.status_code == 202, r.text
    assert worker.run_one("test")
    job = c.get(f"/api/jobs/{r.json()['id']}").json()
    assert job["status"] == "done", job
    for kind in job["files"] + ["thumb"]:
        assert c.get(f"/api/jobs/{job['id']}/file/{kind}").status_code == 200, kind
    return job


def picture():
    buf = io.BytesIO()
    x = np.tile(np.linspace(0, 255, 160, dtype=np.uint8), (120, 1))
    Image.fromarray(np.dstack([x, x[::-1], 255 - x])).save(buf, "PNG")
    return ("p.png", buf.getvalue(), "image/png")


@pytest.mark.parametrize("palette", PALETTES)
def test_image_palettes_on_both_backgrounds(make_client, palette):
    c = make_client()
    for background in ("dark", "light"):
        finish(c, submit(c, "image", {"cols": 60, "palette": palette, "background": background}, picture()))


@pytest.mark.parametrize("name", FILTERS)
def test_image_filters(make_client, name):
    c = make_client()
    finish(c, submit(c, "image", {"cols": 60, "filter": name, "format": "square", "fit": "pad"}, picture()))


def test_word_fill(make_client):
    c = make_client()
    job = finish(c, submit(c, "image", {"cols": 60, "charset": "LOVE"}, picture()))
    txt = c.get(f"/api/jobs/{job['id']}/file/txt").text
    assert set(txt) <= set("LOVE \n") and "L" in txt


@pytest.mark.parametrize("animation", ["typewriter", "rain", "wave", "zoom", "pulse"])
def test_words_video(make_client, animation):
    c = make_client()
    job = finish(c, submit(c, "text", {"text": "HELLO", "cols": 60, "seconds": 2, "animation": animation},
                           output="video"))
    assert job["output"] == "video"


def test_words_image_contains_art(make_client):
    c = make_client()
    job = finish(c, submit(c, "text", {"text": "HI THERE", "cols": 80, "background": "light"}))
    assert c.get(f"/api/jobs/{job['id']}/file/txt").text.strip()


def test_video_with_audio_and_filter(make_client, tmp_path):
    src = tmp_path / "in.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=160x120:d=1",
                    "-f", "lavfi", "-i", "sine=d=1", "-shortest", "-pix_fmt", "yuv420p", str(src)], check=True)
    c = make_client()
    job = finish(c, submit(c, "video", {"cols": 60, "filter": "sepia", "palette": "natural"},
                           ("in.mp4", src.read_bytes(), "video/mp4")))
    out = tmp_path / "out.mp4"
    out.write_bytes(c.get(f"/api/jobs/{job['id']}/file/mp4").content)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0",
                            str(out)], capture_output=True, text=True).stdout.split()
    assert sorted(probe) == ["audio", "video"]


def test_bad_files_are_refused(make_client):
    c = make_client()
    assert submit(c, "image", {}, ("x.png", b"not an image", "image/png")).status_code == 400
    assert submit(c, "video", {}, ("x.mp4", b"#EXTM3U\nfile:///etc/passwd", "video/mp4")).status_code == 400
    assert c.get("/api/jobs").json()["items"] == []


def test_quota_and_cancel(make_client):
    c = make_client()
    ids = [submit(c, "text", {"text": "A", "cols": 40}).json()["id"] for _ in range(3)]
    assert submit(c, "text", {"text": "A"}).status_code == 429
    assert c.delete(f"/api/jobs/{ids[0]}").status_code == 204
    assert submit(c, "text", {"text": "A"}).status_code == 202
