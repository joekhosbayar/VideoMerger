# Pre-merge dimension normalization

**Date:** 2026-08-13
**Status:** Approved

## Problem

`main.py` merges every group with `-f concat -c copy` (a pure stream copy). When a
group's clips do not share identical geometry, the output is corrupt: the concat
demuxer writes one H.264 SPS header — taken from the first clip — and then appends
every clip's packets after it. A decoder configured for 1920x1080 that is handed
1080x1920 packets does not error; it misinterprets them. The result is the garbled
output the user reported.

Rotation makes this worse. Phone and camcorder portrait clips are commonly stored
as 1920x1080 with a `rotate: 90` display-matrix tag. Their *coded* size matches a
landscape clip exactly, so a naive width x height comparison declares the group
uniform and still produces a broken merge. The uniformity check must compare
**display** dimensions, with rotation applied.

## Goals

- Detect non-uniform groups before merging.
- Let the user pick a target dimension; letterbox every clip to it.
- Preserve today's fast, lossless stream copy whenever a group is genuinely safe.

## Non-goals

- Cropping. Padding was chosen so nothing is lost.
- Re-timing, stabilization, colour management, or any other filtering.
- Refactoring anything outside the merge path.

## Background: why stream copy breaks

A video file is a container (`.mp4`, `.mts`) holding compressed streams. An H.264
stream is not independent images; it is keyframes plus deltas, preceded by an SPS
header declaring resolution, profile, and pixel format. The decoder reads that
header once and interprets all following packets under its assumptions.

`-c copy` moves compressed bytes without decoding. `-f concat -c copy` therefore
emits one header and staples every clip's packets behind it. Correct only if all
clips agree on what that header says.

The fix is to transcode: decode to raw pixels, resize, encode once. Raw frames
carry no header, so once every clip is raw and the same size there is nothing left
to disagree about.

## Verified facts

Established experimentally against the bundled ffmpeg 4.2.2
(`imageio_ffmpeg.get_ffmpeg_exe()`), which is the only binary available — there is
no `ffprobe` on this machine and `imageio-ffmpeg` does not ship one.

1. `imageio_ffmpeg.read_frames()` yields a metadata dict first, containing
   `source_size` (coded), `size` (**display size, rotation already applied**),
   `rotate`, `fps`, `codec`, `audio_codec`, and `duration`. For a clip coded
   640x360 tagged `rotate=90`, it reports
   `source_size: (640, 360), size: (360, 640), rotate: 270`.
2. ffmpeg 4.2.2 **applies autorotation inside `-filter_complex`**, not only in
   simple `-vf` graphs. Padding a rotate-tagged clip into a 640x360 box through
   both paths produced identical pillarboxed output (raw pixel read: left edge
   `(0,0,0)`, centre carries picture). No manual `transpose` filter is needed, and
   the filtergraph's view of a clip agrees with `meta['size']`.
3. `-metadata:s:v:0 rotate=90` is honoured on a `-c copy` remux but not preserved
   across a re-encode. The normalization path consumes rotation via autorotate and
   emits upright, untagged video, which is correct.

## Design

### Module structure

`main.py` is 214 lines and this work would push it past 350 while mixing three
unrelated jobs. Split into three modules:

| Module | Responsibility |
|---|---|
| `probe.py` | Probe clips; classify a group; build and run the target-dimension prompt |
| `merge.py` | Construct and execute ffmpeg commands for both merge paths |
| `main.py` | CLI parsing, file discovery, date grouping, orchestration |

Date grouping, proximity logic, and date selection in `main.py` are untouched.

### Probe

`probe_clip(path) -> ClipInfo` runs `ffmpeg -i <path>` once and parses stderr.
`ClipInfo` is a frozen dataclass:

```python
@dataclass(frozen=True)
class ClipInfo:
    path: Path
    coded_size: tuple[int, int]
    display_size: tuple[int, int]   # coded_size swapped when rotate is 90/270
    rotate: int                     # 0, 90, 180, or 270
    fps: float
    duration: float
    video_codec: str
    audio_codec: str | None         # None when the clip has no audio stream
    audio_sample_rate: int | None
    audio_layout: str | None        # ffmpeg's layout token: "mono", "stereo", "5.1"
    extension: str                  # lowercased suffix
```

