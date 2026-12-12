"""Read original subtitle tracks and convert their timestamps to the prepared clip once."""
import html
import json
import re
from pathlib import Path

BITMAP = {"hdmv_pgs_subtitle", "dvd_subtitle", "xsub", "dvb_subtitle"}
STAMP = r"(?:\d+:)?\d{1,2}:\d{2}(?:[,.]\d+)?"
TIMING = re.compile(rf"^\s*({STAMP})\s*-->\s*({STAMP})")
SIDECAR = re.compile(r"(?:\.([\w-]+))?\.(srt|ass|vtt)$", re.I)


def timestamp(value):
    seconds = 0.0
    for part in value.replace(",", ".").split(":"):
        seconds = seconds * 60 + float(part)
    return seconds


def clean(text):
    text = re.sub(r"\{[^{}]*\}|<[^>]*>", "", text)
    text = re.sub(r"\\[Nnh]", " ", text)
    return " ".join(html.unescape(text).split())


def parse_ass(lines):
    fields = "layer start end style name marginl marginr marginv effect text".split()
    events = False
    for line in lines:
        name, _, payload = line.strip().partition(":")
        if name.startswith("["):
            events = name.lower() == "[events]"
        elif events and name.lower() == "format":
            fields = [field.strip().lower() for field in payload.split(",")]
        elif name.lower() == "dialogue":
            row = dict(zip(fields, payload.split(",", len(fields) - 1)))
            try:
                yield timestamp(row["start"]), timestamp(row["end"]), row["text"]
            except (KeyError, ValueError):
                continue


def parse_blocks(lines):
    i = 0
    while i < len(lines):
        match = TIMING.match(lines[i])
        i += 1
        if not match:
            continue
        body = []
        while i < len(lines) and lines[i].strip() and not TIMING.match(lines[i]):
            body.append(lines[i])
            i += 1
        yield timestamp(match[1]), timestamp(match[2]), " ".join(body)


def parse_subtitles(path, clip_start=0.0, clip_end=None):
    path = Path(path)
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("gb18030", errors="replace")
    parser = parse_ass if path.suffix.lower() == ".ass" else parse_blocks
    cues = []
    for start, end, body in parser(text.splitlines()):
        start = max(start, clip_start)
        if clip_end is not None:
            end = min(end, clip_end)
        body = clean(body)
        if body and start < end:
            cues.append(dict(start=round(start - clip_start, 6), end=round(end - clip_start, 6), text=body))
    return cues


def sidecars(media):
    for file in sorted(media.parent.iterdir()):
        prefix = len(media.stem)
        if file == media or file.name[:prefix].casefold() != media.stem.casefold():
            continue
        match = SIDECAR.fullmatch(file.name[prefix:])
        if match and file.is_file():
            yield file, match[1]


def platform_files(tmp, fetch, catalog, lang, warnings):
    # yt-dlp prefers manual tracks for the same language. Avoid requesting hundreds
    # of translated auto captions when an original track is available.
    manual = set(catalog.get("manual", []))
    auto = set(catalog.get("auto", []))
    languages = manual | {k for k in auto if k.endswith("-orig") or k in {lang, "en", "zh", "zh-Hans"}}
    if auto and not languages.intersection(auto - manual):
        languages.update(sorted(auto - manual)[:1])
    languages.discard("live_chat")
    options = ["--skip-download", "--write-subs", "--write-auto-subs",
               "--sub-format", "vtt/srt/ass/best", "--convert-subs", "srt",
               "-o", tmp / "platform.%(ext)s"]
    if languages:
        options += ["--sub-langs", ",".join(re.escape(k) for k in sorted(languages))]
    try:
        fetch(options, timeout=300)
    except (OSError, RuntimeError) as exc:
        warnings.append(f"平台字幕下载失败，保留已取得的字幕。{exc}")
    seen = set()
    for path in sorted(tmp.glob("platform.*.*"), key=lambda p: p.suffix != ".srt"):
        code = path.name[len("platform."):-len(path.suffix)]
        if path.suffix not in (".vtt", ".srt", ".ass") or code in seen:
            continue
        seen.add(code)
        yield path, code, False if code in manual else True if code in auto else None


def collect(out, tmp, media, streams, start, end, run, *, fetch=None, catalog=None, lang="auto"):
    """Local embedded and sidecar inputs use source time. Downloaded media is already clipped."""
    tracks, warnings, bitmaps = [], [], []

    def add(path, source, language, *, relative=False, **metadata):
        try:
            cues = parse_subtitles(path, 0 if relative else start,
                                   end - start if relative and end is not None else end)
        except (OSError, ValueError) as exc:
            warnings.append(f"字幕读取失败 {path.name} {exc}")
            return
        tracks.append(dict(source=source, language=language, cue_count=len(cues), cues=cues, **metadata))

    if fetch is None:
        for path, code in sidecars(media):
            add(path, "sidecar", code, filename=path.name)
    elif catalog is None or any(catalog.values()):
        for path, code, auto in platform_files(tmp, fetch, catalog or {}, lang, warnings):
            add(path, "platform", code, auto_generated=auto)

    for stream in streams:
        if stream["is_bitmap"]:
            bitmaps.append(stream)
            continue
        index = stream["index"]
        path = tmp / f"embedded-{index}.srt"
        try:
            run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", media,
                 "-map", f"0:{index}", "-f", "srt", path], timeout=180)
        except (OSError, RuntimeError) as exc:
            warnings.append(f"内嵌字幕轨 {index} 提取失败。{exc}")
            continue
        add(path, "embedded", stream.get("language"), relative=fetch is not None,
            index=index, title=stream.get("title"), codec_name=stream["codec_name"])

    txt, structured = out / "subtitles.txt", out / "subtitles.json"
    lines = []
    for track in tracks:
        lines.append(f"[{track['source']} {track['language'] or 'und'}]")
        lines.extend(f"[{c['start']:.3f} - {c['end']:.3f}] {c['text']}" for c in track["cues"])
    txt.write_text("\n".join(lines), encoding="utf-8")
    structured.write_text(json.dumps(dict(tracks=tracks, bitmap_subtitles=bitmaps),
                                     ensure_ascii=False, indent=1), encoding="utf-8")
    return dict(txt=str(txt), json=str(structured), cue_count=sum(t["cue_count"] for t in tracks),
                tracks=[{k: v for k, v in t.items() if k != "cues"} for t in tracks],
                bitmap_subtitles=bitmaps, warnings=warnings)
