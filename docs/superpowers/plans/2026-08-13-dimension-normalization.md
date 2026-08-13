# Dimension Normalization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Detect video groups whose clips disagree on geometry before merging, and letterbox them to a user-chosen target dimension instead of producing corrupt stream-copied output.

**Architecture:** A probe layer reads each clip's display dimensions, frame rate, and codec parameters by parsing `ffmpeg -i` stderr. A gate classifies each date group as `passthrough` (all clips agree on everything that a stream copy depends on — keeps today's fast `-c copy` path) or `normalize` (single-pass `-filter_complex` graph that scales, letterbox-pads, and fps-normalizes every clip into a common raw-pixel format before one encode). `main.py` splits into three modules along those seams.

**Tech Stack:** Python 3.8, `imageio-ffmpeg==0.5.1` (bundles ffmpeg 4.2.2), pytest, numpy (already installed, used for pixel assertions).

## Global Constraints

- **Python is 3.8.8** in `env/`. `tuple[int, int]` and `str | None` annotations require `from __future__ import annotations` as the first import in every new module. Do not use `match`, walrus-in-comprehension, or other 3.9+ syntax.
- **ffmpeg is 4.2.2**, obtained only via `imageio_ffmpeg.get_ffmpeg_exe()`. There is no `ffprobe` on this machine and `imageio-ffmpeg` does not ship one. Never call `ffprobe`.
- **Never add a dependency** beyond pytest. `moviepy`, `numpy`, `pillow` are already present.
- Run everything through the venv: `./env/bin/python`, `./env/bin/pytest`.
- Existing behaviour in `main.py` for file discovery, proximity date grouping, and date selection is **not** to be modified except where a task says so explicitly.
- Commit after every task.

---

### Task 1: Test infrastructure and clip fixtures

**Files:**
- Create: `requirements-dev.txt`
- Create: `tests/conftest.py`
- Create: `tests/test_fixtures.py`
- Modify: `.gitignore`

**Interfaces:**
- Consumes: nothing.
- Produces: pytest fixtures `ffmpeg_exe() -> str` and `make_clip(name, size="640x360", rate="30", duration=1.0, audio=True, rotate=None, freq=440) -> Path`. Every later task's tests use `make_clip`.

- [ ] **Step 1: Add the dev requirements file**

`requirements-dev.txt`:

```
-r requirements.txt
pytest==7.4.4
```

pytest 7.4.4 is the last release supporting Python 3.8. Do not use a newer pin.

- [ ] **Step 2: Install it**

Run: `./env/bin/pip install -r requirements-dev.txt`
Expected: pytest 7.4.4 installs successfully.

- [ ] **Step 3: Ignore pytest artifacts**

Append to `.gitignore` (note the existing file has no trailing newline after `env/` — add one first):

```
.pytest_cache/
__pycache__/
```

- [ ] **Step 4: Write the fixtures**

`tests/conftest.py`:

```python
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
              audio=True, rotate=None, freq=440) -> Path:
        path = tmp_path / name
        cmd = [ffmpeg_exe, "-y", "-v", "error",
               "-f", "lavfi", "-i", f"testsrc=size={size}:rate={rate}:duration={duration}"]
        if audio:
            cmd += ["-f", "lavfi", "-i", f"sine=frequency={freq}:duration={duration}"]
        cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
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
```

- [ ] **Step 5: Write the smoke test**

`tests/test_fixtures.py`:

```python
from __future__ import annotations

import imageio_ffmpeg


def _meta(path):
    gen = imageio_ffmpeg.read_frames(str(path))
    try:
        return next(gen)
    finally:
        gen.close()


def test_make_clip_produces_requested_size(make_clip):
    meta = _meta(make_clip("plain.mp4", size="640x360"))
    assert meta["size"] == (640, 360)
    assert meta["rotate"] == 0


def test_make_clip_rotation_swaps_display_size(make_clip):
    meta = _meta(make_clip("portrait.mp4", size="640x360", rotate=90))
    assert meta["source_size"] == (640, 360)
    assert meta["size"] == (360, 640)


def test_make_clip_without_audio(make_clip):
    assert _meta(make_clip("silent.mp4", audio=False))["audio_codec"] is None
```

- [ ] **Step 6: Run the tests**

Run: `./env/bin/pytest tests/test_fixtures.py -v`
Expected: 3 passed. `read_frames` prints a warning about frame size differing from source size on the rotated clip; that is expected and harmless.

- [ ] **Step 7: Commit**

```bash
git add requirements-dev.txt tests/conftest.py tests/test_fixtures.py .gitignore
git commit -m "test: add pytest infrastructure and synthetic clip fixtures"
```

---

### Task 2: ClipInfo and the ffmpeg stderr parser

**Files:**
- Create: `probe.py`
- Create: `tests/test_probe_parser.py`

**Interfaces:**
- Consumes: `make_clip` from Task 1.
- Produces:
  - `class ProbeError(Exception)`
  - `@dataclass(frozen=True) class ClipInfo` with fields `path: Path`, `coded_size: tuple[int, int]`, `display_size: tuple[int, int]`, `rotate: int`, `fps: float`, `duration: float`, `video_codec: str`, `audio_codec: str | None`, `audio_sample_rate: int | None`, `audio_layout: str | None`, `extension: str`
  - `parse_ffmpeg_stderr(stderr: str, path: Path) -> ClipInfo`

**Note on `audio_layout`:** the spec's draft field list said `audio_channels: int`. Use `audio_layout: str` (ffmpeg's own layout token — `"mono"`, `"stereo"`, `"5.1"`) instead. The passthrough gate only needs equality, and the layout string is what the `aformat` filter consumes in Task 7, so a count would just have to be converted back.

- [ ] **Step 1: Write the failing tests**

The two stderr samples below are **real output** captured from the bundled ffmpeg 4.2.2. Do not rewrite them.

`tests/test_probe_parser.py`:

```python
from __future__ import annotations

from pathlib import Path

import imageio_ffmpeg
import pytest

from probe import ClipInfo, ProbeError, parse_ffmpeg_stderr

ROTATED_STDERR = """\
Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'rot2.mp4':
  Metadata:
    major_brand     : isom
    minor_version   : 512
    compatible_brands: isomiso2avc1mp41
    encoder         : Lavf58.29.100
  Duration: 00:00:01.02, start: 0.000000, bitrate: 168 kb/s
    Stream #0:0(und): Video: h264 (High) (avc1 / 0x31637661), yuv420p, 640x360 [SAR 1:1 DAR 16:9], 81 kb/s, 30 fps, 30 tbr, 15360 tbn, 60 tbc (default)
    Metadata:
      rotate          : 270
      handler_name    : VideoHandler
    Side data:
      displaymatrix: rotation of 90.00 degrees
    Stream #0:1(und): Audio: aac (LC) (mp4a / 0x6134706D), 44100 Hz, mono, fltp, 69 kb/s (default)
    Metadata:
      handler_name    : SoundHandler
"""

NO_AUDIO_STDERR = """\
Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'noaud.mp4':
  Metadata:
    major_brand     : isom
    minor_version   : 512
    compatible_brands: isomiso2avc1mp41
    encoder         : Lavf58.29.100
  Duration: 00:00:01.00, start: 0.000000, bitrate: 172 kb/s
    Stream #0:0(und): Video: h264 (High) (avc1 / 0x31637661), yuv420p, 1280x720 [SAR 1:1 DAR 16:9], 162 kb/s, 29.97 fps, 29.97 tbr, 30k tbn, 59.94 tbc (default)
    Metadata:
      handler_name    : VideoHandler
"""


def test_parses_rotated_clip():
    info = parse_ffmpeg_stderr(ROTATED_STDERR, Path("/clips/rot2.mp4"))
    assert info.coded_size == (640, 360)
    assert info.display_size == (360, 640)
    assert info.rotate == 270
    assert info.fps == 30.0
    assert info.duration == pytest.approx(1.02)
    assert info.video_codec == "h264"
    assert info.audio_codec == "aac"
    assert info.audio_sample_rate == 44100
    assert info.audio_layout == "mono"
    assert info.extension == ".mp4"


def test_hex_fourcc_is_not_mistaken_for_dimensions():
    """`(avc1 / 0x31637661)` contains a literal 'x' between digits."""
    info = parse_ffmpeg_stderr(ROTATED_STDERR, Path("/clips/rot2.mp4"))
    assert info.coded_size != (0, 31637661)


def test_parses_clip_without_audio():
    info = parse_ffmpeg_stderr(NO_AUDIO_STDERR, Path("/clips/noaud.mp4"))
    assert info.coded_size == (1280, 720)
    assert info.display_size == (1280, 720)
    assert info.rotate == 0
    assert info.fps == pytest.approx(29.97)
    assert info.audio_codec is None
    assert info.audio_sample_rate is None
    assert info.audio_layout is None


def test_missing_video_stream_raises():
    with pytest.raises(ProbeError):
        parse_ffmpeg_stderr("Input #0, wav, from 'a.wav':\n", Path("/clips/a.wav"))


@pytest.mark.parametrize("rotate,expected", [(None, (640, 360)), (90, (360, 640)), (180, (640, 360))])
def test_parser_agrees_with_read_frames_oracle(make_clip, ffmpeg_exe, rotate, expected):
    """read_frames() computes display size independently; the parser must agree."""
    import subprocess

    path = make_clip(f"oracle_{rotate}.mp4", size="640x360", rotate=rotate)
    stderr = subprocess.run([ffmpeg_exe, "-i", str(path)],
                            capture_output=True, text=True).stderr
    parsed = parse_ffmpeg_stderr(stderr, path)

    gen = imageio_ffmpeg.read_frames(str(path))
    try:
        meta = next(gen)
    finally:
        gen.close()

    assert parsed.display_size == meta["size"] == expected
    assert parsed.coded_size == meta["source_size"]
    assert parsed.fps == pytest.approx(meta["fps"])
```

