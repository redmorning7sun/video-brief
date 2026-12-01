"""Speech-to-text with per-segment confidence. Runs inside the WhisperX venv (has faster-whisper).

  python asr.py <media> <out.json> --model small --lang zh --prompt "..." [--windows windows.json]

Without --windows the whole file is transcribed. windows.json is a list of [start, end]
seconds; each window is transcribed on its own and reported with absolute times.
Audio is decoded with ffmpeg first (faster-whisper's own PyAV path fails in this venv).
"""
import argparse
import json
import subprocess
import time

import numpy as np
from faster_whisper import WhisperModel

SR = 16000


def load_audio(path):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def transcribe(model, audio, offset, lang, prompt, beam):
    segs, _ = model.transcribe(audio, language=lang, beam_size=beam, vad_filter=True,
                               condition_on_previous_text=False, initial_prompt=prompt or None)
    return [dict(start=round(offset + s.start, 2), end=round(offset + s.end, 2), text=s.text.strip(),
                 avg_logprob=round(s.avg_logprob, 3), no_speech=round(s.no_speech_prob, 3),
                 compression_ratio=round(s.compression_ratio, 2)) for s in segs]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("media")
    ap.add_argument("out")
    ap.add_argument("--model", default="small")
    ap.add_argument("--lang", default="zh")
    ap.add_argument("--prompt", default="")
    ap.add_argument("--beam", type=int, default=5)
    ap.add_argument("--windows")
    args = ap.parse_args()

    t0 = time.time()
    audio = load_audio(args.media)
    model = WhisperModel(args.model, device="cpu", compute_type="int8")
    if args.windows:
        with open(args.windows, encoding="utf-8") as fh:
            windows = json.load(fh)
        results = []
        for a, b in windows:
            clip = audio[int(a * SR):int(b * SR)]
            results.append(dict(window=[a, b], segments=transcribe(model, clip, a, args.lang, args.prompt, args.beam)))
        data = dict(windows=results)
    else:
        data = dict(segments=transcribe(model, audio, 0.0, args.lang, args.prompt, args.beam))
    data.update(model=args.model, seconds=round(time.time() - t0, 1), audio_seconds=round(len(audio) / SR, 1))
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