`audio_layout` holds ffmpeg's own layout token rather than a channel count. The
gate only needs equality, and the token is what the `aformat` filter consumes, so
a count would only have to be converted back.

Python in `env/` is 3.8.8 despite the README claiming 3.10+, so these annotations
require `from __future__ import annotations`.

`read_frames()` is not used as the probe because it exposes no audio sample rate or
channel layout, both of which the passthrough gate needs. It *is* used as a test
oracle: a unit test asserts the stderr parser derives the same `display_size`,
`fps`, and `rotate` that `read_frames()` reports for the same file.

Probing spawns one short ffmpeg process per clip (header read only, no decoding).
All clips in the selected groups are probed up front behind a progress line.

A clip that fails to probe **aborts its group** with a clear message naming the
file. Silently dropping footage is worse than stopping.

### Group classification

`classify_group(clips) -> GroupPlan` returns either passthrough or normalize.

**Passthrough** (today's `-c copy` concat demuxer path, source extension preserved)
requires every clip in the group to agree on *all* of:

- `display_size`
- `fps`, compared rounded to 3 decimals so 29.97 and 29.970 match
- `extension`
- `video_codec`
- `audio_codec` — including all-absent, which is a valid uniform state
- `audio_sample_rate` and `audio_layout`

Codec and audio parameters are part of the gate because dimensions alone are not
sufficient: two 1920x1080/30fps `.mp4` clips can still be H.264 versus HEVC, or
44.1kHz versus 48kHz, and stream-copying those reproduces the same class of silent
corruption this work exists to eliminate.

Any disagreement selects **normalize**.

### Target selection

Prompted once per normalize group, then offered for reuse.

```
[2025-06-15] mixed dimensions:

  Detected:
   1. 1920x1080  (12 clips)  [most common]
   2. 1080x1920  (3 clips)

  Presets:
   3. 3840x2160  (4K UHD)
   4. 1280x720   (HD)

Choose target [1]: 1

  Apply 1920x1080 to the other 2 non-uniform groups too? [Y/n]:
```

- Detected dimensions sort by clip count descending; ties break toward larger area.
  The first entry is the default and bare Enter accepts it.
- Presets are `3840x2160`, `1920x1080`, `1280x720`, `1080x1920`, with any value
  already listed under Detected removed.
- Accepting the reuse offer applies that target to every remaining normalize group
  without further prompting; declining prompts per group.
- `--target-dimension WxH` supplies the answer non-interactively and suppresses all
  prompting, for scripted runs.

Groups classified passthrough never prompt, and print a one-line note saying they
are being stream-copied.

Frame rate is **not** prompted for. The target fps is the group's most common,
ties broken toward the higher rate.

### Merge execution

**Passthrough path** — unchanged from today: temp concat list, `-f concat -safe 0
-c copy`, output extension taken from the source.

**Normalize path** — a single ffmpeg invocation. For each input *i* at target
`WxH` and fps `F`:

```
[i:v]scale=W:H:force_original_aspect_ratio=decrease,
     pad=W:H:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=F[vi]
[i:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[ai]
```

joined by `[v0][a0][v1][a1]...concat=n=N:v=1:a=1[v][a]`.

- `force_original_aspect_ratio=decrease` then `pad` is the letterbox: scale until
  the whole frame fits inside the target, centre it, fill the remainder black.
- `setsar=1` normalizes pixel aspect ratio, which the concat filter requires.
- `fps=F` normalizes frame rate. Mixed frame rates break concat for the same reason
  mixed dimensions do.
- Rotation needs no filter; autorotate handles it (verified fact 2).

Audio stream counts must line up across concat segments. A clip with no audio gets
a silent companion input, `-f lavfi -t <clip duration> -i
anullsrc=channel_layout=stereo:sample_rate=48000`, appended after all real inputs;
the graph then references that input's index in place of `[i:a]` for that segment.
Command construction therefore returns both the input list and the filtergraph
together, so indices cannot drift apart. If *no* clip in the group has audio, the
graph degrades to `concat=n=N:v=1:a=0` with no audio output and no silent inputs.

Output flags: `-map "[v]" -map "[a]" -c:v <encoder> -pix_fmt yuv420p -c:a aac
-b:a 192k -movflags +faststart`, written to `.mp4`.

Command length is not a concern: N inputs of typical path length stay far below the
1 MB `ARG_MAX` on macOS.

### Output naming

Unchanged, except that normalize groups always get `.mp4` while passthrough groups
keep their source extension. Existing collision handling (`_01`, `_02` suffixes for
multiple groups sharing a date) is untouched and still applies. A date with both a
passthrough and a normalize group yields e.g. `2025-06-15_01.mts` and
`2025-06-15_02.mp4`.

### CLI additions

| Flag | Default | Description |
|---|---|---|
| `--target-dimension WxH` | *(prompt)* | Target for all non-uniform groups; suppresses prompting |
| `--encoder {libx264,h264_videotoolbox}` | `libx264` | Video encoder for the normalize path |
| `--crf N` | `18` | Quality for `libx264`; warns and is ignored under videotoolbox |
| `--bitrate RATE` | `12M` | Bitrate for `h264_videotoolbox`, which has no CRF mode; warns and is ignored under libx264 |

`h264_videotoolbox` uses the Mac's hardware encoder — substantially faster than
libx264 at some quality cost. It is opt-in.

### Dry run

`--dry-run` probes, prints the dimension report, the resolved target, each group's
classification, and which clips would be padded — then stops before encoding. It
still prompts, so the decision can be previewed.

### Error handling

- Probe failure: abort that group, name the file, continue to the next group.
- ffmpeg merge failure: report and continue to the next group, matching current
  behaviour.
- `--target-dimension` that fails to parse as `WxH`: exit with a usage error before
  any work begins.

## Testing

Pure functions, no ffmpeg required:

- `classify_group` — uniform; dimension mismatch; fps mismatch; extension mismatch;
  codec mismatch; audio sample-rate mismatch; mixed audio presence; the rotation
  trap (two clips both coded 1920x1080, one tagged `rotate=90`, must classify as
  normalize).
- Target menu construction — ordering by count, tie-break by area, preset dedup,
  default selection, `WxH` parsing.
- Filtergraph string construction — landscape into portrait target and the reverse;
  a clip already at target; the silent-audio substitution; the video-only degraded
  form.

Requiring ffmpeg:

- Probe parser versus `read_frames()` oracle on generated clips, including a
  rotate-tagged one.
- End-to-end: generate clips with `lavfi` at mixed dimensions and frame rates plus
  one rotate-tagged clip, merge, assert output dimensions, total duration, and that
  padded regions are black at the expected edges.
- Passthrough regression: a genuinely uniform group still selects the `-c copy`
  path, the constructed command matches today's shape, and the output's dimensions
  and duration are correct. Byte-identical comparison is deliberately not asserted —
  the MP4 muxer stamps `creation_time`, so identical inputs do not produce identical
  bytes across runs.

Test clips are generated at runtime with
`ffmpeg -f lavfi -i testsrc=... -f lavfi -i sine=...`; rotation is applied via a
`-c copy` remux with `-metadata:s:v:0 rotate=90`, which is verified to work on this
ffmpeg build.

## Documentation

`README.md` gains the four new flags in the options table, and a section explaining
the passthrough versus normalize decision, why non-uniform groups must be
re-encoded, and what letterboxing does to portrait clips.

## Risks

- **Generation loss.** Normalize re-encodes every clip in the group, including ones
  already at the target, recompressing already-lossy video. Accepted: the
  alternative (re-encoding only mismatched clips and stream-copying the rest) needs
  the re-encoded output to match the originals on profile, level, pix_fmt, SAR,
  timebase, and audio parameters, which libx264 cannot reliably reproduce against a
  camera's hardware encoder. That failure mode is a subtler version of the bug being
  fixed and is harder to notice.
- **Encode time.** Normalize is orders of magnitude slower than stream copy.
  Mitigated by the passthrough gate keeping uniform groups fast, and by
  `--encoder h264_videotoolbox`.
- **stderr parsing fragility.** The probe parses human-readable ffmpeg output, whose
  format is not a stable API. Mitigated by pinning `imageio-ffmpeg==0.5.1` (already
  pinned, ffmpeg 4.2.2) and by the `read_frames()` oracle test, which fails loudly
  if parsing drifts.
