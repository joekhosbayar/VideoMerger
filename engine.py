"""The importer behind the Mac app, as JSON lines over stdin and stdout.

Commands (one JSON object per line):
    {"cmd": "cards", "archive": PATH}
    {"cmd": "scan", "source": PATH, OPTIONS}
    {"cmd": "plan", OPTIONS}                    same clips, different choices
    {"cmd": "save", "dates": [...], OPTIONS}
    {"cmd": "cancel"}
OPTIONS are archive, excluded (clip ids), combine (dates), beside (dates), fast.

Closing stdin cancels the current work and ends the process, so a crashed or
closed app never leaves an import running.
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import sys
import threading
import traceback
from dataclasses import replace
from pathlib import Path

import imageio_ffmpeg

import importer
import probe
from importer import ImportProblem
from merge import MergeCancelled

# Share of one video's progress bar: (start, length) of each step.
_JOIN_STEPS = {"copying to this Mac": (0, .30), "joining": (.30, .08), "checking every frame": (.38, .08),
               "checking playback": (.46, .04), "saving to the drive": (.50, .50)}
_ENCODE_STEPS = {"copying to this Mac": (0, .08), "re-encoding": (.08, .77), "checking playback": (.85, .02),
                 "saving to the drive": (.87, .13)}
# What the person reads for each step.
_STEP_TEXT = {"copying to this Mac": "Copying to this Mac", "joining": "Joining clips",
              "re-encoding": "Re-encoding", "checking every frame": "Checking every frame",
              "checking playback": "Checking playback", "saving to the drive": "Saving and reading back"}


def free_space(path):
    path = Path(path)
    while not path.exists() and path != path.parent:
        path = path.parent
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


class Engine:
    def __init__(self, emit, work=None):
        self.emit = emit
        self.work = Path(work or os.environ.get("VIDEOMERGER_WORK", "~/.videomerger-import")).expanduser()
        self.ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        self.cancel = threading.Event()
        self.card = None

    # ------------------------------------------------------------ commands

    def handle(self, message):
        kind = message.get("cmd")
        try:
            if kind == "cards":
                cards = importer.find_cards(exclude=message.get("archive"))
                self.emit(event="cards", cards=[str(c) for c in cards])
            elif kind == "scan":
                self.scan(message)
            elif kind == "plan":
                self.plan(message)
            elif kind == "save":
                self.save(message)
            else:
                raise ImportProblem(f"Unknown command: {kind}")
        except MergeCancelled:
            self.emit(event="cancelled", during=kind)
        except (ImportProblem, OSError) as exc:
            self.emit(event="problem", during=kind, message=str(exc))
        except Exception as exc:
            traceback.print_exc()
            self.emit(event="problem", during=kind, message=f"Something unexpected went wrong: {exc}")

    def scan(self, message):
        source = Path(message["source"])
        archive = Path(message["archive"])
        if not source.is_dir():
            raise ImportProblem(f"That folder is not there: {source}")
        if importer._inside(source, archive) or importer._inside(archive, source):
            raise ImportProblem("The videos are already inside the destination folder. "
                                "Choose a different folder or destination.")

        def reading(index, total):
            if self.cancel.is_set():
                raise MergeCancelled()
            self.emit(event="scanning", done=index, total=total)

        self.card = None
        self.card = importer.read_card(source, self.ffmpeg, reading)
        self.plan(message)

    def days(self, message, ledger):
        excluded = set(message.get("excluded") or ())
        card = replace(self.card, clips=[c for c in self.card.clips if c.rel not in excluded])
        return importer.make_plan(card, message["archive"], ledger, set(message.get("beside") or ()),
                                  set(message.get("combine") or ()))

    def plan(self, message):
        if self.card is None:
            raise ImportProblem("Choose a folder first.")
        archive = Path(message["archive"])
        ledger = importer.Ledger(self.work / "saved.json")
        planned = {day.date: day for day in self.days(message, ledger)}
        saved = ledger.saved_clips(archive)
        by_date = {}
        for clip in self.card.clips:
            by_date.setdefault(clip.logical_date, []).append(clip)
        problem = None
        try:
            importer.check_archive(archive)
        except (ImportProblem, OSError) as exc:
            problem = str(exc)
        self.emit(event="plan", source=str(self.card.root), archive=str(archive), archive_problem=problem,
                  free=free_space(archive), photos=len(self.card.others),
                  duplicates=len(self.card.duplicates),
                  days=[self.day_json(date, clips, planned.get(date), saved, message, archive)
                        for date, clips in sorted(by_date.items())])

    def day_json(self, date, clips, day, saved, message, archive):
        new = day.clips if day else []
        differences = probe.classify_group([c.info for c in new]).differences if new else ()
        if new:
            status = "held" if day.held else "ready"
        elif all(c.key in saved for c in clips):
            status = "saved"
        else:
            status = "empty"  # left out, unreadable, or a mix of those and saved
        excluded = set(message.get("excluded") or ())
        return {
            "date": date, "status": status, "mixed": bool(differences), "differences": list(differences),
            "combined": date in (message.get("combine") or ()) and bool(differences),
            "existing": [str(p.relative_to(archive)) for p in day.existing] if day else [],
            "videos": [{"name": p.filename, "clips": [c.rel for c in p.clips], "encode": bool(p.target),
                        "path": str(archive / date[:4] / p.filename)} for p in (day.parts if day else [])],
            "clips": [self.clip_json(c, saved, excluded) for c in clips],
        }

    @staticmethod
    def clip_json(clip, saved, excluded):
        state = ("saved" if clip.key in saved else "broken" if clip.problem
                 else "excluded" if clip.rel in excluded else "new")
        info = clip.info
        return {
            "id": clip.rel, "name": clip.path.name, "path": str(clip.path), "size": clip.size,
            "time": clip.time, "state": state, "problem": clip.problem or None, "file": saved.get(clip.key),
            "date_uncertain": clip.date_source in ("file date", "video details"),
            "duration": info.duration if info else 0,
            "width": info.display_size[0] if info else 0, "height": info.display_size[1] if info else 0,
            "fps": info.fps if info else 0, "bit_depth": info.bit_depth if info else 8,
        }

    def save(self, message):
        if self.card is None:
            raise ImportProblem("Choose a folder first.")
        archive = Path(message["archive"])
        importer.check_archive(archive)
        dates = set(message["dates"])
        failed = saved = 0
        stopped = None
        with importer.work_lock(self.work):
            ledger = importer.Ledger(self.work / "saved.json")
            ledger.settle(archive)
            parts = [p for day in self.days(message, ledger) if day.date in dates and not day.held
                     for p in day.parts]
            self.emit(event="saving", videos=[{"name": p.filename, "size": sum(c.size for c in p.clips)}
                                              for p in parts])
            for part in parts:
                try:
                    if self.cancel.is_set():
                        raise MergeCancelled()
                    self.save_one(part, archive, ledger, bool(message.get("fast")))
                    saved += 1
                except MergeCancelled:
                    stopped = "cancelled"
                    break
                except (ImportProblem, OSError) as exc:
                    failed += 1
                    self.emit(event="video", name=part.filename, state="failed", message=str(exc))
                    try:
                        importer.check_archive(archive)
                    except (ImportProblem, OSError):
                        stopped = "disconnected"
                        break
        self.emit(event="finished", saved=saved, failed=failed, stopped=stopped)
        self.plan(message)

    def save_one(self, part, archive, ledger, fast):
        steps = _ENCODE_STEPS if part.target else _JOIN_STEPS
        size = sum(c.size for c in part.clips) or 1
        where = {"step": "", "bytes": 0, "last": -1.0}

        def report(share):
            start, length = steps.get(where["step"], (0, 0))
            progress = start + length * min(share, 1)
            if progress - where["last"] >= .002:
                where["last"] = progress
                self.emit(event="video", name=part.filename, state="working", progress=round(progress, 4),
                          step=_STEP_TEXT.get(where["step"], where["step"]))

        def on_step(text):
            where.update(step=text, bytes=0, last=-1.0)
            report(0)

        def on_bytes(count):
            where["bytes"] += count
            report(where["bytes"] / (2 * size))

        encoding = {}
        if fast:
            pixels = part.target[0] * part.target[1] if part.target else 0
            encoding = {"encoder": "h264_videotoolbox", "bitrate": "60M" if pixels > 4_000_000 else "20M"}
        target = importer.save_part(part, self.card, archive, ledger, self.work / "clips", self.ffmpeg,
                                    on_step, on_bytes, on_fraction=report, cancel=self.cancel, **encoding)
        self.emit(event="video", name=part.filename, state="done", progress=1, path=str(target))


def main():
    # Anything printed by accident must not end up in the protocol.
    out = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    sys.stdout = sys.stderr
    lock = threading.Lock()

    def emit(**message):
        with lock:
            try:
                out.write(json.dumps(message) + "\n")
                out.flush()
            except (BrokenPipeError, ValueError):
                engine.cancel.set()  # the app is gone

    engine = Engine(emit)
    jobs = queue.Queue()

    def work():
        while True:
            message = jobs.get()
            if message is None:
                return
            engine.cancel.clear() if not closing.is_set() else None
            engine.handle(message)

    closing = threading.Event()
    worker = threading.Thread(target=work)
    worker.start()
    emit(event="ready", ffmpeg=engine.ffmpeg)
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if message.get("cmd") == "cancel":
            engine.cancel.set()
        else:
            jobs.put(message)
    closing.set()
    engine.cancel.set()
    jobs.put(None)
    worker.join()


if __name__ == "__main__":
    main()
