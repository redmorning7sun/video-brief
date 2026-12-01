"""Read burned-in subtitles at given times. Runs inside the OCR venv (rapidocr_onnxruntime).

  python ocr_subs.py <video> <times.json> <out.json>

times.json is a list of seconds. The video is decoded once at 2 fps (bottom band only, where
hard subtitles sit); the frame nearest each time is OCR'd. A band that has not changed since
the last OCR reuses that result. Only centred, large-font lines are kept: subtitles are big and
centred, while UI text, code and watermarks are usually small or off-centre.
"""
import json
import subprocess
import sys

import numpy as np
from rapidocr_onnxruntime import RapidOCR

FPS = 2
BAND_TOP, BAND_HEIGHT = 0.78, 0.20
OUT_W = 800
MIN_SCORE = 0.6


def main():
    video, times_path, out_path = sys.argv[1:4]
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height", "-of", "csv=p=0", video], capture_output=True, text=True)
    w, h = (int(v) for v in probe.stdout.strip().split(",")[:2])
    band_h = int(h * BAND_HEIGHT)
    # Subtitles are centred, so only the middle 60% of the width is read (faster, less UI noise).
    crop_w = int(w * 0.6) // 2 * 2
    out_h = int(round(band_h * OUT_W / crop_w / 2)) * 2
    with open(times_path, encoding="utf-8") as fh:
        times = json.load(fh)
    wanted = {}
    for k, t in enumerate(times):
        wanted.setdefault(int(round(t * FPS)), []).append(k)

    engine = RapidOCR()
    results = [dict(t=round(t, 2), text="", score=0.0) for t in times]
    proc = subprocess.Popen(["ffmpeg", "-v", "error", "-i", video, "-an", "-vf",
                             f"fps={FPS},crop={crop_w}:{band_h}:{(w - crop_w) // 2}:{int(h * BAND_TOP)},"
                             f"scale={OUT_W}:{out_h}",
                             "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
    size = OUT_W * out_h * 3
    last_img, last_res = None, None
    idx = 0
    last_needed = max(wanted) if wanted else -1
    while idx <= last_needed:
        buf = proc.stdout.read(size)
        if len(buf) < size:
            break
        if idx in wanted:
            img = np.frombuffer(buf, dtype=np.uint8).reshape(out_h, OUT_W, 3)
            if last_img is not None and np.abs(img.astype(np.int16) - last_img).mean() < 2.0:
                res = last_res
            else:
                found, _ = engine(img)
                boxes = []
                for box, text, score in found or []:
                    xs, ys = [p[0] for p in box], [p[1] for p in box]
                    boxes.append(((min(xs) + max(xs)) / 2, min(ys), max(ys) - min(ys), text.strip(), float(score)))
                tallest = max((b[2] for b in boxes), default=0)
                keep = [b for b in boxes if b[4] >= MIN_SCORE and len(b[3]) >= 2
                        and abs(b[0] - OUT_W / 2) < OUT_W * 0.3
                        and b[2] >= 0.7 * tallest and b[2] >= out_h * 0.12]
                keep.sort(key=lambda b: b[1])
                res = ("".join(b[3] for b in keep), round(min((b[4] for b in keep), default=0.0), 3))
                last_img, last_res = img.astype(np.int16), res
            for k in wanted[idx]:
                results[k].update(text=res[0], score=res[1])
        idx += 1
    proc.stdout.close()
    proc.kill()
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
