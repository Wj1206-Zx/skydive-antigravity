import { App } from '@modelcontextprotocol/ext-apps';

const app = new App({ name: 'SkyDive 语音', version: '1.1.0' }, {});

let state = null;
let devicesLoaded = false;
let activeTab = 'control';
let canSendMessage = false;
const viewId = `v_${Math.random().toString(36).slice(2, 10)}`;
let pollTimer = null;
let pollInFlight = false;
let consecutiveErrors = 0;
let inFlightDispatches = new Set();
let isHoldingMic = false;
let isCapturingHotkey = false;

const $ = (id) => document.getElementById(id);

function escapeHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function applyLightTheme(ctx) {
  // Always keep the crisp pure-white light theme requested by user; only inherit host font if present
  document.documentElement.dataset.theme = 'light';
  const fontSans = ctx?.styles?.variables?.['--font-sans'];
  if (fontSans) {
    document.documentElement.style.setProperty('--font-sans', fontSans);
  }
}

function setConnectionHealth(online, labelText = '') {
  const badge = $('conn-badge');
  const label = $('conn-label');
  if (!badge || !label) return;
  badge.classList.toggle('reconnecting', !online);
  label.textContent = labelText || (online ? '常驻在线' : '自动重连中');
}

async function callAppTool(name, args = {}) {
  const res = await app.callServerTool({ name, arguments: args });
  return res?.structuredContent ?? null;
}

function setTab(tab) {
  activeTab = tab;
  $('tab-btn-control').classList.toggle('active', tab === 'control');
  $('tab-btn-settings').classList.toggle('active', tab === 'settings');
  $('panel-control').classList.toggle('hidden', tab !== 'control');
  $('panel-settings').classList.toggle('hidden', tab !== 'settings');
  if (tab === 'settings' && !devicesLoaded) {
    refreshState(true);
  }
}

