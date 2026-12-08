#!/usr/bin/env python3
"""Standalone unit test suite for qwen4_media_vision.py (zero external network)."""

from __future__ import annotations

import http.server
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import qwen4_media_vision as qmv  # noqa: E402


class _MockQwen4Handler(http.server.BaseHTTPRequestHandler):
    chat_calls = 0

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        if self.path.endswith("/models"):
            body = json.dumps({"data": [{"id": "qwen4:35b-a3b-q4_K_M"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        req = json.loads(raw.decode("utf-8"))
        type(self).chat_calls += 1
        msg_content = req["messages"][0]["content"]

        if isinstance(msg_content, str):
            # Video timeline text synthesis call
            reply = json.dumps(
                {
                    "summary": "测试视频展示了界面状态切换过程。",
                    "keyEvents": ["初始蓝屏", "切换绿屏"],
                    "ocrHighlights": ["STATUS OK"],
                    "containsSensitiveInfo": False,
                    "sensitiveNote": "",
                },
                ensure_ascii=False,
            )
        else:
            prompt = msg_content[0]["text"]
            if "video-contact-sheet" in prompt:
                reply = json.dumps(
                    {
                        "category": "video-contact-sheet",
                        "summary": "拼接图显示两帧颜色切换。",
                        "keyElements": ["蓝帧", "绿帧"],
                        "ocrText": "#1 00:00.0 #2 00:00.2",
                        "timeline": ["00:00.0 - 蓝色画面", "00:00.2 - 绿色画面"],
                        "containsSensitiveInfo": False,
                        "sensitiveNote": "",
                    },
                    ensure_ascii=False,
                )
            else:
                reply = json.dumps(
                    {
                        "category": "arch-diagram",
                        "summary": "系统测试架构图",
                        "keyElements": ["网关", "推理节点"],
                        "ocrText": "API Gateway -> Qwen4",
                        "containsSensitiveInfo": False,
                        "sensitiveNote": "",
                    },
                    ensure_ascii=False,
                )

        body = json.dumps(
            {"choices": [{"message": {"content": reply}}], "usage": {"total_tokens": 128}},
            ensure_ascii=False,
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Qwen4MediaVisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _MockQwen4Handler.chat_calls = 0
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockQwen4Handler)
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}/v1"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def test_normalize_and_json_repair(self) -> None:
        self.assertEqual(qmv.normalize_base_url("http://172.19.49.159:11435"), "http://172.19.49.159:11435/v1")
        self.assertEqual(
            qmv.normalize_base_url("http://172.19.49.159:11435/v1/chat/completions"),
            "http://172.19.49.159:11435/v1",
        )

        # Missing comma before "ocrText"
        broken = '{"category": "slide-cover", "summary": "章节页", "keyElements": ["03"]\n"ocrText": "03 问题", "containsSensitiveInfo": false, "sensitiveNote": ""}'
        parsed = qmv.parse_vision_json(broken)
        self.assertEqual(parsed["category"], "slide-cover")
        self.assertEqual(parsed["ocrText"], "03 问题")
        self.assertFalse(parsed["parseFallback"])

        # Truncated JSON recovery
        trunc = '{"category": "document", "summary": "报告封面", "ocrText": "未闭合'
        rec = qmv.parse_vision_json(trunc)
        self.assertEqual(rec["category"], "document")
        self.assertEqual(rec["summary"], "报告封面")

    def test_endpoint_check_and_image_cache(self) -> None:
        chk = qmv.check_endpoint(self.base_url, model="qwen4:35b-a3b-q4_K_M")
        self.assertTrue(chk["ok"])
        self.assertTrue(chk["modelFound"])

        pil = qmv._try_import_pil()
        if pil is None:
            self.skipTest("Pillow not installed")
        Image, _, _ = pil

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img_path = root / "sample.png"
            Image.new("RGB", (320, 240), (20, 80, 160)).save(img_path)
            cache_dir = root / "cache"

            before = _MockQwen4Handler.chat_calls
            r1 = qmv.analyze_target(
                img_path,
                endpoint=self.base_url,
                model="qwen4:35b-a3b-q4_K_M",
                api_key="ollama",
                cache_dir=cache_dir,
            )
            self.assertEqual(r1["totalItems"], 1)
            self.assertEqual(r1["cacheHits"], 0)
            self.assertEqual(_MockQwen4Handler.chat_calls, before + 1)

            r2 = qmv.analyze_target(
                img_path,
                endpoint=self.base_url,
                model="qwen4:35b-a3b-q4_K_M",
                api_key="ollama",
                cache_dir=cache_dir,
            )
            self.assertEqual(r2["cacheHits"], 1)
            self.assertEqual(_MockQwen4Handler.chat_calls, before + 1)

            # Custom prompt isolates cache key
            r3 = qmv.analyze_target(
                img_path,
                endpoint=self.base_url,
                model="qwen4:35b-a3b-q4_K_M",
                api_key="ollama",
                cache_dir=cache_dir,
                custom_prompt="只检查是否有箭头",
            )
            self.assertEqual(r3["cacheHits"], 0)
            self.assertEqual(_MockQwen4Handler.chat_calls, before + 2)

    def test_animated_gif_frames_and_contact_sheet_modes(self) -> None:
        pil = qmv._try_import_pil()
        if pil is None:
            self.skipTest("Pillow not installed")
        Image, _, _ = pil

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gif_path = root / "demo.gif"
            f1 = Image.new("RGB", (240, 160), (20, 60, 180))
            f2 = Image.new("RGB", (240, 160), (20, 160, 80))
            f1.save(gif_path, save_all=True, append_images=[f2], duration=200, loop=0)
            cache_dir = root / "cache"
            saved_dir = root / "saved"

            # Mode 1: frames + timeline synthesis
            res_frames = qmv.analyze_target(
                gif_path,
                endpoint=self.base_url,
                model="qwen4:35b-a3b-q4_K_M",
                api_key="ollama",
                cache_dir=cache_dir,
                video_mode="frames",
                max_frames=2,
                save_frames_dir=saved_dir,
            )
            self.assertEqual(res_frames["targetKind"], "video")
            self.assertEqual(res_frames["totalItems"], 1)
            entry = res_frames["items"][0]["entry"]
            self.assertEqual(entry["videoMeta"]["mode"], "frames")
            self.assertEqual(entry["videoMeta"]["sampledFrames"], 2)
            self.assertEqual(len(entry["frames"]), 2)
            self.assertIn("界面状态切换", entry["analysis"]["summary"])
            self.assertEqual(len(list(saved_dir.glob("*.jpg"))), 2)

            # Mode 2: contact-sheet single-call mode
            res_sheet = qmv.analyze_target(
                gif_path,
                endpoint=self.base_url,
                model="qwen4:35b-a3b-q4_K_M",
                api_key="ollama",
                cache_dir=cache_dir,
                video_mode="contact-sheet",
                max_frames=2,
            )
            entry2 = res_sheet["items"][0]["entry"]
            self.assertEqual(entry2["videoMeta"]["mode"], "contact-sheet")
            self.assertEqual(entry2["analysis"]["category"], "video-contact-sheet")

            # Second contact-sheet run hits cache
            res_sheet_cached = qmv.analyze_target(
                gif_path,
                endpoint=self.base_url,
                model="qwen4:35b-a3b-q4_K_M",
                api_key="ollama",
                cache_dir=cache_dir,
                video_mode="contact-sheet",
                max_frames=2,
            )
            self.assertEqual(res_sheet_cached["cacheHits"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
