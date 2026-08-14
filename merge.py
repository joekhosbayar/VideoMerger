from __future__ import annotations

import subprocess
import tempfile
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


def build_normalize_command(
    ffmpeg_exe,
    clips,
    target,
    fps,
    output_path,
    encoder="libx264",
    crf=18,
    bitrate="12M",
):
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