- [ ] **Step 2: Run to verify failure**

Run: `./env/bin/pytest tests/test_probe_parser.py -v`
Expected: collection error — `ModuleNotFoundError: No module named 'probe'`.

- [ ] **Step 3: Implement the parser**

`probe.py`:

```python
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


class ProbeError(Exception):
    """Raised when a clip's metadata cannot be read or understood."""


@dataclass(frozen=True)
class ClipInfo:
    path: Path
    coded_size: tuple[int, int]
    display_size: tuple[int, int]
    rotate: int
    fps: float
    duration: float
    video_codec: str
    audio_codec: str | None
    audio_sample_rate: int | None
    audio_layout: str | None
    extension: str


_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")
_VIDEO_LINE_RE = re.compile(r"^\s*Stream #\d+:\d+.*?: Video:\s*(.+)$", re.MULTILINE)
_AUDIO_LINE_RE = re.compile(r"^\s*Stream #\d+:\d+.*?: Audio:\s*(.+)$", re.MULTILINE)
_CODEC_RE = re.compile(r"^([A-Za-z0-9_]+)")
# Requires a ", " delimiter before the dimensions so the hexadecimal fourcc in
# "(avc1 / 0x31637661)" cannot be misread as 0 x 31637661.
_SIZE_RE = re.compile(r",\s(\d{2,5})x(\d{2,5})(?=[\s,\[]|$)")
_FPS_RE = re.compile(r",\s*([\d.]+)\s*fps\b")
_ROTATE_RE = re.compile(r"^\s*rotate\s*:\s*(-?\d+)\s*$", re.MULTILINE)
_DISPLAYMATRIX_RE = re.compile(r"displaymatrix:\s*rotation of\s*(-?[\d.]+)\s*degrees")
_SAMPLE_RATE_RE = re.compile(r",\s*(\d+)\s*Hz\b")
_LAYOUT_RE = re.compile(r",\s*\d+\s*Hz,\s*([^,]+?)\s*,")


def _parse_rotation(stderr: str) -> int:
    match = _ROTATE_RE.search(stderr)
    if match:
        return int(match.group(1)) % 360
    match = _DISPLAYMATRIX_RE.search(stderr)
    if match:
        return int(round(float(match.group(1)))) % 360
    return 0


def parse_ffmpeg_stderr(stderr: str, path: Path) -> ClipInfo:
    video_match = _VIDEO_LINE_RE.search(stderr)
    if not video_match:
        raise ProbeError(f"No video stream found in {path}")
    video_line = video_match.group(1)

    codec_match = _CODEC_RE.match(video_line)
    size_match = _SIZE_RE.search(video_line)
    fps_match = _FPS_RE.search(video_line)
    if not (codec_match and size_match and fps_match):
        raise ProbeError(f"Could not parse video stream of {path}: {video_line!r}")

    coded_size = (int(size_match.group(1)), int(size_match.group(2)))
    rotate = _parse_rotation(stderr)
    display_size = (coded_size[1], coded_size[0]) if rotate in (90, 270) else coded_size

    duration_match = _DURATION_RE.search(stderr)
    if not duration_match:
        raise ProbeError(f"Could not parse duration of {path}")
    hours, minutes, seconds = duration_match.groups()
    duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)

    audio_codec = audio_sample_rate = audio_layout = None
    audio_match = _AUDIO_LINE_RE.search(stderr)
    if audio_match:
        audio_line = audio_match.group(1)
        audio_codec_match = _CODEC_RE.match(audio_line)
        rate_match = _SAMPLE_RATE_RE.search(audio_line)
        layout_match = _LAYOUT_RE.search(audio_line)
        if not (audio_codec_match and rate_match and layout_match):
            raise ProbeError(f"Could not parse audio stream of {path}: {audio_line!r}")
        audio_codec = audio_codec_match.group(1)
        audio_sample_rate = int(rate_match.group(1))
        audio_layout = layout_match.group(1)

    return ClipInfo(
        path=path,
        coded_size=coded_size,
        display_size=display_size,
        rotate=rotate,
        fps=float(fps_match.group(1)),
        duration=duration,
        video_codec=codec_match.group(1),
        audio_codec=audio_codec,
        audio_sample_rate=audio_sample_rate,
        audio_layout=audio_layout,
        extension=path.suffix.lower(),
    )
```

- [ ] **Step 4: Run to verify passing**

Run: `./env/bin/pytest tests/test_probe_parser.py -v`
Expected: 7 passed (the oracle test is parametrized three ways).

- [ ] **Step 5: Commit**

```bash
git add probe.py tests/test_probe_parser.py
git commit -m "feat: parse clip geometry and codec params from ffmpeg stderr"
```

---

### Task 3: probe_clip subprocess wrapper

**Files:**
- Modify: `probe.py`
- Create: `tests/test_probe_clip.py`

**Interfaces:**
- Consumes: `parse_ffmpeg_stderr`, `ClipInfo`, `ProbeError` from Task 2.
- Produces: `probe_clip(path: Path, ffmpeg_exe: str) -> ClipInfo` and `probe_clips(paths: list[Path], ffmpeg_exe: str, on_progress=None) -> list[ClipInfo]`.

- [ ] **Step 1: Write the failing tests**

`tests/test_probe_clip.py`:

```python
from __future__ import annotations

from pathlib import Path

import pytest

from probe import ProbeError, probe_clip, probe_clips


def test_probe_clip_reads_real_file(make_clip, ffmpeg_exe):
    info = probe_clip(make_clip("real.mp4", size="320x240"), ffmpeg_exe)
    assert info.display_size == (320, 240)
    assert info.video_codec == "h264"
    assert info.audio_codec == "aac"


def test_probe_clip_missing_file_raises(ffmpeg_exe, tmp_path):
    with pytest.raises(ProbeError) as excinfo:
        probe_clip(tmp_path / "nope.mp4", ffmpeg_exe)
    assert "nope.mp4" in str(excinfo.value)


def test_probe_clip_non_video_raises(ffmpeg_exe, tmp_path):
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video at all")
    with pytest.raises(ProbeError):
        probe_clip(junk, ffmpeg_exe)


def test_probe_clips_reports_progress(make_clip, ffmpeg_exe):
    paths = [make_clip("a.mp4"), make_clip("b.mp4")]
    seen = []
    infos = probe_clips(paths, ffmpeg_exe, on_progress=lambda i, n, p: seen.append((i, n)))
    assert len(infos) == 2
    assert seen == [(1, 2), (2, 2)]
```

- [ ] **Step 2: Run to verify failure**

Run: `./env/bin/pytest tests/test_probe_clip.py -v`
Expected: FAIL — `ImportError: cannot import name 'probe_clip'`.

- [ ] **Step 3: Implement**

Add `import subprocess` to `probe.py`'s imports, then append:

```python
def probe_clip(path: Path, ffmpeg_exe: str) -> ClipInfo:
    """Read one clip's metadata.

    `ffmpeg -i` with no output file always exits non-zero and writes its report
    to stderr, so the return code is deliberately ignored.
    """
    try:
        completed = subprocess.run(
            [ffmpeg_exe, "-i", str(Path(path).absolute())],
            capture_output=True, text=True,
        )
    except OSError as exc:
        raise ProbeError(f"Could not run ffmpeg on {path}: {exc}") from exc
    return parse_ffmpeg_stderr(completed.stderr, Path(path))


def probe_clips(paths, ffmpeg_exe: str, on_progress=None) -> list[ClipInfo]:
    """Probe clips in order. on_progress(index, total, path) is called per clip."""
    paths = list(paths)
    infos = []
    for index, path in enumerate(paths, 1):
        if on_progress:
            on_progress(index, len(paths), path)
        infos.append(probe_clip(path, ffmpeg_exe))
    return infos
```