function renderStatus(snap) {
  if (!snap) return;
  setConnectionHealth(true, '常驻在线');
  const st = snap.status || 'ready';
  const orb = $('hero-orb');
  orb.dataset.state = st;

  const energy = st === 'listening'
    ? Math.min(1, 0.25 + (snap.mic_level || 0) * 1.4)
    : st === 'speaking'
      ? Math.min(1, 0.25 + (snap.out_level || 0) * 1.4)
      : st === 'thinking' || st === 'tool'
        ? 0.75
        : 0.18;
  orb.style.setProperty('--orb-energy', energy.toFixed(2));

  const pttLabel = snap.ptt_label || '右Alt / F8';
  $('status-text').textContent = snap.status_text || `就绪 · 按住 ${pttLabel} 或点麦克风说话`;
  const latEl = $('latency-badge');
  if (snap.last_latency) {
    latEl.textContent = snap.last_latency;
    latEl.classList.remove('hidden');
  } else {
    latEl.classList.add('hidden');
  }

  // Mic / output level bars
  const level = snap.listening ? (snap.mic_level || 0) : (snap.is_playing ? (snap.out_level || 0) : 0);
  const bars = document.querySelectorAll('#wave-bars span');
  bars.forEach((bar, i) => {
    const w = 1 - Math.abs(i - 3.5) / 4.8;
    const h = Math.max(4, Math.round(22 * Math.min(1, level * 1.6) * w));
    bar.style.height = `${h}px`;
    bar.classList.toggle('hot', level > 0.04);
  });

  // Hold-to-talk button appearance
  const micBtn = $('ptt-btn');
  const cfg = snap.config || {};
  if (snap.listening) {
    micBtn.classList.add('recording');
    $('ptt-label').textContent = cfg.voice_mode === 'handsfree' ? '正在聆听中...' : '正在聆听 · 松开立即执行';
  } else {
    micBtn.classList.remove('recording');
    $('ptt-label').textContent = cfg.voice_mode === 'handsfree'
      ? '自由对话中 · 直接开口说话'
      : `按住说话  (热键: ${pttLabel})`;
  }

  // Mode pills
  const vmBtn = $('pill-voice-mode');
  vmBtn.textContent = cfg.voice_mode === 'handsfree' ? '🎙 自由对话 (F9)' : '🎙 按住说话 (PTT)';
  vmBtn.classList.toggle('pill-on', cfg.voice_mode === 'handsfree');

  const orbMap = { always: '✦ 顶部流光:常驻', active: '✦ 顶部流光:交互', off: '✦ 顶部流光:关' };
  const omBtn = $('pill-orb-mode');
  const orbMode = cfg.gemini_orb_mode || 'always';
  omBtn.textContent = orbMap[orbMode] || orbMap.always;
  omBtn.classList.toggle('pill-on', orbMode !== 'off');

  const muteBtn = $('pill-mute');
  const rp = cfg.reply_policy || (cfg.tts_muted ? 'silent' : 'smart');
  const rpMap = { smart: '🤫 智能静默', always: '🔊 全程播报', silent: '🔇 纯静默' };
  muteBtn.textContent = rpMap[rp] || rpMap.smart;
  muteBtn.classList.toggle('pill-on', rp === 'smart');
  muteBtn.classList.toggle('pill-warn', rp === 'silent');

  if (snap.preview_status) {
    $('preview-status').textContent = snap.preview_status;
  }
  if (!isCapturingHotkey && snap.hotkey_capture_status) {
    $('ptt-capture-status').textContent = snap.hotkey_capture_status;
  }
  const hkFooter = $('hotkey-footer-hint');
  if (hkFooter) {
    hkFooter.innerHTML = `全局热键：按住 <b>${escapeHtml(pttLabel)}</b> 说话 · <b>F9</b> 切自由对话 · <b>Esc</b> 立即打断播报`;
  }

  // Feed rendering
  const feedEl = $('feed-list');
  const items = snap.feed || [];
  if (!items.length) {
    feedEl.innerHTML = `<div class="feed-empty">按住 <b>${escapeHtml(pttLabel)}</b> 或上方按钮说话：桌面控制 / 查天气 / 日期算术秒级直达，复杂任务直连 Antigravity AI。</div>`;
  } else {
    const html = items.map((it) => {
      const badgeMap = {
        user: ['你', 'tag-user'],
        reflex: ['⚡ 极速', 'tag-reflex'],
        ag: ['✦ AG', 'tag-ag'],
        ai: ['🔊 回复', 'tag-ai'],
        sys: ['提示', 'tag-sys'],
      };
      const [label, cls] = badgeMap[it.kind] || ['·', 'tag-sys'];
      const meta = it.meta ? `<span class="feed-meta">${escapeHtml(it.meta)}</span>` : '';
      return `<div class="feed-item"><span class="feed-tag ${cls}">${label}</span><span class="feed-text">${escapeHtml(it.text)}</span>${meta}</div>`;
    }).join('');
    if (feedEl.dataset.hash !== html) {
      feedEl.dataset.hash = html;
      feedEl.innerHTML = html;
      feedEl.scrollTop = feedEl.scrollHeight;
    }
  }
}

