from __future__ import annotations

import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

import import_card
import importer


@pytest.fixture
def rig(tmp_path, make_clip):
    class Rig:
        card = tmp_path / "card"
        drive = tmp_path / "drive"
        work = tmp_path / "work"

        def add(self, name, **kwargs):
            clip = make_clip(name, **kwargs)
            self.card.mkdir(exist_ok=True)
            target = self.card / name
            shutil.move(str(clip), str(target))
            return target

        def run(self, *extra):
            return import_card.main([str(self.card), "--drive", str(self.drive),
                                     "--work", str(self.work), "-y", *extra])

        def saved(self):
            return sorted(str(p.relative_to(self.drive)) for p in self.drive.rglob("*") if p.is_file())

    Rig.drive.mkdir()
    return Rig()


def snapshot(folder):
    return {p: (p.read_bytes(), p.stat().st_mtime) for p in Path(folder).rglob("*") if p.is_file()}


def test_avchd_time():
    data = b"xxMDPM" + bytes.fromhex("02" "1868202603" "1914184006")
    assert importer.parse_avchd_time(data) == datetime(2026, 3, 14, 18, 40, 6).timestamp()
    assert importer.parse_avchd_time(b"nothing") is None
    assert importer.parse_avchd_time(b"MDPM\x02\x18\x68\x20") is None


@pytest.mark.parametrize("name,expected", [
    ("DJI_20260513182526_0005_D.MP4", datetime(2026, 5, 13, 18, 25, 26)),
    ("2026-09-25.mp4", datetime(2026, 9, 25, 12)),
    ("00001.MTS", None),
    ("clip_20261399.mp4", None),
])
def test_name_time(name, expected):
    assert importer.name_time(name) == (expected.timestamp() if expected else None)


def test_joins_days_and_keeps_single_clips(rig):
    rig.add("V_20260314100000.mp4")
    rig.add("V_20260314110000.mp4", freq=600)
    rig.add("V_20260315100000.mp4", freq=800)
    before = snapshot(rig.card)
    assert rig.run() == 0
    assert rig.saved() == ["2026/2026-03-14.mp4", "2026/2026-03-15.mp4"]
    assert snapshot(rig.card) == before
    # The one-clip day is an exact copy.
    assert (rig.drive / "2026/2026-03-15.mp4").read_bytes() == \
        (rig.card / "V_20260315100000.mp4").read_bytes()
    assert list((rig.work / "clips").iterdir()) == []


def test_second_run_adds_only_new_clips(rig, capsys):
    rig.add("V_20260314100000.mp4")
    assert rig.run() == 0
    first = snapshot(rig.drive)
    assert rig.run() == 0
    assert snapshot(rig.drive) == first
    rig.add("V_20260314150000.mp4", freq=900)
    assert rig.run() == 0
    assert rig.saved() == ["2026/2026-03-14.mp4", "2026/2026-03-14_02.mp4"]
    assert first.items() <= snapshot(rig.drive).items()


@pytest.mark.parametrize("existing", [
    "2026/2026-03-14.mts", "2026/2026-03-14-003.mts", "2026/3-14-2026/00001.MTS"])
def test_date_already_on_drive_is_held(rig, existing, capsys):
    old = rig.drive / existing
    old.parent.mkdir(parents=True)
    old.write_bytes(b"family")
    rig.add("V_20260314100000.mp4")
    assert rig.run() == 1
    assert rig.saved() == [existing]
    assert "KEEP THE ORIGINALS" in capsys.readouterr().out
    assert rig.run("--add-beside") == 0
    assert old.read_bytes() == b"family"
    assert len(rig.saved()) == 2


def test_mixed_formats_are_not_reencoded(rig, monkeypatch):
    monkeypatch.setattr(importer.merge, "run_normalize_merge", None)
    rig.add("V_20260314100000.mp4")
    rig.add("V_20260314110000.mp4", size="320x240")
    assert rig.run() == 0
    assert rig.saved() == ["2026/2026-03-14.mp4", "2026/2026-03-14_02.mp4"]


