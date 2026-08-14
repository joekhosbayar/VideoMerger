from __future__ import annotations

import pytest

from main import build_parser


def test_defaults():
    args = build_parser().parse_args(["/clips"])
    assert args.target_dimension is None
    assert args.encoder == "libx264"
    assert args.crf == 18
    assert args.bitrate == "12M"


def test_target_dimension_is_parsed_to_a_tuple():
    args = build_parser().parse_args(["/clips", "--target-dimension", "1920x1080"])
    assert args.target_dimension == (1920, 1080)


def test_bad_target_dimension_exits():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["/clips", "--target-dimension", "huge"])


def test_encoder_choices_are_restricted():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["/clips", "--encoder", "nonsense"])


def test_videotoolbox_is_accepted():
    args = build_parser().parse_args(["/clips", "--encoder", "h264_videotoolbox"])
    assert args.encoder == "h264_videotoolbox"


def test_existing_flags_still_work():
    args = build_parser().parse_args(
        ["/clips", "-o", "./out", "-e", ".mts", "--proximity", "1800", "--dry-run"])
    assert args.output == "./out"
    assert args.extensions == [".mts"]
    assert args.proximity == 1800
    assert args.dry_run is True