function renderSettingsControls(snap) {
  if (!snap) return;
  const cfg = snap.config || {};

  const voiceSel = $('set-voice');
  if (voiceSel.options.length === 0 && Array.isArray(snap.voices)) {
    snap.voices.forEach((v) => {
      const opt = document.createElement('option');
      opt.value = v.id;
      opt.textContent = v.label;
      voiceSel.appendChild(opt);
    });
  }
  if (cfg.tts_voice) voiceSel.value = cfg.tts_voice;

  // PTT hotkey selector (presets + custom captured key)
  const pttSel = $('set-ptt-preset');
  const presets = Array.isArray(snap.hotkey_presets) ? snap.hotkey_presets : [];
  if (pttSel.options.length === 0 && presets.length) {
    presets.forEach((p) => {
      const opt = document.createElement('option');
      opt.value = p.id;
      opt.textContent = p.label;
      pttSel.appendChild(opt);
    });
  }
  const curKeys = Array.isArray(cfg.ptt_keys) ? cfg.ptt_keys : ['RALT', 'F8'];
  const curKeyId = curKeys.join(',');
  let matchedOpt = Array.from(pttSel.options).find((o) => o.value === curKeyId);
  if (!matchedOpt && curKeyId) {
    const customOpt = pttSel.querySelector('option[data-custom="1"]') || document.createElement('option');
    customOpt.dataset.custom = '1';
    customOpt.value = curKeyId;
    customOpt.textContent = `自定义：${snap.ptt_label || curKeyId}`;
    if (!customOpt.parentElement) pttSel.appendChild(customOpt);
  }
  if (curKeyId) pttSel.value = curKeyId;

  $('set-rate').value = cfg.tts_rate || '+12%';
  if ($('set-reply-policy')) $('set-reply-policy').value = cfg.reply_policy || (cfg.tts_muted ? 'silent' : 'smart');
  $('set-voice-mode').value = cfg.voice_mode || 'ptt';
  $('set-orb-mode').value = cfg.gemini_orb_mode || 'always';
  $('set-reflex').checked = cfg.local_reflex_enabled !== false;
  $('set-overlay').checked = cfg.show_visual_overlay !== false;
  $('set-muted').checked = !!cfg.tts_muted;

  if (snap.devices) {
    devicesLoaded = true;
    const inSel = $('set-in-dev');
    const outSel = $('set-out-dev');
    inSel.innerHTML = '';
    outSel.innerHTML = '';
    (snap.devices.inputs || []).forEach((d) => {
      const opt = document.createElement('option');
      opt.value = d.id === null ? 'default' : String(d.id);
      opt.textContent = d.id === null ? d.name : `[${d.id}] ${d.name}`;
      inSel.appendChild(opt);
    });
    (snap.devices.outputs || []).forEach((d) => {
      const opt = document.createElement('option');
      opt.value = d.id === null ? 'default' : String(d.id);
      opt.textContent = d.id === null ? d.name : `[${d.id}] ${d.name}`;
      outSel.appendChild(opt);
    });
    inSel.value = cfg.input_device === null || cfg.input_device === undefined ? 'default' : String(cfg.input_device);
    outSel.value = cfg.output_device === null || cfg.output_device === undefined ? 'default' : String(cfg.output_device);
  }
}

async function processPendingDispatches(snap) {
  const list = snap?.pending_dispatches || [];
  if (!list.length) return;
  // Unbound views (e.g. Left Sidebar Global View) must NOT ack/steal dispatches meant for a bound Aux Pane!
  if (!canSendMessage) return;
  for (const item of list) {
    if (inFlightDispatches.has(item.id)) continue;
    inFlightDispatches.add(item.id);
    try {
      await callAppTool('app_ack_dispatch', { dispatch_id: item.id, reset_status: false });
      await app.sendMessage({
        role: 'user',
        content: [{ type: 'text', text: item.prompt }],
      });
    } catch (err) {
      console.error('Dispatch to Antigravity failed:', err);
    } finally {
      inFlightDispatches.delete(item.id);
    }
  }
}

async function refreshState(includeDevices = false) {
  if (pollInFlight && !includeDevices) return;
  pollInFlight = true;
  try {
    const snap = await callAppTool('app_get_state', {
      include_devices: includeDevices,
      can_send_message: canSendMessage,
      view_id: viewId,
    });
    if (snap) {
      consecutiveErrors = 0;
      state = snap;
      if (canSendMessage || snap.ag_bridge_available) {
        $('surface-notice').classList.add('hidden');
      } else {
        $('surface-notice').classList.remove('hidden');
      }
      renderStatus(snap);
      if (includeDevices || activeTab === 'settings') {
        renderSettingsControls(snap);
      }
      await processPendingDispatches(snap);
    }
  } catch (err) {
    consecutiveErrors += 1;
    if (consecutiveErrors >= 3) {
      setConnectionHealth(false, '自动重连中');
      $('status-text').textContent = '连接短暂波动，正在自动无感重连...';
    }
  } finally {
    pollInFlight = false;
  }
}

