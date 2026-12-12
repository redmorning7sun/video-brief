"""Read burned-in text with RapidOCR. Geometry helpers have no third-party dependencies."""
import argparse
from contextlib import closing
import json
import math
import subprocess
from pathlib import Path

FPS = 2
REGIONS = ("auto", "top", "middle", "bottom", "full")
BANDS = {"bottom": (0.76, 0.96), "middle": (0.58, 0.80), "top": (0.04, 0.22), "full": (0, 1)}


def video_geometry(stream):
    rotation = next((s["rotation"] for s in stream.get("side_data_list", []) if "rotation" in s),
                    stream.get("tags", {}).get("rotate", 0))
    try:
        angle = round(float(rotation)) % 360
    except (TypeError, ValueError, OverflowError):
        angle = 0
    w, h = int(stream.get("width") or 0), int(stream.get("height") or 0)
    if angle in (90, 270):
        w, h = h, w
    return dict(display_width=w, display_height=h, rotation=angle)


def crop_filter(info, region, width=800, max_height=1600):
    w, h = max(1, info["display_width"]), max(1, info["display_height"])
    top, bottom = BANDS[region]
    cw = w if region == "full" else max(1, round(w * (0.85 if h > w else 0.75)))
    y = min(h - 1, round(h * top))
    ch = max(1, min(h, round(h * bottom)) - y)
    scale = min(width / cw, max_height / ch)
    ow, oh = (max(2, round(size * scale / 2) * 2) for size in (cw, ch))
    return f"crop={cw}:{ch}:{(w - cw) // 2}:{y}:exact=1,scale={ow}:{oh},setsar=1", ow, oh


def probe_video(path, index):
    result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", str(index) if index is not None else "V:0",
                             "-show_streams", "-of", "json", path], capture_output=True, timeout=30)
    if result.returncode:
        raise RuntimeError(f"ffprobe failed (exit {result.returncode})")
    try:
        stream = json.loads(result.stdout)["streams"][0]
        info = video_geometry(stream)
        if stream["codec_type"] != "video" or min(info["display_width"], info["display_height"]) < 1:
            raise ValueError
        return dict(info, video_index=stream["index"])
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        raise RuntimeError("ffprobe returned no valid video dimensions") from exc


def read_text(engine, image):
    height, width = image.shape[:2]
    found, _ = engine(image)
    boxes = []
    for box, text, score in found or []:
        xs, ys = zip(*box)
        if float(score) >= 0.6 and text.strip() and abs((min(xs) + max(xs)) / 2 - width / 2) <= width * 0.44:
            boxes.append((min(ys), max(ys) - min(ys), text.strip(), float(score)))
    tallest = max((b[1] for b in boxes), default=0)
    keep = sorted(b for b in boxes if b[1] >= max(0.55 * tallest, min(0.10 * height, 0.018 * width)))
    return " ".join(b[2] for b in keep), round(min((b[3] for b in keep), default=0), 3)


def decode(video, info, wanted, vf, size):
    last = max(wanted)
    base = ["ffmpeg", "-nostdin", "-v", "error"]
    source = ["-i", video, "-map", f"0:{info['video_index']}", "-an"]
    output = ["-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    # Sparse probes seek directly instead of decoding a long video once per candidate band.
    if last > 60 * FPS and len(wanted) <= 8:
        for idx in sorted(wanted):
            cmd = [*base, "-ss", str(idx / FPS), *source, "-vf", vf, "-frames:v", "1", *output]
            frame = subprocess.run(cmd, capture_output=True, timeout=60)
            if frame.returncode or len(frame.stdout) != size:
                raise RuntimeError(f"FFmpeg could not read OCR sample at {idx / FPS:.2f}s")
            yield idx, frame.stdout
        return

    # round=up keeps even a sub-half-second loop. Stop after the final requested frame.
    cmd = [*base, *source, "-vf", f"fps={FPS}:round=up,{vf}", "-frames:v", str(last + 1), *output]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    try:
        for idx in range(last + 1):
            buf = proc.stdout.read(size)
            if len(buf) != size:
                raise RuntimeError(f"FFmpeg incomplete OCR frame at {idx / FPS:.2f}s ({len(buf)}/{size} bytes)")
            if idx in wanted:
                yield idx, buf
        if proc.wait(timeout=5):
            raise RuntimeError("FFmpeg OCR decoding failed")
    finally:
        proc.stdout.close()
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def recognize(video, info, times, region, engine):
    import numpy as np

    if not times:
        return []
    wanted = {}
    for k, t in enumerate(times):
        if not math.isfinite(t) or t < 0:
            raise ValueError("Invalid OCR timestamp")
        wanted.setdefault(int(t * FPS), []).append(k)
    results = [dict(t=t, text="", score=0.0) for t in times]
    vf, width, height = crop_filter(info, region)
    last_img = None
    with closing(decode(video, info, wanted, vf, width * height * 3)) as frames:
        for idx, buf in frames:
            img = np.frombuffer(buf, dtype=np.uint8).reshape(height, width, 3)
            if last_img is None or np.abs(img - last_img).mean() >= 2:
                text, score = read_text(engine, img)
                last_img = img.astype(np.int16)
            for k in wanted[idx]:
                results[k].update(text=text, score=score)
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("times", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--video-stream", type=int)
    ap.add_argument("--subtitle-region", choices=REGIONS, default="auto")
    args = ap.parse_args()
    times = json.loads(args.times.read_text(encoding="utf-8-sig"))
    info = probe_video(args.video, args.video_stream)
    from rapidocr_onnxruntime import RapidOCR
    engine = RapidOCR()
    region = args.subtitle_region
    if region == "auto":
        # prepare.py supplies eight evenly spaced times. For standalone use bound the selection pass too.
        sample = times if len(times) <= 8 else [times[int((k + 0.5) * len(times) / 8)] for k in range(8)]
        candidates = {band: recognize(args.video, info, sample, band, engine)
                      for band in ("bottom", "middle", "top")}

        def rank(band):
            rows = candidates[band]
            return sum(bool(r["text"]) for r in rows), sum(r["score"] for r in rows)

        region = max(candidates, key=rank)
        results = candidates[region] if times == sample else recognize(args.video, info, times, region, engine)
    else:
        results = recognize(args.video, info, times, region, engine)
    for row in results:
        row["region"] = region
    args.out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
