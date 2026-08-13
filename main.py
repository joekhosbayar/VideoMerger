import argparse
import os
import subprocess
import tempfile
import sys
from pathlib import Path
from datetime import datetime

import imageio_ffmpeg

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

def main():
    parser = argparse.ArgumentParser(description="Merge video files recorded on the same date.")
    parser.add_argument("directory", help="Path to the directory containing video files.")
    parser.add_argument("-o", "--output", default="./output", help="Directory for merged output files.")
    parser.add_argument("-e", "--extensions", nargs='+', default=DEFAULT_EXTENSIONS, 
                        help="Restrict to specific extensions (e.g. .mts .mp4).")
    parser.add_argument("--proximity", type=int, default=3600, 
                        help="Max gap in seconds between consecutive clips to still group them together. Default is 1 hour.")
    parser.add_argument("--dry-run", action="store_true", 
                        help="Show grouping and planned merges without running ffmpeg.")
    
    args = parser.parse_args()
    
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
        except ImportError:
            print("Error: imageio_ffmpeg is not installed. Please install it using 'pip install imageio-ffmpeg'.")
            sys.exit(1)
        
    date_group_counts = {}
    for group in groups_to_merge:
        group_date = group[0]["logical_date"]
        date_group_counts[group_date] = date_group_counts.get(group_date, 0) + 1

    date_current_index = {}

    for group in groups_to_merge:
        # Determine group date from the logical date
        group_date = group[0]["logical_date"]
        ext = group[0]["path"].suffix
        
        if date_group_counts[group_date] > 1:
            date_current_index[group_date] = date_current_index.get(group_date, 0) + 1
            output_filename = f"{group_date}_{date_current_index[group_date]:02d}{ext}"
        else:
            output_filename = f"{group_date}{ext}"
            
        output_path = output_dir / output_filename
        
        print(f"\nGroup: {group_date} (Output: {output_filename})")
        for clip in group:
            clip_time = datetime.fromtimestamp(clip['time']).strftime('%Y-%m-%d %H:%M:%S')
            print(f"  - {clip['path']} (Time: {clip_time})")
            
        if not args.dry_run:
            # Create a temporary file for ffmpeg concat list
            with tempfile.NamedTemporaryFile(mode='w', suffix='.txt', delete=False) as f:
                for clip in group:
                    # ffmpeg concat requires single quotes to be escaped
                    safe_path = str(clip['path'].absolute()).replace("'", "'\\''")
                    f.write(f"file '{safe_path}'\n")
                temp_list_path = f.name
                
            try:
                print(f"Merging into {output_path}...")
                cmd = [
                    ffmpeg_exe,
                    "-f", "concat",
                    "-safe", "0",
                    "-i", temp_list_path,
                    "-c", "copy",
                    "-y", # overwrite output file
                    str(output_path)
                ]
                subprocess.run(cmd, check=True)
                print("Merge complete.")
            except subprocess.CalledProcessError as e:
                print(f"Error during merge: {e}")
            finally:
                os.remove(temp_list_path)

if __name__ == "__main__":
    main()
