# video-brief

将视频整理成三份中文 Markdown 文档：《速览》《知识摘要》和《总结》。

将仓库克隆到 Codex 的技能目录，按 SKILL.md 配置。当前脚本面向 Windows，依赖 Python 3.15、FFmpeg、Git 和本地转写工具。默认输出路径为 D:\video-test\videos，可用 run.ps1 的 -Out 指定。按需填写 references/interests.md。

抽帧使用独立的 [video-understanding](https://github.com/ztough926/video-understanding) 项目，缺少本地副本时由脚本拉取。
