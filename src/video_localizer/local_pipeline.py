"""User-selected local cuts and assembly of complete cloud-edited clips.

No subtitle recognition, erasure, drawing, translation or server rendering is
performed here. Provider readiness is deliberately separate from local readiness.
"""
from contextlib import contextmanager
from fractions import Fraction
import hashlib
import html
import json
import math
import os
from pathlib import Path
import tempfile
import time
import uuid

from . import _engine as engine
from .runtime import runtime_paths, running_revision
from . import __version__
from .config import write_json
from . import local_segments


KINDS = {"simple": "mediakit", "complex": "vozo", "keep": "passthrough"}
SCHEMA = "local-hybrid-v1"


def provider_status():
    return {
        "mediakit": {
            "automatic_submission_ready": False,
            "reason": "已查到云端擦除与云端加字幕两个 API；自动编排尚未接入，韩文完整链路尚未实测。",
        },
        "vozo": {
            "automatic_submission_ready": False,
            "reason": "公开画面翻译 API 已有客户端；尚未确认该接口调用的是 Visual Translate V2。",
        },
    }


def _options(options=None):
    values = options or runtime_paths()
    result = {key: str(values.get(key) or "") for key in ("ffmpeg", "ffprobe")}
    if not all(Path(value).is_file() for value in result.values()):
        raise ValueError("本地裁切与拼接需要 FFmpeg 和 FFprobe。")
    return result


def check_setup():
    try:
        _options()
        ready, error = True, None
    except ValueError as exc:
        ready, error = False, str(exc)
    return {"workflow": SCHEMA, "running_version": __version__,
            "runtime_revision": running_revision(), "process_id": os.getpid(),
            "local_processing_ready": ready,
            "local_error": error, "providers": provider_status(),
            "automatic_cloud_workflow_ready": False, "network_contacted": False,
            "classification": "user_selected", "subtitle_rendering": False,
            "server_processing_required": False}


def _path(value):
    if not isinstance(value, (str, os.PathLike)) or not Path(value).is_absolute():
        raise ValueError("请提供本机绝对路径。")
    path = Path(value)
    if path.resolve() != path or path.is_symlink() or any(c in str(path) for c in "\r\n\0"):
        raise ValueError("路径不能包含符号链接、目录跳转或控制字符。")
    return path


def _fingerprint(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def select_segments(specification, info):
    """Map an explicit human choice to contiguous source-frame ranges."""
    if not isinstance(specification, dict):
        raise ValueError("每条视频必须包含 input_path 及使用者选择的 kind 或 segments。")
    if set(specification) - {"input_path", "kind", "segments"}:
        raise ValueError("视频选择包含不支持的字段。")
    if ("kind" in specification) == ("segments" in specification):
        raise ValueError("请选择整片的 kind，或填写分段 segments；不能同时填写或都不填。")
    count, fps = info["frame_count"], Fraction(info["fps_ratio"])
    if "kind" in specification:
        kind = specification["kind"]
        if kind not in KINDS:
            raise ValueError("kind 仅支持 simple、complex、keep。")
        return [{"start_frame": 0, "end_frame": count, "provider": KINDS[kind]}]
    selections = specification["segments"]
    if not isinstance(selections, list) or not 1 <= len(selections) <= 100:
        raise ValueError("每条视频请选择 1–100 个连续片段。")
    result, previous_end = [], Fraction(0)
    for part in selections:
        if not isinstance(part, dict) or set(part) != {"start_seconds", "end_seconds", "kind"}:
            raise ValueError("每段必须填写 start_seconds、end_seconds 和 kind。")
        if part["kind"] not in KINDS:
            raise ValueError("kind 仅支持 simple、complex、keep。")
        for field in ("start_seconds", "end_seconds"):
            value = part[field]
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError("片段起止时间必须是非负有限秒数。")
        start, end = Fraction(str(part["start_seconds"])), Fraction(str(part["end_seconds"]))
        if start != previous_end or end <= start:
            raise ValueError("片段必须按时间顺序连续覆盖，不能重叠、留空或倒序。")
        # Explicit, deterministic nearest-frame snapping; never drop a source frame.
        a, b = int(start * fps + Fraction(1, 2)), int(end * fps + Fraction(1, 2))
        result.append({"start_frame": a, "end_frame": b, "provider": KINDS[part["kind"]]})
        previous_end = end
    if abs(previous_end - Fraction(count, 1) / fps) > Fraction(1, 2) / fps:
        raise ValueError("最后一段必须覆盖到原片结尾。")
    return local_segments.validate_segments(result, info)


@contextmanager
def _lock(folder):
    """Per-batch OS lock; never writes app-wide configuration or credentials."""
    with (folder / ".local.lock").open("a+b") as handle:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("该本地批次正在处理，请稍后继续。") from None
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _load(batch_dir):
    folder = _path(batch_dir)
    path = folder / "local-batch.json"
    engine.regular(path, 4 * 1024**2)
    report = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(report, dict) or report.get("schema") != SCHEMA
            or not isinstance(report.get("videos"), list) or not 1 <= len(report["videos"]) <= 20):
        raise ValueError("本地批次记录无效。")
    for index, item in enumerate(report["videos"], 1):
        if item.get("index") != index or item.get("plan_hash") != _fingerprint(item["plan"]):
            raise ValueError("本地分段计划已变化，请建立新批次。")
        _path(item["source"])
        if item.get("manifest") is not None and item.get("manifest_hash") != _fingerprint(item["manifest"]):
            raise ValueError("本地切段记录已变化。")
        for record in item.get("results", {}).values():
            candidate = _path(record["path"])
            if not candidate.is_relative_to(folder / f"video-{index:03d}" / "results"):
                raise ValueError("结果文件超出本地批次目录。")
    return folder, report


