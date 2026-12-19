#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Local Video & Audio Streaming Preview MCP App Server for Google Antigravity.

Zero third-party Python dependencies (Python 3.9+ stdlib only):
- Stdio JSON-RPC 2.0 MCP server exposing `preview_media_file`, `view_media_file`
  (file-viewer entrypoint), `media_preview_env_status`, and app-only helper tools.
- Embedded loopback-only (`127.0.0.1`, ephemeral port) multi-threaded HTTP/1.1
  streaming server with full RFC 7233 Range (206 Partial Content) support, per-session
  random token auth, strict extension allowlist, and SRT -> WebVTT live subtitle serving.
- Handles arbitrary large local videos (hundreds of MB to multi-GB) with constant
  memory footprint and instant scrubbing, completely bypassing the 10 MiB host
  `antigravity-file://` blob ceiling.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SERVER_NAME = "media-preview-server"
SERVER_VERSION = "0.1.1"
APP_URI = "ui://media-preview/app.html"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

VIDEO_EXTS = {".mp4", ".m4v", ".mov", ".webm", ".mkv", ".ogv"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus"}
ALLOWED_EXTS = VIDEO_EXTS | AUDIO_EXTS

MIME_BY_EXT = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".ogv": "video/ogg",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
}

MAX_LOCAL_FILE_BYTES = 20 * 1024 * 1024 * 1024  # 20 GiB safety cap for local streaming
MAX_BLOB_BYTES = 20 * 1024 * 1024               # 20 MiB decoded cap for base64 fallback
MAX_RECENT_ITEMS = 30
MAX_BLOB_CACHE_ITEMS = 12
STREAM_CHUNK_BYTES = 256 * 1024                 # 256 KiB streaming buffer
SKIP_WALK_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    ".Trash", "Library", ".cache", ".npm", ".pnpm-store", "browser_sandbox",
    "target", "dist", "build", ".next",
}


def log(msg: str) -> None:
    sys.stderr.write(f"[{SERVER_NAME}] {msg}\n")
    sys.stderr.flush()


def human_size(num: int) -> str:
    if num < 1024:
        return f"{num} B"
    if num < 1024 * 1024:
        return f"{num / 1024:.1f} KB"
    if num < 1024 * 1024 * 1024:
        return f"{num / (1024 * 1024):.2f} MB"
    return f"{num / (1024 * 1024 * 1024):.2f} GB"


