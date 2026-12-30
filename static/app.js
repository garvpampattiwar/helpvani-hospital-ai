/* Helpvani Enterprise Suite — Complete Real-Time Client */

const $ = (id) => document.getElementById(id);
const workspace = $('workspace');
const leftRail = $('leftRail');
const rightInspector = $('rightInspector');
const drawerBackdrop = $('drawerBackdrop');
const chatScroll = $('chatScroll');
const chatContainer = $('chatContainer');
const chatForm = $('chatForm');
const input = $('messageInput');
const sendBtn = $('sendBtn');
const quickReplies = $('quickReplies');
const toast = $('toast');

/* Fresh session ID on every reload (signed-in users can reopen old threads from My History) */
localStorage.removeItem('smartassist_session');
let sessionId = makeSessionId();
let currentUser = null;
let currentMode = 'ai';
let currentView = 'chat';
let autoSpeak = false;
let feedbackRating = 5;
let activeAgentThread = null;
let agentsCache = [];
let seenMsgIds = new Set();
let pollTimer = null;
let recognition = null;
let isRecording = false;
const sessionStartMs = Date.now();
const latencyHistory = [];
const insightState = { count: 0, confidences: [], lastIntent: '—', mood: 'neutral' };

function makeSessionId() {
  return crypto.randomUUID
    ? crypto.randomUUID()
    : 'sess-' + Date.now() + '-' + Math.random().toString(16).slice(2);
}
$('sessionShort').textContent = sessionId.slice(0, 8);

/* Helpers */
function esc(str) {
  return String(str ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#039;'}[c]));
}
function fmtText(text) {
  return esc(text)
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\n/g, '<br>');
}
function fmtTime(iso) {
  const d = iso ? new Date(iso) : new Date();
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
}
function humanIntent(i) {
  return i ? i.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase()) : '—';
}
function scrollBottom(instant = false) {
  requestAnimationFrame(() => {
    if (instant) chatScroll.scrollTop = chatScroll.scrollHeight;
    else chatScroll.scrollTo({top: chatScroll.scrollHeight, behavior: 'smooth'});
  });
}
function showToast(msg) {
  toast.textContent = msg;
  toast.classList.add('show');
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => toast.classList.remove('show'), 2800);
}
async function api(url, opts = {}) {
  const res = await fetch(url, {credentials: 'same-origin', ...opts});
  let data = null;
  const ct = res.headers.get('content-type') || '';
  if (ct.includes('application/json')) data = await res.json();
  if (!res.ok) throw new Error((data && data.error) || `Request failed (${res.status})`);
  return data;
}

/* Modals & Drawers */
function openModal(id) {
  closeDrawers();
  const el = $(id);
  if (el) { el.classList.add('open'); el.setAttribute('aria-hidden', 'false'); }
}
function closeModal(id) {
  const el = $(id);
  if (el) { el.classList.remove('open'); el.setAttribute('aria-hidden', 'true'); }
}
document.querySelectorAll('[data-close]').forEach(btn => btn.addEventListener('click', () => closeModal(btn.dataset.close)));
document.querySelectorAll('.modal-overlay').forEach(ov => ov.addEventListener('click', e => { if (e.target === ov) closeModal(ov.id); }));
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    document.querySelectorAll('.modal-overlay.open').forEach(m => closeModal(m.id));
    closeDrawers();
  }
});

function closeDrawers() {
  leftRail.classList.remove('open');
  rightInspector.classList.remove('open');
  drawerBackdrop.classList.remove('open');
}
$('menuToggle').addEventListener('click', () => {
  leftRail.classList.add('open');
  rightInspector.classList.remove('open');
  drawerBackdrop.classList.add('open');
});
$('inspectorToggle').addEventListener('click', () => {
  if (window.innerWidth <= 1180) {
    rightInspector.classList.toggle('open');
    leftRail.classList.remove('open');
    drawerBackdrop.classList.toggle('open', rightInspector.classList.contains('open'));
  } else {
    workspace.classList.toggle('inspector-collapsed');
  }
});
$('inspectorClose').addEventListener('click', closeDrawers);
drawerBackdrop.addEventListener('click', closeDrawers);

/* Theme */
const savedTheme = localStorage.getItem('smartassist_theme') || 'light';
document.documentElement.setAttribute('data-theme', savedTheme);
$('themeToggle').addEventListener('click', () => {
  const next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
  document.documentElement.setAttribute('data-theme', next);
  localStorage.setItem('smartassist_theme', next);
});

/* View Navigation */
const VIEW_TITLES = {
  chat: 'Live Support Session',
  kb: 'Knowledge Base & RAG',
  agent: 'Agent Support Queue',
  admin: 'Admin Analytics Dashboard',
};
function isAdmin() {
  return currentUser && currentUser.role === 'admin';
}

function switchView(view) {
  if (view === 'admin' && !isAdmin()) { showToast('Admin access required'); return; }
  if (view === 'agent' && !isStaff()) { showToast('Agent access required'); return; }
  currentView = view;
  closeDrawers();
  document.querySelectorAll('.rail-item[data-view]').forEach(b => b.classList.toggle('active', b.dataset.view === view));
  document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
  const target = {chat: 'viewChat', kb: 'viewKb', agent: 'viewAgent', admin: 'viewAdmin'}[view];
  if (target) $(target).classList.add('active');
  $('viewTitle').textContent = VIEW_TITLES[view] || 'Helpvani';
  if (view === 'kb') { loadFaqs(); if (isStaff()) loadKbDocs(); }
  if (view === 'agent' && isStaff()) { loadAgentQueue(); loadAgentTickets(); loadAgentApts(); loadAgentDoctors(); loadAgentOrders(); }
  if (view === 'admin' && isAdmin()) { loadAdminAnalytics(activeRange); loadAdminUsers(); }
}
document.querySelectorAll('.rail-item[data-view]').forEach(btn => btn.addEventListener('click', () => switchView(btn.dataset.view)));

function isStaff() {
  return currentUser && (currentUser.role === 'admin' || currentUser.role === 'agent');
}

/* Track this browser's own session IDs so even guests always see their own history */
const MY_SESSIONS_KEY = 'smartassist_my_sessions';
function getMySessionIds() {
  try {
    const arr = JSON.parse(localStorage.getItem(MY_SESSIONS_KEY) || '[]');
    return Array.isArray(arr) ? arr.filter(Boolean) : [];
  } catch (_) { return []; }
}
function rememberMySession(sid) {
  if (!sid) return;
  const list = getMySessionIds().filter(id => id !== sid);
  list.unshift(sid);
  localStorage.setItem(MY_SESSIONS_KEY, JSON.stringify(list.slice(0, 50)));
}
function forgetMySession(sid) {
  const list = getMySessionIds().filter(id => id !== sid);
  localStorage.setItem(MY_SESSIONS_KEY, JSON.stringify(list));
}
async function claimMyGuestSessions() {
  const ids = getMySessionIds();
  if (!currentUser || !ids.length) return;
  try {
    await api('/api/conversations/claim', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ids}),
    });
  } catch (_) {}
}

/* Auth UI */
function applyUserUI() {
  const staff = isStaff();
  const admin = currentUser?.role === 'admin';
  $('authGuestBox').style.display = currentUser ? 'none' : '';
  $('authUserBox').style.display = currentUser ? '' : 'none';
  $('historyGroup').style.display = '';
  $('notifBtn').style.display = currentUser ? '' : 'none';
  document.querySelectorAll('.role-staff').forEach(el => { el.style.display = staff ? '' : 'none'; });
  document.querySelectorAll('.role-admin-only').forEach(el => { el.style.display = admin ? '' : 'none'; });

  if (currentUser) {
    $('userName').textContent = currentUser.name;
    $('userRole').textContent = currentUser.role;
    $('langSelect').value = currentUser.language || 'auto';
    $('agentAvailSelect').value = currentUser.availability || 'online';
    if (currentView === 'admin' && !admin) switchView('chat');
    if (currentView === 'agent' && !staff) switchView('chat');
    claimMyGuestSessions().finally(loadConversations);
    loadNotifications();
  } else {
    if (currentView === 'agent' || currentView === 'admin') switchView('chat');
    loadConversations();
  }
  loadTickets();
}

async function checkAuth() {
  try {
    const data = await api('/api/auth/me');
    currentUser = data.user;
  } catch (_) { currentUser = null; }
  applyUserUI();
}

$('openAuthBtn').addEventListener('click', () => openModal('authModal'));
document.querySelectorAll('[data-authtab]').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('[data-authtab]').forEach(b => b.classList.toggle('active', b === btn));
    $('loginForm').style.display = btn.dataset.authtab === 'login' ? '' : 'none';
    $('registerForm').style.display = btn.dataset.authtab === 'register' ? '' : 'none';
  });
});
document.querySelectorAll('[data-demo]').forEach(btn => {
  btn.addEventListener('click', () => {
    const [email, pw] = btn.dataset.demo.split('|');
    $('loginForm').email.value = email;
    $('loginForm').password.value = pw;
  });
});