def _save(folder, report):
    write_json(folder / "local-batch.json", report)
    rows = []
    for item in report["videos"]:
        fps = Fraction(item["source_info"]["fps_ratio"])
        for number, part in enumerate(item["plan"], 1):
            result = item["results"].get(str(number))
            text = "保留原片" if part["provider"] == "passthrough" else "已导入处理结果" if result else "等待云端完整改字结果"
            rows.append("<tr>" + "".join("<td>" + html.escape(str(value)) + "</td>" for value in
                (item["index"], Path(item["source"]).name, number,
                 f'{float(part["start_frame"] / fps):.3f}–{float(part["end_frame"] / fps):.3f} 秒',
                 part["provider"], text)) + "</tr>")
    content = """<!doctype html><html lang="zh"><meta charset="utf-8"><title>本地分段处理清单</title>
<style>body{font:16px system-ui;max-width:1100px;margin:40px auto;padding:0 20px;color:#17202c}table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:12px;border-bottom:1px solid #ddd}p{line-height:1.7}</style>
<h1>本地分段处理清单</h1><p>由使用者指定简单／复杂片段；本地只裁切、整理处理结果和拼接，不识字、擦字或绘制字幕。云端完整改字接口仍需确认。此清单不表示成片质量已验收。</p>
<table><thead><tr><th>视频</th><th>原片</th><th>片段</th><th>原片时间</th><th>处理服务</th><th>状态</th></tr></thead><tbody>""" + "".join(rows) + "</tbody></table></html>"
    (folder / "处理清单.html").write_text(content, encoding="utf-8")


def _summary(folder, report):
    used = {part["provider"] for item in report["videos"] for part in item["plan"]} - {"passthrough"}
    return {"status": report["status"], "batch_dir": str(folder),
            "report_path": str(folder / "处理清单.html"),
            "local_operations": ["cut", "validate", "join", "preserve_original_audio"],
            "subtitle_rendering": False, "cloud_tasks_submitted": 0,
            "providers": {key: value for key, value in provider_status().items() if key in used},
            "videos": [{"index": item["index"], "input_path": item["source"], "status": item["status"],
                        "segments": [{**part, "segment_index": i,
                                      "input_path": (item.get("manifest") or {}).get("segments", [{}] * len(item["plan"]))[i-1].get("path"),
                                      "result_path": item["results"].get(str(i), {}).get("path")}
                                     for i, part in enumerate(item["plan"], 1)],
                        "output": item.get("output"), "visual_acceptance": item.get("visual_acceptance", "not_performed")}
                       for item in report["videos"]]}


