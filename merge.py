from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

SILENT_SOURCE = "anullsrc=channel_layout=stereo:sample_rate=48000"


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


def run_merge(cmd) -> bool:
    """Run an ffmpeg command, returning True on success. Never raises."""
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        return True
    except subprocess.CalledProcessError as exc:
        print(f"  ffmpeg failed (exit {exc.returncode}).")
        if exc.stderr:
            print(f"  Error details: {exc.stderr.strip().split(chr(10))[-5:]}")
        return False
    except OSError as exc:
        print(f"  ffmpeg failed to start: {exc}")
        return False


def run_normalize_merge(
    ffmpeg_exe,
    clips,
    target,
    fps,
    output_path,
    encoder="libx264",
    crf=18,
    bitrate="12M",
) -> bool:
    """Normalize clips individually to a temporary directory, then stream-copy concat."""
    has_audio = any(clip.audio_codec for clip in clips)
    width, height = target
    
    with tempfile.TemporaryDirectory(dir=output_path.parent) as tmpdir:
        tmp_dir_path = Path(tmpdir)
        temp_clips = []
        
        for index, clip in enumerate(clips):
            tmp_clip = tmp_dir_path / f"tmp_{index:04d}.mp4"
            cmd = [ffmpeg_exe, "-i", str(clip.path)]
            
            if has_audio and not clip.audio_codec:
                cmd += ["-f", "lavfi", "-t", f"{clip.duration:.3f}", "-i", SILENT_SOURCE]
            
            vf = (
                f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={_format_fps(fps)}"
            )
            cmd += ["-map", "0:v:0", "-vf", vf]
            
            if has_audio:
                if clip.audio_codec:
                    cmd += ["-map", "0:a:0"]
                else:
                    cmd += ["-map", "1:a:0"]
                cmd += ["-c:a", "aac", "-b:a", "192k", "-af", "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"]
            
            cmd += ["-c:v", encoder, "-pix_fmt", "yuv420p"]
            if encoder == "libx264":
                cmd += ["-crf", str(crf), "-preset", "veryfast"]
            else:
                cmd += ["-b:v", bitrate]
                
            cmd += ["-r", _format_fps(fps), "-y", str(tmp_clip)]
            
            print(f"  Normalizing clip {index+1}/{len(clips)}: {clip.path.name}...")
            if not run_merge(cmd):
                print(f"  Failed to normalize {clip.path.name}")
                return False
                
            temp_clips.append(tmp_clip)
            
        list_path = write_concat_list(temp_clips)
        try:
            print(f"  Concatenating {len(clips)} normalized clips...")
            concat_cmd = build_passthrough_command(ffmpeg_exe, list_path, output_path)
            # Add movflags faststart to final output
            concat_cmd = concat_cmd[:-2] + ["-movflags", "+faststart", "-y", str(output_path)]
            return run_merge(concat_cmd)
        finally:
            os.remove(list_path)
