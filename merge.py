from __future__ import annotations

import os
import subprocess
import tempfile
import threading
from collections import deque
from pathlib import Path

SILENT_SOURCE = "anullsrc=channel_layout=stereo:sample_rate=48000"


class MergeCancelled(Exception):
    """Raised by the runners when the caller's cancel event is set."""


def _format_fps(fps: float) -> str:
    """30.0 -> '30', 29.97 -> '29.97'. ffmpeg accepts decimal fps values."""
    return f"{fps:g}"


def build_passthrough_command(ffmpeg_exe, list_path, output_path):
    """Today's stream copy, unchanged."""
    return [
        ffmpeg_exe,
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(list_path),
        "-c",
        "copy",
        "-y",
        str(output_path),
    ]


def write_concat_list(clips) -> str:
    """Write an ffmpeg concat demuxer list. Caller is responsible for deleting it."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as handle:
        for clip in clips:
            # The concat demuxer requires single quotes to be escaped.
            safe = str(Path(clip.path if isinstance(clip, dict) else getattr(clip, 'path', clip)).absolute()).replace("'", "'\\''")
            handle.write(f"file '{safe}'\n")
        return handle.name


def _remove_quietly(path) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _output_of(cmd):
    """Our commands always end in `-y <output>`; anything else has no output file."""
    return cmd[-1] if len(cmd) >= 2 and cmd[-2] == "-y" else None


def run_merge(cmd, on_time=None, cancel=None, log=print) -> bool:
    """Run an ffmpeg command, returning True on success.

    on_time(seconds) receives ffmpeg's output position as it encodes.
    cancel is an optional threading.Event; when set, ffmpeg is killed, any
    partial output file is deleted, and MergeCancelled is raised. Apart from
    cancellation this never raises.
    """
    run_cmd = list(cmd)
    if on_time is not None:
        # Machine-readable progress on stdout; global option, so it goes first.
        run_cmd[1:1] = ["-progress", "pipe:1", "-nostats"]

    try:
        proc = subprocess.Popen(
            run_cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, errors="replace",
        )
    except OSError as exc:
        log(f"  ffmpeg failed to start: {exc}")
        return False

    # Drain stderr on a thread so a chatty ffmpeg can never block on a full pipe.
    stderr_tail = deque(maxlen=40)

    def drain_stderr():
        for line in proc.stderr:
            stderr_tail.append(line.rstrip())

    stderr_thread = threading.Thread(target=drain_stderr, daemon=True)
    stderr_thread.start()

    watcher = None
    if cancel is not None:
        def watch():
            while proc.poll() is None:
                if cancel.wait(0.2):
                    proc.kill()
                    return
        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()

    for line in proc.stdout:
        if on_time is None:
            continue
        key, _, value = line.strip().partition("=")
        # ffmpeg 4.x reports out_time_ms in microseconds (historical misnomer).
        if key in ("out_time_us", "out_time_ms") and value.lstrip("-").isdigit():
            on_time(max(0, int(value)) / 1_000_000)

    returncode = proc.wait()
    stderr_thread.join(timeout=2)
    if watcher is not None:
        watcher.join(timeout=2)

    output = _output_of(cmd)
    if cancel is not None and cancel.is_set():
        if output:
            _remove_quietly(output)
        raise MergeCancelled()

    if returncode != 0:
        log(f"  ffmpeg failed (exit {returncode}).")
        details = [line for line in stderr_tail if line.strip()][-5:]
        if details:
            log(f"  Error details: {details}")
        if output:
            _remove_quietly(output)  # never leave a truncated, playable-looking file
        return False
    return True


def build_normalize_clip_command(ffmpeg_exe, clip, target, fps, output, has_audio,
                                 encoder="libx264", crf=18, bitrate="12M"):
    """Re-encode one clip to the target box, frame rate, and audio format."""
    width, height = target
    cmd = [ffmpeg_exe, "-i", str(clip.path)]

    if has_audio and not clip.audio_codec:
        cmd += ["-f", "lavfi", "-t", f"{clip.duration:.3f}", "-i", SILENT_SOURCE]

    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={_format_fps(fps)}"
    )
    cmd += ["-map", "0:v:0", "-vf", vf]

    if has_audio:
        cmd += ["-map", "0:a:0" if clip.audio_codec else "1:a:0"]
        cmd += ["-c:a", "aac", "-b:a", "192k",
                "-af", "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"]

    cmd += ["-c:v", encoder, "-pix_fmt", "yuv420p"]
    if encoder == "libx264":
        cmd += ["-crf", str(crf), "-preset", "veryfast"]
    else:
        cmd += ["-b:v", bitrate]

    cmd += ["-r", _format_fps(fps), "-y", str(output)]
    return cmd


def run_passthrough_merge(ffmpeg_exe, clips, output_path, on_progress=None,
                          cancel=None, log=print) -> bool:
    """Stream-copy concat. on_progress(fraction) is called as it runs."""
    total = sum(clip.duration for clip in clips) or 1.0
    on_time = (lambda t: on_progress(min(t / total, 1.0))) if on_progress else None
    list_path = write_concat_list(clips)
    try:
        cmd = build_passthrough_command(ffmpeg_exe, list_path, output_path)
        return run_merge(cmd, on_time=on_time, cancel=cancel, log=log)
    finally:
        _remove_quietly(list_path)


def run_normalize_merge(
    ffmpeg_exe,
    clips,
    target,
    fps,
    output_path,
    encoder="libx264",
    crf=18,
    bitrate="12M",
    on_progress=None,
    on_clip=None,
    cancel=None,
    log=print,
) -> bool:
    """Normalize clips individually to a temporary directory, then stream-copy concat.

    on_progress(fraction) reports overall progress (re-encoding is weighted as
    95% of the work). on_clip(index, total, clip) fires as each clip starts.
    """
    has_audio = any(clip.audio_codec for clip in clips)
    output_path = Path(output_path)
    total = sum(clip.duration for clip in clips) or 1.0
    done = 0.0

    def report(fraction):
        if on_progress:
            on_progress(min(max(fraction, 0.0), 1.0))

    with tempfile.TemporaryDirectory(dir=output_path.parent, prefix=".videomerger-") as tmpdir:
        tmp_dir_path = Path(tmpdir)
        temp_clips = []

        for index, clip in enumerate(clips):
            if cancel is not None and cancel.is_set():
                raise MergeCancelled()
            tmp_clip = tmp_dir_path / f"tmp_{index:04d}.mp4"
            cmd = build_normalize_clip_command(
                ffmpeg_exe, clip, target, fps, tmp_clip, has_audio,
                encoder=encoder, crf=crf, bitrate=bitrate)

            if on_clip:
                on_clip(index, len(clips), clip)
            log(f"  Normalizing clip {index+1}/{len(clips)}: {clip.path.name}...")
            base = done
            on_time = (lambda t, base=base, d=clip.duration:
                       report(0.95 * (base + min(t, d)) / total)) if on_progress else None
            if not run_merge(cmd, on_time=on_time, cancel=cancel, log=log):
                log(f"  Failed to normalize {clip.path.name}")
                return False
            done += clip.duration
            report(0.95 * done / total)
            temp_clips.append(tmp_clip)

        list_path = write_concat_list(temp_clips)
        try:
            log(f"  Concatenating {len(clips)} normalized clips...")
            concat_cmd = build_passthrough_command(ffmpeg_exe, list_path, output_path)
            # Add movflags faststart to final output
            concat_cmd = concat_cmd[:-2] + ["-movflags", "+faststart", "-y", str(output_path)]
            on_time = (lambda t: report(0.95 + 0.05 * min(t / total, 1.0))) if on_progress else None
            ok = run_merge(concat_cmd, on_time=on_time, cancel=cancel, log=log)
            if ok:
                report(1.0)
            return ok
        finally:
            _remove_quietly(list_path)
