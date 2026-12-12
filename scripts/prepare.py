"""Prepare local or online media, or run recheck, strips and subs-ocr on an existing output."""
import argparse
import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit
from urllib.request import url2pathname

if __package__:
    from . import subtitles
    from .asr import load_settings, whisper_model
    from .ocr_subs import REGIONS, crop_filter, video_geometry
else:
    import subtitles
    from asr import load_settings, whisper_model
    from ocr_subs import REGIONS, crop_filter, video_geometry

load_settings()
HOME = Path.home()
CACHE = HOME / ".cache"
HERE = Path(__file__).resolve().parent
VU_REPO = "https://github.com/ztough926/video-understanding"
SUB_MATCH_MIN = 0.5
RECONNECT = "ffmpeg_i:-reconnect 1 -reconnect_streamed 1 -reconnect_on_network_error 1 -reconnect_delay_max 30"
LOW_LOGPROB = -0.8
HIGH_COMPRESSION = 2.4
TRADITIONAL = set("這們來時說會對為後過還麼與詞彙語義記憶讓應當開關點實際問題發現樣種經處從將書車長門見現頭體網裡個麼該當無錯聽讀寫話題號碼價質產業務級")

STATUS = {}


def worker_python(kind):
    explicit = os.getenv(f"VIDEO_ASSISTANT_{kind}_PYTHON")
    paths = [Path(explicit).expanduser()] if explicit else []
    name, legacy = ("whisperx-venv", "watch") if kind == "ASR" else ("ocr-venv", "video-brief")
    for root in ("video-assistant", legacy):
        paths.extend(CACHE / root / name / rel for rel in ("Scripts/python.exe", "bin/python"))
    if kind == "ASR" and (binary := os.getenv("WATCH_WHISPERX_BIN")):
        parent = Path(binary).expanduser().parent
        paths.extend(parent / exe for exe in ("python.exe", "python"))
    return next((p for p in paths if p.is_file() and os.access(p, os.X_OK)), None)


def redact(value):
    """Allow public episode identifiers, strip credentials and all other query values."""
    def safe_url(match):
        try:
            url = urlsplit(match[0])
            query = "&".join(f"{k}={v}" for k, v in parse_qsl(url.query)
                             if k in {"v", "p", "list", "index", "t"} and re.fullmatch(r"[\w.-]+", v))
            return f"{url.scheme}://{url.netloc.rsplit('@', 1)[-1]}{url.path}" + ("?" + query if query else "")
        except ValueError:
            return "[redacted URL]"

    value = re.sub(r"""(?i)\b(?:https?|socks\w*)://[^\s'"<>]+""", safe_url, str(value))
    value = re.sub(r"(?i)\b[^\s:/@]+:(?![/\\])[^\s@]+@(?=[\w.\[])", "[redacted]@", value)
    return re.sub(r"(?i)\b(token|access_token|api_key|signature|password|cookie|authorization)\s*[:=]\s*"
                  r"(?:bearer\s+)?[^\s&]+", r"\1=[redacted]", value)


def sanitized(value):
    if isinstance(value, dict):
        return {k: sanitized(v) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitized(v) for v in value]
    if isinstance(value, str) and ("://" in value or not os.path.isabs(value)):
        return redact(value)
    return value


def log(msg):
    print(f"[prepare {time.strftime('%H:%M:%S')}] {redact(msg)}", flush=True)


def atomic_json(path, data):
    f = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                    prefix=f".{path.name}.", delete=False)
    tmp = Path(f.name)
    try:
        with f:
            json.dump(sanitized(data), f, ensure_ascii=False, indent=2, allow_nan=False)
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:  # A Windows reader may still be closing the old status.
                if attempt == 5:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        tmp.unlink(missing_ok=True)


