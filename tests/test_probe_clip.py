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
