from __future__ import annotations

import imageio_ffmpeg


def _meta(path):
    gen = imageio_ffmpeg.read_frames(str(path))
    try:
        meta = next(gen)
        meta.setdefault("audio_codec", None)
        return meta
    finally:
        gen.close()



def test_make_clip_produces_requested_size(make_clip):
    meta = _meta(make_clip("plain.mp4", size="640x360"))
    assert meta["size"] == (640, 360)
    assert meta["rotate"] == 0


def test_make_clip_rotation_swaps_display_size(make_clip):
    meta = _meta(make_clip("portrait.mp4", size="640x360", rotate=90))
    assert meta["source_size"] == (640, 360)
    assert meta["size"] == (360, 640)


def test_make_clip_without_audio(make_clip):
    assert _meta(make_clip("silent.mp4", audio=False))["audio_codec"] is None