function scheduleNextPoll() {
  if (pollTimer) clearTimeout(pollTimer);
  // Serialized polling never piles up >1 in-flight request; backs off gently on transient hiccups
  const delayMs = consecutiveErrors === 0 ? 340 : Math.min(2000, 500 * consecutiveErrors);
  pollTimer = setTimeout(async () => {
    await refreshState(false);
    scheduleNextPoll();
  }, delayMs);
}

async function persistSetting(patch) {
  try {
    const snap = await callAppTool('app_update_settings', patch);
    if (snap) {
      consecutiveErrors = 0;
      state = snap;
      renderStatus(snap);
      renderSettingsControls(snap);
      const saved = $('save-toast');
      if (saved) {
        saved.textContent = '✓ 已保存并立即生效';
        saved.classList.add('show');
        setTimeout(() => saved.classList.remove('show'), 1500);
      }
    }
  } catch (err) {
    console.error('Update setting error:', err);
  }
}

async function handleTextSubmit() {
  const input = $('cmd-input');
  const text = input.value.trim();
  if (!text) return;
  input.value = '';
  try {
    const res = await callAppTool('app_submit_command', {
      text,
      can_send_message: canSendMessage,
    });
    if (res?.route === 'antigravity' && res.dispatch) {
      if (canSendMessage) {
        await app.sendMessage({
          role: 'user',
          content: [{ type: 'text', text: res.dispatch.prompt }],
        });
      } else {
        await callAppTool('app_ack_dispatch', { dispatch_id: res.dispatch.id, reset_status: true });
        $('surface-notice').classList.remove('hidden');
      }
    } else if (res?.route === 'unbound_global') {
      $('surface-notice').classList.remove('hidden');
    }
    await refreshState(false);
  } catch (err) {
    console.error('Submit command error:', err);
  }
}

