import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import asr  # noqa: E402
import ocr_subs  # noqa: E402
import prepare  # noqa: E402
import subtitles  # noqa: E402


def run_ffmpeg(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], check=True)


def run_prepare_with_stub_asr(argv):
    """Run prepare.main() cleanly offline while preserving real FFmpeg, probing, subtitles, and frames."""
    fake_asr = {
        "detected_language": "en",
        "language_probability": 0.99,
        "segments": [
            {
                "start": 0.0,
                "end": 1.2,
                "text": "hello world",
                "avg_logprob": -0.2,
                "no_speech": 0.05,
                "compression_ratio": 1.1,
            }
        ],
        "no_audio": False,
        "seconds": 0.1,
    }
    with patch.object(prepare, "asr", return_value=fake_asr), patch.object(
        prepare, "extractor", side_effect=RuntimeError("offline test")
    ), patch.object(prepare, "worker_python", return_value=None), patch.object(sys, "argv", ["prepare.py", *argv]):
        return prepare.main()


class PrivacyAndConfigTests(unittest.TestCase):
    def test_public_files_exclude_personal_paths_and_brand_leaks(self):
        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for pattern in ("references/interests.md", "video-understanding/", ".env", "*.local.md", "__pycache__/", ".venv/"):
            self.assertIn(pattern, gitignore)

        for file in SCRIPTS.iterdir():
            if file.suffix in {".py", ".ps1"}:
                content = file.read_text(encoding="utf-8")
                self.assertNotIn("D:\\video-test", content, file.name)
                self.assertNotIn("C:\\Users\\Lenovo", content, file.name)
                self.assertNotIn("Claude", content, file.name)

    def test_env_precedence_and_legacy_worker_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home_dir = root / "home"
            custom_home = root / "va_home"
            cfg_new = home_dir / ".config" / "video-assistant"
            cfg_old = home_dir / ".config" / "watch"
            for d in (custom_home, cfg_new, cfg_old):
                d.mkdir(parents=True, exist_ok=True)
            (custom_home / ".env").write_text('VIDEO_ASSISTANT_WHISPER_MODEL="large-v3"\n', encoding="utf-8")
            (cfg_new / ".env").write_text('VIDEO_ASSISTANT_WHISPER_MODEL="medium"\nVIDEO_ASSISTANT_OUT="~/new"\n', encoding="utf-8")
            (cfg_old / ".env").write_text('WATCH_WHISPERX_MODEL="base"\nVIDEO_ASSISTANT_OUT="~/old"\n', encoding="utf-8")

            legacy_asr = home_dir / ".cache" / "watch" / "whisperx-venv" / "Scripts" / "python.exe"
            legacy_ocr = home_dir / ".cache" / "video-brief" / "ocr-venv" / "Scripts" / "python.exe"
            legacy_asr.parent.mkdir(parents=True, exist_ok=True)
            legacy_ocr.parent.mkdir(parents=True, exist_ok=True)
            legacy_asr.write_bytes(b"")
            legacy_ocr.write_bytes(b"")

            clean_env = {k: v for k, v in os.environ.items() if not k.startswith(("VIDEO_ASSISTANT_", "WATCH_"))}
            clean_env["VIDEO_ASSISTANT_HOME"] = str(custom_home)
            with patch.dict(os.environ, clean_env, clear=True), patch.object(Path, "home", return_value=home_dir):
                asr.load_settings()
                self.assertEqual(os.environ["VIDEO_ASSISTANT_WHISPER_MODEL"], "large-v3")
                self.assertEqual(os.environ["VIDEO_ASSISTANT_OUT"], "~/new")
                self.assertEqual(asr.whisper_model(), "large-v3")

            with patch.object(prepare, "HOME", home_dir), patch.object(prepare, "CACHE", home_dir / ".cache"), patch.dict(
                os.environ, {}, clear=True
            ), patch.object(os, "access", return_value=True):
                self.assertEqual(prepare.worker_python("ASR"), legacy_asr)
                self.assertEqual(prepare.worker_python("OCR"), legacy_ocr)


