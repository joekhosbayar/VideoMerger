"""Joining clips safely, shared by main.py, app.py, and import_card.py.

A join can succeed as far as ffmpeg is concerned and still be unplayable, so a
result only takes its final name after it has been checked.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import merge
import probe

COPY_CHUNK = 8 * 1024 * 1024


class JoinProblem(Exception):
    """The joined video is not a faithful, playable copy of its clips."""


# Joining MP4 clips repeats each clip's decoder headers inside the stream. Those
# header units (not picture data) are left out so the comparison is like for like.
_HEADER_UNITS = {"h264": "7|8|9", "hevc": "32|33|34|35"}

# Containers whose stored frames are known to survive a stream copy unchanged.
_FRAME_CHECKED = {".mp4", ".mov", ".m4v", ".mts", ".m2ts"}


def packet_hashes(path, ffmpeg_exe) -> dict:
    """Stream kind -> list of (size, checksum) for every stored frame."""
    cmd = [ffmpeg_exe, "-v", "error", "-i", str(path), "-c", "copy"]
    units = _HEADER_UNITS.get(probe.probe_clip(path, ffmpeg_exe).video_codec)
    if units:
        cmd += ["-bsf:v", f"filter_units=remove_types={units}"]
    cmd += ["-f", "framemd5", "-"]
    done = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          errors="replace")
    if done.returncode != 0:
        raise JoinProblem(f"{Path(path).name} could not be checked: {done.stderr.strip()[-300:]}")
    kinds, frames = {}, {}
    for line in done.stdout.splitlines():
        if line.startswith("#media_type"):
            number, kind = line.split(" ", 1)[1].split(":")
            kinds[number.strip()] = kind.strip()
        elif line and not line.startswith("#"):
            cells = [c.strip() for c in line.split(",")]
            frames.setdefault(kinds[cells[0]], []).append((cells[4], cells[5]))
    return frames


def _stop_if(cancel):
    if cancel is not None and cancel.is_set():
        raise merge.MergeCancelled()


def check_join(sources, joined, ffmpeg_exe, cancel=None):
    """Prove that every frame of every clip is in the joined file, in order."""
    expected = {}
    for source in sources:
        _stop_if(cancel)
        for kind, frames in packet_hashes(source, ffmpeg_exe).items():
            expected.setdefault(kind, []).extend(frames)
    _stop_if(cancel)
    actual = packet_hashes(joined, ffmpeg_exe)
    for kind in ("video", "audio"):
        want, got = expected.get(kind, []), actual.get(kind, [])
        if want != got:
            raise JoinProblem(f"The joined video does not match its clips ({kind}: expected "
                              f"{len(want)} pieces, found {len(got)}).")


def _plays_at(path, seconds, ffmpeg_exe) -> bool:
    cmd = [ffmpeg_exe, "-v", "error", "-ss", f"{seconds:.3f}", "-i", str(path),
           "-map", "0:v:0", "-frames:v", "5", "-f", "framemd5", "-"]
    done = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          errors="replace")
    frames = [x for x in done.stdout.splitlines() if x and not x.startswith("#")]
    return done.returncode == 0 and not done.stderr.strip() and bool(frames)


def check_playback(infos, joined, ffmpeg_exe, cancel=None):
    """Decode a moment from every clip inside the joined file.

    check_join proves the data is all there; this proves a player can use it.
    A moment that is already damaged in the original clip is not held against
    the join.
    """
    if Path(joined).suffix.lower() not in probe.ONE_SETUP:
        return
    start = 0.0
    for info in infos:
        _stop_if(cancel)
        middle = info.duration / 2
        if not _plays_at(joined, start + middle, ffmpeg_exe) and _plays_at(info.path, middle, ffmpeg_exe):
            raise JoinProblem(f"The joined video does not play correctly at {info.path.name}.")
        start += info.duration


def _copy(source, target, on_progress, cancel):
    total, done = os.path.getsize(source) or 1, 0
    with open(source, "rb") as reader, open(target, "wb") as writer:
        for chunk in iter(lambda: reader.read(COPY_CHUNK), b""):
            _stop_if(cancel)
            writer.write(chunk)
            done += len(chunk)
            if on_progress:
                on_progress(done / total)
    if done != os.path.getsize(source):
        raise JoinProblem(f"{Path(source).name} did not copy completely.")


def save(ffmpeg_exe, clips, output_path, target=None, fps=None, on_progress=None,
         on_clip=None, on_check=None, cancel=None, log=print, **encoding) -> bool:
    """Write one checked output file. Returns False, after logging why, on failure.

    With `target` the clips are re-encoded to that size. Without it they must
    share one format and are joined without re-encoding; a lone clip is copied.
    An existing output_path is only replaced once the new file passes.
    """
    output_path = Path(output_path)
    partial = output_path.with_name(f".videomerger-partial-{output_path.name}")
    try:
        if target is None and len({probe.format_key(c) for c in clips}) > 1:
            raise JoinProblem("These clips have different formats and can't be joined as they are.")
        if target is not None:
            ok = merge.run_normalize_merge(ffmpeg_exe, clips, target, fps, partial,
                                           on_progress=on_progress, on_clip=on_clip,
                                           cancel=cancel, log=log, **encoding)
        elif len(clips) > 1:
            ok = merge.run_passthrough_merge(ffmpeg_exe, clips, partial, on_progress=on_progress,
                                             cancel=cancel, log=log)
        else:
            _copy(clips[0].path, partial, on_progress, cancel)
            ok = True
        if not ok:
            return False
        if on_check:
            on_check()
        if target is None and len(clips) > 1 and output_path.suffix.lower() in _FRAME_CHECKED:
            check_join([c.path for c in clips], partial, ffmpeg_exe, cancel)
        if target is not None or len(clips) > 1:
            check_playback(clips, partial, ffmpeg_exe, cancel)
        _stop_if(cancel)
        os.replace(partial, output_path)
        return True
    except (JoinProblem, probe.ProbeError, OSError) as exc:
        log(f"  Failed: {exc}")
        return False
    finally:
        try:
            partial.unlink()
        except OSError:
            pass
