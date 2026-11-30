$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[Windows.Forms.Application]::EnableVisualStyles()
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)

$form = New-Object Windows.Forms.Form
$form.Text = 'Video Localizer · 本地工作流'
$form.StartPosition = 'CenterScreen'
$form.ClientSize = New-Object Drawing.Size(720,646)
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.Font = New-Object Drawing.Font('Microsoft YaHei UI',9)

function Add-Label($text, $left, $top, $width, $height) {
    $label = New-Object Windows.Forms.Label
    $label.Text = $text
    $label.SetBounds($left,$top,$width,$height)
    [void]$form.Controls.Add($label)
    return $label
}

$heading = Add-Label '本地分段与拼接' 20 16 680 34
$heading.Font = New-Object Drawing.Font('Microsoft YaHei UI',16,[Drawing.FontStyle]::Bold)
$intro = Add-Label '手动选择简单／复杂片段 → 导入云端处理成片 → 按原时间线拼接' 20 60 680 28
$localStatus = Add-Label '' 20 96 680 44
$versionLabel = Add-Label '' 20 143 680 24

$routes = New-Object Windows.Forms.ListView
$routes.View = 'Details'
$routes.FullRowSelect = $true
$routes.MultiSelect = $false
$routes.HeaderStyle = 'Nonclickable'
$routes.SetBounds(20,176,680,118)
[void]$routes.Columns.Add('使用者选择',110)
[void]$routes.Columns.Add('对应服务',220)
[void]$routes.Columns.Add('当前状态',340)
[void]$form.Controls.Add($routes)

$notice = Add-Label '本版本不提交云端 API 任务，不需要填写 API 密钥。字幕替换应由云端服务完成；本地仅裁切、检查、拼接并保留原声。' 20 307 680 49
$notice.ForeColor = [Drawing.Color]::FromArgb(90,70,15)
$archiveNotice = Add-Label '' 20 359 680 34
$hostLabel = Add-Label '连接到使用的助手' 20 405 170 24
$hostChoice = New-Object Windows.Forms.ComboBox
$hostChoice.DropDownStyle = 'DropDownList'
$hostChoice.SetBounds(190,402,305,28)
@('Codex','Claude Code','Cursor','GitHub Copilot','通用 MCP 配置') | ForEach-Object { [void]$hostChoice.Items.Add($_) }
$hostChoice.SelectedIndex = 0
[void]$form.Controls.Add($hostChoice)
$connect = New-Object Windows.Forms.Button
$connect.Text = '连接助手'
$connect.SetBounds(511,400,189,32)
[void]$form.Controls.Add($connect)
$message = Add-Label '此窗口只显示当前可用功能；连接助手不会开始处理视频。' 20 443 680 38
$details = New-Object Windows.Forms.TextBox
$details.Multiline = $true
$details.ReadOnly = $true
$details.ScrollBars = 'Vertical'
$details.SetBounds(20,484,680,96)
[void]$form.Controls.Add($details)

function Set-WorkflowStatus($state) {
    if ($state.local_processing_ready) {
        $localStatus.Text = '本地环境可用：FFmpeg 和 FFprobe 已找到。可执行分段、导入结果和拼接。'
        $localStatus.ForeColor = [Drawing.Color]::DarkGreen
    } else {
        $localStatus.Text = '本地环境未就绪：' + [string]$state.local_error
        $localStatus.ForeColor = [Drawing.Color]::Firebrick
    }
    $versionLabel.Text = '插件版本：' + [string]$state.version
    $routes.Items.Clear()
    foreach ($row in @(
        @('简单片段','AI MediaKit','云端两步替换尚未接入／实测'),
        @('复杂片段','Vozo Visual Translate V2','V2 API 调用版本待确认'),
        @('保留原片','本地原片','无需调用云端服务')
    )) {
        $item = New-Object Windows.Forms.ListViewItem([string]$row[0])
        [void]$item.SubItems.Add([string]$row[1])
        [void]$item.SubItems.Add([string]$row[2])
        [void]$routes.Items.Add($item)
    }
    if (@($state.retired_configuration_files).Count -gt 0) {
        $archiveNotice.Text = '发现旧版配置；当前工作流不使用这些设置。安装更新时会归档，已有服务凭据保留。'
    } else {
        $archiveNotice.Text = '当前工作流无需服务器地址、模型编号或额外配置。'
    }
}

function Invoke-WorkflowAction($request) {
    [Console]::WriteLine(($request | ConvertTo-Json -Compress))
    [Console]::Out.Flush()
    $line = [Console]::ReadLine()
    if ($null -eq $line) { throw 'Connection closed' }
    return (ConvertFrom-Json -InputObject $line)
}

$refresh = New-Object Windows.Forms.Button
$refresh.Text = '刷新环境状态'
$refresh.SetBounds(20,598,145,32)
$refresh.Add_Click({
    $refresh.Enabled = $false
    try {
        $reply = Invoke-WorkflowAction @{action='status'}
        if ($reply.ok) { Set-WorkflowStatus $reply.state }
        $message.Text = [string]$reply.message
        $message.ForeColor = if ($reply.ok) { [Drawing.Color]::DarkGreen } else { [Drawing.Color]::Firebrick }
    } catch {
        $message.Text = '状态连接已断开，请重新打开本地工作流窗口。'
        $message.ForeColor = [Drawing.Color]::Firebrick
    } finally {
        $refresh.Enabled = $true
    }
})
[void]$form.Controls.Add($refresh)
$connect.Add_Click({
    $connect.Enabled = $false
    try {
        $hosts = @('codex','claude','cursor','copilot','generic')
        $reply = Invoke-WorkflowAction @{action='connect'; host=$hosts[$hostChoice.SelectedIndex]}
        $message.Text = [string]$reply.message
        $message.ForeColor = if ($reply.ok) { [Drawing.Color]::DarkGreen } else { [Drawing.Color]::Firebrick }
        if ($reply.ok) { $details.Text = ($reply.result | ConvertTo-Json -Depth 8) }
    } catch {
        $message.Text = '连接操作未完成，请重新打开窗口或使用命令行 connect。'
        $message.ForeColor = [Drawing.Color]::Firebrick
    } finally {
        $connect.Enabled = $true
    }
})
$close = New-Object Windows.Forms.Button
$close.Text = '关闭'
$close.SetBounds(604,598,96,32)
$close.Add_Click({ $form.Close() })
[void]$form.Controls.Add($close)
$form.CancelButton = $close
try {
    $initial = ConvertFrom-Json -InputObject $env:VL_WORKFLOW_SUMMARY
    Set-WorkflowStatus $initial
    [void]$form.ShowDialog()
} finally {
    $form.Dispose()
}