def prepare(videos, output_dir, *, options=None, progress=None, cancelled=None):
    options = _options(options)
    if not isinstance(videos, list) or not 1 <= len(videos) <= 20:
        raise ValueError("每批请选择 1–20 条视频，并明确指定整片或各片段的简单／复杂类型。")
    items, seen = [], set()
    for index, specification in enumerate(videos, 1):
        if not isinstance(specification, dict) or "input_path" not in specification:
            raise ValueError("每条视频需要 input_path。")
        source = _path(specification["input_path"])
        if source.suffix.lower() != ".mp4" or source in seen:
            raise ValueError("原片应为不重复的 MP4 文件。")
        seen.add(source)
        info = local_segments.inspect_source(source, options, cancelled=cancelled)
        plan = select_segments(specification, info)
        items.append({"index": index, "source": str(source), "source_info": info,
                      "selection": specification, "plan": plan, "plan_hash": _fingerprint(plan),
                      "manifest": None, "manifest_hash": None, "results": {}, "status": "preparing"})
    destination = _path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    folder = destination / ("local-" + time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8])
    folder.mkdir()
    report = {"schema": SCHEMA, "status": "preparing", "videos": items}
    _save(folder, report)
    return resume_prepare(folder, options=options, progress=progress, cancelled=cancelled)


def resume_prepare(batch_dir, *, options=None, progress=None, cancelled=None):
    options = _options(options)
    folder = _path(batch_dir)
    with _lock(folder):
        folder, report = _load(folder)
        for item in report["videos"]:
            if cancelled and cancelled():
                report["status"] = "cancelled"
                _save(folder, report)
                return _summary(folder, report)
            if engine.digest(Path(item["source"])) != item["source_info"]["sha256"]:
                raise ValueError("原片已变化，不能继续使用该批次。")
            if progress:
                progress({"stage": "local_cut", "index": item["index"], "batch_dir": str(folder)})
            try:
                manifest = local_segments.cut_segments(item["source"], folder / f'video-{item["index"]:03d}',
                                                      item["plan"], options, cancelled=cancelled)
            except RuntimeError:
                if not (cancelled and cancelled()):
                    raise
                report["status"] = "cancelled"
                _save(folder, report)
                return _summary(folder, report)
            item["manifest"], item["manifest_hash"] = manifest, _fingerprint(manifest)
            if item["status"] == "preparing":
                item["status"] = "waiting_for_results"
            _save(folder, report)
        report["status"] = "needs_review" if all(item.get("output") for item in report["videos"]) else "waiting_for_results"
        _save(folder, report)
        return _summary(folder, report)


def status(batch_dir):
    return _summary(*_load(batch_dir))