def format_duration(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0:
        return "--:--"
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def media_kind(ext: str) -> str:
    return "audio" if ext.lower() in AUDIO_EXTS else "video"


def normalize_path_input(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
        text = text[1:-1].strip()
    if text.lower().startswith("file://"):
        parsed = urllib.parse.urlparse(text)
        text = urllib.parse.unquote(parsed.path)
        if platform.system() == "Windows" and len(text) >= 3 and text[0] == "/" and text[2] == ":":
            text = text[1:]
    return os.path.expanduser(text)


def validate_media_path(raw: str) -> Tuple[Optional[str], Optional[str]]:
    norm = normalize_path_input(raw)
    if not norm:
        return None, "文件路径为空。"
    real = os.path.realpath(norm)
    if not os.path.isfile(real):
        return None, f"找不到文件：{norm}"
    ext = Path(real).suffix.lower()
    if ext not in ALLOWED_EXTS:
        return None, f"暂不支持「{ext or '无后缀'}」格式（支持常见视频/音频格式如 .mp4/.mov/.webm/.mp3/.wav）。"
    try:
        st = os.stat(real)
    except OSError as exc:
        return None, f"无法读取文件信息：{exc}"
    if st.st_size <= 0:
        return None, "文件为空（0 字节）。"
    if st.st_size > MAX_LOCAL_FILE_BYTES:
        return None, f"文件过大（{human_size(st.st_size)}），超过 20 GB 安全上限。"
    return real, None


def find_ffprobe() -> Optional[str]:
    for cand in (shutil.which("ffprobe"), "/opt/homebrew/bin/ffprobe", "/usr/local/bin/ffprobe", "/usr/bin/ffprobe"):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def probe_media_metadata(real_path: str) -> Dict[str, Any]:
    ffprobe = find_ffprobe()
    if not ffprobe:
        return {"probed": False}
    try:
        res = subprocess.run(
            [
                ffprobe, "-v", "error",
                "-show_format", "-show_streams",
                "-of", "json", real_path,
            ],
            shell=False,
            capture_output=True,
            text=True,
            timeout=6,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return {"probed": False}
        data = json.loads(res.stdout)
    except Exception:
        return {"probed": False}

    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    v_st = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_st = next((s for s in streams if s.get("codec_type") == "audio"), None)

    duration_s: Optional[float] = None
    try:
        if fmt.get("duration") is not None:
            duration_s = round(float(fmt["duration"]), 3)
    except (ValueError, TypeError):
        pass

    bitrate_kbps: Optional[int] = None
    try:
        if fmt.get("bit_rate") is not None:
            bitrate_kbps = int(round(int(fmt["bit_rate"]) / 1000.0))
    except (ValueError, TypeError):
        pass

    fps: Optional[float] = None
    if v_st:
        raw_rate = v_st.get("avg_frame_rate") or v_st.get("r_frame_rate") or ""
        if "/" in str(raw_rate):
            num_s, den_s = str(raw_rate).split("/", 1)
            try:
                num, den = float(num_s), float(den_s)
                if den > 0 and num > 0:
                    fps = round(num / den, 2)
            except ValueError:
                pass

    meta: Dict[str, Any] = {
        "probed": True,
        "durationS": duration_s,
        "durationLabel": format_duration(duration_s),
        "bitrateKbps": bitrate_kbps,
        "formatName": fmt.get("format_name"),
    }
    if v_st:
        meta["width"] = int(v_st.get("width") or 0) or None
        meta["height"] = int(v_st.get("height") or 0) or None
        meta["videoCodec"] = v_st.get("codec_name")
        meta["pixFmt"] = v_st.get("pix_fmt")
        meta["fps"] = fps
    if a_st:
        meta["audioCodec"] = a_st.get("codec_name")
        meta["sampleRate"] = int(a_st.get("sample_rate") or 0) or None
        meta["channels"] = int(a_st.get("channels") or 0) or None
    return meta


def find_sidecar_subtitle(real_path: str) -> Optional[str]:
    """Find matching .vtt or .srt subtitle in the same folder."""
    p = Path(real_path)
    parent = p.parent
    stem = p.stem
    for ext in (".vtt", ".srt"):
        exact = parent / f"{stem}{ext}"
        if exact.is_file():
            return str(exact)
    # Match sibling subtitle sharing prefix or unique .srt/.vtt in single-video folder
    try:
        entries = list(parent.iterdir())
        subs = sorted(
            [f for f in entries if f.is_file() and f.suffix.lower() in (".srt", ".vtt")],
            key=lambda x: x.name,
        )
        videos = [f for f in entries if f.is_file() and f.suffix.lower() in VIDEO_EXTS]
    except OSError:
        return None
    if not subs:
        return None
    # Prefer longest common underscore-prefix match (ignoring generic single-word prefixes)
    stem_parts = [tok for tok in stem.split("_") if tok]
    if len(stem_parts) >= 2:
        prefix2 = f"{stem_parts[0]}_{stem_parts[1]}"
        for f in subs:
            if f.stem.startswith(prefix2):
                return str(f)
    prefix1 = stem_parts[0] if stem_parts else ""
    if prefix1 and len(prefix1) >= 2 and prefix1.lower() not in {"demo", "test", "video", "clip", "final", "output"}:
        for f in subs:
            if f.stem.startswith(prefix1):
                return str(f)
    if len(subs) == 1 and len(videos) <= 1:
        return str(subs[0])
    return None


def subtitle_to_vtt(sub_path: str) -> str:
    raw = Path(sub_path).read_bytes()
    if len(raw) > 5 * 1024 * 1024:
        raise ValueError("字幕文件超过 5 MB 上限。")
    text: Optional[str] = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("utf-8", errors="replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if Path(sub_path).suffix.lower() == ".vtt" and text.startswith("WEBVTT"):
        return text + "\n"
    # Convert SRT timestamps 00:01:02,345 --> 00:01:05,678 to WebVTT 00:01:02.345 --> 00:01:05.678
    converted = re.sub(
        r"(\d{1,2}:\d{2}:\d{2}),(\d{3})(\s*-->\s*)(\d{1,2}:\d{2}:\d{2}),(\d{3})",
        r"\1.\2\3\4.\5",
        text,
    )
    return "WEBVTT\n\n" + converted + "\n"


def parse_range_header(header: Optional[str], total_size: int) -> Tuple[str, int, int]:
    """Parse HTTP Range header.

    Returns ("full", 0, total_size - 1), ("partial", start, end), or ("invalid", 0, 0).
    """
    if not header:
        return ("full", 0, total_size - 1)
    h = header.strip()
    if not h.lower().startswith("bytes="):
        return ("full", 0, total_size - 1)
    spec = h[6:].strip()
    if "," in spec:
        # Take first range for single-range media streaming
        spec = spec.split(",", 1)[0].strip()
    if "-" not in spec:
        return ("invalid", 0, 0)
    start_s, end_s = spec.split("-", 1)
    start_s, end_s = start_s.strip(), end_s.strip()
    try:
        if start_s == "":
            # Suffix range: bytes=-500
            if not end_s:
                return ("invalid", 0, 0)
            suffix = int(end_s)
            if suffix <= 0:
                return ("invalid", 0, 0)
            start = max(0, total_size - suffix)
            end = total_size - 1
        else:
            start = int(start_s)
            if start < 0 or start >= total_size:
                return ("invalid", 0, 0)
            if end_s == "":
                end = total_size - 1
            else:
                end = min(int(end_s), total_size - 1)
            if end < start:
                return ("invalid", 0, 0)
    except ValueError:
        return ("invalid", 0, 0)
    return ("partial", start, end)


# ---------------------------------------------------------------------------
# Media Registry & Smart Local Locator
# ---------------------------------------------------------------------------
class MediaStore:
    def __init__(self, data_dir: Path, extra_search_dirs: Optional[List[Path]] = None) -> None:
        self.data_dir = data_dir
        self.blob_dir = data_dir / "blobs"
        self.recent_file = data_dir / "recent.json"
        self.blob_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._by_id: Dict[str, Dict[str, Any]] = {}
        self._probe_cache: Dict[Tuple[str, int, int], Dict[str, Any]] = {}
        self._recent: List[Dict[str, Any]] = self._load_recent()
        self._extra_search_dirs = extra_search_dirs or []

    def _load_recent(self) -> List[Dict[str, Any]]:
        if not self.recent_file.is_file():
            return []
        try:
            data = json.loads(self.recent_file.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data[:MAX_RECENT_ITEMS]
        except Exception:
            pass
        return []

    def _save_recent(self) -> None:
        try:
            tmp = self.recent_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._recent[:MAX_RECENT_ITEMS], ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.recent_file)
        except Exception as exc:
            log(f"save_recent failed: {exc}")

    def list_recent(self) -> List[Dict[str, Any]]:
        with self._lock:
            alive = [r for r in self._recent if os.path.isfile(r.get("path", ""))]
            if len(alive) != len(self._recent):
                self._recent = alive
                self._save_recent()
            return list(alive)

    def _record_recent(self, item: Dict[str, Any]) -> None:
        p = item["path"]
        self._recent = [r for r in self._recent if r.get("path") != p]
        self._recent.insert(0, {
            "path": p,
            "name": item["name"],
            "kind": item["kind"],
            "ext": item["ext"],
            "sizeLabel": item["sizeLabel"],
            "durationLabel": item.get("durationLabel", "--:--"),
            "resolution": item.get("resolution"),
            "openedAt": int(time.time()),
        })
        self._recent = self._recent[:MAX_RECENT_ITEMS]
        self._save_recent()

    def get_media(self, media_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            entry = self._by_id.get(media_id)
            if not entry:
                return None
            if not os.path.isfile(entry["path"]):
                return None
            return dict(entry)

    def register_local_path(
        self,
        raw_path: str,
        *,
        stream_base_url: str,
        stream_token: str,
        record_recent: bool = True,
    ) -> Dict[str, Any]:
        real_path, err = validate_media_path(raw_path)
        if err or not real_path:
            return {"ok": False, "error": err or "路径校验失败。", "recent": self.list_recent()}

        st = os.stat(real_path)
        ext = Path(real_path).suffix.lower()
        kind = media_kind(ext)
        media_id = hashlib.sha256(f"{real_path}:{st.st_mtime_ns}:{st.st_size}".encode("utf-8")).hexdigest()[:20]

        probe_key = (real_path, st.st_mtime_ns, st.st_size)
        with self._lock:
            meta = self._probe_cache.get(probe_key)
        if meta is None:
            meta = probe_media_metadata(real_path)
            with self._lock:
                self._probe_cache[probe_key] = meta

        sub_path = find_sidecar_subtitle(real_path)
        resolution = None
        if meta.get("width") and meta.get("height"):
            resolution = f"{meta['width']}×{meta['height']}"

        token_q = urllib.parse.quote(stream_token, safe="")
        stream_url = f"{stream_base_url}/stream/{media_id}?t={token_q}"
        subtitle_url = f"{stream_base_url}/subtitle/{media_id}?t={token_q}" if sub_path else None

        entry = {
            "mediaId": media_id,
            "name": Path(real_path).name,
            "path": real_path,
            "ext": ext,
            "kind": kind,
            "mime": MIME_BY_EXT.get(ext, "application/octet-stream"),
            "size": st.st_size,
            "sizeLabel": human_size(st.st_size),
            "streamUrl": stream_url,
            "subtitlePath": sub_path,
            "subtitleName": Path(sub_path).name if sub_path else None,
            "subtitleUrl": subtitle_url,
            "resolution": resolution,
            "durationS": meta.get("durationS"),
            "durationLabel": meta.get("durationLabel", "--:--"),
            "fps": meta.get("fps"),
            "videoCodec": meta.get("videoCodec"),
            "audioCodec": meta.get("audioCodec"),
            "sampleRate": meta.get("sampleRate"),
            "channels": meta.get("channels"),
            "bitrateKbps": meta.get("bitrateKbps"),
            "probed": bool(meta.get("probed")),
        }

        with self._lock:
            self._by_id[media_id] = entry
            if record_recent:
                self._record_recent(entry)

        public_media = {k: v for k, v in entry.items() if k != "subtitlePath"}
        return {"ok": True, "media": public_media, "recent": self.list_recent()}

    def register_blob(
        self,
        name: str,
        blob_b64: str,
        *,
        stream_base_url: str,
        stream_token: str,
    ) -> Dict[str, Any]:
        safe_name = os.path.basename((name or "").strip())
        ext = Path(safe_name).suffix.lower()
        if ext not in ALLOWED_EXTS:
            return {"ok": False, "error": f"暂不支持「{ext or '无后缀'}」格式。", "recent": self.list_recent()}
        if len(blob_b64) > int(MAX_BLOB_BYTES * 1.4):
            return {"ok": False, "error": "内联媒体数据超过 20 MB 上限，请改用本地路径流式打开。", "recent": self.list_recent()}
        try:
            raw = base64.b64decode(blob_b64, validate=False)
        except Exception as exc:
            return {"ok": False, "error": f"解码媒体内容失败：{exc}", "recent": self.list_recent()}
        if not raw or len(raw) > MAX_BLOB_BYTES:
            return {"ok": False, "error": "解码后文件为空或超过 20 MB 限制。", "recent": self.list_recent()}

        digest = hashlib.sha256(raw).hexdigest()[:16]
        dst = self.blob_dir / f"{digest}_{safe_name}"
        if not dst.is_file():
            dst.write_bytes(raw)
        self._prune_blobs()
        return self.register_local_path(
            str(dst),
            stream_base_url=stream_base_url,
            stream_token=stream_token,
            record_recent=False,
        )

    def _prune_blobs(self) -> None:
        try:
            files = sorted(
                [p for p in self.blob_dir.iterdir() if p.is_file()],
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for old in files[MAX_BLOB_CACHE_ITEMS:]:
                old.unlink(missing_ok=True)
        except OSError:
            pass

    def locate_by_filename(self, filename: str) -> List[Dict[str, Any]]:
        """Locate local media file(s) matching exact basename cleanly and quickly."""
        base = os.path.basename((filename or "").strip())
        if not base or base != filename.strip():
            return []
        ext = Path(base).suffix.lower()
        if ext not in ALLOWED_EXTS:
            return []

        found_paths: Dict[str, float] = {}

        def _consider(candidate: str) -> None:
            real = os.path.realpath(candidate)
            if real in found_paths:
                return
            # Ignore internal temporary sandboxes or trash unless already in recent
            parts = set(Path(real).parts)
            if ".Trash" in parts or "browser_sandbox" in parts:
                return
            try:
                st = os.stat(real)
                if os.path.isfile(real) and st.st_size > 0:
                    found_paths[real] = st.st_mtime
            except OSError:
                pass

        # 1. Recent history first
        for r in self.list_recent():
            if os.path.basename(r.get("path", "")) == base:
                _consider(r["path"])

        # 2. Fast bounded walk of common local media roots
        home = Path.home()
        search_roots: List[Tuple[Path, int]] = [
            (home / "Downloads", 3),
            (home / "Desktop", 2),
            (home / "Movies", 3),
            (home / "Videos", 3),
            (home / "Music", 3),
            (home / "Documents", 4),
        ]
        for extra in self._extra_search_dirs:
            search_roots.insert(0, (extra, 4))

        env_extra = os.environ.get("MEDIA_PREVIEW_SEARCH_DIRS", "").strip()
        if env_extra:
            for item in env_extra.split(os.pathsep):
                if item.strip():
                    search_roots.insert(0, (Path(os.path.expanduser(item.strip())), 4))

        for root, max_depth in search_roots:
            if not root.is_dir():
                continue
            root_str = str(root)
            root_depth = root_str.rstrip(os.sep).count(os.sep)
            try:
                for cur, dirs, files in os.walk(root_str):
                    depth = cur.rstrip(os.sep).count(os.sep) - root_depth
                    dirs[:] = [d for d in dirs if d not in SKIP_WALK_DIRS and not d.startswith(".")]
                    if base in files:
                        _consider(os.path.join(cur, base))
                    if depth >= max_depth:
                        dirs[:] = []
            except OSError:
                continue

        # 3. macOS Spotlight exact-filename fallback (millisecond lookup across ~/)
        if not found_paths and platform.system() == "Darwin":
            mdfind = shutil.which("mdfind") or "/usr/bin/mdfind"
            if os.path.isfile(mdfind) and os.access(mdfind, os.X_OK):
                escaped = base.replace("\\", "\\\\").replace('"', '\\"')
                query = f'kMDItemFSName == "{escaped}"'
                try:
                    res = subprocess.run(
                        [mdfind, "-onlyin", str(home), query],
                        shell=False,
                        capture_output=True,
                        text=True,
                        timeout=3,
                    )
                    if res.returncode == 0:
                        for line in res.stdout.splitlines():
                            line = line.strip()
                            if line and os.path.basename(line) == base:
                                _consider(line)
                except Exception:
                    pass

        ordered = sorted(found_paths.items(), key=lambda kv: kv[1], reverse=True)[:10]
        out: List[Dict[str, Any]] = []
        for path_str, mtime in ordered:
            try:
                sz = os.path.getsize(path_str)
            except OSError:
                continue
            out.append({
                "path": path_str,
                "name": base,
                "parent": str(Path(path_str).parent),
                "sizeLabel": human_size(sz),
                "mtime": int(mtime),
            })
        return out


# ---------------------------------------------------------------------------
# Loopback-only HTTP Range 206 Streaming Server
# ---------------------------------------------------------------------------
class MediaHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, store: MediaStore, token: str) -> None:
        self.store = store
        self.stream_token = token
        super().__init__(("127.0.0.1", 0), MediaStreamHandler)


class MediaStreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Silence per-range HTTP access noise on stderr
        pass

    def _send_cors_common(self, cache_control: str = "private, no-store") -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Range, Content-Type")
        self.send_header("Access-Control-Expose-Headers", "Accept-Ranges, Content-Range, Content-Length, Content-Type")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", cache_control)

    def _send_simple(self, status: int, body: bytes, content_type: str = "text/plain; charset=utf-8") -> None:
        try:
            self.send_response(status)
            self._send_cors_common()
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            pass

    def do_OPTIONS(self) -> None:
        try:
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_cors_common()
            self.send_header("Content-Length", "0")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            pass

    def do_HEAD(self) -> None:
        self._handle_request(head_only=True)

    def do_GET(self) -> None:
        self._handle_request(head_only=False)

    def _handle_request(self, head_only: bool) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/health":
            self._send_simple(200, b'{"ok":true}', "application/json; charset=utf-8")
            return

        qs = urllib.parse.parse_qs(parsed.query)
        got_token = (qs.get("t") or [""])[0]
        srv: MediaHTTPServer = self.server  # type: ignore[assignment]
        if not got_token or not hmac.compare_digest(got_token, srv.stream_token):
            self._send_simple(403, b"Forbidden")
            return

        if path.startswith("/subtitle/"):
            media_id = path[len("/subtitle/"):].strip("/")
            entry = srv.store.get_media(media_id)
            if not entry or not entry.get("subtitlePath") or not os.path.isfile(entry["subtitlePath"]):
                self._send_simple(404, b"Subtitle not found")
                return
            try:
                vtt = subtitle_to_vtt(entry["subtitlePath"]).encode("utf-8")
            except Exception as exc:
                self._send_simple(500, f"Subtitle error: {exc}".encode("utf-8"))
                return
            self._send_simple(200, vtt, "text/vtt; charset=utf-8")
            return

        if path.startswith("/stream/"):
            media_id = path[len("/stream/"):].strip("/")
            entry = srv.store.get_media(media_id)
            if not entry:
                self._send_simple(404, b"Media not found")
                return
            real_path = entry["path"]
            try:
                total_size = os.path.getsize(real_path)
            except OSError:
                self._send_simple(404, b"Media unavailable")
                return
            if total_size <= 0:
                self._send_simple(404, b"Media empty")
                return

            mode, start, end = parse_range_header(self.headers.get("Range"), total_size)
            if mode == "invalid":
                try:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self._send_cors_common()
                    self.send_header("Content-Range", f"bytes */{total_size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return

            length = end - start + 1
            try:
                if mode == "partial":
                    self.send_response(HTTPStatus.PARTIAL_CONTENT)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
                else:
                    self.send_response(HTTPStatus.OK)
                self._send_cors_common(cache_control="private, no-cache")
                self.send_header("Content-Type", entry["mime"])
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(length))
                self.end_headers()

                if head_only:
                    return

                remaining = length
                with open(real_path, "rb") as fp:
                    if start > 0:
                        fp.seek(start)
                    while remaining > 0:
                        chunk = fp.read(min(STREAM_CHUNK_BYTES, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
                # Normal when user scrubs quickly and browser aborts previous range request
                pass
            return

        self._send_simple(404, b"Not found")


# ---------------------------------------------------------------------------
# MCP Protocol Server
# ---------------------------------------------------------------------------
class MediaPreviewMCPServer:
    def __init__(self, data_dir: Path, html_path: Path, extra_search_dirs: Optional[List[Path]] = None) -> None:
        self.data_dir = data_dir
        self.html_path = html_path
        self.store = MediaStore(data_dir, extra_search_dirs=extra_search_dirs)
        self._write_lock = threading.Lock()
        self.stream_token = secrets.token_urlsafe(24)
        self.http_server = MediaHTTPServer(self.store, self.stream_token)
        self.http_port = int(self.http_server.server_address[1])
        self.stream_base_url = f"http://127.0.0.1:{self.http_port}"
        self._http_thread = threading.Thread(
            target=self.http_server.serve_forever,
            name="media-preview-http",
            daemon=True,
        )
        self._http_thread.start()

    def close(self) -> None:
        try:
            self.http_server.shutdown()
            self.http_server.server_close()
        except Exception:
            pass

    def _csp_meta(self) -> Dict[str, Any]:
        origins = [
            f"http://127.0.0.1:{self.http_port}",
            f"http://localhost:{self.http_port}",
        ]
        return {
            "ui": {
                "prefersBorder": False,
                "csp": {
                    "connectDomains": origins,
                    "resourceDomains": origins,
                    "frameDomains": [],
                    "baseUriDomains": [],
                },
            }
        }

    def _env_status(self) -> Dict[str, Any]:
        ffprobe = find_ffprobe()
        return {
            "platform": platform.system(),
            "python": platform.python_version(),
            "streamPort": self.http_port,
            "ffprobe": ffprobe,
            "recentCount": len(self.store.list_recent()),
            "supportedVideo": sorted(VIDEO_EXTS),
            "supportedAudio": sorted(AUDIO_EXTS),
        }

    def _tool_defs(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "preview_media_file",
                "title": "预览本地视频或音频",
                "description": (
                    "在 Antigravity 右侧辅助栏中流式播放本地视频与音频（支持 .mp4/.mov/.m4v/.webm/.mkv/.mp3/.wav/.m4a/.flac），"
                    "支持大体积文件任意拖动进度条、倍速、逐帧查看与外挂字幕，不受 10 MB 上限限制。"
                    "不传 path 时打开启动面板。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "要播放的本地视频或音频绝对路径（支持 file:// URI）。留空则打开启动面板。",
                        }
                    },
                    "additionalProperties": False,
                },
                "_meta": {
                    "ui": {"resourceUri": APP_URI},
                    "com.google.antigravity/ui": {
                        "entrypoints": [
                            {"type": "aux_pane", "title": "视频预览", "hideFloatingComposer": True},
                            {"type": "global", "title": "视频预览"},
                        ]
                    },
                },
            },
            {
                "name": "view_media_file",
                "title": "视频预览",
                "description": (
                    "Custom file viewer entrypoint invoked directly by Antigravity when clicking "
                    "a local video or audio file link (.mp4/.mov/.m4v/.webm/.mkv/.mp3/.wav/.m4a/.flac)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "file": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "resourceUri": {"type": "string"},
                            },
                            "required": ["name", "resourceUri"],
                        }
                    },
                    "additionalProperties": True,
                },
                "_meta": {
                    "ui": {"resourceUri": APP_URI},
                    "com.google.antigravity/ui": {
                        "entrypoints": [
                            {
                                "type": "file",
                                "title": "视频预览",
                                "extensions": sorted(ALLOWED_EXTS),
                            }
                        ]
                    },
                },
            },
            {
                "name": "media_preview_env_status",
                "title": "检查视频预览环境",
                "description": "检查本地流式播放服务端口、ffprobe 元数据探测状态以及支持的音视频格式。",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            # App-only tools (invisible to the model)
            {
                "name": "app_open_path",
                "title": "Open Local Media Path",
                "description": "App-only: validate and register a local video/audio path for Range streaming.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                    "additionalProperties": False,
                },
                "_meta": {"ui": {"visibility": ["app"]}},
            },
            {
                "name": "app_resolve_host_file",
                "title": "Resolve Clicked Host Media File",
                "description": "App-only: locate a clicked filename on disk to stream without 10 MiB blob limits.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "resourceUri": {"type": "string"},
                    },
                    "required": ["name"],
                    "additionalProperties": True,
                },
                "_meta": {"ui": {"visibility": ["app"]}},
            },
            {
                "name": "app_open_blob",
                "title": "Open Host Media Blob Fallback",
                "description": "App-only: cache and stream a <=20 MiB base64 media blob when file cannot be located on disk.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "blobBase64": {"type": "string"},
                    },
                    "required": ["name", "blobBase64"],
                    "additionalProperties": False,
                },
                "_meta": {"ui": {"visibility": ["app"]}},
            },
            {
                "name": "app_list_recent",
                "title": "List Recent Media",
                "description": "App-only: list recently played local media files and server status.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
                "_meta": {"ui": {"visibility": ["app"]}},
            },
            {
                "name": "app_open_external",
                "title": "Open With Default Player",
                "description": "App-only: open the active media file with the OS default media player.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"mediaId": {"type": "string"}},
                    "required": ["mediaId"],
                    "additionalProperties": False,
                },
                "_meta": {"ui": {"visibility": ["app"]}},
            },
            {
                "name": "app_reveal_in_finder",
                "title": "Reveal Media In File Manager",
                "description": "App-only: highlight the active media file in Finder / File Explorer.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"mediaId": {"type": "string"}},
                    "required": ["mediaId"],
                    "additionalProperties": False,
                },
                "_meta": {"ui": {"visibility": ["app"]}},
            },
            {
                "name": "app_open_native_dialog",
                "title": "Open Native Media File Picker",
                "description": "App-only: open native OS file picker dialog (macOS) to select a local video or audio file.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
                "_meta": {"ui": {"visibility": ["app"]}},
            },
        ]

    @staticmethod
    def _ok_result(text: str, structured: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "content": [{"type": "text", "text": text}],
            "structuredContent": structured,
            "isError": False,
        }

    @staticmethod
    def _err_result(text: str, structured: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        res: Dict[str, Any] = {
            "content": [{"type": "text", "text": text}],
            "isError": True,
        }
        if structured is not None:
            res["structuredContent"] = structured
        return res

    def _resolve_file_payload(self, file_obj: Dict[str, Any]) -> Dict[str, Any]:
        fname = str(file_obj.get("name") or "").strip()
        furi = str(file_obj.get("resourceUri") or file_obj.get("uri") or "").strip()
        direct_path = str(file_obj.get("path") or file_obj.get("filePath") or "").strip()

        # 1. Direct path or file:// URI if host ever supplies one
        for cand in (direct_path, furi if furi.lower().startswith("file://") else ""):
            if cand:
                res = self.store.register_local_path(
                    cand, stream_base_url=self.stream_base_url, stream_token=self.stream_token
                )
                if res.get("ok"):
                    return {**res, "file": {"name": fname, "resourceUri": furi}, "candidates": [], "env": self._env_status()}

        # 2. Fast exact-filename local locator (zero 10 MiB blob ceiling!)
        candidates = self.store.locate_by_filename(fname) if fname else []
        if candidates:
            best = candidates[0]["path"]
            res = self.store.register_local_path(
                best, stream_base_url=self.stream_base_url, stream_token=self.stream_token
            )
            if res.get("ok"):
                return {
                    **res,
                    "file": {"name": fname, "resourceUri": furi},
                    "candidates": candidates,
                    "env": self._env_status(),
                }

        # 3. Not located on disk -> tell UI to try <=10 MiB host blob fallback or Finder picker
        return {
            "ok": True,
            "media": None,
            "file": {"name": fname, "resourceUri": furi},
            "candidates": [],
            "needsBlobFallback": True,
            "recent": self.store.list_recent(),
            "env": self._env_status(),
        }

    def _call_tool(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if name == "preview_media_file":
            raw_path = str(args.get("path") or "").strip()
            if not raw_path:
                env = self._env_status()
                recent = self.store.list_recent()
                return self._ok_result(
                    f"已打开视频与音频本地预览面板（流式端口 127.0.0.1:{self.http_port}，最近播放 {len(recent)} 条）。",
                    {"ok": True, "media": None, "recent": recent, "env": env},
                )
            res = self.store.register_local_path(
                raw_path, stream_base_url=self.stream_base_url, stream_token=self.stream_token
            )
            res["env"] = self._env_status()
            if not res.get("ok"):
                return self._ok_result(f"无法打开媒体：{res.get('error')}", res)
            m = res["media"]
            info_bits = [m["sizeLabel"]]
            if m.get("durationLabel") and m["durationLabel"] != "--:--":
                info_bits.append(m["durationLabel"])
            if m.get("resolution"):
                info_bits.append(m["resolution"])
            return self._ok_result(
                f"已在右侧栏加载「{m['name']}」（{' / '.join(info_bits)}，支持流式拖动）。",
                res,
            )

        if name == "view_media_file":
            file_obj = args.get("file") or {}
            payload = self._resolve_file_payload(file_obj)
            fname = file_obj.get("name") or "媒体文件"
            if payload.get("media"):
                m = payload["media"]
                return self._ok_result(f"已在右侧栏流式打开「{m['name']}」（{m['sizeLabel']}）。", payload)
            return self._ok_result(f"正在打开「{fname}」…", payload)

        if name == "media_preview_env_status":
            env = self._env_status()
            lines = [
                f"平台：{env['platform']} | Python {env['python']}",
                f"本地流式服务：http://127.0.0.1:{env['streamPort']}（仅本机回环 + 会话随机令牌）",
                f"媒体信息探测 (ffprobe)：{env['ffprobe'] or '未检测到（不影响播放，仅不显示编码细节）'}",
                f"最近播放记录：{env['recentCount']} 条",
                f"支持视频：{', '.join(env['supportedVideo'])}",
                f"支持音频：{', '.join(env['supportedAudio'])}",
            ]
            return self._ok_result("\n".join(lines), env)

        if name == "app_open_path":
            raw_path = str(args.get("path") or "").strip()
            res = self.store.register_local_path(
                raw_path, stream_base_url=self.stream_base_url, stream_token=self.stream_token
            )
            res["env"] = self._env_status()
            return self._ok_result("ok" if res.get("ok") else res.get("error", "error"), res)

        if name == "app_resolve_host_file":
            payload = self._resolve_file_payload(args)
            return self._ok_result("resolved", payload)

        if name == "app_open_blob":
            res = self.store.register_blob(
                str(args.get("name") or ""),
                str(args.get("blobBase64") or ""),
                stream_base_url=self.stream_base_url,
                stream_token=self.stream_token,
            )
            res["env"] = self._env_status()
            return self._ok_result("ok" if res.get("ok") else res.get("error", "error"), res)

        if name == "app_list_recent":
            return self._ok_result(
                "recent list",
                {"ok": True, "recent": self.store.list_recent(), "env": self._env_status()},
            )

        if name == "app_open_external":
            entry = self.store.get_media(str(args.get("mediaId") or ""))
            if not entry:
                return self._err_result("媒体记录已失效。", {"ok": False, "error": "媒体记录已失效。"})
            real_path, err = validate_media_path(entry["path"])
            if err or not real_path:
                return self._err_result(err or "路径校验失败。", {"ok": False, "error": err})
            try:
                sysname = platform.system()
                if sysname == "Darwin":
                    subprocess.Popen(["open", real_path], shell=False)
                elif sysname == "Windows":
                    os.startfile(real_path)  # type: ignore[attr-defined]
                else:
                    subprocess.Popen(["xdg-open", real_path], shell=False)
                return self._ok_result("已用系统默认播放器打开。", {"ok": True})
            except Exception as exc:
                return self._err_result(f"打开失败：{exc}", {"ok": False, "error": str(exc)})

        if name == "app_reveal_in_finder":
            entry = self.store.get_media(str(args.get("mediaId") or ""))
            if not entry:
                return self._err_result("媒体记录已失效。", {"ok": False, "error": "媒体记录已失效。"})
            real_path, err = validate_media_path(entry["path"])
            if err or not real_path:
                return self._err_result(err or "路径校验失败。", {"ok": False, "error": err})
            try:
                sysname = platform.system()
                if sysname == "Darwin":
                    subprocess.Popen(["open", "-R", real_path], shell=False)
                elif sysname == "Windows":
                    subprocess.Popen(["explorer", "/select,", real_path], shell=False)
                else:
                    subprocess.Popen(["xdg-open", str(Path(real_path).parent)], shell=False)
                return self._ok_result("已在文件管理器中定位。", {"ok": True})
            except Exception as exc:
                return self._err_result(f"定位失败：{exc}", {"ok": False, "error": str(exc)})

        if name == "app_open_native_dialog":
            if platform.system() != "Darwin":
                return self._ok_result(
                    "picker unsupported",
                    {"ok": False, "error": "当前系统暂不支持弹窗选文件，请直接粘贴本地绝对路径。"},
                )
            exts_lit = ",".join(f'"{e.lstrip(".")}"' for e in sorted(ALLOWED_EXTS))
            script = f'POSIX path of (choose file with prompt "选择要预览的本地视频或音频文件" of type {{{exts_lit}}})'
            try:
                res = subprocess.run(
                    ["osascript", "-e", script],
                    shell=False,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                if res.returncode != 0 or not res.stdout.strip():
                    return self._ok_result("cancelled", {"ok": False, "cancelled": True})
                return self._ok_result("selected", {"ok": True, "path": res.stdout.strip()})
            except Exception as exc:
                return self._ok_result("picker error", {"ok": False, "error": f"无法打开文件选择器：{exc}"})

        return self._err_result(f"未知工具：{name}")

    def handle_request(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        method = msg.get("method", "")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        if msg_id is None:
            return None

        try:
            if method == "initialize":
                req_ver = params.get("protocolVersion")
                proto = req_ver if req_ver in SUPPORTED_PROTOCOL_VERSIONS else "2025-06-18"
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "protocolVersion": proto,
                        "capabilities": {
                            "tools": {"listChanged": False},
                            "resources": {"subscribe": False, "listChanged": False},
                        },
                        "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                    },
                }

            if method == "ping":
                return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

            if method == "tools/list":
                return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": self._tool_defs()}}

            if method == "tools/call":
                result = self._call_tool(params.get("name", ""), params.get("arguments") or {})
                return {"jsonrpc": "2.0", "id": msg_id, "result": result}

            if method == "resources/list":
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "resources": [
                            {
                                "uri": APP_URI,
                                "name": "视频与音频本地预览器",
                                "description": "Streaming local video & audio player UI with HTTP 206 Range seeking.",
                                "mimeType": "text/html;profile=mcp-app",
                                "_meta": self._csp_meta(),
                            }
                        ]
                    },
                }

            if method == "resources/read":
                uri = params.get("uri", "")
                if uri != APP_URI:
                    return {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "error": {"code": -32002, "message": f"Resource not found: {uri}"},
                    }
                if not self.html_path.is_file():
                    return {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "error": {"code": -32002, "message": f"App HTML missing: {self.html_path}"},
                    }
                html = self.html_path.read_text(encoding="utf-8")
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "contents": [
                            {
                                "uri": APP_URI,
                                "mimeType": "text/html;profile=mcp-app",
                                "text": html,
                                "_meta": self._csp_meta(),
                            }
                        ]
                    },
                }

            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        except Exception as exc:
            log(f"Unhandled error in {method}: {exc}")
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32603, "message": str(exc)},
            }

    def send(self, payload: Dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False)
        with self._write_lock:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    def serve_forever(self) -> None:
        try:
            for raw_line in sys.stdin:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError as exc:
                    log(f"Invalid JSON: {exc}")
                    continue
                if not isinstance(msg, dict):
                    continue
                resp = self.handle_request(msg)
                if resp is not None:
                    self.send(resp)
        finally:
            self.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Local Streaming Video & Audio Preview MCP App Server")
    parser.add_argument(
        "--data-dir",
        default=str(Path.home() / ".cache" / "media-preview-plugin"),
        help="Persistent directory for recent history and small blob cache",
    )
    parser.add_argument(
        "--html-path",
        default=str(Path(__file__).resolve().parent.parent / "ui" / "app.html"),
        help="Path to the bundled single-file MCP App HTML",
    )
    args = parser.parse_args()
    data_dir = Path(os.path.expanduser(args.data_dir))
    html_path = Path(os.path.expanduser(args.html_path))
    data_dir.mkdir(parents=True, exist_ok=True)
    server = MediaPreviewMCPServer(data_dir=data_dir, html_path=html_path)
    server.serve_forever()


if __name__ == "__main__":
    main()
