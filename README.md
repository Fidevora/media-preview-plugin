# Video & Audio Local Preview

[![License: MIT](https://img.shields.io/badge/License-MIT-D96B27.svg)](LICENSE)
[![Release](https://img.shields.io/badge/Release-v0.1.1-2E6B30.svg)](https://github.com/Fidevora/media-preview-plugin/releases/tag/v0.1.1)
[![MCP App](https://img.shields.io/badge/Protocol-MCP%20Apps-634E40.svg)](https://antigravity.google/docs/mcp-apps)
[![Zero Python Deps](https://img.shields.io/badge/Python%20Deps-0%20(stdlib%20only)-2B5B84.svg)](#quick-install)

A lightweight, **local-first, privacy-first** plugin for **Google Antigravity** (built on the official MCP Apps protocol) that lets you click and stream local **video and audio files** directly inside the side pane — **with no 10 MB size limit and instant Range scrubbing**.

**100% local · Zero uploads · Zero telemetry · Loopback-only HTTP 206 streaming · Zero third-party Python dependencies.**

[简体中文文档 (README.zh-CN.md)](README.zh-CN.md) · [Watch Full MP4 Demo (17s)](https://github.com/Fidevora/media-preview-plugin/releases/download/v0.1.1/media-preview-demo.mp4) · Sister plugin: [Office & HTML Local Preview](https://github.com/Fidevora/office-preview-plugin)

---

## Live Demo

> Recorded using the real bundled `ui/app.html` frontend and real `media_preview_server.py` HTTP 206 Range streaming backend on clean sample files (including a 12.8 MB 1080p MP4) in a simulated workspace shell.

![Video & Audio Local Preview Demo](assets/demo.gif)

---

## Why This Plugin?

By default, clicking `.mp4`, `.mov`, or `.mp3` links in Antigravity either shows an unsupported binary notice or runs into the host's 10 MiB direct file-read ceiling, making it impossible to preview rendered videos directly in the side pane.

**Video & Audio Local Preview** registers native Antigravity `file`, `aux_pane`, and `global` entrypoints backed by an embedded pure-Python HTTP/1.1 `206 Partial Content` (RFC 7233 `Range`) loopback server:

- **Direct in-chat click preview with zero 10 MB ceiling**:
  - **Video**: `.mp4` · `.m4v` · `.mov` · `.webm` · `.mkv` · `.ogv`
  - **Audio**: `.mp3` · `.wav` · `.m4a` · `.aac` · `.flac` · `.ogg` · `.opus`
  - When you click a local media link in chat, the server locates the file on disk (recent history → common folders → macOS Spotlight exact-name fallback) and streams directly over `127.0.0.1` — bypassing the 10 MiB `antigravity-file://` blob ceiling so 500 MB and multi-GB files open immediately with ~256 KiB streaming memory.
  - If multiple folders share the same filename, a compact switcher bar lets you jump between candidates in one click.
  - Small virtual/sandbox files (≤ 10 MiB) not present on disk automatically fall back to host resource blob streaming.
- **Review-ready playback controls**:
  - Instant timeline scrubbing across arbitrary offsets (`HTTP 206 Partial Content`), plus `±5s` skip (`←`/`→`, hold `Shift` for `±15s`) and **`±1 frame` stepping** (`,` / `.`).
  - Playback speed selector (`0.75x`, `1x`, `1.25x`, `1.5x`, `2x`), loop toggle, mute (`M`), and **Fit / Cover** toggle for vertical `9:16` and horizontal `16:9` videos.
  - **Automatic sidecar `.srt` / `.vtt` subtitle detection** (live SRT → WebVTT conversion). External subtitles default to **off** so videos with burned-in hardsubs never double-render, with a one-click toggle on the bottom deck.
  - Optional **`ffprobe` metadata drawer** (resolution, fps, video/audio codecs, bitrate, sample rate, full path) — works cleanly even without `ffprobe`.
  - One-click **Reveal in Finder** and **Open in Default Player** fallback (handy for codecs not supported by the embedded WebView such as certain HEVC/MKV tracks).
- **Privacy & security by default**:
  - Embedded HTTP server binds strictly to `127.0.0.1` on an ephemeral port (`0`), authenticated on every request with a per-process 192-bit random token checked via constant-time comparison (`hmac.compare_digest`).
  - Streams only explicitly registered SHA-256 media IDs (never accepts arbitrary path query parameters) with strict extension allowlisting and `realpath` verification.
  - CSP (`_meta.ui.csp`) allows only the server's own loopback origin (`http://127.0.0.1:<port>` / `http://localhost:<port>`); `frameDomains` and `baseUriDomains` remain empty.
  - All subprocess invocations use `shell=False` argument arrays; frontend DOM is built with `textContent` only (no `innerHTML`).
  - Automatic light/dark host theme matching.

> **Note on UI Language**: The bundled side-pane toolbar labels are currently in Simplified Chinese while the manifest and docs are bilingual (English / Simplified Chinese).

---

## Screenshots

| Vertical 9:16 + Subtitles (`.mp4`) | Landscape 16:9 + `ffprobe` Drawer | Studio Audio Player (`.mp3`) |
| :---: | :---: | :---: |
| ![Vertical MP4 preview](assets/screenshot-video-vertical.png) | ![Landscape MP4 preview](assets/screenshot-video-landscape.png) | ![Audio preview](assets/screenshot-audio.png) |

---

## Quick Install

No `npm install` or `pip install` is required for end users — the single-file frontend (`ui/app.html`) is pre-bundled and the backend runs on Python 3.9+ stdlib only.

### macOS & Linux

```bash
git clone https://github.com/Fidevora/media-preview-plugin.git
cd media-preview-plugin
chmod +x install.sh
./install.sh
```

Then open **Plugins → Installed** in the Antigravity desktop app to confirm **Video & Audio Local Preview** is enabled. If clicking `.mp4` links does not immediately open the new side-pane viewer, restart the Antigravity desktop app once to refresh its file-handler cache.

### Windows (Manual Copy)

1. Install **Python 3.9+** and ensure it is on `PATH`.
2. Copy `plugin.json`, `mcp_config.json`, `server/`, `ui/`, `skills/`, and `assets/` into `%USERPROFILE%\.gemini\config\plugins\media-preview\`.
3. If your shell provides `python` instead of `python3`, change `"command": "python3"` in `mcp_config.json` to `"command": "python"`.
4. Restart Antigravity.

### Optional: Media Metadata (`ffprobe`)

Playback and Range scrubbing require zero external dependencies. Installing FFmpeg (`ffprobe`) optionally enables codec, bitrate, resolution, and exact FPS readout (used for `±1 frame` stepping):

- **macOS**: `brew install ffmpeg`
- **Ubuntu / Debian**: `sudo apt install ffmpeg`
- **Windows**: `winget install Gyan.FFmpeg`

### Optional: Custom Search Roots

By default, direct-click filename resolution scans recent history, `~/Downloads`, `~/Desktop`, `~/Movies`, `~/Videos`, `~/Music`, `~/Documents`, and falls back to macOS Spotlight (`mdfind`). You can prepend extra directories via `MEDIA_PREVIEW_SEARCH_DIRS` (OS path-list separated) in `mcp_config.json`.

---

## Development & Tests

Only needed if you modify `web/src/` or `server/media_preview_server.py`:

```bash
# Rebuild single-file UI bundle (ui/app.html)
cd web && npm install && npm run build && cd ..

# Run unit, Range-streaming & MCP protocol tests
python3 -m unittest discover -s tests -v

# Strict Antigravity plugin validation
agy plugin validate --strict .
```

## Repository Layout

```text
media-preview-plugin/
├── plugin.json                      # Antigravity plugin manifest
├── mcp_config.json                  # MCP server config (${PLUGIN_ROOT} / ${PLUGIN_DATA})
├── server/media_preview_server.py   # Pure-Python stdlib stdio MCP + HTTP 206 streaming server
├── ui/app.html                      # Pre-bundled single-file MCP App player UI
├── web/                             # Frontend source & esbuild build script
├── skills/media-preview/SKILL.md    # Skill guidance for agent invocations
├── assets/                          # Logo SVG, demo GIF, screenshots & social preview
├── tests/test_server.py             # Unit, HTTP 206 Range, auth & MCP protocol tests
├── install.sh                       # Local installer (~/.gemini/config/plugins/media-preview/)
├── README.zh-CN.md                  # Full Simplified Chinese documentation
└── LICENSE                          # MIT License
```

## Security & Open-Source Notice

This repository contains no personal paths, tokens, credentials, or private data. It is distributed under the [MIT License](LICENSE).