Note: a missing file and a corrupt file both produce stderr without a parseable
`Video:` line, so `parse_ffmpeg_stderr` already raises `ProbeError` naming the
path. No extra branch is needed.

- [ ] **Step 4: Run to verify passing**

Run: `./env/bin/pytest tests/test_probe_clip.py -v`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add probe.py tests/test_probe_clip.py
git commit -m "feat: add probe_clip subprocess wrapper with progress reporting"
```

---

### Task 4: Group classification (the passthrough gate)

**Files:**
- Modify: `probe.py`
- Create: `tests/test_classify.py`

**Interfaces:**
- Consumes: `ClipInfo` from Task 2.
- Produces: constants `PASSTHROUGH = "passthrough"`, `NORMALIZE = "normalize"`; `@dataclass(frozen=True) class GroupPlan` with `mode: str` and `differences: tuple[str, ...]`; `fps_key(clip: ClipInfo) -> float`; `classify_group(clips: list[ClipInfo]) -> GroupPlan`.

- [ ] **Step 1: Write the failing tests**

`tests/test_classify.py`:

```python
from __future__ import annotations

from pathlib import Path

from probe import NORMALIZE, PASSTHROUGH, ClipInfo, classify_group


def clip(**overrides) -> ClipInfo:
    defaults = dict(
        path=Path("/clips/a.mp4"),
        coded_size=(1920, 1080),
        display_size=(1920, 1080),
        rotate=0,
        fps=30.0,
        duration=10.0,
        video_codec="h264",
        audio_codec="aac",
        audio_sample_rate=48000,
        audio_layout="stereo",
        extension=".mp4",
    )
    defaults.update(overrides)
    return ClipInfo(**defaults)


def test_identical_clips_pass_through():
    plan = classify_group([clip(), clip()])
    assert plan.mode == PASSTHROUGH
    assert plan.differences == ()


def test_single_clip_passes_through():
    assert classify_group([clip()]).mode == PASSTHROUGH


def test_dimension_mismatch_normalizes():
    plan = classify_group([clip(), clip(display_size=(1080, 1920))])
    assert plan.mode == NORMALIZE
    assert "dimensions" in plan.differences


def test_rotation_trap_normalizes():
    """Both clips are coded 1920x1080; only the display size differs."""
    upright = clip(coded_size=(1920, 1080), display_size=(1920, 1080), rotate=0)
    rotated = clip(coded_size=(1920, 1080), display_size=(1080, 1920), rotate=90)
    plan = classify_group([upright, rotated])
    assert plan.mode == NORMALIZE
    assert "dimensions" in plan.differences


def test_fps_mismatch_normalizes():
    plan = classify_group([clip(fps=30.0), clip(fps=29.97)])
    assert plan.mode == NORMALIZE
    assert "frame rate" in plan.differences


def test_fps_compared_with_tolerance():
    assert classify_group([clip(fps=29.97), clip(fps=29.9700004)]).mode == PASSTHROUGH


def test_extension_mismatch_normalizes():
    plan = classify_group([clip(extension=".mp4"), clip(extension=".mts")])
    assert plan.mode == NORMALIZE
    assert "extension" in plan.differences


def test_video_codec_mismatch_normalizes():
    plan = classify_group([clip(video_codec="h264"), clip(video_codec="hevc")])
    assert plan.mode == NORMALIZE
    assert "video codec" in plan.differences


def test_audio_sample_rate_mismatch_normalizes():
    plan = classify_group([clip(audio_sample_rate=48000), clip(audio_sample_rate=44100)])
    assert plan.mode == NORMALIZE
    assert "audio sample rate" in plan.differences


def test_audio_layout_mismatch_normalizes():
    plan = classify_group([clip(audio_layout="stereo"), clip(audio_layout="mono")])
    assert plan.mode == NORMALIZE
    assert "audio channel layout" in plan.differences


def test_mixed_audio_presence_normalizes():
    silent = clip(audio_codec=None, audio_sample_rate=None, audio_layout=None)
    plan = classify_group([clip(), silent])
    assert plan.mode == NORMALIZE
    assert "audio codec" in plan.differences


def test_uniformly_silent_group_passes_through():
    silent = clip(audio_codec=None, audio_sample_rate=None, audio_layout=None)
    assert classify_group([silent, silent]).mode == PASSTHROUGH


def test_multiple_differences_are_all_reported():
    plan = classify_group([clip(), clip(display_size=(1280, 720), fps=60.0)])
    assert plan.mode == NORMALIZE
    assert "dimensions" in plan.differences
    assert "frame rate" in plan.differences
```

- [ ] **Step 2: Run to verify failure**

Run: `./env/bin/pytest tests/test_classify.py -v`
Expected: FAIL — `ImportError: cannot import name 'NORMALIZE'`.

- [ ] **Step 3: Implement**

Append to `probe.py`:

```python
PASSTHROUGH = "passthrough"
NORMALIZE = "normalize"


@dataclass(frozen=True)
class GroupPlan:
    mode: str
    differences: tuple[str, ...]


def fps_key(clip: ClipInfo) -> float:
    """Frame rates are floats; compare them rounded so 29.97 == 29.9700004."""
    return round(clip.fps, 3)


# Every property a `-c copy` concat depends on. Dimensions alone are not enough:
# two 1080p30 .mp4 clips can still be h264 vs hevc, or 44.1kHz vs 48kHz audio,
# and stream-copying those produces the same silent corruption.
_GATE = (
    ("dimensions", lambda c: c.display_size),
    ("frame rate", fps_key),
    ("extension", lambda c: c.extension),
    ("video codec", lambda c: c.video_codec),
    ("audio codec", lambda c: c.audio_codec),
    ("audio sample rate", lambda c: c.audio_sample_rate),
    ("audio channel layout", lambda c: c.audio_layout),
)


def classify_group(clips: list[ClipInfo]) -> GroupPlan:
    differences = tuple(
        label for label, extract in _GATE
        if len({extract(clip) for clip in clips}) > 1
    )
    mode = NORMALIZE if differences else PASSTHROUGH
    return GroupPlan(mode=mode, differences=differences)
```

- [ ] **Step 4: Run to verify passing**

Run: `./env/bin/pytest tests/test_classify.py -v`
Expected: 13 passed.

- [ ] **Step 5: Commit**

```bash
git add probe.py tests/test_classify.py
git commit -m "feat: classify groups as passthrough or normalize"
```

---

### Task 5: Target dimension menu construction

**Files:**
- Modify: `probe.py`
- Create: `tests/test_target_menu.py`

**Interfaces:**
- Consumes: `ClipInfo` from Task 2.
- Produces: `parse_dimension(text: str) -> tuple[int, int]` (raises `ValueError`); `@dataclass(frozen=True) class MenuEntry` with `dimension: tuple[int, int]`, `label: str`, `count: int | None`; `build_target_menu(clips: list[ClipInfo]) -> list[MenuEntry]`; `target_fps(clips: list[ClipInfo]) -> float`.

- [ ] **Step 1: Write the failing tests**

`tests/test_target_menu.py`:

```python
from __future__ import annotations

from pathlib import Path

import pytest

from probe import ClipInfo, build_target_menu, parse_dimension, target_fps


def clip(size, fps=30.0) -> ClipInfo:
    return ClipInfo(
        path=Path("/clips/a.mp4"), coded_size=size, display_size=size, rotate=0,
        fps=fps, duration=10.0, video_codec="h264", audio_codec="aac",
        audio_sample_rate=48000, audio_layout="stereo", extension=".mp4",
    )


@pytest.mark.parametrize("text,expected", [
    ("1920x1080", (1920, 1080)),
    ("  1080X1920 ", (1080, 1920)),
])
def test_parse_dimension_accepts_valid(text, expected):
    assert parse_dimension(text) == expected


@pytest.mark.parametrize("text", ["1920", "1920*1080", "axb", "1920x0", "-1x5", ""])
def test_parse_dimension_rejects_invalid(text):
    with pytest.raises(ValueError):
        parse_dimension(text)


def test_menu_orders_detected_by_count_descending():
    clips = [clip((1920, 1080))] * 12 + [clip((1080, 1920))] * 3
    menu = build_target_menu(clips)
    assert menu[0].dimension == (1920, 1080)
    assert menu[0].count == 12
    assert menu[1].dimension == (1080, 1920)
    assert menu[1].count == 3