$('loginForm').addEventListener('submit', async e => {
  e.preventDefault();
  $('loginStatus').textContent = 'Signing in…';
  try {
    const payload = Object.fromEntries(new FormData(e.target).entries());
    const data = await api('/api/auth/login', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
    currentUser = data.user;
    closeModal('authModal');
    e.target.reset();
    $('loginStatus').textContent = '';
    showToast(`Signed in as ${currentUser.name}`);
    applyUserUI();
  } catch (err) {
    $('loginStatus').style.color = 'var(--bad)';
    $('loginStatus').textContent = err.message;
  }
});

$('registerForm').addEventListener('submit', async e => {
  e.preventDefault();
  $('registerStatus').textContent = 'Creating account…';
  try {
    const payload = Object.fromEntries(new FormData(e.target).entries());
    const data = await api('/api/auth/register', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
    currentUser = data.user;
    closeModal('authModal');
    e.target.reset();
    $('registerStatus').textContent = '';
    showToast('Account created!');
    applyUserUI();
  } catch (err) {
    $('registerStatus').style.color = 'var(--bad)';
    $('registerStatus').textContent = err.message;
  }
});

$('logoutBtn').addEventListener('click', async () => {
  await api('/api/auth/logout', {method: 'POST'}).catch(() => {});
  currentUser = null;
  applyUserUI();
  showToast('Signed out');
});

/* Profile */
$('openProfileBtn').addEventListener('click', () => {
  if (!currentUser) return;
  const f = $('profileForm');
  f.name.value = currentUser.name;
  f.phone.value = currentUser.phone || '';
  f.language.value = currentUser.language || 'auto';
  f.new_password.value = '';
  $('profileStatus').textContent = '';
  openModal('profileModal');
});
$('profileForm').addEventListener('submit', async e => {
  e.preventDefault();
  try {
    const payload = Object.fromEntries(new FormData(e.target).entries());
    const data = await api('/api/profile', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
    currentUser = data.user;
    applyUserUI();
    $('profileStatus').style.color = 'var(--ok)';
    $('profileStatus').textContent = 'Profile updated.';
    setTimeout(() => closeModal('profileModal'), 800);
  } catch (err) {
    $('profileStatus').style.color = 'var(--bad)';
    $('profileStatus').textContent = err.message;
  }
});

/* Health Telemetry & Uptime */
setInterval(() => {
  const sec = Math.floor((Date.now() - sessionStartMs) / 1000);
  $('metricUptime').textContent = `${String(Math.floor(sec/60)).padStart(2,'0')}:${String(sec%60).padStart(2,'0')}`;
}, 1000);

function renderSparkline() {
  if (!latencyHistory.length) return;
  const w = 240, h = 42, pad = 4;
  const maxVal = Math.max(...latencyHistory, 20);
  const pts = latencyHistory.map((v, i) => [
    (latencyHistory.length === 1 ? w/2 : (i/(latencyHistory.length-1))*w).toFixed(1),
    (h - pad - (v/maxVal)*(h - pad*2)).toFixed(1),
  ]);
  const d = pts.map((p, i) => `${i===0?'M':'L'}${p[0]},${p[1]}`).join(' ');
  $('sparkLine').setAttribute('d', d);
  $('sparkArea').setAttribute('d', `${d} L${pts[pts.length-1][0]},${h} L${pts[0][0]},${h} Z`);
}

async function pingHealth() {
  const t0 = performance.now();
  try {
    const data = await api('/api/health');
    const ms = Math.max(1, Math.round(performance.now() - t0));
    latencyHistory.push(ms);
    if (latencyHistory.length > 20) latencyHistory.shift();
    const avg = Math.round(latencyHistory.reduce((a,b) => a+b, 0) / latencyHistory.length);
    $('metricLatency').textContent = ms + ' ms';
    $('headerLatency').textContent = avg + ' ms';
    $('lastPing').textContent = new Date().toLocaleTimeString([], {hour12: false});
    $('llmBadge').textContent = (data.llm_provider || 'local').toUpperCase();
    if (data.ensemble) {
      const e = data.ensemble;
      $('ensembleBadge').textContent = `${e.models_ready}/${e.models_total} Ready`;
      $('ensembleBadge').className = 'status-pill ' + (e.models_ready === e.models_total ? 'ok' : 'warn');
      $('ensembleModels').innerHTML = e.models.map(m => {
        const cls = m.status === 'ready' ? 'ok' : (m.status === 'loading' ? 'warn' : '');
        const label = m.status === 'ready' ? 'Ready' : (m.status === 'loading' ? 'Warming…' : 'Off');
        return `<div class="model-row"><span>${esc(m.name)}</span><span class="status-pill ${cls}">${label}</span></div>`;
      }).join('');
      if (e.neural_status === 'ready') {
        $('llmBadge').textContent = data.llm_provider !== 'local' ? `3+LLM` : '3-MODEL AI';
      } else {
        $('llmBadge').textContent = data.llm_provider !== 'local' ? `2+LLM` : '2-MODEL AI';
      }
    }
    $('kbDocCount').textContent = data.kb_documents ?? 0;
    $('faqCount').textContent = data.faqs ?? 0;
    $('healthPill').textContent = 'Operational';
    $('healthPill').className = 'status-pill ok';
    $('railDot').className = 'dot dot-ok';
    $('railStatusText').textContent = `Connected · ${ms}ms`;
    renderSparkline();
  } catch (_) {
    $('metricLatency').textContent = 'Offline';
    $('healthPill').textContent = 'Offline';
    $('healthPill').className = 'status-pill bad';
    $('railDot').className = 'dot dot-bad';
    $('railStatusText').textContent = 'Disconnected';
  }
}
pingHealth();
setInterval(pingHealth, 8000);

/* ============================================================
   FULL HANDS-FREE VOICE ASSISTANT (STT + TTS + Live Waveform)
   ============================================================ */
const voiceState = {
  open: false,
  mode: 'idle', // idle | listening | thinking | speaking
  activeSession: false,
  muted: false,
  lastReplyText: '',
  lastReplyLang: 'en',
  recognition: null,
  audioCtx: null,
  analyser: null,
  micStream: null,
  rafId: null,
  finalTranscript: '',
  restartTimer: null,
  keepAliveTimer: null,
};

function cleanForSpeech(raw) {
  return String(raw || '')
    .replace(/\*\*/g, '')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/[#•|]/g, ', ')
    .replace(/\n+/g, '. ')
    .replace(/\s+/g, ' ')
    .trim();
}

function getAvailableVoices() {
  return ('speechSynthesis' in window) ? window.speechSynthesis.getVoices() : [];
}

function populateVoicePicker() {
  const sel = $('voiceSelect');
  if (!sel) return;
  const current = sel.value;
  const voices = getAvailableVoices();
  const options = ['<option value="">Auto best voice</option>'];
  voices.forEach((v, idx) => {
    const tag = v.lang || '';
    if (/^(hi|en)/i.test(tag)) {
      options.push(`<option value="${idx}">${esc(v.name)} (${esc(tag)})</option>`);
    }
  });
  sel.innerHTML = options.join('');
  if (current) sel.value = current;
}
if ('speechSynthesis' in window) {
  populateVoicePicker();
  window.speechSynthesis.onvoiceschanged = populateVoicePicker;
}

function pickBestVoice(isHindi) {
  const sel = $('voiceSelect');
  const voices = getAvailableVoices();
  if (sel && sel.value !== '' && voices[Number(sel.value)]) {
    return voices[Number(sel.value)];
  }
  const preferred = isHindi
    ? ['hi-IN', 'hi_IN', 'hi']
    : ['en-IN', 'en_IN', 'en-GB', 'en-US', 'en'];
  for (const code of preferred) {
    const found = voices.find(v => (v.lang || '').toLowerCase().startsWith(code.toLowerCase()));
    if (found) return found;
  }
  return null;
}

function speakText(raw, lang = 'en', onDone = null) {
  if (!('speechSynthesis' in window)) {
    showToast('Text-to-speech not supported in this browser');
    if (onDone) onDone();
    return;
  }
  stopSpeaking();
  const clean = cleanForSpeech(raw);
  if (!clean) { if (onDone) onDone(); return; }

  const isHindi = lang === 'hi' || /[\u0900-\u097F]/.test(clean);
  const utt = new SpeechSynthesisUtterance(clean);
  utt.lang = isHindi ? 'hi-IN' : 'en-IN';
  const voice = pickBestVoice(isHindi);
  if (voice) utt.voice = voice;
  utt.rate = parseFloat($('voiceRate')?.value || '1.0') || 1.0;

  let finished = false;
  const finish = () => {
    if (finished) return;
    finished = true;
    clearInterval(voiceState.keepAliveTimer);
    voiceState.keepAliveTimer = null;
    if (onDone) onDone();
  };

  utt.onend = finish;
  utt.onerror = finish;

  // Small settle delay avoids Chrome/Edge dropping utterance right after cancel()
  setTimeout(() => {
    try {
      window.speechSynthesis.speak(utt);
      // Chrome pause/resume keepalive prevents >15s utterances from silently stopping
      voiceState.keepAliveTimer = setInterval(() => {
        if (!window.speechSynthesis.speaking) {
          clearInterval(voiceState.keepAliveTimer);
          voiceState.keepAliveTimer = null;
        } else if (!window.speechSynthesis.paused) {
          window.speechSynthesis.pause();
          window.speechSynthesis.resume();
        }
      }, 10000);
    } catch (_) {
      finish();
    }
  }, 60);
}

function stopSpeaking() {
  clearInterval(voiceState.keepAliveTimer);
  voiceState.keepAliveTimer = null;
  if ('speechSynthesis' in window) {
    try { window.speechSynthesis.cancel(); } catch (_) {}
  }
}

function setVoiceMode(mode, labelText) {
  voiceState.mode = mode;
  $('voiceOrb').dataset.state = mode;
  const labels = {
    idle: 'Tap the orb or Start to speak',
    listening: 'Listening… speak naturally',
    thinking: 'Thinking…',
    speaking: 'Speaking… tap orb to interrupt',
  };
  $('voiceStateLabel').textContent = labelText || labels[mode] || mode;
  $('voiceInterruptBtn').disabled = (mode === 'idle');
  $('voiceToggleBtn').textContent = voiceState.activeSession ? 'Pause Voice' : 'Start Listening';
}

/* Live Web Audio Microphone Waveform */
async function startWaveform() {
  if (voiceState.rafId) return;
  const canvas = $('voiceWave');
  const ctx2d = canvas.getContext('2d');
  const bars = 28;

  try {
    if (!voiceState.micStream && navigator.mediaDevices?.getUserMedia) {
      voiceState.micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    }
    if (voiceState.micStream && !voiceState.audioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (AC) {
        voiceState.audioCtx = new AC();
        const src = voiceState.audioCtx.createMediaStreamSource(voiceState.micStream);
        voiceState.analyser = voiceState.audioCtx.createAnalyser();
        voiceState.analyser.fftSize = 64;
        src.connect(voiceState.analyser);
      }
    }
  } catch (_) {
    // Graceful fallback: animated synthetic waveform bars still render
  }

  const freqData = voiceState.analyser ? new Uint8Array(voiceState.analyser.frequencyBinCount) : null;
  const draw = () => {
    voiceState.rafId = requestAnimationFrame(draw);
    const w = canvas.width, h = canvas.height;
    ctx2d.clearRect(0, 0, w, h);
    const gap = 5;
    const bw = (w - gap * (bars - 1)) / bars;
    const t = performance.now() / 180;
    const styles = getComputedStyle(document.documentElement);
    const color = voiceState.mode === 'listening'
      ? (styles.getPropertyValue('--ok').trim() || '#10b981')
      : voiceState.mode === 'thinking'
      ? (styles.getPropertyValue('--warn').trim() || '#f59e0b')
      : (styles.getPropertyValue('--accent').trim() || '#2563eb');

    if (voiceState.analyser && freqData && voiceState.mode === 'listening') {
      voiceState.analyser.getByteFrequencyData(freqData);
    }

    ctx2d.fillStyle = color;
    for (let i = 0; i < bars; i++) {
      let amp = 0.08;
      if (voiceState.mode === 'listening' && freqData) {
        const val = freqData[i % freqData.length] / 255;
        amp = Math.max(0.12, val);
      } else if (voiceState.mode === 'speaking') {
        amp = 0.18 + Math.abs(Math.sin(t * 1.4 + i * 0.45)) * 0.65;
      } else if (voiceState.mode === 'thinking') {
        amp = 0.14 + Math.abs(Math.sin(t + i * 0.3)) * 0.25;
      } else {
        amp = 0.08 + Math.abs(Math.sin(t * 0.4 + i * 0.3)) * 0.06;
      }
      const bh = Math.max(4, amp * (h - 6));
      const x = i * (bw + gap);
      const y = (h - bh) / 2;
      ctx2d.beginPath();
      if (ctx2d.roundRect) ctx2d.roundRect(x, y, bw, bh, 3);
      else ctx2d.rect(x, y, bw, bh);
      ctx2d.fill();
    }
  };
  draw();
}

function stopWaveform() {
  if (voiceState.rafId) { cancelAnimationFrame(voiceState.rafId); voiceState.rafId = null; }
  if (voiceState.micStream) {
    voiceState.micStream.getTracks().forEach(t => t.stop());
    voiceState.micStream = null;
  }
  if (voiceState.audioCtx) {
    voiceState.audioCtx.close().catch(() => {});
    voiceState.audioCtx = null;
    voiceState.analyser = null;
  }
}

function getVoiceRecognitionLang() {
  const vl = $('voiceLangSelect').value;
  if (vl && vl !== 'auto') return vl;
  const appLang = $('langSelect').value;
  return appLang === 'hi' ? 'hi-IN' : 'en-IN';
}

function stopVoiceRecognition() {
  clearTimeout(voiceState.restartTimer);
  voiceState.restartTimer = null;
  if (voiceState.recognition) {
    try { voiceState.recognition.onend = null; voiceState.recognition.stop(); } catch (_) {}
    voiceState.recognition = null;
  }
}

function handleVoiceCommand(text) {
  const hasDevanagari = /[\u0900-\u097F]/.test(text);
  // Strip punctuation and collapse repeated words (e.g. "Wait, wait, wait." -> "wait")
  const normalized = text
    .toLowerCase()
    .replace(/[.,!?;:'"()\-—]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  const tokens = normalized.split(' ').filter(Boolean);
  const unique = [...new Set(tokens)];
  const collapsed = unique.join(' ');
  const isHindi = hasDevanagari || /\b(ruko|ruk|band|chup|alvida|sun|phir|dobara|nayi|kuch|nahi|chhodo|ek|min|minute)\b/.test(normalized);

  // 1. Ignore filler sounds/hesitations silently in hands-free mode
  const fillers = new Set(['um', 'uh', 'uhh', 'hmm', 'hm', 'er', 'ah', 'oh', 'ha', 'han', 'haan', 'ok', 'okay', 'achha', 'accha', 'like']);
  if (tokens.length > 0 && tokens.every(t => fillers.has(t))) {
    if (voiceState.activeSession && $('voiceHandsFree').checked) {
      setVoiceMode('listening', 'Listening… go ahead');
      voiceState.restartTimer = setTimeout(() => startVoiceListening(), 220);
    }
    return true;
  }

  // 2. Wait / Stop / Pause / Hold on (handles "wait wait wait", "hold on!", "ruko", "ek minute")
  const waitWords = new Set(['wait', 'hold', 'on', 'stop', 'pause', 'quiet', 'chup', 'ruko', 'ruk', 'jao', 'please', 'pls', 'sec', 'second', 'minute', 'moment', 'just', 'one', 'a', 'ek', 'no', 'hey', 'bro', 'hang', 'bhai']);
  const hasWaitTrigger = /\b(wait|hold on|hang on|stop|pause|quiet|chup|ruko|ruk jao|band karo|one sec|one second|ek minute|ek second|just a sec|just a second|just a moment)\b/.test(normalized);
  if (hasWaitTrigger && tokens.length <= 6 && tokens.every(t => waitWords.has(t) || t === 'band' || t === 'karo')) {
    voiceState.activeSession = false;
    stopSpeaking();
    stopVoiceRecognition();
    const waitReply = isHindi
      ? 'ठीक है, मैं इंतज़ार कर रहा हूँ। तैयार होने पर Start दबाएं।'
      : "Sure, take your time. I'm paused — tap Start whenever you're ready.";
    $('voiceBotText').textContent = waitReply;
    setVoiceMode('idle', 'Paused — tap Start when ready');
    if (!voiceState.muted) {
      speakText(waitReply, isHindi ? 'hi' : 'en');
    }
    return true;
  }

  // 3. Repeat last answer
  if (/\b(repeat|say again|pardon|what did you say|phir se bolo|dobara bolo|again please)\b/.test(normalized)) {
    if (voiceState.lastReplyText) {
      respondVoiceOnly(voiceState.lastReplyText, voiceState.lastReplyLang);
    } else {
      respondVoiceOnly(isHindi ? 'अभी दोहराने के लिए कोई पिछला उत्तर नहीं है।' : "There's no previous reply to repeat yet.", isHindi ? 'hi' : 'en');
    }
    return true;
  }

  // 4. Cancel / Nevermind
  if (/\b(never mind|nevermind|cancel that|chhodo|kuch nahi|nothing)\b/.test(normalized) && tokens.length <= 4) {
    respondVoiceOnly(isHindi ? 'कोई बात नहीं। जब ज़रूरत हो बताइए।' : 'No problem. Let me know whenever you need help.', isHindi ? 'hi' : 'en');
    return true;
  }

  // 5. Audio / Presence check ("can you hear me", "hello", "sun rahe ho")
  if (/\b(can you hear me|hear me|are you there|are you listening|sun rahe ho|sun pa rahe ho|awaaz aa rahi)\b/.test(normalized)) {
    respondVoiceOnly(
      isHindi ? 'जी हाँ, मैं आपको बिल्कुल साफ़ सुन रहा हूँ। बताइए क्या मदद करूँ?' : 'Yes, I can hear you clearly. How can I help you today?',
      isHindi ? 'hi' : 'en'
    );
    return true;
  }

  // 6. Short greeting for snappy voice feel
  if (['hi', 'hello', 'hey', 'namaste', 'good morning', 'good evening'].includes(collapsed)) {
    respondVoiceOnly(
      isHindi ? 'नमस्ते! बताइए मैं आपकी क्या सहायता करूँ?' : 'Hello! How can I help you today?',
      isHindi ? 'hi' : 'en'
    );
    return true;
  }

  // 7. Exit / Close assistant
  if (/\b(exit|close voice|band kar do|alvida|goodbye|bye)\b/.test(normalized) && tokens.length <= 4) {
    const byeMsg = isHindi ? 'अलविदा! वॉइस असिस्टेंट बंद किया जा रहा है।' : 'Goodbye! Closing voice assistant.';
    $('voiceBotText').textContent = byeMsg;
    if (!voiceState.muted) speakText(byeMsg, isHindi ? 'hi' : 'en', () => closeVoiceAssistant());
    else closeVoiceAssistant();
    return true;
  }

  // 8. Theme commands
  if (/\b(dark mode|night mode)\b/.test(normalized)) {
    document.documentElement.setAttribute('data-theme', 'dark');
    localStorage.setItem('smartassist_theme', 'dark');
    respondVoiceOnly('Switched to dark mode.', 'en');
    return true;
  }
  if (/\blight mode\b/.test(normalized)) {
    document.documentElement.setAttribute('data-theme', 'light');
    localStorage.setItem('smartassist_theme', 'light');
    respondVoiceOnly('Switched to light mode.', 'en');
    return true;
  }

  // 9. Workflow shortcuts
  if (/\b(new chat|start over|clear chat|nayi chat)\b/.test(normalized)) {
    startFreshChat();
    respondVoiceOnly(isHindi ? 'नई बातचीत शुरू हो गई है।' : 'Started a fresh conversation.', isHindi ? 'hi' : 'en');
    return true;
  }
  if (/\b(create ticket|open ticket|new ticket)\b/.test(normalized)) {
    closeVoiceAssistant();
    openModal('ticketModal');
    showToast('Opened ticket form');
    return true;
  }
  if (/\b(connect to agent|human agent|live agent|talk to agent)\b/.test(normalized)) {
    closeVoiceAssistant();
    triggerHandoff();
    return true;
  }
  return false;
}

function respondVoiceOnly(text, lang) {
  voiceState.lastReplyText = text;
  voiceState.lastReplyLang = lang;
  $('voiceBotText').textContent = text;
  $('voiceReplayBtn').style.display = '';
  if (voiceState.muted || !voiceState.open) {
    if (voiceState.activeSession && $('voiceHandsFree').checked) startVoiceListening();
    else setVoiceMode('idle');
    return;
  }
  setVoiceMode('speaking');
  speakText(text, lang, () => {
    if (voiceState.open && voiceState.activeSession && $('voiceHandsFree').checked) {
      voiceState.restartTimer = setTimeout(() => startVoiceListening(), 260);
    } else {
      setVoiceMode('idle');
    }
  });
}

async function processVoiceQuery(text) {
  const clean = (text || '').trim();
  if (!clean) return;
  $('voiceError').textContent = '';
  $('voiceUserText').textContent = clean;
  if (handleVoiceCommand(clean)) return;

  stopVoiceRecognition();
  setVoiceMode('thinking', 'Helpvani is thinking…');
  const reply = await sendMessage(clean, { silentVoice: true });
  if (!voiceState.open) return;

  if (!reply) {
    setVoiceMode('idle', 'Could not get a reply — try again');
    return;
  }
  const isFallback = reply.intent === 'fallback';
  const spokenText = isFallback
    ? (reply.language === 'hi'
        ? 'माफ़ कीजिए, मैं यह ठीक से समझ नहीं पाया। आप ऑर्डर, रिफंड, रिटर्न या पेमेंट के बारे में पूछ सकते हैं।'
        : "Sorry, I didn't catch that. Try asking about an order, refund, return, payment, or say connect to agent.")
    : reply.text;
  const plain = cleanForSpeech(spokenText || '');
  voiceState.lastReplyText = plain;
  voiceState.lastReplyLang = reply.language || 'en';
  $('voiceBotText').textContent = spokenText || '';
  $('voiceReplayBtn').style.display = '';

  if (voiceState.muted) {
    if (voiceState.activeSession && $('voiceHandsFree').checked) {
      voiceState.restartTimer = setTimeout(() => startVoiceListening(), 400);
    } else {
      setVoiceMode('idle');
    }
    return;
  }
  setVoiceMode('speaking');
  speakText(spokenText, reply.language || 'en', () => {
    if (voiceState.open && voiceState.activeSession && $('voiceHandsFree').checked) {
      voiceState.restartTimer = setTimeout(() => startVoiceListening(), 280);
    } else {
      setVoiceMode('idle');
    }
  });
}

function startVoiceListening() {
  if (!voiceState.open) return;
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) {
    $('voiceError').textContent = 'Speech-to-text requires Chrome or Edge. You can still type below and hear spoken replies.';
    voiceState.activeSession = false;
    setVoiceMode('idle', 'Voice input unsupported in this browser');
    return;
  }

  stopSpeaking();
  stopVoiceRecognition();
  $('voiceError').textContent = '';
  voiceState.finalTranscript = '';
  voiceState.activeSession = true;

  const rec = new SR();
  rec.lang = getVoiceRecognitionLang();
  rec.interimResults = true;
  rec.continuous = false;
  rec.maxAlternatives = 1;
  voiceState.recognition = rec;

  rec.onstart = () => {
    setVoiceMode('listening');
    startWaveform();
  };

  rec.onresult = (e) => {
    let interim = '';
    let finalChunk = '';
    for (let i = e.resultIndex; i < e.results.length; i++) {
      const chunk = e.results[i][0].transcript;
      if (e.results[i].isFinal) finalChunk += chunk;
      else interim += chunk;
    }
    if (finalChunk) voiceState.finalTranscript += ' ' + finalChunk;
    const shown = (voiceState.finalTranscript + ' ' + interim).trim();
    if (shown) $('voiceUserText').textContent = shown;
  };

  rec.onerror = (e) => {
    if (e.error === 'not-allowed' || e.error === 'service-not-allowed') {
      $('voiceError').textContent = 'Microphone permission blocked. Allow mic access in browser settings and retry.';
      voiceState.activeSession = false;
      setVoiceMode('idle', 'Microphone blocked');
    } else if (e.error === 'audio-capture') {
      $('voiceError').textContent = 'No microphone detected. Check your audio device.';
      voiceState.activeSession = false;
      setVoiceMode('idle', 'No microphone found');
    } else if (e.error === 'network') {
      $('voiceError').textContent = 'Speech recognition network error. You can type below instead.';
      voiceState.activeSession = false;
      setVoiceMode('idle', 'Speech service error');
    }
    // 'no-speech' and 'aborted' are handled gracefully in onend
  };

  rec.onend = () => {
    const spoken = voiceState.finalTranscript.trim();
    voiceState.finalTranscript = '';
    voiceState.recognition = null;
    if (spoken) {
      processVoiceQuery(spoken);
      return;
    }
    if (voiceState.open && voiceState.activeSession && $('voiceHandsFree').checked && voiceState.mode === 'listening') {
      voiceState.restartTimer = setTimeout(() => startVoiceListening(), 350);
    } else if (voiceState.mode === 'listening') {
      voiceState.activeSession = false;
      setVoiceMode('idle');
    }
  };

  try {
    rec.start();
  } catch (_) {
    setVoiceMode('idle', 'Tap Start to try again');
  }
}

function openVoiceAssistant(autoStart = true) {
  closeDrawers();
  voiceState.open = true;
  $('voiceError').textContent = '';
  populateVoicePicker();
  // Sync language dropdown from main app
  const appLang = $('langSelect').value;
  $('voiceLangSelect').value = appLang === 'hi' ? 'hi-IN' : appLang === 'en' ? 'en-IN' : 'auto';
  openModal('voiceModal');
  startWaveform();
  if (autoStart) startVoiceListening();
  else setVoiceMode('idle');
}

function closeVoiceAssistant() {
  voiceState.open = false;
  voiceState.activeSession = false;
  stopSpeaking();
  stopVoiceRecognition();
  stopWaveform();
  setVoiceMode('idle');
  closeModal('voiceModal');
}

$('openVoiceBtn').addEventListener('click', () => openVoiceAssistant(true));
const heroVoiceBtn = $('heroVoiceBtn');
if (heroVoiceBtn) heroVoiceBtn.addEventListener('click', () => openVoiceAssistant(true));
$('closeVoiceBtn').addEventListener('click', closeVoiceAssistant);
$('voiceModal').addEventListener('click', e => { if (e.target === $('voiceModal')) closeVoiceAssistant(); });
document.addEventListener('keydown', e => { if (e.key === 'Escape' && voiceState.open) closeVoiceAssistant(); });

$('voiceOrb').addEventListener('click', () => {
  if (voiceState.mode === 'speaking') {
    // Barge-in interrupt
    stopSpeaking();
    startVoiceListening();
  } else if (voiceState.mode === 'listening') {
    voiceState.activeSession = false;
    stopVoiceRecognition();
    setVoiceMode('idle', 'Paused — tap orb to resume');
  } else {
    startVoiceListening();
  }
});

$('voiceToggleBtn').addEventListener('click', () => {
  if (voiceState.activeSession) {
    voiceState.activeSession = false;
    stopSpeaking();
    stopVoiceRecognition();
    setVoiceMode('idle', 'Paused — tap Start to continue');
  } else {
    startVoiceListening();
  }
});

$('voiceInterruptBtn').addEventListener('click', () => {
  stopSpeaking();
  stopVoiceRecognition();
  voiceState.activeSession = false;
  setVoiceMode('idle', 'Stopped');
});

$('voiceMuteBtn').addEventListener('click', () => {
  voiceState.muted = !voiceState.muted;
  $('voiceMuteBtn').setAttribute('aria-pressed', String(voiceState.muted));
  $('voiceMuteBtn').textContent = voiceState.muted ? 'Unmute' : 'Mute';
  if (voiceState.muted) stopSpeaking();
  showToast(voiceState.muted ? 'Voice replies muted' : 'Voice replies unmuted');
});

$('voiceRate').addEventListener('input', e => {
  $('voiceRateVal').textContent = parseFloat(e.target.value).toFixed(1) + '×';
});

$('voiceReplayBtn').addEventListener('click', () => {
  if (!voiceState.lastReplyText) return;
  setVoiceMode('speaking');
  speakText(voiceState.lastReplyText, voiceState.lastReplyLang, () => setVoiceMode('idle'));
});

$('voiceLangSelect').addEventListener('change', e => {
  const v = e.target.value;
  $('langSelect').value = v === 'hi-IN' ? 'hi' : v === 'en-IN' ? 'en' : 'auto';
  if (voiceState.activeSession && voiceState.mode === 'listening') startVoiceListening();
});

$('voiceFallbackForm').addEventListener('submit', e => {
  e.preventDefault();
  const q = $('voiceFallbackInput').value.trim();
  if (!q) return;
  $('voiceFallbackInput').value = '';
  processVoiceQuery(q);
});

$('autoSpeakBtn').addEventListener('click', () => {
  autoSpeak = !autoSpeak;
  $('autoSpeakBtn').classList.toggle('active', autoSpeak);
  showToast(autoSpeak ? 'Auto voice reply ON' : 'Auto voice reply OFF');
});

/* Quick single-shot mic button inside composer */
$('micBtn').addEventListener('click', () => {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) { openVoiceAssistant(false); return; }
  if (isRecording && recognition) { recognition.stop(); return; }
  recognition = new SR();
  const selLang = $('langSelect').value;
  recognition.lang = selLang === 'hi' ? 'hi-IN' : 'en-IN';
  recognition.interimResults = true;
  let captured = '';
  recognition.onstart = () => { isRecording = true; $('micBtn').classList.add('recording'); $('micLabel').textContent = 'Listening…'; };
  recognition.onresult = (e) => {
    captured = Array.from(e.results).map(r => r[0].transcript).join('');
    input.value = captured;
    autoResize();
  };
  recognition.onerror = (e) => {
    showToast(e.error === 'not-allowed' ? 'Allow microphone permission in browser' : 'Microphone error: ' + e.error);
  };
  recognition.onend = () => {
    isRecording = false;
    $('micBtn').classList.remove('recording');
    $('micLabel').textContent = 'Voice';
    if (input.value.trim()) sendMessage();
  };
  recognition.start();
});

/* Analytics update */
function updateInsights({ intent, confidence, sentiment } = {}) {
  if (intent) insightState.lastIntent = humanIntent(intent);
  if (typeof confidence === 'number') insightState.confidences.push(confidence);
  if (sentiment) insightState.mood = sentiment;
  $('insightCount').textContent = String(insightState.count);
  $('insightIntent').textContent = insightState.lastIntent;
  const avg = insightState.confidences.length
    ? Math.round((insightState.confidences.reduce((a,b)=>a+b,0) / insightState.confidences.length) * 100)
    : null;
  $('insightConf').textContent = avg !== null ? avg + '%' : '—';
  $('insightConfBar').style.width = (avg ?? 0) + '%';
  $('insightMood').textContent = insightState.mood;
  $('insightMood').className = 'sentiment-badge ' + insightState.mood;
}

/* Order & Ticket cards */
function buildOrderCard(o) {
  const stages = o.stages || ['Confirmed', 'Packed', 'In transit', 'Out for delivery', 'Delivered'];
  const short = ['Confirmed', 'Packed', 'Transit', 'Out', 'Delivered'];
  const idx = typeof o.stage_index === 'number' ? o.stage_index : 0;
  const steps = stages.map((lbl, i) => `<div class="step ${i<idx?'done':i===idx?'active':''}" title="${esc(lbl)}"><span class="step-dot"></span><span>${esc(short[i])}</span></div>`).join('');
  const itemsHtml = o.items_summary
    ? `<div style="grid-column:1/-1"><small>Item</small><strong>${esc(o.items_summary)}${o.total_amount ? ` · ₹${Number(o.total_amount).toLocaleString('en-IN')}` : ''}</strong></div>`
    : '';
  return `<div class="data-card">
    <div class="data-card-head"><span class="data-card-title">${esc(o.order_id)}</span><span class="status-pill ok">${esc(o.status)}</span></div>
    <div class="data-card-body">
      <div class="timeline">${steps}</div>
      <div class="kv-grid">
        ${itemsHtml}
        <div><small>Carrier</small><strong>${esc(o.carrier)}</strong></div>
        <div><small>ETA</small><strong>${esc(o.eta)}</strong></div>
        <div><small>Location</small><strong>${esc(o.location)}</strong></div>
        <div><small>Tracking #</small><strong class="mono">${esc(o.tracking)}</strong></div>
      </div>
    </div>
    <div class="data-card-foot"><button type="button" class="copy-link" data-copy="${esc(o.tracking)}">Copy tracking #</button></div>
  </div>`;
}
function buildAptCard(a) {
  const stages = a.stages || ['Booked', 'Confirmed', 'Sample Collected', 'Testing', 'Report Ready'];
  const short = ['Booked', 'Confirmed', 'Sample', 'Testing', 'Ready'];
  const idx = typeof a.stage_index === 'number' ? a.stage_index : 0;
  const steps = stages.map((lbl, i) => `<div class="step ${i<idx?'done':i===idx?'active':''}" title="${esc(lbl)}"><span class="step-dot"></span><span>${esc(short[i])}</span></div>`).join('');
  return `<div class="data-card">
    <div class="data-card-head"><span class="data-card-title">🏥 ${esc(a.apt_id)}</span><span class="status-pill ok">${esc(a.status)}</span></div>
    <div class="data-card-body">
      <div class="timeline">${steps}</div>
      <div class="kv-grid">
        <div style="grid-column:1/-1"><small>Test / Consultation</small><strong>${esc(a.test_or_reason)}</strong></div>
        <div><small>Doctor</small><strong>${esc(a.doctor_name)}</strong></div>
        <div><small>Department</small><strong>${esc(a.department)}</strong></div>
        <div><small>Room / Lab</small><strong>${esc(a.room_or_lab)}</strong></div>
        <div><small>Slot</small><strong>${esc(a.slot_time)}</strong></div>
        ${a.report_note ? `<div style="grid-column:1/-1"><small>Lab / Desk Note</small><strong>${esc(a.report_note)}</strong></div>` : ''}
      </div>
    </div>
    <div class="data-card-foot"><button type="button" class="copy-link" data-copy="${esc(a.apt_id)}">Copy APT ID</button></div>
  </div>`;
}

function buildDoctorsCard(doctors) {
  if (!doctors || !doctors.length) return '';
  return `<div class="doctor-grid">${doctors.map(d => `
    <div class="doctor-card">
      <div class="doctor-card-head">
        <strong>${esc(d.name)}</strong>
        <span class="status-pill ${d.available ? 'ok' : ''}">${d.available ? 'Available' : 'Off Duty'}</span>
      </div>
      <span class="dept-pill" style="align-self:flex-start">${esc(d.department)}</span>
      <small>${esc(d.qualification)}</small>
      <span>${esc(d.opd_days)} · ${esc(d.opd_time)}</span>
      <small>${esc(d.room)}${d.fee ? ` · ₹${Number(d.fee).toLocaleString('en-IN')}` : ' · Diagnostics'}</small>
    </div>`).join('')}</div>`;
}

function buildTicketCard(t) {
  const pCls = 'priority-' + esc(t.priority || 'medium');
  return `<div class="data-card">
    <div class="data-card-head"><span class="data-card-title">${esc(t.ticket_no)}</span><span class="status-pill ok ${pCls}">${esc(t.status)} · ${esc(t.priority)}</span></div>
    <div class="data-card-body"><div class="kv-grid"><div><small>Subject</small><strong>${esc(t.subject)}</strong></div><div><small>Created</small><strong>${esc(fmtTime(t.created_at) || 'Just now')}</strong></div></div></div>
    <div class="data-card-foot"><button type="button" class="copy-link" data-copy="${esc(t.ticket_no)}">Copy ticket ID</button></div>
  </div>`;
}

/* Message Renderer */
function addMessage(role, text, meta = {}) {
  if (meta.id && seenMsgIds.has(meta.id)) return;
  if (meta.id) seenMsgIds.add(meta.id);
  const el = document.createElement('article');
  const isUser = role === 'user';
  const isAgent = role === 'agent';
  el.className = 'msg ' + (isUser ? 'user' : 'bot');
  const time = fmtTime(meta.timestamp);

  if (meta.intent === 'emergency') el.classList.add('emergency-msg');
  if (isUser) {
    el.innerHTML = `<div class="msg-avatar user-avatar">YOU</div>
      <div class="msg-body"><div class="msg-meta"><time>${time}</time><strong>You</strong></div>
      <div class="msg-surface"><p>${fmtText(text)}</p></div></div>`;
  } else {
    const extra = meta.appointment ? buildAptCard(meta.appointment)
      : meta.doctors ? buildDoctorsCard(meta.doctors)
      : meta.order ? buildOrderCard(meta.order)
      : meta.ticket ? buildTicketCard(meta.ticket)
      : '';
    const srcs = (meta.sources && meta.sources.length)
      ? `<div class="source-chips">${meta.sources.map(s => `<span class="source-chip">📄 ${esc(s.title)} (${Math.round((s.score||0)*100)}%)</span>`).join('')}</div>`
      : '';
    const votesHtml = (meta.ensemble && meta.ensemble.model_votes && meta.ensemble.model_votes.length)
      ? `<details class="votes-details"><summary>⚡ Ensemble agreement ${esc(meta.ensemble.agreement)} · View model votes</summary><div class="votes-grid">${meta.ensemble.model_votes.map(v => `<div class="vote-item"><span>${esc(v.model)}</span><span><code>${esc(v.intent)}</code> ${v.weight > 0 ? Math.round((v.confidence||0)*100)+'%' : ''}</span></div>`).join('')}</div></details>`
      : '';
    const tags = [];
    if (meta.intent) {
      const pct = typeof meta.confidence === 'number' ? ` · ${Math.round(meta.confidence*100)}%` : '';
      tags.push(`<span class="intent-tag">${esc(humanIntent(meta.intent))}${pct}</span>`);
    }
    if (meta.sentiment && meta.sentiment !== 'neutral') tags.push(`<span class="sentiment-badge ${esc(meta.sentiment)}">${esc(meta.sentiment)}</span>`);
    const rateBtns = meta.id ? `
      <button type="button" class="msg-act-btn ${meta.rating===1?'active':''}" data-rate="${meta.id}" data-val="1" title="Helpful">👍</button>
      <button type="button" class="msg-act-btn ${meta.rating===-1?'active':''}" data-rate="${meta.id}" data-val="-1" title="Not helpful">👎</button>` : '';
    el.innerHTML = `<div class="msg-avatar ${isAgent?'agent-avatar':'bot-avatar-wrap'}">${isAgent?'AG':'<img src="/helpvani-avatar.svg" alt="Helpvani" class="bot-avatar-img" />'}</div>
      <div class="msg-body">
        <div class="msg-meta"><strong>${isAgent?'Support Agent':'Helpvani'}</strong><span class="role-tag ${isAgent?'agent-tag':''}">${isAgent?'Agent':'AI'}</span>${tags.join('')}<time>${time}</time></div>
        <div class="msg-surface"><p>${fmtText(text)}</p>${extra}${srcs}${votesHtml}</div>
        <div class="msg-actions">
          <button type="button" class="msg-act-btn" data-speak="${esc(text)}" data-lang="${esc(meta.language||'en')}">🔊 Listen</button>
          ${rateBtns}
        </div>
      </div>`;
  }
  chatContainer.appendChild(el);
  if (!meta.skipCount) {
    insightState.count += 1;
    updateInsights(isUser ? {} : meta);
  }
  if (!meta.skipScroll) scrollBottom();
}

function showTyping() {
  const el = document.createElement('article');
  el.className = 'msg bot'; el.id = 'typingRow';
  el.innerHTML = `<img src="/helpvani-avatar.svg" alt="Helpvani" class="msg-avatar bot-avatar-img" /><div class="msg-body"><div class="msg-meta"><strong>Helpvani</strong><span>thinking…</span></div><div class="msg-surface"><div class="typing-dots"><i></i><i></i><i></i></div></div></div>`;
  chatContainer.appendChild(el); scrollBottom();
}
function hideTyping() { const r = $('typingRow'); if (r) r.remove(); }

function renderSuggestions(items) {
  quickReplies.innerHTML = '';
  if (!items || !items.length) { quickReplies.classList.remove('active'); return; }
  items.forEach(txt => {
    const b = document.createElement('button');
    b.type = 'button'; b.textContent = txt;
    b.addEventListener('click', () => handleSuggestion(txt));
    quickReplies.appendChild(b);
  });
  quickReplies.classList.add('active');
}
function handleSuggestion(label) {
  const l = label.toLowerCase();
  if (l === 'create a ticket' || l === 'टिकट बनाएं') { openModal('ticketModal'); return; }
  if (l === 'start a return' || l === 'रिटर्न शुरू करें') {
    $('ticketForm').subject.value = 'Return request'; openModal('ticketModal'); return;
  }
  if (l === 'connect to agent' || l === 'लाइव एजेंट से जोड़ें') { triggerHandoff(); return; }
  if (l === 'start a new chat' || l === 'नई चैट शुरू करें') { startFreshChat(); return; }
  sendMessage(label);
}

/* Send Message */
async function sendMessage(text, opts = {}) {
  const msg = (text ?? input.value).trim();
  if (!msg) return null;
  if (!voiceState.open) switchView('chat');
  const starter = $('welcomeSuggestions'); if (starter) starter.remove();
  input.value = ''; autoResize(); sendBtn.disabled = true;
  addMessage('user', msg);
  renderSuggestions([]);
  if (currentMode === 'ai') showTyping();

  try {
    const data = await api('/api/chat', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({message: msg, session_id: sessionId, language: $('langSelect').value}),
    });
    hideTyping();
    if (data.mode === 'human' && data.queued) {
      showToast('Sent to live support agent');
      if (!currentUser) rememberMySession(sessionId);
      loadConversations();
      return { text: 'Your message has been sent to a live support agent.', language: 'en' };
    }
    addMessage('assistant', data.reply, {
      id: data.message_id, intent: data.intent, confidence: data.confidence,
      sentiment: data.sentiment, language: data.language, order: data.order,
      appointment: data.appointment, doctors: data.doctors,
      ticket: data.ticket, sources: data.sources, ensemble: data.ensemble, timestamp: data.timestamp,
    });
    renderSuggestions(data.suggestions);
    if (autoSpeak && !opts.silentVoice) speakText(data.reply, data.language);
    if (data.auto_ticket) showToast(`Auto-created ticket ${data.auto_ticket.ticket_no}`);
    if (!currentUser) rememberMySession(sessionId);
    loadConversations();
    return { text: data.reply, language: data.language, intent: data.intent };
  } catch (err) {
    hideTyping();
    addMessage('assistant', `Error: ${err.message}`);
    return null;
  } finally {
    sendBtn.disabled = false;
    if (!voiceState.open) input.focus();
  }
}

function autoResize() {
  input.style.height = 'auto';
  input.style.height = Math.min(input.scrollHeight, 120) + 'px';
  $('charHint').textContent = input.value.length ? `${input.value.length}/2000 · Enter to send` : 'Enter to send · Shift+Enter newline';
}
input.addEventListener('input', autoResize);
input.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMessage(); } });
chatForm.addEventListener('submit', e => { e.preventDefault(); sendMessage(); });
document.querySelectorAll('[data-prompt]').forEach(btn => btn.addEventListener('click', () => sendMessage(btn.dataset.prompt)));

