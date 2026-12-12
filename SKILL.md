---
name: video-assistant
description: 看视频助手：默认用于 Agent 观看和理解任意视频或音频（在线链接、本地视频、竖屏短视频、静音录像、播客音频）、找案例、学习设计、复现操作和核实细节。明确要求分析视频时，才按模板交付报告文档。
---

# 看视频助手（video-assistant）：帮 Agent 真正看懂任何视频与音频

**核心定位**：这是给 Agent 用的“眼睛和耳朵”——把**在线链接或任意本地媒体**（横屏/竖屏视频、手机旋转录像、无声录屏、GIF 动图、纯音频播客、多语言/加密外链等）的声音、原生字幕、画面硬字幕 OCR 和关键帧原图转成可核对的证据，直接服务于当前任务（回答问题、复现操作、学习设计/审美、核对代码或公式细节等），而不是默认写给人类看的分析报告。

**模式区分**：
- **默认观看模式**：用户让你看视频、听音频、找案例、学习、复现、回答具体问题或仅提供链接/文件时，完成第 1–4 步音画核对后，直接把看到、听到的结论应用到任务或回答中。**不要自动生成、提及或链接任何 Markdown 报告**，进度消息也不要预告报告。
- **分析模式（按需触发）**：仅当用户明确要求“分析视频”或指定交付文档时，在完成第 1–4 步后，读取 [references/report-templates.md](references/report-templates.md) 生成对应文档。若本地存在个人未入库的 `references/interests.md`，可一并参考其中的背景偏好评估实用价值。

本技能目录下文记作 `<SKILL>`，即本文件所在目录。

---