def test_detected_count_ties_break_toward_larger_area():
    menu = build_target_menu([clip((1280, 720)), clip((3840, 2160))])
    assert menu[0].dimension == (3840, 2160)


def test_presets_follow_detected_and_are_deduped():
    clips = [clip((1920, 1080))] * 2
    menu = build_target_menu(clips)
    dimensions = [entry.dimension for entry in menu]
    assert dimensions.count((1920, 1080)) == 1
    assert dimensions[0] == (1920, 1080)
    assert (3840, 2160) in dimensions
    assert (1280, 720) in dimensions
    assert (1080, 1920) in dimensions


def test_preset_entries_have_no_count():
    menu = build_target_menu([clip((640, 360))])
    presets = [entry for entry in menu if entry.count is None]
    assert len(presets) == 4
    assert all(entry.label for entry in presets)


def test_target_fps_picks_most_common():
    clips = [clip((640, 360), fps=30.0)] * 3 + [clip((640, 360), fps=60.0)]
    assert target_fps(clips) == 30.0


def test_target_fps_ties_break_toward_higher():
    clips = [clip((640, 360), fps=30.0), clip((640, 360), fps=60.0)]
    assert target_fps(clips) == 60.0
```

- [ ] **Step 2: Run to verify failure**

Run: `./env/bin/pytest tests/test_target_menu.py -v`
Expected: FAIL — `ImportError: cannot import name 'parse_dimension'`.

- [ ] **Step 3: Implement**

Add `from collections import Counter` to `probe.py`'s imports, then append:

```python
PRESETS = (
    ((3840, 2160), "4K UHD"),
    ((1920, 1080), "1080p"),
    ((1280, 720), "HD"),
    ((1080, 1920), "1080p portrait"),
)

_DIMENSION_RE = re.compile(r"^\s*(\d+)\s*[xX]\s*(\d+)\s*$")


@dataclass(frozen=True)
class MenuEntry:
    dimension: tuple[int, int]
    label: str
    count: int | None   # clip count for detected entries, None for presets


def parse_dimension(text: str) -> tuple[int, int]:
    match = _DIMENSION_RE.match(text or "")
    if not match:
        raise ValueError(f"Expected dimensions as WxH (e.g. 1920x1080), got {text!r}")
    width, height = int(match.group(1)), int(match.group(2))
    if width <= 0 or height <= 0:
        raise ValueError(f"Dimensions must be positive, got {text!r}")
    return (width, height)


def build_target_menu(clips: list[ClipInfo]) -> list[MenuEntry]:
    """Detected dimensions first (most common wins, ties toward larger area),
    then presets with any already-detected dimension removed."""
    counts = Counter(clip.display_size for clip in clips)
    ordered = sorted(counts.items(), key=lambda item: (-item[1], -(item[0][0] * item[0][1])))
    menu = [
        MenuEntry(dimension=dimension, label=f"{dimension[0]}x{dimension[1]}", count=count)
        for dimension, count in ordered
    ]
    detected = set(counts)
    menu += [
        MenuEntry(dimension=dimension, label=f"{dimension[0]}x{dimension[1]} ({name})", count=None)
        for dimension, name in PRESETS
        if dimension not in detected
    ]
    return menu


def target_fps(clips: list[ClipInfo]) -> float:
    """Most common frame rate; ties break toward the higher rate."""
    counts = Counter(fps_key(clip) for clip in clips)
    return max(counts.items(), key=lambda item: (item[1], item[0]))[0]
```

- [ ] **Step 4: Run to verify passing**

Run: `./env/bin/pytest tests/test_target_menu.py -v`
Expected: 14 passed (the two `parse_dimension` tests are parametrized 2 and 6 ways).

- [ ] **Step 5: Commit**

```bash
git add probe.py tests/test_target_menu.py
git commit -m "feat: build target dimension menu and pick target frame rate"
```

---

### Task 6: Interactive target selection with reuse

**Files:**
- Modify: `probe.py`
- Create: `tests/test_select_target.py`

**Interfaces:**
- Consumes: `MenuEntry`, `build_target_menu`, `parse_dimension` from Task 5.
- Produces: `class TargetSelector` with `__init__(self, forced: tuple[int, int] | None = None, input_fn=input, output_fn=print)` and `select(self, label: str, clips: list[ClipInfo], remaining: int) -> tuple[int, int]`.

`remaining` is the number of *other* normalize groups still awaiting a target;
the reuse offer is only made when it is greater than zero.

- [ ] **Step 1: Write the failing tests**

`tests/test_select_target.py`:

```python
from __future__ import annotations

from pathlib import Path

import pytest

from probe import ClipInfo, TargetSelector


def clip(size) -> ClipInfo:
    return ClipInfo(
        path=Path("/clips/a.mp4"), coded_size=size, display_size=size, rotate=0,
        fps=30.0, duration=10.0, video_codec="h264", audio_codec="aac",
        audio_sample_rate=48000, audio_layout="stereo", extension=".mp4",
    )


def scripted(*answers):
    """Feed canned answers to input(); fail loudly on an unexpected extra prompt."""
    queue = list(answers)

    def _input(_prompt=""):
        if not queue:
            raise AssertionError("prompted more times than expected")
        return queue.pop(0)

    return _input, queue


MIXED = [clip((1920, 1080))] * 12 + [clip((1080, 1920))] * 3


def test_forced_target_never_prompts():
    selector = TargetSelector(forced=(1280, 720), input_fn=scripted()[0], output_fn=lambda *a: None)
    assert selector.select("2025-06-15", MIXED, remaining=2) == (1280, 720)


def test_bare_enter_accepts_default():
    input_fn, _ = scripted("", "n")
    selector = TargetSelector(input_fn=input_fn, output_fn=lambda *a: None)
    assert selector.select("2025-06-15", MIXED, remaining=1) == (1920, 1080)


def test_numeric_choice_selects_entry():
    input_fn, _ = scripted("2", "n")
    selector = TargetSelector(input_fn=input_fn, output_fn=lambda *a: None)
    assert selector.select("2025-06-15", MIXED, remaining=1) == (1080, 1920)


def test_invalid_choice_reprompts():
    input_fn, _ = scripted("99", "abc", "1", "n")
    selector = TargetSelector(input_fn=input_fn, output_fn=lambda *a: None)
    assert selector.select("2025-06-15", MIXED, remaining=1) == (1920, 1080)


def test_no_reuse_offer_when_nothing_remains():
    input_fn, queue = scripted("1")
    selector = TargetSelector(input_fn=input_fn, output_fn=lambda *a: None)
    assert selector.select("2025-06-15", MIXED, remaining=0) == (1920, 1080)
    assert queue == []


def test_accepting_reuse_skips_the_second_prompt():
    input_fn, _ = scripted("1", "y")
    selector = TargetSelector(input_fn=input_fn, output_fn=lambda *a: None)
    assert selector.select("2025-06-15", MIXED, remaining=1) == (1920, 1080)
    # Second group must not prompt at all; scripted() would raise if it did.
    assert selector.select("2025-06-16", MIXED, remaining=0) == (1920, 1080)


def test_reuse_defaults_to_yes_on_bare_enter():
    input_fn, _ = scripted("1", "")
    selector = TargetSelector(input_fn=input_fn, output_fn=lambda *a: None)
    selector.select("2025-06-15", MIXED, remaining=1)
    assert selector.select("2025-06-16", MIXED, remaining=0) == (1920, 1080)


def test_declining_reuse_prompts_again():
    input_fn, _ = scripted("1", "n", "2")
    selector = TargetSelector(input_fn=input_fn, output_fn=lambda *a: None)
    assert selector.select("2025-06-15", MIXED, remaining=1) == (1920, 1080)
    assert selector.select("2025-06-16", MIXED, remaining=0) == (1080, 1920)


def test_menu_is_printed_with_counts():
    lines = []
    input_fn, _ = scripted("1")
    TargetSelector(input_fn=input_fn, output_fn=lines.append).select("2025-06-15", MIXED, remaining=0)
    text = "\n".join(lines)
    assert "2025-06-15" in text
    assert "1920x1080" in text
    assert "12 clips" in text
    assert "most common" in text
