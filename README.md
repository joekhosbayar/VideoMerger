# VideoMerger

Scan a directory for video files and automatically merge clips that were recorded on the same calendar date into a single output file using **ffmpeg**.

## Features

- **Auto-discovery** — Scans all video files in a target directory (no more hardcoded file ranges).
- **Proximity-aware date grouping** — Clips within 1 hour of each other are treated as the same session, even if they fall on different calendar dates (e.g. around midnight in different timezones).
- **Broad format support** — Works with `.mp4`, `.mov`, `.avi`, `.mkv`, `.mts`, `.m2ts`, and many more out of the box.
- **CLI interface** — Configure everything from the command line.
- **Dry-run mode** — Preview what will be merged before committing.

## Requirements

| Dependency | Version |
|------------|---------|
| Python     | 3.10+   |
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

## Usage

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

## Output

Merged files are named after their date group (e.g. `2025-06-15.mts`) and placed in the output directory. The output extension matches the first clip in each group.

## License

MIT
# VideoMerger