def test_unreadable_clip_keeps_card(rig, capsys):
    rig.add("V_20260314100000.mp4")
    (rig.card / "V_20260314110000.mp4").write_bytes(b"broken")
    assert rig.run() == 1
    out = capsys.readouterr().out
    assert "KEEP THE ORIGINALS" in out and "will not open" in out
    assert rig.saved() == ["2026/2026-03-14.mp4"]


def test_join_missing_a_clip_is_rejected(rig, monkeypatch):
    rig.add("V_20260314100000.mp4")
    rig.add("V_20260314110000.mp4", freq=600)
    real = importer.merge.run_passthrough_merge
    monkeypatch.setattr(importer.merge, "run_passthrough_merge",
                        lambda exe, clips, out, **kw: real(exe, clips[:1], out, **kw))
    assert rig.run() == 1
    assert rig.saved() == []


def test_corrupted_drive_write_is_rejected(rig, monkeypatch):
    rig.add("V_20260314100000.mp4")
    real = importer.file_hash
    monkeypatch.setattr(importer, "file_hash", lambda path, *a: "bad"
                        if importer.PARTIAL_PREFIX in Path(path).name else real(path, *a))
    assert rig.run() == 1
    assert rig.saved() == []


@pytest.mark.parametrize("after_rename", [False, True])
def test_resumes_after_power_loss(rig, monkeypatch, after_rename):
    rig.add("V_20260314100000.mp4")
    rig.add("V_20260314110000.mp4", freq=600)
    real = os.rename

    def die(source, target):
        if after_rename:
            real(source, target)
        os._exit(9)

    child = os.fork()
    if child == 0:
        importer.os.rename = die
        try:
            rig.run()
        finally:
            os._exit(1)
    assert os.WEXITSTATUS(os.waitpid(child, 0)[1]) == 9
    assert rig.run() == 0
    assert rig.saved() == ["2026/2026-03-14.mp4"]


def test_other_drive_is_not_treated_as_saved(rig, tmp_path):
    rig.add("V_20260314100000.mp4")
    assert rig.run() == 0
    rig.drive = tmp_path / "drive2"
    rig.drive.mkdir()
    assert rig.run() == 0
    assert rig.saved() == ["2026/2026-03-14.mp4"]


def test_no_room(rig, monkeypatch, capsys):
    rig.add("V_20260314100000.mp4")
    monkeypatch.setattr(importer, "SPACE_MARGIN", 10 ** 18)
    assert rig.run() == 1
    assert "Not enough room" in capsys.readouterr().out
    assert rig.saved() == []


def test_missing_drive_is_not_created(rig, tmp_path):
    rig.add("V_20260314100000.mp4")
    rig.drive = tmp_path / "unplugged"
    assert rig.run() == 1
    assert not rig.drive.exists()


def test_dry_run_writes_nothing(rig):
    rig.add("V_20260314100000.mp4")
    assert rig.run("--dry-run") == 0
    assert rig.saved() == [] and not rig.work.exists()


def test_photos_are_mentioned(rig, capsys):
    rig.add("V_20260314100000.mp4")
    (rig.card / "IMG_1.JPG").write_bytes(b"photo")
    assert rig.run() == 0
    assert "1 photo or other file" in capsys.readouterr().out


def test_finds_card_but_not_the_drive(tmp_path):
    (tmp_path / "CAM/PRIVATE/AVCHD").mkdir(parents=True)
    (tmp_path / "Passport/DCIM").mkdir(parents=True)
    (tmp_path / "Other").mkdir()
    assert importer.find_cards(tmp_path, exclude=tmp_path / "Passport/DCIM") == [tmp_path / "CAM"]


