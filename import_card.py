"""Save a camera card to the archive drive, one joined video per day.

    python import_card.py                  finds the card, asks, then saves
    python import_card.py FOLDER           the same for any folder and its subfolders
    python import_card.py --dry-run        only shows what would happen
"""
from __future__ import annotations

import argparse
import fcntl
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import imageio_ffmpeg

import importer
from importer import ImportProblem

DEFAULT_DRIVE = "/Volumes/My Passport/Photos and Videos/Digital Cameras/Videos"
DEFAULT_WORK = "~/.videomerger-import"


def build_parser():
    parser = argparse.ArgumentParser(
        description="Save the videos on a camera card to the drive, one video per day. "
                    "The card is never changed and nothing on the drive is replaced.")
    parser.add_argument("card", nargs="?", help="Card or folder of clips. Found automatically if omitted.")
    parser.add_argument("--drive", default=DEFAULT_DRIVE,
                        help="Archive folder that holds the year folders. Default: %(default)s")
    parser.add_argument("--dry-run", action="store_true", help="Show the plan and stop.")
    parser.add_argument("-y", "--yes", action="store_true", help="Save every new day without asking.")
    parser.add_argument("--add-beside", action="store_true",
                        help="For dates the drive already has, save the card's video beside it as _02.")
    parser.add_argument("--work", default=DEFAULT_WORK,
                        help="Where temporary copies and the import record live. Default: %(default)s")
    return parser


def gigabytes(size):
    return f"{size / 1e9:.1f} GB" if size >= 1e8 else f"{size / 1e6:.1f} MB"


def plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def pretty(date):
    day = datetime.strptime(date, "%Y-%m-%d")
    return f"{day:%A, %B} {day.day}, {day.year}"


def choose_card(archive):
    cards = importer.find_cards(exclude=archive)
    if not cards:
        raise ImportProblem("No camera card found. Insert the card and try again, "
                            "or give its folder: python import_card.py /path/to/clips")
    if len(cards) > 1:
        names = "\n".join(f"  {c}" for c in cards)
        raise ImportProblem(f"More than one card is connected:\n{names}\nGive the one to use.")
    return cards[0]


def show_plan(days, archive):
    ready = []
    print()
    for day in days:
        total = len(day.clips) + len(day.saved) + len(day.broken)
        if day.clips and not day.held:
            ready.append(day)
            names = ", ".join(p.filename for p in day.parts)
            print(f"{len(ready):3}. {pretty(day.date)}: {plural(len(day.clips), 'clip')}, "
                  f"{gigabytes(day.size)} -> {day.date[:4]}/{names}")
            if any(c.date_source in ("file date", "video details") for c in day.clips):
                print("       The camera left no local date, so this one may be off. Please check it.")
            if len(day.parts) > 1:
                print("       Different formats that day, so they stay as separate videos.")
        elif day.held:
            print(f"  -  {pretty(day.date)}: {plural(len(day.clips), 'clip')} NOT included. "
                  "The drive already has this date:")
            for path in day.existing[:5]:
                print(f"       {path.relative_to(archive)}")
        elif day.saved and len(day.saved) == total:
            print(f"  -  {pretty(day.date)}: already saved")
        for clip in day.broken:
            print(f"       {clip.rel} {clip.problem}")
    return ready


def pick_days(ready):
    print("\nPress Enter to save all of these, or type the numbers you want (1,3). q quits.")
    try:
        answer = input("> ").strip().lower()
    except EOFError:
        return []
    if not answer:
        return ready
    if answer in ("q", "quit", "n", "no"):
        return []
    try:
        wanted = {int(x) for x in answer.split(",") if x.strip()}
    except ValueError:
        raise ImportProblem("Please type numbers separated by commas. Nothing was saved.")
    if not wanted or not wanted <= set(range(1, len(ready) + 1)):
        raise ImportProblem(f"Please choose from 1 to {len(ready)}. Nothing was saved.")
    return [day for number, day in enumerate(ready, 1) if number in wanted]


