from __future__ import annotations

from pathlib import Path

import pytest

from probe import ClipInfo, TargetSelector


def clip(size) -> ClipInfo:
    return ClipInfo(
        path=Path("/clips/a.mp4"), coded_size=size, display_size=size, rotate=0,
        fps=30.0, duration=10.0, video_codec="h264", audio_codec="aac",
        audio_sample_rate=48000, audio_layout="stereo", extension=".mp4",
    )


def scripted(*answers):
    """Feed canned answers to input(); fail loudly on an unexpected extra prompt."""
    queue = list(answers)

    def _input(_prompt=""):
        if not queue:
            raise AssertionError("prompted more times than expected")
        return queue.pop(0)

    return _input, queue


MIXED = [clip((1920, 1080))] * 12 + [clip((1080, 1920))] * 3


def test_forced_target_never_prompts():
    selector = TargetSelector(forced=(1280, 720), input_fn=scripted()[0], output_fn=lambda *a: None)
    assert selector.select("2025-06-15", MIXED, remaining=2) == (1280, 720)


def test_bare_enter_accepts_default():
    input_fn, _ = scripted("", "n")
    selector = TargetSelector(input_fn=input_fn, output_fn=lambda *a: None)
    assert selector.select("2025-06-15", MIXED, remaining=1) == (1920, 1080)


def test_numeric_choice_selects_entry():
    input_fn, _ = scripted("2", "n")
    selector = TargetSelector(input_fn=input_fn, output_fn=lambda *a: None)
    assert selector.select("2025-06-15", MIXED, remaining=1) == (1080, 1920)


def test_invalid_choice_reprompts():
    input_fn, _ = scripted("99", "abc", "1", "n")
    selector = TargetSelector(input_fn=input_fn, output_fn=lambda *a: None)
    assert selector.select("2025-06-15", MIXED, remaining=1) == (1920, 1080)


def test_no_reuse_offer_when_nothing_remains():
    input_fn, queue = scripted("1")
    selector = TargetSelector(input_fn=input_fn, output_fn=lambda *a: None)
    assert selector.select("2025-06-15", MIXED, remaining=0) == (1920, 1080)
    assert queue == []


def test_accepting_reuse_skips_the_second_prompt():
    input_fn, _ = scripted("1", "y")
    selector = TargetSelector(input_fn=input_fn, output_fn=lambda *a: None)
    assert selector.select("2025-06-15", MIXED, remaining=1) == (1920, 1080)
    # Second group must not prompt at all; scripted() would raise if it did.
    assert selector.select("2025-06-16", MIXED, remaining=0) == (1920, 1080)


def test_reuse_defaults_to_yes_on_bare_enter():
    input_fn, _ = scripted("1", "")
    selector = TargetSelector(input_fn=input_fn, output_fn=lambda *a: None)
    selector.select("2025-06-15", MIXED, remaining=1)
    assert selector.select("2025-06-16", MIXED, remaining=0) == (1920, 1080)


def test_declining_reuse_prompts_again():
    input_fn, _ = scripted("1", "n", "2")
    selector = TargetSelector(input_fn=input_fn, output_fn=lambda *a: None)
    assert selector.select("2025-06-15", MIXED, remaining=1) == (1920, 1080)
    assert selector.select("2025-06-16", MIXED, remaining=0) == (1080, 1920)


def test_menu_is_printed_with_counts():
    lines = []
    input_fn, _ = scripted("1")
    TargetSelector(input_fn=input_fn, output_fn=lines.append).select("2025-06-15", MIXED, remaining=0)
    text = "\n".join(lines)
    assert "2025-06-15" in text
    assert "1920x1080" in text
    assert "12 clips" in text
    assert "most common" in text