```

- [ ] **Step 2: Run to verify failure**

Run: `./env/bin/pytest tests/test_select_target.py -v`
Expected: FAIL — `ImportError: cannot import name 'TargetSelector'`.

- [ ] **Step 3: Implement**

Append to `probe.py`:

```python
class TargetSelector:
    """Prompts for a target dimension, remembering a reused answer.

    `forced` short-circuits every prompt, which is how --target-dimension works.
    input_fn/output_fn are injected so the flow is testable without a terminal.
    """

    def __init__(self, forced=None, input_fn=input, output_fn=print):
        self._forced = forced
        self._input = input_fn
        self._output = output_fn
        self._reused = None

    def select(self, label: str, clips: list[ClipInfo], remaining: int) -> tuple[int, int]:
        if self._forced is not None:
            return self._forced
        if self._reused is not None:
            return self._reused

        menu = build_target_menu(clips)
        self._print_menu(label, menu)
        choice = self._ask_choice(menu)

        if remaining > 0 and self._ask_reuse(choice, remaining):
            self._reused = choice
        return choice

    def _print_menu(self, label, menu) -> None:
        self._output(f"\n[{label}] mixed dimensions:\n")
        self._output("  Detected:")
        for index, entry in enumerate(menu, 1):
            if entry.count is None:
                continue
            marker = "  [most common]" if index == 1 else ""
            self._output(f"   {index}. {entry.label}  ({entry.count} clips){marker}")
        self._output("\n  Presets:")
        for index, entry in enumerate(menu, 1):
            if entry.count is not None:
                continue
            self._output(f"   {index}. {entry.label}")

    def _ask_choice(self, menu) -> tuple[int, int]:
        while True:
            answer = self._input("\nChoose target [1]: ").strip()
            if not answer:
                return menu[0].dimension
            try:
                index = int(answer)
            except ValueError:
                self._output(f"  Not a number: {answer!r}")
                continue
            if 1 <= index <= len(menu):
                return menu[index - 1].dimension
            self._output(f"  Choose between 1 and {len(menu)}.")

    def _ask_reuse(self, choice, remaining: int) -> bool:
        plural = "group" if remaining == 1 else "groups"
        answer = self._input(
            f"  Apply {choice[0]}x{choice[1]} to the other {remaining} "
            f"non-uniform {plural} too? [Y/n]: "
        ).strip().lower()
        return answer in ("", "y", "yes")
```

- [ ] **Step 4: Run to verify passing**

Run: `./env/bin/pytest tests/test_select_target.py -v`
Expected: 9 passed.

- [ ] **Step 5: Commit**

```bash
git add probe.py tests/test_select_target.py
git commit -m "feat: add interactive target selection with reuse across groups"
```

---

### Task 7: Filtergraph and command construction

**Files:**
- Create: `merge.py`
- Create: `tests/test_merge_commands.py`

**Interfaces:**
- Consumes: `ClipInfo` from Task 2.
- Produces:
  - `build_filtergraph(clips, target, fps) -> tuple[str, list[float], bool]` returning `(graph, silent_durations, has_audio)`
  - `build_normalize_command(ffmpeg_exe, clips, target, fps, output_path, encoder="libx264", crf=18, bitrate="12M") -> list[str]`
  - `build_passthrough_command(ffmpeg_exe, list_path, output_path) -> list[str]`

- [ ] **Step 1: Write the failing tests**

`tests/test_merge_commands.py`:

```python
from __future__ import annotations

from pathlib import Path

from merge import build_filtergraph, build_normalize_command, build_passthrough_command
from probe import ClipInfo


def clip(name="a.mp4", size=(1920, 1080), audio=True, duration=10.0) -> ClipInfo:
    return ClipInfo(
        path=Path("/clips") / name, coded_size=size, display_size=size, rotate=0,
        fps=30.0, duration=duration, video_codec="h264",
        audio_codec="aac" if audio else None,
        audio_sample_rate=48000 if audio else None,
        audio_layout="stereo" if audio else None,
        extension=".mp4",
    )


def test_each_input_is_scaled_padded_and_fps_normalized():
    graph, _, _ = build_filtergraph([clip("a.mp4"), clip("b.mp4")], (1920, 1080), 30.0)
    assert ("[0:v]scale=1920:1080:force_original_aspect_ratio=decrease,"
            "pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30[v0]") in graph
    assert "[1:v]scale=1920:1080" in graph


def test_concat_joins_every_segment():
    graph, _, has_audio = build_filtergraph([clip(), clip(), clip()], (1280, 720), 30.0)
    assert "[v0][a0][v1][a1][v2][a2]concat=n=3:v=1:a=1[v][a]" in graph
    assert has_audio is True


def test_audio_is_resampled_and_reformatted():
    graph, _, _ = build_filtergraph([clip()], (1280, 720), 30.0)
    assert ("[0:a]aresample=48000,aformat=sample_fmts=fltp:"
            "channel_layouts=stereo[a0]") in graph


def test_silent_clip_gets_an_anullsrc_input():
    clips = [clip("a.mp4", audio=True), clip("b.mp4", audio=False, duration=4.5)]
    graph, silent_durations, has_audio = build_filtergraph(clips, (1280, 720), 30.0)
    assert has_audio is True
    assert silent_durations == [4.5]
    # Two real inputs occupy indices 0 and 1, so the silent input is index 2.
    assert "[0:a]aresample" in graph
    assert "[2:a]aresample" in graph
    assert "[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]" in graph


def test_group_with_no_audio_at_all_degrades_to_video_only():
    clips = [clip("a.mp4", audio=False), clip("b.mp4", audio=False)]
    graph, silent_durations, has_audio = build_filtergraph(clips, (1280, 720), 30.0)
    assert has_audio is False
    assert silent_durations == []
    assert "aresample" not in graph
    assert "[v0][v1]concat=n=2:v=1:a=0[v]" in graph


def test_fractional_fps_is_formatted_without_trailing_zeros():
    graph, _, _ = build_filtergraph([clip()], (1280, 720), 29.97)
    assert "fps=29.97[v0]" in graph


def test_normalize_command_shape():
    cmd = build_normalize_command("/ff", [clip("a.mp4"), clip("b.mp4")],
                                  (1920, 1080), 30.0, Path("/out/x.mp4"))
    assert cmd[0] == "/ff"
    assert cmd.count("-i") == 2
    assert "-filter_complex" in cmd
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    assert cmd[cmd.index("-crf") + 1] == "18"
    assert cmd[cmd.index("-pix_fmt") + 1] == "yuv420p"
    assert "-movflags" in cmd
    assert cmd[-1] == "/out/x.mp4"
    assert cmd[-2] == "-y"


def test_normalize_command_maps_audio_when_present():
    cmd = build_normalize_command("/ff", [clip()], (1920, 1080), 30.0, Path("/out/x.mp4"))
    assert "[a]" in cmd
    assert cmd[cmd.index("-c:a") + 1] == "aac"


def test_normalize_command_omits_audio_mapping_when_absent():
    cmd = build_normalize_command("/ff", [clip(audio=False)], (1920, 1080), 30.0,
                                  Path("/out/x.mp4"))
    assert "[a]" not in cmd
    assert "-c:a" not in cmd


def test_normalize_command_appends_anullsrc_inputs_after_real_ones():
    clips = [clip("a.mp4", audio=True), clip("b.mp4", audio=False, duration=4.5)]
    cmd = build_normalize_command("/ff", clips, (1920, 1080), 30.0, Path("/out/x.mp4"))
    assert "anullsrc=channel_layout=stereo:sample_rate=48000" in cmd
    assert cmd[cmd.index("-t") + 1] == "4.500"
    # The lavfi input must come after both real inputs to keep indices stable.
    assert cmd.index("/clips/b.mp4") < cmd.index("lavfi")


def test_videotoolbox_uses_bitrate_not_crf():
    cmd = build_normalize_command("/ff", [clip()], (1920, 1080), 30.0, Path("/out/x.mp4"),
                                  encoder="h264_videotoolbox", bitrate="20M")
    assert cmd[cmd.index("-c:v") + 1] == "h264_videotoolbox"
    assert cmd[cmd.index("-b:v") + 1] == "20M"
    assert "-crf" not in cmd


def test_passthrough_command_is_unchanged_stream_copy():
    cmd = build_passthrough_command("/ff", "/tmp/list.txt", Path("/out/x.mts"))
    assert cmd == ["/ff", "-f", "concat", "-safe", "0", "-i", "/tmp/list.txt",
                   "-c", "copy", "-y", "/out/x.mts"]
```

- [ ] **Step 2: Run to verify failure**

Run: `./env/bin/pytest tests/test_merge_commands.py -v`
Expected: collection error — `ModuleNotFoundError: No module named 'merge'`.

- [ ] **Step 3: Implement**

`merge.py`:

```python
from __future__ import annotations

from pathlib import Path

SILENT_SOURCE = "anullsrc=channel_layout=stereo:sample_rate=48000"


