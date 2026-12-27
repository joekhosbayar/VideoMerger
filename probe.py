from __future__ import annotations

import hashlib
import re
import subprocess
from collections import Counter
from dataclasses import dataclass, replace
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
    decoder: str = ""  # fingerprint of the decoder setup, see decoder_setup()
    bit_depth: int = 8


_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")
_VIDEO_LINE_RE = re.compile(r"^\s*Stream #\d+:\d+.*?: Video:\s*(.+)$", re.MULTILINE)
_AUDIO_LINE_RE = re.compile(r"^\s*Stream #\d+:\d+.*?: Audio:\s*(.+)$", re.MULTILINE)
_CODEC_RE = re.compile(r"^([A-Za-z0-9_]+)")
# Requires a ", " delimiter before the dimensions so the hexadecimal fourcc in
# "(avc1 / 0x31637661)" cannot be misread as 0 x 31637661.
_SIZE_RE = re.compile(r",\s(\d{2,5})x(\d{2,5})(?=[\s,\[]|$)")
_DEPTH_RE = re.compile(r"\b(?:yuv|gbr|gray)\w*?p?(9|10|12|14|16)(?:le|be)\b")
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
    depth_match = _DEPTH_RE.search(video_line)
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
        bit_depth=int(depth_match.group(1)) if depth_match else 8,
    )


# These containers keep one decoder setup for the whole video. Transport streams
# (.mts) repeat it as they go, so they can change setup between clips.
ONE_SETUP = {".mp4", ".mov", ".m4v", ".3gp", ".3g2", ".mkv", ".f4v"}
_SETUP_UNITS = {"h264": ("h264_mp4toannexb", "7|8"), "hevc": ("hevc_mp4toannexb", "32|33|34")}


def decoder_setup(info: ClipInfo, ffmpeg_exe: str) -> str:
    """Fingerprint of what a player needs to decode this clip (bit depth and so on).

    Clips with different setups can be joined without an error, but everything
    after the first change is unplayable.
    """
    units = _SETUP_UNITS.get(info.video_codec)
    if not units or info.extension not in ONE_SETUP:
        return ""
    cmd = [ffmpeg_exe, "-v", "error", "-i", str(Path(info.path).absolute()), "-map", "0:v:0",
           "-c", "copy", "-frames:v", "1",
           "-bsf:v", f"{units[0]},filter_units=pass_types={units[1]}", "-f", info.video_codec, "-"]
    done = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True)
    if done.returncode != 0 or not done.stdout:
        # Unknown setup: never join it with anything else.
        return f"unknown {info.path}"
    return hashlib.sha256(done.stdout).hexdigest()


def probe_clip(path: Path, ffmpeg_exe: str) -> ClipInfo:
    """Read one clip's metadata.

    `ffmpeg -i` with no output file always exits non-zero and writes its report
    to stderr, so the return code is deliberately ignored.
    """
    try:
        completed = subprocess.run(
            [ffmpeg_exe, "-i", str(Path(path).absolute())],
            capture_output=True, text=True, stdin=subprocess.DEVNULL
        )
    except OSError as exc:
        raise ProbeError(f"Could not run ffmpeg on {path}: {exc}") from exc
    info = parse_ffmpeg_stderr(completed.stderr, Path(path))
    return replace(info, decoder=decoder_setup(info, ffmpeg_exe))


def probe_clips(paths, ffmpeg_exe: str, on_progress=None) -> list[ClipInfo]:
    """Probe clips in order. on_progress(index, total, path) is called per clip."""
    paths = list(paths)
    infos = []
    for index, path in enumerate(paths, 1):
        if on_progress:
            on_progress(index, len(paths), path)
        infos.append(probe_clip(path, ffmpeg_exe))
    return infos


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
    # Same display size can still be stored sideways or upside down.
    ("rotation", lambda c: c.rotate),
    ("frame rate", fps_key),
    ("extension", lambda c: c.extension),
    ("video codec", lambda c: c.video_codec),
    ("video encoding", lambda c: c.decoder),
    ("audio codec", lambda c: c.audio_codec),
    ("audio sample rate", lambda c: c.audio_sample_rate),
    ("audio channel layout", lambda c: c.audio_layout),
)


def format_key(clip: ClipInfo) -> tuple:
    return tuple(extract(clip) for _, extract in _GATE)


def split_by_format(items, info=lambda item: item) -> list:
    """Items whose clips share a format, in order, so each set joins losslessly."""
    sets = {}
    for item in items:
        sets.setdefault(format_key(info(item)), []).append(item)
    return list(sets.values())


def classify_group(clips: list[ClipInfo]) -> GroupPlan:
    differences = tuple(
        label for label, extract in _GATE
        if len({extract(clip) for clip in clips}) > 1
    )
    mode = NORMALIZE if differences else PASSTHROUGH
    return GroupPlan(mode=mode, differences=differences)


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


class TargetSelector:
    """Prompts for a target dimension, remembering a reused answer.

    `forced` short-circuits every prompt, which is how --target-dimension works.
    input_fn/output_fn are injected so the flow is testable without a terminal.
    """

    def __init__(self, forced: tuple[int, int] | None = None, input_fn=input, output_fn=print):
        self._forced = forced
        self._input = input_fn
        self._output = output_fn
        self._reused: tuple[int, int] | None = None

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

    def _print_menu(self, label: str, menu: list[MenuEntry]) -> None:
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

    def _ask_choice(self, menu: list[MenuEntry]) -> tuple[int, int]:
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

    def _ask_reuse(self, choice: tuple[int, int], remaining: int) -> bool:
        plural = "group" if remaining == 1 else "groups"
        answer = self._input(
            f"  Apply {choice[0]}x{choice[1]} to the other {remaining} "
            f"non-uniform {plural} too? [Y/n]: "
        ).strip().lower()
        return answer in ("", "y", "yes")