@contextlib.contextmanager
def locked(out):
    # Keep the inode stable. The OS releases the lock even after a crash.
    with (out / "_prepare.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError(f"输出目录正被占用，请等待当前任务结束或另选 --out。{out}") from exc
        yield


def set_status(out, step, **extra):
    STATUS.update(step=step, updated=time.strftime("%Y-%m-%d %H:%M:%S"), **extra)
    atomic_json(out / "status.json", STATUS)


def step_done(out, step, skip=None, result="done"):
    STATUS["steps_done"].append(step)
    STATUS["stages"][step] = f"skipped ({skip})" if skip else result
    set_status(out, step)


def run(cmd, env=None, check=True, timeout=300):
    exe = Path(cmd[0]).name
    log(f"{exe} (timeout {timeout}s)")
    try:
        r = subprocess.run(list(map(str, cmd)), capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env=env, timeout=timeout, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        raise RuntimeError(f"找不到 {exe}，请检查安装路径和 PATH") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{exe} timed out after {timeout}s") from None
    if check and r.returncode:
        detail = redact(r.stderr).strip()
        if "Traceback (most recent call last)" in detail:
            detail = detail.splitlines()[-1]
        raise RuntimeError(f"{exe} failed ({r.returncode})\n{detail[-1500:]}")
    return r


def seconds(t):
    if t is None:
        return None
    s = 0.0
    for part in str(t).split(":"):
        number = float(part)
        s = s * 60 + number
        if number < 0 or not math.isfinite(s):
            raise ValueError("时间必须是非负有限数值")
    return s


def safe_duration(value):
    try:
        return seconds(value) or 0.0
    except (TypeError, ValueError, OverflowError):
        return 0.0


def clock(s):
    s = int(round(s))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def unquote_arg(raw):
    value = str(raw).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    if not value:
        raise ValueError("路径或链接不能为空")
    return value


def normalize_source(raw):
    value = unquote_arg(raw)
    if re.match(r"(?i)^https?://", value):
        return value, True
    if re.match(r"(?i)^file:", value):
        uri = urlsplit(value)
        host = uri.netloc if uri.netloc.lower() != "localhost" else ""
        # url2pathname already unquotes the path, including literal percent signs.
        value = url2pathname((f"//{host}" if host else "") + uri.path)
    elif re.match(r"^[a-zA-Z][\w+.-]+://", value):
        raise ValueError("unsupported_url 请用浏览器打开或下载到本地后处理")
    return str(Path(value).expanduser().resolve()), False


def default_out(source, is_url, start=None, end=None, playlist_item=None):
    source = str(source)
    name = unquote(urlsplit(source).path.rstrip("/").split("/")[-1]) if is_url else Path(source).stem
    name = re.sub(r"[^\w.-]+", "_", name)[:60].strip(" .") or "video"
    identity = json.dumps([source, seconds(start), seconds(end), playlist_item], ensure_ascii=False)
    suffix = hashlib.sha256(identity.encode()).hexdigest()[:8]
    root = Path(os.getenv("VIDEO_ASSISTANT_OUT") or HOME / "Videos" / "video-assistant").expanduser()
    return root / f"{name}_{suffix}"


def probe(path):
    r = run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path], timeout=60)
    data = json.loads(r.stdout)
    streams = data.get("streams", [])
    audio = [s for s in streams if s.get("codec_type") == "audio"]

    def real_video(s):
        if s.get("codec_type") != "video" or s.get("disposition", {}).get("attached_pic") in (1, "1"):
            return False
        image = s.get("codec_name") in {"png", "mjpeg", "bmp", "webp", "jpeg2000"}
        return not (audio and image and str(s.get("nb_frames")) == "1")

    def duration(s):
        return safe_duration(s.get("duration")) or safe_duration(s.get("tags", {}).get("DURATION"))

    videos = [s for s in streams if real_video(s)]
    tracks = [dict(index=s["index"], codec_name=s.get("codec_name"), language=s.get("tags", {}).get("language"),
                   title=s.get("tags", {}).get("title"), is_bitmap=s.get("codec_name") in subtitles.BITMAP)
              for s in streams if s.get("codec_type") == "subtitle"]
    length = safe_duration(data.get("format", {}).get("duration")) or max(map(duration, videos + audio), default=0.0)
    info = dict(duration=length, has_video=bool(videos), has_audio=bool(audio), subtitle_streams=tracks,
                audio_streams=len(audio), default_audio_index=None)
    if videos:
        v = videos[0]
        info.update(video=duration(v) or length, video_index=v["index"], width=v.get("width"),
                    height=v.get("height"), **video_geometry(v))
    if audio:
        a = next((s for s in audio if s.get("disposition", {}).get("default") in (1, "1")), audio[0])
        info.update(audio=duration(a) or length, default_audio_index=a["index"])
    return info


def require_media(info):
    if not info["has_video"] and not info["has_audio"]:
        raise ValueError("文件中没有可用的视频轨或音频轨 (no valid video or audio streams)")


# ---------------------------------------------------------------- acquisition
def classify(error):
    msg = str(error).lower()
    if any(s in msg for s in ("unsupported url", "unsupported_url", "no suitable extractor", "invalid url")):
        return "unsupported_url", "请用浏览器打开链接或下载本地文件后重试"
    if any(s in msg for s in ("login", "sign in", "authenticate", "cookies", "private video", "403", "401",
                              "members-only", "age-restricted", "not a bot", "登录")):
        return "auth_required", "请登录后使用 --cookies-from-browser edge、chrome 或 firefox"
    if any(s in msg for s in ("timed out", "timeout", "network", "connection", "unable to download",
                              "unreachable", "getaddrinfo", "resolve host", "proxyerror", "dns", "ssl")):
        return "network_error", "请检查网络，必要时使用 --proxy 指定代理"
    return "prepare_error", ""


def proxy_fallback():
    if proxy := os.getenv("VIDEO_ASSISTANT_PROXY"):
        return proxy
    if os.name != "nt":
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            server = winreg.QueryValueEx(key, "ProxyServer")[0].strip()
    except OSError:
        return None
    if "=" in server:
        protocols = dict(item.split("=", 1) for item in server.split(";") if "=" in item)
        server = protocols.get("https") or protocols.get("http") or ""
    if server:
        return server if "://" in server else "http://" + server
    return None


class WebSource:
    """Share episode selection, authentication and any successful proxy retry across all requests."""

    def __init__(self, args):
        self.url = args.source
        self.proxy = args.proxy
        self.options = ["yt-dlp", "--ignore-config", "--no-warnings", "--socket-timeout", "20",
                        "--retries", "3", "--fragment-retries", "3"]
        if args.cookies_from_browser:
            self.options += ["--cookies-from-browser", args.cookies_from_browser]
        if args.playlist_item:
            self.options += ["--playlist-items", str(args.playlist_item)]
        elif not any(k == "p" and v for k, v in parse_qsl(urlsplit(self.url).query)):
            self.options.append("--no-playlist")

    def fetch(self, options, timeout):
        for attempt in range(2):
            proxy = ["--proxy", self.proxy] if self.proxy else []
            try:
                return run([*self.options, *proxy, *options, "--", self.url], timeout=timeout)
            except RuntimeError as exc:
                if attempt or self.proxy or classify(exc)[0] != "network_error":
                    raise
                self.proxy = proxy_fallback()
                if not self.proxy:
                    raise
                log("网络连接失败，尝试配置的备用代理")