/* Chat action delegation (copy, TTS, thumbs rating) */
chatScroll.addEventListener('click', async e => {
  const copyBtn = e.target.closest('[data-copy]');
  if (copyBtn) {
    navigator.clipboard?.writeText(copyBtn.dataset.copy).catch(() => {});
    showToast('Copied ' + copyBtn.dataset.copy);
    return;
  }
  const speakBtn = e.target.closest('[data-speak]');
  if (speakBtn) { speakText(speakBtn.dataset.speak, speakBtn.dataset.lang); return; }
  const rateBtn = e.target.closest('[data-rate]');
  if (rateBtn) {
    const id = rateBtn.dataset.rate, val = Number(rateBtn.dataset.val);
    try {
      await api(`/api/messages/${id}/rate`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({rating: val})});
      rateBtn.parentElement.querySelectorAll('[data-rate]').forEach(b => b.classList.remove('active'));
      rateBtn.classList.add('active');
      showToast(val === 1 ? 'Marked helpful' : 'Feedback noted');
    } catch (_) {}
  }
});

/* Fresh chat & conversation history */
function resetChatCanvas() {
  seenMsgIds.clear();
  insightState.count = 0; insightState.confidences = []; insightState.lastIntent = '—'; insightState.mood = 'neutral';
  updateInsights();
  $('summaryBox').style.display = 'none';
  $('handoffBanner').style.display = 'none';
  currentMode = 'ai';
  stopLivePoll();
  chatContainer.innerHTML = `
    <section class="hero-banner">
      <img src="/helpvani-banner.svg" alt="" class="hero-banner-bg" aria-hidden="true" />
      <div class="hero-banner-content">
        <img src="/helpvani-avatar.svg" alt="Helpvani AI Avatar" class="hero-avatar" />
        <div class="hero-text">
          <div class="hero-badge"><span class="dot dot-ok"></span>24/7 AI + Voice + RAG</div>
          <h2>Helpvani AI Support</h2>
          <p>Instant answers in English, हिन्दी &amp; Hinglish — text, voice, order tracking &amp; live human handoff.</p>
        </div>
        <button type="button" class="btn hero-cta" data-open-voice>Talk to Helpvani</button>
      </div>
    </section>
    <div class="day-divider"><span>Today · Real-time AI + RAG Support</span></div>
    <article class="msg bot"><img src="/helpvani-avatar.svg" alt="Helpvani" class="msg-avatar bot-avatar-img" /><div class="msg-body">
      <div class="msg-meta"><strong>Helpvani</strong><span class="role-tag">AI</span><time>Just now</time></div>
      <div class="msg-surface"><p>Started a fresh conversation. Ask in <strong>English</strong>, <strong>हिन्दी</strong>, or <strong>Hinglish</strong> — or tap Voice.</p></div>
    </div></article>`;
  const freshVoiceBtn = chatContainer.querySelector('[data-open-voice]');
  if (freshVoiceBtn) freshVoiceBtn.addEventListener('click', () => openVoiceAssistant(true));
  renderSuggestions([]);
}
function startFreshChat() {
  sessionId = makeSessionId();
  $('sessionShort').textContent = sessionId.slice(0, 8);
  resetChatCanvas();
  switchView('chat');
  input.focus();
}
$('newChatBtn').addEventListener('click', startFreshChat);

