from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from datetime import datetime

import imageio_ffmpeg
import probe
import merge as merge_mod

DEFAULT_EXTENSIONS = [
    ".mp4", ".mov", ".avi", ".mkv", ".wmv", ".flv", ".webm",
    ".mts", ".m2ts", ".ts", ".mxf", ".vob",
    ".mpg", ".mpeg", ".3gp", ".3g2", ".m4v", ".f4v"
]


def get_creation_time(path):
    """
    Get file creation time. Falls back to modification time on systems 
    where birth time is unavailable.
    """
    stat = os.stat(path)
    try:
        return stat.st_birthtime
    except AttributeError:
        return stat.st_mtime


def _dimension_arg(text):
    try:
        return probe.parse_dimension(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc))


def build_parser():
    parser = argparse.ArgumentParser(description="Merge video files recorded on the same date.")
    parser.add_argument("directory", help="Path to the directory containing video files.")
    parser.add_argument("-o", "--output", default="./output", help="Directory for merged output files.")
    parser.add_argument("-e", "--extensions", nargs='+', default=DEFAULT_EXTENSIONS,
                        help="Restrict to specific extensions (e.g. .mts .mp4).")
    parser.add_argument("--proximity", type=int, default=3600,
                        help="Max gap in seconds between consecutive clips to still group them together. Default is 1 hour.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show grouping and planned merges without running ffmpeg.")
    parser.add_argument("--target-dimension", type=_dimension_arg, default=None, metavar="WxH",
                        help="Target dimension for non-uniform groups (e.g. 1920x1080). Skips prompting.")
    parser.add_argument("--encoder", choices=["libx264", "h264_videotoolbox"], default="libx264",
                        help="Video encoder used when normalizing. h264_videotoolbox uses Mac hardware encoding.")
    parser.add_argument("--crf", type=int, default=18,
                        help="Quality for libx264 (lower is better). Ignored by h264_videotoolbox.")
    parser.add_argument("--bitrate", default="12M",
                        help="Bitrate for h264_videotoolbox, which has no CRF mode. Ignored by libx264.")
    return parser