def fetch_meta(web):
    m = json.loads(web.fetch(["-J"], timeout=120).stdout)
    if "entries" in m:
        m = next((e for e in m.get("entries") or [] if e), None)
        if not m:
            raise RuntimeError("未找到指定的播放列表条目")
    catalog = {"manual": list(m.get("subtitles") or {}), "auto": list(m.get("automatic_captions") or {})}
    d = m.get("upload_date") or ""
    return {
        "title": m.get("title", ""),
        "uploader": m.get("uploader") or m.get("channel") or "",
        "upload_date": f"{d[:4]}-{d[4:6]}-{d[6:]}" if len(d) == 8 else d,
        "duration": clock(safe_duration(m.get("duration"))),
        "description": (m.get("description") or "")[:1500],
        "tags": (m.get("tags") or [])[:30],
        "categories": m.get("categories") or [],
        "chapters": [{"title": c.get("title"), "from": clock(c.get("start_time") or 0),
                      "to": clock(c.get("end_time") or 0)} for c in m.get("chapters") or []],
        "webpage_url": m.get("webpage_url") or web.url,
    }, catalog


def download(web, tmp, start, end, warnings):
    base = ["--downloader-args", RECONNECT]
    if start is not None or end is not None:
        base += ["--download-sections", f"*{start or 0}-{end if end is not None else 'inf'}",
                 "--force-keyframes-at-cuts"]
    video = tmp / "video.mp4"
    for attempt in range(3):
        try:
            web.fetch([*base, "--merge-output-format", "mp4", "-o", video], timeout=3600)
            break
        except RuntimeError as exc:
            if attempt == 2 or classify(exc)[0] != "network_error":
                raise
            log("下载中断，刷新媒体链接重试")
            time.sleep(2 ** attempt)
    info = probe(video)
    if end is not None and info["duration"] < end - (start or 0) - 2:
        warnings.append("下载时长短于请求的片段，请核对原片时长和网络连接")
    if info["has_audio"] and info["audio"] < info.get("video", 0) - 2:
        fix = tmp / "audio_fix.m4a"
        web.fetch([*base, "-f", "ba", "-o", fix], timeout=1800)
        merged = tmp / "video_fixed.mp4"
        run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", video, "-i", fix,
             "-map", f"0:{info['video_index']}", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", merged],
            timeout=1800)
        merged.replace(video)
        info = probe(video)
        warnings.append("音频下载时被截短，已自动补下并合并")
        if info["audio"] < info["video"] - 2:
            warnings.append(f"补下后音频仍不完整（{info['audio']:.0f}/{info['video']:.0f} 秒）")
    return video, info


def clip_media(media, dest, info, start, end):
    """Stream copy from zero when safe. Seeking inside a GOP requires a decoded cut."""
    start = start or 0.0
    length = end - start if end is not None else None
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", start, "-i", media]
    if length is not None:
        cmd += ["-t", length]
    codecs = []
    if info["has_video"]:
        cmd += ["-map", f"0:{info['video_index']}"]
        codecs += ["-c:v", "libx264", "-preset", "veryfast", "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
                   "-pix_fmt", "yuv420p"]
    if info["has_audio"]:
        cmd += ["-map", f"0:{info['default_audio_index']}"]
        codecs += ["-c:a", "aac"]
    if start == 0:
        try:
            run([*cmd, "-c", "copy", dest], timeout=600)
            copied = probe(dest)
            expected = min(length or math.inf, info["duration"] or math.inf)
            if (all(copied[k] == info[k] for k in ("has_video", "has_audio")) and copied["duration"] > 0
                    and (math.isinf(expected) or abs(copied["duration"] - expected) <= 0.15)):
                return copied
        except RuntimeError:
            pass
        log("无法可靠地直接复制片段，改用兼容编码")
    try:
        run([*cmd, *codecs, dest], timeout=3600)
    except RuntimeError as exc:
        if "libx264" not in str(exc) or "encoder" not in str(exc).lower():
            raise
        log("FFmpeg 缺少 libx264，使用 MP4 兼容的 MPEG-4 编码")
        codecs[1:4] = ["mpeg4", "-q:v", "3"]
        run([*cmd, *codecs, dest], timeout=3600)
    result = probe(dest)
    if any(info[k] and not result[k] for k in ("has_video", "has_audio")):
        raise RuntimeError("裁剪后缺少音视频轨，请检查起止时间")
    return result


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


def base_prompt(meta, lang, terms=()):
    # Brackets and bars in titles get echoed back verbatim by the model, so strip them.
    title = re.sub(r"[《》【】\[\]|｜]+", " ", meta.get("title", "")).strip()[:60]
    words = list(terms) + [title] + list(meta.get("tags", []))[:10] + [c["title"] for c in meta.get("chapters", [])]
    text = ("，" if lang.startswith("zh") else ", ").join(w for w in words if w)
    lead = "以下是普通话的讲解，使用简体中文。" if lang.startswith("zh") else ""
    return (lead + text)[:220]


