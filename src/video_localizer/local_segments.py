"""Local manual cuts and mechanical assembly; no text or visual editing.

All ranges are start-inclusive/end-exclusive source frames. Cloud outputs may
use a different frame rate or size, but must retain each segment's duration and
aspect ratio. Normalization changes encoding only; it never stretches time,
trims a provider's result, draws text, or pads a missing result.
"""

from fractions import Fraction
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import time
import uuid

from . import _engine as engine
from .config import write_json
from .runtime import publish as _publish


SCHEMA = 1
PROVIDERS = {"mediakit", "vozo", "passthrough"}
MAX_SEGMENTS = 200
MAX_DURATION = 1200
MAX_FRAMES = 144001


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _path(value):
    path = Path(value).expanduser().absolute()
    _check(path.resolve() == path and not path.is_symlink(), "路径不能包含符号链接或目录跳转。")
    _check(not any(char in str(path) for char in "\r\n\x00"), "路径包含不支持的字符。")
    return path


def _cancel(cancelled):
    if cancelled and cancelled():
        raise RuntimeError("本地处理已取消；已保存的片段可继续使用。")


def _run(args, *, cancelled=None, timeout=900, output_limit=32 * 1024**2):
    """Run local binaries without a shell or visible helper window."""
    _cancel(cancelled)
    with tempfile.TemporaryFile() as output:
        child = subprocess.Popen(args, shell=False, stdin=subprocess.DEVNULL,
                                 stdout=output, stderr=subprocess.DEVNULL,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        started = time.monotonic()
        try:
            while child.poll() is None:
                _cancel(cancelled)
                _check(time.monotonic() - started < timeout, "本地视频处理超时。")
                _check(os.fstat(output.fileno()).st_size <= output_limit, "视频探测结果过大。")
                time.sleep(.05)
            _cancel(cancelled)
            _check(child.returncode == 0, "本地视频处理失败；请检查输入视频和 FFmpeg。")
            _check(os.fstat(output.fileno()).st_size <= output_limit, "视频探测结果过大。")
            output.seek(0)
            return output.read(output_limit)
        finally:
            if child.poll() is None:
                child.kill()
            child.wait()


def _probe(path, options, *, cancelled=None):
    engine.regular(path)
    with path.open("rb") as stream:
        header = stream.read(12)
    _check(len(header) == 12 and header[4:8] == b"ftyp", "输入须为 MP4 视频。")
    raw = _run([options["ffprobe"], "-v", "error", "-protocol_whitelist", "file,pipe",
                "-show_streams", "-show_format", "-of", "json", str(path)], cancelled=cancelled)
    data = json.loads(raw)
    streams = data.get("streams", [])
    videos = [s for s in streams if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    _check(len(videos) == 1 and len(audios) <= 1, "仅支持一个视频流和至多一个原声音轨。")
    _check("mp4" in data.get("format", {}).get("format_name", "").split(","), "输入须为 MP4 视频。")
    video = videos[0]
    try:
        fps = Fraction(video["avg_frame_rate"])
        width, height = int(video["width"]), int(video["height"])
        rotation = float(video.get("tags", {}).get("rotate", 0))
        for item in video.get("side_data_list", []):
            rotation = float(item.get("rotation", rotation))
        _check(math.isfinite(rotation) and rotation % 360 == 0,
               "请先导出方向固定的视频，当前不处理旋转元数据。")
        _check(0 < fps <= 120 and width > 0 and height > 0 and width % 2 == height % 2 == 0,
               "视频需要有效帧率（最高 120 fps）和偶数画幅。")
        _check(video.get("sample_aspect_ratio", "1:1") in ("1:1", "N/A", "0:1"),
               "当前只支持方形像素的视频。")
    except (KeyError, ZeroDivisionError, TypeError):
        raise ValueError("无法读取视频规格。") from None
    frame_data = json.loads(_run([
        options["ffprobe"], "-v", "error", "-protocol_whitelist", "file,pipe", "-select_streams", "v:0",
        "-show_frames", "-show_entries", "frame=best_effort_timestamp_time,pkt_duration_time,duration_time",
        "-of", "json", str(path)], cancelled=cancelled))
    frames = frame_data.get("frames", [])
    _check(isinstance(frames, list) and 0 < len(frames) <= MAX_FRAMES, "视频帧数超出支持范围。")
    try:
        timestamps = [float(row["best_effort_timestamp_time"]) for row in frames]
        step = float(1 / fps)
        tolerance = max(.0001, step / 1000)
        _check(all(math.isfinite(value) for value in timestamps), "视频时间戳无效。")
        _check(abs(timestamps[0]) <= .001, "视频时间轴起点不是零；请先导出从零开始的视频。")
        _check(all(abs((current - previous) - step) <= tolerance
                   for previous, current in zip(timestamps, timestamps[1:])),
               "当前仅支持恒定帧率视频，不会自动改变原片时间轴。")
        final_duration = float(frames[-1].get("duration_time", frames[-1].get("pkt_duration_time", step)))
        _check(math.isfinite(final_duration) and abs(final_duration - step) <= tolerance,
               "视频末帧时长不规则。")
    except (KeyError, TypeError):
        raise ValueError("无法读取可靠的逐帧时间轴。") from None
    duration = float(Fraction(len(frames), 1) / fps)
    _check(0 < duration <= MAX_DURATION, "单条视频最长支持 20 分钟。")
    return {"width": width, "height": height, "fps_ratio": str(fps),
            "frame_count": len(frames), "duration": duration, "duration_seconds": duration,
            "has_audio": bool(audios), "audio_codec": audios[0].get("codec_name") if audios else None,
            "video_codec": video.get("codec_name"), "video_start_seconds": timestamps[0],
            "bytes": path.stat().st_size}


def inspect_source(source, options, *, cancelled=None):
    """Read and validate the actual timeline without changing the source."""
    source = _path(source)
    before = engine.digest(source)
    info = _probe(source, options, cancelled=cancelled)
    _check(engine.digest(source) == before, "探测期间原视频发生变化。")
    return {"source": str(source), "sha256": before, **info}


def validate_segments(segments, info):
    """Require explicit human routing and an exact ordered partition."""
    _check(isinstance(segments, list) and 1 <= len(segments) <= MAX_SEGMENTS,
           "请指定 1–200 个片段。")
    _check(isinstance(info, dict) and type(info.get("frame_count")) is int and info["frame_count"] > 0,
           "原片帧数无效。")
    expected_start, clean = 0, []
    for segment in segments:
        _check(isinstance(segment, dict) and set(segment) == {"start_frame", "end_frame", "provider"},
               "每段仅接受 start_frame、end_frame、provider。")
        start, end, provider = (segment[key] for key in ("start_frame", "end_frame", "provider"))
        _check(type(start) is int and type(end) is int and 0 <= start < end <= info["frame_count"],
               "片段须使用有效的起止帧（起点包含，终点不包含）。")
        _check(start == expected_start, "片段必须按原时间轴连续覆盖，不能有空隙、重叠或乱序。")
        _check(isinstance(provider, str) and provider in PROVIDERS,
               "片段类型只能为 mediakit、vozo 或 passthrough。")
        clean.append(dict(segment))
        expected_start = end
    _check(expected_start == info["frame_count"], "片段必须覆盖到原视频最后一帧。")
    return clean


def _cuts_info(info, segments, folder):
    fps = Fraction(info["fps_ratio"])
    return [{**segment, "index": index, "path": str(folder / f"part-{index:03d}.mp4"),
             "frame_count": segment["end_frame"] - segment["start_frame"],
             "start_seconds": float(Fraction(segment["start_frame"], 1) / fps),
             "duration_seconds": float(Fraction(segment["end_frame"] - segment["start_frame"], 1) / fps),
             "sha256": None}
            for index, segment in enumerate(segments, 1)]


def cut_segments(source, work_dir, segments, options, *, cancelled=None):
    """Cut exactly the user-selected frames and save a resumable manifest."""
    source, work = _path(source), _path(work_dir)
    info = inspect_source(source, options, cancelled=cancelled)
    clean = validate_segments(segments, info)
    folder = _path(work / "local-segments")
    _check(not source.is_relative_to(folder), "原片不能放在分段输出目录内。")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "manifest.json"
    manifest = {"schema": SCHEMA, "source_info": info, "directory": str(folder),
                "range_convention": "start_inclusive_end_exclusive",
                "segments": _cuts_info(info, clean, folder),
                "local_operations": "manual frame cuts; mechanical video encoding; no text editing"}
    if path.exists():
        engine.regular(path, 1024**2)
        saved = json.loads(path.read_text(encoding="utf-8"))
        _check(isinstance(saved, dict) and
               {key: value for key, value in saved.items() if key != "segments"} ==
               {key: value for key, value in manifest.items() if key != "segments"},
               "原片或分段配置已变化，不能继续使用旧清单。")
        _check(isinstance(saved.get("segments"), list) and len(saved["segments"]) == len(clean),
               "分段清单无效。")
        for current, previous in zip(manifest["segments"], saved["segments"]):
            _check(isinstance(previous, dict) and
                   {key: value for key, value in previous.items() if key != "sha256"} ==
                   {key: value for key, value in current.items() if key != "sha256"},
                   "片段路径或帧范围已变化。")
            current["sha256"] = previous.get("sha256")
    else:
        _check(not any(Path(segment["path"]).exists() for segment in manifest["segments"]),
               "片段文件已存在但没有清单，不会覆盖。")
        write_json(path, manifest)
    for segment in manifest["segments"]:
        _cancel(cancelled)
        target = _path(segment["path"])
        if segment["sha256"]:
            engine.regular(target)
            _check(engine.digest(target) == segment["sha256"], "已保存的片段哈希变化。")
            continue
        _check(not target.exists(), "片段文件已存在但没有校验记录，不会覆盖。")
        temporary = folder / (".cut-" + uuid.uuid4().hex + ".mp4")
        arguments = engine.ffinput(options["ffmpeg"], source) + [
            "-n", "-map", "0:v:0", "-vf",
            f"trim=start_frame={segment['start_frame']}:end_frame={segment['end_frame']},setpts=PTS-STARTPTS",
            "-fps_mode", "passthrough", "-c:v", "libx264", "-preset", "fast", "-crf", "18",
            "-pix_fmt", "yuv420p", "-map_metadata", "-1"]
        if info["has_audio"]:
            start = segment["start_seconds"]
            end = start + segment["duration_seconds"]
            arguments += ["-map", "0:a:0", "-af",
                          f"atrim=start={start:.12f}:end={end:.12f},asetpts=PTS-STARTPTS",
                          "-c:a", "aac", "-b:a", "192k"]
        arguments += ["-movflags", "+faststart", str(temporary)]
        try:
            _run(arguments, cancelled=cancelled)
            actual = _probe(temporary, options, cancelled=cancelled)
            _check(actual["frame_count"] == segment["frame_count"] and
                   actual["fps_ratio"] == info["fps_ratio"] and
                   (actual["width"], actual["height"]) == (info["width"], info["height"]),
                   "本地切分的帧数、帧率或尺寸不符，未发布此段。")
            _check(engine.digest(source) == info["sha256"], "切分期间原片发生变化。")
            segment["sha256"] = engine.digest(temporary)
            _publish(temporary, target)
            write_json(path, manifest)
        finally:
            temporary.unlink(missing_ok=True)
    return manifest


def _compatible_media(info):
    return {"hasAudio": info["has_audio"], "audioCodec": info["audio_codec"]}


def validate_candidate(actual, source_info, duration, *, index=None):
    label = f"第 {index} 段" if index is not None else "云端结果"
    _check(abs(actual["duration_seconds"] - duration) <= .001,
           f"{label}时长改变；不会裁掉内容、补帧或拉伸时间来拼接。")
    _check(actual["width"] * source_info["height"] == actual["height"] * source_info["width"],
           f"{label}画幅比例改变；不会拉伸画面。")


def join_segments(source, manifest, candidates, out, options, *, cancelled=None):
    """Assemble all cloud results in original order and copy original audio.

    `candidates` has one entry per segment. A passthrough entry may be None;
    its hash-checked cut is used. No missing processed segment can be skipped.
    Different frame rates are normalized only when duration matches within
    1 ms; frame count after normalization must exactly match the source range.
    """
    source, output = _path(source), _path(out)
    _check(output.suffix.lower() == ".mp4" and not output.exists(), "输出须为尚不存在的 MP4 文件。")
    info = inspect_source(source, options, cancelled=cancelled)
    _check(isinstance(manifest, dict) and manifest.get("schema") == SCHEMA and
           manifest.get("source_info") == info and
           manifest.get("range_convention") == "start_inclusive_end_exclusive",
           "拼接清单与原视频不一致。")
    segments = manifest.get("segments")
    _check(isinstance(segments, list), "拼接清单没有片段。")
    clean = validate_segments([{key: segment.get(key) for key in ("start_frame", "end_frame", "provider")}
                               for segment in segments], info)
    folder = _path(manifest["directory"])
    expected = _cuts_info(info, clean, folder)
    for saved, planned in zip(segments, expected):
        _check({key: value for key, value in saved.items() if key != "sha256"} ==
               {key: value for key, value in planned.items() if key != "sha256"},
               "拼接清单路径或帧范围已变化。")
    _check(isinstance(candidates, (list, tuple)) and len(candidates) == len(segments),
           "必须提供每个片段的处理结果，不能跳过缺失片段。")
    paths, reports = [], []
    for segment, candidate in zip(segments, candidates):
        _cancel(cancelled)
        if segment["provider"] == "passthrough":
            _check(candidate is None or _path(candidate) == _path(segment["path"]),
                   "保留原画片段只能使用原切分文件。")
            candidate = segment["path"]
        _check(candidate is not None, f"第 {segment['index']} 段缺少云端处理结果。")
        candidate = _path(candidate)
        _check(candidate not in (source, output), "不能把整条原片或输出自身作为云端片段。")
        actual = inspect_source(candidate, options, cancelled=cancelled)
        if segment["provider"] == "passthrough":
            _check(actual["sha256"] == segment["sha256"], "保留原画片段哈希变化。")
        validate_candidate(actual, info, segment["duration_seconds"], index=segment["index"])
        paths.append(candidate)
        reports.append(actual)
    _check(len(set(paths)) == len(paths), "处理结果文件重复，请核对各段对应关系。")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".local-join-", dir=output.parent) as directory:
        scratch = Path(directory)
        normalized = []
        for segment, path in zip(segments, paths):
            target = scratch / f"normalized-{segment['index']:03d}.mp4"
            _run(engine.ffinput(options["ffmpeg"], path) + [
                "-n", "-map", "0:v:0", "-an", "-vf",
                f"scale={info['width']}:{info['height']}:flags=lanczos,setsar=1,"
                f"fps={info['fps_ratio']}:round=near,setpts=PTS-STARTPTS",
                "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p",
                "-video_track_timescale", str(Fraction(info["fps_ratio"]).numerator),
                "-map_metadata", "-1", str(target)], cancelled=cancelled)
            actual = _probe(target, options, cancelled=cancelled)
            _check(actual["frame_count"] == segment["frame_count"] and
                   actual["fps_ratio"] == info["fps_ratio"],
                   "统一规格后片段帧数不符，未拼接，不会补帧或截断。")
            normalized.append(target)
        listing = scratch / "inputs.ffconcat"
        listing.write_text("ffconcat version 1.0\n" + "\n".join(
            "file '" + path.as_posix().replace("'", "'\\''") + "'" for path in normalized) + "\n",
            encoding="utf-8")
        temporary = scratch / "joined.mp4"
        _run([options["ffmpeg"], "-nostdin", "-hide_banner", "-loglevel", "error", "-n",
              "-protocol_whitelist", "file,pipe", "-f", "concat", "-safe", "0", "-i", str(listing),
              "-protocol_whitelist", "file,pipe", "-i", str(source), "-map", "0:v:0", "-map", "1:a:0?",
              "-c:v", "copy", "-c:a", "copy", "-map_metadata", "-1", "-movflags", "+faststart",
              str(temporary)], cancelled=cancelled)
        result = _probe(temporary, options, cancelled=cancelled)
        _check(result["frame_count"] == info["frame_count"] and result["fps_ratio"] == info["fps_ratio"]
               and (result["width"], result["height"]) == (info["width"], info["height"]),
               "拼接结果的时间轴或画幅与原片不同，未发布。")
        engine.verify_full_audio(source, temporary, _compatible_media(info), _compatible_media(result), options)
        _run(engine.ffinput(options["ffmpeg"], temporary) +
             ["-xerror", "-map", "0:v:0", "-map", "0:a?", "-f", "null", "-"], cancelled=cancelled)
        _check(engine.digest(source) == info["sha256"] and
               all(engine.digest(path) == report["sha256"] for path, report in zip(paths, reports)),
               "拼接期间原片或云端结果发生变化。")
        _cancel(cancelled)
        sha256 = engine.digest(temporary)
        _publish(temporary, output)
    return {"path": str(output), "sha256": sha256, "source_sha256": info["sha256"],
            "frame_count": result["frame_count"], "duration_seconds": result["duration"],
            "width": result["width"], "height": result["height"], "fps_ratio": result["fps_ratio"],
            "original_audio_preserved": True, "technical_check": "passed",
            "visual_acceptance": "not_performed", "segment_count": len(segments),
            "local_operations": "mechanical scale/fps/codec normalization; ordered concat; original audio copy",
            "normalized_segments": [{"index": segment["index"], "provider": segment["provider"],
                                     "input_sha256": report["sha256"], "input_fps_ratio": report["fps_ratio"],
                                     "input_width": report["width"], "input_height": report["height"]}
                                    for segment, report in zip(segments, reports)]}
