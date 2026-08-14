from __future__ import annotations

from pathlib import Path

import pytest

from probe import ClipInfo, build_target_menu, parse_dimension, target_fps


def clip(size, fps=30.0) -> ClipInfo:
    return ClipInfo(
        path=Path("/clips/a.mp4"), coded_size=size, display_size=size, rotate=0,
        fps=fps, duration=10.0, video_codec="h264", audio_codec="aac",
        audio_sample_rate=48000, audio_layout="stereo", extension=".mp4",
    )


@pytest.mark.parametrize("text,expected", [
    ("1920x1080", (1920, 1080)),
    ("  1080X1920 ", (1080, 1920)),
])
def test_parse_dimension_accepts_valid(text, expected):
    assert parse_dimension(text) == expected


@pytest.mark.parametrize("text", ["1920", "1920*1080", "axb", "1920x0", "-1x5", ""])
def test_parse_dimension_rejects_invalid(text):
    with pytest.raises(ValueError):
        parse_dimension(text)


def test_menu_orders_detected_by_count_descending():
    clips = [clip((1920, 1080))] * 12 + [clip((1080, 1920))] * 3
    menu = build_target_menu(clips)
    assert menu[0].dimension == (1920, 1080)
    assert menu[0].count == 12
    assert menu[1].dimension == (1080, 1920)
    assert menu[1].count == 3


def test_detected_count_ties_break_toward_larger_area():
    menu = build_target_menu([clip((1280, 720)), clip((3840, 2160))])
    assert menu[0].dimension == (3840, 2160)


def test_presets_follow_detected_and_are_deduped():
    clips = [clip((1920, 1080))] * 2
    menu = build_target_menu(clips)
    dimensions = [entry.dimension for entry in menu]
    assert dimensions.count((1920, 1080)) == 1
    assert dimensions[0] == (1920, 1080)
    assert (3840, 2160) in dimensions
    assert (1280, 720) in dimensions
    assert (1080, 1920) in dimensions


def test_preset_entries_have_no_count():
    menu = build_target_menu([clip((640, 360))])
    presets = [entry for entry in menu if entry.count is None]
    assert len(presets) == 4
    assert all(entry.label for entry in presets)


def test_target_fps_picks_most_common():
    clips = [clip((640, 360), fps=30.0)] * 3 + [clip((640, 360), fps=60.0)]
    assert target_fps(clips) == 30.0


def test_target_fps_ties_break_toward_higher():
    clips = [clip((640, 360), fps=30.0), clip((640, 360), fps=60.0)]
    assert target_fps(clips) == 60.0
