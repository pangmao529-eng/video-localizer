"""Async stdio MCP for the user-selected local segment workflow."""

import json
import os
from pathlib import Path
import subprocess
import sys
import threading

from . import __version__
from .config import app_dir


PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
LOCAL_SELECTION = {"type": "object", "properties": {
    "input_path": {"type": "string", "minLength": 1},
    "kind": {"type": "string", "enum": ["simple", "complex", "keep"],
             "description": "Explicit human choice for the entire video. Use kind OR segments, never both."},
    "segments": {"type": "array", "minItems": 1, "maxItems": 100, "items": {
        "type": "object", "properties": {
            "start_seconds": {"type": "number", "minimum": 0},
            "end_seconds": {"type": "number", "minimum": 0},
            "kind": {"type": "string", "enum": ["simple", "complex", "keep"]}},
        "required": ["start_seconds", "end_seconds", "kind"], "additionalProperties": False}}},
    "required": ["input_path"], "additionalProperties": False}
LOCAL_BATCH = {"batch_dir": {"type": "string", "minLength": 1}}


def _tool(name, description, properties=None, required=(), read_only=False):
    return {"name": name, "description": description, "annotations": {"readOnlyHint": read_only},
            "inputSchema": {"type": "object", "properties": properties or {},
                            "required": list(required), "additionalProperties": False}}


TOOLS = [
    _tool("check_local_workflow", "Check local FFmpeg readiness and separate cloud capability gaps. No network, upload, paid task, text rendering or server processing.", read_only=True),
    _tool("prepare_local_batch", "Locally cut 1–20 MP4 videos using the human's explicit simple/complex/keep choices, for entire videos or contiguous time ranges. Simple routes to MediaKit; complex to Vozo V2. Never classify on the human's behalf. This development workflow does not yet submit cloud tasks: MediaKit complete replacement and Vozo V2 API selection remain unverified. Does not perform OCR, erasure or subtitle drawing. Poll batch_progress.",
          {"videos": {"type": "array", "items": LOCAL_SELECTION, "minItems": 1, "maxItems": 20},
           "output_dir": {"type": "string", "minLength": 1}}, ("videos", "output_dir")),
    _tool("local_batch_status", "Read the manual segment plan, saved files and pending provider capability checks. Does not label imported results as visually approved.", LOCAL_BATCH, ("batch_dir",), read_only=True),
    _tool("resume_local_preparation", "Resume local cuts using the saved human plan and source hashes; no cloud API call or subtitle rendering.", LOCAL_BATCH, ("batch_dir",)),
    _tool("import_local_result", "Import a human-selected complete cloud-edited MP4 for one planned segment. This is an interim path for web-exported results while API capabilities are being confirmed. Checks timing; does not edit text or approve quality.",
          {**LOCAL_BATCH, "video_index": {"type": "integer", "minimum": 1, "maximum": 20},
           "segment_index": {"type": "integer", "minimum": 1, "maximum": 100},
           "result_path": {"type": "string", "minLength": 1}},
          ("batch_dir", "video_index", "segment_index", "result_path")),
    _tool("join_local_batch", "Locally join every selected cloud result in original source order, normalize compatible video specifications, and preserve original audio. Missing clips, changed duration or aspect ratio stop assembly. No subtitle rendering or server jobs. Outputs need human visual review. Poll batch_progress.", LOCAL_BATCH, ("batch_dir",)),
    _tool("check_setup", "Check local runtime readiness and actual provider capability gaps. No network or configuration writes.", read_only=True),
    _tool("open_configuration", "Open the local workflow status and assistant connection window. No model keys or server settings are required."),
    _tool("cancel_batch", "Cancel current local work and preserve checkpoints. No cloud task is submitted by this version."),
    _tool("batch_progress", "Wait briefly for local cutting, importing or joining progress. waiting_for_results needs cloud-result imports; needs_review requires human visual review.",
          {"wait_seconds": {"type": "integer", "minimum": 0, "maximum": 20}}, read_only=True),
]


def _absolute(value):
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError("MCP 文件、批次和输出目录请使用本机绝对路径。")