## 第 1 步：在后台准备素材

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "<SKILL>\scripts\run.ps1" -Source "<视频链接或本地路径>" [-Start 3:00 -End 8:00] [-Lang auto] [-SubtitleRegion auto] [-CookiesFromBrowser edge] [-Proxy http://127.0.0.1:7897] [-PlaylistItem 2]
```

- **全媒体自动兼容，按实际轨道分流**：
  - **支持所有常见输入**：HTTP(S) 链接、本地路径（含空格/中文/单引号）、`file://` URI、`.mp4/.mkv/.webm/.avi/.flv/.mov/.gif`、纯音频 `.mp3/.wav/.m4a/.flac/.ogg/.aac`（即使音频内嵌专辑封面图也会识别为纯音频）。
  - **按轨道自动分流**：无声视频 / GIF 自动跳过 ASR（`transcribe: skipped (no_audio)`），短于 5 秒的片段/动图仍会抽帧出图；纯音频自动跳过画面 OCR 与抽帧（`frames: skipped (audio_only)`）。
  - **语言与字幕位置默认自适应**：`-Lang` 默认 `auto`（自动识别中/英/日/韩及多语种，`zh` 自动繁转简）；`-SubtitleRegion` 默认 `auto`（自动在底部、中下部、顶部探测硬字幕位置，兼容 9:16 竖屏及手机 90°/270° 旋转视频；必要时可显式指定 `bottom|middle|top|full`）。
  - **受限外链与分集**：需要登录的外链用 `-CookiesFromBrowser edge|chrome|firefox`；分集链接（如 `?p=2`）或列表可用 `-PlaylistItem N`；网络受阻可用 `-Proxy`。
- **按任务范围准备**：用户给了具体时间段或只问局部问题时，优先用 `-Start` 和 `-End` 只处理目标片段；未指定时默认处理全片。不同视频、不同分集（`?p=2` / `-PlaylistItem`）和不同时间段会自动生成独立哈希目录，互不覆盖。
- **异步与状态检查**：`run.ps1` 会立刻返回本次的 `run_id` 和 `status.json` 路径（输出默认位于 `~/Videos/video-assistant`，可通过 `VIDEO_ASSISTANT_OUT` 自定义）。同一目录同时只允许一个任务写入。
- 每隔 20–60 秒读一次 `status.json`：`step` 依次经过 `meta → download → subtitles → transcribe → review → subtitles_ocr → frames → finished`（纯音频或静音视频会按轨道跳过无关阶段）。等到 `"done": true` 且核对 `run_id` 一致时：
  - `ok` 为 true：读取 `status.json` 指向的 `manifest.json` 再用作证据。
  - `ok` 为 false：根据 `error_type`（`auth_required` / `network_error` / `unsupported_url` / `prepare_error`）和日志（`prepare.log`、`prepare.err.log`）自助排查或补传参数。若页面仅能在浏览器播放、需要付费，或卡住超过 5 分钟，再向用户说明。
- **不要裸跑 `python prepare.py`**：聊天窗口默认 `python` 可能版本不匹配；始终优先用 `run.ps1`（自动寻找 Python 3.11+ 并正确转义路径）。

---

## 第 2 步：先读原文与原生字幕，快速定位内容

1. 先读 `meta.json`（标题、作者、日期、简介、标签、章节），再优先检查 **`native_subtitles`（`subtitles.txt` / `subtitles.json`）** 和 **`transcript.txt`**：
   - `subtitles.txt` 已汇总本地外挂字幕（`.srt/.ass/.vtt`）、容器内嵌字幕轨和平台人工/自动字幕，**时间戳已自动对齐当前裁剪片段**（只需注意若仅存在图形字幕如 PGS/VOBSUB，`manifest.json` 会在 `bitmap_subtitles` 中提示需看画面）。
   - `transcript.txt` 每行格式是 `#编号 [起-止] ?标记 文字`：`?低置信` / `?疑似循环` 表示语音转写可疑；`【重转】` 表示脚本已结合上下文重转并记录在 `revisions.json`。若检测为中文且转写含繁体，脚本已尝试自动转成简体。
2. 顺手判断媒体形态：**资讯/热点**、**教程/讲座**、**课程**、**演示/屏幕操作**、**竖屏口播/播客**，决定后面重点查看哪些证据。

---

## 第 3 步：核对转写、原生字幕与硬字幕 OCR

按可靠性从高到低交叉印证：**作者人工字幕 / 清晰硬字幕原帧 > 平台自动字幕 ≈ 本地 ASR 语音转写**。

1. **检查 `transcript_gaps`**：`manifest.json` 会列出超过 4 秒未被 ASR 覆盖的时间段（相对当前片段时间）。遇到空缺先结合 `subtitles.txt`、对应时段的 `subs_sample.jpg` 或原帧确认是纯音乐/无声操作还是漏转写。对外引用截取片段时，一律**加上 `source_offset_seconds`（或 `source_offset`）换算为原片时间**。
2. **建术语表与查疑**：从标题、简介、章节、字幕、板书和 PPT 中收集专有名词与符号，留意前后写法不一致或数学符号误听（如 $x$ 听成 `s`）。
3. **核对硬字幕**：
   - 当 `hard_subtitles.hard_subs` 为 true 时，脚本已选定合适区域（`hard_subtitles.region`）完成 OCR 对照；`transcript.txt` 中标记 `?与字幕不符` 的段落附带 `｜字幕：…` 和 `｜疑似：A→B`。明显不通顺的一方就是 OCR 或 ASR 误读，拿不准时务必看 `subs_check_*.jpg` 或补截字幕条：
     ```powershell
     py -3 -X utf8 "<SKILL>\scripts\prepare.py" strips "<out_dir>" --times "0:41,2:10,3:55" [--subtitle-region auto]
     ```
   - 当音频没有硬字幕（或无语音）时，先看 `subs_sample.jpg` 确认画面是否有文字；若需要用术语表定向重转局部可疑音轨：
     ```powershell
     py -3 -X utf8 "<SKILL>\scripts\prepare.py" recheck "<out_dir>" --terms "术语1,术语2" [--segs 3,7]
     ```
4. **留痕**：关键修正保留 `原文 → 改后（依据：人工字幕 / OCR 原帧 / 术语重转）`；无证据处如实标注存疑，不脑补。

---

## 第 4 步：沿时间轴核实画面与声音

按任务目标用章节、字幕和场景切换定位关键段落，区分三种事实标签：
- **`[讲]`**：讲者口述或字幕明确说出
- **`[示]`**：仅在画面、板书、代码、UI 或结果里看到
- **`[补]`**：基于背景知识补充或合理推断（不能冒充原片内容）

按视频类型分配视觉排查深度：
- **动态操作、UI 演示与状态变化**：按“操作前 → 过程中 → 操作后”看原帧；遇到快速点击、闪烁弹窗、状态切换、被遮挡板书或字幕漏段，以 **0.5–2 秒** 间隔从 `frames_dir` 选相邻原帧，或用 `ffmpeg` 从 `manifest.json` 的 `video` 字段定点抽帧（例如 `ffmpeg -ss 24.5 -i "<video>" -frames:v 1 frame-24.5.png`）。
- **口播、资讯、播客/音频**：口播视频先看 `quick.jpg`（全片 9 帧速览），重点段落对照原帧确认配图是否真实佐证观点；纯音频无画面文件按音频文本与元数据核对即可。
- **板书、PPT、代码、设计审美**：按 `frame_parts` 顺序先看 `overviews`，**公式、代码、参数、上下标必须打开 `frames_dir` 单帧原图阅读**（总览图缩略易看错上下标）；教学板书重点看**擦黑板前一刻**；审美设计类直接分析布局、层次、配色、材质与动效节奏。
- **时间换算**：`overviews` 标的是分片内秒数，加上该 part 的 `offset_seconds` 为当前视频时间，再加上 `source_offset_seconds` 才是原片时间。重要结论附原片时间点或跳转链接。

---

## 第 5 步：仅分析模式或明确指定文档时执行

默认观看模式到第 4 步结束，直接把核实结论输出给用户或应用到开发中。仅当用户明确要求**分析视频**或指定交付报告文档时，读取 [references/report-templates.md](references/report-templates.md) 并把文档写入当前 `out_dir`。

---

## 环境与配置兼容性说明

- 脚本按以下优先级读取可选 `.env` 配置（不覆盖系统已显式设置的环境变量）：
  1. `$VIDEO_ASSISTANT_HOME/.env`
  2. `~/.config/video-assistant/.env`
  3. `~/.config/watch/.env`（旧版兼容）
- **常用环境变量**：
  - `VIDEO_ASSISTANT_OUT`：自定义默认输出根目录（未设置时默认为 `~/Videos/video-assistant`）
  - `VIDEO_ASSISTANT_PYTHON`：指定运行 `prepare.py` 的 Python 3.11+ 解释器
  - `VIDEO_ASSISTANT_ASR_PYTHON` / `VIDEO_ASSISTANT_WHISPER_MODEL`：指定 ASR 虚拟环境（默认按序兼容 `~/.cache/video-assistant/whisperx-venv`、`~/.cache/watch/whisperx-venv`）及 Whisper 模型（默认兼容 `WATCH_WHISPERX_MODEL` → `small`）
  - `VIDEO_ASSISTANT_OCR_PYTHON`：指定 OCR 虚拟环境（默认按序兼容 `~/.cache/video-assistant/ocr-venv`、`~/.cache/video-brief/ocr-venv`）
  - `VIDEO_ASSISTANT_KEYFRAMES` / `VIDEO_ASSISTANT_PROXY`：指定关键帧提取脚本或备用代理；若外部关键帧工具不可用，流水线会自动降级为 FFmpeg 均匀抽帧（`keyframes_mode: "ffmpeg_fallback"`）并正常完成全部流程。