async function loadConversations() {
  const el = $('historyList');
  try {
    let data;
    if (currentUser) {
      data = await api('/api/conversations');
    } else {
      const ids = getMySessionIds();
      data = ids.length
        ? await api('/api/conversations/mine', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ids})})
        : {conversations: []};
    }
    el.innerHTML = data.conversations.length
      ? data.conversations.map(c => {
          const dt = c.updated_at ? new Date(c.updated_at).toLocaleDateString([], {month: 'short', day: 'numeric'}) : '';
          const tag = c.user_id ? '' : 'Guest · ';
          return `<div class="history-row" data-open-conv="${esc(c.id)}" title="${esc(tag + c.title)} (${c.message_count} msgs)"><span>${esc(c.title)}</span><small style="font-size:9.5px;color:var(--muted);flex-shrink:0">${esc(dt)}</small><button type="button" class="history-del" data-del-conv="${esc(c.id)}" title="Delete">×</button></div>`;
        }).join('')
      : '<p class="empty-state">No saved chats yet</p>';
  } catch (_) {}
}
$('historyList').addEventListener('click', async e => {
  const del = e.target.closest('[data-del-conv]');
  if (del) {
    e.stopPropagation();
    const sid = del.dataset.delConv;
    if (currentUser) {
      await api(`/api/conversations/${sid}`, {method: 'DELETE'}).catch(() => {});
    }
    forgetMySession(sid);
    if (sid === sessionId) startFreshChat();
    loadConversations(); showToast('Conversation removed');
    return;
  }
  const open = e.target.closest('[data-open-conv]');
  if (open) openConversation(open.dataset.openConv);
});
$('clearHistoryBtn').addEventListener('click', async () => {
  if (!confirm('Clear your saved conversation history?')) return;
  if (currentUser) {
    await api('/api/conversations', {method: 'DELETE'}).catch(() => {});
  }
  localStorage.removeItem(MY_SESSIONS_KEY);
  startFreshChat(); loadConversations(); showToast('Chat history cleared');
});

