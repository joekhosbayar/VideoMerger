from __future__ import annotations

import argparse
import sys
from pathlib import Path
from datetime import datetime

import imageio_ffmpeg
import probe
import joins
import core

DEFAULT_EXTENSIONS = core.DEFAULT_EXTENSIONS
get_creation_time = core.get_creation_time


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
    parser.add_argument("--combine-mixed", action="store_true",
                        help="Re-encode clips of different formats into one video per date. "
                             "By default each format gets its own file, with no quality loss.")
    parser.add_argument("--target-dimension", type=_dimension_arg, default=None, metavar="WxH",
                        help="Size for --combine-mixed (e.g. 1920x1080). Turns it on and skips prompting.")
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

    # 1. File discovery (chronological), skipping our own output directory
    sources = core.discover(target_dir, args.extensions, output_dir=args.output)
    if not sources:
        print("No video files found.")
        return
    core.assign_logical_dates(sources, args.proximity)
    video_files = [
        {"path": f.path, "time": f.time, "logical_date": f.logical_date} for f in sources
    ]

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

    # 3. Date grouping (video_files is already chronological)
    groups = []
    for f in video_files:
        if groups and groups[-1][-1]["logical_date"] == f["logical_date"]:
            groups[-1].append(f)
        else:
            groups.append([f])

    lone = [g[0] for g in groups if len(g) == 1]
    groups = [g for g in groups if len(g) > 1]
    if lone:
        print("Only one clip on these dates, so there is nothing to merge. Left where they are:")
        for clip in lone:
            print(f"  - {clip['logical_date']}: {clip['path']}")
    if not groups:
        print("No groups found with more than 1 clip. Nothing to merge.")
        return

    try:
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        print(f"Error: could not locate ffmpeg via imageio-ffmpeg: {exc}")
        sys.exit(1)

    # 4. Probe every clip, then decide the output files
    combine = args.combine_mixed or args.target_dimension is not None
    unreadable = []
    outputs = []  # one entry per output file
    total = sum(len(g) for g in groups)
    done = 0
    for group in groups:
        readable = []
        for clip in group:
            done += 1
            print(f"\rProbing clips: {done}/{total}", end="", flush=True)
            try:
                readable.append((clip, probe.probe_clip(clip["path"], ffmpeg_exe)))
            except probe.ProbeError as exc:
                unreadable.append(clip["path"])
                print(f"\nWarning: Skipping corrupted/invalid clip {clip['path'].name}: {exc}")
        if not readable:
            continue
        plan = probe.classify_group([info for _, info in readable])
        mixed = plan.mode == probe.NORMALIZE
        parts = [readable] if combine or not mixed else probe.split_by_format(readable, lambda m: m[1])
        for part in parts:
            outputs.append({"date": group[0]["logical_date"], "members": part, "plan": plan,
                            "encode": mixed and combine, "separate": len(parts) > 1})
    print()

    selector = probe.TargetSelector(forced=args.target_dimension)
    encodes = [o for o in outputs if o["encode"]]
    for position, item in enumerate(encodes):
        item["target"] = selector.select(item["date"], [info for _, info in item["members"]],
                                         remaining=len(encodes) - position - 1)

    names = core.output_filenames(
        [core.DateGroup(logical_date=o["date"]) for o in outputs],
        [".mp4" if o["encode"] else o["members"][0][1].path.suffix for o in outputs])

    # 5. Merging
    output_dir = Path(args.output)
    if not args.dry_run:
        output_dir.mkdir(parents=True, exist_ok=True)

    failed = []
    explained = set()
    for item, name in zip(outputs, names):
        clips = [info for _, info in item["members"]]
        if item["separate"] and item["date"] not in explained:
            explained.add(item["date"])
            print(f"\n{item['date']} has clips that differ in {', '.join(item['plan'].differences)}. "
                  "Each format gets its own file, with no quality loss.\n"
                  "Use --combine-mixed to re-encode them into one video instead.")

        print(f"\nGroup: {item['date']} (Output: {name})")
        for source, info in item["members"]:
            clip_time = datetime.fromtimestamp(source["time"]).strftime("%Y-%m-%d %H:%M:%S")
            print(f"  - {source['path']} ({info.display_size[0]}x{info.display_size[1]}, "
                  f"{info.fps:g}fps, Time: {clip_time})")

        target = fps = None
        if item["encode"]:
            target, fps = item["target"], probe.target_fps(clips)
            print(f"  Mismatched {', '.join(item['plan'].differences)} "
                  f"-> re-encoding to {target[0]}x{target[1]} @ {fps:g}fps")
            for info in clips:
                if info.display_size != target:
                    print(f"    letterbox: {info.path.name} "
                          f"({info.display_size[0]}x{info.display_size[1]})")
        elif len(clips) == 1:
            print("  One clip -> exact copy")
        else:
            print("  Uniform -> stream copy (no re-encode)")

        if args.dry_run:
            continue

        output_path = output_dir / name
        print(f"Merging into {output_path}...")
        if joins.save(ffmpeg_exe, clips, output_path, target=target, fps=fps,
                      on_check=lambda: print("  Checking the result..."),
                      encoder=args.encoder, crf=args.crf, bitrate=args.bitrate):
            print("Merge complete and checked.")
        else:
            failed.append(name)
            print(f"NOT SAVED: {name}")

    if failed or unreadable:
        print("\nKEEP THE ORIGINAL CLIPS. Not everything was merged:")
        for name in failed:
            print(f"  - {name} failed")
        for path in unreadable:
            print(f"  - {path} could not be read")
        sys.exit(1)


if __name__ == "__main__":
    main()
