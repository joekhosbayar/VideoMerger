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