async function openConversation(sid) {
  try {
    const data = await api(`/api/history?session_id=${encodeURIComponent(sid)}`);
    sessionId = sid;
    $('sessionShort').textContent = sid.slice(0, 8);
    resetChatCanvas();
    chatContainer.innerHTML = `<div class="day-divider"><span>Conversation ${esc(sid.slice(0, 8))}</span></div>`;
    data.messages.forEach(m => addMessage(m.role, m.message, {
      id: m.id, intent: m.intent, confidence: m.confidence, sentiment: m.sentiment,
      language: m.language, sources: m.sources, rating: m.rating, timestamp: m.created_at, skipScroll: true,
    }));
    scrollBottom(true);
    if (data.thread?.mode === 'human') {
      currentMode = 'human';
      $('handoffBanner').style.display = '';
      startLivePoll();
    }
    switchView('chat');
  } catch (err) { showToast(err.message); }
}

/* Live Agent Handoff & Polling */
async function triggerHandoff() {
  try {
    const data = await api(`/api/conversations/${encodeURIComponent(sessionId)}/handoff`, {method: 'POST'});
    currentMode = 'human';
    $('handoffBanner').style.display = '';
    $('handoffText').textContent = data.agent
      ? `Live chat connected to ${data.agent.name} — replies appear automatically.`
      : 'In live support queue — next available agent will reply shortly.';
    addMessage('assistant', data.message, {intent: 'handoff', confidence: 1});
    startLivePoll();
    showToast('Transferred to human support');
  } catch (err) { showToast(err.message); }
}
$('handoffBtn').addEventListener('click', triggerHandoff);

