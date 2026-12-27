from __future__ import annotations

import json
import threading
import time
import urllib.request

import pytest

import app


@pytest.fixture
def session(ffmpeg_exe, tmp_path, monkeypatch):
    monkeypatch.setattr(app, "SETTINGS_PATH", tmp_path / "settings.json")
    return app.Session(ffmpeg_exe)


def wait_for(session, phases, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if session.phase in phases:
            return session.snapshot()
        time.sleep(0.05)
    raise AssertionError(f"still {session.phase}")


def test_scan_plan_and_merge(session, make_clip, tmp_path):
    make_clip("a.mp4", size="320x240")
    make_clip("b.mp4", size="320x240", freq=880)
    make_clip("c.mp4", size="240x320")
    out = tmp_path / "out"

    session.start_scan(str(tmp_path), str(out), [".mp4"], 3600, combine_mixed=True)
    snap = wait_for(session, {"ready"})
    assert len(snap["groups"]) == 1
    group = snap["groups"][0]
    assert group["mode"] == "normalize" and group["clip_count"] == 3

    # Dropping the portrait clip makes the rest a lossless join.
    session.update_group(0, clip_id=2, included=False)
    assert session.snapshot()["groups"][0]["mode"] == "passthrough"

    session.start_merge(str(out), "libx264", 23, "12M")
    snap = wait_for(session, {"finished"})
    status = snap["job"]["status"]["0"]
    assert status["state"] == "done", snap["log"]
    assert (out / group["output_name"]).stat().st_size > 0


def test_cancel_removes_partial_output(session, make_clip, tmp_path):
    make_clip("a.mp4", size="640x360", duration=8.0)
    make_clip("b.mp4", size="360x640", duration=8.0)
    out = tmp_path / "out"
    session.start_scan(str(tmp_path), str(out), [".mp4"], 3600, combine_mixed=True)
    wait_for(session, {"ready"})
    session.start_merge(str(out), "libx264", 18, "12M")
    time.sleep(0.5)
    session.cancel()
    snap = wait_for(session, {"finished"})
    assert snap["job"]["cancelled"]
    assert not any(out.iterdir()), list(out.iterdir())


def test_mixed_formats_stay_separate_by_default(session, make_clip, tmp_path):
    make_clip("a.mp4", size="320x240")
    make_clip("b.mp4", size="320x240", freq=880)
    lone = make_clip("c.mp4", size="240x320")
    out = tmp_path / "out"
    session.start_scan(str(tmp_path), str(out), [".mp4"], 3600)
    snap = wait_for(session, {"ready"})
    assert [(g["mode"], g["clip_count"]) for g in snap["groups"]] == [("passthrough", 2), ("passthrough", 1)]
    session.start_merge(str(out), "libx264", 23, "12M")
    snap = wait_for(session, {"finished"})
    assert [s["state"] for s in snap["job"]["status"].values()] == ["done", "done"], snap["log"]
    assert (out / snap["groups"][1]["output_name"]).read_bytes() == lone.read_bytes()
    assert len(list(out.iterdir())) == 2


def test_bad_inputs_are_user_errors(session, tmp_path):
    with pytest.raises(app.UserError):
        session.start_scan(str(tmp_path / "missing"), str(tmp_path), [".mp4"], 3600)
    with pytest.raises(app.UserError):
        session.start_merge(str(tmp_path), "nonsense", 18, "12M")


def test_http_requires_token_and_local_host(session):
    token = "t0ken"
    port_ref = {"port": 0}
    server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(session, token, port_ref))
    port_ref["port"] = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port_ref['port']}"
    try:
        with urllib.request.urlopen(base + "/") as res:
            assert token in res.read().decode()
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(base + "/api/state")
        assert err.value.code == 401
        req = urllib.request.Request(base + "/api/state", headers={"X-VideoMerger-Token": token})
        with urllib.request.urlopen(req) as res:
            assert json.loads(res.read())["phase"] == "idle"
        req = urllib.request.Request(base + "/api/state",
                                     headers={"X-VideoMerger-Token": token, "Host": "evil.example"})
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req)
        assert err.value.code == 403
    finally:
        server.shutdown()
        server.server_close()
