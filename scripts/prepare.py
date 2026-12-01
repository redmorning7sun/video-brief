"""Prepare a video for Claude to "watch". Normally started by run.ps1 in the background.

  python prepare.py <URL or local file> [--start MM:SS] [--end MM:SS] [--out DIR] [--lang zh] [--chunk-min 10]
  python prepare.py recheck <out dir> --terms "术语1,术语2" [--segs 3,7]

Steps (progress is written to <out>/status.json after each one):
  meta -> download -> transcribe -> review (re-transcribe suspicious segments) -> subtitles -> frames -> manifest
Outputs in <out>: meta.json, video.mp4, segments.json, transcript.txt, revisions.json,
subs_sample.jpg, subs_check_*.jpg, quick.jpg, frames/partNN/overview_*.jpg, manifest.json.
"""
import argparse
import json
import math
import os
import re
import subprocess
import sys
import time
import traceback
from pathlib import Path

HOME = Path.home()
DEFAULT_ROOT = Path(r"D:\video-test\videos")
VU_DEFAULT = Path(r"D:\video-test\video-understanding")
VU_REPO = "https://github.com/ztough926/video-understanding"
VENV_PY = HOME / ".cache/watch/whisperx-venv/Scripts/python.exe"
OCR_PY = HOME / ".cache/video-brief/ocr-venv/Scripts/python.exe"
SUB_MATCH_MIN = 0.5  # substitutions catch small errors; coverage only catches wholesale disagreement
HERE = Path(__file__).resolve().parent
RECONNECT = "ffmpeg_i:-reconnect 1 -reconnect_streamed 1 -reconnect_on_network_error 1 -reconnect_delay_max 30"
LOW_LOGPROB = -0.8
HIGH_COMPRESSION = 2.4
TRADITIONAL = set("這們來時說會對為後過還麼與詞彙語義記憶讓應當開關點實際問題發現樣種經處從將書車長門見現頭體網裡個麼該當無錯聽讀寫話題號碼價質產業務級")

STATUS = {}


def log(msg):
    print(f"[prepare {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def set_status(out, step, **extra):
    STATUS.update(step=step, updated=time.strftime("%Y-%m-%d %H:%M:%S"), **extra)
    STATUS.setdefault("steps_done", [])
    (out / "status.json").write_text(json.dumps(STATUS, ensure_ascii=False, indent=1), encoding="utf-8")


def step_done(out, step):
    STATUS.setdefault("steps_done", []).append(step)
    set_status(out, step)


def run(cmd, env=None, check=True):
    log(" ".join(str(c) for c in cmd)[:300])
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env)
    if check and r.returncode != 0:
        raise RuntimeError(f"command failed ({r.returncode}): {cmd[0]}\n{r.stderr[-1500:]}")
    return r


def seconds(t):
    if t is None:
        return None
    s = 0.0
    for p in str(t).split(":"):
        s = s * 60 + float(p)
    return s


def clock(s):
    s = int(round(s))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def probe(path):
    r = run(["ffprobe", "-v", "error", "-show_entries",
             "stream=codec_type,width,height,duration:format=duration", "-of", "json", path])
    data = json.loads(r.stdout)
    info = {"duration": float(data.get("format", {}).get("duration") or 0)}
    for s in data.get("streams", []):
        t = s.get("codec_type")
        if t == "video" and "video" not in info:
            info["video"] = float(s.get("duration") or info["duration"])
            info["width"], info["height"] = s.get("width"), s.get("height")
        elif t == "audio" and "audio" not in info:
            info["audio"] = float(s.get("duration") or info["duration"])
    return info


# ---------------------------------------------------------------- meta + download
def fetch_meta(url):
    r = run(["yt-dlp", "--no-warnings", "--no-playlist", "-J", url], check=False)
    try:
        m = json.loads(r.stdout)
    except ValueError:
        return {}
    d = m.get("upload_date") or ""
    return {
        "title": m.get("title", ""),
        "uploader": m.get("uploader") or m.get("channel") or "",
        "upload_date": f"{d[:4]}-{d[4:6]}-{d[6:]}" if len(d) == 8 else d,
        "duration": clock(m.get("duration") or 0),
        "description": (m.get("description") or "")[:1500],
        "tags": (m.get("tags") or [])[:30],
        "categories": m.get("categories") or [],
        "chapters": [{"title": c.get("title"), "from": clock(c.get("start_time", 0)), "to": clock(c.get("end_time", 0))}
                     for c in m.get("chapters") or []],
        "webpage_url": m.get("webpage_url") or url,
    }