function startLivePoll() {
  stopLivePoll();
  pollTimer = setInterval(async () => {
    try {
      const data = await api(`/api/history?session_id=${encodeURIComponent(sessionId)}`);
      data.messages.forEach(m => {
        if (m.role === 'agent' && !seenMsgIds.has(m.id)) {
          addMessage('agent', m.message, {id: m.id, intent: m.intent, timestamp: m.created_at});
          if (autoSpeak) speakText(m.message, 'en');
        }
      });
      if (data.thread?.mode === 'ai' && currentMode === 'human') {
        currentMode = 'ai'; $('handoffBanner').style.display = 'none'; stopLivePoll();
        showToast('Returned to Helpvani AI');
      }
    } catch (_) {}
  }, 3000);
}
function stopLivePoll() { if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } }

/* Summarize & PDF Export */
$('summarizeBtn').addEventListener('click', async () => {
  const box = $('summaryBox');
  box.style.display = ''; box.textContent = 'Generating summary…';
  try {
    const data = await api(`/api/conversations/${encodeURIComponent(sessionId)}/summary`, {method: 'POST'});
    box.textContent = data.summary;
  } catch (err) { box.textContent = err.message; }
});
function downloadPdf() {
  window.open(`/api/conversations/${encodeURIComponent(sessionId)}/pdf`, '_blank');
}
$('pdfBtn').addEventListener('click', downloadPdf);
$('inspectorPdfBtn').addEventListener('click', downloadPdf);

/* Feedback */
$('feedbackBtn').addEventListener('click', () => { $('feedbackStatus').textContent = ''; openModal('feedbackModal'); });
document.querySelectorAll('#starRow button').forEach(btn => {
  btn.addEventListener('click', () => {
    feedbackRating = Number(btn.dataset.star);
    document.querySelectorAll('#starRow button').forEach(b => b.classList.toggle('lit', Number(b.dataset.star) <= feedbackRating));
  });
});
$('feedbackForm').addEventListener('submit', async e => {
  e.preventDefault();
  try {
    const comment = e.target.comment.value.trim();
    const data = await api('/api/feedback', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({rating: feedbackRating, comment, session_id: sessionId})});
    $('feedbackStatus').textContent = data.message;
    e.target.reset();
    showToast('Thank you for rating!');
    setTimeout(() => closeModal('feedbackModal'), 900);
  } catch (err) { $('feedbackStatus').style.color = 'var(--bad)'; $('feedbackStatus').textContent = err.message; }
});

/* Notifications */
async function loadNotifications() {
  if (!currentUser) return;
  try {
    const data = await api('/api/notifications');
    const unread = data.notifications.filter(n => !n.is_read).length;
    $('notifBadge').style.display = unread ? '' : 'none';
    $('notifBadge').textContent = String(unread);
    $('notifList').innerHTML = data.notifications.length
      ? data.notifications.map(n => `<div class="notif-item ${n.is_read?'':'unread'}"><strong>${esc(n.title)}</strong><p>${esc(n.body)}</p><small>${esc(fmtTime(n.created_at))}${n.email_sent?' · Email sent':''}</small></div>`).join('')
      : '<p class="empty-state">No notifications yet.</p>';
  } catch (_) {}
}
$('notifBtn').addEventListener('click', async () => {
  await loadNotifications(); openModal('notifModal');
  await api('/api/notifications/read', {method: 'POST'}).catch(() => {});
  $('notifBadge').style.display = 'none';
});

/* Tickets */
$('ticketBtn').addEventListener('click', () => openModal('ticketModal'));
$('inspectorNewTicket').addEventListener('click', () => openModal('ticketModal'));
function renderTicketRow(t) {
  return `<div class="ticket-row" data-ticket-detail="${esc(t.ticket_no)}">
    <div class="ticket-row-head"><strong>${esc(t.ticket_no)}</strong><span class="status-pill ok priority-${esc(t.priority)}">${esc(t.status.replace('_',' '))}</span></div>
    <p>${esc(t.subject)}</p><small>${esc(t.priority.toUpperCase())}${t.assigned_agent_name?' · '+esc(t.assigned_agent_name):''}</small>
  </div>`;
}
async function loadTickets() {
  try {
    const q = currentUser ? '' : `?session_id=${encodeURIComponent(sessionId)}`;
    const data = await api('/api/tickets' + q);
    const list = data.tickets || [];
    $('ticketCount').textContent = String(list.length);
    $('ticketList').innerHTML = list.length ? list.map(renderTicketRow).join('') : '<p class="empty-state">No tickets yet.</p>';
  } catch (_) {}
}
async function openTicketDetail(ticketNo) {
  try {
    const t = await api(`/api/tickets/${encodeURIComponent(ticketNo)}`);
    $('tdTitle').textContent = `${t.ticket_no} — ${t.subject}`;
    $('tdSub').textContent = `${t.status.replace('_',' ').toUpperCase()} · ${t.priority.toUpperCase()} · ${t.assigned_agent_name || 'Unassigned'}`;
    const eventsHtml = (t.events || []).map(ev => `<div class="event-item"><strong>${esc(ev.actor_name)}</strong>: ${esc(ev.detail)}<small>${esc(new Date(ev.created_at).toLocaleString())}</small></div>`).join('');
    $('tdBody').innerHTML = `<p style="font-size:12.5px;margin-bottom:10px">${esc(t.description)}</p><h4 style="font-size:12px">Ticket History</h4><div class="event-list">${eventsHtml || '<p class="empty-state">No events</p>'}</div>`;
    openModal('ticketDetailModal');
  } catch (err) { showToast(err.message); }
}
rightInspector.addEventListener('click', e => {
  const row = e.target.closest('[data-ticket-detail]');
  if (row) openTicketDetail(row.dataset.ticketDetail);
});
$('lookupForm').addEventListener('submit', e => {
  e.preventDefault();
  const id = $('lookupInput').value.trim().toUpperCase();
  if (id) openTicketDetail(id);
});
$('ticketForm').addEventListener('submit', async e => {
  e.preventDefault();
  const status = $('ticketStatus'); status.style.color = 'var(--muted)'; status.textContent = 'Submitting…';
  try {
    const payload = Object.fromEntries(new FormData(e.target).entries());
    payload.session_id = sessionId;
    const data = await api('/api/tickets', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
    status.style.color = 'var(--ok)'; status.textContent = data.message;
    e.target.reset(); showToast('Created ' + data.ticket_no);
    loadTickets(); if (currentUser) loadNotifications();
    addMessage('assistant', `Ticket **${data.ticket_no}** created (${data.priority.toUpperCase()} priority). Ask for **${data.ticket_no}** anytime.`, {
      intent: 'ticket_status', confidence: 1, ticket: {ticket_no: data.ticket_no, subject: payload.subject, priority: data.priority, status: 'open', created_at: new Date().toISOString()},
    });
    setTimeout(() => closeModal('ticketModal'), 1000);
  } catch (err) { status.style.color = 'var(--bad)'; status.textContent = err.message; }
});

/* Knowledge Base & Semantic Search */
$('kbSearchForm').addEventListener('submit', async e => {
  e.preventDefault();
  const q = $('kbSearchInput').value.trim();
  if (!q) return;
  $('kbSearchResults').innerHTML = '<p class="empty-state">Searching…</p>';
  try {
    const data = await api('/api/kb/search', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({query: q})});
    $('kbSearchResults').innerHTML = data.results.length
      ? data.results.map(r => `<div class="kb-hit"><div class="kb-hit-head"><strong>${esc(r.title)}</strong><span class="status-pill ok">${Math.round(r.score*100)}% match</span></div><p>${esc(r.content)}</p></div>`).join('')
      : '<p class="empty-state">No strong semantic matches found. Try uploading a relevant PDF, DOCX, or TXT document.</p>';
  } catch (err) { $('kbSearchResults').innerHTML = `<p class="empty-state">${esc(err.message)}</p>`; }
});

