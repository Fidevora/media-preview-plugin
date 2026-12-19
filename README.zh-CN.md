# 视频与音频本地流式预览（Video & Audio Local Preview）

[![License: MIT](https://img.shields.io/badge/License-MIT-D96B27.svg)](LICENSE)
[![Release](https://img.shields.io/badge/Release-v0.1.1-2E6B30.svg)](https://github.com/Fidevora/media-preview-plugin/releases/tag/v0.1.1)
[![MCP App](https://img.shields.io/badge/Protocol-MCP%20Apps-634E40.svg)](https://antigravity.google/docs/mcp-apps)
[![零 Python 依赖](https://img.shields.io/badge/Python%20依赖-0%20(仅标准库)-2B5B84.svg)](#快速安装)

一款专为 **Google Antigravity** 打造的**纯本地、隐私优先**右侧栏音视频预览插件（基于官方 MCP Apps 协议）。点击对话中的本地 `.mp4` / `.mov` / `.mp3` / `.wav` 链接即可在右侧辅助栏直接流式播放并任意拖动进度条——**彻底不受 10 MB 体积上限限制**。

**100% 本地运行 · 零上传 · 零遥测 · 仅本机回环 HTTP 206 分段流 · 零第三方 Python 依赖。**

[English Documentation (README.md)](README.md) · [观看高清演示视频 (17s MP4)](https://github.com/Fidevora/media-preview-plugin/releases/download/v0.1.1/media-preview-demo.mp4) · 姊妹插件：[Office 与本地 HTML 预览 (office-preview-plugin)](https://github.com/Fidevora/office-preview-plugin)

---

## 实时演示

> 由真实打包产物 `ui/app.html` 与真实 `media_preview_server.py` HTTP 206 流式后端在仿真工作区中加载干净演示样本（含 12.8 MB 1080p MP4）实机录制。

![视频与音频本地流式预览演示](assets/demo.gif)

---

## 为什么需要这个插件？

在默认情况下，点击对话中的 `.mp4`、`.mov`、`.mp3` 等本地音视频链接会触发不支持二进制文件提示，或受限于宿主 `antigravity-file://` 协议的 **10 MB 直读上限**，百兆乃至 GB 级成片无法直接在右侧栏审片。

**视频与音频本地流式预览**通过纯 Python 标准库内嵌本机回环 HTTP/1.1 `206 Partial Content`（RFC 7233 `Range`）流式服务，同时注册 `file`、`aux_pane` 与 `global` 入口：

- **点击链接即开即拖，无 10 MB 限制**：
  - **视频**：`.mp4` · `.m4v` · `.mov` · `.webm` · `.mkv` · `.ogv`
  - **音频**：`.mp3` · `.wav` · `.m4a` · `.aac` · `.flac` · `.ogg` · `.opus`
  - 点击本地文件链接时，服务端按「最近播放 → 常用本地目录 → macOS Spotlight 精确文件名」自动定位磁盘原文件，并直接走 `127.0.0.1` 分段流式播放——内存占用恒定约 256 KB，500 MB 乃至数 GB 的视频均可毫秒级跳拖。
  - 若多个目录存在同名文件，顶部会自动弹出切换条，一键切换目标文件。
  - 若文件不在磁盘上（如 ≤ 10 MB 的沙盒虚拟文件），自动回退到宿主直读流式缓存，或一键从访达选取。
- **开箱即用的审片控制栏**：
  - 支持任意拖进度条、快退/快进 5 秒（`←` / `→`，按住 `Shift` 为 `±15s`）、**逐帧步进**（`,` / `.`）、`0.75x–2x` 倍速、循环、静音（`M`）以及**画面适应 / 铺满**切换（竖屏 9:16 与横屏 16:9 都能完整适配不裁切底部按钮）。
  - **自动识别同目录 `.srt` / `.vtt` 字幕**并实时转换为 WebVTT；外挂字幕默认保持关闭（避免与成片硬字幕重影），需要对照时可在底栏一键开启。
  - 可选展示 **`ffprobe` 编码参数抽屉**（分辨率、帧率、音视频编码、总码率、采样率、完整路径）；未安装 `ffprobe` 也不影响播放。
  - 支持一键「在访达显示」与「外部打开」（调用系统默认播放器兜底，兼容 HEVC/MKV 等内嵌 WebView 暂不支持的特殊编码）。
- **默认本地安全隔离**：
  - 流式服务仅绑定 `127.0.0.1` 随机端口，每次启动生成 192 位随机令牌并通过常量时间比对（`hmac.compare_digest`）鉴权。
  - 仅按已注册的 SHA-256 媒体 ID 出流，不接受客户端传入任意路径参数，严格执行后缀白名单与 `realpath` 校验。
  - CSP（`_meta.ui.csp`）仅放行插件自身回环源（`http://127.0.0.1:<port>` 与 `http://localhost:<port>`），无任何外网访问。
  - 所有子进程均使用 `shell=False` 参数数组，前端 DOM 全部采用 `textContent` 构建（零 `innerHTML`）。
  - 自动跟随 Antigravity 浅色/深色主题。

---

## 界面截图

| 竖屏 9:16 + 外挂字幕 (`.mp4`) | 横屏 16:9 + `ffprobe` 参数抽屉 | 音频波形播放器 (`.mp3`) |
| :---: | :---: | :---: |
| ![竖屏 MP4 预览](assets/screenshot-video-vertical.png) | ![横屏 MP4 预览](assets/screenshot-video-landscape.png) | ![音频预览](assets/screenshot-audio.png) |

---

## 快速安装

普通用户**无需执行 `npm install` 或 `pip install`**——单文件前端（`ui/app.html`）已预打包，服务端仅依赖 Python 3.9+ 标准库。

### macOS / Linux

```bash
git clone https://github.com/Fidevora/media-preview-plugin.git
cd media-preview-plugin
chmod +x install.sh
./install.sh
```

随后在 Antigravity 桌面端打开 **插件 (Plugins)** → **已安装 (Installed)**，确认 **Video & Audio Local Preview** 已启用。若直接点击 `.mp4` 链接暂未弹出新播放器，**重启一次 Antigravity 桌面端**刷新文件后缀接管缓存即可生效。

### Windows（手动复制）

1. 安装 **Python 3.9+** 并加入 `PATH`。
2. 将 `plugin.json`、`mcp_config.json`、`server/`、`ui/`、`skills/`、`assets/` 复制到 `%USERPROFILE%\.gemini\config\plugins\media-preview\`。
3. 若环境命令为 `python` 而非 `python3`，将 `mcp_config.json` 中的 `"command": "python3"` 改为 `"command": "python"`。
4. 重启 Antigravity。

### 可选增强：安装 `ffprobe` 查看编码参数

不装也能正常流式播放与拖动；装了 `ffmpeg`（含 `ffprobe`）可额外显示分辨率、帧率（供逐帧步进精确计算）、码率与音视频编码：

- **macOS**：`brew install ffmpeg`
- **Ubuntu / Debian**：`sudo apt install ffmpeg`
- **Windows**：`winget install Gyan.FFmpeg`

---

## 本地开发与测试

仅在修改前端源码（`web/src/`）或服务端代码（`server/media_preview_server.py`）时需要：

```bash
# 重新打包单文件前端 (ui/app.html)
cd web && npm install && npm run build && cd ..

# 运行单元测试、HTTP 206 Range 流式与 MCP 协议测试
python3 -m unittest discover -s tests -v

# 执行 Antigravity 插件严格规范校验
agy plugin validate --strict .
```

## 目录结构

```text
media-preview-plugin/
├── plugin.json                      # Antigravity 插件清单
├── mcp_config.json                  # MCP 服务配置 (${PLUGIN_ROOT} / ${PLUGIN_DATA})
├── server/media_preview_server.py   # 纯 Python 标准库 MCP + HTTP 206 流式服务端
├── ui/app.html                      # 预打包单文件 MCP App 播放器前端
├── web/                             # 前端源码与 esbuild 打包脚本
├── skills/media-preview/SKILL.md    # 供对话助手调用的技能说明
├── assets/                          # 插件图标、演示 GIF、功能截图与封面图
├── tests/test_server.py             # 单元、Range 分段流、鉴权与 MCP 协议测试
├── install.sh                       # 本地安装脚本 (~/.gemini/config/plugins/media-preview/)
├── README.md                        # 英文主文档
└── LICENSE                          # MIT 开源协议
```

## 安全与开源声明

本仓库不包含任何个人本机路径、令牌、凭据或隐私数据，遵循 [MIT License](LICENSE) 开源。