def download(url, out, start, end):
    sections = []
    if start is not None or end is not None:
        sections = ["--download-sections", f"*{start or 0}-{end if end is not None else 'inf'}"]
    base = ["yt-dlp", "--no-warnings", "--no-playlist", "--retries", "10", "--fragment-retries", "10",
            "--socket-timeout", "60", "--downloader-args", RECONNECT, *sections]
    video = out / "video.mp4"
    # A stuck CDN node fails all retries; a fresh attempt re-resolves the URL and usually gets another node.
    for attempt in range(3):
        if video.exists():
            break
        try:
            run([*base, "--merge-output-format", "mp4", "-o", video, url])
        except RuntimeError:
            if attempt == 2:
                raise
            log(f"download attempt {attempt + 1} failed, retrying with a fresh URL")
            time.sleep(10)
    expected = (end - (start or 0)) if end is not None else None
    info = probe(video)
    warnings = []
    if expected and info.get("video", 0) < expected - 2:
        warnings.append(f"视频只有 {info.get('video', 0):.0f} 秒，应为 {expected:.0f} 秒（下载被截短）")
    if "audio" in info and info["audio"] < info.get("video", 0) - 2:
        log(f"audio only {info['audio']:.0f}s of {info['video']:.0f}s -> re-downloading audio")
        fix = out / "audio_fix.m4a"
        run([*base, "-f", "ba", "-o", fix, url])
        merged = out / "video_fixed.mp4"
        run(["ffmpeg", "-v", "error", "-y", "-i", video, "-i", fix, "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", merged])
        merged.replace(video)
        fix.unlink(missing_ok=True)
        info = probe(video)
        warnings.append("音频下载时被截短，已自动补下并合并")
        if info["audio"] < info["video"] - 2:
            warnings.append(f"补下后音频仍不完整（{info['audio']:.0f}/{info['video']:.0f} 秒）")
    return video, info, warnings


# ---------------------------------------------------------------- transcription + review
def asr_env():
    env = os.environ.copy()
    model = whisper_model()
    if (HOME / f".cache/huggingface/hub/models--Systran--faster-whisper-{model}").exists():
        env["HF_HUB_OFFLINE"] = "1"
    else:
        env.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def whisper_model():
    cfg = HOME / ".config/watch/.env"
    if cfg.exists():
        m = re.search(r'WATCH_WHISPERX_MODEL="?([\w.-]+)', cfg.read_text(encoding="utf-8"))
        if m:
            return m.group(1)
    return "small"


def base_prompt(meta, lang, terms=()):
    # Brackets and bars in titles get echoed back verbatim by the model, so strip them.
    title = re.sub(r"[《》【】\[\]|｜]+", " ", meta.get("title", "")).strip()[:60]
    words = list(terms) + [title] + list(meta.get("tags", []))[:10] + [c["title"] for c in meta.get("chapters", [])]
    text = "，".join(w for w in words if w)
    lead = "以下是普通话的讲解，使用简体中文。" if lang.startswith("zh") else ""
    return (lead + text)[:220]


def asr(media, out_json, meta, lang, terms=(), windows=None):
    if not VENV_PY.exists():
        raise RuntimeError("找不到 WhisperX 环境，请先运行 watch 技能的 setup.py --install-whisperx")
    cmd = [VENV_PY, HERE / "asr.py", media, out_json, "--model", whisper_model(), "--lang", lang,
           "--prompt", base_prompt(meta, lang, terms)]
    if windows is not None:
        wfile = out_json.with_suffix(".windows.json")
        wfile.write_text(json.dumps(windows), encoding="utf-8")
        cmd += ["--windows", wfile]
    run(cmd, env=asr_env())
    return json.loads(out_json.read_text(encoding="utf-8"))


def to_simplified(text, lang):
    if not lang.startswith("zh"):
        return text
    try:
        import zhconv
        return zhconv.convert(text, "zh-cn")
    except ImportError:
        return text


