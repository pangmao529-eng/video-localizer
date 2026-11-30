"""Honest local-workflow configuration; no unused cloud credential inputs.

Status inspection never reads credentials or migrates files. The explicit
installation migration archives only three fixed retired JSON filenames.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess

from . import __version__
from .config import app_dir, SettingsError

LEGACY_FILES = ("settings.json", "profiles.json", "media-upload.json")
ARCHIVE_PARTS = ("configuration-archive", "local-workflow-v1")
HOSTS = {"codex", "claude", "cursor", "copilot", "generic"}


def check_setup():
    """Return nonsecret capabilities without writes or cloud requests."""
    from .local_pipeline import check_setup as local_setup
    state = local_setup()
    root = app_dir()
    return {**state, "version": __version__, "configuration_required": False,
            "credential_input_supported": False, "credentials_read": False,
            "configuration_changed": False,
            "supported_actions": ["manual_selection", "local_cut", "import_cloud_result", "local_join"],
            "routing": {"simple": "AI MediaKit", "complex": "Vozo Visual Translate V2", "keep": "保留原片"},
            "retired_configuration_files": [name for name in LEGACY_FILES if (root / name).exists()],
            "message": "当前支持手动分段、导入云端成片和本地拼接；自动云端处理尚未启用，无需填写 API 密钥。"}


def summary():
    return check_setup()


def _dialog_action(request):
    if not isinstance(request, dict):
        raise SettingsError("配置窗口请求无效。")
    if request == {"action": "status"}:
        return {"ok": True, "state": check_setup(), "message": "本地环境状态已刷新。"}
    if set(request) == {"action", "host"} and request["action"] == "connect":
        host = request["host"]
        if not isinstance(host, str) or host not in HOSTS:
            raise SettingsError("请选择支持的助手。")
        from .hosts import connect
        result = connect(host)
        message = ("请将以下 MCP 配置加入助手设置。" if host == "generic"
                   else "助手入口已连接。请在助手中新建或重新加载插件连接。")
        return {"ok": True, "result": result, "message": message}
    raise SettingsError("当前配置窗口仅支持查看状态和连接助手。")


def _dialog():
    if os.name != "nt":
        raise SettingsError("配置窗口仅支持 Windows；可运行 setup 查看本地状态。")
    script = (Path(__file__).parent / "configuration-dialog.ps1").read_text(encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("VL_DIALOG_")}
    env["VL_WORKFLOW_SUMMARY"] = json.dumps(check_setup(), ensure_ascii=True)
    shell = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    with subprocess.Popen([str(shell), "-STA", "-NoProfile", "-Command", script],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, encoding="utf-8", env=env,
                          creationflags=subprocess.CREATE_NO_WINDOW) as window:
        for line in window.stdout:
            try:
                if len(line) > 4096:
                    raise SettingsError("配置窗口请求过长。")
                reply = _dialog_action(json.loads(line))
            except (OSError, ValueError, TypeError, RuntimeError) as error:
                reply = {"ok": False, "message": str(error)}
            try:
                window.stdin.write(json.dumps(reply, ensure_ascii=True) + "\n")
                window.stdin.flush()
            except (BrokenPipeError, OSError):
                break
        status = window.wait()
    if status:
        raise SettingsError("本地工作流窗口未能正常启动，请运行 setup 查看状态。")
    return {**check_setup(), "dialog_closed": True}


def configure(gui=False):
    if type(gui) is not bool:
        raise SettingsError("gui 参数必须为布尔值。")
    return _dialog() if gui else check_setup()


def _safe_path(path, root):
    path = Path(path).absolute()
    if not path.is_relative_to(root) or path.resolve() != path or path.is_symlink():
        raise SettingsError("配置迁移路径不安全，未移动文件。")
    return path


def _regular(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or path.is_symlink() or info.st_nlink != 1:
        raise SettingsError("旧配置必须是独立普通文件，未移动文件。")
    if info.st_size > 1024**2:
        raise SettingsError("旧配置超过 1 MiB，未移动文件。")


def _sha(path):
    _regular(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


@contextmanager
def _migration_lock(root):
    path = _safe_path(root / ".configuration-migration.lock", root)
    if path.exists():
        _regular(path)
    with path.open("a+b") as stream:
        stream.seek(0, 2)
        if not stream.tell():
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SettingsError("另一配置迁移正在运行，请稍后重试。") from None
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def migrate_legacy_configuration():
    """Explicit install migration; fixed allowlist, no credential-vault access.

    Exact bytes are moved into a content-addressed archive. Later revisions do
    not overwrite previous copies. Only allowlisted sources may be removed,
    and only after an identical existing archived copy has been verified.
    """
    root = Path(app_dir()).absolute()
    if root.resolve() != root or root.is_symlink():
        raise SettingsError("插件配置目录不能是链接，未移动文件。")
    result = {"status": "unchanged", "archived_files": [], "credentials_changed": False,
              "preserved_configuration_files": ["mediakit.json"], "archive_dir": None}
    if not root.exists():
        return result
    if not root.is_dir():
        raise SettingsError("插件配置目录无效。")
    with _migration_lock(root):
        sources = []
        for name in LEGACY_FILES:
            source = _safe_path(root / name, root)
            if source.exists():
                sources.append((source, _sha(source)))
        archive = root
        for part in ARCHIVE_PARTS:
            archive = _safe_path(archive / part, root)
            if archive.exists() and not archive.is_dir():
                raise SettingsError("配置归档位置不是目录，未移动文件。")
        if not sources:
            result["archive_dir"] = str(archive) if archive.is_dir() else None
            return result
        destinations = []
        for source, digest in sources:
            target = _safe_path(archive / f"{source.stem}-{digest}.json", root)
            if target.exists() and _sha(target) != digest:
                raise SettingsError("已有配置归档内容不一致，未移动文件。")
            destinations.append((source, digest, target))
        archive.mkdir(parents=True, exist_ok=True)
        for source, digest, target in destinations:
            _safe_path(source, root)
            _safe_path(target, root)
            if _sha(source) != digest:
                raise SettingsError("迁移期间旧配置发生变化，未继续移动文件。")
            if target.exists():
                if _sha(target) != digest:
                    raise SettingsError("迁移期间配置归档发生变化。")
                source.unlink()
            else:
                source.rename(target)
            result["archived_files"].append({"name": source.name, "archive_path": str(target), "sha256": digest})
        result.update(status="migrated", archive_dir=str(archive))
        return result