async function loadKbDocs() {
  try {
    const data = await api('/api/kb/documents');
    $('kbDocsList').innerHTML = data.documents.length
      ? `<table class="data-table"><thead><tr><th>Document</th><th>Type</th><th>Chunks</th><th>Size</th><th>Status</th><th>Actions</th></tr></thead><tbody>
          ${data.documents.map(d => `<tr><td><strong>${esc(d.original_name)}</strong></td><td>${esc(d.file_type.toUpperCase())}</td><td>${d.chunk_count}</td><td>${Math.ceil(d.size_bytes/1024)} KB</td>
          <td><span class="status-pill ${d.is_active?'ok':''}">${d.is_active?'Active':'Paused'}</span></td>
          <td><button class="btn btn-secondary btn-sm" data-toggle-doc="${d.id}" data-active="${d.is_active?0:1}">${d.is_active?'Pause':'Enable'}</button>
              <button class="btn btn-danger btn-sm" data-del-doc="${d.id}">Delete</button></td></tr>`).join('')}
        </tbody></table>`
      : '<p class="empty-state">No documents uploaded yet. Upload a PDF, DOCX, or TXT file above.</p>';
  } catch (_) {}
}
$('kbFileInput').addEventListener('change', async e => {
  const file = e.target.files[0]; if (!file) return;
  $('kbUploadStatus').textContent = `Processing ${file.name}…`;
  const fd = new FormData(); fd.append('file', file);
  try {
    const data = await api('/api/kb/documents', {method: 'POST', body: fd});
    $('kbUploadStatus').textContent = `Indexed "${data.document.original_name}" (${data.document.chunk_count} chunks).`;
    showToast('Document indexed for RAG'); loadKbDocs(); pingHealth();
  } catch (err) { $('kbUploadStatus').textContent = err.message; }
  e.target.value = '';
});
$('kbDocsList').addEventListener('click', async e => {
  const tg = e.target.closest('[data-toggle-doc]');
  if (tg) {
    await api(`/api/kb/documents/${tg.dataset.toggleDoc}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({is_active: tg.dataset.active === '1'})});
    loadKbDocs(); return;
  }
  const del = e.target.closest('[data-del-doc]');
  if (del && confirm('Delete this document and its vector chunks?')) {
    await api(`/api/kb/documents/${del.dataset.delDoc}`, {method: 'DELETE'});
    loadKbDocs(); pingHealth(); showToast('Document deleted');
  }
});

async function loadFaqs() {
  try {
    const data = await api('/api/faqs');
    const admin = isAdmin();
    $('faqList').innerHTML = data.faqs.map(f => `<div class="faq-card">
      <div class="faq-card-head">
        <span class="status-pill">${esc(f.category)}</span>
        <div style="display:flex;align-items:center;gap:6px">
          <code>${esc(f.intent)}</code>
          ${admin ? `<button type="button" class="history-del" data-del-faq="${f.id}" title="Delete FAQ">×</button>` : ''}
        </div>
      </div>
      <p>${esc(f.answer_en.slice(0, 140))}${f.answer_en.length>140?'…':''}</p>
    </div>`).join('');
  } catch (_) {}
}
$('faqList').addEventListener('click', async e => {
  const del = e.target.closest('[data-del-faq]');
  if (!del || !confirm('Delete this FAQ?')) return;
  try {
    await api(`/api/faqs/${del.dataset.delFaq}`, {method: 'DELETE'});
    showToast('FAQ deleted'); loadFaqs(); pingHealth();
  } catch (err) { showToast(err.message); }
});
$('openFaqBtn').addEventListener('click', () => { $('faqStatus').textContent = ''; openModal('faqModal'); });
$('faqForm').addEventListener('submit', async e => {
  e.preventDefault();
  try {
    const payload = Object.fromEntries(new FormData(e.target).entries());
    await api('/api/faqs', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
    showToast('FAQ saved'); e.target.reset(); closeModal('faqModal'); loadFaqs(); pingHealth();
  } catch (err) { $('faqStatus').style.color = 'var(--bad)'; $('faqStatus').textContent = err.message; }
});

/* Agent Dashboard */
$('agentAvailSelect').addEventListener('change', async e => {
  try {
    await api('/api/agent/availability', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({availability: e.target.value})});
    showToast('Availability set to ' + e.target.value);
  } catch (_) {}
});
$('refreshAgentBtn').addEventListener('click', () => { loadAgentQueue(); loadAgentTickets(); loadAgentApts(); loadAgentDoctors(); loadAgentOrders(); });

/* Hospital Appointments & Lab Reports Manager */
const APT_STAGE_LABELS = ['Booked', 'Confirmed', 'Sample Collected', 'Testing', 'Report Ready'];
async function loadAgentApts() {
  const q = $('adminAptSearch')?.value.trim() || '';
  const url = q ? `/api/appointments?q=${encodeURIComponent(q)}` : '/api/appointments';
  try {
    const data = await api(url);
    const admin = isAdmin();
    $('agentAptsTable').innerHTML = data.appointments.length
      ? `<table class="data-table"><thead><tr><th>APT ID</th><th>Patient / Test</th><th>Doctor</th><th>Stage</th><th>Lab / Desk Note</th><th>Actions</th></tr></thead><tbody>
          ${data.appointments.map(a => `<tr>
            <td><code class="mono">${esc(a.apt_id)}</code><div class="muted-note">${esc(a.slot_time)}</div></td>
            <td><strong>${esc(a.patient_name)}</strong><div class="muted-note">${esc(a.test_or_reason)}</div></td>
            <td>${esc(a.doctor_name)}<div class="muted-note">${esc(a.department)}</div></td>
            <td><select class="compact-select" data-apt-stage="${esc(a.apt_id)}">${APT_STAGE_LABELS.map((lbl,i)=>`<option value="${i}" ${Number(a.stage_index)===i?'selected':''}>${lbl}</option>`).join('')}</select></td>
            <td><input class="compact-input" style="width:165px" data-apt-note="${esc(a.apt_id)}" value="${esc(a.report_note || '')}" /></td>
            <td style="white-space:nowrap">
              <button class="btn btn-primary btn-sm" data-save-apt="${esc(a.apt_id)}">Save</button>
              ${admin ? `<button class="btn btn-danger btn-sm" data-del-apt="${esc(a.apt_id)}">Del</button>` : ''}
            </td>
          </tr>`).join('')}
        </tbody></table>`
      : '<p class="empty-state">No appointments found.</p>';
  } catch (_) {}
}
$('adminAptSearch').addEventListener('input', loadAgentApts);
$('agentAptsTable').addEventListener('click', async e => {
  const saveBtn = e.target.closest('[data-save-apt]');
  if (saveBtn) {
    const aid = saveBtn.dataset.saveApt;
    const row = saveBtn.closest('tr');
    const body = {
      stage_index: Number(row.querySelector(`[data-apt-stage="${aid}"]`).value),
      report_note: row.querySelector(`[data-apt-note="${aid}"]`).value.trim(),
    };
    try {
      await api(`/api/appointments/${encodeURIComponent(aid)}`, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
      showToast(`Updated ${aid} → ${APT_STAGE_LABELS[body.stage_index]}`);
      loadAgentApts();
    } catch (err) { showToast(err.message); }
    return;
  }
  const delBtn = e.target.closest('[data-del-apt]');
  if (delBtn && confirm(`Delete ${delBtn.dataset.delApt}?`)) {
    try {
      await api(`/api/appointments/${encodeURIComponent(delBtn.dataset.delApt)}`, {method: 'DELETE'});
      showToast(`Deleted ${delBtn.dataset.delApt}`);
      loadAgentApts();
    } catch (err) { showToast(err.message); }
  }
});
$('openAptModalBtn').addEventListener('click', () => { $('aptStatus').textContent = ''; openModal('aptModal'); });
$('aptForm').addEventListener('submit', async e => {
  e.preventDefault();
  try {
    const payload = Object.fromEntries(new FormData(e.target).entries());
    const data = await api('/api/appointments', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
    showToast(`Booked ${data.appointment.apt_id}`);
    e.target.reset(); closeModal('aptModal'); loadAgentApts();
  } catch (err) { $('aptStatus').style.color = 'var(--bad)'; $('aptStatus').textContent = err.message; }
});

/* Doctors Availability Manager */
async function loadAgentDoctors() {
  try {
    const data = await api('/api/doctors');
    $('agentDoctorsTable').innerHTML = `<table class="data-table"><thead><tr><th>Doctor</th><th>Department</th><th>OPD Schedule</th><th>Room</th><th>Status</th><th>Toggle</th></tr></thead><tbody>
      ${data.doctors.map(d => `<tr>
        <td><strong>${esc(d.name)}</strong><div class="muted-note">${esc(d.qualification)}</div></td>
        <td><span class="dept-pill">${esc(d.department)}</span></td>
        <td>${esc(d.opd_days)} · ${esc(d.opd_time)}</td>
        <td>${esc(d.room)}</td>
        <td><span class="status-pill ${d.available?'ok':''}">${d.available?'Available':'Off Duty'}</span></td>
        <td><button class="btn btn-secondary btn-sm" data-toggle-doc-avail="${d.id}" data-val="${d.available?0:1}">${d.available?'Set Off Duty':'Set Available'}</button></td>
      </tr>`).join('')}
    </tbody></table>`;
  } catch (_) {}
}
$('agentDoctorsTable').addEventListener('click', async e => {
  const b = e.target.closest('[data-toggle-doc-avail]');
  if (!b) return;
  try {
    await api(`/api/doctors/${b.dataset.toggleDocAvail}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({available: b.dataset.val === '1'})});
    showToast('Doctor availability updated');
    loadAgentDoctors();
  } catch (err) { showToast(err.message); }
});

/* Real Order Management (Agent & Admin) */
const ORDER_STAGE_LABELS = ['Order confirmed', 'Packed', 'In transit', 'Out for delivery', 'Delivered'];
async function loadAgentOrders() {
  const q = $('adminOrderSearch')?.value.trim() || '';
  const url = q ? `/api/orders?q=${encodeURIComponent(q)}` : '/api/orders';
  try {
    const data = await api(url);
    const admin = isAdmin();
    $('agentOrdersTable').innerHTML = data.orders.length
      ? `<table class="data-table"><thead><tr><th>Order ID</th><th>Item / Customer</th><th>Stage</th><th>Location</th><th>ETA</th><th>Actions</th></tr></thead><tbody>
          ${data.orders.map(o => `<tr data-ord-row="${esc(o.order_id)}">
            <td><code class="mono">${esc(o.order_id)}</code><div class="muted-note">${esc(o.tracking)}</div></td>
            <td><strong>${esc(o.items_summary)}</strong><div class="muted-note">${esc(o.customer_name)}${o.total_amount ? ` · ₹${Number(o.total_amount).toLocaleString('en-IN')}` : ''}</div></td>
            <td><select class="compact-select" data-ord-stage="${esc(o.order_id)}">${ORDER_STAGE_LABELS.map((lbl,i)=>`<option value="${i}" ${Number(o.stage_index)===i?'selected':''}>${lbl}</option>`).join('')}</select></td>
            <td><input class="compact-input" style="width:130px" data-ord-loc="${esc(o.order_id)}" value="${esc(o.location)}" /></td>
            <td><input class="compact-input" style="width:120px" data-ord-eta="${esc(o.order_id)}" value="${esc(o.eta)}" /></td>
            <td style="white-space:nowrap">
              <button class="btn btn-primary btn-sm" data-save-ord="${esc(o.order_id)}">Save</button>
              ${admin ? `<button class="btn btn-danger btn-sm" data-del-ord="${esc(o.order_id)}">Del</button>` : ''}
            </td>
          </tr>`).join('')}
        </tbody></table>`
      : '<p class="empty-state">No orders found in database.</p>';
  } catch (_) {}
}
$('adminOrderSearch').addEventListener('input', loadAgentOrders);
$('agentOrdersTable').addEventListener('click', async e => {
  const saveBtn = e.target.closest('[data-save-ord]');
  if (saveBtn) {
    const oid = saveBtn.dataset.saveOrd;
    const row = saveBtn.closest('tr');
    const body = {
      stage_index: Number(row.querySelector(`[data-ord-stage="${oid}"]`).value),
      location: row.querySelector(`[data-ord-loc="${oid}"]`).value.trim(),
      eta: row.querySelector(`[data-ord-eta="${oid}"]`).value.trim(),
    };
    try {
      await api(`/api/orders/${encodeURIComponent(oid)}`, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
      showToast(`Updated ${oid} → ${ORDER_STAGE_LABELS[body.stage_index]}`);
      loadAgentOrders();
    } catch (err) { showToast(err.message); }
    return;
  }
  const delBtn = e.target.closest('[data-del-ord]');
  if (delBtn && confirm(`Delete order ${delBtn.dataset.delOrd}?`)) {
    try {
      await api(`/api/orders/${encodeURIComponent(delBtn.dataset.delOrd)}`, {method: 'DELETE'});
      showToast(`Deleted ${delBtn.dataset.delOrd}`);
      loadAgentOrders();
    } catch (err) { showToast(err.message); }
  }
});
$('openOrderModalBtn').addEventListener('click', () => { $('orderStatus').textContent = ''; openModal('orderModal'); });
$('orderForm').addEventListener('submit', async e => {
  e.preventDefault();
  try {
    const payload = Object.fromEntries(new FormData(e.target).entries());
    const data = await api('/api/orders', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
    showToast(`Created ${data.order.order_id}`);
    e.target.reset(); closeModal('orderModal'); loadAgentOrders();
  } catch (err) { $('orderStatus').style.color = 'var(--bad)'; $('orderStatus').textContent = err.message; }
});

async function loadAgentQueue() {
  try {
    const data = await api('/api/agent/queue');
    agentsCache = data.agents || [];
    $('agentQueueList').innerHTML = data.conversations.length
      ? data.conversations.map(c => `<button type="button" class="queue-item ${activeAgentThread===c.id?'active':''}" data-agent-conv="${esc(c.id)}">
          <div class="queue-item-head"><strong>${esc(c.customer_name || 'Guest')}</strong><span class="status-pill ${c.mode==='human'?'ok':''}">${esc(c.mode)}</span></div>
          <p>${esc(c.last_message || c.title)}</p>
        </button>`).join('')
      : '<p class="empty-state">Queue is empty.</p>';
  } catch (_) {}
}
$('agentQueueList').addEventListener('click', e => {
  const item = e.target.closest('[data-agent-conv]');
  if (item) loadAgentThread(item.dataset.agentConv);
});
/* Real-time agent queue polling when Agent Dashboard is open */
setInterval(() => {
  if (currentView === 'agent' && isStaff() && !document.hidden) {
    loadAgentQueue();
    if (activeAgentThread) loadAgentThread(activeAgentThread, true);
  }
}, 6000);

async function loadAgentThread(sid, silent = false) {
  activeAgentThread = sid;
  const data = await api(`/api/history?session_id=${encodeURIComponent(sid)}`);
  $('agentThreadTitle').textContent = `${data.thread?.title || sid.slice(0,8)} (${data.thread?.mode || 'ai'})`;
  $('agentThreadActions').style.display = 'flex';
  $('agentReplyForm').style.display = 'flex';
  $('agentThreadMsgs').innerHTML = data.messages.map(m => `<div class="at-msg ${esc(m.role)}"><small>${esc(m.role.toUpperCase())} · ${esc(fmtTime(m.created_at))}</small>${fmtText(m.message)}</div>`).join('');
  $('agentThreadMsgs').scrollTop = $('agentThreadMsgs').scrollHeight;
  if (!silent) loadAgentQueue();
}
$('agentReplyForm').addEventListener('submit', async e => {
  e.preventDefault();
  if (!activeAgentThread) return;
  const msg = $('agentReplyInput').value.trim(); if (!msg) return;
  await api(`/api/agent/conversations/${encodeURIComponent(activeAgentThread)}/reply`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({message: msg})});
  $('agentReplyInput').value = '';
  loadAgentThread(activeAgentThread);
});
$('handbackBtn').addEventListener('click', async () => {
  if (!activeAgentThread) return;
  await api(`/api/agent/conversations/${encodeURIComponent(activeAgentThread)}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({mode: 'ai'})});
  showToast('Returned conversation to AI'); loadAgentThread(activeAgentThread);
});
$('resolveConvBtn').addEventListener('click', async () => {
  if (!activeAgentThread) return;
  await api(`/api/agent/conversations/${encodeURIComponent(activeAgentThread)}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({status: 'resolved'})});
  showToast('Conversation marked resolved'); loadAgentThread(activeAgentThread);
});

