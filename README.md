# 看视频助手 (Video Assistant)

**让 AI Agent 真正“看懂、听清、核对”任何视频与音频的开源技能（Skill）。**

只看标题、简介或裸语音转写，AI 很容易在“看视频”时脑补：数学符号 $x$ 会被听成 `s`、界面操作和代码细节往往没有口播、竖屏短视频字幕容易被漏裁、只用 URL 主路径会覆盖同一视频的不同分集或片段。

**看视频助手（`video-assistant`）** 为 Agent 提供了一套完整的音画取证与核对管线——**不只是给一个视频链接，只要是你能听、能看的在线视频、本地视频、竖屏短视频、手机旋转录像、无声录屏/GIF 还是纯音频播客，都能自动分流拆解并对齐时间轴。**

---

## 核心能力与升级亮点

- **全媒体智能分流，不挑格式与来源**：
  - 支持在线链接（通过 `yt-dlp`）、本地视频/GIF（`.mp4/.mkv/.webm/.avi/.flv/.mov/.gif`）、`file://` 路径、以及纯音频（`.mp3/.wav/.m4a/.flac/.ogg/.aac`，自动识别并忽略音频自带的专辑封面图片）。
  - 自动按轨道路由：**纯音频**只走字幕/ASR 并跳过画面步骤；**无声视频/GIF**自动跳过 ASR 并照常完成画面抽帧与文字识别（`< 5` 秒短循环片段也正常出图）。
- **多源原生字幕 + 时间轴精确对齐**：
  - 自动发现本地同目录外挂字幕（`.srt` / `.ass` / `.vtt`）、视频容器内嵌文本字幕轨，以及平台人工/自动字幕。
  - 所有来源统一解析清洗，裁剪局部片段（`--start` / `--end`）时**精准减去一次偏移**，保证字幕、语音转写与准备好的 `video.mp4` 时间轴严格对齐；并在 `manifest.json` 保留精确的 `source_offset_seconds`。
- **多语言自动语音识别与术语重转**：
  - 默认 `--lang auto` 自动识别视频语种（中/英/日/韩及多语种），记录检测语言与置信度；非中日韩语种自动按空格拼词，中文自动繁转简。
  - 自动合并相邻 `?低置信` / `?疑似循环` 片段重转（保留 `revisions.json`），支持 `recheck` 按窗口极速局部重转（不解码整段长视频）。
- **横竖屏自适应硬字幕 OCR 对照**：
  - 自动读取视频旋转元数据（手机 90°/270° 竖拍不再裁歪），支持 `--subtitle-region auto|top|middle|bottom|full`。
  - `auto` 模式先在底部、中下部、顶部 3 处自适应探测字幕区域，再与语音转写逐段交叉比对，标出 `?与字幕不符` 与差异字词。
