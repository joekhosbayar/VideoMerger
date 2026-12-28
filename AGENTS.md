# VideoMerger Architectural Decisions & Bug Fixes

This document serves as a historical record for agents working on this codebase. It outlines significant bugs encountered during the implementation of the dimension normalization feature (specifically with large batches of DJI Osmo Pocket 3 clips) and the architectural tradeoffs made to resolve them.

## 1. The Monolithic `filter_complex` Memory Blowup (SIGKILL)

**The Bug:** 
The original SDD plan relied on a single FFmpeg command with a massive `filter_complex` graph to normalize and concatenate clips in one pass. When tested against a day's worth of DJI clips (167 separate 4K HEVC files), the script immediately crashed with `exit -9` (SIGKILL). FFmpeg was attempting to open 167 hardware decode sessions simultaneously, which overwhelmed the macOS VideoToolbox API and exhausted system RAM, causing the OS to forcefully terminate the process.

**The Fix:** 
The normalization pipeline was entirely rewritten in `merge.py` (`run_normalize_merge`) to use a sequential **two-pass approach**:
1. Iterate over each clip and normalize it individually into a temporary directory.
2. Use FFmpeg's `concat` demuxer to stream-copy the temporary files together.

**The Tradeoff:**
We sacrificed disk space and some disk I/O performance for infinite scalability. The `concat` demuxer uses virtually zero memory, meaning the script can now handle thousands of clips. However, the temporary directory requires free disk space equal to the size of the final merged video.

## 2. Terminal State Corruption (The `^M` Carriage Return Bug)

**The Bug:**
When the OS forcefully SIGKILLed FFmpeg in the bug above, the terminal was left in a corrupted "raw mode". FFmpeg binds to standard input to listen for commands (like pressing `q` to quit). When killed without a cleanup trap, the terminal stopped processing `Enter` as a newline (`\n`), sending carriage returns (`\r` or `^M`) instead. This caused Python's standard `input()` prompts to hang infinitely.

**The Fix:**
Updated every FFmpeg subprocess call in `probe.py` and `merge.py` to strictly pass `stdin=subprocess.DEVNULL`.

**The Tradeoff:**
We lost the ability to interact with FFmpeg mid-run (e.g., you can no longer press `q` in the terminal to gracefully stop an ongoing merge), but we gained 100% guarantee that FFmpeg will never steal keystrokes or leave the terminal in a broken state upon crashing.

## 3. DJI Multi-Stream Muxing Crash (MJPEG Thumbnails)

**The Bug:**
DJI cameras embed a low-quality MJPEG thumbnail as a secondary video stream inside the primary `.MP4` file. The original stream mapping logic used `-map 0:v` and `-map 0:a`, which tells FFmpeg to grab *all* video streams. When it tried to re-encode both the main HEVC stream and the MJPEG stream using the hardware encoder, it crashed with `codec not currently supported in container`.

**The Fix:**
Switched the stream mapping to specifically target the *first* (primary) streams using explicit indexing: `-map 0:v:0` and `-map 0:a:0`. 

**The Tradeoff:**
Secondary video streams, telemetry data streams, and subtitle tracks are permanently stripped from the final merged video. Since the primary goal of the application is standard video merging, losing camera telemetry and thumbnails is an acceptable tradeoff for robust output generation.

## 4. UI Architecture (`app.py` + `ui/`)

**Decision:** The UI is a local web app served by a standard-library `ThreadingHTTPServer` bound to `127.0.0.1`, with a vanilla HTML/CSS/JS frontend in `ui/` (no build step, no CDN, no new dependencies). Native bits (folder chooser, Show in Finder, keep-awake) shell out to `osascript`, `open`, and `caffeinate`.

**Why:** It keeps the project runnable from the existing Python 3.8 `env` with only `imageio-ffmpeg`, avoids Tk/Qt packaging pain on macOS, and still gets a native folder dialog.

**Shared logic:** Discovery, date grouping, and output naming live in `core.py` and are used by both `main.py` (CLI) and `app.py`, so the two interfaces cannot drift. `merge.py` runners accept optional `on_progress`, `cancel` (threading.Event), and `log` hooks; the CLI passes none and behaves as before.

**Progress & cancellation:** `run_merge` uses `Popen` with `-progress pipe:1`, drains stderr on a thread (avoids pipe deadlock), and kills ffmpeg when `cancel` is set, raising `MergeCancelled`. Any output a failed/cancelled command was writing is deleted. Re-encode temp dirs are created as hidden `.videomerger-*` folders inside the output directory and removed automatically. `stdin=subprocess.DEVNULL` is preserved everywhere (see section 2).

**Security:** Every API call needs the per-launch token injected into `index.html` (header, or `?token=` for thumbnail `<img>` URLs), and the `Host` header must be `127.0.0.1`/`localhost` (blocks DNS rebinding). `/api/reveal` only opens files this session produced.

