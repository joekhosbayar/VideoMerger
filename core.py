"""Discovery, grouping, and output naming shared by the CLI and the UI.

Nothing in here prints or prompts; callers decide how to present results.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

DEFAULT_EXTENSIONS = [
    ".mp4", ".mov", ".avi", ".mkv", ".wmv", ".flv", ".webm",
    ".mts", ".m2ts", ".ts", ".mxf", ".vob",
    ".mpg", ".mpeg", ".3gp", ".3g2", ".m4v", ".f4v",
]

DEFAULT_PROXIMITY = 3600


@dataclass
class SourceFile:
    path: Path
    time: float
    size: int
    logical_date: str = ""


@dataclass
class DateGroup:
    logical_date: str
    files: list = field(default_factory=list)


def get_creation_time(path) -> float:
    """File creation time, falling back to mtime where birth time is unavailable."""
    stat = os.stat(path)
    try:
        return stat.st_birthtime
    except AttributeError:
        return stat.st_mtime


def normalize_extensions(extensions) -> list:
    result = []
    for ext in extensions or DEFAULT_EXTENSIONS:
        ext = ext.strip().lower()
        if not ext:
            continue
        result.append(ext if ext.startswith(".") else f".{ext}")
    return result


def discover(directory, extensions=None, output_dir=None) -> list:
    """Recursively find video files, sorted chronologically.

    Hidden files (including macOS `._` resource forks that litter SD cards) are
    skipped, as is anything inside `output_dir` so previous merges are never
    picked up as source clips.
    """
    extensions = set(normalize_extensions(extensions))
    excluded = Path(output_dir).resolve() if output_dir else None
    found = []
    for root, dirs, files in os.walk(directory):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        root_path = Path(root)
        if excluded is not None:
            try:
                root_path.resolve().relative_to(excluded)
                dirs[:] = []
                continue
            except ValueError:
                pass
        for name in files:
            if name.startswith("."):
                continue
            path = root_path / name
            if path.suffix.lower() not in extensions:
                continue
            try:
                found.append(SourceFile(path=path, time=get_creation_time(path),
                                        size=path.stat().st_size))
            except OSError:
                continue
    found.sort(key=lambda f: (f.time, str(f.path)))
    return found


def assign_logical_dates(files, proximity=DEFAULT_PROXIMITY) -> None:
    """Label each file with a session date.

    Clips on the same calendar date share a date. A clip on a new calendar date
    stays with the previous session if it started within `proximity` seconds
    of the previous clip (e.g. recording across midnight).
    """
    if not files:
        return
    prev_time = files[0].time
    current = datetime.fromtimestamp(prev_time).strftime("%Y-%m-%d")
    files[0].logical_date = current
    for f in files[1:]:
        actual = datetime.fromtimestamp(f.time).strftime("%Y-%m-%d")
        if actual != current and f.time - prev_time > proximity:
            current = actual
        f.logical_date = current
        prev_time = f.time


def group_by_date(files) -> list:
    """Split chronologically sorted, dated files into consecutive date groups."""
    groups = []
    for f in files:
        if groups and groups[-1].logical_date == f.logical_date:
            groups[-1].files.append(f)
        else:
            groups.append(DateGroup(logical_date=f.logical_date, files=[f]))
    return groups


def output_filenames(groups, extensions) -> list:
    """Name outputs after their date, adding _01, _02 when a date repeats.

    `extensions[i]` is the output extension for `groups[i]` (including dot).
    """
    counts = {}
    for g in groups:
        counts[g.logical_date] = counts.get(g.logical_date, 0) + 1
    seen = {}
    names = []
    for g, ext in zip(groups, extensions):
        if counts[g.logical_date] > 1:
            seen[g.logical_date] = seen.get(g.logical_date, 0) + 1
            names.append(f"{g.logical_date}_{seen[g.logical_date]:02d}{ext}")
        else:
            names.append(f"{g.logical_date}{ext}")
    return names