- **分级关键帧取证与内置兜底**：
  - 自动生成 9 帧速览图（`quick.jpg`）、硬字幕采样图（`subs_sample.jpg`）、分段关键帧总览（`overview_*.jpg`）与单帧原图（`frames_dir`）。
  - 支持集成独立的关键帧提取工具 [video-understanding](https://github.com/ztough926/video-understanding)；若无网络或外部环境不可用，自动降级为内置 FFmpeg 均匀抽帧并标注 `keyframes_mode: "ffmpeg_fallback"`，永不卡死。
- **并发安全、防碰撞与隐私洁净**：
  - 输出目录基于**完整来源（保留 `?v=`、`?p=` 等参数）+ 分集编号 + 起止时间**计算 8 位哈希后缀，绝不相互覆盖；同目录写入加锁，`status.json` / `manifest.json` 全程原子替换。
  - 日志、状态与清单自动遮蔽 URL 凭据与敏感参数；个人兴趣配置（`references/interests.md`）与 `.env` 已写入 `.gitignore`，绝不泄露个人路径或信息。

---

## 两种使用模式

- **默认观看模式（日常主力）**：你让 Agent 看视频、找案例、学习做法、复现操作或确认某一幕时，Agent 按 `SKILL.md` 完成音画核对后**直接输出结论或推进工作**，不生成多余报告。
- **分析模式（按需触发）**：仅当你明确说“分析视频”或指定产出文档时，才按 [references/report-templates.md](references/report-templates.md) 在输出目录生成《速览.md》《知识摘要.md》或《总结.md》。

---

## 目录结构

```text
video-assistant/
├── SKILL.md                          # Agent 观看与音画核对核心工作流
├── README.md                         # 项目说明、安装部署与参数指南
├── LICENSE                           # MIT 开源协议
├── references/
│   ├── report-templates.md           # 分析模式专用 Markdown 报告模板
│   └── interests.example.md          # 个人兴趣背景模板（复制为 interests.md 使用，默认忽略入库）
├── scripts/
│   ├── run.ps1                       # Windows 后台启动器（自动定位 Python 3.11+、限核低优先运行）
│   ├── prepare.py                    # 主流水线（探测、下载、裁剪、音画分流、抽帧、recheck/strips/subs-ocr）
│   ├── subtitles.py                  # 全源字幕收集与时间轴转换模块（外挂/内嵌/平台 + SRT/ASS/VTT）
│   ├── asr.py                        # faster-whisper 本地 CPU 多语言与按窗切片转写
│   ├── ocr_subs.py                   # RapidOCR 自适应横竖屏/旋转硬字幕探测与进程回收
│   ├── sync-skill.ps1                # 一键同步技能到 ~/.agents/skills 与 ~/.codex/skills
│   └── verify.py                     # 离线全量语法检查与单元测试运行器
└── tests/
    └── test_pipeline.py              # 覆盖全媒体分流、字幕、OCR几何、防碰撞与隐私脱敏的单元测试
```

---

## 安装与环境依赖

### 1. 克隆并同步技能（Windows PowerShell）

```powershell
git clone https://github.com/redmorning7sun/video-assistant.git
cd video-assistant
powershell -ExecutionPolicy Bypass -File .\scripts\sync-skill.ps1
```

`sync-skill.ps1` 会把技能文件同步到 `~\.agents\skills\video-assistant` 并自动为 `~\.codex\skills\video-assistant` 建立目录联接（同时保留或一次性迁移本地的私人 `interests.md`，不会覆写）。

### 2. 基础运行环境

- **必需**：**Python 3.11+**（支持 3.11–3.15）、**FFmpeg / FFprobe**、**Git**；处理在线链接需要 **yt-dlp**。
- **可选（本地语音转写）**：包含 `faster-whisper` 的虚拟环境（默认按序查找 `VIDEO_ASSISTANT_ASR_PYTHON` → `~/.cache/video-assistant/whisperx-venv` → 旧版 `~/.cache/watch/whisperx-venv`）。若缺失但视频自带原生字幕/硬字幕，仍可处理非音频主需求或提示配置。
- **可选（本地硬字幕 OCR）**：包含 `rapidocr_onnxruntime` 的独立虚拟环境（默认按序查找 `VIDEO_ASSISTANT_OCR_PYTHON` → `~/.cache/video-assistant/ocr-venv` → 旧版 `~/.cache/video-brief/ocr-venv`）；缺失时自动跳过硬字幕对照，仅导出静态采样图。

### 3. 向后兼容配置（可选 `.env`）

脚本会按以下顺序自动读取 `.env` 中 `VIDEO_ASSISTANT_*` / `WATCH_*` 开头的安全配置（不覆盖系统已有环境变量）：

1. `$env:VIDEO_ASSISTANT_HOME\.env`
2. `~\.config\video-assistant\.env`
3. `~\.config\watch\.env`（兼容旧版配置与缓存）

常用变量示例：

```dotenv
VIDEO_ASSISTANT_OUT="D:\MyVideos\video-assistant"
VIDEO_ASSISTANT_WHISPER_MODEL="small"
VIDEO_ASSISTANT_PROXY="http://127.0.0.1:7897"
```

---

## 常用命令示例

### 后台启动媒体准备

```powershell
# 在线视频（自动识别语言与字幕位置）
powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\.agents\skills\video-assistant\scripts\run.ps1" `
  -Source "https://www.bilibili.com/video/BV1xx?p=2" -Start 3:00 -End 8:00

# 需要登录的外链或指定代理
powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\.agents\skills\video-assistant\scripts\run.ps1" `
  -Source "<需要登录的视频链接>" -CookiesFromBrowser edge -Proxy "http://127.0.0.1:7897"

# 本地任意视频 / 竖屏短视频 / 静音录屏 / 纯音频播客
powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\.agents\skills\video-assistant\scripts\run.ps1" `
  -Source "D:\Media\竖屏演示.mp4" -SubtitleRegion auto
```

### 事后精准复核

```powershell
# 使用领域术语表局部重转可疑段落（只解码目标时间窗）
python scripts\prepare.py recheck "<out_dir>" --terms "WhisperModel,RapidOCR" --segs 3,7

# 按视频内时间点补截清晰字幕条
python scripts\prepare.py strips "<out_dir>" --times "0:41,2:10,3:55"
```

### 运行离线自检与单元测试

```powershell
python scripts\verify.py
```