class SourceAndRedactionTests(unittest.TestCase):
    def test_normalize_source_variants(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "demo video.mp4"
            sample.write_bytes(b"")
            resolved, is_url = prepare.normalize_source(f'"{sample}"')
            self.assertFalse(is_url)
            self.assertEqual(Path(resolved), sample.resolve())

            uri = sample.resolve().as_uri()
            resolved_uri, is_url2 = prepare.normalize_source(uri)
            self.assertFalse(is_url2)
            self.assertEqual(Path(resolved_uri), sample.resolve())

            url, is_web = prepare.normalize_source("'https://www.bilibili.com/video/BV1xx?p=2'")
            self.assertTrue(is_web)
            self.assertIn("p=2", url)

            with self.assertRaises(ValueError):
                prepare.normalize_source("ftp://example.com/a.mp4")

    def test_default_out_prevents_collisions(self):
        a = prepare.default_out("https://example.com/watch?v=AAA", True)
        b = prepare.default_out("https://example.com/watch?v=BBB", True)
        c = prepare.default_out("https://example.com/watch?v=AAA", True, start="1:00", end="2:00")
        d = prepare.default_out("https://example.com/watch?v=AAA", True, playlist_item=2)
        self.assertEqual(len({a, b, c, d}), 4)

    def test_redact_masks_secrets(self):
        text = "https://user:SECRET@example.com/watch?v=BV123&token=TOPSECRET socks5://u:PW@127.0.0.1:7897 password=ABCD"
        safe = prepare.redact(text)
        for secret in ("SECRET", "TOPSECRET", "PW", "ABCD"):
            self.assertNotIn(secret, safe)
        self.assertIn("v=BV123", safe)


class SubtitlesAndOcrGeometryTests(unittest.TestCase):
    def test_parse_ass_vtt_srt_and_clip_alignment(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            ass = d / "sample.zh.ass"
            ass.write_text(
                "[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Dialogue: 0,0:00:01.00,0:00:03.50,Default,,0,0,0,,{\\an8}你好\\N<i>世界</i>\n"
                "Dialogue: 0,0:00:05.00,0:00:06.00,Default,,0,0,0,,超出片段\n",
                encoding="utf-8",
            )
            cues = subtitles.parse_subtitles(ass, clip_start=2.0, clip_end=4.0)
            self.assertEqual(len(cues), 1)
            self.assertEqual(cues[0], {"start": 0.0, "end": 1.5, "text": "你好 世界"})

            vtt = d / "sample.en.vtt"
            vtt.write_text("WEBVTT\n\n00:00:01.200 --> 00:00:02.500\nHello &amp; welcome\n", encoding="utf-16")
            vtt_cues = subtitles.parse_subtitles(vtt, clip_start=1.0, clip_end=2.0)
            self.assertEqual(vtt_cues, [{"start": 0.2, "end": 1.0, "text": "Hello & welcome"}])

    def test_ocr_geometry_portrait_and_rotation(self):
        portrait = ocr_subs.video_geometry({"width": 1920, "height": 1080, "side_data_list": [{"rotation": -90}]})
        self.assertEqual(portrait, {"display_width": 1080, "display_height": 1920, "rotation": 270})
        vf, ow, oh = ocr_subs.crop_filter(portrait, "bottom")
        self.assertIn("crop=918:", vf)  # 85% of 1080
        self.assertGreater(ow, 0)
        self.assertGreater(oh, 0)

        tiny = ocr_subs.video_geometry({"width": 3, "height": 5})
        vf_tiny, tw, th = ocr_subs.crop_filter(tiny, "top")
        self.assertGreaterEqual(tw, 2)
        self.assertGreaterEqual(th, 2)
        self.assertIn("crop=", vf_tiny)


class MediaPipelineTests(unittest.TestCase):
    def test_audio_only_with_cover_art_skips_visual_stages(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            audio = d / "podcast.m4a"
            cover = d / "cover.png"
            out = d / "out"
            run_ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=1.2", "-c:a", "aac", audio)
            run_ffmpeg("-f", "lavfi", "-i", "color=c=blue:s=160x160:d=0.1", "-frames:v", "1", cover)
            m4a_cover = d / "podcast_cover.m4a"
            run_ffmpeg("-i", audio, "-i", cover, "-map", "0:a", "-map", "1:v", "-c", "copy", "-disposition:v:0", "attached_pic", m4a_cover)

            info = prepare.probe(m4a_cover)
            self.assertFalse(info["has_video"])
            self.assertTrue(info["has_audio"])

            self.assertIsNone(run_prepare_with_stub_asr([str(m4a_cover), "--out", str(out)]))
            manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["stages"]["subtitles_ocr"], "skipped (audio_only)")
            self.assertEqual(manifest["stages"]["frames"], "skipped (audio_only)")
            self.assertEqual(manifest["language"], "en")

    def test_silent_short_portrait_gif_extracts_frames_and_skips_asr(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            gif = d / "loop.gif"
            out = d / "out"
            run_ffmpeg("-f", "lavfi", "-i", "testsrc2=s=120x200:r=8:d=0.5", gif)
            info = prepare.probe(gif)
            self.assertTrue(info["has_video"])
            self.assertFalse(info["has_audio"])

            self.assertIsNone(run_prepare_with_stub_asr([str(gif), "--out", str(out)]))
            manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["stages"]["transcribe"], "skipped (no_audio)")
            self.assertEqual(manifest["stages"]["review"], "skipped (no_audio)")
            self.assertEqual(manifest["keyframes_mode"], "ffmpeg_fallback")
            self.assertTrue(Path(manifest["quick_view"]).is_file())
            self.assertGreaterEqual(manifest["frame_parts"][0]["keyframe_count"], 1)

    def test_mkv_embedded_plus_sidecar_subtitles_and_clip_offset(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            srt_in = d / "raw.srt"
            srt_in.write_text("1\n00:00:01,500 --> 00:00:02,500\nEmbedded line\n", encoding="utf-8")
            sidecar = d / "clip_src.en.srt"
            sidecar.write_text("1\n00:00:01,250 --> 00:00:02,200\nSidecar line\n", encoding="utf-8")
            mkv = d / "clip_src.mkv"
            run_ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x120:r=10:d=3", "-f", "lavfi", "-i", "sine=frequency=500:duration=3",
                       "-i", srt_in, "-c:v", "mpeg4", "-c:a", "aac", "-c:s", "srt", mkv)

            out = d / "out"
            self.assertIsNone(run_prepare_with_stub_asr([str(mkv), "--start", "1", "--end", "2.6", "--out", str(out)]))
            manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["source_offset_seconds"], 1.0)
            self.assertEqual(manifest["native_subtitles"]["cue_count"], 2)
            tracks = json.loads((out / "subtitles.json").read_text(encoding="utf-8"))["tracks"]
            self.assertEqual(tracks[0]["source"], "sidecar")
            self.assertEqual(tracks[0]["cues"][0]["start"], 0.25)
            self.assertEqual(tracks[1]["source"], "embedded")
            self.assertEqual(tracks[1]["cues"][0]["start"], 0.5)

    def test_lock_rejects_second_concurrent_writer(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            with prepare.locked(out):
                with self.assertRaises(RuntimeError):
                    with prepare.locked(out):
                        pass

    def test_web_pipeline_proxy_fallback_and_classification(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            out = d / "web_out"
            url = "https://u:PASS@example.com/watch?v=vid1&p=2&token=SECRET"
            argv = ["prepare.py", url, "--playlist-item", "2", "--out", str(out)]
            for err, expected in [
                ("Unsupported URL", "unsupported_url"),
                ("Sign in to confirm", "auth_required"),
                ("Network timed out", "network_error"),
            ]:
                with patch.object(prepare, "run", side_effect=RuntimeError(err)), patch.object(
                    prepare, "proxy_fallback", return_value=None
                ), patch.object(sys, "argv", argv):
                    self.assertEqual(prepare.main(), 1)
                status = json.loads((out / "status.json").read_text(encoding="utf-8"))
                self.assertEqual(status["error_type"], expected)
                self.assertNotIn("PASS", status["error"])
                self.assertNotIn("SECRET", status["error"])

            saved_run = prepare.run
            calls = []

            def fake_run(cmd, *args, **kwargs):
                if Path(cmd[0]).name != "yt-dlp":
                    return saved_run(cmd, *args, **kwargs)
                calls.append(list(map(str, cmd)))
                if "-J" in cmd:
                    return SimpleNamespace(
                        stdout=json.dumps({"entries": [{"title": "Demo", "subtitles": {"en": []}, "webpage_url": url}]})
                    )
                target = Path(cmd[cmd.index("-o") + 1])
                if "--write-subs" in cmd:
                    (target.parent / "platform.en.srt").write_text(
                        "1\n00:00:01,250 --> 00:00:02,000\nWeb sub\n", encoding="utf-8"
                    )
                else:
                    run_ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x120:r=10:d=1.2", "-c:v", "mpeg4", target)
                return SimpleNamespace(returncode=0)

            with patch.object(prepare, "run", side_effect=fake_run), patch.object(
                prepare, "extractor", side_effect=RuntimeError("offline")
            ), patch.object(prepare, "worker_python", return_value=None), patch.object(
                sys, "argv", [*argv, "--start", "1", "--end", "2.2"]
            ):
                self.assertIsNone(prepare.main())
            manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["native_subtitles"]["cue_count"], 1)
            for fname in ("manifest.json", "meta.json", "status.json"):
                text = (out / fname).read_text(encoding="utf-8")
                self.assertNotIn("PASS", text)
                self.assertNotIn("SECRET", text)


if __name__ == "__main__":
    unittest.main()