def main():
    args = build_parser().parse_args()

    if args.encoder == "h264_videotoolbox" and args.crf != 18:
        print("Warning: --crf has no effect with h264_videotoolbox; use --bitrate.")
    if args.encoder == "libx264" and args.bitrate != "12M":
        print("Warning: --bitrate has no effect with libx264; use --crf.")

    target_dir = Path(args.directory)
    if not target_dir.is_dir():
        print(f"Error: Directory {target_dir} does not exist or is not a directory.")
        sys.exit(1)

    # Normalize extensions to lowercase and ensure they start with a dot
    extensions = [ext.lower() if ext.startswith('.') else f".{ext.lower()}" for ext in args.extensions]

    # 1. File Discovery
    video_files = []
    for root, _, files in os.walk(target_dir):
        for f in files:
            path = Path(root) / f
            if path.suffix.lower() in extensions:
                video_files.append({
                    "path": path,
                    "time": get_creation_time(path)
                })

    if not video_files:
        print("No video files found.")
        return

    # 2. Sort chronologically
    video_files.sort(key=lambda x: x["time"])

    # --- Assign Logical Dates (Proximity over Midnight) ---
    if video_files:
        prev_time = video_files[0]["time"]
        current_logical_date = datetime.fromtimestamp(prev_time).strftime("%Y-%m-%d")
        video_files[0]["logical_date"] = current_logical_date

        for f in video_files[1:]:
            actual_date = datetime.fromtimestamp(f["time"]).strftime("%Y-%m-%d")

            if actual_date != current_logical_date:
                # Spanning two calendar dates: check proximity
                if f["time"] - prev_time <= args.proximity:
                    f["logical_date"] = current_logical_date
                else:
                    current_logical_date = actual_date
                    f["logical_date"] = current_logical_date
            else:
                # Same calendar date: ignore proximity
                f["logical_date"] = current_logical_date

            prev_time = f["time"]

    # --- Date Selection ---
    distinct_dates = []
    for f in video_files:
        date_str = f["logical_date"]
        if date_str not in distinct_dates:
            distinct_dates.append(date_str)

    print("\nFound video files from the following dates:")
    for i, date_str in enumerate(distinct_dates, 1):
        count = sum(1 for f in video_files if f["logical_date"] == date_str)
        print(f"{i}. {date_str} ({count} files)")

    print("\nEnter the numbers of the dates you want to process (comma-separated).")
    print("Press Enter to process all dates:")
    try:
        selection = input("> ").strip()
    except (KeyboardInterrupt, EOFError):
        print("\nOperation cancelled.")
        sys.exit(0)

    if selection:
        try:
            selected_indices = [int(x.strip()) - 1 for x in selection.split(",") if x.strip()]
            selected_dates = {distinct_dates[i] for i in selected_indices if 0 <= i < len(distinct_dates)}

            if not selected_dates:
                print("No valid dates selected. Exiting.")
                sys.exit(0)

            print(f"Selected dates: {', '.join(sorted(list(selected_dates)))}\n")

            # Filter video files
            video_files = [f for f in video_files if f["logical_date"] in selected_dates]
        except ValueError:
            print("Invalid input. Please enter numbers separated by commas. Exiting.")
            sys.exit(1)

    # 3. Date Grouping Logic
    groups = []
    current_group = [video_files[0]]

    for i in range(1, len(video_files)):
        prev_file = video_files[i-1]
        curr_file = video_files[i]

        if curr_file["logical_date"] == prev_file["logical_date"]:
            current_group.append(curr_file)
        else:
            groups.append(current_group)
            current_group = [curr_file]

    # Don't forget the last group
    if current_group:
        groups.append(current_group)

    # Filter out groups with only 1 clip
    groups_to_merge = [g for g in groups if len(g) > 1]

    if not groups_to_merge:
        print("No groups found with more than 1 clip. Nothing to merge.")
        return

    # 4. Merging
    output_dir = Path(args.output)
    if not args.dry_run:
        output_dir.mkdir(parents=True, exist_ok=True)

    try:
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        print(f"Error: could not locate ffmpeg via imageio-ffmpeg: {exc}")
        sys.exit(1)

    # --- Probe every clip up front ---
    def show_progress(index, total, path):
        print(f"\rProbing clips: {index}/{total}", end="", flush=True)

    probed = {}
    failed_groups = set()
    for group_index, group in enumerate(groups_to_merge):
        valid_clips = []
        valid_infos = []
        for index, clip in enumerate(group, 1):
            show_progress(index, len(group), clip["path"])
            try:
                info = probe.probe_clip(clip["path"], ffmpeg_exe)
                valid_clips.append(clip)
                valid_infos.append(info)
            except probe.ProbeError as exc:
                print(f"\nWarning: Skipping corrupted/invalid clip {clip['path'].name}: {exc}")
        
        if len(valid_clips) > 1:
            groups_to_merge[group_index] = valid_clips
            probed[group_index] = valid_infos
        else:
            failed_groups.add(group_index)
            print(f"\nSkipping group {group[0]['logical_date']}: Not enough valid clips left.")
    print()

    # --- Classify and resolve targets ---
    plans = {i: probe.classify_group(clips) for i, clips in probed.items()}
    normalize_indices = [i for i, plan in plans.items() if plan.mode == probe.NORMALIZE]

    selector = probe.TargetSelector(forced=args.target_dimension)
    targets = {}
    for position, group_index in enumerate(normalize_indices):
        group_date = groups_to_merge[group_index][0]["logical_date"]
        targets[group_index] = selector.select(
            group_date, probed[group_index],
            remaining=len(normalize_indices) - position - 1)

    date_group_counts = {}
    for group in groups_to_merge:
        group_date = group[0]["logical_date"]
        date_group_counts[group_date] = date_group_counts.get(group_date, 0) + 1

    date_current_index = {}

    for group_index, group in enumerate(groups_to_merge):
        if group_index in failed_groups:
            continue

        group_date = group[0]["logical_date"]
        clips = probed[group_index]
        plan = plans[group_index]
        normalizing = plan.mode == probe.NORMALIZE
        ext = ".mp4" if normalizing else group[0]["path"].suffix

        if date_group_counts[group_date] > 1:
            date_current_index[group_date] = date_current_index.get(group_date, 0) + 1
            output_filename = f"{group_date}_{date_current_index[group_date]:02d}{ext}"
        else:
            output_filename = f"{group_date}{ext}"

        output_path = output_dir / output_filename

        print(f"\nGroup: {group_date} (Output: {output_filename})")
        for source, info in zip(group, clips):
            clip_time = datetime.fromtimestamp(source['time']).strftime('%Y-%m-%d %H:%M:%S')
            print(f"  - {source['path']} ({info.display_size[0]}x{info.display_size[1]}, "
                  f"{info.fps:g}fps, Time: {clip_time})")

        # Report the plan first, so --dry-run can stop before any command is
        # built. Building a passthrough command needs a real temp concat list,
        # which a dry run must not create.
        if normalizing:
            target = targets[group_index]
            fps = probe.target_fps(clips)
            print(f"  Mismatched {', '.join(plan.differences)} "
                  f"-> re-encoding to {target[0]}x{target[1]} @ {fps:g}fps")
            for info in clips:
                if info.display_size != target:
                    print(f"    letterbox: {info.path.name} "
                          f"({info.display_size[0]}x{info.display_size[1]})")
        else:
            print("  Uniform -> stream copy (no re-encode)")

        if args.dry_run:
            continue

        if normalizing:
            print(f"Merging into {output_path} (two-pass normalize)...")
            if merge_mod.run_normalize_merge(
                ffmpeg_exe, clips, target, fps, output_path,
                encoder=args.encoder, crf=args.crf, bitrate=args.bitrate
            ):
                print("Merge complete.")
        else:
            list_path = merge_mod.write_concat_list(clips)
            cmd = merge_mod.build_passthrough_command(ffmpeg_exe, list_path, output_path)
            try:
                print(f"Merging into {output_path}...")
                if merge_mod.run_merge(cmd):
                    print("Merge complete.")
            finally:
                os.remove(list_path)


if __name__ == "__main__":
    main()
