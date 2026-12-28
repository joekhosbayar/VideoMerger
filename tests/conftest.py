from __future__ import annotations

import subprocess
from pathlib import Path

import imageio_ffmpeg
import pytest


@pytest.fixture(scope="session")
def ffmpeg_exe() -> str:
    return imageio_ffmpeg.get_ffmpeg_exe()


@pytest.fixture
def make_clip(ffmpeg_exe, tmp_path):
    """Generate a synthetic test clip with ffmpeg's lavfi sources.

    rotate=90 remuxes with a display-matrix tag, producing a clip whose coded
    size is unchanged but whose display size is swapped. That is the case a
    naive width x height comparison misses.
    """

    def _make(name, size="640x360", rate="30", duration=1.0,
              audio=True, rotate=None, freq=440, pix_fmt="yuv420p") -> Path:
        path = tmp_path / name
        cmd = [ffmpeg_exe, "-y", "-v", "error",
               "-f", "lavfi", "-i", f"testsrc=size={size}:rate={rate}:duration={duration}"]
        if audio:
            cmd += ["-f", "lavfi", "-i", f"sine=frequency={freq}:duration={duration}"]
        cmd += ["-c:v", "libx264", "-pix_fmt", pix_fmt]
        if audio:
            cmd += ["-c:a", "aac"]
        cmd += [str(path)]
        subprocess.run(cmd, check=True, capture_output=True)

        if rotate is not None:
            tagged = tmp_path / f"__rot_{name}"
            subprocess.run(
                [ffmpeg_exe, "-y", "-v", "error", "-i", str(path), "-c", "copy",
                 "-metadata:s:v:0", f"rotate={rotate}", str(tagged)],
                check=True, capture_output=True,
            )
            tagged.replace(path)
        return path

    return _make
