import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from '@modelcontextprotocol/ext-apps';

const root = document.getElementById('root');
const SPEEDS = [0.75, 1, 1.25, 1.5, 2];

const state = {
  loading: true,
  loadingText: '正在初始化本地流式预览器…',
  error: null,
  env: null,
  recent: [],
  media: null,        // { mediaId, name, path, ext, kind, mime, sizeLabel, streamUrl, subtitleUrl, subtitleName, resolution, durationS, durationLabel, fps, videoCodec, audioCodec, sampleRate, channels, bitrateKbps }
  candidates: [],     // same-basename matches when clicked via file entrypoint
  mode: 'loading',    // 'loading' | 'launcher' | 'player'
  playbackRate: 1,
  loop: false,
  fitMode: 'contain', // 'contain' | 'cover'
  subtitleOn: false,
  detailsOpen: false,
  hasToolInput: false,
  pendingInputPath: '',
  pendingHostFileTimer: null,
  handledHostKey: null,
};

// Live DOM references for active player so control toggles never recreate <video>/<audio>
let mediaEl = null;
let uiRefs = {};
let toastTimer = null;

const app = new App({ name: '视频与音频本地预览', version: '0.1.0' }, {});

function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') node.className = v;
    else if (k === 'text') node.textContent = String(v);
    else if (k.startsWith('on') && typeof v === 'function') {
      node.addEventListener(k.slice(2).toLowerCase(), v);
    } else {
      node.setAttribute(k, v === true ? '' : String(v));
    }
  }
  for (const ch of Array.isArray(children) ? children : [children]) {
    if (ch === null || ch === undefined || ch === false) continue;
    node.appendChild(typeof ch === 'string' ? document.createTextNode(ch) : ch);
  }
  return node;
}

function formatTime(sec, withTenths = false) {
  if (!Number.isFinite(sec) || sec < 0) return '--:--';
  const total = Math.floor(sec);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const tenths = withTenths ? `.${Math.floor((sec - total) * 10)}` : '';
  const mm = String(m).padStart(2, '0');
  const ss = String(s).padStart(2, '0');
  return h > 0 ? `${h}:${mm}:${ss}${tenths}` : `${mm}:${ss}${tenths}`;
}

function showToast(msg) {
  let box = document.getElementById('mp-toast');
  if (!box) {
    box = el('div', { id: 'mp-toast', class: 'toast' });
    document.body.appendChild(box);
  }
  box.textContent = msg;
  box.classList.add('show');
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => box.classList.remove('show'), 2200);
}

async function callTool(name, args = {}) {
  const res = await app.callServerTool({ name, arguments: args });
  return res?.structuredContent || null;
}

function clearPendingHostTimer() {
  if (state.pendingHostFileTimer) {
    clearTimeout(state.pendingHostFileTimer);
    state.pendingHostFileTimer = null;
  }
}

async function openPath(filePath) {
  const trimmed = (filePath || '').trim();
  if (!trimmed) {
    state.error = '请先输入或选择一个本地视频/音频路径。';
    state.mode = 'launcher';
    renderFull();
    return;
  }
  state.loading = true;
  state.mode = 'loading';
  state.loadingText = `正在加载 ${trimmed.split('/').pop()}…`;
  state.error = null;
  renderFull();
  try {
    const payload = await callTool('app_open_path', { path: trimmed });
    applyPayload(payload);
  } catch (err) {
    state.loading = false;
    state.mode = 'launcher';
    state.error = `打开失败：${err?.message || err}`;
    renderFull();
  }
}

async function openNativePicker() {
  try {
    const res = await callTool('app_open_native_dialog', {});
    if (res?.ok && res.path) {
      await openPath(res.path);
    } else if (res?.error) {
      state.error = res.error;
      if (state.mode !== 'player') {
        state.mode = 'launcher';
        renderFull();
      } else {
        showToast(res.error);
      }
    }
  } catch (err) {
    showToast(`无法唤起文件选择器：${err?.message || err}`);
  }
}

