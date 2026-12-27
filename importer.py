"""Save the videos on a camera card to the archive drive, one file per day.

Rules this module must never break:
  * the card is only ever read;
  * nothing already on the drive is replaced or removed;
  * a video counts as saved only after it was read back from the drive and
    matched;
  * video is never re-encoded.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import core
import merge
import probe

CHUNK = 8 * 1024 * 1024
SPACE_MARGIN = 1024 ** 3
PARTIAL_PREFIX = ".videomerger-partial-"
F_NOCACHE = 48  # macOS: bypass the file cache so a check reads the real disk

_NAME_DATE_RE = re.compile(
    r"(?<!\d)((?:19|20)\d\d)([-_]?)(0[1-9]|1[0-2])\2(0[1-9]|[12]\d|3[01])"
    r"(?:[-_ T]?([01]\d|2[0-3])([0-5]\d)([0-5]\d))?(?!\d)")
_OLD_FOLDER_RE = re.compile(r"^(\d{1,2})-(\d{1,2})-((?:19|20)\d\d)(?!\d)")


class ImportProblem(Exception):
    """Something the person can act on. The message is shown as is."""


# --------------------------------------------------------------- recording dates

def parse_avchd_time(h264: bytes):
    """Recording time that AVCHD camcorders store in the video stream itself."""
    data = h264.replace(b"\x00\x00\x03", b"\x00\x00")  # undo H.264 escaping
    start = data.find(b"MDPM")
    if start < 0 or start + 5 > len(data):
        return None
    tags = {}
    pos = start + 5
    for _ in range(data[start + 4]):
        if pos + 5 > len(data):
            break
        tags[data[pos]] = data[pos + 1:pos + 5]
        pos += 5
    if 0x18 not in tags or 0x19 not in tags:
        return None
    text = (tags[0x18][1:] + tags[0x19]).hex()  # binary-coded YYYYMMDDHHMMSS
    try:
        return datetime.strptime(text, "%Y%m%d%H%M%S").timestamp()
    except (ValueError, OverflowError):
        return None


def embedded_time(path, ffmpeg_exe):
    cmd = [ffmpeg_exe, "-v", "error", "-i", str(path), "-map", "0:v:0", "-c", "copy",
           "-frames:v", "5", "-f", "h264", "-"]
    try:
        done = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True)
    except OSError:
        return None
    return parse_avchd_time(done.stdout)


def name_time(name: str):
    match = _NAME_DATE_RE.search(name)
    if not match:
        return None
    year, _, month, day, hour, minute, second = match.groups()
    try:
        return datetime(int(year), int(month), int(day), int(hour or 12),
                        int(minute or 0), int(second or 0)).timestamp()
    except ValueError:
        return None


_APPLE_DATE_RE = re.compile(
    r"com\.apple\.quicktime\.creationdate\s*:\s*(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)")
_CREATION_RE = re.compile(r"creation_time\s*:\s*(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)")


def parse_container_time(report: str):
    """(timestamp, source) from the date a phone or camera wrote inside the file.

    Apple's tag is the local time where the video was taken, so its date holds
    wherever this Mac is. creation_time is UTC and only says the local date if
    the video was taken in this Mac's time zone.
    """
    match = _APPLE_DATE_RE.search(report)
    zone, source = "", "camera"
    if not match:
        match = _CREATION_RE.search(report)
        zone, source = "+0000", "video details"
    if not match:
        return None
    try:
        when = datetime.strptime(match.group(1) + zone, "%Y-%m-%dT%H:%M:%S" + ("%z" if zone else ""))
        # Unset camera clocks show up as 1904 or 1970.
        return (when.timestamp(), source) if when.year >= 2000 else None
    except (ValueError, OverflowError):
        return None


def container_time(path, ffmpeg_exe):
    try:
        done = subprocess.run([ffmpeg_exe, "-i", str(Path(path).absolute())], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, errors="replace")
    except OSError:
        return None
    return parse_container_time(done.stderr)


def recorded_time(path, ffmpeg_exe):
    """(timestamp, where it came from), most trustworthy source first."""
    path = Path(path)
    if path.suffix.lower() in (".mts", ".m2ts"):
        found = embedded_time(path, ffmpeg_exe)
        if found:
            return found, "camera"
    inside = container_time(path, ffmpeg_exe)
    if inside and inside[1] == "camera":
        return inside
    # Cameras name files in local time, so this beats a UTC stamp for travel videos.
    found = name_time(path.name)
    if found:
        return found, "file name"
    if inside:
        return inside
    stat = path.stat()
    # A copy can move either stamp later, never earlier.
    return min(core.get_creation_time(path), stat.st_mtime), "file date"


# --------------------------------------------------------------------- card

@dataclass
class Clip:
    path: Path
    rel: str
    size: int
    time: float
    date_source: str
    logical_date: str = ""
    info: object = None
    problem: str = ""
    decoder: str = ""  # fingerprint of the decoder setup, see decoder_setup()

    @property
    def key(self) -> str:
        return f"{self.path.name}|{self.size}|{int(self.time)}"


@dataclass
class Card:
    root: Path
    clips: list
    others: list  # photos and anything else that is not saved by this tool
    duplicates: list = field(default_factory=list)  # (extra copy, clip it repeats)


def find_cards(volumes="/Volumes", exclude=None) -> list:
    """Mounted volumes laid out like a camera card."""
    found = []
    try:
        volumes = sorted(Path(volumes).iterdir())
    except OSError:
        return found
    for volume in volumes:
        if volume.is_symlink():
            continue
        if exclude is not None and _inside(exclude, volume):
            continue
        try:
            names = {p.name.upper() for p in volume.iterdir()}
        except OSError:
            continue
        if names & {"DCIM", "AVCHD", "AVCHDTS"} or (volume / "PRIVATE" / "AVCHD").exists():
            found.append(volume)
    return found


def _inside(path, parent) -> bool:
    try:
        Path(path).resolve().relative_to(Path(parent).resolve())
        return True
    except ValueError:
        return False


# Index and thumbnail files a camera writes for itself.
_CAMERA_FILES = {".bdm", ".cpi", ".mpl", ".tdt", ".tid", ".cont", ".thm", ".int",
                 ".ctg", ".xml", ".bin", ".dat", ".ind", ".bup", ".bnp", ".inp", ".lrf"}


_DATE_TRUST = {"camera": 0, "file name": 1, "video details": 2, "file date": 3}


# These containers keep one decoder setup for the whole video. Transport streams
# (.mts) repeat it as they go, so they can change setup between clips.
_ONE_SETUP = {".mp4", ".mov", ".m4v", ".3gp", ".3g2", ".mkv", ".f4v"}
_SETUP_UNITS = {"h264": ("h264_mp4toannexb", "7|8"), "hevc": ("hevc_mp4toannexb", "32|33|34")}


def decoder_setup(path, info, ffmpeg_exe) -> str:
    """Fingerprint of what a player needs to decode this clip (bit depth and so on).

    Clips with different setups can be joined without an error, but everything
    after the first change is unplayable.
    """
    units = _SETUP_UNITS.get(info.video_codec)
    if not units or Path(path).suffix.lower() not in _ONE_SETUP:
        return ""
    cmd = [ffmpeg_exe, "-v", "error", "-i", str(path), "-map", "0:v:0", "-c", "copy", "-frames:v", "1",
           "-bsf:v", f"{units[0]},filter_units=pass_types={units[1]}", "-f", info.video_codec, "-"]
    done = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True)
    if done.returncode != 0 or not done.stdout:
        # Unknown setup: never join it with anything else.
        return f"unknown {path}"
    return hashlib.sha256(done.stdout).hexdigest()


def drop_duplicates(clips):
    """(unique clips, [(extra, kept)]). Only byte-for-byte copies are dropped."""
    by_size = {}
    for clip in clips:
        by_size.setdefault(clip.size, []).append(clip)
    keep, extra = [], []
    for same_size in by_size.values():
        by_hash = {}
        for clip in same_size:
            try:
                digest = file_hash(clip.path) if len(same_size) > 1 else ""
            except OSError as exc:
                raise ImportProblem(f"{clip.rel} could not be read: {exc}")
            by_hash.setdefault(digest, []).append(clip)
        for copies in by_hash.values():
            copies.sort(key=lambda c: (_DATE_TRUST[c.date_source], c.time, c.rel))
            keep.append(copies[0])
            extra.extend((clip, copies[0]) for clip in copies[1:])
    return keep, extra


def read_card(root, ffmpeg_exe, on_progress=None) -> Card:
    root = Path(root)
    walk_errors = []
    clips, others = [], []
    for folder, dirs, files in os.walk(root, onerror=walk_errors.append):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            if name.startswith("."):
                continue
            path = Path(folder) / name
            ext = path.suffix.lower()
            if ext in core.DEFAULT_EXTENSIONS:
                clips.append(path)
            elif ext not in _CAMERA_FILES:
                others.append(path)
    if walk_errors:
        raise ImportProblem(f"Part of the source could not be read: {walk_errors[0]}")

    result = []
    for index, path in enumerate(sorted(clips), 1):
        if on_progress:
            on_progress(index, len(clips))
        try:
            when, source = recorded_time(path, ffmpeg_exe)
            clip = Clip(path, str(path.relative_to(root)), path.stat().st_size, when, source)
        except OSError as exc:
            raise ImportProblem(f"The source stopped responding at {path.name}: {exc}")
        try:
            clip.info = probe.probe_clip(path, ffmpeg_exe)
            clip.decoder = decoder_setup(path, clip.info, ffmpeg_exe)
        except probe.ProbeError:
            clip.problem = "will not open as a video"
        year = datetime.fromtimestamp(when).year
        if year < 2000 or when > datetime.now().timestamp() + 86400:
            clip.problem = clip.problem or "has an impossible date (check the camera clock)"
        result.append(clip)
    result, duplicates = drop_duplicates(result)
    result.sort(key=lambda c: (c.time, c.rel))
    core.assign_logical_dates(result)
    return Card(root, result, others, duplicates)


# --------------------------------------------------------------------- ledger

class Ledger:
    """What was saved where. Paths are relative to the archive folder."""

    def __init__(self, path):
        self.path = Path(path)
        self.entries = []
        if self.path.exists():
            try:
                self.entries = json.loads(self.path.read_text())["saved"]
            except (OSError, ValueError, KeyError) as exc:
                raise ImportProblem(f"The import record {self.path} is damaged ({exc}). "
                                    "Nothing was copied.")

    def write(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(self.path.name + ".new")
        with open(temp, "w") as handle:
            json.dump({"saved": self.entries}, handle, indent=1)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, self.path)

    def settle(self, archive):
        """Resolve saves that were interrupted between renaming and recording."""
        keep = []
        for entry in self.entries:
            if entry.get("pending"):
                target = Path(archive) / entry["file"]
                if not _matches(target, entry["size"], entry["sha256"]):
                    continue
                entry.pop("pending")
            keep.append(entry)
        self.entries = keep
        self.write()

    def saved_clips(self, archive) -> dict:
        """Clip key -> file, only for files that are still on this drive."""
        result = {}
        for entry in self.entries:
            target = Path(archive) / entry["file"]
            try:
                if entry.get("pending") or target.stat().st_size != entry["size"]:
                    continue
            except OSError:
                continue
            for clip in entry["clips"]:
                result[clip["key"]] = entry["file"]
        return result

    def files(self) -> set:
        return {e["file"].lower() for e in self.entries if not e.get("pending")}


# --------------------------------------------------------------------- planning

@dataclass
class Part:
    """One output file: clips of one day that can be joined without re-encoding."""
    date: str
    clips: list
    filename: str = ""


@dataclass
class Day:
    date: str
    clips: list                                   # new, usable clips
    saved: list = field(default_factory=list)     # already on the drive
    broken: list = field(default_factory=list)
    existing: list = field(default_factory=list)  # drive files we did not write
    parts: list = field(default_factory=list)

    @property
    def held(self) -> bool:
        return bool(self.clips and self.existing)

    @property
    def size(self) -> int:
        return sum(c.size for c in self.clips)


def archive_index(archive, years) -> dict:
    """Date -> videos already on the drive, for both folder layouts in use."""
    index = {}
    for year in years:
        folder = Path(archive) / year
        errors = []
        for root, dirs, files in os.walk(folder, onerror=errors.append):
            old = _OLD_FOLDER_RE.match(Path(root).name)
            folder_date = None
            if old:
                folder_date = f"{old.group(3)}-{int(old.group(1)):02d}-{int(old.group(2)):02d}"
            for name in files:
                path = Path(root) / name
                if name.startswith(".") or path.suffix.lower() not in core.DEFAULT_EXTENSIONS:
                    continue
                match = _NAME_DATE_RE.search(name)
                dates = {folder_date} if folder_date else set()
                if match:
                    dates.add("-".join((match.group(1), match.group(3), match.group(4))))
                for date in dates:
                    index.setdefault(date, []).append(path)
        if errors and folder.exists():
            raise ImportProblem(f"The drive folder {folder} could not be read: {errors[0]}")
    return index


def split_uniform(clips) -> list:
    """Clips that share a format, in time order, so each set joins losslessly."""
    sets = {}
    for clip in clips:
        info = clip.info
        key = (info.coded_size, info.rotate, probe.fps_key(info), info.extension, info.video_codec,
               info.audio_codec, info.audio_sample_rate, info.audio_layout, clip.decoder)
        sets.setdefault(key, []).append(clip)
    return list(sets.values())


def make_plan(card, archive, ledger, add_beside=False) -> list:
    archive = Path(archive)
    saved = ledger.saved_clips(archive)
    ours = ledger.files()
    days = {}
    for clip in card.clips:
        day = days.setdefault(clip.logical_date, Day(clip.logical_date, []))
        if clip.key in saved:
            day.saved.append(clip)
        elif clip.problem:
            day.broken.append(clip)
        else:
            day.clips.append(clip)

    index = archive_index(archive, {d[:4] for d, day in days.items() if day.clips})
    for day in days.values():
        if not day.clips:
            continue
        found = index.get(day.date, [])
        if not add_beside:
            day.existing = [p for p in found
                            if str(p.relative_to(archive)).lower() not in ours]
        folder = archive / day.date[:4]
        # Compare names without extensions so 2026-03-14.mp4 is never written
        # next to 2026-03-14.mts, where it would look like the same video.
        taken = {p.stem.lower() for p in folder.iterdir()} if folder.is_dir() else set()
        number = 1
        for clips in split_uniform(day.clips):
            while True:
                stem = day.date if number == 1 else f"{day.date}_{number:02d}"
                number += 1
                if stem not in taken:
                    break
            day.parts.append(Part(day.date, clips, stem + clips[0].path.suffix.lower()))
    return [days[d] for d in sorted(days)]


# --------------------------------------------------------------------- saving

def _nocache(handle):
    try:
        fcntl.fcntl(handle.fileno(), F_NOCACHE, 1)
    except OSError:
        pass


def file_hash(path, on_bytes=None) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        _nocache(handle)
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
            if on_bytes:
                on_bytes(len(chunk))
    return digest.hexdigest()


def _matches(path, size, sha) -> bool:
    try:
        return Path(path).stat().st_size == size and file_hash(path) == sha
    except OSError:
        return False


def copy_checked(source, target, on_bytes=None) -> str:
    """Copy to a new file, then read it back. Returns the SHA-256."""
    digest = hashlib.sha256()
    with open(source, "rb") as reader, open(target, "xb") as writer:
        for chunk in iter(lambda: reader.read(CHUNK), b""):
            digest.update(chunk)
            writer.write(chunk)
            if on_bytes:
                on_bytes(len(chunk))
        writer.flush()
        os.fsync(writer.fileno())
    sha = digest.hexdigest()
    if file_hash(target, on_bytes) != sha:
        raise ImportProblem(f"{Path(source).name} did not copy correctly. "
                            "The original is untouched. Try again.")
    return sha


# Joining MP4 clips repeats each clip's decoder headers inside the stream. Those
# header units (not picture data) are left out so the comparison is like for like.
_HEADER_UNITS = {"h264": "7|8|9", "hevc": "32|33|34|35"}


def packet_hashes(path, ffmpeg_exe) -> dict:
    """Stream kind -> list of (size, checksum) for every stored frame."""
    cmd = [ffmpeg_exe, "-v", "error", "-i", str(path), "-c", "copy"]
    units = _HEADER_UNITS.get(probe.probe_clip(path, ffmpeg_exe).video_codec)
    if units:
        cmd += ["-bsf:v", f"filter_units=remove_types={units}"]
    cmd += ["-f", "framemd5", "-"]
    done = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          errors="replace")
    if done.returncode != 0:
        raise ImportProblem(f"{Path(path).name} could not be checked: {done.stderr.strip()[-300:]}")
    kinds, frames = {}, {}
    for line in done.stdout.splitlines():
        if line.startswith("#media_type"):
            number, kind = line.split(" ", 1)[1].split(":")
            kinds[number.strip()] = kind.strip()
        elif line and not line.startswith("#"):
            cells = [c.strip() for c in line.split(",")]
            frames.setdefault(kinds[cells[0]], []).append((cells[4], cells[5]))
    return frames


def check_join(sources, joined, ffmpeg_exe):
    """Prove that every frame of every clip is in the joined file, in order."""
    expected = {}
    for source in sources:
        for kind, frames in packet_hashes(source, ffmpeg_exe).items():
            expected.setdefault(kind, []).extend(frames)
    actual = packet_hashes(joined, ffmpeg_exe)
    for kind in ("video", "audio"):
        want, got = expected.get(kind, []), actual.get(kind, [])
        if want != got:
            raise ImportProblem(
                f"The joined video does not match its clips ({kind}: expected {len(want)} "
                f"pieces, found {len(got)}). It was not saved to the drive.")


def check_playback(infos, joined, ffmpeg_exe):
    """Decode a moment from every clip inside the joined file.

    check_join proves the data is all there; this proves a player can use it.
    """
    if Path(joined).suffix.lower() not in _ONE_SETUP:
        return
    start = 0.0
    for info in infos:
        cmd = [ffmpeg_exe, "-v", "error", "-ss", f"{start + info.duration / 2:.3f}", "-i", str(joined),
               "-map", "0:v:0", "-frames:v", "5", "-f", "framemd5", "-"]
        done = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              errors="replace")
        frames = [x for x in done.stdout.splitlines() if x and not x.startswith("#")]
        if done.returncode != 0 or done.stderr.strip() or not frames:
            raise ImportProblem(f"The joined video does not play correctly at {info.path.name}. "
                                "It was not saved to the drive.")
        start += info.duration


def _need_space(folder, needed, label):
    free = shutil.disk_usage(folder).free
    if free < needed + SPACE_MARGIN:
        raise ImportProblem(f"Not enough room on {label}: {(needed + SPACE_MARGIN) / 1e9:.1f} GB "
                            f"needed, {free / 1e9:.1f} GB free.")


def _stage(clips, folder, on_bytes) -> list:
    """Bring clips onto the Mac, reusing complete copies from an earlier try."""
    record_path = folder / "copied.json"
    record = json.loads(record_path.read_text()) if record_path.exists() else {}
    staged = []
    for number, clip in enumerate(clips):
        target = folder / f"{number:04d}{clip.path.suffix.lower()}"
        known = record.get(target.name)
        if known and known["key"] == clip.key and _matches(target, clip.size, known["sha256"]):
            on_bytes(2 * clip.size)
        else:
            if target.exists():
                target.unlink()
            sha = copy_checked(clip.path, target, on_bytes)
            record[target.name] = known = {"key": clip.key, "sha256": sha}
            record_path.write_text(json.dumps(record))
        staged.append((target, known["sha256"]))
    return staged


def save_part(part, card, archive, ledger, staging, ffmpeg_exe, on_step=None, on_bytes=None):
    """Copy, join, check, and save one output file. Returns its path."""
    step = on_step or (lambda text: None)
    count = on_bytes or (lambda n: None)
    archive = Path(archive)
    size = sum(c.size for c in part.clips)
    joining = len(part.clips) > 1

    work = Path(staging) / hashlib.sha256(
        "\n".join(c.key for c in part.clips).encode()).hexdigest()[:16]
    work.mkdir(parents=True, exist_ok=True)
    present = sum(p.stat().st_size for p in work.iterdir())
    _need_space(work, max(0, size * (2 if joining else 1) - present), "this Mac")
    _need_space(archive, size, "the drive")

    step("copying to this Mac")
    staged = _stage(part.clips, work, count)

    if joining:
        step("joining")
        joined = work / f"joined{part.clips[0].path.suffix.lower()}"
        infos = [probe.probe_clip(path, ffmpeg_exe) for path, _ in staged]
        errors = []
        if not merge.run_passthrough_merge(ffmpeg_exe, infos, joined, log=errors.append):
            raise ImportProblem("The clips could not be joined. " + " ".join(errors))
        step("checking every frame")
        check_join([path for path, _ in staged], joined, ffmpeg_exe)
        step("checking playback")
        check_playback(infos, joined, ffmpeg_exe)
        source, sha = joined, file_hash(joined)
    else:
        source, sha = staged[0]

    step("saving to the drive")
    folder = archive / part.date[:4]
    folder.mkdir(exist_ok=True)
    target = folder / part.filename
    partial = folder / (PARTIAL_PREFIX + part.filename)
    if partial.exists():
        partial.unlink()  # our own unfinished copy from an interrupted run
    try:
        if copy_checked(source, partial, count) != sha:
            raise ImportProblem("The video changed while it was being saved. Try again.")
        try:
            os.utime(partial, (part.clips[0].time, part.clips[0].time))
        except OSError:
            pass
        entry = {
            "file": str(target.relative_to(archive)), "size": source.stat().st_size,
            "sha256": sha, "date": part.date, "pending": True,
            "clips": [{"key": c.key, "card_path": c.rel, "sha256": s,
                       "date_source": c.date_source}
                      for c, (_, s) in zip(part.clips, staged)],
        }
        ledger.entries.append(entry)
        ledger.write()
        if any(p.name.lower() == target.name.lower() for p in folder.iterdir()):
            raise ImportProblem(f"{target.name} appeared on the drive during the import. "
                                "It was not replaced.")
        os.rename(partial, target)
    except BaseException:
        ledger.entries = [e for e in ledger.entries
                          if not (e.get("pending") and not (archive / e["file"]).exists())]
        try:
            partial.unlink()
        except OSError:
            pass
        raise
    # The finished file, by its final name, as the drive now returns it.
    if not _matches(target, entry["size"], sha):
        raise ImportProblem(f"{target.name} did not read back correctly from the drive. "
                            "Keep the original clips.")
    entry.pop("pending")
    entry["saved_at"] = datetime.now().isoformat(timespec="seconds")
    ledger.write()
    shutil.rmtree(work, ignore_errors=True)  # temporary copies on the Mac only
    return target


def check_archive(archive):
    """The archive folder must already exist and accept files."""
    archive = Path(archive)
    if not archive.is_dir():
        raise ImportProblem(f"The drive folder is not there: {archive}\n"
                            "Plug in the drive and try again.")
    if os.statvfs(archive).f_flag & os.ST_RDONLY or not os.access(archive, os.W_OK):
        raise ImportProblem("The drive is connected but read-only.\n"
                            "Open NTFS Writer, turn on writing for the drive, and try again.")
