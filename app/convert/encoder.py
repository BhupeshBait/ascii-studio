"""Raw frames -> H.264 MP4 through ffmpeg."""
import subprocess

import numpy as np

from .. import config
from .common import ConversionError


class Encoder:
    def __init__(self, path: str, size: tuple[int, int], fps: float):
        w, h = size
        self.proc = subprocess.Popen(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
             "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
             "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
             "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
             "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-tune", "animation",
             # x264 would otherwise start a thread per host CPU, each holding frames in memory
             "-threads", str(config.FFMPEG_THREADS), "-x264-params", "rc-lookahead=10",
             "-movflags", "+faststart", path], stdin=subprocess.PIPE)

    def write(self, frame: np.ndarray) -> None:
        self.proc.stdin.write(np.ascontiguousarray(frame).tobytes())

    def finish(self) -> None:
        self.proc.stdin.close()
        if self.proc.wait(timeout=300) != 0:
            raise ConversionError("The video could not be encoded")

    def abort(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
