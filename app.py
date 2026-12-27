#!/usr/bin/env python3
"""VideoMerger desktop UI.

Starts a small local web server (127.0.0.1 only) and opens the interface in
your browser. Standard library only; ffmpeg comes from imageio-ffmpeg.

    python app.py [--port 8765] [--no-browser]
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import imageio_ffmpeg

import core
import joins
import merge as merge_mod
import probe

ROOT = Path(__file__).resolve().parent
UI_DIR = ROOT / "ui"
SETTINGS_PATH = Path.home() / ".videomerger.json"
IS_MAC = sys.platform == "darwin"

DEFAULT_SETTINGS = {
    "source": "",
    "output": str(ROOT / "output"),
    "recent_sources": [],
    "extensions": core.DEFAULT_EXTENSIONS,
    "proximity": core.DEFAULT_PROXIMITY,
    "combine_mixed": False,
    "encoder": "libx264",
    "crf": 18,
    "bitrate": "12M",
}


# --------------------------------------------------------------------------
# Settings persistence
# --------------------------------------------------------------------------

def load_settings() -> dict:
    settings = dict(DEFAULT_SETTINGS)
    try:
        stored = json.loads(SETTINGS_PATH.read_text())
        if isinstance(stored, dict):
            settings.update({k: v for k, v in stored.items() if k in DEFAULT_SETTINGS})
    except (OSError, ValueError):
        pass
    return settings


def save_settings(settings: dict) -> None:
    try:
        tmp = SETTINGS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(settings, indent=2))
        tmp.replace(SETTINGS_PATH)
    except OSError:
        pass


# --------------------------------------------------------------------------
# Session state
# --------------------------------------------------------------------------

class UserError(Exception):
    """A problem the user can fix; reported as a 400 with a readable message."""


class Session:
    """All app state. One user, one window, so a single locked object is enough."""

    def __init__(self, ffmpeg_exe: str):
        self.ffmpeg = ffmpeg_exe
        self.lock = threading.RLock()
        self.settings = load_settings()
        self.phase = "idle"          # idle | scanning | ready | running | finished
        self.error = None
        self.scan = None
        self.groups = []             # see _build_group
        self.singles = []
        self.unreadable = []
        self.source = None
        self.job = None
        self.log = deque(maxlen=400)
        self.cancel_event = threading.Event()
        self.worker = None
        self.thumbs = {}
        self.thumb_slots = threading.Semaphore(3)
        self.outputs = set()         # paths the UI may reveal/open
        self.caffeinate = None

    # ---- helpers ---------------------------------------------------------

    def _log(self, message: str, level: str = "info") -> None:
        with self.lock:
            self.log.append({"t": time.time(), "level": level, "msg": message})

    def _busy(self) -> bool:
        return self.phase in ("scanning", "running")

    def _start(self, target, *args) -> None:
        self.cancel_event = threading.Event()
        self.worker = threading.Thread(target=self._guard, args=(target,) + args, daemon=True)
        self.worker.start()

    def _guard(self, target, *args) -> None:
        try:
            target(*args)
        except Exception as exc:  # surface anything unexpected instead of hanging
            traceback.print_exc()
            with self.lock:
                self.error = f"Unexpected error: {exc}"
                self.phase = "ready" if self.groups else "idle"
            self._log(f"Unexpected error: {exc}", "error")

    # ---- scanning --------------------------------------------------------

    def start_scan(self, directory: str, output: str, extensions, proximity,
                   combine_mixed=False) -> None:
        with self.lock:
            if self._busy():
                raise UserError("Wait for the current task to finish first.")
            src = Path(os.path.expanduser(directory or "")).resolve()
            if not directory or not src.is_dir():
                raise UserError("Choose a source folder that exists.")
            exts = core.normalize_extensions(extensions)
            if not exts:
                raise UserError("Add at least one file extension.")
            try:
                proximity = max(0, int(proximity))
            except (TypeError, ValueError):
                raise UserError("Session gap must be a whole number of minutes.")

            out = Path(os.path.expanduser(output or str(ROOT / "output"))).resolve()
            self.settings.update(source=str(src), output=str(out),
                                 extensions=exts, proximity=proximity,
                                 combine_mixed=bool(combine_mixed))
            recents = [str(src)] + [r for r in self.settings["recent_sources"] if r != str(src)]
            self.settings["recent_sources"] = recents[:6]
            save_settings(self.settings)

            self.phase = "scanning"
            self.error = None
            self.groups, self.singles, self.unreadable = [], [], []
            self.job = None
            self.thumbs.clear()
            self.log.clear()
            self.source = str(src)
            self.scan = {"stage": "Finding videos", "done": 0, "total": 0, "current": ""}
            self._start(self._scan, src, out, exts, proximity, bool(combine_mixed))

    def _scan(self, src: Path, out: Path, exts, proximity, combine_mixed) -> None:
        self._log(f"Scanning {src}")
        files = core.discover(src, exts, output_dir=out)
        if self.cancel_event.is_set():
            return self._scan_cancelled()
        core.assign_logical_dates(files, proximity)
        date_groups = core.group_by_date(files)
        multi = [g for g in date_groups if len(g.files) > 1]
        singles = [g.files[0] for g in date_groups if len(g.files) == 1]
        to_probe = [f for g in multi for f in g.files]

        with self.lock:
            self.scan.update(stage="Reading clip details", total=len(to_probe))
        self._log(f"Found {len(files)} videos across {len(date_groups)} sessions")

        def probe_one(sf):
            if self.cancel_event.is_set():
                return sf, None, "cancelled"
            try:
                return sf, probe.probe_clip(sf.path, self.ffmpeg), None
            except probe.ProbeError as exc:
                return sf, None, str(exc)

        results = {}
        with ThreadPoolExecutor(max_workers=4) as pool:
            for sf, info, err in pool.map(probe_one, to_probe):
                results[str(sf.path)] = (info, err)
                with self.lock:
                    self.scan["done"] += 1
                    self.scan["current"] = sf.path.name
        if self.cancel_event.is_set():
            return self._scan_cancelled()

        groups, unreadable = [], []
        for g in multi:
            members = []
            for sf in g.files:
                info, err = results[str(sf.path)]
                if info is None:
                    unreadable.append({"name": sf.path.name, "path": str(sf.path), "reason": err})
                    self._log(f"Skipping unreadable clip {sf.path.name}: {err}", "warn")
                else:
                    members.append((sf, info))
            parts = [members] if combine_mixed else probe.split_by_format(members, lambda m: m[1])
            if len(members) > 1:
                for part in parts:
                    groups.append({"date": g.logical_date, "members": part, "separate": len(parts) > 1})
            else:
                singles.extend(sf for sf, _ in members)  # nothing left to join

        with self.lock:
            self.groups = [self._build_group(i, g) for i, g in enumerate(groups)]
            self.singles = [_single_json(sf) for sf in sorted(singles, key=lambda f: f.time)]
            self.unreadable = unreadable
            for group in self.groups:
                self._replan(group)
            self._rename_outputs()
            self.phase = "ready"
            self.scan = None
        self._log(f"Ready: {len(self.groups)} sessions to merge")

    def _scan_cancelled(self) -> None:
        with self.lock:
            self.phase = "idle"
            self.scan = None
            self.groups, self.singles = [], []
        self._log("Scan cancelled", "warn")

    # ---- planning --------------------------------------------------------

    def _build_group(self, index: int, raw: dict) -> dict:
        clips = []
        for n, (sf, info) in enumerate(raw["members"]):
            clips.append({
                "id": n,
                "info": info,
                "source": sf,
                "included": True,
            })
        return {
            "id": index,
            "date": raw["date"],
            "clips": clips,
            "enabled": True,
            "separate": raw["separate"],  # one format of a mixed day; may be a lone clip
            "target": None,          # user override (w, h); None = recommended
            "plan": None,
        }

    def _replan(self, group: dict) -> None:
        infos = [c["info"] for c in group["clips"] if c["included"]]
        if len(infos) < (1 if group["separate"] else 2):
            group["plan"] = {"mode": "skip", "differences": [], "menu": [],
                             "target": None, "fps": None}
            return
        plan = probe.classify_group(infos)
        menu = probe.build_target_menu(infos)
        dims = [m.dimension for m in menu]
        target = tuple(group["target"]) if group["target"] else menu[0].dimension
        if group["target"] and tuple(group["target"]) not in dims:
            menu.append(probe.MenuEntry(dimension=target, label=f"{target[0]}x{target[1]} (custom)", count=None))
        group["plan"] = {
            "mode": plan.mode,
            "differences": list(plan.differences),
            "menu": [{"w": m.dimension[0], "h": m.dimension[1], "label": m.label, "count": m.count}
                     for m in menu],
            "target": target,
            "fps": probe.target_fps(infos),
        }

    def _rename_outputs(self) -> None:
        exts = []
        for g in self.groups:
            first = next((c for c in g["clips"] if c["included"]), g["clips"][0])
            exts.append(".mp4" if g["plan"]["mode"] == probe.NORMALIZE else first["info"].path.suffix)
        dated = [core.DateGroup(logical_date=g["date"]) for g in self.groups]
        for g, name in zip(self.groups, core.output_filenames(dated, exts)):
            g["output_name"] = name

    def update_group(self, gid: int, enabled=None, target=None, clip_id=None, included=None,
                     apply_target_to_all=False) -> None:
        with self.lock:
            if self.phase not in ("ready", "finished"):
                raise UserError("The plan can't be changed right now.")
            group = self._group(gid)
            if enabled is not None:
                group["enabled"] = bool(enabled)
            if clip_id is not None and included is not None:
                clip = next((c for c in group["clips"] if c["id"] == int(clip_id)), None)
                if clip is None:
                    raise UserError("Unknown clip.")
                clip["included"] = bool(included)
            if target is not None:
                try:
                    dim = probe.parse_dimension(str(target))
                except ValueError as exc:
                    raise UserError(str(exc))
                if dim[0] % 2 or dim[1] % 2:
                    raise UserError("Width and height must be even numbers for H.264.")
                targets = self.groups if apply_target_to_all else [group]
                for g in targets:
                    g["target"] = dim
            for g in self.groups:
                self._replan(g)
            self._rename_outputs()
            if self.phase == "finished":
                self.phase = "ready"
                self.job = None

    def _group(self, gid) -> dict:
        try:
            return self.groups[int(gid)]
        except (IndexError, TypeError, ValueError):
            raise UserError("Unknown session.")

    # ---- merging ---------------------------------------------------------

    def start_merge(self, output: str, encoder: str, crf, bitrate: str) -> None:
        with self.lock:
            if self._busy():
                raise UserError("Wait for the current task to finish first.")
            if encoder not in ("libx264", "h264_videotoolbox"):
                raise UserError("Unknown encoder.")
            try:
                crf = int(crf)
                if not 0 <= crf <= 51:
                    raise ValueError
            except (TypeError, ValueError):
                raise UserError("Quality (CRF) must be between 0 and 51.")
            bitrate = str(bitrate or "12M").strip().upper()
            if not bitrate[:-1].replace(".", "", 1).isdigit() and not bitrate.isdigit():
                raise UserError("Bitrate should look like 12M or 8000K.")

            out = Path(os.path.expanduser(output or "")).resolve()
            try:
                out.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise UserError(f"Can't create the output folder: {exc.strerror}")
            if not os.access(out, os.W_OK):
                raise UserError("The output folder isn't writable.")

            todo = [g for g in self.groups if g["enabled"] and g["plan"]["mode"] != "skip"]
            if not todo:
                raise UserError("Select at least one session with two or more clips.")

            self.settings.update(output=str(out), encoder=encoder, crf=crf, bitrate=bitrate)
            save_settings(self.settings)

            self.error = None
            self.phase = "running"
            self.job = {
                "started": time.time(),
                "finished": None,
                "output_dir": str(out),
                "encoder": encoder,
                "order": [g["id"] for g in todo],
                "status": {g["id"]: {"state": "queued", "progress": 0.0, "detail": "",
                                     "output": None, "error": None} for g in todo},
                "weights": {g["id"]: self._weight(g) for g in todo},
                "cancelled": False,
            }
            self._start(self._merge, todo, out, encoder, crf, bitrate)

    @staticmethod
    def _weight(group) -> float:
        duration = sum(c["info"].duration for c in group["clips"] if c["included"])
        # Re-encoding costs far more per second of footage than a stream copy.
        return max(duration, 0.1) * (8.0 if group["plan"]["mode"] == probe.NORMALIZE else 1.0)

    def _merge(self, todo, out: Path, encoder, crf, bitrate) -> None:
        self._keep_awake(True)
        try:
            for group in todo:
                if self.cancel_event.is_set():
                    break
                self._merge_one(group, out, encoder, crf, bitrate)
        finally:
            self._keep_awake(False)
            with self.lock:
                for status in self.job["status"].values():
                    if status["state"] in ("queued", "running"):
                        status["state"] = "cancelled"
                self.job["finished"] = time.time()
                self.job["cancelled"] = self.cancel_event.is_set()
                self.phase = "finished"
            states = [s["state"] for s in self.job["status"].values()]
            self._log(f"Finished: {states.count('done')} merged, {states.count('failed')} failed, "
                      f"{states.count('cancelled')} cancelled")

    def _merge_one(self, group, out: Path, encoder, crf, bitrate) -> None:
        gid = group["id"]
        status = self.job["status"][gid]
        infos = [c["info"] for c in group["clips"] if c["included"]]
        plan = group["plan"]
        output_path = out / group["output_name"]
        with self.lock:
            status.update(state="running", detail="Starting")
        self._log(f"{group['output_name']}: merging {len(infos)} clips "
                  f"({'re-encode' if plan['mode'] == probe.NORMALIZE else 'stream copy'})")

        def on_progress(fraction):
            with self.lock:
                status["progress"] = fraction

        def on_clip(index, total, clip):
            with self.lock:
                status["detail"] = f"Re-encoding clip {index + 1} of {total} · {clip.path.name}"

        def on_check():
            with self.lock:
                status["detail"] = "Checking the result"

        def log(message):
            self._log(f"{group['output_name']}: {message.strip()}",
                      "error" if "fail" in message.lower() else "info")

        try:
            encode = plan["mode"] == probe.NORMALIZE
            if not encode:
                with self.lock:
                    status["detail"] = ("Joining clips (lossless stream copy)" if len(infos) > 1
                                        else "Copying the clip")
            ok = joins.save(
                self.ffmpeg, infos, output_path,
                target=tuple(plan["target"]) if encode else None, fps=plan["fps"],
                on_progress=on_progress, on_clip=on_clip, on_check=on_check,
                cancel=self.cancel_event, log=log, encoder=encoder, crf=crf, bitrate=bitrate)
        except merge_mod.MergeCancelled:
            with self.lock:
                status.update(state="cancelled", detail="Cancelled")
            self._log(f"{group['output_name']}: cancelled", "warn")
            return
        except OSError as exc:
            ok = False
            log(f"failed: {exc}")

        with self.lock:
            if ok:
                status.update(state="done", progress=1.0, detail="Done", output=str(output_path))
                self.outputs.add(str(output_path))
            else:
                last = next((e["msg"] for e in reversed(self.log) if e["level"] == "error"), "")
                status.update(state="failed", detail="Failed", error=last or "ffmpeg failed")
        self._log(f"{group['output_name']}: {'done' if ok else 'failed'}", "info" if ok else "error")

    def _keep_awake(self, on: bool) -> None:
        """Stop the Mac from idle-sleeping mid-merge (released afterwards)."""
        if not IS_MAC:
            return
        if on and self.caffeinate is None and shutil.which("caffeinate"):
            try:
                self.caffeinate = subprocess.Popen(
                    ["caffeinate", "-i", "-w", str(os.getpid())],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                self.caffeinate = None
        elif not on and self.caffeinate is not None:
            self.caffeinate.terminate()
            self.caffeinate = None

    def cancel(self) -> None:
        with self.lock:
            if self._busy():
                self.cancel_event.set()
                self._log("Cancelling…", "warn")

    def reset(self) -> None:
        with self.lock:
            if self._busy():
                raise UserError("Cancel the current task first.")
            self.phase = "idle"
            self.groups, self.singles, self.unreadable = [], [], []
            self.job = None
            self.error = None
            self.log.clear()

    # ---- thumbnails ------------------------------------------------------

    def thumbnail(self, gid, cid) -> bytes:
        with self.lock:
            group = self._group(gid)
            clip = next((c for c in group["clips"] if c["id"] == int(cid)), None)
            if clip is None:
                raise UserError("Unknown clip.")
            info = clip["info"]
            key = str(info.path)
            if key in self.thumbs:
                return self.thumbs[key]
        seek = min(1.0, info.duration / 2) if info.duration else 0
        cmd = [self.ffmpeg, "-v", "error", "-ss", f"{seek:.2f}", "-i", str(info.path),
               "-frames:v", "1", "-vf", "scale=320:-2", "-f", "image2", "-c:v", "mjpeg",
               "-q:v", "5", "pipe:1"]
        with self.thumb_slots:
            try:
                done = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
                data = done.stdout if done.returncode == 0 else b""
            except (OSError, subprocess.TimeoutExpired):
                data = b""
        with self.lock:
            self.thumbs[key] = data
        return data

    # ---- serialization ---------------------------------------------------

    def snapshot(self) -> dict:
        with self.lock:
            out_dir = Path(self.job["output_dir"] if self.job else self.settings["output"])
            groups = [self._group_json(g, out_dir) for g in self.groups]
            job = None
            if self.job:
                weights = self.job["weights"]
                total = sum(weights.values()) or 1.0
                job = {
                    "started": self.job["started"],
                    "finished": self.job["finished"],
                    "output_dir": self.job["output_dir"],
                    "cancelled": self.job["cancelled"],
                    "order": self.job["order"],
                    "status": {str(k): v for k, v in self.job["status"].items()},
                    "progress": sum(weights[k] * s["progress"]
                                    for k, s in self.job["status"].items()) / total,
                }
            return {
                "phase": self.phase,
                "error": self.error,
                "source": self.source,
                "scan": dict(self.scan) if self.scan else None,
                "groups": groups,
                "singles": list(self.singles),
                "unreadable": list(self.unreadable),
                "job": job,
                "log": list(self.log)[-200:],
                "settings": dict(self.settings),
                "disk": _disk(out_dir),
                "now": time.time(),
            }

    def _group_json(self, g, out_dir: Path) -> dict:
        included = [c for c in g["clips"] if c["included"]]
        plan = g["plan"]
        target = tuple(plan["target"]) if plan["target"] else None
        return {
            "id": g["id"],
            "date": g["date"],
            "enabled": g["enabled"],
            "separate": g["separate"],
            "output_name": g["output_name"],
            "output_exists": (out_dir / g["output_name"]).exists(),
            "mode": plan["mode"],
            "differences": plan["differences"],
            "menu": plan["menu"],
            "target": list(target) if target else None,
            "target_is_custom": g["target"] is not None,
            "fps": plan["fps"],
            "duration": sum(c["info"].duration for c in included),
            "bytes": sum(c["source"].size for c in included),
            "clip_count": len(included),
            "start": min((c["source"].time for c in g["clips"]), default=0),
            "end": max((c["source"].time + c["info"].duration for c in g["clips"]), default=0),
            "clips": [_clip_json(c, target) for c in g["clips"]],
        }


def _clip_json(c, target) -> dict:
    info, sf = c["info"], c["source"]
    return {
        "id": c["id"],
        "name": info.path.name,
        "path": str(info.path),
        "included": c["included"],
        "time": sf.time,
        "bytes": sf.size,
        "width": info.display_size[0],
        "height": info.display_size[1],
        "rotate": info.rotate,
        "fps": info.fps,
        "duration": info.duration,
        "video_codec": info.video_codec,
        "audio_codec": info.audio_codec,
        "audio_rate": info.audio_sample_rate,
        "audio_layout": info.audio_layout,
        "letterboxed": bool(target) and tuple(info.display_size) != tuple(target),
    }


def _single_json(sf) -> dict:
    return {"name": sf.path.name, "path": str(sf.path), "date": sf.logical_date,
            "time": sf.time, "bytes": sf.size}


def _disk(path: Path):
    probe_path = path
    while not probe_path.exists() and probe_path != probe_path.parent:
        probe_path = probe_path.parent
    try:
        usage = shutil.disk_usage(probe_path)
        return {"free": usage.free, "total": usage.total}
    except OSError:
        return None


# --------------------------------------------------------------------------
# Native helpers (macOS)
# --------------------------------------------------------------------------

def pick_folder(prompt: str, start: str = ""):
    """Show the native macOS folder chooser. Returns a path, or None if cancelled."""
    if not IS_MAC:
        raise UserError("The folder chooser is only available on macOS; type a path instead.")
    script = ['activate']
    default = ""
    if start and Path(start).expanduser().is_dir():
        escaped = str(Path(start).expanduser()).replace("\\", "\\\\").replace('"', '\\"')
        default = f' default location (POSIX file "{escaped}")'
    safe_prompt = prompt.replace('"', "'")
    script.append(f'POSIX path of (choose folder with prompt "{safe_prompt}"{default})')
    args = ["osascript"]
    for line in script:
        args += ["-e", line]
    done = subprocess.run(args, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        return None  # user pressed Cancel
    path = done.stdout.strip()
    return path.rstrip("/") or "/"


def reveal(path: str, open_file: bool = False) -> None:
    if not IS_MAC:
        raise UserError("Only supported on macOS.")
    subprocess.run(["open", path] if open_file else ["open", "-R", path],
                   stdin=subprocess.DEVNULL, capture_output=True)


# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------

def make_handler(session: Session, token: str, port_ref: dict):
    allowed_hosts = None

    class Handler(BaseHTTPRequestHandler):
        server_version = "VideoMerger"

        def log_message(self, fmt, *args):  # keep the terminal quiet
            pass

        # ---- guards ----

        def _host_ok(self) -> bool:
            nonlocal allowed_hosts
            if allowed_hosts is None:
                p = port_ref["port"]
                allowed_hosts = {f"127.0.0.1:{p}", f"localhost:{p}"}
            return self.headers.get("Host", "") in allowed_hosts  # blocks DNS rebinding

        def _authed(self, query=None) -> bool:
            supplied = self.headers.get("X-VideoMerger-Token") or (query or {}).get("token", [""])[0]
            return secrets.compare_digest(supplied or "", token)

        # ---- responses ----

        def _send(self, status, body: bytes, ctype: str, extra=None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, payload, status=200):
            self._send(status, json.dumps(payload).encode(), "application/json",
                       {"Cache-Control": "no-store"})

        def _error(self, status, message):
            self._json({"error": message}, status)

        # ---- routing ----

        def do_GET(self):
            if not self._host_ok():
                return self._error(HTTPStatus.FORBIDDEN, "Bad host")
            url = urlparse(self.path)
            query = parse_qs(url.query)

            if url.path in ("/", "/index.html"):
                html = (UI_DIR / "index.html").read_text().replace("__TOKEN__", token)
                return self._send(200, html.encode(), "text/html; charset=utf-8",
                                  {"Cache-Control": "no-store",
                                   "Content-Security-Policy":
                                       "default-src 'self'; img-src 'self' data:; "
                                       "style-src 'self'; script-src 'self'; frame-ancestors 'none'"})
            if url.path.startswith("/static/"):
                return self._static(url.path[len("/static/"):])
            if url.path == "/api/state":
                if not self._authed():
                    return self._error(HTTPStatus.UNAUTHORIZED, "Missing token")
                return self._json(session.snapshot())
            if url.path == "/api/thumb":
                if not self._authed(query):
                    return self._error(HTTPStatus.UNAUTHORIZED, "Missing token")
                try:
                    data = session.thumbnail(query.get("g", [""])[0], query.get("c", [""])[0])
                except UserError as exc:
                    return self._error(404, str(exc))
                if not data:
                    return self._send(204, b"", "image/jpeg")
                return self._send(200, data, "image/jpeg", {"Cache-Control": "private, max-age=3600"})
            return self._error(404, "Not found")

        def _static(self, name):
            path = (UI_DIR / name).resolve()
            if UI_DIR not in path.parents or not path.is_file():
                return self._error(404, "Not found")
            ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            self._send(200, path.read_bytes(), ctype, {"Cache-Control": "no-cache"})

        def do_POST(self):
            if not self._host_ok():
                return self._error(HTTPStatus.FORBIDDEN, "Bad host")
            if not self._authed():
                return self._error(HTTPStatus.UNAUTHORIZED, "Missing token")
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}") if length else {}
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._error(400, "Invalid JSON")

            route = urlparse(self.path).path
            try:
                result = self._dispatch(route, body)
            except UserError as exc:
                return self._error(400, str(exc))
            except Exception as exc:
                traceback.print_exc()
                return self._error(500, f"Unexpected error: {exc}")
            if result is None:
                result = session.snapshot()
            return self._json(result)

        def _dispatch(self, route, body):
            if route == "/api/scan":
                session.start_scan(body.get("directory"), body.get("output"),
                                   body.get("extensions"), body.get("proximity"),
                                   bool(body.get("combine_mixed")))
            elif route == "/api/merge":
                session.start_merge(body.get("output"), body.get("encoder"),
                                    body.get("crf"), body.get("bitrate"))
            elif route == "/api/group":
                session.update_group(body.get("id"), enabled=body.get("enabled"),
                                     target=body.get("target"), clip_id=body.get("clip"),
                                     included=body.get("included"),
                                     apply_target_to_all=bool(body.get("all")))
            elif route == "/api/cancel":
                session.cancel()
            elif route == "/api/reset":
                session.reset()
            elif route == "/api/pick-folder":
                return {"path": pick_folder(str(body.get("prompt") or "Choose a folder"),
                                            str(body.get("start") or ""))}
            elif route == "/api/reveal":
                path = str(body.get("path") or "")
                with session.lock:
                    known = path in session.outputs or (
                        session.job and path == session.job["output_dir"])
                if not known:
                    raise UserError("Only merged files can be opened from here.")
                reveal(path, open_file=bool(body.get("open")))
                return {"ok": True}
            else:
                raise UserError("Unknown action.")
            return None

    return Handler


def main():
    parser = argparse.ArgumentParser(description="VideoMerger user interface")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true", help="Don't open a browser window.")
    args = parser.parse_args()

    try:
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        print(f"Error: could not locate ffmpeg via imageio-ffmpeg: {exc}")
        sys.exit(1)

    session = Session(ffmpeg)
    token = secrets.token_urlsafe(24)
    port_ref = {"port": args.port}
    handler = make_handler(session, token, port_ref)

    server = None
    for port in range(args.port, args.port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), handler)
            port_ref["port"] = port
            break
        except OSError:
            continue
    if server is None:
        print(f"Error: no free port between {args.port} and {args.port + 19}.")
        sys.exit(1)
    server.daemon_threads = True

    url = f"http://127.0.0.1:{port_ref['port']}/"
    print(f"VideoMerger is running at {url}")
    print("Keep this window open while you work. Press Ctrl+C to quit.")

    def shutdown(*_):
        session.cancel()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        session.cancel()
        if session.worker is not None:
            session.worker.join(timeout=5)  # lets ffmpeg die and partial files get removed
        server.server_close()
        print("\nVideoMerger stopped.")


if __name__ == "__main__":
    main()
