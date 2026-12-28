from __future__ import annotations

from pathlib import Path

from probe import NORMALIZE, PASSTHROUGH, ClipInfo, classify_group


def clip(**overrides) -> ClipInfo:
    defaults = dict(
        path=Path("/clips/a.mp4"),
        coded_size=(1920, 1080),
        display_size=(1920, 1080),
        rotate=0,
        fps=30.0,
        duration=10.0,
        video_codec="h264",
        audio_codec="aac",
        audio_sample_rate=48000,
        audio_layout="stereo",
        extension=".mp4",
    )
    defaults.update(overrides)
    return ClipInfo(**defaults)


def test_identical_clips_pass_through():
    plan = classify_group([clip(), clip()])
    assert plan.mode == PASSTHROUGH
    assert plan.differences == ()


def test_single_clip_passes_through():
    assert classify_group([clip()]).mode == PASSTHROUGH


def test_dimension_mismatch_normalizes():
    plan = classify_group([clip(), clip(display_size=(1080, 1920))])
    assert plan.mode == NORMALIZE
    assert "dimensions" in plan.differences


def test_rotation_trap_normalizes():
    """Both clips are coded 1920x1080; only the display size differs."""
    upright = clip(coded_size=(1920, 1080), display_size=(1920, 1080), rotate=0)
    rotated = clip(coded_size=(1920, 1080), display_size=(1080, 1920), rotate=90)
    plan = classify_group([upright, rotated])
    assert plan.mode == NORMALIZE
    assert "dimensions" in plan.differences


def test_fps_mismatch_normalizes():
    plan = classify_group([clip(fps=30.0), clip(fps=29.97)])
    assert plan.mode == NORMALIZE
    assert "frame rate" in plan.differences


def test_fps_compared_with_tolerance():
    assert classify_group([clip(fps=29.97), clip(fps=29.9700004)]).mode == PASSTHROUGH


def test_extension_mismatch_normalizes():
    plan = classify_group([clip(extension=".mp4"), clip(extension=".mts")])
    assert plan.mode == NORMALIZE
    assert "extension" in plan.differences


def test_video_codec_mismatch_normalizes():
    plan = classify_group([clip(video_codec="h264"), clip(video_codec="hevc")])
    assert plan.mode == NORMALIZE
    assert "video codec" in plan.differences


def test_audio_sample_rate_mismatch_normalizes():
    plan = classify_group([clip(audio_sample_rate=48000), clip(audio_sample_rate=44100)])
    assert plan.mode == NORMALIZE
    assert "audio sample rate" in plan.differences


def test_audio_layout_mismatch_normalizes():
    plan = classify_group([clip(audio_layout="stereo"), clip(audio_layout="mono")])
    assert plan.mode == NORMALIZE
    assert "audio channel layout" in plan.differences


def test_mixed_audio_presence_normalizes():
    silent = clip(audio_codec=None, audio_sample_rate=None, audio_layout=None)
    plan = classify_group([clip(), silent])
    assert plan.mode == NORMALIZE
    assert "audio codec" in plan.differences


def test_uniformly_silent_group_passes_through():
    silent = clip(audio_codec=None, audio_sample_rate=None, audio_layout=None)
    assert classify_group([silent, silent]).mode == PASSTHROUGH


def test_multiple_differences_are_all_reported():
    plan = classify_group([clip(), clip(display_size=(1280, 720), fps=60.0)])
    assert plan.mode == NORMALIZE
    assert "dimensions" in plan.differences
    assert "frame rate" in plan.differences
