"""CLI for manual segmentation, result import and local assembly."""
import argparse
import json
from pathlib import Path
import sys

from . import __version__


def main():
    parser = argparse.ArgumentParser(prog="video-localizer",
        description="视频改字：手动选择简单／复杂片段，导入云端成片，本地裁切与拼接。",
        epilog="本版本尚未启用自动云端提交；拼接完成后仍需人工检查画面。")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(required=True, dest="command")
    setup = commands.add_parser("setup", help="查看当前工作流与本地环境；不需要模型或服务器配置")
    setup.add_argument("--gui", action="store_true")
    commands.add_parser("doctor", help="只读检查当前本地能力和云端待验证项")
    commands.add_parser("local-doctor", help="doctor 的兼容名称")
    commands.add_parser("migrate-configuration", help="归档固定的旧模型和素材服务器配置，保留凭据及历史任务")
    commands.add_parser("mcp", help="启动当前本地工作流的 stdio MCP")
    commands.add_parser("mcp-local", help="mcp 的兼容名称")
    host = commands.add_parser("connect", help="把已安装插件连接到选定的 AI 助手")
    host.add_argument("--host", choices=["codex", "claude", "cursor", "copilot", "generic"], required=True)
    host.add_argument("--print", action="store_true", dest="preview")
    prepare = commands.add_parser("local-prepare", help="按使用者的简单／复杂选择在本地裁切")
    prepare.add_argument("--plan", required=True, help="UTF-8 JSON 数组：input_path 加 kind 或 segments")
    prepare.add_argument("--output", required=True, dest="output_dir")
    for name in ("local-status", "local-resume-preparation", "local-join"):
        sub = commands.add_parser(name, help="查看、恢复本地切段，或拼接已完整改字的结果")
        sub.add_argument("--batch-dir", required=True)
    result = commands.add_parser("local-import-result", help="导入云端已完成改字的片段")
    result.add_argument("--batch-dir", required=True)
    result.add_argument("--video-index", required=True, type=int)
    result.add_argument("--segment-index", required=True, type=int)
    result.add_argument("--result-path", required=True)
    options = vars(parser.parse_args())
    command = options.pop("command")

    def progress(event):
        print(json.dumps(event, ensure_ascii=False), file=sys.stderr, flush=True)

    try:
        if command in {"mcp", "mcp-local"}:
            from .mcp import serve
            serve()
            return 0
        if command == "setup":
            from .workflow_config import configure
            result = configure(**options)
        elif command in {"doctor", "local-doctor"}:
            from .workflow_config import check_setup
            result = check_setup()
        elif command == "migrate-configuration":
            from .workflow_config import migrate_legacy_configuration
            result = migrate_legacy_configuration()
        elif command == "connect":
            from .hosts import connect
            result = connect(**options)
        else:
            from . import local_pipeline
            if command == "local-prepare":
                path = Path(options.pop("plan"))
                if not path.is_file() or path.stat().st_size > 1024 * 1024:
                    raise ValueError("本地分段计划文件不存在或超过 1 MiB。")
                result = local_pipeline.prepare(json.loads(path.read_text(encoding="utf-8-sig")),
                                                **options, progress=progress)
            elif command == "local-status":
                result = local_pipeline.status(**options)
            elif command == "local-resume-preparation":
                result = local_pipeline.resume_prepare(**options, progress=progress)
            elif command == "local-import-result":
                result = local_pipeline.import_result(**options)
            elif command == "local-join":
                result = local_pipeline.join(**options, progress=progress)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result.get("status") in {"failed", "cancelled", "needs_review", "waiting_for_results"} else 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        print(f"Video Localizer: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
