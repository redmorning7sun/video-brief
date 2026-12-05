# video-brief

**让 AI Agent 真正“看懂”视频的音画核对技能（Skill）。**

只靠标题、简介或语音转写，Agent 很容易在看视频时“脑补”：数学公式会被听错（如 $x$ 听成 `s`）、UI 操作和状态切换往往没有口播、硬字幕与语音也经常有出入。`video-brief` 为 Agent 提供了一套可核对的“眼睛和耳朵”——把任意视频链接或本地视频拆解为**时间轴对齐的转写、硬字幕 OCR 对照、关键帧总览与单帧原图**，直接服务于当前任务（回答细节问题、复现操作、学习设计/动效、核对代码与推导等）。

---

## 核心能力

- **后台异步准备 + 片段截取**：通过 `scripts/run.ps1` 在后台低优先级运行，按阶段更新 `status.json`；支持 `-Start` / `-End` 只处理目标时间段，避免无关片段浪费时间。
- **语音转写与自动重转**：使用本地 WhisperX（`faster-whisper`）转写，自动识别低置信/循环片段并结合上下文重转（保留 `revisions.json`），支持繁体自动转简体，并可用 `recheck` 传入术语表定向纠偏。
- **硬字幕 OCR 自动对照**：通过独立的 RapidOCR 环境检测画面硬字幕并与转写逐段比对，标出 `?与字幕不符` 及具体差异字；支持 `strips` 按时间点批量截取底部字幕条。
- **分层视觉取证**：生成全片 9 帧速览图（`quick.jpg`）、分段关键帧总览（`overview_*.jpg`）以及单帧原图（`frames_dir`），确保公式、代码、上下标和 UI 细节一律基于原图核实。

---

## 两种使用模式

- **默认观看模式（日常主力）**：让 Agent 看视频、找案例、复现步骤、核实某一幕或回答具体问题时，Agent 完成音画核对后**直接输出结论或应用到任务中**，不会自动生成多余的 Markdown 报告。
- **分析模式（按需触发）**：仅当你明确要求“分析视频”或指定交付文档时，才按 [references/report-templates.md](references/report-templates.md) 生成《速览.md》《知识摘要.md》或《总结.md》。

---

## 目录结构

```text
video-brief/
├── SKILL.md                      # Agent 观看与音画核对主流程
├── references/
│   └── report-templates.md       # 分析模式专用的 Markdown 报告模板
└── scripts/
    ├── run.ps1                   # 后台启动入口（限制核心数与进程优先级）
    ├── prepare.py                # 主流水线：下载、转写、OCR 对照、抽帧、manifest
    ├── asr.py                    # WhisperX / faster-whisper 转写封装
    └── ocr_subs.py               # RapidOCR 硬字幕识别与比对
```

---

## 安装与环境依赖

1. **克隆到共享技能目录**（Antigravity / Codex 等均可直接识别）：
   ```powershell
   git clone https://github.com/redmorning7sun/video-brief.git "$env:USERPROFILE\.agents\skills\video-brief"
   ```
   若 Codex 需要从 `~/.codex/skills` 读取，可建一个目录链接保持同步：
   ```powershell
   cmd /c mklink /J "$env:USERPROFILE\.codex\skills\video-brief" "$env:USERPROFILE\.agents\skills\video-brief"
   ```

2. **运行环境（当前面向 Windows）**：
   - **Python 3.15**、**FFmpeg**、**Git**
   - **语音转写环境**：`~/.cache/watch/whisperx-venv`（内含 `faster-whisper`）
   - **硬字幕 OCR 环境（可选）**：`~/.cache/video-brief/ocr-venv`（Python 3.12 + `rapidocr_onnxruntime`，缺少时自动跳过硬字幕自动对照）
   - **关键帧提取**：依赖独立的 [video-understanding](https://github.com/ztough926/video-understanding) 项目；本机无副本时由 `prepare.py` 自动拉取。

3. **手动调用示例**：
   ```powershell
   powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\.agents\skills\video-brief\scripts\run.ps1" -Source "<视频链接或本地路径>" [-Start 3:00 -End 8:00]
   ```
   默认输出目录为 `D:\video-test\videos`（可用 `-Out` 参数指定）。
