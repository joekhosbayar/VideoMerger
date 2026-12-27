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
