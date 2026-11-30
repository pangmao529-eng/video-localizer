# 本地混合分段接口核查

更新日期：2026-11-30。用户选定本地插件、手动分类及分段，模型负责完整画面改字，本地只负责裁切与拼接。

## AI MediaKit

用户只验证过字幕擦除，尚未验证完整字幕替换。

已核对的 `POST /api/v1/tools/erase-video-subtitle-pro` 是擦除接口，可按时间段和区域擦除，不能据此宣称会写入指定韩文。

文档：https://docs.volcengine.com/docs/intelligent-processing/erase-video-subtitle-pro?lang=zh

另外已找到 MediaKit 自身的 `POST /api/v1/tools/add-subtitle-to-video`，可用擦除结果的视频 URL 加上 `subtitles`（`subtitle_text`、`start_time`、`end_time`）在云端写入字幕，再下载 MP4。需要已有译文和时间轴，或先调用云端 OCR。字体对韩文的支持、原字号和时长保持尚未实测。

文档：https://docs.volcengine.com/docs/intelligent-processing/add-subtitle-to-video-guide?lang=zh

未找到单个“擦除＋替换”端点。云端两步编排尚未接入，韩文完整输出尚待实测。新流程不调用旧版 `mediakit_batch` 的 `render_subtitles`，不执行本地字幕绘制。

## Vozo Visual Translate V2

用户已在网页测试 V2，未通过 API 实测。

公开创建接口为 `POST https://api.vozo.ai/v1/media/frame_translate`；状态接口为 `GET /v1/media/frame_translate/{task_id}`。创建需视频 URL、源语言和目标语言，可带提示词和术语表；完成结果提供视频 URL。公开契约未列出 V2 版本选择参数。

- 创建：https://www.vozo.ai/docs/api_reference/endpoints/visual_translate/create
- V2 产品介绍：https://www.vozo.ai/blogs/introducing-vozo-visual-translate-v2

`vozo_client.py` 实现公开 API 契约并通过模拟响应测试，不自动声称使用 V2，不将任务成功等同于译文准确或成片验收通过。当前不在本地混合批次里发起付费调用。

## 接通自动处理前仍需证据

1. 完成 MediaKit 云端两步编排接入，并用韩文样片验证加字幕、字号和时长。
2. Vozo API 实际使用 V2 的方式和账户权限，以及固定译文如何准确传入。
3. 两家可读取的片段上传方式、输出时长和画幅保持情况。

本地导入网页成片只是开发验证路径，不表示双 API 自动化已经完成。0.3.0rc1 将旧服务器和模型 JSON 归档，保留 Windows 凭据；当前配置不再读取这些旧设置。

官方 CLI v1.0.5 同样没有 V2 选择参数；其本地上传使用登录会话接口，不能等同于 Bearer API Key 接口。固定源码：https://github.com/vozoai/cli/blob/7b556672ca6fc76cf8f8fe44b57e2641b22346ee/dist/cli.js#L9389
