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