def asr(media, out_json, meta, lang, terms=(), windows=None, audio_stream=None):
    python = worker_python("ASR")
    if not python:
        raise RuntimeError("找不到 faster-whisper 环境，请设置 VIDEO_ASSISTANT_ASR_PYTHON")
    cmd = [python, "-B", HERE / "asr.py", media, out_json, "--model", whisper_model(), "--lang", lang,
           "--prompt=" + base_prompt(meta, lang, terms)]
    if audio_stream is not None:
        cmd += ["--audio-stream", audio_stream]
    if windows is not None:
        wfile = out_json.with_suffix(".windows.json")
        wfile.write_text(json.dumps(windows), encoding="utf-8")
        cmd += ["--windows", wfile]
    run(cmd, env=asr_env(), timeout=14400)
    return json.loads(out_json.read_text(encoding="utf-8"))


def to_simplified(text, lang):
    if not lang.startswith("zh"):
        return text
    try:
        import zhconv
        return zhconv.convert(text, "zh-cn")
    except ImportError:
        return text


def flags_for(seg, lang):
    reasons = []
    if seg["avg_logprob"] < LOW_LOGPROB:
        reasons.append("低置信")
    if seg["compression_ratio"] > HIGH_COMPRESSION:
        reasons.append("疑似循环")
    if lang.startswith("zh") and sum(ch in TRADITIONAL for ch in seg["text"]) >= 2:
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


def review(out, video, meta, lang, segs, idx, tmp, info, terms=(), append=False):
    """Re-transcribe runs of the given segments with the glossary prompt; keep the better version, log both.

    A run of neighbouring segments is re-transcribed as one window and, if adopted, merged into its
    first segment (the others are emptied), so the comparison is like for like.
    """
    groups = runs_of(idx, segs)
    if not groups:
        return []
    duration = info.get("audio") or info["duration"] or math.inf
    separator = "" if lang.startswith(("zh", "ja", "ko")) else " "
    windows = [[max(0.0, segs[g[0]]["start"] - 0.5), min(duration, segs[g[-1]]["end"] + 0.5)] for g in groups]
    data = asr(video, tmp / "asr_review.json", meta, lang, terms, windows, info["default_audio_index"])
    rev_path = out / "revisions.json"
    revisions = json.loads(rev_path.read_text(encoding="utf-8")) if append and rev_path.exists() else []
    for g, w in zip(groups, data["windows"]):
        new = w["segments"]
        if not new:
            continue
        old_text = separator.join(segs[i]["text"] for i in g)
        old_lp = sum(segs[i]["avg_logprob"] for i in g) / len(g)
        old_cr = max(segs[i]["compression_ratio"] for i in g)
        text = to_simplified(separator.join(s["text"] for s in new), lang)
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
            segs[i]["flags"] = flags_for(segs[i], lang) if segs[i]["text"] else []
    rev_path.write_text(json.dumps(revisions, ensure_ascii=False, indent=1), encoding="utf-8")
    return revisions


# ---------------------------------------------------------------- images
def sample_times(duration, count, start=0.0):
    return [start + duration * (k + 0.5) / count for k in range(count)] if duration > 0 else [start]


def grab(video, t, path, info, vf=None):
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", t, "-i", video,
           "-map", f"0:{info['video_index']}", "-frames:v", "1"]
    if vf:
        cmd += ["-vf", vf]
    if path.suffix.lower() in {".jpg", ".jpeg"}:
        cmd += ["-pix_fmt", "yuvj420p", "-q:v", "2"]
    run([*cmd, path], timeout=60)
    # A target within the last frame's display interval can lie after its PTS.
    if not path.is_file() or not path.stat().st_size:
        cmd[cmd.index("-ss") + 1] = max(0.0, t - 1)
        run([*cmd, path], timeout=60)
    if not path.is_file() or not path.stat().st_size:
        raise RuntimeError(f"无法读取 {t:.3f}s 的画面")