function bindEvents() {
  $('tab-btn-control').addEventListener('click', () => setTab('control'));
  $('tab-btn-settings').addEventListener('click', () => setTab('settings'));

  const pttBtn = $('ptt-btn');
  const startHold = async (e) => {
    e.preventDefault();
    if (state?.config?.voice_mode === 'handsfree') return;
    if (isHoldingMic) return;
    isHoldingMic = true;
    await callAppTool('app_ptt_start');
    refreshState(false);
  };
  const endHold = async (e) => {
    if (!isHoldingMic) return;
    e.preventDefault();
    isHoldingMic = false;
    await callAppTool('app_ptt_stop');
    setTimeout(() => refreshState(false), 180);
  };
  pttBtn.addEventListener('pointerdown', startHold);
  window.addEventListener('pointerup', endHold);
  window.addEventListener('pointercancel', endHold);

  $('pill-voice-mode').addEventListener('click', () => {
    const nxt = state?.config?.voice_mode === 'handsfree' ? 'ptt' : 'handsfree';
    persistSetting({ voice_mode: nxt });
  });

  $('pill-orb-mode').addEventListener('click', () => {
    const order = ['always', 'active', 'off'];
    const cur = state?.config?.gemini_orb_mode || 'always';
    const nxt = order[(order.indexOf(cur) + 1) % order.length];
    persistSetting({ gemini_orb_mode: nxt });
  });

  $('pill-mute').addEventListener('click', () => {
    const order = ['smart', 'always', 'silent'];
    const cur = state?.config?.reply_policy || 'smart';
    const nxt = order[(order.indexOf(cur) + 1) % order.length];
    persistSetting({ reply_policy: nxt });
  });

  $('pill-stop').addEventListener('click', async () => {
    await callAppTool('app_stop_speaking');
    refreshState(false);
  });

  $('cmd-send').addEventListener('click', handleTextSubmit);
  $('cmd-input').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') handleTextSubmit();
  });

  // Settings live eager-save listeners
  $('set-voice').addEventListener('change', (e) => persistSetting({ tts_voice: e.target.value }));
  $('set-reply-policy').addEventListener('change', (e) => persistSetting({ reply_policy: e.target.value }));
  $('set-rate').addEventListener('change', (e) => persistSetting({ tts_rate: e.target.value }));
  $('set-ptt-preset').addEventListener('change', (e) => {
    const keys = e.target.value.split(',').map((s) => s.trim()).filter(Boolean);
    if (keys.length) persistSetting({ ptt_keys: keys });
  });
  $('btn-capture-ptt').addEventListener('click', async () => {
    if (isCapturingHotkey) return;
    isCapturingHotkey = true;
    const btn = $('btn-capture-ptt');
    const stEl = $('ptt-capture-status');
    btn.classList.add('capturing');
    btn.textContent = '请按键...';
    stEl.textContent = '请按下想要的按键、组合键或鼠标侧键（6秒内，Esc 取消）...';
    try {
      const snap = await callAppTool('app_capture_ptt_key', { timeout_sec: 6.0 });
      if (snap) {
        state = snap;
        renderStatus(snap);
        renderSettingsControls(snap);
        if (snap.hotkey_capture_status) {
          stEl.textContent = snap.hotkey_capture_status;
        }
        if (snap.captured) {
          const saved = $('save-toast');
          if (saved) {
            saved.textContent = `✓ 热键已更新为 ${snap.ptt_label || snap.captured}`;
            saved.classList.add('show');
            setTimeout(() => saved.classList.remove('show'), 1800);
          }
        }
      }
    } catch (err) {
      stEl.textContent = '录入超时或失败，请重试';
    } finally {
      isCapturingHotkey = false;
      btn.classList.remove('capturing');
      btn.textContent = '🎯 录入按键';
    }
  });
  $('set-voice-mode').addEventListener('change', (e) => persistSetting({ voice_mode: e.target.value }));
  $('set-orb-mode').addEventListener('change', (e) => persistSetting({ gemini_orb_mode: e.target.value }));
  $('set-reflex').addEventListener('change', (e) => persistSetting({ local_reflex_enabled: e.target.checked }));
  $('set-overlay').addEventListener('change', (e) => persistSetting({ show_visual_overlay: e.target.checked }));
  $('set-muted').addEventListener('change', (e) => persistSetting({ tts_muted: e.target.checked }));
  $('set-in-dev').addEventListener('change', (e) => persistSetting({ input_device: e.target.value }));
  $('set-out-dev').addEventListener('change', (e) => persistSetting({ output_device: e.target.value }));

  $('btn-preview-voice').addEventListener('click', async () => {
    const vid = $('set-voice').value;
    $('preview-status').textContent = `正在准备试听 ${vid}...`;
    await callAppTool('app_preview_voice', { voice_id: vid });
  });
}

// Register MCP App handlers BEFORE connect() per spec
app.ontoolresult = (result) => {
  if (result?.structuredContent) {
    consecutiveErrors = 0;
    state = result.structuredContent;
    renderStatus(state);
    renderSettingsControls(state);
  }
};
app.onhostcontextchanged = (ctx) => applyLightTheme(ctx);

async function boot() {
  bindEvents();
  applyLightTheme(null);

  // Self-healing connect loop so startup never permanently fails
  while (true) {
    try {
      await app.connect();
      break;
    } catch (err) {
      setConnectionHealth(false, '自动重连中');
      $('status-text').textContent = '正在重连 Antigravity 宿主...';
      await new Promise((r) => setTimeout(r, 800));
    }
  }

  applyLightTheme(app.getHostContext());
  const caps = app.getHostCapabilities();
  canSendMessage = Boolean(caps?.message);
  if (!canSendMessage) {
    $('surface-notice').classList.remove('hidden');
  }

  await refreshState(true);
  scheduleNextPoll();
}

boot();
