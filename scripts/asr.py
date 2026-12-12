"""CPU transcription worker. Window times and returned segments use the media timeline."""
import argparse
import json
import math
import os
import re
import subprocess
import time
from pathlib import Path

SR = 16000


def load_settings():
    """Read simple KEY=value files as data, never execute them or override the environment."""
    config = Path.home() / ".config"
    home = os.getenv("VIDEO_ASSISTANT_HOME")
    roots = ([Path(home).expanduser()] if home else []) + [config / "video-assistant", config / "watch"]
    for root in roots:
        try:
            lines = (root / ".env").read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError):
            continue
        for line in lines:
            key, sep, value = line.strip().removeprefix("export ").partition("=")
            key = key.strip()
            if not sep or not re.fullmatch(r"(?:VIDEO_ASSISTANT_|WATCH_)\w+|HF_ENDPOINT|HF_HUB_OFFLINE", key):
                continue
            value = value.strip()
            if value.startswith(("'", '"')) and value.rfind(value[0]) > 0:
                value = value[1:value.rfind(value[0])]
            else:
                value = re.split(r"\s+#", value, 1)[0].rstrip()
            os.environ.setdefault(key, value)


def whisper_model():
    return os.getenv("VIDEO_ASSISTANT_WHISPER_MODEL") or os.getenv("WATCH_WHISPERX_MODEL") or "small"


def load_audio(path, stream=None, window=None):
    cmd = ["ffmpeg", "-nostdin", "-v", "error"]
    if window is not None:
        start, end = map(float, window)
        if not (0 <= start < end and math.isfinite(end)):
            raise ValueError("Invalid ASR window")
        cmd += ["-ss", str(start), "-t", str(end - start)]
    # An explicit index is the global stream index from ffprobe, not an audio ordinal.
    selector = "0:a:0" if stream is None else f"0:{stream}"
    cmd += ["-i", str(path), "-map", selector, "-vn", "-sn", "-dn",
            "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"]
    result = subprocess.run(cmd, capture_output=True, timeout=1800 if window is None else 180)
    if result.returncode:
        error = result.stderr.decode("utf-8", "replace").lower()
        if "matches no streams" in error or "does not contain any stream" in error:
            return b""
        raise RuntimeError(f"FFmpeg audio decoding failed (exit {result.returncode})")
    return result.stdout


def transcribe(model, audio, offset, lang, prompt, beam):
    import numpy as np

    language = None if lang in ("", "auto") else lang.replace("_", "-").split("-")[0]
    segments, info = model.transcribe(
        np.frombuffer(audio, dtype=np.float32), language=language,
        beam_size=beam, vad_filter=True, condition_on_previous_text=False, initial_prompt=prompt or None)
    return {
        "detected_language": info.language,
        "language_probability": float(info.language_probability),
        "segments": [dict(start=round(offset + s.start, 2), end=round(offset + s.end, 2), text=s.text.strip(),
                          avg_logprob=round(s.avg_logprob, 3), no_speech=round(s.no_speech_prob, 3),
                          compression_ratio=round(s.compression_ratio, 2)) for s in segments],
    }


def main():
    load_settings()
    ap = argparse.ArgumentParser()
    ap.add_argument("media")
    ap.add_argument("out", type=Path)
    ap.add_argument("--model", default=whisper_model())
    ap.add_argument("--lang", default="auto")
    ap.add_argument("--prompt", default="")
    ap.add_argument("--beam", type=int, default=5)
    ap.add_argument("--audio-stream", type=int)
    ap.add_argument("--windows", type=Path)
    args = ap.parse_args()

    t0 = time.monotonic()
    windows = json.loads(args.windows.read_text(encoding="utf-8-sig")) if args.windows else [None]
    results = []
    model = None
    total = 0
    data = dict(detected_language=None, language_probability=None)
    for window in windows:
        audio = load_audio(args.media, args.audio_stream, window)
        result = dict(segments=[], no_audio=not audio)
        if audio:
            if model is None:
                from faster_whisper import WhisperModel
                model = WhisperModel(args.model, device="cpu", compute_type="int8")
            total += len(audio) / (4 * SR)
            result.update(transcribe(model, audio, window[0] if window else 0.0,
                                     args.lang.strip().lower(), args.prompt, args.beam))
            if data["detected_language"] is None:
                data.update(detected_language=result["detected_language"],
                            language_probability=result["language_probability"])
        if args.windows:
            results.append(dict(window=window, **result))
        else:
            data.update(result)
    if args.windows:
        data["windows"] = results
    if not total:
        data["segments"] = []
    data.update(no_audio=not total, model=args.model, seconds=round(time.monotonic() - t0, 1),
                audio_seconds=round(total, 3))
    args.out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
