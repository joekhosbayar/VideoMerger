from __future__ import annotations

from pathlib import Path

from merge import build_filtergraph, build_normalize_command, build_passthrough_command
from probe import ClipInfo


def clip(name="a.mp4", size=(1920, 1080), audio=True, duration=10.0) -> ClipInfo:
    return ClipInfo(
        path=Path("/clips") / name,
        coded_size=size,
        display_size=size,
        rotate=0,
        fps=30.0,
        duration=duration,
        video_codec="h264",
        audio_codec="aac" if audio else None,
        audio_sample_rate=48000 if audio else None,
        audio_layout="stereo" if audio else None,
        extension=".mp4",
    )


def test_each_input_is_scaled_padded_and_fps_normalized():
    graph, _, _ = build_filtergraph([clip("a.mp4"), clip("b.mp4")], (1920, 1080), 30.0)
    assert (
        "[0:v]scale=1920:1080:force_original_aspect_ratio=decrease,"
        "pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30[v0]"
    ) in graph
    assert "[1:v]scale=1920:1080" in graph


def test_concat_joins_every_segment():
    graph, _, has_audio = build_filtergraph([clip(), clip(), clip()], (1280, 720), 30.0)
    assert "[v0][a0][v1][a1][v2][a2]concat=n=3:v=1:a=1[v][a]" in graph
    assert has_audio is True


def test_audio_is_resampled_and_reformatted():
    graph, _, _ = build_filtergraph([clip()], (1280, 720), 30.0)
    assert (
        "[0:a]aresample=48000,aformat=sample_fmts=fltp:"
        "channel_layouts=stereo[a0]"
    ) in graph


def test_silent_clip_gets_an_anullsrc_input():
    clips = [clip("a.mp4", audio=True), clip("b.mp4", audio=False, duration=4.5)]
    graph, silent_durations, has_audio = build_filtergraph(clips, (1280, 720), 30.0)
    assert has_audio is True
    assert silent_durations == [4.5]
    # Two real inputs occupy indices 0 and 1, so the silent input is index 2.
    assert "[0:a]aresample" in graph
    assert "[2:a]aresample" in graph
    assert "[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]" in graph


def test_group_with_no_audio_at_all_degrades_to_video_only():
    clips = [clip("a.mp4", audio=False), clip("b.mp4", audio=False)]
    graph, silent_durations, has_audio = build_filtergraph(clips, (1280, 720), 30.0)
    assert has_audio is False
    assert silent_durations == []
    assert "aresample" not in graph
    assert "[v0][v1]concat=n=2:v=1:a=0[v]" in graph


def test_fractional_fps_is_formatted_without_trailing_zeros():
    graph, _, _ = build_filtergraph([clip()], (1280, 720), 29.97)
    assert "fps=29.97[v0]" in graph


def test_normalize_command_shape():
    cmd = build_normalize_command(
        "/ff", [clip("a.mp4"), clip("b.mp4")], (1920, 1080), 30.0, Path("/out/x.mp4")
    )
    assert cmd[0] == "/ff"
    assert cmd.count("-i") == 2
    assert "-filter_complex" in cmd
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    assert cmd[cmd.index("-crf") + 1] == "18"
    assert cmd[cmd.index("-pix_fmt") + 1] == "yuv420p"
    assert "-movflags" in cmd
    assert cmd[-1] == "/out/x.mp4"
    assert cmd[-2] == "-y"


def test_normalize_command_maps_audio_when_present():
    cmd = build_normalize_command("/ff", [clip()], (1920, 1080), 30.0, Path("/out/x.mp4"))
    assert "[a]" in cmd
    assert cmd[cmd.index("-c:a") + 1] == "aac"


def test_normalize_command_omits_audio_mapping_when_absent():
    cmd = build_normalize_command(
        "/ff", [clip(audio=False)], (1920, 1080), 30.0, Path("/out/x.mp4")
    )
    assert "[a]" not in cmd
    assert "-c:a" not in cmd


def test_normalize_command_appends_anullsrc_inputs_after_real_ones():
    clips = [clip("a.mp4", audio=True), clip("b.mp4", audio=False, duration=4.5)]
    cmd = build_normalize_command("/ff", clips, (1920, 1080), 30.0, Path("/out/x.mp4"))
    assert "anullsrc=channel_layout=stereo:sample_rate=48000" in cmd
    assert cmd[cmd.index("-t") + 1] == "4.500"
    # The lavfi input must come after both real inputs to keep indices stable.
    assert cmd.index("/clips/b.mp4") < cmd.index("lavfi")


def test_videotoolbox_uses_bitrate_not_crf():
    cmd = build_normalize_command(
        "/ff",
        [clip()],
        (1920, 1080),
        30.0,
        Path("/out/x.mp4"),
        encoder="h264_videotoolbox",
        bitrate="20M",
    )
    assert cmd[cmd.index("-c:v") + 1] == "h264_videotoolbox"
    assert cmd[cmd.index("-b:v") + 1] == "20M"
    assert "-crf" not in cmd


def test_passthrough_command_is_unchanged_stream_copy():
    cmd = build_passthrough_command("/ff", "/tmp/list.txt", Path("/out/x.mts"))
    assert cmd == [
        "/ff",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        "/tmp/list.txt",
        "-c",
        "copy",
        "-y",
        "/out/x.mts",
    ]
