# VideoMerger

Scan a directory for video files and automatically merge clips that were recorded on the same calendar date into a single output file using **ffmpeg**.

## Features

- **Auto-discovery** — Scans all video files in a target directory (no more hardcoded file ranges).
- **Proximity-aware date grouping** — Clips within 1 hour of each other are treated as the same session, even if they fall on different calendar dates (e.g. around midnight in different timezones).
- **Broad format support** — Works with `.mp4`, `.mov`, `.avi`, `.mkv`, `.mts`, `.m2ts`, and many more out of the box.
- **Mac app** — Drop a card or folder, look through the days, and save them to a drive.
- **Browser UI** — Visual review of every session with thumbnails, per-clip control, and live progress.
- **CLI interface** — Configure everything from the command line.
- **Dry-run mode** — Preview what will be merged before committing.

## Requirements

| Dependency | Version |
|------------|---------|
| Python     | 3.8+    |
| imageio-ffmpeg | 0.5.1+ |

The `imageio-ffmpeg` package will automatically provide a localized `ffmpeg` binary for the project.

## Installation

```bash
# Clone the repo
git clone <repo-url> && cd VideoMerger

# Create a virtual environment (named 'env')
python3 -m venv env

# Activate the virtual environment
# On macOS/Linux:
source env/bin/activate
# On Windows:
# .\env\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# (Optional) Make the script executable
chmod +x main.py
```

## Mac app