def _format_fps(fps: float) -> str:
    """30.0 -> '30', 29.97 -> '29.97'. ffmpeg accepts decimal fps values."""
    return f"{fps:g}"


def build_filtergraph(clips, target, fps):
    """Return (graph, silent_durations, has_audio).

    Every clip is scaled to fit inside `target`, centre-padded to fill it, given
    square pixels, and forced to `fps` -- so all segments meet the concat filter
    as raw frames with identical parameters. Rotation needs no filter here:
    ffmpeg 4.2.2 autorotates inside -filter_complex (verified).

    Clips with no audio get a silent anullsrc companion input so that every
    concat segment contributes the same number of streams. Those inputs are
    appended after all real inputs, so their indices start at len(clips).
    """
    width, height = target
    total = len(clips)
    parts = [
        f"[{index}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={_format_fps(fps)}[v{index}]"
        for index in range(total)
    ]

    has_audio = any(clip.audio_codec for clip in clips)
    silent_durations: list[float] = []

    if has_audio:
        next_input = total
        for index, clip in enumerate(clips):
            if clip.audio_codec:
                source = index
            else:
                source = next_input
                silent_durations.append(clip.duration)
                next_input += 1
            parts.append(
                f"[{source}:a]aresample=48000,"
                f"aformat=sample_fmts=fltp:channel_layouts=stereo[a{index}]"
            )
        segments = "".join(f"[v{i}][a{i}]" for i in range(total))
        parts.append(f"{segments}concat=n={total}:v=1:a=1[v][a]")
    else:
        segments = "".join(f"[v{i}]" for i in range(total))
        parts.append(f"{segments}concat=n={total}:v=1:a=0[v]")

    return ";".join(parts), silent_durations, has_audio


def build_normalize_command(ffmpeg_exe, clips, target, fps, output_path,
                            encoder="libx264", crf=18, bitrate="12M"):
    graph, silent_durations, has_audio = build_filtergraph(clips, target, fps)

    cmd = [ffmpeg_exe]
    for clip in clips:
        cmd += ["-i", str(clip.path)]
    for duration in silent_durations:
        cmd += ["-f", "lavfi", "-t", f"{duration:.3f}", "-i", SILENT_SOURCE]

    cmd += ["-filter_complex", graph, "-map", "[v]"]
    if has_audio:
        cmd += ["-map", "[a]", "-c:a", "aac", "-b:a", "192k"]

    cmd += ["-c:v", encoder, "-pix_fmt", "yuv420p"]
    if encoder == "libx264":
        cmd += ["-crf", str(crf), "-preset", "veryfast"]
    else:
        # h264_videotoolbox has no CRF mode.
        cmd += ["-b:v", bitrate]

    cmd += ["-movflags", "+faststart", "-y", str(output_path)]
    return cmd


def build_passthrough_command(ffmpeg_exe, list_path, output_path):
    """Today's stream copy, unchanged."""
    return [ffmpeg_exe, "-f", "concat", "-safe", "0", "-i", str(list_path),
            "-c", "copy", "-y", str(output_path)]
```

- [ ] **Step 4: Run to verify passing**

Run: `./env/bin/pytest tests/test_merge_commands.py -v`
Expected: 12 passed.

- [ ] **Step 5: Commit**

```bash
git add merge.py tests/test_merge_commands.py
git commit -m "feat: build concat-filter and stream-copy ffmpeg commands"
```

---

### Task 8: Merge execution

**Files:**
- Modify: `merge.py`
- Create: `tests/test_merge_run.py`

**Interfaces:**
- Consumes: `build_normalize_command`, `build_passthrough_command` from Task 7.
- Produces: `write_concat_list(clips) -> str` (returns a temp file path the caller must delete); `run_merge(cmd) -> bool`.

- [ ] **Step 1: Write the failing tests**

`tests/test_merge_run.py`:

```python
from __future__ import annotations

import os
from pathlib import Path

from merge import run_merge, write_concat_list
from probe import ClipInfo


def clip(path) -> ClipInfo:
    return ClipInfo(
        path=Path(path), coded_size=(640, 360), display_size=(640, 360), rotate=0,
        fps=30.0, duration=1.0, video_codec="h264", audio_codec="aac",
        audio_sample_rate=48000, audio_layout="stereo", extension=".mp4",
    )


def test_concat_list_uses_absolute_paths(tmp_path):
    real = tmp_path / "a.mp4"
    real.write_bytes(b"")
    list_path = write_concat_list([clip(real)])
    try:
        assert Path(list_path).read_text() == f"file '{real.absolute()}'\n"
    finally:
        os.remove(list_path)


def test_concat_list_escapes_single_quotes(tmp_path):
    weird = tmp_path / "it's here.mp4"
    weird.write_bytes(b"")
    list_path = write_concat_list([clip(weird)])
    try:
        assert "'\\''" in Path(list_path).read_text()
    finally:
        os.remove(list_path)


def test_run_merge_returns_true_on_success(ffmpeg_exe):
    assert run_merge([ffmpeg_exe, "-version"]) is True


def test_run_merge_returns_false_on_failure(ffmpeg_exe, capsys):
    assert run_merge([ffmpeg_exe, "-i", "/nonexistent/file.mp4", "-f", "null", "-"]) is False
    assert "failed" in capsys.readouterr().out.lower()