async function tryHostBlobFallback(fileObj) {
  const uri = fileObj?.resourceUri;
  const name = fileObj?.name || '媒体文件';
  if (!uri) {
    state.loading = false;
    state.mode = 'launcher';
    state.error = `未在常见目录找到「${name}」，请点下方「从访达选择…」或粘贴完整本地路径流式播放。`;
    renderFull();
    return;
  }
  state.loading = true;
  state.mode = 'loading';
  state.loadingText = `正在读取「${name}」…`;
  renderFull();
  try {
    const res = await app.readServerResource({ uri });
    const blob = res?.contents?.[0]?.blob;
    if (!blob) {
      throw new Error('文件可能超过 10 MB 宿主直读上限，且不在默认搜索目录中。');
    }
    state.loadingText = `正在缓冲流式播放「${name}」…`;
    renderFull();
    const payload = await callTool('app_open_blob', { name, blobBase64: blob });
    applyPayload(payload);
  } catch (err) {
    state.loading = false;
    state.mode = 'launcher';
    const rawMsg = err?.message || String(err);
    const isTooLarge = /10\s*m|size|limit|large|too big|exceed/i.test(rawMsg);
    state.error = isTooLarge
      ? `「${name}」超过 10 MB 且未在默认目录（下载/桌面/影片/文稿）中自动定位到。请点「从访达选择…」直接流式播放（无体积上限）。`
      : `未能自动定位「${name}」（${rawMsg}）。请点「从访达选择…」或粘贴完整本地路径直接流式播放。`;
    renderFull();
  }
}

function applyPayload(payload) {
  clearPendingHostTimer();
  if (!payload || typeof payload !== 'object') {
    state.loading = false;
    state.mode = 'launcher';
    renderFull();
    return;
  }
  if (payload.env) state.env = payload.env;
  if (Array.isArray(payload.recent)) state.recent = payload.recent;
  if (Array.isArray(payload.candidates)) state.candidates = payload.candidates;

  if (payload.ok === false) {
    state.loading = false;
    state.error = payload.error || '打开媒体文件失败。';
    if (!state.media) state.mode = 'launcher';
    renderFull();
    return;
  }

  if (payload.needsBlobFallback && payload.file) {
    tryHostBlobFallback(payload.file);
    return;
  }

  state.error = null;
  if (!payload.media) {
    state.media = null;
    state.candidates = [];
    state.loading = false;
    state.mode = 'launcher';
    renderFull();
    return;
  }

  const changed = state.media?.mediaId !== payload.media.mediaId;
  const alreadyPlayingSame = !changed && state.mode === 'player' && mediaEl !== null;
  state.media = payload.media;
  if (changed) {
    state.subtitleOn = false;
    state.fitMode = 'contain';
  }
  state.loading = false;
  state.mode = 'player';
  if (!alreadyPlayingSame) {
    renderFull();
  }
}

// ---------------------------------------------------------------------------
// Player Actions (zero-remount live DOM updates)
// ---------------------------------------------------------------------------
function togglePlay() {
  if (!mediaEl) return;
  if (mediaEl.paused || mediaEl.ended) {
    mediaEl.play().catch((err) => showToast(`播放被阻止：${err?.message || err}`));
  } else {
    mediaEl.pause();
  }
}

function seekBy(deltaSec) {
  if (!mediaEl) return;
  const dur = Number.isFinite(mediaEl.duration) ? mediaEl.duration : state.media?.durationS || 0;
  const target = Math.max(0, Math.min(dur > 0 ? dur : Infinity, (mediaEl.currentTime || 0) + deltaSec));
  mediaEl.currentTime = target;
  syncTimeReadout();
}

function stepFrame(direction) {
  if (!mediaEl) return;
  mediaEl.pause();
  const fps = state.media?.fps && state.media.fps > 1 ? state.media.fps : 24;
  seekBy(direction * (1 / fps));
}

function setSpeed(rate) {
  state.playbackRate = rate;
  if (mediaEl) mediaEl.playbackRate = rate;
  if (uiRefs.speedButtons) {
    for (const [r, btn] of uiRefs.speedButtons.entries()) {
      btn.classList.toggle('active', r === rate);
    }
  }
}

function toggleLoop() {
  state.loop = !state.loop;
  if (mediaEl) mediaEl.loop = state.loop;
  if (uiRefs.loopBtn) uiRefs.loopBtn.classList.toggle('active', state.loop);
}

function toggleFit() {
  state.fitMode = state.fitMode === 'contain' ? 'cover' : 'contain';
  if (mediaEl && state.media?.kind === 'video') {
    mediaEl.classList.toggle('cover', state.fitMode === 'cover');
  }
  if (uiRefs.fitBtn) {
    uiRefs.fitBtn.textContent = state.fitMode === 'contain' ? '画面：适应' : '画面：铺满';
    uiRefs.fitBtn.classList.toggle('active', state.fitMode === 'cover');
  }
}