async function loadAgentTickets() {
  const params = new URLSearchParams();
  if ($('adminTicketSearch').value.trim()) params.set('q', $('adminTicketSearch').value.trim());
  if ($('adminTicketStatus').value) params.set('status', $('adminTicketStatus').value);
  if ($('adminTicketPriority').value) params.set('priority', $('adminTicketPriority').value);
  try {
    const data = await api('/api/tickets?' + params.toString());
    const buildOpts = (selectedId) => `<option value="">Unassigned</option>` + agentsCache.map(a => `<option value="${a.id}" ${Number(selectedId)===Number(a.id)?'selected':''}>${esc(a.name)}</option>`).join('');
    $('agentTicketsTable').innerHTML = data.tickets.length
      ? `<table class="data-table"><thead><tr><th>Ticket</th><th>Subject</th><th>Priority</th><th>Status</th><th>Assigned To</th><th>History</th></tr></thead><tbody>
          ${data.tickets.map(t => `<tr>
            <td><code class="mono">${esc(t.ticket_no)}</code></td>
            <td>${esc(t.subject)}<div class="muted-note">${esc(t.email)}</div></td>
            <td><select class="compact-select" data-tk-prio="${esc(t.ticket_no)}">${['low','medium','high'].map(p=>`<option value="${p}" ${t.priority===p?'selected':''}>${p}</option>`).join('')}</select></td>
            <td><select class="compact-select" data-tk-status="${esc(t.ticket_no)}">${['open','in_progress','resolved'].map(s=>`<option value="${s}" ${t.status===s?'selected':''}>${s.replace('_',' ')}</option>`).join('')}</select></td>
            <td><select class="compact-select" data-tk-assign="${esc(t.ticket_no)}">${buildOpts(t.assigned_agent_id)}</select></td>
            <td><button class="btn btn-secondary btn-sm" data-ticket-detail="${esc(t.ticket_no)}">Log</button></td>
          </tr>`).join('')}
        </tbody></table>`
      : '<p class="empty-state">No matching tickets.</p>';
  } catch (_) {}
}
['adminTicketSearch','adminTicketStatus','adminTicketPriority'].forEach(id => $(id).addEventListener('input', loadAgentTickets));
$('agentTicketsTable').addEventListener('change', async e => {
  const no = e.target.dataset.tkPrio || e.target.dataset.tkStatus || e.target.dataset.tkAssign;
  if (!no) return;
  const body = e.target.dataset.tkPrio ? {priority: e.target.value}
    : e.target.dataset.tkStatus ? {status: e.target.value}
    : {assigned_agent_id: e.target.value ? Number(e.target.value) : null};
  await api(`/api/tickets/${no}`, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  showToast(`Updated ${no}`); loadAgentTickets();
});
$('agentTicketsTable').addEventListener('click', e => {
  const btn = e.target.closest('[data-ticket-detail]');
  if (btn) openTicketDetail(btn.dataset.ticketDetail);
});

/* Admin Analytics & Interactive SVG Charts */
let activeRange = 'week';
document.querySelectorAll('#rangeTabs button').forEach(btn => {
  btn.addEventListener('click', () => {
    activeRange = btn.dataset.range;
    document.querySelectorAll('#rangeTabs button').forEach(b => b.classList.toggle('active', b === btn));
    loadAdminAnalytics(activeRange);
  });
});

async function loadAdminAnalytics(range = 'week') {
  try {
    const data = await api(`/api/admin/analytics?range=${range}`);
    const k = data.kpis;
    $('kpiCustomers').textContent = k.total_customers;
    $('kpiConvs').textContent = k.total_conversations;
    $('kpiResolved').textContent = k.resolved_queries;
    $('kpiUnresolved').textContent = k.unresolved_queries;
    $('kpiResp').textContent = k.avg_response_ms + ' ms';
    $('kpiCsat').textContent = k.csat_score + '%';

    // Trend SVG bar chart (capped width & centered for 1–2 day ranges)
    if (!data.trend.length) {
      $('chartTrend').innerHTML = '<p class="empty-state">No activity yet in this period.</p>';
    } else {
      const max = Math.max(...data.trend.map(t => t.cnt), 1);
      const count = data.trend.length;
      const bw = Math.min(48, Math.max(18, Math.floor(300 / count) - 10));
      const gap = 14;
      const totalW = count * bw + (count - 1) * gap;
      const svgW = Math.max(360, totalW + 48);
      const startX = (svgW - totalW) / 2;
      const bars = data.trend.map((t, i) => {
        const h = Math.max(10, Math.round((t.cnt / max) * 116));
        const x = startX + i * (bw + gap);
        return `<g><title>${esc(t.day)}: ${t.cnt} messages</title><rect x="${x}" y="${135-h}" width="${bw}" height="${h}" rx="5" fill="var(--accent)"/><text x="${x+bw/2}" y="152" text-anchor="middle" font-size="10" fill="var(--muted)">${esc(t.day.slice(5))}</text><text x="${x+bw/2}" y="${129-h}" text-anchor="middle" font-size="11" font-weight="600" fill="var(--text)">${t.cnt}</text></g>`;
      }).join('');
      $('chartTrend').innerHTML = `<svg viewBox="0 0 ${svgW} 165" style="width:100%;height:175px">${bars}</svg>`;
    }

    // Sentiment Donut SVG
    const s = data.sentiments || {};
    const pos = s.positive || 0, neu = s.neutral || 0, neg = s.negative || 0;
    const sum = pos + neu + neg || 1;
    const c = 2 * Math.PI * 52;
    const p1 = (pos/sum)*c, p2 = (neu/sum)*c, p3 = (neg/sum)*c;
    $('chartSentiment').innerHTML = `<div style="display:flex;align-items:center;justify-content:center;gap:24px;flex-wrap:wrap">
      <svg width="140" height="140" viewBox="0 0 140 140">
        <circle cx="70" cy="70" r="52" fill="none" stroke="var(--surface-3)" stroke-width="20"/>
        <circle cx="70" cy="70" r="52" fill="none" stroke="var(--ok)" stroke-width="20" stroke-dasharray="${p1} ${c}" transform="rotate(-90 70 70)"/>
        <circle cx="70" cy="70" r="52" fill="none" stroke="var(--muted)" stroke-width="20" stroke-dasharray="${p2} ${c}" stroke-dashoffset="${-p1}" transform="rotate(-90 70 70)"/>
        <circle cx="70" cy="70" r="52" fill="none" stroke="var(--bad)" stroke-width="20" stroke-dasharray="${p3} ${c}" stroke-dashoffset="${-(p1+p2)}" transform="rotate(-90 70 70)"/>
        <text x="70" y="74" text-anchor="middle" font-size="16" font-weight="700" fill="var(--text)">${pos+neu+neg}</text>
      </svg>
      <div style="font-size:12.5px;display:flex;flex-direction:column;gap:6px">
        <div><span class="dot" style="display:inline-block;background:var(--ok);margin-right:6px"></span>Positive: <strong>${pos}</strong></div>
        <div><span class="dot" style="display:inline-block;background:var(--muted);margin-right:6px"></span>Neutral: <strong>${neu}</strong></div>
        <div><span class="dot" style="display:inline-block;background:var(--bad);margin-right:6px"></span>Negative: <strong>${neg}</strong></div>
      </div>
    </div>`;

    // Top intents bar chart
    const imax = data.intents.length ? Math.max(...data.intents.map(i => i.cnt), 1) : 1;
    $('chartIntents').innerHTML = data.intents.length
      ? data.intents.map(i => `<div class="bar-row"><span>${esc(humanIntent(i.intent))}</span><div class="bar-track"><div class="bar-fill" style="width:${Math.round((i.cnt/imax)*100)}%"></div></div><strong>${i.cnt}</strong></div>`).join('')
      : '<p class="empty-state">No intents recorded yet.</p>';

    // Agent performance table
    $('adminAgentsPerf').innerHTML = `<table class="data-table"><thead><tr><th>Agent</th><th>Status</th><th>Resolved</th><th>Replies</th></tr></thead><tbody>
      ${data.agents.map(a => `<tr><td><strong>${esc(a.name)}</strong></td><td><span class="status-pill ${a.availability==='online'?'ok':''}">${esc(a.availability)}</span></td><td>${a.resolved_tickets}</td><td>${a.replies_sent}</td></tr>`).join('')}
    </tbody></table>`;
  } catch (_) {}
}

/* Admin Users & Agents Management */
async function loadAdminUsers() {
  try {
    const data = await api('/api/admin/users');
    $('adminUsersTable').innerHTML = `<table class="data-table"><thead><tr><th>Name</th><th>Email</th><th>Role</th><th>Status</th><th>Toggle</th></tr></thead><tbody>
      ${data.users.map(u => {
        const isSelf = currentUser && Number(u.id) === Number(currentUser.id);
        return `<tr>
          <td><strong>${esc(u.name)}</strong>${isSelf ? ' <span class="role-tag">You</span>' : ''}</td><td>${esc(u.email)}</td>
          <td><select class="compact-select" data-usr-role="${u.id}" ${isSelf?'disabled':''}>${['customer','agent','admin'].map(r=>`<option value="${r}" ${u.role===r?'selected':''}>${r}</option>`).join('')}</select></td>
          <td><span class="status-pill ${u.is_active?'ok':'bad'}">${u.is_active?'Active':'Disabled'}</span></td>
          <td>${isSelf ? '<span class="muted-note">Protected</span>' : `<button class="btn btn-secondary btn-sm" data-usr-active="${u.id}" data-val="${u.is_active?0:1}">${u.is_active?'Disable':'Enable'}</button>`}</td>
        </tr>`;
      }).join('')}
    </tbody></table>`;
  } catch (_) {}
}
$('adminUsersTable').addEventListener('change', async e => {
  if (!e.target.dataset.usrRole) return;
  try {
    await api(`/api/admin/users/${e.target.dataset.usrRole}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({role: e.target.value})});
    showToast('Role updated'); loadAdminUsers();
  } catch (err) { showToast(err.message); loadAdminUsers(); }
});
$('adminUsersTable').addEventListener('click', async e => {
  const b = e.target.closest('[data-usr-active]'); if (!b) return;
  try {
    await api(`/api/admin/users/${b.dataset.usrActive}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({is_active: b.dataset.val === '1'})});
    showToast('User status updated'); loadAdminUsers();
  } catch (err) { showToast(err.message); }
});
$('openAddUserBtn').addEventListener('click', () => { $('addUserStatus').textContent = ''; openModal('addUserModal'); });
$('addUserForm').addEventListener('submit', async e => {
  e.preventDefault();
  try {
    const payload = Object.fromEntries(new FormData(e.target).entries());
    await api('/api/admin/users', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
    e.target.reset(); closeModal('addUserModal'); showToast('User created'); loadAdminUsers(); loadAdminAnalytics(activeRange);
  } catch (err) { $('addUserStatus').style.color = 'var(--bad)'; $('addUserStatus').textContent = err.message; }
});

/* Boot */
checkAuth();
input.focus();
