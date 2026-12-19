#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Automated test suite for media-preview MCP App server."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SERVER_SCRIPT = ROOT_DIR / "server" / "media_preview_server.py"
APP_HTML = ROOT_DIR / "ui" / "app.html"

sys.path.insert(0, str(ROOT_DIR / "server"))
import media_preview_server as srv  # noqa: E402


class TestPureHelpers(unittest.TestCase):
    def test_parse_range_header_cases(self) -> None:
        self.assertEqual(srv.parse_range_header(None, 1000), ("full", 0, 999))
        self.assertEqual(srv.parse_range_header("bytes=0-99", 1000), ("partial", 0, 99))
        self.assertEqual(srv.parse_range_header("bytes=500-", 1000), ("partial", 500, 999))
        self.assertEqual(srv.parse_range_header("bytes=-200", 1000), ("partial", 800, 999))
        self.assertEqual(srv.parse_range_header("bytes=-5000", 1000), ("partial", 0, 999))
        self.assertEqual(srv.parse_range_header("bytes=0-99999", 1000), ("partial", 0, 999))
        self.assertEqual(srv.parse_range_header("bytes=1000-1001", 1000), ("invalid", 0, 0))
        self.assertEqual(srv.parse_range_header("bytes=500-400", 1000), ("invalid", 0, 0))
        self.assertEqual(srv.parse_range_header("bytes=-0", 1000), ("invalid", 0, 0))
        self.assertEqual(srv.parse_range_header("bytes=abc-def", 1000), ("invalid", 0, 0))

    def test_subtitle_srt_to_vtt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srt = Path(td) / "demo.srt"
            srt.write_text(
                "1\r\n00:00:01,250 --> 00:00:03,500\r\n第一句字幕\r\n\r\n"
                "2\r\n00:01:02,005 --> 00:01:05,999\r\n第二句字幕\r\n",
                encoding="utf-8-sig",
            )
            vtt = srv.subtitle_to_vtt(str(srt))
            self.assertTrue(vtt.startswith("WEBVTT\n\n"))
            self.assertIn("00:00:01.250 --> 00:00:03.500", vtt)
            self.assertIn("00:01:02.005 --> 00:01:05.999", vtt)
            self.assertIn("第一句字幕", vtt)

    def test_validate_media_path_rejects_bad_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad_ext = Path(td) / "notes.txt"
            bad_ext.write_text("hello", encoding="utf-8")
            p, err = srv.validate_media_path(str(bad_ext))
            self.assertIsNone(p)
            self.assertIn("暂不支持", err or "")

            empty_mp4 = Path(td) / "empty.mp4"
            empty_mp4.write_bytes(b"")
            p2, err2 = srv.validate_media_path(str(empty_mp4))
            self.assertIsNone(p2)
            self.assertIn("空", err2 or "")

            p3, err3 = srv.validate_media_path(str(Path(td) / "missing.mp4"))
            self.assertIsNone(p3)
            self.assertIn("找不到", err3 or "")


class TestHTTPStreamingAndStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.media_dir = self.base / "media"
        self.media_dir.mkdir()
        self.data_dir = self.base / "data"
        self.data_dir.mkdir()

        # Build a 2 MiB deterministic binary fixture pretending to be an MP4
        self.sample_mp4 = self.media_dir / "sample_clip_demo.mp4"
        chunk = bytes((i % 251 for i in range(65536)))
        self.sample_bytes = chunk * 32  # 2,097,152 bytes (2 MiB)
        self.sample_mp4.write_bytes(self.sample_bytes)

        self.sample_srt = self.media_dir / "sample_clip_demo.srt"
        self.sample_srt.write_text(
            "1\n00:00:00,500 --> 00:00:02,000\n测试字幕\n",
            encoding="utf-8",
        )

        self.server = srv.MediaPreviewMCPServer(
            data_dir=self.data_dir,
            html_path=APP_HTML,
            extra_search_dirs=[self.media_dir],
        )

    def tearDown(self) -> None:
        self.server.close()
        self.tmp.cleanup()

    def test_http_range_auth_and_subtitle(self) -> None:
        # 1. Health endpoint works without token
        with urllib.request.urlopen(f"{self.server.stream_base_url}/health") as r:
            self.assertEqual(r.status, 200)
            self.assertEqual(json.loads(r.read().decode()), {"ok": True})

        # 2. Register sample MP4
        res = self.server.store.register_local_path(
            str(self.sample_mp4),
            stream_base_url=self.server.stream_base_url,
            stream_token=self.server.stream_token,
        )
        self.assertTrue(res["ok"])
        media = res["media"]
        self.assertEqual(media["kind"], "video")
        self.assertEqual(media["mime"], "video/mp4")
        self.assertIsNotNone(media["subtitleUrl"])

        # 3. Missing or wrong token returns 403
        no_tok = media["streamUrl"].split("?")[0]
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(no_tok)
        self.assertEqual(ctx.exception.code, 403)

        bad_tok = f"{no_tok}?t=wrongtoken"
        with self.assertRaises(urllib.error.HTTPError) as ctx2:
            urllib.request.urlopen(bad_tok)
        self.assertEqual(ctx2.exception.code, 403)

        # 4. Unknown media ID returns 404
        unknown = f"{self.server.stream_base_url}/stream/nonexistent?t={self.server.stream_token}"
        with self.assertRaises(urllib.error.HTTPError) as ctx3:
            urllib.request.urlopen(unknown)
        self.assertEqual(ctx3.exception.code, 404)

        # 5. HEAD returns Accept-Ranges and full Content-Length
        head_req = urllib.request.Request(media["streamUrl"], method="HEAD")
        with urllib.request.urlopen(head_req) as hr:
            self.assertEqual(hr.status, 200)
            self.assertEqual(hr.headers.get("Accept-Ranges"), "bytes")
            self.assertEqual(int(hr.headers.get("Content-Length", "0")), len(self.sample_bytes))

        # 6. Deep Range request returns 206 Partial Content with exact bytes
        start, end = 1_500_000, 1_565_535
        range_req = urllib.request.Request(media["streamUrl"], headers={"Range": f"bytes={start}-{end}"})
        with urllib.request.urlopen(range_req) as rr:
            self.assertEqual(rr.status, 206)
            self.assertEqual(
                rr.headers.get("Content-Range"),
                f"bytes {start}-{end}/{len(self.sample_bytes)}",
            )
            body = rr.read()
            self.assertEqual(len(body), end - start + 1)
            self.assertEqual(body, self.sample_bytes[start : end + 1])

        # 7. Out-of-bounds Range returns 416
        oob_req = urllib.request.Request(media["streamUrl"], headers={"Range": "bytes=99999999-"})
        with self.assertRaises(urllib.error.HTTPError) as ctx4:
            urllib.request.urlopen(oob_req)
        self.assertEqual(ctx4.exception.code, 416)

        # 8. Sidecar SRT served as WebVTT
        with urllib.request.urlopen(media["subtitleUrl"]) as sr:
            self.assertEqual(sr.status, 200)
            self.assertIn("text/vtt", sr.headers.get("Content-Type", ""))
            vtt_text = sr.read().decode("utf-8")
            self.assertTrue(vtt_text.startswith("WEBVTT"))
            self.assertIn("测试字幕", vtt_text)

    def test_view_media_file_resolves_local_and_blob_fallback(self) -> None:
        # Local exact-name hit
        res = self.server._call_tool(
            "view_media_file",
            {"file": {"name": "sample_clip_demo.mp4", "resourceUri": "antigravity-file://opaque-1"}},
        )
        sc = res["structuredContent"]
        self.assertTrue(sc["ok"])
        self.assertIsNotNone(sc["media"])
        self.assertEqual(sc["media"]["path"], os.path.realpath(str(self.sample_mp4)))
        self.assertFalse(sc.get("needsBlobFallback", False))

        # Missing file triggers blob fallback flag
        res2 = self.server._call_tool(
            "view_media_file",
            {"file": {"name": "definitely_nonexistent_xyz_999.mp4", "resourceUri": "antigravity-file://opaque-2"}},
        )
        sc2 = res2["structuredContent"]
        self.assertIsNone(sc2["media"])
        self.assertTrue(sc2["needsBlobFallback"])

        # Blob fallback registers and streams cleanly
        blob_b64 = base64.b64encode(b"FAKE_AUDIO_PAYLOAD_123456").decode("ascii")
        res3 = self.server._call_tool("app_open_blob", {"name": "clip.mp3", "blobBase64": blob_b64})
        sc3 = res3["structuredContent"]
        self.assertTrue(sc3["ok"])
        self.assertEqual(sc3["media"]["kind"], "audio")
        with urllib.request.urlopen(sc3["media"]["streamUrl"]) as r3:
            self.assertEqual(r3.read(), b"FAKE_AUDIO_PAYLOAD_123456")