function toggleMute() {
  if (!mediaEl) return;
  mediaEl.muted = !mediaEl.muted;
  syncMuteButton();
}

function toggleSubtitle() {
  state.subtitleOn = !state.subtitleOn;
  applySubtitleTrackMode();
  if (uiRefs.subBtn) {
    uiRefs.subBtn.textContent = state.subtitleOn ? '外挂字幕：开' : '外挂字幕：关';
    uiRefs.subBtn.classList.toggle('active', state.subtitleOn);
  }
}

function applySubtitleTrackMode() {
  if (!mediaEl || !mediaEl.textTracks) return;
  for (let i = 0; i < mediaEl.textTracks.length; i++) {
    mediaEl.textTracks[i].mode = state.subtitleOn ? 'showing' : 'disabled';
  }
}

function toggleDetails() {
  state.detailsOpen = !state.detailsOpen;
  if (uiRefs.detailsDrawer) {
    uiRefs.detailsDrawer.classList.toggle('open', state.detailsOpen);
  }
  if (uiRefs.detailsBtn) {
    uiRefs.detailsBtn.classList.toggle('active', state.detailsOpen);
  }
}

function syncPlayButton() {
  if (!mediaEl || !uiRefs.playBtn) return;
  const playing = !mediaEl.paused && !mediaEl.ended;
  uiRefs.playBtn.textContent = playing ? '⏸ 暂停' : '▶ 播放';
  if (uiRefs.audioWave) {
    uiRefs.audioWave.classList.toggle('playing', playing);
  }
}

function syncMuteButton() {
  if (!mediaEl || !uiRefs.muteBtn) return;
  uiRefs.muteBtn.textContent = mediaEl.muted ? '🔇 静音中' : '🔊 声音';
  uiRefs.muteBtn.classList.toggle('active', mediaEl.muted);
}

function syncTimeReadout() {
  if (!mediaEl || !uiRefs.timeReadout) return;
  const cur = mediaEl.currentTime || 0;
  const dur = Number.isFinite(mediaEl.duration) && mediaEl.duration > 0
    ? mediaEl.duration
    : (state.media?.durationS || 0);
  uiRefs.timeReadout.textContent = `${formatTime(cur, true)} / ${formatTime(dur, false)}`;
}

async function openExternalPlayer() {
  if (!state.media?.mediaId) return;
  try {
    const res = await callTool('app_open_external', { mediaId: state.media.mediaId });
    if (res?.ok) showToast('已调用系统默认播放器打开');
    else showToast(res?.error || '打开失败');
  } catch (err) {
    showToast(`打开失败：${err?.message || err}`);
  }
}

async function revealInFinder() {
  if (!state.media?.mediaId) return;
  try {
    const res = await callTool('app_reveal_in_finder', { mediaId: state.media.mediaId });
    if (res?.ok) showToast('已在访达中定位该文件');
    else showToast(res?.error || '定位失败');
  } catch (err) {
    showToast(`定位失败：${err?.message || err}`);
  }
}

// ---------------------------------------------------------------------------
// Views
// ---------------------------------------------------------------------------
function renderLoadingView() {
  return el('div', { class: 'status-center' }, [
    el('div', { class: 'spinner' }),
    el('div', { text: state.loadingText }),
  ]);
}