**State model:** A single `Session` object guarded by an `RLock` with phases `idle → scanning → ready → running → finished`. The frontend polls `/api/state` (400 ms while busy, 2.5 s otherwise) and only rebuilds the DOM when the plan structure changes; progress bars update in place.

## 5. Card Import (`import_card.py` + `importer.py`)

**Decision:** Archiving is a separate command from `main.py`, because its rules are stricter: never re-encode, never overwrite, never write to the card, and never call a clip saved until it has been read back from the drive.

**Dates:** AVCHD clips carry the recording time in the H.264 `MDPM` SEI message. It is preferred over file times, which copying can change. `core.discover` (birth time) is deliberately not used here.

Container `creation_time` is UTC, so it ranks below the file name: DJI names clips in camera-local time, and footage shot in Asia would otherwise land a day early on a Mac in the US. Apple's `quicktime.creationdate` carries local time and ranks with the camcorder stamp.

**Join check:** `check_join` compares per-packet MD5s of all clips with the joined file. H.264/HEVC parameter-set units are filtered out first, because the MP4 concat path repeats them in-band and would cause false mismatches.

**Decoder setup:** Matching codec, size, and frame rate is not enough to join MP4s. The Osmo Pocket 3 switches between 10-bit and 8-bit HEVC, and a joined MP4 carries only the first clip's parameter sets, so every later clip fails to decode while its packets still pass `check_join`. Clips are therefore grouped by a hash of their parameter sets, and `check_playback` decodes a moment of each clip in the joined file. The fingerprint is part of `ClipInfo`, so every program gets it.

**Ledger:** An entry is written as `pending` before the final rename, so an interruption between rename and record is resolved on the next run by hash. Paths are relative to the archive folder, and a clip counts as saved only if its file is still on the connected drive.

**Tradeoff:** As with `main.py`, joined DJI files keep the main video and audio but drop telemetry and thumbnails. Single-clip days are exact copies.

## 6. Safe Joins (`joins.py`)

**The Bug:** `main.py` and `app.py` grouped clips by size, frame rate, and codec only. DJI days that switched between 10-bit and 8-bit, and clips rotated in opposite directions, were joined into files that ffmpeg reported as fine but would not play past the change.

**The Fix:** `probe._GATE` is the single definition of "same format" (`format_key`, `split_by_format`, `classify_group`), used by all three programs. `main.py` and `app.py` write only through `joins.save`, which refuses mixed clips, writes to a hidden partial file, runs `check_join` and `check_playback`, and then renames. Never call the `merge.py` runners directly for a user's output.

**Default changed:** mixed days now give one lossless file per format. Re-encoding into one video is opt-in (`--combine-mixed`, or the checkbox in the UI). A lone clip of a mixed day is copied exactly, because people delete the originals afterwards.

**Tradeoff:** the frame check reads the clips and the result again, which adds time to each merge. Frame comparison is limited to MP4/MOV/M4V/MTS/M2TS; a moment already damaged in the original clip does not fail the playback check.

## 7. Native Mac App (`mac/` + `engine.py`)

**The Decision:**
The SwiftUI app holds no merging rules. It runs `engine.py` as a child process and exchanges one JSON object per line. Everything about dates, duplicates, checks, and the saved-clip record stays in `importer.py`, shared with the CLI.

**Things to keep:**
- The app sends every choice with every request. The engine only remembers the scanned folder.
- Closing stdin cancels and exits, so a crashed app never leaves an import running. `importer.work_lock` stops the app and CLI from importing at once.
- The bundle carries precompiled bytecode and runs with `PYTHONDONTWRITEBYTECODE=1`. Writing into the bundle breaks its signature.
- New files imported by `engine.py` must be added to the `cp` line in `mac/scripts/build-app.sh`.
- ffmpeg 6+ dropped the writable `rotate` tag. Tests use `-display_rotation` when it exists.

## 8. YouTube Uploads (`mac/Sources/VideoMergerCore/{YouTube,Uploader}.swift`)

**The Decision:** Uploading lives in the app, not the engine. It starts from a finished file on the drive, so a failed upload can never affect a save. The app calls Google directly and has no server or shared secret: sign-in uses PKCE with an "iOS" client, and the refresh token is in the Keychain.

**Things to keep:**
- Always send `privacyStatus`. YouTube makes a video public when it is missing.
- Save the resumable session address before sending data. After any interruption, ask YouTube how much it has and never assume a failed request did nothing; the last answer can be lost after the video was created.
- A date that is already on the channel is held for the person to decide, because older uploads may be re-rendered versions of the same day.
- Only the `youtube.upload` and `youtube.readonly` scopes are requested. The app cannot edit or delete videos.
- `Tests/Support/fake_youtube.py` stands in for Google. Debug builds use it when `VIDEOMERGER_FAKE_YOUTUBE` is set. Tests must never upload to a real channel.