class Progress:
    def __init__(self, label, total):
        self.label, self.total, self.done, self.text = label, total, 0, ""
        self.live = sys.stdout.isatty()

    def step(self, text):
        self.text, self.done = text, 0
        self.draw() if self.live else print(f"  {self.label}: {text}")

    def bytes(self, count):
        self.done += count
        self.draw()

    def draw(self):
        if self.live:
            share = f" {min(99, 100 * self.done // self.total)}%" if self.done and self.total else ""
            print(f"\r  {self.label}: {self.text}{share}\033[K", end="", flush=True)

    def end(self, text):
        print(f"{chr(13) if self.live else ''}  {self.label}: {text}{chr(27) + '[K' if self.live else ''}")


def summary(card, archive, ledger, is_card=True):
    """Say plainly whether everything on the card is on the drive."""
    saved = ledger.saved_clips(archive)
    left = [c for c in card.clips if c.key not in saved]
    print()
    keep, place = ("KEEP THE CARD", "card") if is_card else ("KEEP THE ORIGINALS", "folder")
    if left:
        print(f"{keep}. {plural(len(left), 'clip')} not saved yet:")
        for clip in left[:20]:
            print(f"  {clip.rel} ({clip.logical_date}, {clip.problem or 'not saved'})")
        if len(left) > 20:
            print(f"  and {len(left) - 20} more")
    else:
        print(f"Done. All {plural(len(card.clips), 'clip')} in the {place} are on the drive and checked.")
    if card.others:
        print(f"The {place} also has {plural(len(card.others), 'photo or other file')} "
              "that this does not copy. Save those before erasing anything.")
    if not left:
        print("The drive is now the only other copy. Keep the originals until the videos are on YouTube too.")
    return not left


def run(args):
    archive = Path(args.drive).expanduser()
    work = Path(args.work).expanduser()
    if not archive.is_dir():
        importer.check_archive(archive)
    if not args.dry_run:
        importer.check_archive(archive)
    source = Path(args.card).expanduser() if args.card else choose_card(archive)
    if not source.is_dir():
        raise ImportProblem(f"That folder is not there: {source}")
    if importer._inside(source, archive) or importer._inside(archive, source):
        raise ImportProblem("The source and the drive folder overlap. Nothing was copied.")

    lock = None
    if not args.dry_run:
        work.mkdir(parents=True, exist_ok=True)
        lock = open(work / "lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ImportProblem("An import is already running.")

    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    ledger = importer.Ledger(work / "saved.json")
    if not args.dry_run:
        ledger.settle(archive)

    print(f"From:  {source}\nDrive: {archive}")

    def reading(index, total):
        if sys.stdout.isatty():
            print(f"\rReading clip {index} of {total}\033[K", end="\n" if index == total else "", flush=True)

    card = importer.read_card(source, ffmpeg_exe, reading)
    if not card.clips:
        print("No videos found there.")
        return 0
    days = importer.make_plan(card, archive, ledger, args.add_beside)
    ready = show_plan(days, archive)
    if card.duplicates:
        print(f"\n{plural(len(card.duplicates), 'exact duplicate')} will be used only once:")
        for extra, kept in card.duplicates[:10]:
            print(f"  {extra.rel} is the same video as {kept.rel}")
    if any(day.held for day in days):
        print("\nIf those are different videos, run again with --add-beside to keep both.")
    if args.dry_run:
        print("\nPreview only. Nothing was copied.")
        return 0

    chosen = ready if args.yes or not ready else pick_days(ready)
    failed = False
    if chosen:
        print()
        if sys.platform == "darwin":
            subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
    for day in chosen:
        for part in day.parts:
            progress = Progress(part.filename, 2 * sum(c.size for c in part.clips))
            try:
                importer.save_part(part, card, archive, ledger, work / "clips", ffmpeg_exe,
                                   progress.step, progress.bytes)
                progress.end("saved and checked")
            except (ImportProblem, OSError) as exc:
                failed = True
                try:
                    importer.check_archive(archive)
                except (ImportProblem, OSError):
                    progress.end("NOT SAVED")
                    raise ImportProblem(
                        "The drive was disconnected. KEEP THE ORIGINALS.\n"
                        "Reconnect the drive and run the same command to continue.")
                progress.end(f"NOT SAVED. {exc}")
    complete = summary(card, archive, ledger, is_card=not args.card)
    return 0 if complete and not failed else 1


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except ImportProblem as exc:
        print(f"\n{exc}")
        return 1
    except KeyboardInterrupt:
        print("\nStopped. The original clips are unchanged. Run the same command to continue.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