function renderLauncherView() {
  const pathInput = el('input', {
    class: 'path-input',
    type: 'text',
    placeholder: '粘贴本地视频或音频绝对路径（支持 file:// 链接），回车播放…',
    value: state.pendingInputPath,
    onInput: (e) => { state.pendingInputPath = e.target.value; },
    onKeydown: (e) => {
      if (e.key === 'Enter') openPath(state.pendingInputPath);
    },
  });

  const children = [
    el('div', { class: 'launcher-head' }, [
      el('div', {}, [
        el('h2', { class: 'launcher-title', text: '视频与音频本地流式预览' }),
        el('p', {
          class: 'launcher-sub',
          text: '本机 HTTP 206 分段流式播放，支持百兆 / GB 级视频即开即拖，无 10 MB 限制。',
        }),
      ]),
      el('button', {
        class: 'btn primary',
        text: '从访达选择…',
        onClick: openNativePicker,
      }),
    ]),
  ];

  if (state.error) {
    children.push(
      el('div', { class: 'error-box' }, [
        el('div', { text: state.error }),
      ])
    );
  }

  children.push(
    el('div', { class: 'path-row' }, [
      pathInput,
      el('button', {
        class: 'btn primary',
        text: '流式播放',
        onClick: () => openPath(state.pendingInputPath),
      }),
    ])
  );

  if (state.recent.length > 0) {
    children.push(el('div', { class: 'section-label', text: `最近播放（${state.recent.length}）` }));
    const list = el('div', { class: 'recent-list' });
    for (const item of state.recent) {
      const metaBits = [item.sizeLabel];
      if (item.durationLabel && item.durationLabel !== '--:--') metaBits.push(item.durationLabel);
      if (item.resolution) metaBits.push(item.resolution);
      list.appendChild(
        el('button', {
          class: 'recent-item',
          title: item.path,
          onClick: () => openPath(item.path),
        }, [
          el('span', { class: 'badge', text: item.kind === 'audio' ? '音频' : '视频' }),
          el('div', { class: 'recent-main' }, [
            el('div', { class: 'recent-name', text: item.name }),
            el('div', { class: 'recent-path', text: item.path }),
          ]),
          el('span', { class: 'recent-meta', text: metaBits.join(' · ') }),
        ])
      );
    }
    children.push(list);
  }

  const envBits = ['视频：MP4 / MOV / M4V / WebM / MKV', '音频：MP3 / WAV / M4A / FLAC / AAC / OGG'];
  if (state.env?.streamPort) {
    envBits.push(`流式回环端口：127.0.0.1:${state.env.streamPort}`);
  }
  children.push(
    el('div', { class: 'env-strip' }, envBits.map((t) => el('span', { class: 'badge ok', text: t })))
  );

  return el('div', { class: 'launcher' }, [
    el('div', { class: 'launcher-card' }, children),
  ]);
}

