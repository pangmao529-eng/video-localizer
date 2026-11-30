# Video Localizer · 本地分段混合处理

当前版本：**0.3.0rc1**。本版安装后默认启用本地分段流程，配置窗口、CLI 与 MCP 均不再提供混元、Seedance、Ark 或私有服务器处理入口。

## 2026-11-30 确认的流程

使用者手动选择整条视频或各时间段的类型：简单字幕片段交给 **AI MediaKit**；复杂游戏 UI、角色名、技能说明等交给 **Vozo Visual Translate V2**。云端返回完整改字片段后，本地按原顺序拼接并保留原声。

本地只执行切分、文件校验、视频规格统一、拼接和音轨保留。**不进行 OCR、翻译、擦字、字体绘制或字幕合成**，不把旧 rc21 字幕渲染分支用于新流程。

## 当前可用与待确认项

- 已实现：每批 1–20 条视频，整片或分段手动选择；按原帧边界裁切；哈希校验与切段续跑；导入完整改字片段；按原时间线本地拼接；输出处理清单和待审核 MP4。
- 已实现：不同分辨率、帧率、编码的结果在时长、画幅比例一致时统一规格；缺段、变时长、文件变化或覆盖已有输出时停止。
- 已实现：Vozo 公开 Visual Translate API 的独立客户端与模拟协议测试；**不代表已经确认该接口使用 V2**。
- 待确认：MediaKit 目前用户实测的是字幕擦除。已找到云端擦除＋云端加字幕的两步 API 路线；自动编排尚未接入，韩文字体、字号与原时长保持仍需实测。没有把擦除结果当作替换成片。
- 待确认：用户在 Vozo 网页测试过 V2，尚未验证 API V2 版本选择和指定译文的传入效果。
- **自动双 API 提交尚未开放，也没有执行付费调用。** 当前可先将网页下载的完整改字结果导入，验证本地拼接；处理清单会一直区分本地能力与云端能力。

模型 API 需要可访问的素材地址。本地执行仍需上传所选片段到服务商或临时存储；素材上传方案会随完整处理接口确定，不依赖旧版服务器切分或绘字。

## 使用者如何选择片段

本工作区提供 `run-local.ps1`，复用电脑上已安装插件的 Python/FFmpeg，但加载本工作区的新源码，不安装或覆盖旧版。PowerShell 中执行 `& '.\run-local.ps1' local-doctor` 可检查状态；下面示例中的 `video-localizer` 可替换为 `& '.\run-local.ps1'`。

在助手里明确说明，例如：“这条视频 0–10 秒简单，10–30 秒复杂”；也可以说“这一整条简单”。插件不会自行判断复杂度。

CLI 的计划文件为 UTF-8 JSON 数组，时间单位为秒，片段应连续覆盖原片；边界会记录为最近的原始帧边界：

```json
[
  {"input_path":"D:/素材/视频一.mp4","segments":[
    {"start_seconds":0,"end_seconds":10,"kind":"simple"},
    {"start_seconds":10,"end_seconds":30,"kind":"complex"}
  ]},
  {"input_path":"D:/素材/视频二.mp4","kind":"simple"}
]
```

`kind` 支持 `simple`、`complex`、`keep`（这段保留原片）。不能同时填写整片 `kind` 和 `segments`。

```powershell
video-localizer local-doctor
video-localizer local-prepare --plan D:\素材\分段计划.json --output D:\素材\结果
video-localizer local-status --batch-dir D:\素材\结果\local-实际批次名
video-localizer local-import-result --batch-dir D:\素材\结果\local-实际批次名 --video-index 1 --segment-index 1 --result-path D:\下载\简单段已改字.mp4
video-localizer local-import-result --batch-dir D:\素材\结果\local-实际批次名 --video-index 1 --segment-index 2 --result-path D:\下载\复杂段已改字.mp4
video-localizer local-join --batch-dir D:\素材\结果\local-实际批次名
```

需要中断后继续裁切时使用 `local-resume-preparation --batch-dir ...`。`waiting_for_results` 和 `needs_review` 都不是完整业务验收完成，CLI 返回 1 并保留结构化状态。

默认 MCP 入口 `mcp` 和兼容名称 `mcp-local` 均只提供当前工作流。安装更新后，已有助手连接需要重新连接以加载新版工具列表；可调用 `check_setup` 核对 `running_version` 与 `runtime_revision`。安装不会把正在运行的旧进程伪装成新版。

当前本地视频边界：MP4、恒定帧率、20 分钟以内、最高 120 fps、偶数尺寸、方形像素、无旋转元数据、至多一个原声音轨。每段云端结果必须保持原时长和画幅比例。规格统一会重编码视频，不改变文本内容；原音轨流复制。

## 配置与更新

运行 `video-localizer setup --gui` 查看本地运行环境、服务映射和连接助手入口。当前可用功能不需要填写模型、API 地址、字体或服务器设置；API 未启用前不收集无用途的密钥。

安装迁移只将旧 `settings.json`、`profiles.json`、`media-upload.json` 移入用户插件目录的 `configuration-archive/local-workflow-v1`，保留 MediaKit 档案、Windows 凭据和历史任务。`doctor` 与 `setup` 查询状态均不执行迁移。需要单独迁移时运行 `video-localizer migrate-configuration`。

历史实现保留在源码供核查，旧工作流不进入发布工具列表；旧说明位于 `legacy/rc21/README.md`。此版本没有接通自动双 API 提交，不能替代完整云端改字流程。
