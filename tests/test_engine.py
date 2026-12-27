from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import engine as engine_mod
import importer
import probe


@pytest.fixture
def rig(tmp_path, make_clip):
    class Rig:
        source, drive = tmp_path / "source", tmp_path / "drive"
        events = []

        def add(self, name, **kwargs):
            shutil.move(str(make_clip(name, **kwargs)), str(self.source / name))
            return self.source / name

        def send(self, cmd, **options):
            self.events.clear()
            self.engine.handle({"cmd": cmd, "archive": str(self.drive), "source": str(self.source), **options})
            return self.last("plan")

        def last(self, kind):
            return next((e for e in reversed(self.events) if e["event"] == kind), None)

        def saved(self):
            return sorted(p.name for p in self.drive.rglob("*") if p.is_file())

    rig = Rig()
    rig.source.mkdir(), rig.drive.mkdir()
    rig.engine = engine_mod.Engine(lambda **e: rig.events.append(json.loads(json.dumps(e))), tmp_path / "work")
    return rig


def mixed(rig):
    rig.add("DJI_20260513100000_1.mp4")
    rig.add("DJI_20260513110000_2.mp4", freq=880)
    rig.add("DJI_20260513120000_3.mp4", size="360x640")
    rig.add("DJI_20260514120000_4.mp4", pix_fmt="yuv420p10le")


def test_scan_then_save(rig):
    mixed(rig)
    (rig.source / "photo.jpg").write_bytes(b"x")
    plan = rig.send("scan")
    first, second = plan["days"]
    assert (first["status"], first["mixed"]) == ("ready", True)
    assert [len(v["clips"]) for v in first["videos"]] == [2, 1]
    assert second["clips"][0]["bit_depth"] == 10 and first["clips"][0]["bit_depth"] == 8
    assert plan["photos"] == 1 and plan["archive_problem"] is None

    plan = rig.send("save", dates=["2026-05-13"])
    assert rig.last("finished") == {"event": "finished", "saved": 2, "failed": 0, "stopped": None}
    assert rig.saved() == ["2026-05-13.mp4", "2026-05-13_02.mp4"]
    assert [d["status"] for d in plan["days"]] == ["saved", "ready"]
    shares = [e["progress"] for e in rig.events if e["event"] == "video" and e["name"] == "2026-05-13.mp4"]
    assert shares == sorted(shares) and shares[-1] == 1


def test_combine_leaves_one_video(rig, ffmpeg_exe):
    mixed(rig)
    rig.send("scan")
    plan = rig.send("plan", combine=["2026-05-13"])
    assert plan["days"][0]["combined"] and len(plan["days"][0]["videos"]) == 1
    rig.send("save", dates=["2026-05-13"], combine=["2026-05-13"])
    assert rig.saved() == ["2026-05-13.mp4"]
    joined = probe.probe_clip(rig.drive / "2026/2026-05-13.mp4", ffmpeg_exe)
    assert joined.duration == pytest.approx(3, abs=0.2) and joined.display_size == (640, 360)


def test_left_out_clips_are_not_saved_or_called_saved(rig):
    mixed(rig)
    rig.send("scan")
    plan = rig.send("save", dates=["2026-05-13"], excluded=["DJI_20260513120000_3.mp4"])
    assert rig.saved() == ["2026-05-13.mp4"]
    assert plan["days"][0]["status"] == "empty"
    assert [c["state"] for c in plan["days"][0]["clips"]] == ["saved", "saved", "excluded"]


def test_date_on_drive_is_held_until_allowed(rig):
    rig.add("DJI_20260513100000_1.mp4")
    old = rig.drive / "2026" / "2026-05-13.mts"
    old.parent.mkdir()
    old.write_bytes(b"family")
    assert rig.send("scan")["days"][0]["status"] == "held"
    rig.send("save", dates=["2026-05-13"])
    assert rig.saved() == ["2026-05-13.mts"]
    rig.send("save", dates=["2026-05-13"], beside=["2026-05-13"])
    assert rig.saved() == ["2026-05-13.mts", "2026-05-13_02.mp4"] and old.read_bytes() == b"family"


def test_missing_drive_still_plans_but_never_saves(rig):
    mixed(rig)
    rig.drive.rmdir()
    assert "not there" in rig.send("scan")["archive_problem"]
    rig.send("save", dates=["2026-05-13"])
    assert rig.last("problem")["during"] == "save" and not rig.drive.exists()


@pytest.mark.parametrize("step", ["Copying to this Mac", "Joining clips", "Checking every frame",
                                  "Saving and reading back"])
def test_cancel_leaves_nothing_behind(rig, step):
    mixed(rig)
    rig.send("scan")
    emit = rig.engine.emit

    def cancel_at_step(**event):
        emit(**event)
        if event.get("step") == step:
            rig.engine.cancel.set()
    rig.engine.emit = cancel_at_step
    rig.send("save", dates=["2026-05-13"])
    assert rig.last("finished")["stopped"] == "cancelled"
    assert rig.saved() == []
    rig.engine.cancel.clear()
    rig.engine.emit = emit
    rig.send("save", dates=["2026-05-13"])
    assert len(rig.saved()) == 2


def test_lock_is_released_and_respected(rig, tmp_path):
    mixed(rig)
    rig.send("scan")
    with importer.work_lock(tmp_path / "work"):
        rig.send("save", dates=["2026-05-13"])
        assert "already running" in rig.last("problem")["message"]
    rig.send("save", dates=["2026-05-13"])
    assert rig.last("finished")["saved"] == 2


def test_process_protocol_and_exit_when_app_closes(rig, tmp_path):
    mixed(rig)
    proc = subprocess.Popen([sys.executable, str(Path(engine_mod.__file__))], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True,
                            env={**os.environ, "VIDEOMERGER_WORK": str(tmp_path / "work2")})
    assert json.loads(proc.stdout.readline())["event"] == "ready"
    proc.stdin.write(json.dumps({"cmd": "scan", "source": str(rig.source), "archive": str(rig.drive)}) + "\n")
    proc.stdin.flush()
    events = []
    while not events or events[-1]["event"] != "plan":
        events.append(json.loads(proc.stdout.readline()))
    assert [e["event"] for e in events] == ["scanning"] * 4 + ["plan"]
    proc.stdin.close()
    assert proc.wait(timeout=10) == 0
