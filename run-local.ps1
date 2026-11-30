param([Parameter(ValueFromRemainingArguments = $true)][string[]]$LocalizerArguments)

$ErrorActionPreference = 'Stop'
$taskInstallRoot = Join-Path $env:LOCALAPPDATA 'YoungTiger\VideoLocalizer'
$taskActiveFile = Join-Path $taskInstallRoot 'active.txt'
if (-not (Test-Path -LiteralPath $taskActiveFile)) {
    throw '未找到已安装的 Video Localizer 运行环境。当前开发启动器复用现有 Python 和 FFmpeg。'
}
$taskRevision = (Get-Content -LiteralPath $taskActiveFile -Raw).Trim()
if ($taskRevision -notmatch '^[0-9a-f]{32}$') { throw '运行环境版本记录无效。' }
$taskRuntimeRoot = Join-Path $taskInstallRoot ('versions\' + $taskRevision)
$taskPython = Join-Path $taskRuntimeRoot 'runtime\python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) { throw '未找到插件 Python 运行环境。' }
$env:VIDEO_LOCALIZER_FFMPEG = Join-Path $taskRuntimeRoot 'bin\ffmpeg.exe'
$env:VIDEO_LOCALIZER_FFPROBE = Join-Path $taskRuntimeRoot 'bin\ffprobe.exe'
if (-not $LocalizerArguments -or $LocalizerArguments.Count -eq 0) {
    $LocalizerArguments = @('local-doctor')
}
# Only current workflow commands are exposed by this source launcher.
if ($LocalizerArguments[0] -notin @('doctor', 'setup', 'local-doctor', 'local-prepare', 'local-status',
        'local-resume-preparation', 'local-import-result', 'local-join', 'mcp', 'mcp-local', '--version', '--help')) {
    throw '此源码启动器只提供当前本地工作流命令。'
}
& $taskPython -X utf8 -B -c 'import sys; sys.path.insert(0, sys.argv.pop(1)); from video_localizer.__main__ import main; sys.exit(main())' (Join-Path $PSScriptRoot 'src') @LocalizerArguments
exit $LASTEXITCODE