def import_result(batch_dir, video_index, segment_index, result_path, *, options=None, cancelled=None):
    options = _options(options)
    folder = _path(batch_dir)

    def check_cancel():
        if cancelled and cancelled():
            raise RuntimeError("本地结果导入已取消。")

    def digest(path):
        value = hashlib.sha256()
        with path.open("rb") as stream:
            while True:
                check_cancel()
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                value.update(chunk)
        return value.hexdigest()

    with _lock(folder):
        folder, report = _load(folder)
        try:
            check_cancel()
            if type(video_index) is not int or not 1 <= video_index <= len(report["videos"]):
                raise ValueError("视频序号无效。")
            item = report["videos"][video_index - 1]
            if type(segment_index) is not int or not 1 <= segment_index <= len(item["plan"]):
                raise ValueError("片段序号无效。")
            if item["manifest"] is None:
                raise ValueError("请先完成本地切段。")
            part = item["plan"][segment_index - 1]
            if part["provider"] == "passthrough":
                raise ValueError("保留原片的片段不需要导入云端结果。")
            source = _path(result_path)
            if source.suffix.lower() != ".mp4":
                raise ValueError("请导入云端处理完成的 MP4。")
            info = local_segments.inspect_source(source, options, cancelled=cancelled)
            check_cancel()
            expected = Fraction(part["end_frame"] - part["start_frame"], 1) / Fraction(item["source_info"]["fps_ratio"])
            local_segments.validate_candidate(info, item["source_info"], float(expected), index=segment_index)
            result_dir = folder / f"video-{video_index:03d}" / "results"
            result_dir.mkdir(exist_ok=True)
            output = result_dir / f"segment-{segment_index:03d}-{info['sha256'][:16]}.mp4"
            if output.exists():
                if digest(output) != info["sha256"]:
                    raise ValueError("已保存结果发生变化，不会覆盖。")
                check_cancel()
            else:
                with tempfile.NamedTemporaryFile(dir=result_dir, suffix=".mp4", delete=False) as stream:
                    temp = Path(stream.name)
                try:
                    with source.open("rb") as incoming, temp.open("wb") as outgoing:
                        while True:
                            check_cancel()
                            chunk = incoming.read(1024 * 1024)
                            if not chunk:
                                break
                            outgoing.write(chunk)
                    if digest(temp) != info["sha256"] or digest(source) != info["sha256"]:
                        raise ValueError("复制期间云端结果文件发生变化。")
                    check_cancel()
                    # Publication is the commit boundary: after this rename,
                    # record the complete import even if cancellation arrives.
                    temp.rename(output)
                finally:
                    temp.unlink(missing_ok=True)
        except RuntimeError:
            if not (cancelled and cancelled()):
                raise
            report["status"] = "cancelled"
            _save(folder, report)
            return _summary(folder, report)
        previous = item["results"].get(str(segment_index))
        if previous and previous.get("sha256") == info["sha256"] and previous.get("path") == str(output):
            return _summary(folder, report)
        item["results"][str(segment_index)] = {"path": str(output), "sha256": info["sha256"],
                                               "provider": part["provider"], "origin": "user_imported",
                                               "visual_acceptance": "not_performed"}
        item["status"] = report["status"] = "waiting_for_results"
        item.pop("output", None)
        item.pop("output_sha256", None)
        _save(folder, report)
        return _summary(folder, report)


def join(batch_dir, *, options=None, progress=None, cancelled=None):
    options = _options(options)
    folder = _path(batch_dir)
    with _lock(folder):
        folder, report = _load(folder)
        # Preflight the entire batch; never produce a silently incomplete video.
        for item in report["videos"]:
            if not item["manifest"]:
                raise ValueError("请先完成本地切段。")
            if engine.digest(Path(item["source"])) != item["source_info"]["sha256"]:
                raise ValueError("原片已变化，拒绝拼接。")
            for number, part in enumerate(item["plan"], 1):
                if part["provider"] != "passthrough":
                    result = item["results"].get(str(number))
                    if not result:
                        raise ValueError(f"视频 {item['index']} 的片段 {number} 尚无完整改字结果。")
                    engine.regular(Path(result["path"]))
                    if engine.digest(Path(result["path"])) != result["sha256"]:
                        raise ValueError("云端结果文件已变化，拒绝拼接。")
        for item in report["videos"]:
            if cancelled and cancelled():
                report["status"] = "cancelled"
                _save(folder, report)
                return _summary(folder, report)
            if item.get("output"):
                output = _path(item["output"])
                if not output.is_relative_to(folder) or engine.digest(output) != item["output_sha256"]:
                    raise ValueError("已拼接视频被修改，拒绝复用。")
                continue
            candidates = [item["results"].get(str(i), {}).get("path") for i in range(1, len(item["plan"]) + 1)]
            identifier = _fingerprint({"manifest": item["manifest_hash"], "results": item["results"]})[:16]
            output = folder / f"video-{item['index']:03d}" / f"joined-{identifier}.mp4"
            if progress:
                progress({"stage": "local_join", "index": item["index"], "batch_dir": str(folder)})
            try:
                checks = local_segments.join_segments(item["source"], item["manifest"], candidates,
                                                      output, options, cancelled=cancelled)
            except RuntimeError:
                if not (cancelled and cancelled()):
                    raise
                report["status"] = "cancelled"
                _save(folder, report)
                return _summary(folder, report)
            item.update({"output": str(output), "output_sha256": engine.digest(output),
                         "technical_checks": checks, "status": "needs_review", "visual_acceptance": "not_performed"})
            _save(folder, report)
        report["status"] = "needs_review"
        _save(folder, report)
        return _summary(folder, report)
