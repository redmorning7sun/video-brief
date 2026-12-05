# video-brief

面向 Agent 的视频观看与音画核对技能：将视频的语音转写、硬字幕 OCR 与关键帧/原帧提取为可核对的本地素材，帮 Agent 直接“看懂”视频并服务于当前任务（回答问题、复现操作、学习设计、核实细节等）；在明确要求分析视频时，也支持按模板输出《速览》《知识摘要》或《总结》Markdown 文档。

将仓库克隆到 Agent 的技能目录，按 [SKILL.md](SKILL.md) 配置即可使用。当前脚本面向 Windows，依赖 Python 3.15、FFmpeg、Git 和本地转写工具。默认输出路径为 `D:\video-test\videos`，可用 `run.ps1` 的 `-Out` 指定。

抽帧使用独立的 [video-understanding](https://github.com/ztough926/video-understanding) 项目，缺少本地副本时由脚本自动拉取。
