from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

import core


def sf(name, when):
    return core.SourceFile(path=Path(name), time=datetime(*when).timestamp(), size=1)


def test_same_calendar_day_shares_a_date():
    files = [sf("a", (2026, 3, 14, 9)), sf("b", (2026, 3, 14, 22))]
    core.assign_logical_dates(files)
    assert [f.logical_date for f in files] == ["2026-03-14", "2026-03-14"]


def test_clip_just_after_midnight_stays_with_previous_session():
    files = [sf("a", (2026, 3, 14, 23, 40)), sf("b", (2026, 3, 15, 0, 20))]
    core.assign_logical_dates(files, proximity=3600)
    assert files[1].logical_date == "2026-03-14"


def test_large_gap_starts_new_date():
    files = [sf("a", (2026, 3, 14, 20)), sf("b", (2026, 3, 15, 0, 30))]
    core.assign_logical_dates(files, proximity=3600)
    assert files[1].logical_date == "2026-03-15"


def test_group_by_date_and_output_names():
    files = [sf("a", (2026, 3, 14, 9)), sf("b", (2026, 3, 14, 10)), sf("c", (2026, 3, 16, 9))]
    core.assign_logical_dates(files)
    groups = core.group_by_date(files)
    assert [len(g.files) for g in groups] == [2, 1]
    assert core.output_filenames(groups, [".mp4", ".MTS"]) == ["2026-03-14.mp4", "2026-03-16.MTS"]


def test_repeated_dates_get_numbered():
    groups = [core.DateGroup("2026-03-14"), core.DateGroup("2026-03-14")]
    assert core.output_filenames(groups, [".mp4", ".mp4"]) == ["2026-03-14_01.mp4", "2026-03-14_02.mp4"]


def test_discover_skips_hidden_files_and_output_dir(tmp_path):
    (tmp_path / "a.MP4").write_bytes(b"x")
    (tmp_path / "._a.MP4").write_bytes(b"x")          # macOS resource fork
    (tmp_path / "notes.txt").write_bytes(b"x")
    out = tmp_path / "output"
    out.mkdir()
    (out / "2026-03-14.mp4").write_bytes(b"x")
    found = core.discover(tmp_path, [".mp4"], output_dir=out)
    assert [f.path.name for f in found] == ["a.MP4"]


def test_normalize_extensions():
    assert core.normalize_extensions(["MP4", ".mts", " "]) == [".mp4", ".mts"]
