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