```

- [ ] **Step 2: Run to verify failure**

Run: `./env/bin/pytest tests/test_merge_run.py -v`
Expected: FAIL — `ImportError: cannot import name 'run_merge'`.

- [ ] **Step 3: Implement**

Add `import subprocess` and `import tempfile` to `merge.py`'s imports, then append:

```python
def write_concat_list(clips) -> str:
    """Write an ffmpeg concat demuxer list. Caller is responsible for deleting it."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as handle:
        for clip in clips:
            # The concat demuxer requires single quotes to be escaped.
            safe = str(Path(clip.path).absolute()).replace("'", "'\\''")
            handle.write(f"file '{safe}'\n")
        return handle.name


def run_merge(cmd) -> bool:
    """Run an ffmpeg command, returning True on success. Never raises."""
    try:
        subprocess.run(cmd, check=True)
        return True
    except subprocess.CalledProcessError as exc:
        print(f"  ffmpeg failed (exit {exc.returncode}).")
        return False
    except OSError as exc:
        print(f"  ffmpeg failed to start: {exc}")
        return False
```

- [ ] **Step 4: Run to verify passing**

Run: `./env/bin/pytest tests/test_merge_run.py -v`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add merge.py tests/test_merge_run.py
git commit -m "feat: add concat list writer and merge runner"
```

---

### Task 9: Wire it into main.py

**Files:**
- Modify: `main.py:28-39` (argparse), `main.py:151-211` (merge loop)
- Create: `tests/test_cli.py`

**Interfaces:**
- Consumes: everything from `probe.py` and `merge.py`.
- Produces: `build_parser() -> argparse.ArgumentParser` extracted from `main()` so flags are testable without running a merge.

Do **not** modify `get_creation_time`, file discovery, logical-date assignment,
date selection, or group construction (`main.py:17-149`).

- [ ] **Step 1: Write the failing tests**

`tests/test_cli.py`:

```python
from __future__ import annotations

import pytest

from main import build_parser


def test_defaults():
    args = build_parser().parse_args(["/clips"])
    assert args.target_dimension is None
    assert args.encoder == "libx264"
    assert args.crf == 18
    assert args.bitrate == "12M"


def test_target_dimension_is_parsed_to_a_tuple():
    args = build_parser().parse_args(["/clips", "--target-dimension", "1920x1080"])
    assert args.target_dimension == (1920, 1080)


def test_bad_target_dimension_exits():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["/clips", "--target-dimension", "huge"])


def test_encoder_choices_are_restricted():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["/clips", "--encoder", "nonsense"])


def test_videotoolbox_is_accepted():
    args = build_parser().parse_args(["/clips", "--encoder", "h264_videotoolbox"])
    assert args.encoder == "h264_videotoolbox"


def test_existing_flags_still_work():
    args = build_parser().parse_args(
        ["/clips", "-o", "./out", "-e", ".mts", "--proximity", "1800", "--dry-run"])
    assert args.output == "./out"
    assert args.extensions == [".mts"]
    assert args.proximity == 1800
    assert args.dry_run is True
```

- [ ] **Step 2: Run to verify failure**

Run: `./env/bin/pytest tests/test_cli.py -v`
Expected: FAIL — `ImportError: cannot import name 'build_parser'`.

- [ ] **Step 3: Extract the parser and add flags**

In `main.py`, add to the imports:

```python
import probe
import merge as merge_mod
```

`subprocess` and `tempfile` become unused once Step 6 moves that work into
`merge.py` — delete both import lines then, not now (Step 6 has not run yet).
`os`, `sys`, `argparse`, `Path`, `datetime`, and `imageio_ffmpeg` are all still
used and must stay.

Replace `main.py:29-39` (from `parser = argparse.ArgumentParser(...)` through
`args = parser.parse_args()`) with a call to a new module-level function:

```python
def _dimension_arg(text):
    try:
        return probe.parse_dimension(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc))


def build_parser():
    parser = argparse.ArgumentParser(description="Merge video files recorded on the same date.")
    parser.add_argument("directory", help="Path to the directory containing video files.")
    parser.add_argument("-o", "--output", default="./output", help="Directory for merged output files.")
    parser.add_argument("-e", "--extensions", nargs='+', default=DEFAULT_EXTENSIONS,
                        help="Restrict to specific extensions (e.g. .mts .mp4).")
    parser.add_argument("--proximity", type=int, default=3600,
                        help="Max gap in seconds between consecutive clips to still group them together. Default is 1 hour.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show grouping and planned merges without running ffmpeg.")
    parser.add_argument("--target-dimension", type=_dimension_arg, default=None, metavar="WxH",
                        help="Target dimension for non-uniform groups (e.g. 1920x1080). Skips prompting.")
    parser.add_argument("--encoder", choices=["libx264", "h264_videotoolbox"], default="libx264",
                        help="Video encoder used when normalizing. h264_videotoolbox uses Mac hardware encoding.")
    parser.add_argument("--crf", type=int, default=18,
                        help="Quality for libx264 (lower is better). Ignored by h264_videotoolbox.")
    parser.add_argument("--bitrate", default="12M",
                        help="Bitrate for h264_videotoolbox, which has no CRF mode. Ignored by libx264.")
    return parser
```

and inside `main()` use `args = build_parser().parse_args()`.

- [ ] **Step 4: Run the CLI tests**

Run: `./env/bin/pytest tests/test_cli.py -v`
Expected: 6 passed.

- [ ] **Step 5: Warn about mismatched quality flags**

Immediately after `args = build_parser().parse_args()` in `main()`:

```python
    if args.encoder == "h264_videotoolbox" and args.crf != 18:
        print("Warning: --crf has no effect with h264_videotoolbox; use --bitrate.")
    if args.encoder == "libx264" and args.bitrate != "12M":
        print("Warning: --bitrate has no effect with libx264; use --crf.")
```

- [ ] **Step 6: Replace the merge loop**

`ffmpeg_exe` is currently resolved only when not in dry-run (`main.py:153-159`).
Probing needs it in both modes, so hoist it. Replace the whole block from
`output_dir = Path(args.output)` through the end of the `for group in
groups_to_merge:` loop with:

```python
    output_dir = Path(args.output)
    if not args.dry_run:
        output_dir.mkdir(parents=True, exist_ok=True)

    try:
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        print(f"Error: could not locate ffmpeg via imageio-ffmpeg: {exc}")
        sys.exit(1)

    # --- Probe every clip up front ---
    def show_progress(index, total, path):
        print(f"\rProbing clips: {index}/{total}", end="", flush=True)

    probed = {}
    failed_groups = set()
    for group_index, group in enumerate(groups_to_merge):
        try:
            probed[group_index] = probe.probe_clips(
                [clip["path"] for clip in group], ffmpeg_exe, on_progress=show_progress)
        except probe.ProbeError as exc:
            failed_groups.add(group_index)
            print(f"\nSkipping group {group[0]['logical_date']}: {exc}")
    print()

    # --- Classify and resolve targets ---
    plans = {i: probe.classify_group(clips) for i, clips in probed.items()}
    normalize_indices = [i for i, plan in plans.items() if plan.mode == probe.NORMALIZE]

    selector = probe.TargetSelector(forced=args.target_dimension)
    targets = {}
    for position, group_index in enumerate(normalize_indices):
        group_date = groups_to_merge[group_index][0]["logical_date"]
        targets[group_index] = selector.select(
            group_date, probed[group_index],
            remaining=len(normalize_indices) - position - 1)

    date_group_counts = {}
    for group in groups_to_merge:
        group_date = group[0]["logical_date"]
        date_group_counts[group_date] = date_group_counts.get(group_date, 0) + 1

    date_current_index = {}

    for group_index, group in enumerate(groups_to_merge):
        if group_index in failed_groups:
            continue

        group_date = group[0]["logical_date"]
        clips = probed[group_index]
        plan = plans[group_index]
        normalizing = plan.mode == probe.NORMALIZE
        ext = ".mp4" if normalizing else group[0]["path"].suffix

        if date_group_counts[group_date] > 1:
            date_current_index[group_date] = date_current_index.get(group_date, 0) + 1
            output_filename = f"{group_date}_{date_current_index[group_date]:02d}{ext}"
        else:
            output_filename = f"{group_date}{ext}"

        output_path = output_dir / output_filename

        print(f"\nGroup: {group_date} (Output: {output_filename})")
        for source, info in zip(group, clips):
            clip_time = datetime.fromtimestamp(source['time']).strftime('%Y-%m-%d %H:%M:%S')
            print(f"  - {source['path']} ({info.display_size[0]}x{info.display_size[1]}, "
                  f"{info.fps:g}fps, Time: {clip_time})")

        # Report the plan first, so --dry-run can stop before any command is
        # built. Building a passthrough command needs a real temp concat list,
        # which a dry run must not create.
        if normalizing:
            target = targets[group_index]
            fps = probe.target_fps(clips)
            print(f"  Mismatched {', '.join(plan.differences)} "
                  f"-> re-encoding to {target[0]}x{target[1]} @ {fps:g}fps")
            for info in clips:
                if info.display_size != target:
                    print(f"    letterbox: {info.path.name} "
                          f"({info.display_size[0]}x{info.display_size[1]})")
        else:
            print("  Uniform -> stream copy (no re-encode)")

        if args.dry_run:
            continue

        if normalizing:
            list_path = None
            cmd = merge_mod.build_normalize_command(
                ffmpeg_exe, clips, target, fps, output_path,
                encoder=args.encoder, crf=args.crf, bitrate=args.bitrate)
        else:
            list_path = merge_mod.write_concat_list(clips)
            cmd = merge_mod.build_passthrough_command(ffmpeg_exe, list_path, output_path)

        try:
            print(f"Merging into {output_path}...")
            if merge_mod.run_merge(cmd):
                print("Merge complete.")
        finally:
            if list_path:
                os.remove(list_path)
```

- [ ] **Step 7: Verify the whole suite still passes**

Run: `./env/bin/pytest tests/ -v`
Expected: all tests pass — 72 total across Tasks 1-9
(3 + 7 + 4 + 13 + 14 + 9 + 12 + 4 + 6).

- [ ] **Step 8: Smoke-test the dry run by hand**

```bash
mkdir -p /tmp/vm_smoke
FF=$(./env/bin/python -c "import imageio_ffmpeg;print(imageio_ffmpeg.get_ffmpeg_exe())")
$FF -y -v error -f lavfi -i testsrc=size=640x360:rate=30:duration=1 -f lavfi -i sine=duration=1 -c:v libx264 -pix_fmt yuv420p -c:a aac /tmp/vm_smoke/a.mp4
$FF -y -v error -f lavfi -i testsrc=size=360x640:rate=30:duration=1 -f lavfi -i sine=duration=1 -c:v libx264 -pix_fmt yuv420p -c:a aac /tmp/vm_smoke/b.mp4
./env/bin/python main.py /tmp/vm_smoke --dry-run
```

Expected: prompts for a target dimension listing `640x360 (1 clips)` and
`360x640 (1 clips)`, then reports the group would be re-encoded. No files written.

- [ ] **Step 9: Commit**

```bash
git add main.py tests/test_cli.py
git commit -m "feat: probe, classify, and normalize groups in the merge loop"
```

---

### Task 10: End-to-end integration tests

**Files:**
- Create: `tests/test_integration.py`

**Interfaces:**
- Consumes: `make_clip` (Task 1), `probe_clips`/`classify_group`/`target_fps` (Tasks 3-5), `build_normalize_command`/`build_passthrough_command`/`write_concat_list`/`run_merge` (Tasks 7-8).
- Produces: nothing consumed by later tasks.

- [ ] **Step 1: Write the tests**

`tests/test_integration.py`:

```python
from __future__ import annotations

import os
import subprocess

import numpy as np
import pytest

from merge import (build_normalize_command, build_passthrough_command,
                   run_merge, write_concat_list)
from probe import NORMALIZE, PASSTHROUGH, classify_group, probe_clip, probe_clips, target_fps


def read_first_frame(ffmpeg_exe, path, width, height):
    """Decode one frame to a raw RGB numpy array of shape (height, width, 3)."""
    completed = subprocess.run(
        [ffmpeg_exe, "-v", "error", "-i", str(path), "-frames:v", "1",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, check=True,
    )
    return np.frombuffer(completed.stdout, dtype=np.uint8).reshape(height, width, 3)


def test_mixed_dimensions_merge_to_target(make_clip, ffmpeg_exe, tmp_path):
    clips = probe_clips([
        make_clip("land.mp4", size="640x360"),
        make_clip("port.mp4", size="360x640"),
    ], ffmpeg_exe)
    assert classify_group(clips).mode == NORMALIZE

    output = tmp_path / "merged.mp4"
    assert run_merge(build_normalize_command(
        ffmpeg_exe, clips, (640, 360), target_fps(clips), output))

    result = probe_clip(output, ffmpeg_exe)
    assert result.display_size == (640, 360)
    assert result.duration == pytest.approx(2.0, abs=0.15)
    assert result.audio_codec == "aac"


def test_portrait_clip_is_pillarboxed_not_cropped(make_clip, ffmpeg_exe, tmp_path):
    """A 360x640 clip in a 640x360 box scales to 202x360, leaving black sides."""
    clips = probe_clips([make_clip("port.mp4", size="360x640")], ffmpeg_exe)
    output = tmp_path / "padded.mp4"
    assert run_merge(build_normalize_command(ffmpeg_exe, clips, (640, 360), 30.0, output))

    frame = read_first_frame(ffmpeg_exe, output, 640, 360)
    assert frame[180, 2].max() < 16, "left edge should be black padding"
    assert frame[180, 637].max() < 16, "right edge should be black padding"
    assert frame[180, 320].max() > 32, "centre should carry picture"


def test_rotation_tagged_clip_is_normalized_upright(make_clip, ffmpeg_exe, tmp_path):
    """Coded 640x360 + rotate=90 must be treated as 360x640 and pillarboxed."""
    rotated = make_clip("rot.mp4", size="640x360", rotate=90)
    info = probe_clip(rotated, ffmpeg_exe)
    assert info.coded_size == (640, 360)
    assert info.display_size == (360, 640)

    output = tmp_path / "upright.mp4"
    assert run_merge(build_normalize_command(ffmpeg_exe, [info], (640, 360), 30.0, output))

    frame = read_first_frame(ffmpeg_exe, output, 640, 360)
    assert frame[180, 2].max() < 16, "rotation was ignored; frame filled the box"


def test_mixed_frame_rates_are_normalized(make_clip, ffmpeg_exe, tmp_path):
    clips = probe_clips([
        make_clip("a.mp4", size="320x240", rate="30"),
        make_clip("b.mp4", size="320x240", rate="15"),
    ], ffmpeg_exe)
    plan = classify_group(clips)
    assert plan.mode == NORMALIZE
    assert "frame rate" in plan.differences

    output = tmp_path / "fps.mp4"
    assert run_merge(build_normalize_command(ffmpeg_exe, clips, (320, 240), 30.0, output))
    assert probe_clip(output, ffmpeg_exe).fps == pytest.approx(30.0, abs=0.1)


def test_mixed_audio_presence_merges_with_silence(make_clip, ffmpeg_exe, tmp_path):
    clips = probe_clips([
        make_clip("loud.mp4", size="320x240", audio=True),
        make_clip("mute.mp4", size="320x240", audio=False),
    ], ffmpeg_exe)
    output = tmp_path / "mixed_audio.mp4"
    assert run_merge(build_normalize_command(ffmpeg_exe, clips, (320, 240), 30.0, output))

    result = probe_clip(output, ffmpeg_exe)
    assert result.audio_codec == "aac"
    assert result.duration == pytest.approx(2.0, abs=0.15)


def test_uniform_group_takes_passthrough_and_merges(make_clip, ffmpeg_exe, tmp_path):
    clips = probe_clips([
        make_clip("a.mp4", size="320x240"),
        make_clip("b.mp4", size="320x240", freq=880),
    ], ffmpeg_exe)
    assert classify_group(clips).mode == PASSTHROUGH

    output = tmp_path / "copied.mp4"
    list_path = write_concat_list(clips)
    try:
        cmd = build_passthrough_command(ffmpeg_exe, list_path, output)
        assert cmd[cmd.index("-c") + 1] == "copy"
        assert run_merge(cmd)
    finally:
        os.remove(list_path)

    result = probe_clip(output, ffmpeg_exe)
    assert result.display_size == (320, 240)
    assert result.duration == pytest.approx(2.0, abs=0.15)
```

- [ ] **Step 2: Run them**

Run: `./env/bin/pytest tests/test_integration.py -v`
Expected: 6 passed. These invoke real encodes and take noticeably longer than
the unit tests.

- [ ] **Step 3: Run the full suite**

Run: `./env/bin/pytest tests/ -v`
Expected: all pass.

- [ ] **Step 4: Commit**

```bash
git add tests/test_integration.py
git commit -m "test: add end-to-end normalization and passthrough coverage"
```

---

### Task 11: Documentation

**Files:**
- Modify: `README.md`

**Interfaces:**
- Consumes: the finished CLI from Task 9.
- Produces: nothing.

- [ ] **Step 1: Fix the Python version claim**

`README.md:17` says Python 3.10+. The venv is 3.8.8 and the code targets 3.8.
Change that row to `| Python | 3.8+ |`.

- [ ] **Step 2: Add the new flags to the options table**

Insert after the `--dry-run` row in the options table (`README.md:63`):

```markdown
| `--target-dimension`    | *(prompt)*   | Target `WxH` for non-uniform groups (e.g. `1920x1080`). Skips prompting.                              |
| `--encoder`             | `libx264`    | `libx264` or `h264_videotoolbox` (Mac hardware encoding — faster, some quality cost).                |
| `--crf`                 | `18`         | Quality for `libx264`; lower is better. Ignored by `h264_videotoolbox`.                              |
| `--bitrate`             | `12M`        | Bitrate for `h264_videotoolbox`, which has no CRF mode. Ignored by `libx264`.                        |
```

- [ ] **Step 3: Add the explanatory section**

Insert immediately before the `## Output` section:

````markdown
## Handling Mixed Dimensions

Before merging, every clip in a group is probed and the group is classified.

**Passthrough** — every clip agrees on display dimensions, frame rate, file
extension, video codec, and audio codec/sample rate/channel layout. The group is
stream-copied exactly as before: fast, lossless, source extension preserved.

**Normalize** — anything disagrees. The group is re-encoded through a single
filter graph that letterboxes each clip into a chosen target dimension and
normalizes frame rate. Output is always `.mp4`.

### Why non-uniform groups must be re-encoded

A stream copy moves compressed bytes without decoding them. Concatenating that
way writes **one** H.264 SPS header — taken from the first clip — and appends
every clip's packets behind it. A decoder set up for 1920×1080 that is then
handed 1080×1920 packets does not error; it misinterprets them, which is what
produces garbled output. The only fix is to decode to raw pixels, resize, and
encode once.

That gate checks codecs and audio parameters too, not just dimensions, because
those are equally part of what a stream copy assumes.

### Rotation

Portrait clips from phones and camcorders are commonly stored as 1920×1080 with
a `rotate: 90` tag. Their *coded* size matches a landscape clip exactly, so
VideoMerger compares **display** dimensions with rotation applied — otherwise
such a group would look uniform and still merge incorrectly.

### Choosing a target

For each non-uniform group you are offered the dimensions actually detected in
that group (most common first) plus common presets. After the first choice, you
can apply the same target to the remaining non-uniform groups.

Clips are **letterboxed**, never cropped: each is scaled down until it fits
entirely inside the target and centred, with black bars filling the remainder.
Nothing is lost, but portrait clips in a landscape target get wide black sides.

Re-encoding is much slower than stream copying and incurs some generation loss,
since already-correct clips get recompressed too. Use
`--encoder h264_videotoolbox` for hardware-accelerated encoding on a Mac.
````

- [ ] **Step 4: Remove the stray duplicate heading**

`README.md` ends with a duplicated `# VideoMerger` line after `## License`
(`README.md:131`). Delete it.

- [ ] **Step 5: Verify**

Run: `./env/bin/pytest tests/ -q && ./env/bin/python main.py --help`
Expected: all tests pass; help text lists `--target-dimension`, `--encoder`,
`--crf`, `--bitrate`.

- [ ] **Step 6: Commit**

```bash
git add README.md
git commit -m "docs: document dimension normalization and new flags"
```