function renderPlayerView() {
  const m = state.media;
  uiRefs = { speedButtons: new Map() };
  mediaEl = null;

  const metaBits = [m.sizeLabel];
  if (m.resolution) metaBits.push(m.resolution);
  if (m.fps) metaBits.push(`${m.fps}fps`);
  if (m.durationLabel && m.durationLabel !== '--:--') metaBits.push(m.durationLabel);

  const detailsBtn = el('button', {
    class: `btn sm${state.detailsOpen ? ' active' : ''}`,
    text: '参数',
    title: '展开或收起媒体编码与路径详情',
    onClick: toggleDetails,
  });
  uiRefs.detailsBtn = detailsBtn;

  const toolbar = el('div', { class: 'toolbar' }, [
    el('div', { class: 'brand' }, [
      el('span', { class: 'badge', text: m.kind === 'audio' ? '音频' : '视频' }),
      el('span', { class: 'filename', text: m.name, title: m.path }),
    ]),
    el('span', { class: 'meta', text: metaBits.join(' · ') }),
    el('div', { class: 'spacer' }),
    detailsBtn,
    el('button', {
      class: 'btn sm',
      text: '在访达显示',
      title: '在访达中定位原文件',
      onClick: revealInFinder,
    }),
    el('button', {
      class: 'btn sm',
      text: '外部打开',
      title: '用系统默认播放器打开（适合 HEVC/MKV 等特殊编码）',
      onClick: openExternalPlayer,
    }),
    el('button', {
      class: 'btn sm',
      text: '切换文件',
      onClick: () => {
        if (mediaEl) mediaEl.pause();
        state.mode = 'launcher';
        renderFull();
      },
    }),
  ]);

  const shellChildren = [toolbar];

  if (state.candidates.length > 1) {
    const candBar = el('div', { class: 'candidate-bar' }, [
      el('span', { text: `本机找到 ${state.candidates.length} 个同名文件，当前播放最新文件：` }),
    ]);
    for (const c of state.candidates) {
      const parentTail = String(c.parent || '').split('/').slice(-2).join('/');
      candBar.appendChild(
        el('button', {
          class: `candidate-chip${c.path === m.path ? ' current' : ''}`,
          title: c.path,
          text: `${parentTail} (${c.sizeLabel})`,
          onClick: () => {
            if (c.path !== m.path) openPath(c.path);
          },
        })
      );
    }
    shellChildren.push(candBar);
  }

  // Metadata details drawer
  const detailEntries = [
    { label: '路径', val: m.path, full: true },
    { label: '流式模式', val: 'HTTP 206 本地回环流（无 10 MB 限制）' },
    { label: '容器 / 大小', val: `${m.ext.toUpperCase()} · ${m.sizeLabel}` },
  ];
  if (m.resolution) detailEntries.push({ label: '画面 / 帧率', val: `${m.resolution}${m.fps ? ` · ${m.fps}fps` : ''}` });
  if (m.videoCodec) detailEntries.push({ label: '视频编码', val: m.videoCodec });
  if (m.audioCodec) {
    const aParts = [m.audioCodec];
    if (m.sampleRate) aParts.push(`${(m.sampleRate / 1000).toFixed(0)}kHz`);
    if (m.channels) aParts.push(`${m.channels}ch`);
    detailEntries.push({ label: '音频编码', val: aParts.join(' · ') });
  }
  if (m.bitrateKbps) detailEntries.push({ label: '总码率', val: `${m.bitrateKbps} kbps` });
  if (m.subtitleName) detailEntries.push({ label: '同目录字幕', val: m.subtitleName });

  const detailsDrawer = el(
    'div',
    { class: `details-drawer${state.detailsOpen ? ' open' : ''}` },
    detailEntries.map((d) =>
      el('div', { class: `detail-item${d.full ? ' full' : ''}` }, [
        el('span', { class: 'detail-label', text: `${d.label}:` }),
        el('span', { class: 'detail-val', text: d.val, title: d.val }),
      ])
    )
  );
  uiRefs.detailsDrawer = detailsDrawer;
  shellChildren.push(detailsDrawer);

  // Error overlay inside stage
  const errDesc = el('div', { class: 'media-error-desc', text: '' });
  const errOverlay = el('div', { class: 'media-error-overlay' }, [
    el('div', { class: 'media-error-title', text: '内嵌播放器无法解码该视频流' }),
    errDesc,
    el('div', { class: 'deck-group' }, [
      el('button', { class: 'btn primary', text: '用系统默认播放器打开', onClick: openExternalPlayer }),
      el('button', { class: 'btn', text: '在访达显示', onClick: revealInFinder }),
    ]),
  ]);

  let stage;
  if (m.kind === 'audio') {
    const wave = el(
      'div',
      { class: 'audio-wave' },
      Array.from({ length: 7 }, () => el('span', { class: 'audio-bar' }))
    );
    uiRefs.audioWave = wave;

    const audio = document.createElement('audio');
    audio.className = 'media-audio';
    audio.controls = true;
    audio.preload = 'metadata';
    audio.crossOrigin = 'anonymous';
    audio.src = m.streamUrl;
    mediaEl = audio;

    const extTag = m.ext.replace('.', '').toUpperCase();
    const tagBadges = [extTag, m.sizeLabel];
    const codecTag = m.audioCodec ? m.audioCodec.toUpperCase() : '';
    if (codecTag && codecTag !== extTag) tagBadges.push(codecTag);
    if (m.sampleRate) tagBadges.push(`${(m.sampleRate / 1000).toFixed(0)} kHz`);
    if (m.bitrateKbps) tagBadges.push(`${m.bitrateKbps} kbps`);

    stage = el('div', { class: 'stage audio-stage' }, [
      el('div', { class: 'audio-card' }, [
        wave,
        el('div', { class: 'audio-title', text: m.name }),
        el('div', { class: 'audio-meta' }, tagBadges.map((t) => el('span', { class: 'badge', text: t }))),
        audio,
      ]),
      errOverlay,
    ]);
  } else {
    const video = document.createElement('video');
    video.className = `media-video${state.fitMode === 'cover' ? ' cover' : ''}`;
    video.controls = true;
    video.playsInline = true;
    video.preload = 'metadata';
    video.crossOrigin = 'anonymous';
    video.src = m.streamUrl;
    if (m.subtitleUrl) {
      const track = document.createElement('track');
      track.kind = 'subtitles';
      track.srclang = 'zh';
      track.label = m.subtitleName || '外挂字幕';
      track.src = m.subtitleUrl;
      video.appendChild(track);
    }
    mediaEl = video;

    stage = el('div', { class: 'stage' }, [video, errOverlay]);
  }

  // Bind media events
  mediaEl.playbackRate = state.playbackRate;
  mediaEl.loop = state.loop;
  mediaEl.addEventListener('play', syncPlayButton);
  mediaEl.addEventListener('pause', syncPlayButton);
  mediaEl.addEventListener('ended', syncPlayButton);
  mediaEl.addEventListener('volumechange', syncMuteButton);
  mediaEl.addEventListener('timeupdate', syncTimeReadout);
  mediaEl.addEventListener('loadedmetadata', () => {
    errOverlay.classList.remove('show');
    applySubtitleTrackMode();
    syncTimeReadout();
    syncPlayButton();
  });
  mediaEl.addEventListener('error', () => {
    const code = mediaEl.error?.code;
    const reasons = {
      1: '加载被中止。',
      2: '本机流式连接中断，请尝试重新打开该文件。',
      3: '内嵌引擎解码失败（常见于非 H.264/VP9 编码或特殊封装），建议点击下方用系统播放器打开。',
      4: '当前内嵌 WebView 不支持该音视频编码格式，建议点击下方用系统默认播放器打开。',
    };
    errDesc.textContent = reasons[code] || '无法播放该媒体流，你可以直接用系统默认播放器打开。';
    errOverlay.classList.add('show');
  });

  shellChildren.push(stage);

  // Bottom Control Deck
  const playBtn = el('button', {
    class: 'btn sm primary',
    text: '▶ 播放',
    title: '播放 / 暂停（快捷键 Space）',
    onClick: togglePlay,
  });
  uiRefs.playBtn = playBtn;

  const timeReadout = el('span', {
    class: 'time-readout',
    text: `00:00.0 / ${m.durationLabel || '--:--'}`,
  });
  uiRefs.timeReadout = timeReadout;

  const speedGroup = el('div', { class: 'speed-group', title: '播放倍速' });
  for (const r of SPEEDS) {
    const sb = el('button', {
      class: `speed-btn${state.playbackRate === r ? ' active' : ''}`,
      text: `${r}x`,
      onClick: () => setSpeed(r),
    });
    uiRefs.speedButtons.set(r, sb);
    speedGroup.appendChild(sb);
  }

  const loopBtn = el('button', {
    class: `btn sm${state.loop ? ' active' : ''}`,
    text: '循环',
    title: '循环播放',
    onClick: toggleLoop,
  });
  uiRefs.loopBtn = loopBtn;

  const muteBtn = el('button', {
    class: 'btn sm',
    text: '🔊 声音',
    title: '静音切换（快捷键 M）',
    onClick: toggleMute,
  });
  uiRefs.muteBtn = muteBtn;

  const rightGroupChildren = [loopBtn];
  if (m.kind === 'video') {
    const fitBtn = el('button', {
      class: `btn sm${state.fitMode === 'cover' ? ' active' : ''}`,
      text: state.fitMode === 'contain' ? '画面：适应' : '画面：铺满',
      title: '切换完整适应或铺满画面',
      onClick: toggleFit,
    });
    uiRefs.fitBtn = fitBtn;
    rightGroupChildren.push(fitBtn);
  }
  if (m.subtitleUrl) {
    const subBtn = el('button', {
      class: `btn sm${state.subtitleOn ? ' active' : ''}`,
      text: state.subtitleOn ? '外挂字幕：开' : '外挂字幕：关',
      title: `切换同目录外挂字幕（${m.subtitleName || 'SRT/VTT'}）；若成片已烧录硬字幕建议保持关闭`,
      onClick: toggleSubtitle,
    });
    uiRefs.subBtn = subBtn;
    rightGroupChildren.push(subBtn);
  }
  rightGroupChildren.push(muteBtn);

  const navButtons = [
    playBtn,
    el('button', { class: 'btn sm', text: '-5s', title: '快退 5 秒（快捷键 ←）', onClick: () => seekBy(-5) }),
    el('button', { class: 'btn sm', text: '+5s', title: '快进 5 秒（快捷键 →）', onClick: () => seekBy(5) }),
  ];
  if (m.kind === 'video') {
    navButtons.push(
      el('button', { class: 'btn sm', text: '-1帧', title: '上一帧（快捷键 ,）', onClick: () => stepFrame(-1) }),
      el('button', { class: 'btn sm', text: '+1帧', title: '下一帧（快捷键 .）', onClick: () => stepFrame(1) })
    );
  }

  const deck = el('div', { class: 'controls-deck' }, [
    el('div', { class: 'deck-group' }, navButtons),
    el('div', { class: 'deck-divider' }),
    timeReadout,
    speedGroup,
    el('div', { class: 'spacer' }),
    el('div', { class: 'deck-group' }, rightGroupChildren),
  ]);
  shellChildren.push(deck);

  return el('div', { class: 'player-shell' }, shellChildren);
}