A native app for Apple silicon Macs on macOS 14 or later. It has its own Python and ffmpeg inside, so nothing else is needed to run it. Building needs Xcode and [uv](https://docs.astral.sh/uv/):

```bash
mac/scripts/build-app.sh --install   # builds and copies VideoMerger.app to /Applications
```

1. **Drop a camera card or folder** on the window, or pick a connected card.
2. **Look through the days.** Untick a day to skip it. Click a clip to preview it, or right-click to leave it out.
3. **Save.** Each day becomes one video in the drive folder shown at the bottom.

It follows the same rules as the [card importer](#save-a-camera-card-or-folder-to-the-drive) and shares its record of saved clips. It can also combine a day's mixed formats into one re-encoded video. Change the drive folder and the re-encoding quality in Settings.

### YouTube uploads

Connect a YouTube channel once and every video the app saves is then uploaded to it, as **private** unless you pick unlisted in Settings.

- Uploads run in the background and only start after the video is safely on the drive. The app never deletes anything from the drive or from YouTube.
- If the drive is unplugged, the internet drops, or the app quits, uploads continue where they left off.
- Titles are the date, such as `2026 05 13`. If the channel already has a video for that date, the app asks before uploading another.
- Days saved earlier have an "Upload to YouTube" button.

The app needs a Google client ID, which each person who builds it creates once:

1. In the [Google Cloud console](https://console.cloud.google.com/), create a project and enable **YouTube Data API v3**.
2. Set up the OAuth consent screen for external users, add the scopes `youtube.upload` and `youtube.readonly`, and publish it to **In production**. Publishing needs a homepage and a privacy policy link; this project uses its GitHub page and [PRIVACY.md](PRIVACY.md). In testing mode, only listed test users can connect and Google signs them out every 7 days.
3. Create an OAuth client of type **iOS** with the bundle ID `com.joekhosbayar.videomerger`. This type works for Mac apps and has no secret.
4. Put the client ID in `mac/google-client-id.txt` and build again.

Without that file the app builds and works as usual, with no YouTube features. Until Google reviews the project, people see a "Google hasn't verified this app" page when they connect.

### Building and tests

The app is signed for the Mac that builds it, so macOS may ask for folder and drive access again after a rebuild. See [`mac/`](mac) for the code; `cd mac && swift test` runs its tests, and `tests/test_engine.py` covers `engine.py`, the part that does the work.

## Browser UI

The earlier interface also runs on Intel Macs, Windows and Linux:

```bash
python app.py            # or double-click VideoMerger.command in Finder
```

It starts a private server on `127.0.0.1` and opens the app in your browser. From there:

1. **Choose a folder** with the folder button (native macOS chooser) or paste a path. Recent folders are one click away.
2. **Review the plan.** Each recording session becomes a card showing its clips, duration, size, output filename, and whether it will be a **Lossless join** (stream copy) or a **Re-encode**. Expand a card to see a thumbnail of every clip; values that differ from the rest are highlighted.
3. **Adjust.** Untick sessions you don't want, click clips to leave them out and choose whether mixed formats stay in separate files or are combined into one re-encoded video.
4. **Merge.** Live per-session progress and an overall ETA. Cancel at any time; partial files and temp files are cleaned up and existing outputs are left untouched. Your Mac is kept awake while merging.

Settings (folders, encoder, quality, grouping gap, file types) are remembered in `~/.videomerger.json`. The server only accepts requests from this machine with a per-launch token. Options: `--port 8765`, `--no-browser`.

## Save a camera card or folder to the drive

```bash
python import_card.py             # find the card, show the days, ask, save
python import_card.py FOLDER      # any folder, including everything inside its subfolders
python import_card.py --dry-run   # show the days only
```

Each day on the card becomes one video at `<drive>/<year>/YYYY-MM-DD.<ext>`. Clips are copied to the Mac, joined without re-encoding, checked frame by frame, copied to the drive, and read back. If it stops partway, run it again to continue.

- The card is only read, never erased or changed.
- Nothing on the drive is replaced. If the drive already has a date, that day is left out; `--add-beside` saves it as `_02`.
- Clips in different formats on one day stay as separate files, because joining them would mean re-encoding.
- Photos are not copied, only counted.
- Exact duplicates in different subfolders are used once.
- Dates come from the camera's own local recording stamp, then the file name, then the UTC stamp inside the video, then the file date. File names win over UTC so videos taken abroad keep their local date.

`--drive` changes the archive folder. The record of saved clips is `~/.videomerger-import/saved.json`.

## Command line

### Usage

```
python main.py <directory> [options]
```

### Positional argument

| Argument    | Description                                    |
|-------------|------------------------------------------------|
| `directory` | Path to the directory containing video files.  |

### Options

| Flag                    | Default      | Description                                                                                          |
|-------------------------|--------------|------------------------------------------------------------------------------------------------------|
| `-o`, `--output`        | `./output`   | Directory for merged output files.                                                                   |
| `-e`, `--extensions`    | *(all common)* | Restrict to specific extensions (e.g. `.mts .mp4`).                                                |
| `--proximity`           | `3600`       | Max gap in **seconds** between consecutive clips to still group them together. Default is 1 hour.    |
| `--dry-run`             |              | Show grouping and planned merges without running ffmpeg.                                             |
| `--combine-mixed`       |              | Re-encode clips of different formats into one video per date instead of one file per format.         |
| `--target-dimension`    | *(prompt)*   | Size for `--combine-mixed` (e.g. `1920x1080`). Turns it on and skips prompting.                       |
| `--encoder`             | `libx264`    | `libx264` or `h264_videotoolbox` (Mac hardware encoding — faster, some quality cost).                |
| `--crf`                 | `18`         | Quality for `libx264`; lower is better. Ignored by `h264_videotoolbox`.                              |
| `--bitrate`             | `12M`        | Bitrate for `h264_videotoolbox`, which has no CRF mode. Ignored by `libx264`.                        |
| `-h`, `--help`          |              | Show full help text.                                                                                 |

## Examples

### Merge all videos from an SD card

```bash
python main.py /Volumes/SDCARD/PRIVATE/AVCHD/BDMV/STREAM
```

### Only merge `.mts` and `.mp4` files, output to `./merged`

```bash
python main.py ./raw_clips -o ./merged -e .mts .mp4
```

### Use a 30-minute proximity window instead of 1 hour

```bash
python main.py /path/to/clips --proximity 1800
```

### Preview without merging (dry run)

```bash
python main.py /path/to/clips --dry-run
```

### Full example with all options

```bash
python main.py /Volumes/Untitled/STREAM \
    -o ./exports \
    -e .mts \
    --proximity 7200 \
    --dry-run
```

## Supported Video Formats

The following extensions are recognised by default (case-insensitive):

| Category               | Extensions                              |
|------------------------|-----------------------------------------|
| Common consumer        | `.mp4` `.mov` `.avi` `.mkv` `.wmv` `.flv` `.webm` |
| Camcorder / AVCHD      | `.mts` `.m2ts` `.ts` `.mxf` `.vob`     |
| Professional / other   | `.mpg` `.mpeg` `.3gp` `.3g2` `.m4v` `.f4v` |

Use `--extensions` to restrict to a subset if needed.

## How Date Grouping Works

1. Read the **creation timestamp** of every video file (`st_birthtime`, falling back to `st_mtime`).
2. Sort all files chronologically.
3. Walk the sorted list: if two consecutive files are ≤ `--proximity` seconds apart, they belong to the **same group** — even if their calendar dates differ.
4. Each group is keyed by the earliest calendar date in that group.
5. Groups with only 1 clip are skipped (nothing to merge).

This handles the common scenario where a camera's clock is set to a different timezone and a recording session spans midnight.

## Handling Mixed Formats

Every clip is probed before merging. Clips can be joined without re-encoding only
if they agree on display size, rotation, frame rate, file extension, video codec,
decoder setup (bit depth and similar), and audio format.

**All the same** - the clips are joined as they are: fast and lossless.

**Mixed (default)** - each format gets its own lossless file, named
`2026-05-13_01.mp4`, `2026-05-13_02.mp4`, and so on. A format with one clip is
copied exactly, so nothing from that day is left out.

**Mixed with `--combine-mixed`** - everything is re-encoded into one `.mp4`, with
black bars where the shape differs. This takes longer and loses some quality.
`--target-dimension` turns this on too.

### Checks

A merged file only takes its final name after it passes. Lossless MP4, MOV, and
MTS joins are compared with the original clips frame by frame, and a moment from
every clip is test-played in MP4-style files. If a check fails, the new file is
removed, any earlier file of that name is kept, the other dates still run, and
the command ends with `KEEP THE ORIGINAL CLIPS` and exit code 1.

### Why mixed clips can't simply be joined

A stream copy moves compressed bytes without decoding them. Concatenating that
way writes **one** H.264 SPS header — taken from the first clip — and appends
every clip's packets behind it. A decoder set up for 1920×1080 that is then
handed 1080×1920 packets does not error; it misinterprets them, which is what
produces garbled output. They have to stay in separate files or be re-encoded.

That gate checks codecs and audio parameters too, not just dimensions, because
those are equally part of what a stream copy assumes.

### Rotation

Portrait clips from phones and camcorders are commonly stored as 1920×1080 with
a `rotate: 90` tag. Their *coded* size matches a landscape clip exactly, so
VideoMerger compares **display** dimensions with rotation applied — otherwise
such a group would look uniform and still merge incorrectly.

### Choosing a target

With `--combine-mixed`, for each mixed group you are offered the dimensions actually detected in
that group (most common first) plus common presets. After the first choice, you
can apply the same target to the remaining non-uniform groups.

Clips are **letterboxed**, never cropped: each is scaled down until it fits
entirely inside the target and centred, with black bars filling the remainder.
Nothing is lost, but portrait clips in a landscape target get wide black sides.

Re-encoding is much slower than stream copying and incurs some generation loss,
since already-correct clips get recompressed too. Use
`--encoder h264_videotoolbox` for hardware-accelerated encoding on a Mac.

## Output

Merged files are named after their date group (e.g. `2025-06-15.mts`) and placed in the output directory. The output extension matches the first clip in each group.

## License

MIT