def flags_for(seg):
    reasons = []
    if seg["avg_logprob"] < LOW_LOGPROB:
        reasons.append("低置信")
    if seg["compression_ratio"] > HIGH_COMPRESSION:
        reasons.append("疑似循环")
    if sum(ch in TRADITIONAL for ch in seg["text"]) >= 2:
        reasons.append("繁体")  # only when zhconv is missing; normally converted before flagging
    return reasons


def runs_of(idx, segs, gap=1.5):
    """Group flagged segment indices into runs of neighbours (VAD cuts speech into 1-3 s pieces)."""
    groups = []
    for i in sorted(idx):
        if groups and i == groups[-1][-1] + 1 and segs[i]["start"] - segs[groups[-1][-1]]["end"] <= gap:
            groups[-1].append(i)
        else:
            groups.append([i])
    return groups


def write_transcript(out, segs):
    lines = []
    for i, s in enumerate(segs):
        if not s["text"]:
            continue
        mark = f" ?{'/'.join(s['flags'])}" if s.get("flags") else ""
        mark += " 【重转】" if s.get("revised") else ""
        sub = ""
        if "与字幕不符" in s.get("flags", []):
            sub = f"  ｜字幕：{s['subtitle']}"
            if s.get("sub_diff"):
                sub += f"  ｜疑似：{'、'.join(s['sub_diff'])}"
        lines.append(f"#{i} [{clock(s['start'])}-{clock(s['end'])}]{mark} {s['text']}{sub}")
    (out / "transcript.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / "segments.json").write_text(json.dumps(segs, ensure_ascii=False, indent=1), encoding="utf-8")


def review(out, video, meta, lang, segs, idx, terms=()):
    """Re-transcribe runs of the given segments with the glossary prompt; keep the better version, log both.

    A run of neighbouring segments is re-transcribed as one window and, if adopted, merged into its
    first segment (the others are emptied), so the comparison is like for like.
    """
    groups = runs_of(idx, segs)
    if not groups:
        return []
    duration = probe(video).get("duration", 0)
    windows = [[max(0.0, segs[g[0]]["start"] - 0.5), min(duration, segs[g[-1]]["end"] + 0.5)] for g in groups]
    data = asr(video, out / "asr_review.json", meta, lang, terms, windows)
    rev_path = out / "revisions.json"
    revisions = json.loads(rev_path.read_text(encoding="utf-8")) if rev_path.exists() else []
    for g, w in zip(groups, data["windows"]):
        new = w["segments"]
        if not new:
            continue
        old_text = "".join(segs[i]["text"] for i in g)
        old_lp = sum(segs[i]["avg_logprob"] for i in g) / len(g)
        old_cr = max(segs[i]["compression_ratio"] for i in g)
        text = to_simplified("".join(s["text"] for s in new), lang)
        lp = sum(s["avg_logprob"] for s in new) / len(new)
        cr = max(s["compression_ratio"] for s in new)
        adopted = lp > old_lp + 0.05 or (old_cr > HIGH_COMPRESSION >= cr)
        revisions.append(dict(segs=g, time=f"{clock(segs[g[0]]['start'])}-{clock(segs[g[-1]]['end'])}",
                              old=old_text, new=text, old_logprob=round(old_lp, 3), new_logprob=round(lp, 3),
                              terms=list(terms), adopted=adopted))
        if adopted:
            segs[g[0]].update(text=text, end=segs[g[-1]]["end"], avg_logprob=round(lp, 3),
                              compression_ratio=cr, revised=True)
            for i in g[1:]:
                segs[i].update(text="", merged_into=g[0])
        for i in g:
            segs[i]["flags"] = flags_for(segs[i]) if segs[i]["text"] else []
    rev_path.write_text(json.dumps(revisions, ensure_ascii=False, indent=1), encoding="utf-8")
    return revisions


# ---------------------------------------------------------------- images
def grab(video, t, path, vf=None):
    cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", video, "-frames:v", "1"]
    if vf:
        cmd += ["-vf", vf]
    run(cmd + [path])


def stack(images, labels, dest, cols=1):
    from PIL import Image, ImageDraw, ImageFont
    ims = [Image.open(p).convert("RGB") for p in images]
    w, h = ims[0].size
    lab = 34
    rows = math.ceil(len(ims) / cols)
    sheet = Image.new("RGB", (cols * w, rows * (h + lab)), (14, 17, 21))
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("msyh.ttc", 24)
    except OSError:
        font = ImageFont.load_default()
    for k, (im, text) in enumerate(zip(ims, labels)):
        r, c = divmod(k, cols)
        x, y = c * w, r * (h + lab)
        draw.text((x + 6, y + 4), text, fill=(230, 230, 230), font=font)
        sheet.paste(im, (x, y + lab))
    sheet.save(dest, quality=92)
    for p in images:
        Path(p).unlink(missing_ok=True)


def subtitle_sheets(out, video, info, segs):
    """Crop the bottom band (where hard subtitles usually sit) for checking the transcript."""
    w, h = info.get("width") or 1920, info.get("height") or 1080
    band = f"crop={w}:{int(h * 0.2)}:0:{int(h * 0.78)},scale=1280:-2"
    tmp = out / "_tmp"
    tmp.mkdir(exist_ok=True)
    dur = info.get("video") or info["duration"]
    sample_t = [dur * (k + 0.5) / 6 for k in range(6)]
    paths = []
    for k, t in enumerate(sample_t):
        p = tmp / f"s{k}.png"
        grab(video, t, p, band)
        paths.append(p)
    stack(paths, [clock(t) for t in sample_t], out / "subs_sample.jpg")
    # Segments whose only problem is a subtitle mismatch already carry the OCR'd subtitle text.
    flagged = [i for i, s in enumerate(segs)
               if s.get("revised") or [f for f in s.get("flags", []) if f != "与字幕不符"]]
    sheets = []
    for n in range(0, len(flagged), 10):
        chunk = flagged[n:n + 10]
        paths, labels = [], []
        for i in chunk:
            s = segs[i]
            for frac in (0.3, 0.7):
                t = s["start"] + (s["end"] - s["start"]) * frac
                p = tmp / f"c{i}_{frac}.png"
                grab(video, t, p, band)
                paths.append(p)
                labels.append(f"#{i} {clock(t)}")
        dest = out / f"subs_check_{n // 10 + 1}.jpg"
        stack(paths, labels, dest)
        sheets.append(str(dest))
    tmp.rmdir()
    return sheets


def ocr(out, video, times):
    tfile = out / "ocr_times.json"
    rfile = out / "ocr_result.json"
    tfile.write_text(json.dumps(times), encoding="utf-8")
    run([OCR_PY, HERE / "ocr_subs.py", video, tfile, rfile])
    data = json.loads(rfile.read_text(encoding="utf-8"))
    tfile.unlink(missing_ok=True)
    rfile.unlink(missing_ok=True)
    return data


# Spellings that differ without being errors: pronouns, 的/得/地, variant characters, numerals.
EQUIV = str.maketrans({"她": "他", "它": "他", "得": "的", "地": "的", "帐": "账", "〇": "0", "零": "0",
                       "一": "1", "二": "2", "两": "2", "三": "3", "四": "4", "五": "5", "六": "6",
                       "七": "7", "八": "8", "九": "9"})


def normalize(text):
    return re.sub(r"[\W_]+", "", text).lower()


def normalize_cmp(text):
    return normalize(text).translate(EQUIV)


def compare_sub(sub, said):
    """Compare the transcript with the OCR'd subtitle.

    Returns (coverage, substitutions): coverage is the share of transcript characters the
    subtitle confirms; substitutions are short spots where the transcript says one thing and
    the subtitle, at the same place, says another (e.g. 停灯→停更). Stray UI text or a subtitle
    read only in part shows up as insertions/deletions, which are ignored.
    """
    import difflib
    a, b = normalize_cmp(to_simplified(said, "zh")), normalize_cmp(sub)
    if len(a) < 2 or not b:
        return None, []
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    cov = sum(bl.size for bl in sm.get_matching_blocks()) / len(a)
    subs = [f"{a[i1:i2]}→{b[j1:j2]}" for op, i1, i2, j1, j2 in sm.get_opcodes()
            if op == "replace" and i2 - i1 <= 6 and j2 - j1 <= 8]
    return cov, subs


def check_hard_subs(out, video, info, segs):
    """Detect burned-in subtitles; if present, OCR them for every segment and flag mismatches."""
    if not OCR_PY.exists():
        return {"hard_subs": None, "note": "OCR 环境不存在，跳过字幕对照"}
    dur = info.get("video") or info["duration"]
    sample = ocr(out, video, [dur * (k + 0.5) / 8 for k in range(8)])
    hits = sum(len(normalize(r["text"])) >= 4 for r in sample)
    if hits < 4:
        return {"hard_subs": False, "sample_hits": f"{hits}/8"}
    times, owner = [], []
    for i, s in enumerate(segs):
        if not s["text"]:
            continue
        length = s["end"] - s["start"]
        # Subtitles change faster than VAD segments, so read a few points across each segment.
        n = max(1, min(4, int(length // 2) + 1))
        points = [s["start"] + length * (k + 0.5) / n for k in range(n)]
        for t in points:
            times.append(round(t, 2))
            owner.append(i)
    results = ocr(out, video, times)
    texts = {}
    for i, r in zip(owner, results):
        if r["text"] and (not texts.get(i) or not texts[i][-1] == r["text"]):
            texts.setdefault(i, []).append(r["text"])
    mismatches = 0
    for i, parts in texts.items():
        sub = "".join(parts)
        cov, diffs = compare_sub(sub, segs[i]["text"])
        segs[i]["subtitle"] = sub
        segs[i]["sub_match"] = None if cov is None else round(cov, 2)
        segs[i]["sub_diff"] = diffs
        flags = [f for f in segs[i].get("flags", []) if f != "与字幕不符"]
        if diffs or (cov is not None and cov < SUB_MATCH_MIN):
            flags.append("与字幕不符")
            mismatches += 1
        segs[i]["flags"] = flags
    return {"hard_subs": True, "sample_hits": f"{hits}/8", "segments_with_subtitle": len(texts),
            "mismatches": mismatches}


def quick_sheet(out, video, info):
    dur = info.get("video") or info["duration"]
    tmp = out / "_tmp"
    tmp.mkdir(exist_ok=True)
    ts = [dur * (k + 0.5) / 9 for k in range(9)]
    paths = []
    for k, t in enumerate(ts):
        p = tmp / f"q{k}.png"
        grab(video, t, p, "scale=640:-2")
        paths.append(p)
    stack(paths, [clock(t) for t in ts], out / "quick.jpg", cols=3)
    tmp.rmdir()


def keyframes(video, out, duration, chunk_min):
    vu = VU_DEFAULT
    if not (vu / "scripts/extract_keyframes.py").exists():
        vu = HERE.parent / "video-understanding"
        if not vu.exists():
            run(["git", "clone", "--depth", "1", VU_REPO, vu])
    script = vu / "scripts/extract_keyframes.py"
    chunk = chunk_min * 60
    n = max(1, math.ceil(duration / chunk))
    parts = []
    for i in range(n):
        start = i * chunk
        length = min(chunk, duration - start)
        if length < 5:
            break
        part_dir = out / "frames" / f"part{i + 1:02d}"
        src = video
        if n > 1:
            src = out / f"chunk{i + 1:02d}.mp4"
            run(["ffmpeg", "-v", "error", "-y", "-ss", start, "-t", length, "-i", video, "-an", "-c", "copy", src])
        r = run([sys.executable, script, src, "-o", part_dir, "--cols", "3", "--sheet-max-cells", "12",
                 "--sheet-width", "1600", "-q", "--json"])
        meta = json.loads([l for l in r.stdout.splitlines() if l.startswith("{")][-1])
        if src != video:
            Path(src).unlink(missing_ok=True)
        parts.append({"part": i + 1, "from": clock(start), "to": clock(start + length), "offset_seconds": start,
                      "overviews": meta.get("overviews", []), "keyframe_count": meta.get("keyframe_count"),
                      "frames_dir": str(part_dir / "frames")})
    return parts


# ---------------------------------------------------------------- main flows
def default_out(source, is_url):
    name = source.split("?")[0].rstrip("/").split("/")[-1] if is_url else Path(source).stem
    return DEFAULT_ROOT / (re.sub(r"[^\w.-]+", "_", name)[:60] or "video")


def transcript_gaps(segs, duration, minimum_seconds=4.0):
    """Return ranges without any transcribed speech, in clip-relative seconds."""
    gaps = []
    covered_until = 0.0
    duration = float(duration)
    for segment in sorted(segs, key=lambda item: item["start"]):
        start = min(duration, segment["start"])
        if start - covered_until >= minimum_seconds:
            gaps.append({"start": round(covered_until, 3), "end": round(start, 3)})
        covered_until = max(covered_until, min(duration, segment["end"]))
    if duration - covered_until >= minimum_seconds:
        gaps.append({"start": round(covered_until, 3), "end": round(duration, 3)})
    return gaps


def prepare(args):
    is_url = re.match(r"https?://", args.source) is not None
    out = Path(args.out) if args.out else default_out(args.source, is_url)
    out.mkdir(parents=True, exist_ok=True)
    STATUS.clear()
    STATUS.update(done=False, ok=None, out_dir=str(out), started=time.strftime("%Y-%m-%d %H:%M:%S"))
    start, end = seconds(args.start), seconds(args.end)
    warnings = []

    set_status(out, "meta")
    meta = fetch_meta(args.source) if is_url else {"title": Path(args.source).stem, "chapters": [], "tags": []}
    meta["clip"] = {"start": clock(start or 0), "end": clock(end) if end is not None else None}
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    step_done(out, "meta")

    set_status(out, "download")
    if is_url:
        video, info, warnings = download(args.source, out, start, end)
    else:
        video, info = Path(args.source).resolve(), None
        if start is not None or end is not None:
            cut = out / "video.mp4"
            cmd = ["ffmpeg", "-v", "error", "-y"] + (["-ss", start] if start is not None else []) \
                + (["-to", end] if end is not None else [])
            run(cmd + ["-i", video, "-c", "copy", cut])
            video = cut
        info = probe(video)
    duration = info.get("video") or info["duration"]
    if info.get("height") and info["height"] < 720:
        warnings.append(f"分辨率只有 {info.get('width')}x{info['height']}，小字可能看不清")
    step_done(out, "download")

    set_status(out, "transcribe")
    data = asr(video, out / "asr_full.json", meta, args.lang)
    segs = data["segments"]
    converted = 0
    for s in segs:
        simple = to_simplified(s["text"], args.lang)
        converted += simple != s["text"]
        s["text"] = simple
        s["flags"] = flags_for(s)
    if converted:
        warnings.append(f"有 {converted} 段转写输出成繁体，已自动转成简体")
    write_transcript(out, segs)
    step_done(out, "transcribe")

    set_status(out, "review")
    suspicious = [i for i, s in enumerate(segs) if s["flags"]]
    review(out, video, meta, args.lang, segs, suspicious)
    write_transcript(out, segs)
    step_done(out, "review")

    set_status(out, "subtitles")
    hard = check_hard_subs(out, video, info, segs)
    if hard.get("hard_subs"):
        warnings.append(f"检测到硬字幕，已逐段 OCR 对照，{hard['mismatches']} 段与字幕不符（字幕原文写在 transcript.txt 里）")
    write_transcript(out, segs)
    subs = subtitle_sheets(out, video, info, segs)
    step_done(out, "subtitles")

    set_status(out, "frames")
    quick_sheet(out, video, info)
    parts = keyframes(video, out, duration, args.chunk_min)
    step_done(out, "frames")

    still = [i for i, s in enumerate(segs) if s.get("flags")]
    manifest = {
        "meta": str(out / "meta.json"),
        "title": meta.get("title"),
        "uploader": meta.get("uploader"),
        "upload_date": meta.get("upload_date"),
        "source": args.source,
        "source_offset": clock(start or 0),
        "time_note": "所有时间都相对 video.mp4；加上 source_offset 才是原视频时间",
        "video": str(video),
        "duration": clock(duration),
        "resolution": f"{info.get('width')}x{info.get('height')}",
        "chapters": meta.get("chapters", []),
        "transcript": str(out / "transcript.txt"),
        "segments": str(out / "segments.json"),
        "transcript_model": f"faster-whisper {whisper_model()}, {args.lang}, CPU int8, {data.get('seconds')}s",
        "suspicious_segments": still,
        "transcript_gaps": transcript_gaps(segs, duration),
        "revisions": str(out / "revisions.json") if (out / "revisions.json").exists() else None,
        "hard_subtitles": hard,
        "subs_sample": str(out / "subs_sample.jpg"),
        "subs_check": subs,
        "quick_view": str(out / "quick.jpg"),
        "frame_parts": parts,
        "warnings": warnings,
        "out_dir": str(out),
    }
    path = out / "manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    for tmp in out.glob("asr_*.json"):
        tmp.unlink(missing_ok=True)
    for tmp in out.glob("*.windows.json"):
        tmp.unlink(missing_ok=True)
    set_status(out, "finished", done=True, ok=True, manifest=str(path))
    print(path)


def recheck(args):
    out = Path(args.out)
    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    segs = json.loads((out / "segments.json").read_text(encoding="utf-8"))
    terms = [t.strip() for t in args.terms.split(",") if t.strip()]
    idx = [int(x) for x in args.segs.split(",")] if args.segs else [i for i, s in enumerate(segs) if s.get("flags")]
    revisions = review(out, Path(manifest["video"]), meta, args.lang, segs, idx, terms)
    write_transcript(out, segs)
    for tmp in out.glob("asr_*.json"):
        tmp.unlink(missing_ok=True)
    for tmp in out.glob("*.windows.json"):
        tmp.unlink(missing_ok=True)
    for r in revisions[-len(runs_of(idx, segs)):] if idx else []:
        print(f"#{r['segs']} {r['time']} {'采用' if r['adopted'] else '未采用'}: {r['old']}  ->  {r['new']}")


def strips(args):
    """Subtitle-band crops at chosen times, for checking any transcript line against hard subtitles."""
    out = Path(args.out)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    video = Path(manifest["video"])
    info = probe(video)
    w, h = info.get("width") or 1920, info.get("height") or 1080
    band = f"crop={w}:{int(h * 0.2)}:0:{int(h * 0.78)},scale=1280:-2"
    tmp = out / "_tmp"
    tmp.mkdir(exist_ok=True)
    times = [seconds(t) for t in args.times.split(",") if t.strip()]
    paths = []
    for k, t in enumerate(times):
        p = tmp / f"t{k}.png"
        grab(video, t, p, band)
        paths.append(p)
    dest = out / f"subs_at_{time.strftime('%H%M%S')}.jpg"
    stack(paths, [clock(t) for t in times], dest)
    tmp.rmdir()
    print(dest)


def subs_ocr(args):
    """Re-run only the hard-subtitle check on an existing output folder."""
    out = Path(args.out)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    segs = json.loads((out / "segments.json").read_text(encoding="utf-8"))
    video = Path(manifest["video"])
    hard = check_hard_subs(out, video, probe(video), segs)
    write_transcript(out, segs)
    manifest["hard_subtitles"] = hard
    manifest["suspicious_segments"] = [i for i, s in enumerate(segs) if s.get("flags")]
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(hard, ensure_ascii=False))


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "subs-ocr":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("out")
        return subs_ocr(ap.parse_args())
    if len(sys.argv) > 1 and sys.argv[1] == "strips":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("out")
        ap.add_argument("--times", required=True)
        return strips(ap.parse_args())
    if len(sys.argv) > 1 and sys.argv[1] == "recheck":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("out")
        ap.add_argument("--terms", default="")
        ap.add_argument("--segs")
        ap.add_argument("--lang", default="zh")
        return recheck(ap.parse_args())
    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--out")
    ap.add_argument("--lang", default="zh")
    ap.add_argument("--chunk-min", type=int, default=10)
    args = ap.parse_args()
    try:
        prepare(args)
    except Exception as exc:  # leave a readable failure for whoever polls status.json
        out = Path(STATUS.get("out_dir") or ".")
        set_status(out, STATUS.get("step", "?"), done=True, ok=False, error=f"{exc}\n{traceback.format_exc()[-1500:]}")
        raise


if __name__ == "__main__":
    main()