function renderFull() {
  clear(root);
  if (state.mode === 'loading') {
    root.appendChild(renderLoadingView());
  } else if (state.mode === 'player' && state.media) {
    root.appendChild(renderPlayerView());
  } else {
    root.appendChild(renderLauncherView());
  }
}

// Keyboard shortcuts
window.addEventListener('keydown', (e) => {
  if (e.target && ['INPUT', 'TEXTAREA'].includes(e.target.tagName)) return;
  if (state.mode !== 'player' || !mediaEl) return;
  if (e.key === ' ') {
    e.preventDefault();
    togglePlay();
  } else if (e.key === 'ArrowLeft') {
    e.preventDefault();
    seekBy(e.shiftKey ? -15 : -5);
  } else if (e.key === 'ArrowRight') {
    e.preventDefault();
    seekBy(e.shiftKey ? 15 : 5);
  } else if (e.key === ',' && state.media?.kind === 'video') {
    e.preventDefault();
    stepFrame(-1);
  } else if (e.key === '.' && state.media?.kind === 'video') {
    e.preventDefault();
    stepFrame(1);
  } else if (e.key === 'm' || e.key === 'M') {
    e.preventDefault();
    toggleMute();
  }
});

// Register MCP App handlers BEFORE connect()
app.ontoolinput = ({ arguments: args }) => {
  state.hasToolInput = true;
  if (args?.file?.name || args?.file?.resourceUri) {
    const key = `${args.file.name || ''}|${args.file.resourceUri || ''}`;
    state.handledHostKey = key;
    state.loading = true;
    state.mode = 'loading';
    state.loadingText = `正在定位并准备流式播放「${args.file.name || '媒体文件'}」…`;
    renderFull();

    // Fallback in case host only sends ontoolinput without ontoolresult
    clearPendingHostTimer();
    state.pendingHostFileTimer = setTimeout(async () => {
      if (state.mode === 'loading' && state.handledHostKey === key) {
        try {
          const payload = await callTool('app_resolve_host_file', {
            name: args.file.name || '',
            resourceUri: args.file.resourceUri || '',
          });
          applyPayload(payload);
        } catch (err) {
          state.loading = false;
          state.mode = 'launcher';
          state.error = `定位媒体失败：${err?.message || err}`;
          renderFull();
        }
      }
    }, 2200);
    return;
  }

  state.loading = true;
  state.mode = 'loading';
  state.loadingText = args?.path
    ? `正在打开 ${String(args.path).split('/').pop()}…`
    : '正在准备媒体预览面板…';
  renderFull();
};