class TestStdioMCPProtocol(unittest.TestCase):
    def test_stdio_lifecycle(self) -> None:
        self.assertTrue(APP_HTML.is_file(), f"Missing bundled {APP_HTML}")
        with tempfile.TemporaryDirectory() as td:
            media_dir = Path(td) / "media"
            media_dir.mkdir()
            mp4 = media_dir / "proto_check.mp4"
            mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 4096)

            env = dict(os.environ)
            env["MEDIA_PREVIEW_SEARCH_DIRS"] = str(media_dir)
            proc = subprocess.Popen(
                [sys.executable, str(SERVER_SCRIPT), "--data-dir", td, "--html-path", str(APP_HTML)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            assert proc.stdin and proc.stdout
            try:
                def rpc(msg_id: int, method: str, params: dict | None = None) -> dict:
                    req = {"jsonrpc": "2.0", "id": msg_id, "method": method}
                    if params is not None:
                        req["params"] = params
                    proc.stdin.write(json.dumps(req) + "\n")
                    proc.stdin.flush()
                    line = proc.stdout.readline()
                    self.assertTrue(line, "Server closed stdout unexpectedly")
                    return json.loads(line)

                init = rpc(1, "initialize", {"protocolVersion": "2025-11-25"})
                self.assertEqual(init["result"]["serverInfo"]["name"], "media-preview-server")

                tools_resp = rpc(2, "tools/list")
                tools = {t["name"]: t for t in tools_resp["result"]["tools"]}
                self.assertIn("preview_media_file", tools)
                self.assertIn("view_media_file", tools)
                self.assertIn("media_preview_env_status", tools)
                file_eps = tools["view_media_file"]["_meta"]["com.google.antigravity/ui"]["entrypoints"]
                self.assertEqual(file_eps[0]["type"], "file")
                self.assertIn(".mp4", file_eps[0]["extensions"])
                self.assertEqual(tools["app_open_path"]["_meta"]["ui"]["visibility"], ["app"])

                res_list = rpc(3, "resources/list")
                res_entry = res_list["result"]["resources"][0]
                self.assertEqual(res_entry["uri"], "ui://media-preview/app.html")
                self.assertEqual(res_entry["mimeType"], "text/html;profile=mcp-app")
                csp = res_entry["_meta"]["ui"]["csp"]
                self.assertEqual(len(csp["resourceDomains"]), 2)
                self.assertTrue(csp["resourceDomains"][0].startswith("http://127.0.0.1:"))

                res_read = rpc(4, "resources/read", {"uri": "ui://media-preview/app.html"})
                html_text = res_read["result"]["contents"][0]["text"]
                self.assertIn("<!doctype html>", html_text.lower())

                call_view = rpc(
                    5,
                    "tools/call",
                    {
                        "name": "view_media_file",
                        "arguments": {"file": {"name": "proto_check.mp4", "resourceUri": "antigravity-file://id-99"}},
                    },
                )
                sc = call_view["result"]["structuredContent"]
                self.assertTrue(sc["ok"])
                self.assertEqual(sc["media"]["name"], "proto_check.mp4")

                # Stream live bytes from the running subprocess HTTP loopback server
                req = urllib.request.Request(sc["media"]["streamUrl"], headers={"Range": "bytes=0-11"})
                with urllib.request.urlopen(req) as hr:
                    self.assertEqual(hr.status, 206)
                    self.assertEqual(hr.read(), b"\x00\x00\x00\x18ftypmp42")
            finally:
                if proc.stdin:
                    proc.stdin.close()
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()
                proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
