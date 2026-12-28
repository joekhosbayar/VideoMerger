"""The failures a join can hide, and the CLI's handling of mixed days."""
from __future__ import annotations

import io
import shutil
import sys

import pytest

import joins
import main
import probe


@pytest.fixture
def cli(tmp_path, make_clip, monkeypatch):
    class Cli:
        source = tmp_path / "source"
        out = tmp_path / "out"

        def add(self, name, **kwargs):
            shutil.move(str(make_clip(name, **kwargs)), str(self.source / name))
            return self.source / name

        def run(self, *extra):
            monkeypatch.setattr(sys, "stdin", io.StringIO("\n" * 9))
            monkeypatch.setattr(sys, "argv", ["main.py", str(self.source), "-o", str(self.out), *extra])
            try:
                main.main()
            except SystemExit as exc:
                return exc.code or 0
            return 0

        def saved(self):
            return sorted(self.out.iterdir()) if self.out.exists() else []

    Cli.source.mkdir()
    return Cli()


def test_bit_depth_change_is_a_mismatch(make_clip, ffmpeg_exe):
    """Same size, rate, and codec: the Osmo Pocket 3 case."""
    infos = probe.probe_clips([make_clip("a.mp4"), make_clip("b.mp4", pix_fmt="yuv420p10le")], ffmpeg_exe)
    assert probe.classify_group(infos).differences == ("video encoding",)


def test_opposite_rotation_is_a_mismatch(make_clip, ffmpeg_exe):
    """90 and 270 have the same display size, but joining them turns one upside down."""
    infos = probe.probe_clips([make_clip("a.mp4", rotate=90), make_clip("b.mp4", rotate=270)], ffmpeg_exe)
    assert infos[0].display_size == infos[1].display_size
    assert probe.classify_group(infos).differences == ("rotation",)


def test_mixed_day_gives_one_lossless_file_per_format(cli, ffmpeg_exe, capsys):
    a = cli.add("a.mp4")
    cli.add("b.mp4", pix_fmt="yuv420p10le")
    c = cli.add("c.mp4", freq=880)
    tall = cli.add("d.mp4", size="360x640")
    assert cli.run() == 0
    first, second, third = cli.saved()
    joins.check_join([a, c], first, ffmpeg_exe)
    assert probe.probe_clip(second, ffmpeg_exe).duration == pytest.approx(1, abs=0.1)
    assert third.read_bytes() == tall.read_bytes()  # a lone odd clip is never left out
    assert "Each format gets its own file" in capsys.readouterr().out


@pytest.mark.parametrize("extra", [("--combine-mixed",), ("--target-dimension", "640x360")])
def test_combine_makes_one_playable_file(cli, ffmpeg_exe, extra):
    cli.add("a.mp4")
    cli.add("b.mp4", pix_fmt="yuv420p10le")
    cli.add("c.mp4", size="360x640")
    assert cli.run(*extra) == 0
    (only,) = cli.saved()
    assert probe.probe_clip(only, ffmpeg_exe).duration == pytest.approx(3, abs=0.2)


def test_dry_run_writes_nothing(cli):
    cli.add("a.mp4")
    cli.add("b.mp4", size="360x640")
    assert cli.run("--dry-run") == 0
    assert not cli.saved()


def test_bad_join_is_refused_and_old_file_kept(cli, monkeypatch, capsys):
    cli.add("a.mp4")
    cli.add("b.mp4", freq=880)
    assert cli.run() == 0
    (good,) = cli.saved()
    before = good.read_bytes()

    def lose_a_clip(ffmpeg_exe, clips, output, **kwargs):
        shutil.copy(clips[0].path, output)
        return True
    monkeypatch.setattr(joins.merge, "run_passthrough_merge", lose_a_clip)
    assert cli.run() == 1
    assert cli.saved() == [good] and good.read_bytes() == before
    assert "KEEP THE ORIGINAL CLIPS" in capsys.readouterr().out


def test_unreadable_clip_is_reported_at_the_end(cli, capsys):
    cli.add("a.mp4")
    cli.add("b.mp4", freq=880)
    (cli.source / "broken.mp4").write_bytes(b"not a video")
    assert cli.run() == 1
    assert len(cli.saved()) == 1
    assert "broken.mp4 could not be read" in capsys.readouterr().out


def test_mixed_clips_are_never_joined_as_they_are(make_clip, ffmpeg_exe, tmp_path):
    infos = probe.probe_clips([make_clip("a.mp4"), make_clip("b.mp4", size="360x640", pix_fmt="yuv420p10le")],
                              ffmpeg_exe)
    out = tmp_path / "bad.mp4"
    assert joins.save(ffmpeg_exe, infos, out, log=lambda *_: None) is False
    assert not out.exists()


@pytest.mark.parametrize("ext", [".mp4", ".mov", ".mkv", ".mts", ".ts", ".m4v", ".avi"])
def test_ordinary_joins_pass_the_checks(make_clip, ffmpeg_exe, tmp_path, ext):
    infos = probe.probe_clips([make_clip("a" + ext, duration=2), make_clip("b" + ext, freq=880),
                               make_clip("c" + ext, duration=3)], ffmpeg_exe)
    problems = []
    assert joins.save(ffmpeg_exe, infos, tmp_path / ("out" + ext), log=problems.append), problems