app.ontoolresult = (result) => {
  state.hasToolInput = true;
  clearPendingHostTimer();
  const sc = result?.structuredContent;
  if (sc) {
    applyPayload(sc);
  } else {
    state.loading = false;
    state.mode = 'launcher';
    renderFull();
  }
};

app.onhostcontextchanged = (ctx) => {
  if (ctx?.theme) {
    applyDocumentTheme(ctx.theme);
    document.documentElement.setAttribute('data-theme', ctx.theme);
  }
  if (ctx?.styles?.variables) {
    applyHostStyleVariables(ctx.styles.variables);
  }
};

// Initial boot
renderFull();

(async () => {
  try {
    await app.connect();
    const ctx = app.getHostContext();
    if (ctx?.theme) {
      applyDocumentTheme(ctx.theme);
      document.documentElement.setAttribute('data-theme', ctx.theme);
    }
    if (ctx?.styles?.variables) {
      applyHostStyleVariables(ctx.styles.variables);
    }
    setTimeout(async () => {
      if (!state.hasToolInput && state.mode === 'loading' && !state.media) {
        try {
          const data = await callTool('app_list_recent', {});
          if (!state.hasToolInput && data) applyPayload({ ...data, media: null });
        } catch {
          if (!state.hasToolInput) {
            state.loading = false;
            state.mode = 'launcher';
            renderFull();
          }
        }
      }
    }, 800);
  } catch (err) {
    state.loading = false;
    state.mode = 'launcher';
    state.error = `无法连接到宿主环境：${err?.message || err}`;
    renderFull();
  }
})();