class Session:
    def __init__(self):
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.cancel = threading.Event()
        self.running = False
        self.state = {"status": "idle"}

    def _run(self, operation, args):
        def update(event):
            with self.lock:
                previous = self.state.get("progress", {})
                # Retain the current phase only for this video.
                retained = {key: previous[key] for key in ("phase",) if key in previous}
                if event.get("stage") in {"batch_started", "start"} or previous.get("index") != event.get("index"):
                    retained = {}
                self.state = {"status": "processing", "operation": operation, "progress": {**retained, **event},
                              "cancellation_requested": self.cancel.is_set()}
        try:
            if operation in {"prepare_local_batch", "resume_local_preparation", "join_local_batch", "import_local_result"}:
                from . import local_pipeline
                function = {"prepare_local_batch": local_pipeline.prepare,
                            "resume_local_preparation": local_pipeline.resume_prepare,
                            "join_local_batch": local_pipeline.join,
                            "import_local_result": local_pipeline.import_result}[operation]
                if operation == "import_local_result":
                    result = function(**args, cancelled=self.cancel.is_set)
                else:
                    result = function(**args, progress=update, cancelled=self.cancel.is_set)
            else:
                raise ValueError("不支持的后台任务类型。")
            result = {**result, "operation": operation}
        except Exception as exc:
            result = {"status": "failed", "operation": operation, "message": str(exc)}
        with self.lock:
            self.state = result
            self.running = False
            self.done.set()

    def _start(self, operation, args):
        with self.lock:
            if self.running:
                raise ValueError("当前连接已有任务运行，请查看 batch_progress 或取消后重试。")
            self.state = {"status": "processing", "operation": operation}
            self.running = True
            self.done.clear()
            self.cancel.clear()
            # On ordinary stdio EOF, allow the cancellation callback to stop an
            # active transfer and persist its checkpoint before Python exits.
            threading.Thread(target=self._run, args=(operation, args), daemon=False).start()
            return self.state.copy()

    def call(self, name, args):
        if not isinstance(args, dict):
            raise ValueError("工具参数需要 JSON 对象。")
        if name in {"check_local_workflow", "check_setup"} and not args:
            from .workflow_config import check_setup
            return check_setup()
        if name == "local_batch_status" and set(args) == {"batch_dir"}:
            from .local_pipeline import status
            _absolute(args["batch_dir"])
            return status(**args)
        if name == "prepare_local_batch" and set(args) == {"videos", "output_dir"}:
            _absolute(args["output_dir"])
            if not isinstance(args["videos"], list) or not 1 <= len(args["videos"]) <= 20:
                raise ValueError("请选择 1–20 条视频及其简单／复杂类型。")
            for item in args["videos"]:
                if not isinstance(item, dict) or set(item) - LOCAL_SELECTION["properties"].keys():
                    raise ValueError("视频分段选择格式无效。")
                _absolute(item.get("input_path"))
                if ("kind" in item) == ("segments" in item):
                    raise ValueError("需要使用者明确选择整片 kind 或各片段 segments。")
            return self._start(name, args)
        if name in {"resume_local_preparation", "join_local_batch"} and set(args) == {"batch_dir"}:
            _absolute(args["batch_dir"])
            return self._start(name, args)
        if name == "import_local_result" and set(args) == {"batch_dir", "video_index", "segment_index", "result_path"}:
            for key in ("batch_dir", "result_path"):
                _absolute(args[key])
            for key, maximum in (("video_index", 20), ("segment_index", 100)):
                if type(args[key]) is not int or not 1 <= args[key] <= maximum:
                    raise ValueError("视频或片段序号无效。")
            return self._start(name, args)
        if name == "open_configuration" and not args:
            launcher = Path(os.environ.get("VIDEO_LOCALIZER_EXE") or app_dir() / "video-localizer.exe")
            if not launcher.is_absolute() or not launcher.is_file():
                raise ValueError("找不到本机安装的 Video Localizer，请先安装 Windows 版。")
            subprocess.Popen([str(launcher), "setup", "--gui"], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return {"status": "window_requested", "message": "已请求打开本地工作流窗口。"}
        if name == "cancel_batch" and not args:
            with self.lock:
                if self.running:
                    self.cancel.set()
                    self.state["cancellation_requested"] = True
                return self.state.copy()
        if name == "batch_progress" and not set(args) - {"wait_seconds"}:
            seconds = args.get("wait_seconds", 10)
            if type(seconds) is not int or not 0 <= seconds <= 20:
                raise ValueError("wait_seconds 取值为 0–20。")
            with self.lock:
                active = self.running
            if active:
                self.done.wait(seconds)
            with self.lock:
                return self.state.copy()
        raise ValueError("工具名或参数无效。")


LOCAL_TOOL_NAMES = {tool["name"] for tool in TOOLS}


def serve(*, local_only=True):
    # Both command names expose the same current workflow. Old paid commands
    # cannot be reached by changing the entry-point flag or calling by name.
    session = Session()
    tools = TOOLS
    available = {tool["name"] for tool in tools}
    output = sys.stdout.buffer
    try:
        for line in sys.stdin.buffer:
            request_id = None
            try:
                request = json.loads(line)
                if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
                    raise ValueError()
                if "id" not in request:
                    continue
                request_id = request["id"]
                method, params = request.get("method"), request.get("params") or {}
                if not isinstance(params, dict):
                    raise ValueError()
                if method == "initialize":
                    version = params.get("protocolVersion")
                    result = {"protocolVersion": version if version in PROTOCOLS else PROTOCOLS[0],
                              "capabilities": {"tools": {}}, "serverInfo": {"name": "video-localizer", "version": __version__}}
                elif method == "tools/list":
                    result = {"tools": tools}
                elif method == "ping":
                    result = {}
                elif method == "tools/call":
                    try:
                        if params.get("name") not in available:
                            raise ValueError("此入口不提供该处理流程。")
                        value = session.call(params.get("name"), params.get("arguments", {}))
                        result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}],
                                  "isError": value.get("status") in {"failed", "paused_error"}}
                    except (ValueError, OSError, RuntimeError) as exc:
                        result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
                else:
                    raise KeyError(method)
                response = {"jsonrpc": "2.0", "id": request_id, "result": result}
            except (ValueError, KeyError, TypeError) as exc:
                code = -32700 if isinstance(exc, json.JSONDecodeError) else -32601 if isinstance(exc, KeyError) else -32600
                response = {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": "Unsupported method or invalid request"}}
            output.write((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
            output.flush()
    finally:
        session.cancel.set()