def stack(images, labels, dest, cols=1, cell=None):
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        # Keep the pipeline usable with only ffmpeg installed in a clean Python environment.
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
        for path in images:
            cmd += ["-i", path]
        scale = (f"scale={cell[0]}:{cell[1]}:force_original_aspect_ratio=decrease,"
                 f"pad={cell[0]}:{cell[1]}:(ow-iw)/2:(oh-ih)/2,") if cell else ""
        jpg = ["-pix_fmt", "yuvj420p", "-q:v", "2"] if Path(dest).suffix.lower() in {".jpg", ".jpeg"} else []
        run([*cmd, "-filter_complex", f"concat=n={len(images)}:v=1:a=0,{scale}tile={cols}x{math.ceil(len(images)/cols)}",
             "-frames:v", "1", *jpg, dest])
        return
    with Image.open(images[0]) as first:
        w, h = cell or first.size
    lab = 34
    rows = math.ceil(len(images) / cols)
    sheet = Image.new("RGB", (cols * w, rows * (h + lab)), (14, 17, 21))
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("msyh.ttc", 24)
    except OSError:
        font = ImageFont.load_default()
    for k, (path, text) in enumerate(zip(images, labels)):
        r, c = divmod(k, cols)
        x, y = c * w, r * (h + lab)
        draw.text((x + 6, y + 4), text, fill=(230, 230, 230), font=font)
        with Image.open(path) as im:
            im.thumbnail((w, h))
            sheet.paste(im, (x + (w - im.width) // 2, y + lab + (h - im.height) // 2))
    sheet.save(dest, quality=92)


def make_sheet(tmp, video, info, times, dest, region=None, indices=None):
    vf = crop_filter(info, region or "full", 1280 if region else 640, 960 if region else 540)[0]
    paths, labels = [], []
    for k, t in enumerate(times):
        path = tmp / f"{dest.stem}_{k}.jpg"
        grab(video, t, path, info, vf)
        paths.append(path)
        labels.append((f"#{indices[k]} " if indices else "") + f"{t:.2f}s")
    stack(paths, labels, dest, cols=1 if region else 3)
    for path in paths:
        path.unlink(missing_ok=True)


def subtitle_sheets(out, video, info, segs, tmp, region="auto"):
    if region == "auto":
        region = "full"
    duration = info["video"] or info["duration"]
    make_sheet(tmp, video, info, sample_times(duration, 8), out / "subs_sample.jpg", region)
    flagged = [i for i, s in enumerate(segs)
               if s.get("revised") or any(f != "与字幕不符" for f in s.get("flags", []))]
    sheets = []
    for n in range(0, len(flagged), 10):
        times, indices = [], []
        for i in flagged[n:n + 10]:
            s = segs[i]
            for frac in (0.3, 0.7):
                times.append(min(max(0, duration - 0.001), s["start"] + (s["end"] - s["start"]) * frac))
                indices.append(i)
        dest = out / f"subs_check_{n // 10 + 1}.jpg"
        make_sheet(tmp, video, info, times, dest, region, indices)
        sheets.append(str(dest))
    return sheets


def ocr(python, tmp, video, info, times, region):
    tfile, rfile = tmp / "ocr_times.json", tmp / "ocr_result.json"
    tfile.write_text(json.dumps(times), encoding="utf-8")
    run([python, "-B", HERE / "ocr_subs.py", video, tfile, rfile, "--video-stream", info["video_index"],
         "--subtitle-region", region], timeout=3600)
    data = json.loads(rfile.read_text(encoding="utf-8"))
    if len(data) != len(times):
        raise RuntimeError("OCR 返回的采样数量不完整")
    return data


# Spellings that differ without being errors: pronouns, 的/得/地, variant characters, numerals.
EQUIV = str.maketrans({"她": "他", "它": "他", "得": "的", "地": "的", "帐": "账", "〇": "0", "零": "0",
                       "一": "1", "二": "2", "两": "2", "三": "3", "四": "4", "五": "5", "六": "6",
                       "七": "7", "八": "8", "九": "9"})


def normalize(text):
    return re.sub(r"[\W_]+", "", text).lower()


def normalize_cmp(text, lang):
    value = normalize(to_simplified(text, lang))
    return value.translate(EQUIV) if lang.startswith("zh") else value


def compare_sub(sub, said, lang):
    """Compare the transcript with the OCR'd subtitle.

    Returns (coverage, substitutions): coverage is the share of transcript characters the
    subtitle confirms; substitutions are short spots where the transcript says one thing and
    the subtitle, at the same place, says another (e.g. 停灯→停更). Stray UI text or a subtitle
    read only in part shows up as insertions/deletions, which are ignored.
    """
    import difflib
    a, b = normalize_cmp(said, lang), normalize_cmp(sub, lang)
    if len(a) < 2 or not b:
        return None, []
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    cov = sum(bl.size for bl in sm.get_matching_blocks()) / len(a)
    subs = [f"{a[i1:i2]}→{b[j1:j2]}" for op, i1, i2, j1, j2 in sm.get_opcodes()
            if op == "replace" and i2 - i1 <= 6 and j2 - j1 <= 8]
    return cov, subs


def check_hard_subs(tmp, video, info, segs, lang, region="auto"):
    python = worker_python("OCR")
    if not python:
        return dict(hard_subs=None, region=region, status="unavailable", note="未找到 OCR 环境，请设置 VIDEO_ASSISTANT_OCR_PYTHON")
    duration = info["video"] or info["duration"]
    sample = ocr(python, tmp, video, info, sample_times(duration, 8), region)
    region = sample[0]["region"]
    hits = sum(bool(normalize(r["text"])) for r in sample)
    hard = dict(hard_subs=hits >= min(4, len(sample)), sample_hits=f"{hits}/{len(sample)}",
                samples=sample, region=region, mismatches=0, status="done")
    if not hits or not segs or not hard["hard_subs"]:
        return hard
    times, owner = [], []
    for i, s in enumerate(segs):
        if not s["text"] or s["start"] >= duration:
            continue
        length = min(duration, s["end"]) - s["start"]
        points = sample_times(length, max(1, min(4, int(length // 2) + 1)), s["start"])
        times.extend(points)
        owner.extend([i] * len(points))
    results = ocr(python, tmp, video, info, times, region) if times else []
    texts = {}
    for i, r in zip(owner, results):
        if r["text"] and (not texts.get(i) or texts[i][-1] != r["text"]):
            texts.setdefault(i, []).append(r["text"])
    for i, parts in texts.items():
        sub = ("" if lang.startswith(("zh", "ja", "ko")) else " ").join(parts)
        cov, diffs = compare_sub(sub, segs[i]["text"], lang)
        segs[i].update(subtitle=sub, sub_match=None if cov is None else round(cov, 2), sub_diff=diffs)
        flags = [f for f in segs[i].get("flags", []) if f != "与字幕不符"]
        if diffs or (cov is not None and cov < SUB_MATCH_MIN):
            flags.append("与字幕不符")
            hard["mismatches"] += 1
        segs[i]["flags"] = flags
    hard["segments_with_subtitle"] = len(texts)
    return hard


def extractor():
    rel = Path("scripts/extract_keyframes.py")
    cache = CACHE / "video-assistant/video-understanding"
    override = os.getenv("VIDEO_ASSISTANT_KEYFRAMES")
    candidates = [Path(override).expanduser()] if override else []
    candidates += [HERE.parent / "video-understanding" / rel, cache / rel,
                   HOME / ".agents/skills/video-brief/video-understanding" / rel]
    for path in candidates:
        if path.is_file():
            return path
    cache.parent.mkdir(parents=True, exist_ok=True)
    run(["git", "clone", "--depth", "1", VU_REPO, cache],
        env=dict(os.environ, GIT_TERMINAL_PROMPT="0"), timeout=90)
    return cache / rel


def uniform_frames(video, info, dest, start, length):
    frames = dest / "frames"
    frames.mkdir(parents=True, exist_ok=True)
    times = sample_times(length, min(12, max(1, math.ceil(length * 2))), start)
    paths = []
    for i, t in enumerate(times):
        path = frames / f"frame_{i:03d}_{t - start:.3f}s.jpg"
        grab(video, t, path, info)
        paths.append(path)
    overview = dest / "overview_01.jpg"
    stack(paths, [f"{t - start:.3f}s" for t in times], overview, cols=min(3, len(paths)), cell=(528, 400))
    return dict(overviews=[str(overview)], keyframe_count=len(paths))


def keyframes(video, out, info, chunk_min, tmp, warnings):
    duration = info["video"] or info["duration"]
    chunk = chunk_min * 60
    n = max(1, math.ceil(duration / chunk))
    parts = []
    root = out / "frames"
    # Never mix frames left by an earlier run or let an extractor clean an existing directory.
    if (root / "part01").exists():
        root = root / STATUS["run_id"]
    try:
        script = extractor()
    except (OSError, RuntimeError) as exc:
        warnings.append(f"关键帧工具不可用，使用 FFmpeg 均匀抽帧。{exc}")
        script = None
    for i in range(n):
        start = i * chunk
        length = min(chunk, duration - start)
        dest = root / f"part{i + 1:02d}"
        meta = None
        if script:
            try:
                src = video
                if n > 1:
                    src = tmp / f"chunk{i + 1:02d}.mp4"
                    clip_media(video, src, dict(info, has_audio=False), start, start + length)
                r = run([sys.executable, "-B", script, src, "-o", dest, "--cols", "3", "--sheet-max-cells", "12",
                         "--sheet-width", "1600", "-q", "--json"], timeout=1800)
                result = json.loads(next(line for line in reversed(r.stdout.splitlines()) if line.startswith("{")))
                if not isinstance(result, dict) or not result.get("keyframe_count"):
                    raise ValueError("抽帧工具未返回关键帧")
                if not result.get("overviews") or not all(Path(path).is_file() for path in result["overviews"]):
                    raise ValueError("抽帧工具未生成有效总览")
                meta = result
            except (OSError, RuntimeError, ValueError, StopIteration, TypeError) as exc:
                warnings.append(f"关键帧提取失败，改用 FFmpeg 均匀抽帧。{exc}")
                script = None
        if meta is None:
            if (dest / "frames").exists():
                dest = dest / "fallback"
            meta = uniform_frames(video, info, dest, start, length)
        parts.append({"part": i + 1, "from": clock(start), "to": clock(start + length), "offset_seconds": start,
                      "duration_seconds": length, "overviews": meta["overviews"], "keyframe_count": meta["keyframe_count"],
                      "frames_dir": str(dest / "frames")})
    return parts, "video-understanding" if script else "ffmpeg_fallback"


# ---------------------------------------------------------------- main flows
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


def prepare(args, out, tmp):
    start, end = seconds(args.start), seconds(args.end)
    offset = start or 0.0
    warnings = []
    set_status(out, "meta")
    web = WebSource(args) if args.is_url else None
    catalog = None
    if web:
        meta, catalog = fetch_meta(web)
    else:
        original = Path(args.source)
        meta = dict(title=original.stem, chapters=[], tags=[])
    meta["clip"] = dict(start=clock(offset), end=clock(end) if end is not None else None)
    atomic_json(out / "meta.json", meta)
    step_done(out, "meta")

    set_status(out, "download")
    if web:
        video, info = download(web, tmp, start, end, warnings)
        original_info = info
    else:
        video = original
        info = original_info = probe(video)
        require_media(info)
        if start is not None or end is not None:
            if info["duration"] and offset >= info["duration"]:
                raise ValueError("起点超出媒体时长")
            video = tmp / "video.mp4"
            info = clip_media(original, video, info, start, end)
    require_media(info)
    if video.parent == tmp:
        dest = out / "video.mp4"
        if not web and dest.resolve() == original:
            raise ValueError("裁剪结果会覆盖输入文件，请另选 --out")
        video.replace(dest)
        video = dest
    duration = info.get("video") or info["duration"]
    if info["has_video"] and info["display_height"] < 720:
        warnings.append(f"分辨率只有 {info['display_width']}x{info['display_height']}，小字可能看不清")
    step_done(out, "download")

    set_status(out, "subtitles")
    if not web and original_info["duration"]:
        end = min(end or original_info["duration"], original_info["duration"])
    elif web and end is None and info["duration"]:
        end = offset + info["duration"]
    native = subtitles.collect(out, tmp, video if web else original, original_info["subtitle_streams"],
                               offset, end, run, fetch=web.fetch if web else None, catalog=catalog, lang=args.lang)
    warnings.extend(native["warnings"])
    step_done(out, "subtitles")

    data, segs = {}, []
    lang = args.lang
    if info["has_audio"]:
        set_status(out, "transcribe")
        data = asr(video, tmp / "asr_full.json", meta, lang, audio_stream=info["default_audio_index"])
        if lang == "auto":
            lang = data.get("detected_language") or "auto"
        segs = data["segments"]
        converted = 0
        for s in segs:
            simple = to_simplified(s["text"], lang)
            converted += simple != s["text"]
            s["text"] = simple
            s["flags"] = flags_for(s, lang)
        if converted:
            warnings.append(f"已将 {converted} 段转写自动转成简体")
        write_transcript(out, segs)
    skip = "no_audio" if not info["has_audio"] or data.get("no_audio") else None
    step_done(out, "transcribe", skip)
    revisions = []
    if not skip:
        set_status(out, "review")
        suspicious = [i for i, s in enumerate(segs) if s["flags"]]
        revisions = review(out, video, meta, lang, segs, suspicious, tmp, info)
    step_done(out, "review", skip)

    sheets, parts = [], []
    mode = None
    if info["has_video"]:
        set_status(out, "subtitles_ocr")
        try:
            hard = check_hard_subs(tmp, video, info, segs, lang, args.subtitle_region)
        except (RuntimeError, OSError, ValueError) as exc:
            hard = dict(hard_subs=None, status="error", note=redact(exc), region=args.subtitle_region)
        if hard.get("note"):
            warnings.append(hard["note"])
        if hard.get("mismatches"):
            warnings.append(f"{hard['mismatches']} 段与硬字幕不符，详见 transcript.txt")
        sheets = subtitle_sheets(out, video, info, segs, tmp, hard["region"])
        step_done(out, "subtitles_ocr", "unavailable" if hard["status"] == "unavailable" else None,
                  result=hard["status"])
        set_status(out, "frames")
        make_sheet(tmp, video, info, sample_times(duration, 9), out / "quick.jpg")
        parts, mode = keyframes(video, out, info, args.chunk_min, tmp, warnings)
        step_done(out, "frames")
    else:
        hard = dict(hard_subs=None, status="skipped", reason="audio_only")
        step_done(out, "subtitles_ocr", "audio_only")
        step_done(out, "frames", "audio_only")
    write_transcript(out, segs)
    manifest = {
        "run_id": STATUS["run_id"],
        "stages": STATUS["stages"],
        "meta": str(out / "meta.json"),
        "title": meta.get("title"),
        "uploader": meta.get("uploader"),
        "upload_date": meta.get("upload_date"),
        "source": args.source,
        "playlist_item": args.playlist_item,
        "source_offset": clock(offset),
        "source_offset_seconds": offset,
        "time_note": "字幕和转写相对当前媒体，加上 source_offset_seconds 得原片时间。章节沿用原片时间。",
        "video": str(video),
        "media": info,
        "duration": clock(duration),
        "duration_seconds": duration,
        "resolution": f"{info['display_width']}x{info['display_height']}" if info["has_video"] else None,
        "chapters": meta.get("chapters", []),
        "transcript": str(out / "transcript.txt"),
        "segments": str(out / "segments.json"),
        "language": lang,
        "detected_language": data.get("detected_language"),
        "language_probability": data.get("language_probability"),
        "transcript_model": f"faster-whisper {whisper_model()}, {lang}, CPU int8, {data.get('seconds')}s" if data else None,
        "suspicious_segments": [i for i, s in enumerate(segs) if s.get("flags")],
        "transcript_gaps": transcript_gaps(segs, duration) if not skip else [],
        "revisions": str(out / "revisions.json") if revisions else None,
        "native_subtitles": native,
        "hard_subtitles": hard,
        "subs_sample": str(out / "subs_sample.jpg") if info["has_video"] else None,
        "subs_check": sheets,
        "quick_view": str(out / "quick.jpg") if info["has_video"] else None,
        "frame_parts": parts,
        "keyframes_mode": mode,
        "warnings": warnings,
        "out_dir": str(out),
    }
    path = out / "manifest.json"
    atomic_json(path, manifest)
    set_status(out, "finished", done=True, ok=True, manifest=str(path))
    print(path)


def revisit(args, out, tmp):
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    video = Path(manifest["video"])
    info = probe(video)
    lang = args.lang or manifest.get("detected_language") or manifest.get("language") or "auto"
    if args.cmd != "recheck" and not info["has_video"]:
        raise ValueError("纯音频文件没有可检查的画面")
    if args.cmd == "strips":
        region = args.subtitle_region
        if region == "auto":
            region = manifest.get("hard_subtitles", {}).get("region", "auto")
        times = [seconds(t) for t in args.times.split(",") if t.strip()]
        if not times:
            raise ValueError("请提供至少一个截图时间")
        dest = out / f"subs_at_{time.strftime('%H%M%S')}_{tmp.name[-6:]}.jpg"
        make_sheet(tmp, video, info, times, dest, "full" if region == "auto" else region)
        print(dest)
        return
    segs = json.loads((out / "segments.json").read_text(encoding="utf-8"))
    if args.cmd == "recheck":
        meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
        terms = [t.strip() for t in args.terms.split(",") if t.strip()]
        idx = ([int(x) for x in args.segs.split(",")] if args.segs else
               [i for i, s in enumerate(segs) if s.get("flags")])
        if any(i < 0 or i >= len(segs) for i in idx):
            raise ValueError("段落编号超出范围")
        revisions = review(out, video, meta, lang, segs, idx, tmp, info, terms, append=bool(manifest.get("revisions")))
        if revisions:
            manifest["revisions"] = str(out / "revisions.json")
        for r in revisions[-len(runs_of(idx, segs)):] if idx else []:
            print(f"#{r['segs']} {r['time']} {'采用' if r['adopted'] else '未采用'}: {r['old']}  ->  {r['new']}")
    else:
        hard = check_hard_subs(tmp, video, info, segs, lang, args.subtitle_region)
        manifest["hard_subtitles"] = hard
        manifest["subs_check"] = subtitle_sheets(out, video, info, segs, tmp, hard["region"])
        print(json.dumps(hard, ensure_ascii=False))
    write_transcript(out, segs)
    manifest["suspicious_segments"] = [i for i, s in enumerate(segs) if s.get("flags")]
    atomic_json(out / "manifest.json", manifest)


def parse_args():
    ap = argparse.ArgumentParser()
    revisit_cmd = len(sys.argv) > 1 and sys.argv[1] in {"subs-ocr", "strips", "recheck"}
    ap.add_argument("--subtitle-region", choices=REGIONS, default="auto")
    ap.add_argument("--lang", default=None if revisit_cmd else "auto")
    if revisit_cmd:
        ap.add_argument("cmd")
        ap.add_argument("out")
        if sys.argv[1] == "strips":
            ap.add_argument("--times", required=True)
        elif sys.argv[1] == "recheck":
            ap.add_argument("--terms", default="")
            ap.add_argument("--segs")
    else:
        ap.set_defaults(cmd="prepare")
        ap.add_argument("source")
        ap.add_argument("--start")
        ap.add_argument("--end")
        ap.add_argument("--out")
        ap.add_argument("--chunk-min", type=int, default=10)
        ap.add_argument("--cookies-from-browser")
        ap.add_argument("--proxy")
        ap.add_argument("--playlist-item", type=int)
        ap.add_argument("--resolve-out", action="store_true")
        ap.add_argument("--run-id", type=uuid.UUID, help=argparse.SUPPRESS)
        ap.add_argument("--background", action="store_true", help=argparse.SUPPRESS)
    return ap.parse_args()


def main():
    args = parse_args()
    if args.lang is not None:
        args.lang = args.lang.strip().lower() or "auto"
    if args.cmd == "prepare":
        args.source, args.is_url = normalize_source(args.source)
        start, end = seconds(args.start), seconds(args.end)
        if end is not None and end <= (start or 0):
            raise ValueError("--end 必须大于 --start")
        if args.chunk_min <= 0 or (args.playlist_item is not None and args.playlist_item < 1):
            raise ValueError("--chunk-min 和 --playlist-item 必须为正整数")
        out = (Path(unquote_arg(args.out)).expanduser() if args.out else
               default_out(args.source, args.is_url, start, end, args.playlist_item)).resolve()
        if args.resolve_out:
            print(out)
            return
        out.mkdir(parents=True, exist_ok=True)
    else:
        out = Path(unquote_arg(args.out)).expanduser().resolve(strict=True)

    run_id = (getattr(args, "run_id", None) or uuid.uuid4()).hex
    tmp = out / f"_tmp_{run_id}"
    with locked(out), contextlib.ExitStack() as stack:
        if args.cmd == "prepare":
            if args.background:
                for filename, redirect in (("prepare.log", contextlib.redirect_stdout),
                                           ("prepare.err.log", contextlib.redirect_stderr)):
                    stream = stack.enter_context((out / filename).open("w", encoding="utf-8"))
                    stack.enter_context(redirect(stream))
            STATUS.clear()
            STATUS.update(run_id=run_id, pid=os.getpid(), done=False, ok=None, out_dir=str(out),
                          started=time.strftime("%Y-%m-%d %H:%M:%S"), steps_done=[], stages={})
        tmp.mkdir()
        try:
            if args.cmd != "prepare":
                return revisit(args, out, tmp)
            prepare(args, out, tmp)
        except Exception as exc:
            if args.cmd == "prepare":
                kind, hint = classify(exc) if args.is_url else ("prepare_error", "")
                error = redact(f"{kind} {hint}\n{exc}")
                set_status(out, STATUS.get("step", "init"), done=True, ok=False, error=error, error_type=kind)
                print(error, file=sys.stderr)
                return 1
            raise
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(redact(exc), file=sys.stderr)
        sys.exit(1)