def test_drive_unplugged_mid_run_stops_plainly(rig, monkeypatch, capsys):
    rig.add("V_20260314100000.mp4")
    rig.add("V_20260316100000.mp4")

    def unplug(*args, **kwargs):
        shutil.rmtree(rig.drive)
        raise OSError(6, "Device not configured")

    monkeypatch.setattr(importer, "save_part", unplug)
    assert rig.run() == 1
    out = capsys.readouterr().out
    assert "The drive was disconnected. KEEP THE ORIGINALS." in out
    assert "room" not in out and not rig.drive.exists()


def test_container_time():
    apple = ("  creation_time   : 2026-05-13T18:00:00.000000Z\n"
             "  com.apple.quicktime.creationdate: 2026-05-14T02:00:00+0800\n")
    assert importer.parse_container_time(apple) == (datetime(2026, 5, 14, 2).timestamp(), "camera")
    stamp, source = importer.parse_container_time("creation_time : 2026-05-13T18:00:00.000000Z")
    assert source == "video details"
    assert datetime.utcfromtimestamp(stamp) == datetime(2026, 5, 13, 18)
    assert importer.parse_container_time("creation_time : 1970-01-01T00:00:00.000000Z") is None
    assert importer.parse_container_time("nothing") is None


def test_nested_folders_and_exact_duplicates(rig, capsys):
    first = rig.add("V_20260314100000.mp4")
    second = rig.add("V_20260314110000.mp4", freq=600)
    (rig.card / "trip/day 1").mkdir(parents=True)
    (rig.card / "backup").mkdir()
    shutil.move(str(second), str(rig.card / "trip/day 1/V_20260314110000.mp4"))
    shutil.copy(first, rig.card / "backup/copy of clip.mp4")
    before = snapshot(rig.card)
    assert rig.run() == 0
    out = capsys.readouterr().out
    assert "1 exact duplicate" in out and "All 2 clips" in out
    assert rig.saved() == ["2026/2026-03-14.mp4"]
    assert snapshot(rig.card) == before


def test_same_size_but_different_clips_are_both_kept(tmp_path):
    clips = []
    for name in ("a", "b"):
        (tmp_path / name).write_bytes(name.encode() * 10)
        clips.append(importer.Clip(tmp_path / name, name, 10, 1.0, "file date"))
    assert importer.drop_duplicates(clips) == (clips, [])


@pytest.fixture
def two_depths(rig, ffmpeg_exe):
    """The same size and codec, but 8-bit and 10-bit, as DJI cameras mix them."""
    rig.add("V_20260314100000.mp4")
    clip = rig.add("V_20260314110000.mp4", freq=600)
    ten = clip.with_name("ten.mp4")
    subprocess.run([ffmpeg_exe, "-v", "error", "-i", str(clip), "-c:a", "copy", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p10le", "-g", "5", str(ten)], check=True)
    ten.replace(clip)
    return rig


def test_different_bit_depths_are_not_joined(two_depths):
    assert two_depths.run() == 0
    assert two_depths.saved() == ["2026/2026-03-14.mp4", "2026/2026-03-14_02.mp4"]


def test_unplayable_join_is_rejected(rig, monkeypatch, capsys):
    rig.add("V_20260314100000.mp4")
    rig.add("V_20260314110000.mp4", freq=600)
    real = importer.merge.run_passthrough_merge

    def damaged(exe, clips, out, **kwargs):
        done = real(exe, clips, out, **kwargs)
        data = bytearray(Path(out).read_bytes())
        start, end = data.index(b"mdat") + 100, data.index(b"moov") - 100
        data[start:end] = b"\xff" * (end - start)
        Path(out).write_bytes(data)
        return done

    monkeypatch.setattr(importer.merge, "run_passthrough_merge", damaged)
    monkeypatch.setattr(importer.joins, "check_join", lambda *a: None)
    assert rig.run() == 1
    assert "does not play correctly" in capsys.readouterr().out
    assert rig.saved() == []
