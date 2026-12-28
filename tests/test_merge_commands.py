from __future__ import annotations

import os
from pathlib import Path

from merge import build_passthrough_command, write_concat_list
from probe import ClipInfo


def clip(name="a.mp4", size=(1920, 1080), audio=True, duration=10.0) -> ClipInfo:
    return ClipInfo(
        path=Path("/clips") / name,
        coded_size=size,
        display_size=size,
        rotate=0,
        fps=30.0,
        duration=duration,
        video_codec="h264",
        audio_codec="aac" if audio else None,
        audio_sample_rate=48000 if audio else None,
        audio_layout="stereo" if audio else None,
        extension=".mp4",
    )


def test_passthrough_command_is_unchanged_stream_copy():
    cmd = build_passthrough_command("/ff", "/tmp/list.txt", Path("/out/x.mts"))
    assert cmd == [
        "/ff",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        "/tmp/list.txt",
        "-c",
        "copy",
        "-y",
        "/out/x.mts",
    ]


def test_write_concat_list_creates_file_with_escaped_quotes():
    clips = [clip("a's.mp4")]
    path = write_concat_list(clips)
    try:
        assert os.path.exists(path)
        with open(path) as handle:
            content = handle.read()
            assert "file '/clips/a'\\''s.mp4'" in content
    finally:
        os.remove(path)
