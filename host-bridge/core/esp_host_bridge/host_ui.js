const hostMetricsBoot = (window.__HOST_METRICS_BOOT__ && typeof window.__HOST_METRICS_BOOT__ === 'object')
  ? window.__HOST_METRICS_BOOT__
  : {};
const hostMetricsRoutes = (hostMetricsBoot.routes && typeof hostMetricsBoot.routes === 'object')
  ? hostMetricsBoot.routes
  : {};
let nextLogId = Number(hostMetricsBoot.nextLogId || 1);
if (!Number.isFinite(nextLogId) || nextLogId < 1) nextLogId = 1;
let nextCommLogId = Number(hostMetricsBoot.nextCommLogId || 1);
if (!Number.isFinite(nextCommLogId) || nextCommLogId < 1) nextCommLogId = 1;
let lastStatusPayload = null;
let currentViewMode = 'setup';
let lastMonitorDashboardSignature = '';
let lastMonitorDetailSignature = '';
let mainLogRows = [];
let commLogRows = [];
let hideMetricLogs = false;
let mainLogFilter = 'all';
let followMainLogs = true;
let followCommLogs = true;
let lastPollWarnAt = 0;
const VIEW_MODE_KEY = 'esp_host_bridge_view_mode_v1';
const VIEW_MODE_KEY_LEGACY = 'host_metrics_view_mode_v1';
const HIDE_METRIC_LOGS_KEY = 'esp_host_bridge_hide_metric_logs_v1';
const HIDE_METRIC_LOGS_KEY_LEGACY = 'host_metrics_hide_metric_logs_v1';
const LOG_FILTER_KEY = 'esp_host_bridge_log_filter_v1';
const LOG_FILTER_KEY_LEGACY = 'host_metrics_log_filter_v1';
const FOLLOW_MAIN_LOGS_KEY = 'esp_host_bridge_follow_main_logs_v1';
const FOLLOW_MAIN_LOGS_KEY_LEGACY = 'host_metrics_follow_main_logs_v1';
const FOLLOW_COMM_LOGS_KEY = 'esp_host_bridge_follow_comm_logs_v1';
const FOLLOW_COMM_LOGS_KEY_LEGACY = 'host_metrics_follow_comm_logs_v1';
const UI_SECTIONS_KEY = 'esp_host_bridge_ui_sections_v1';
const UI_SECTIONS_KEY_LEGACY = 'host_metrics_ui_sections_v1';
const SETUP_PANE_KEY = 'esp_host_bridge_setup_pane_v1';
const SETUP_PANE_KEY_LEGACY = 'host_metrics_setup_pane_v1';
const SETUP_SUBPANE_KEY_PREFIX = 'esp_host_bridge_setup_subpane_v1_';
const SETUP_SUBPANE_KEY_PREFIX_LEGACY = 'host_metrics_setup_subpane_v1_';
const THEME_MODE_KEY = 'esp_host_bridge_theme_mode_v1';
const THEME_MODE_KEY_LEGACY = 'host_metrics_theme_mode_v1';
let themeModeMediaQuery = null;

function routeUrl(key, fallback) {
  const value = hostMetricsRoutes[key];
  if (typeof value === 'string' && value.trim()) return value.trim();
  return fallback;
}

async function integrationHealthEntry(s, integrationId) {
  const rows = (s && s.integration_health && typeof s.integration_health === 'object') ? s.integration_health : {};
  const key = String(integrationId || '').trim().toLowerCase();
  const row = rows && rows[key];
  return (row && typeof row === 'object') ? row : {};
}
function setMetricCardHeading(valueId, iconClass, labelText) {
  const valueEl = document.getElementById(valueId);
  const labelEl = valueEl && valueEl.previousElementSibling;
  if (!labelEl) return;
  labelEl.innerHTML = `<span class="metric-icon" aria-hidden="true"><span class="mdi ${iconClass}"></span></span>${escapeHtml(labelText)}`;
}
function setCardHeading(valueId, labelText) {
  const valueEl = document.getElementById(valueId);
  const labelEl = valueEl && valueEl.previousElementSibling;
  if (!labelEl) return;
  labelEl.textContent = labelText;
}
function workloadMetricFlag(metrics, key) {
  if (!metrics || !Object.prototype.hasOwnProperty.call(metrics, key)) return null;
  const value = Number(metrics[key]);
  return Number.isFinite(value) ? value : null;
}
function clearStatusTone(el) {
  if (!el) return;
  el.classList.remove('ok', 'warn', 'danger');
  const box = el.closest('.status-box');
  if (box) box.classList.remove('is-ok', 'is-warn', 'is-danger');
}
function setStatusTone(el, tone) {
  if (!el) return;
  clearStatusTone(el);
  if (!tone) return;
  el.classList.add(tone);
  const box = el.closest('.status-box');
  if (box) box.classList.add(`is-${tone}`);
}
function warnPollSection(name, err) {
  const now = Date.now();
  if (now - lastPollWarnAt < 10000) return;
  lastPollWarnAt = now;
  if (typeof console !== 'undefined' && console.warn) {
    console.warn(`Host Bridge live update failed in ${name}`, err);
  }
}
function runPollSection(name, fn) {
  try {
    fn();
  } catch (err) {
    warnPollSection(name, err);
  }
}
function liveStatusElements(key) {
  return Array.from(document.querySelectorAll('[data-live-status]')).filter((el) => el.getAttribute('data-live-status') === key);
}
function setLiveStatusText(el, text) {
  if (!el) return;
  el.textContent = String(text);
}
function setLiveStatus(key, text, tone) {
  liveStatusElements(key).forEach((el) => {
    clearStatusTone(el);
    if (tone) setStatusTone(el, tone);
    setLiveStatusText(el, text);
  });
}
function liveWifiSignalClass(rssi) {
  if (!Number.isFinite(rssi)) return 'warn';
  if (rssi >= -67) return 'ok';
  if (rssi >= -78) return 'warn';
  return 'danger';
}
function updateLiveStatusFields(s) {
  const cs = (s && s.comm_status && typeof s.comm_status === 'object') ? s.comm_status : {};
  const es = (s && s.esp_status && typeof s.esp_status === 'object') ? s.esp_status : {};
  setLiveStatus('agent', s && s.running ? 'Running' : 'Stopped', s && s.running ? 'ok' : 'danger');
  const serialConnected = cs.serial_connected;
  setLiveStatus('serial', serialConnected === true ? 'Live' : serialConnected === false ? 'Offline' : 'Unknown', serialConnected === true ? 'ok' : serialConnected === false ? 'danger' : '');
  const age = Number(s && s.last_metrics_age_s);
  let telemetryText = 'Waiting';
  let telemetryTone = '';
  if (Number.isFinite(age)) {
    if (age <= 3) { telemetryText = 'Live'; telemetryTone = 'ok'; }
    else if (age <= 10) { telemetryText = 'Delayed'; telemetryTone = 'warn'; }
    else { telemetryText = 'Stale'; telemetryTone = 'danger'; }
  }
  setLiveStatus('telemetry', telemetryText, telemetryTone);
  const state = String(es.wifi_state || '').trim().toUpperCase();
  const rssi = Number(es.wifi_rssi_dbm);
  if (state === 'CONNECTED') {
    setLiveStatus('wifi', 'Connected', 'ok');
    setLiveStatus('wifi-signal', Number.isFinite(rssi) ? `${Math.round(rssi)} dBm` : '--', liveWifiSignalClass(rssi));
  } else if (state === 'DISCONNECTED') {
    setLiveStatus('wifi', 'Offline', 'danger');
    setLiveStatus('wifi-signal', 'Offline', 'danger');
  } else {
    setLiveStatus('wifi', 'Unknown', '');
    setLiveStatus('wifi-signal', '--', 'warn');
  }
  setLiveStatus('platform-mode', platformModeLabel(s && s.platform_mode), 'ok');
  const sleeping = es.display_sleeping;
  setLiveStatus('display', sleeping === true ? 'Sleeping' : sleeping === false ? 'Awake' : '--', sleeping === true ? 'danger' : sleeping === false ? 'ok' : '');
}
async function pollStatus() {
  try {
    const r = await fetch(routeUrl('status', 'api/status'));
    const s = await r.json();
    lastStatusPayload = s;
    runPollSection('status fields', () => updateLiveStatusFields(s));
    runPollSection('telemetry health', () => updateTelemetryHealth(s));
    runPollSection('serial health', () => updateSerialHealth(s));
    runPollSection('host name', () => updateHostNameStatus(s));
    runPollSection('platform mode', () => updatePlatformModeStatus(s));
    runPollSection('display sleep', () => updateDisplaySleepStatus(s));
    runPollSection('ESP Wi-Fi', () => updateEspWifiStatus(s));
    runPollSection('ESP boot', () => updateEspBootHealth(s));
    runPollSection('monitor dashboard', () => updateMonitorDashboard(s));
    runPollSection('telemetry source hints', () => updateTelemetrySourceHints(s));
  } catch (err) {
    warnPollSection('status fetch', err);
  }
}
function updateTelemetryHealth(s) {
  const el = document.getElementById('telemetryHealth');
  if (!el) return;
  const ageRaw = s && s.last_metrics_age_s;
  const age = Number(ageRaw);
  clearStatusTone(el);
  if (!Number.isFinite(age)) {
    el.textContent = 'Waiting';
    return;
  }
  if (age <= 3) {
    setStatusTone(el, 'ok');
    el.textContent = 'Live';
    return;
  }
  if (age <= 10) {
    setStatusTone(el, 'warn');
    el.textContent = 'Delayed';
    return;
  }
  setStatusTone(el, 'danger');
  el.textContent = 'Stale';
}
function updateSerialHealth(s) {
  const cs = (s && s.comm_status && typeof s.comm_status === 'object') ? s.comm_status : {};
  const serialEl = document.getElementById('serialHealth');
  const recEl = document.getElementById('serialReconnects');
  const ageEl = document.getElementById('serialEventAge');
  if (serialEl) {
    clearStatusTone(serialEl);
    const v = cs.serial_connected;
    if (v === true) {
      setStatusTone(serialEl, 'ok');
      serialEl.textContent = 'Live';
    } else if (v === false) {
      setStatusTone(serialEl, 'danger');
      serialEl.textContent = 'Offline';
    } else {
      serialEl.textContent = 'Unknown';
    }
  }
  if (recEl) {
    recEl.classList.remove('ok', 'warn', 'danger');
    const n = Number(cs.serial_disconnect_count || 0);
    if (n > 0) recEl.classList.add('warn');
    recEl.textContent = `Reconnects: ${n}`;
  }
  if (ageEl) {
    ageEl.classList.remove('ok', 'warn', 'danger');
    const age = Number(cs.last_comm_event_age_s);
    if (!Number.isFinite(age)) {
      ageEl.textContent = 'Comm: --';
    } else {
      if (age <= 5) ageEl.classList.add('ok');
      else if (age <= 30) ageEl.classList.add('warn');
      else ageEl.classList.add('danger');
      ageEl.textContent = `Comm: ${fmtAgeSec(age)}`;
    }
  }
}
function fmtUptimeShort(value) {
  const x = Number(value);
  if (!Number.isFinite(x)) return '--';
  const t = Math.max(0, x);
  if (t < 60) return `${Math.round(t)}s`;
  if (t < 3600) return `${Math.round(t / 60)}m`;
  if (t < 86400) return `${Math.round(t / 3600)}h`;
  return `${Math.round(t / 86400)}d`;
}
// The host's platform (status.platform_mode, the power defaults' os): the words of telemetry/hostinfo.py.
function platformModeLabel(value) {
  const mode = String(value || '').trim().toLowerCase().replace(/[-_]/g, '');
  const labels = { linux: 'Linux', macos: 'macOS', unraid: 'Unraid', homeassistant: 'Home Assistant' };
  return labels[mode] || 'Standalone';
}
function updatePlatformModeStatus(s) {
  const el = document.getElementById('platformModeStatus');
  if (!el) return;
  clearStatusTone(el);
  setStatusTone(el, 'ok');
  el.textContent = platformModeLabel(s && s.platform_mode);
}
function updateEspUptimeStatus(s) {
  const el = document.getElementById('espUptimeStatus');
  if (!el) return;
  clearStatusTone(el);
  const es = (s && s.esp_status && typeof s.esp_status === 'object') ? s.esp_status : {};
  const metrics = (s && s.last_metrics && typeof s.last_metrics === 'object') ? s.last_metrics : {};
  const uptime = fmtUptimeShort(es.last_boot_age_s != null ? es.last_boot_age_s : metrics.UP);
  if (uptime === '--') {
    setStatusTone(el, 'warn');
    el.textContent = '--';
    return;
  }
  setStatusTone(el, 'ok');
  el.textContent = uptime;
}
function updateHostNameStatus(s) {
  const el = document.getElementById('hostNameStatus');
  if (!el) return;
  el.classList.remove('ok', 'warn', 'danger');
  const host = (s && typeof s.host_name === 'string') ? s.host_name.trim() : '';
  if (!host) {
    el.classList.add('warn');
    el.textContent = 'Host: Unknown';
    return;
  }
  el.classList.add('ok');
  el.textContent = `Host: ${host}`;
}
function updateDisplaySleepStatus(s) {
  const el = document.getElementById('displaySleepStatus');
  if (!el) return;
  clearStatusTone(el);
  const es = (s && s.esp_status && typeof s.esp_status === 'object') ? s.esp_status : {};
  const sleeping = es.display_sleeping;
  if (sleeping === true) {
    setStatusTone(el, 'danger');
    el.textContent = 'Sleeping';
    return;
  }
  if (sleeping === false) {
    setStatusTone(el, 'ok');
    el.textContent = 'Awake';
    return;
  }
  el.textContent = '--';
}
function updateEspWifiStatus(s) {
  const es = (s && s.esp_status && typeof s.esp_status === 'object') ? s.esp_status : {};
  const statusEl = document.getElementById('espWifiStatus');
  const signalEl = document.getElementById('espWifiSignalStatus');
  const state = String(es.wifi_state || '').trim().toUpperCase();
  const ssid = String(es.wifi_ssid || '').trim();
  const rssi = Number(es.wifi_rssi_dbm);
  if (statusEl) {
    clearStatusTone(statusEl);
    if (state === 'CONNECTED') {
      setStatusTone(statusEl, 'ok');
      statusEl.textContent = 'Connected';
    } else if (state === 'DISCONNECTED') {
      setStatusTone(statusEl, 'danger');
      statusEl.textContent = 'Offline';
    } else {
      statusEl.textContent = 'Unknown';
    }
  }
  if (signalEl) {
    clearStatusTone(signalEl);
    if (state === 'CONNECTED' && Number.isFinite(rssi)) {
      if (rssi >= -67) setStatusTone(signalEl, 'ok');
      else if (rssi >= -78) setStatusTone(signalEl, 'warn');
      else setStatusTone(signalEl, 'danger');
      signalEl.textContent = `${Math.round(rssi)} dBm`;
      return;
    }
    if (state === 'CONNECTED' && ssid) {
      setStatusTone(signalEl, 'warn');
      signalEl.textContent = ssid;
      return;
    }
    if (state === 'DISCONNECTED') {
      setStatusTone(signalEl, 'danger');
      signalEl.textContent = 'Offline';
      return;
    }
    signalEl.textContent = '--';
  }
}
function updateEspBootHealth(s) {
  const es = (s && s.esp_status && typeof s.esp_status === 'object') ? s.esp_status : {};
  const countEl = document.getElementById('espBootCount');
  const ageEl = document.getElementById('espBootAge');
  const reasonEl = document.getElementById('espBootReason');
  const reason = String(es.last_boot_reason || '').trim();
  if (countEl) {
    countEl.classList.remove('ok', 'warn', 'danger');
    const count = Number(es.boot_count || 0);
    if (count > 0) countEl.classList.add('ok');
    countEl.textContent = `ESP Boots: ${count}`;
  }
  if (ageEl) {
    ageEl.classList.remove('ok', 'warn', 'danger');
    const age = Number(es.last_boot_age_s);
    if (!Number.isFinite(age)) {
      ageEl.textContent = 'Last ESP Boot: --';
    } else {
      if (age <= 10) ageEl.classList.add('ok');
      else if (age <= 300) ageEl.classList.add('warn');
      ageEl.textContent = `Last ESP Boot: ${fmtAgeSec(age)}`;
    }
  }
  if (reasonEl) {
    reasonEl.classList.remove('ok', 'warn', 'danger');
    if (!reason) {
      reasonEl.textContent = 'Last ESP Reset: --';
      return;
    }
    const okReasons = new Set(['POWERON', 'SW', 'USB']);
    const warnReasons = new Set(['EXT', 'DEEPSLEEP']);
    if (okReasons.has(reason)) reasonEl.classList.add('ok');
    else if (warnReasons.has(reason)) reasonEl.classList.add('warn');
    else reasonEl.classList.add('danger');
    reasonEl.textContent = `Last ESP Reset: ${reason}`;
  }
}
function metricText(id, text) {
  const el = document.getElementById(id);
  if (el) el.textContent = text;
}
function toNum(v) { const n = Number(v); return Number.isFinite(n) ? n : null; }
function fmtAgeSec(s) { if (s === null || s === undefined || !Number.isFinite(Number(s))) return '--'; const x = Math.max(0, Number(s)); if (x < 2) return 'just now'; if (x < 60) return String(Math.round(x)) + 's ago'; if (x < 3600) return String(Math.round(x/60)) + 'm ago'; return String(Math.round(x/3600)) + 'h ago'; }
function fmtUptimeSec(v) { const n = Math.max(0, Math.round(Number(v||0))); const d = Math.floor(n/86400), h = Math.floor((n%86400)/3600), m = Math.floor((n%3600)/60); if (d) return String(d) + 'd ' + String(h) + 'h'; if (h) return String(h) + 'h ' + String(m) + 'm'; return String(m) + 'm'; }
function fmtEspUptime(v) {
  const n = Math.max(0, Math.round(Number(v || 0)));
  const d = Math.floor(n / 86400);
  const h = Math.floor((n % 86400) / 3600);
  const m = Math.floor((n % 3600) / 60);
  return `${d}d ${h}h ${m}m`;
}
function fmtEspMBps(kbps) {
  const n = Number(kbps);
  if (!Number.isFinite(n)) return '--';
  const MBps = n / 8000;
  if (MBps < 10) return MBps.toFixed(2);
  if (MBps < 100) return MBps.toFixed(1);
  return Math.round(MBps).toString();
}
function fmtNetworkThroughputKbps(kbps) {
  const n = Number(kbps);
  if (!Number.isFinite(n)) return '--';
  const value = Math.max(0, n);
  if (value >= 1000000) {
    const gbps = value / 1000000;
    return `${gbps >= 100 ? Math.round(gbps) : gbps.toFixed(gbps >= 10 ? 1 : 2)} Gbps`;
  }
  if (value >= 1000) {
    const mbps = value / 1000;
    return `${mbps >= 100 ? Math.round(mbps) : mbps.toFixed(mbps >= 10 ? 1 : 2)} Mbps`;
  }
  return `${Math.round(value)} Kbps`;
}
function pickNetScaleKbps(values) {
  const buckets = [2000, 4000, 8000, 20000, 40000, 80000, 200000, 400000, 800000, 1000000, 2000000, 2500000, 5000000];
  const maxValue = Math.max(1, ...((Array.isArray(values) ? values : []).map((v) => Number(v) || 0)));
  for (const bucket of buckets) {
    if (maxValue <= bucket) return bucket;
  }
  return buckets[buckets.length - 1];
}
function fmtNetScaleLabel(kbps) {
  const n = Math.max(1, Math.round(Number(kbps) || 0));
  const MBps = n / 8000;
  if (MBps >= 1000) {
    const GBps = MBps / 1000;
    return Number.isInteger(GBps) ? `${GBps} GB/s` : `${GBps.toFixed(1)} GB/s`;
  }
  if (MBps >= 100 || Math.abs(MBps - Math.round(MBps)) < 0.05) return `${Math.round(MBps)} MB/s`;
  if (MBps >= 10) return `${MBps.toFixed(1)} MB/s`;
  return `${MBps.toFixed(2)} MB/s`;
}
function setEspSliderValue(fillId, knobId, value, maxValue) {
  const max = Math.max(1, Number(maxValue) || 255);
  const pct = Math.max(0, Math.min(100, ((Number(value) || 0) / max) * 100));
  const fill = document.getElementById(fillId);
  const knob = document.getElementById(knobId);
  if (fill) fill.style.width = `${pct}%`;
  if (knob) knob.style.left = `calc(${pct}% - 13px)`;
}
function scaleHistoryToPct(values, maxOverride) {
  const arr = (Array.isArray(values) ? values : []).map((v) => Number(v)).filter((v) => Number.isFinite(v));
  if (!arr.length) return [];
  const maxValue = Math.max(1, Number.isFinite(Number(maxOverride)) ? Number(maxOverride) : 0, ...arr);
  return arr.map((v) => Math.max(0, Math.min(100, (v / maxValue) * 100)));
}
function espDualGraphSvg(cpuValues, memValues) {
  const w = 342, h = 114;
  const cpu = (Array.isArray(cpuValues) ? cpuValues : []).map(Number).filter((v)=>Number.isFinite(v));
  const mem = (Array.isArray(memValues) ? memValues : []).map(Number).filter((v)=>Number.isFinite(v));
  const n = Math.max(cpu.length, mem.length);
  const mk = (arr, color) => {
    if (!arr.length) return '';
    const pts = arr.map((v, i) => {
      const x = (i * (w - 1)) / Math.max(1, arr.length - 1);
      const y = (h - 1) - (Math.max(0, Math.min(100, v)) / 100) * (h - 1);
      return [x, y];
    });
    const d = pts.map((p, i)=> (i ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1)).join(' ');
    return '<path d="' + d + '" fill="none" stroke="' + color + '" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>';
  };
  const grid = [25, 50, 75].map((pct)=> {
    const y = ((100 - pct) / 100) * (h - 1);
    return '<line x1="0" y1="' + y.toFixed(1) + '" x2="' + (w-1) + '" y2="' + y.toFixed(1) + '" stroke="rgba(255,255,255,0.08)" stroke-width="1"/>';
  }).join('');
  return '<svg viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="none">'
    + '<rect x="0" y="0" width="' + w + '" height="' + h + '" fill="rgba(11,30,74,0.35)"/>'
    + grid
    + mk(cpu, '#38BDF8')
    + mk(mem, '#A855F7')
    + '</svg>';
}
function espSingleGraphSvg(values, color) {
  const w = 342, h = 114;
  const arr = (Array.isArray(values) ? values : []).map(Number).filter((v)=>Number.isFinite(v));
  const grid = [25, 50, 75].map((pct)=> {
    const y = ((100 - pct) / 100) * (h - 1);
    return '<line x1="0" y1="' + y.toFixed(1) + '" x2="' + (w-1) + '" y2="' + y.toFixed(1) + '" stroke="rgba(255,255,255,0.08)" stroke-width="1"/>';
  }).join('');
  let path = '';
  if (arr.length) {
    const pts = arr.map((v, i) => {
      const clamped = Math.max(0, Math.min(100, v));
      const x = (i * (w - 1)) / Math.max(1, arr.length - 1);
      const y = (h - 1) - (clamped / 100) * (h - 1);
      return [x, y];
    });
    path = '<path d="' + pts.map((p, i)=>(i ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1)).join(' ') + '" fill="none" stroke="' + (color || '#38BDF8') + '" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>';
  }
  return '<svg viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="none">'
    + '<rect x="0" y="0" width="' + w + '" height="' + h + '" fill="rgba(11,30,74,0.35)"/>'
    + grid + path + '</svg>';
}
function escapeHtml(text) {
  return String(text == null ? '' : text)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}
function classifyLogSeverity(text) {
  const t = String(text || '');
  if (isMetricLogRowText(t)) {
    return { key: 'info', label: 'INFO', issue: false };
  }
  if (/\b(?:error|critical|exception|traceback|failed|failure)\b/i.test(t)) {
    return { key: 'error', label: 'ERROR', issue: true };
  }
  if (/\b(?:warn|warning|timeout|refused|disconnect|reconnect|offline|stale)\b/i.test(t)) {
    return { key: 'warn', label: 'WARN', issue: true };
  }
  if (/\b(?:info|started|connected|loaded|saved|restarted|enabled|disabled)\b/i.test(t)) {
    return { key: 'info', label: 'INFO', issue: false };
  }
  return { key: 'plain', label: '', issue: false };
}
function renderLogRowHtml(text) {
  const raw = String(text || '').replace(/\r/g, '');
  const line = raw.endsWith('\n') ? raw.slice(0, -1) : raw;
  if (!line) return '<span class="log-row log-row-empty">&nbsp;</span>';
  const sev = classifyLogSeverity(line);
  const badge = sev.label ? `<span class="log-severity severity-${sev.key}">${sev.label}</span>` : '';
  return `<span class="log-row severity-${sev.key}${sev.issue ? ' is-issue' : ''}">${badge}<span class="log-row-text">${escapeHtml(line)}</span></span>`;
}
function isDockerRunningState(state) {
  const s = String(state || '').toLowerCase();
  return s.includes('up') || s.includes('running') || s.includes('healthy');
}
function dockerStateKeyFromRaw(state) {
  return isDockerRunningState(state) ? 'running' : 'stopped';
}
function dockerStateLabelFromRaw(state) {
  return isDockerRunningState(state) ? 'Running' : 'Stopped';
}
let layoutSyncQueued = false;
function syncStickyOffsets() {
  const root = document.documentElement;
  const topbar = document.querySelector('.topbar');
  if (!root || !topbar) return;
  const styles = window.getComputedStyle(topbar);
  const stickyTop = parseFloat(styles.top || '16') || 16;
  const offset = Math.ceil(stickyTop + topbar.getBoundingClientRect().height + 14);
  root.style.setProperty('--summary-sticky-top', offset + 'px');
}
function syncResponsiveLayout() {
  syncStickyOffsets();
}
function requestLayoutSync() {
  if (layoutSyncQueued) return;
  layoutSyncQueued = true;
  window.requestAnimationFrame(() => {
    layoutSyncQueued = false;
    syncResponsiveLayout();
  });
}
function setMetricCard(idBase, valueText, subText, sev) {
  metricText('mv' + idBase, valueText);
  metricText('ms' + idBase, subText || '');
  const el = document.getElementById('mc' + idBase);
  if (el) { el.classList.remove('sev-ok','sev-warn','sev-danger'); if (sev) el.classList.add(sev); }
}
function sparklineSvg(values, color) {
  const arr = (Array.isArray(values) ? values : []).map(Number).filter((v)=>Number.isFinite(v));
  const w = 240, h = 44, p = 2;
  if (!arr.length) return '<svg viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="none"><path class="spark-bg" d="M0 ' + (h-1) + ' L' + w + ' ' + (h-1) + '"/></svg>';
  const min = Math.min.apply(null, arr); const max = Math.max.apply(null, arr); const span = Math.max(1e-6, max-min);
  const pts = arr.map((v,i)=>{ const x = p + (i*(w-2*p))/Math.max(1,arr.length-1); const y = h-p - ((v-min)/span)*(h-2*p); return [x,y]; });
  const path = pts.map((pt,i)=>(i ? 'L' : 'M') + pt[0].toFixed(1) + ' ' + pt[1].toFixed(1)).join(' ');
  const area = path + ' L ' + pts[pts.length-1][0].toFixed(1) + ' ' + (h-p) + ' L ' + pts[0][0].toFixed(1) + ' ' + (h-p) + ' Z';
  const stroke = color || '#39c1ff';
  return '<svg viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="none">' + '<path class="spark-bg" d="M0 ' + (h-1) + ' L' + w + ' ' + (h-1) + '"/>' + '<path class="spark-fill" d="' + area + '"/>' + '<path class="spark-line" style="stroke:' + stroke + '" d="' + path + '"/>' + '</svg>';
}
function setSpark(id, values, color) { const el = document.getElementById(id); if (el) el.innerHTML = sparklineSvg(values, color); }
function historyOf(s, key) { return (s && s.metric_history && Array.isArray(s.metric_history[key])) ? s.metric_history[key] : []; }
function monitorDetailPayloads(s) {
  return (s && s.monitor_detail_payloads && typeof s.monitor_detail_payloads === 'object') ? s.monitor_detail_payloads : {};
}
function statusListRowHtml(it) {
  const name = escapeHtml(String(it && it.name || '--'));
  const stateText = escapeHtml(String(it && it.state_text || '--'));
  const stateClass = escapeHtml(String(it && it.state_class || 'other'));
  return `<li><span>${name}</span><span class="docker-pill ${stateClass}">${stateText}</span></li>`;
}
function renderSplitList(primaryEl, allEl, items, rowHtml, primaryCount) {
  const rows = Array.isArray(items) ? items : [];
  const limit = Number.isFinite(Number(primaryCount)) ? Math.max(0, Number(primaryCount)) : 5;
  const primaryRows = rows.slice(0, limit);
  const remainingRows = rows.slice(limit);
  primaryEl.innerHTML = primaryRows.map(rowHtml).join('');
  allEl.innerHTML = remainingRows.map(rowHtml).join('');
  const details = allEl.closest('details');
  if (details) {
    details.hidden = remainingRows.length === 0;
    if (remainingRows.length === 0) details.open = false;
  }
}
function workloadDetailSummaryView(detailId, metrics, workloadMode) {
  const m = (metrics && typeof metrics === 'object') ? metrics : {};
  if (detailId === 'docker_list') {
    return workloadMode === 'homeassistant'
      ? { valueText: `${m.DOCKRUN ?? '--'} / ${m.DOCKSTOP ?? '--'} / ${m.DOCKUNH ?? '--'}`, subText: 'Started / Stopped / Issue' }
      : { valueText: `${m.DOCKRUN ?? '--'} / ${m.DOCKSTOP ?? '--'} / ${m.DOCKUNH ?? '--'}`, subText: 'Run / Stop / Unhealthy' };
  }
  if (detailId === 'vm_list') {
    return workloadMode === 'homeassistant'
      ? { valueText: `${m.VMSRUN ?? '--'}`, subText: 'Loaded integrations' }
      : { valueText: `${m.VMSRUN ?? '--'} / ${m.VMSPAUSE ?? '--'} / ${m.VMSSTOP ?? '--'} / ${m.VMSOTHER ?? '--'}`, subText: 'Run / Pause / Stop / Other' };
  }
  return null;
}
function renderStatusListDetail(payload, detailId, metrics, workloadMode) {
  const prev = document.getElementById(`${detailId}PrimaryList`);
  const all = document.getElementById(`${detailId}AllList`);
  const hint = document.getElementById(`${detailId}MoreHint`);
  if (!prev || !all || !hint) return;
  const items = Array.isArray(payload && payload.items) ? payload.items : [];
  renderSplitList(prev, all, items, statusListRowHtml, 5);
  const summary = workloadDetailSummaryView(detailId, metrics, workloadMode);
  const hintText = escapeHtml(String(payload && payload.hint || 'Waiting...'));
  if (summary) {
    hint.innerHTML = `<span class="workload-inline-summary"><span class="workload-inline-value">${escapeHtml(summary.valueText)}</span><span>${escapeHtml(summary.subText)}</span></span><span class="workload-inline-hint">${hintText}</span>`;
  } else {
    hint.textContent = String(payload && payload.hint || 'Waiting...');
  }
  const summaryBox = document.getElementById(`${detailId}Summary`);
  const summaryValue = document.getElementById(`${detailId}SummaryValue`);
  const summarySub = document.getElementById(`${detailId}SummarySub`);
  if (summaryBox && summaryValue && summarySub) {
    if (summary) {
      summaryBox.hidden = false;
      summaryValue.textContent = summary.valueText;
      summarySub.textContent = summary.subText;
    } else {
      summaryBox.hidden = true;
    }
  }
}
function updateMonitorDetailsFromMetadata(s, workloadMode) {
  const payloads = monitorDetailPayloads(s);
  const metrics = (s && s.last_metrics && typeof s.last_metrics === 'object') ? s.last_metrics : {};
  monitorDetailSections(s).forEach((detail) => {
    const detailId = String(detail && detail.detail_id || '').trim();
    if (!detailId) return;
    const payload = payloads[detailId] || null;
    renderStatusListDetail(payload, detailId, metrics, workloadMode);
  });
}
function setMonitorMode(mode) {
  if (currentViewMode && currentViewMode !== mode) {
    hideAllSecretInputs();
  }
  const firmwareAvailable = !!document.getElementById('firmwareView');
  const pagesAvailable = !!document.getElementById('pagesView');
  currentViewMode = (mode === 'monitor' || mode === 'logs' || (mode === 'pages' && pagesAvailable) || (mode === 'firmware' && firmwareAvailable)) ? mode : 'setup';
  document.body.classList.toggle('view-firmware', currentViewMode === 'firmware');
  document.body.classList.toggle('view-monitor', currentViewMode === 'monitor');
  document.body.classList.toggle('view-logs', currentViewMode === 'logs');
  document.body.classList.toggle('view-pages', currentViewMode === 'pages');
  try { localStorage.setItem(VIEW_MODE_KEY, currentViewMode); } catch (_) {}
  const b1 = document.getElementById('viewSetupBtn');
  const bf = document.getElementById('viewFirmwareBtn');
  const b2 = document.getElementById('viewMonitorBtn');
  const b3 = document.getElementById('viewLogsBtn');
  const bp = document.getElementById('viewPagesBtn');
  if (bp) bp.classList.toggle('active', currentViewMode === 'pages');
  if (b1) b1.classList.toggle('active', currentViewMode === 'setup');
  if (bf) bf.classList.toggle('active', currentViewMode === 'firmware');
  if (b2) b2.classList.toggle('active', currentViewMode === 'monitor');
  if (b3) b3.classList.toggle('active', currentViewMode === 'logs');
  requestLayoutSync();
}
function initViewMode() {
  try {
    const saved = localStorage.getItem(VIEW_MODE_KEY) || localStorage.getItem(VIEW_MODE_KEY_LEGACY);
    if (saved === 'firmware' || saved === 'monitor' || saved === 'logs' || saved === 'pages') setMonitorMode(saved);
    else setMonitorMode('setup');
  } catch (_) { setMonitorMode('setup'); }
}
document.addEventListener('visibilitychange', () => {
  if (document.hidden) hideAllSecretInputs();
});
window.addEventListener('pagehide', () => {
  hideAllSecretInputs();
});
function applyThemeMode(mode) {
  const root = document.documentElement;
  const target = (mode === 'light' || mode === 'dark') ? mode : 'auto';
  let effective = target;
  if (target === 'auto') {
    root.removeAttribute('data-theme');
    try {
      effective = (typeof window.matchMedia === 'function' && window.matchMedia('(prefers-color-scheme: dark)').matches)
        ? 'dark'
        : 'light';
    } catch (_) {
      effective = 'light';
    }
  } else {
    root.setAttribute('data-theme', target);
  }
  root.setAttribute('data-theme-effective', effective === 'dark' ? 'dark' : 'light');
  const buttons = Array.from(document.querySelectorAll('[data-theme-mode]'));
  buttons.forEach((btn) => {
    btn.classList.toggle('active', String(btn.getAttribute('data-theme-mode') || '') === target);
  });
}
function initThemeMode() {
  const buttons = Array.from(document.querySelectorAll('[data-theme-mode]'));
  if (!buttons.length) return;
  let saved = 'auto';
  try {
    saved = localStorage.getItem(THEME_MODE_KEY) || localStorage.getItem(THEME_MODE_KEY_LEGACY) || 'auto';
  } catch (_) {
    saved = 'auto';
  }
  applyThemeMode(saved);
  buttons.forEach((btn) => {
    btn.addEventListener('click', () => {
      const next = String(btn.getAttribute('data-theme-mode') || 'auto');
      try { localStorage.setItem(THEME_MODE_KEY, next); } catch (_) {}
      applyThemeMode(next);
    });
  });
  if (typeof window.matchMedia === 'function') {
    try {
      themeModeMediaQuery = window.matchMedia('(prefers-color-scheme: dark)');
      const syncAutoTheme = () => {
        let current = 'auto';
        try {
          current = localStorage.getItem(THEME_MODE_KEY) || localStorage.getItem(THEME_MODE_KEY_LEGACY) || 'auto';
        } catch (_) {
          current = 'auto';
        }
        if (current === 'auto') applyThemeMode('auto');
      };
      if (typeof themeModeMediaQuery.addEventListener === 'function') {
        themeModeMediaQuery.addEventListener('change', syncAutoTheme);
      } else if (typeof themeModeMediaQuery.addListener === 'function') {
        themeModeMediaQuery.addListener(syncAutoTheme);
      }
    } catch (_) {}
  }
}
function integrationLabel(id) {
  const key = String(id || '').trim().toLowerCase();
  const meta = integrationDashboardMeta(lastStatusPayload, key);
  if (meta && meta.label) return String(meta.label);
  if (key === 'host_power') return 'Host Power';
  return key ? key.replace(/[_-]+/g, ' ').replace(/\b\w/g, (m) => m.toUpperCase()) : 'Integration';
}
function integrationDashboardRows(s) {
  return Array.isArray(s && s.integration_dashboard) ? s.integration_dashboard : [];
}
function monitorDashboardGroups(s) {
  return Array.isArray(s && s.monitor_dashboard) ? s.monitor_dashboard : [];
}
function monitorDetailSections(s) {
  return Array.isArray(s && s.monitor_details) ? s.monitor_details : [];
}
function integrationDashboardMeta(s, id) {
  const target = String(id || '').trim().toLowerCase();
  if (!target) return null;
  return integrationDashboardRows(s).find((row) => String(row && row.integration_id || '').trim().toLowerCase() === target) || null;
}
function monitorDashboardCardHtml(card) {
  const cardId = String(card && card.card_id || '').trim();
  if (!cardId) return '';
  const label = escapeHtml(String(card && card.label || cardId));
  const subtext = escapeHtml(String(card && card.subtext || ''));
  const sparkKeys = Array.isArray(card && card.spark_keys) ? card.spark_keys : [];
  const sparkSvg = sparkKeys.length ? `<svg id="spark${escapeHtml(cardId)}"></svg>` : '';
  return `<div class="mcard" id="mc${escapeHtml(cardId)}">
    <div class="metric-label">${label}</div>
    <div class="metric-value" id="mv${escapeHtml(cardId)}">--</div>
    <div class="metric-sub" id="ms${escapeHtml(cardId)}">${subtext}</div>
    ${sparkSvg}
  </div>`;
}
function monitorDashboardCardAvailable(card, metrics) {
  const cardId = String(card && card.card_id || '').trim();
  const m = (metrics && typeof metrics === 'object') ? metrics : {};
  if (cardId === 'TEMP') return String(m.TEMPAV || '').trim() === '1';
  if (cardId === 'DISK') return String(m.DISKTAV || '').trim() === '1';
  return true;
}
function visibleMonitorDashboardGroups(s) {
  const metrics = (s && s.last_metrics && typeof s.last_metrics === 'object') ? s.last_metrics : {};
  return monitorDashboardGroups(s).map((group) => {
    const cards = Array.isArray(group && group.cards) ? group.cards : [];
    return { ...group, cards: cards.filter((card) => monitorDashboardCardAvailable(card, metrics)) };
  }).filter((group) => Array.isArray(group.cards) && group.cards.length);
}
function renderMonitorDashboardSections(s) {
  const box = document.getElementById('monitorDashboardSections');
  if (!box) return;
  const groups = visibleMonitorDashboardGroups(s);
  const signature = JSON.stringify(groups);
  if (signature === lastMonitorDashboardSignature) return;
  lastMonitorDashboardSignature = signature;
  if (!groups.length) {
    box.innerHTML = '<div class="monitor-note">Loading dashboard...</div>';
    return;
  }
  box.innerHTML = groups.map((group) => {
    const title = escapeHtml(String(group && group.title || 'Metrics'));
    const iconClass = escapeHtml(String(group && group.icon_class || 'mdi-view-dashboard-outline'));
    const spanClass = escapeHtml(String(group && group.span_class || 'span6'));
    const cards = Array.isArray(group && group.cards) ? group.cards : [];
    return `<section class="mgroup ${spanClass}">
      <h3><span class="gicon" aria-hidden="true"><span class="mdi ${iconClass}"></span></span>${title}</h3>
      <div class="mgroup-grid">${cards.map(monitorDashboardCardHtml).join('')}</div>
    </section>`;
  }).join('');
}
function renderMonitorDetailSectionsHtml(details) {
  const rows = Array.isArray(details) ? details : [];
  if (!rows.length) {
    return '<div class="monitor-note">Loading workloads...</div>';
  }
  return rows.map((detail) => {
    const detailId = escapeHtml(String(detail && detail.detail_id || 'detail'));
    const title = escapeHtml(String(detail && detail.title || 'Details'));
    const iconClass = escapeHtml(String(detail && detail.icon_class || 'mdi-apps'));
    const spanClass = escapeHtml(String(detail && detail.span_class || 'span6'));
    const waitingText = escapeHtml(String(detail && detail.waiting_text || 'Waiting for data...'));
    const showAllText = escapeHtml(String(detail && detail.show_all_text || 'Show all'));
    const body = `<div class="mcard">
            <div class="metric-sub" id="${detailId}MoreHint">${waitingText}</div>
            <ul class="docker-list" id="${detailId}PrimaryList"></ul>
            <details><summary class="monitor-note">${showAllText}</summary><ul class="docker-list" id="${detailId}AllList"></ul></details>
          </div>`;
    return `<section class="mgroup ${spanClass}">
      <h3><span class="gicon" aria-hidden="true"><span class="mdi ${iconClass}"></span></span>${title}</h3>
      <div class="mgroup-grid">${body}</div>
    </section>`;
  }).join('');
}
function renderMonitorDetailSections(s) {
  const workloadBox = document.getElementById('monitorDetailSectionsWorkloads');
  if (!workloadBox) return;
  const details = monitorDetailSections(s);
  const signature = JSON.stringify(details);
  if (signature === lastMonitorDetailSignature) return;
  lastMonitorDetailSignature = signature;
  workloadBox.innerHTML = renderMonitorDetailSectionsHtml(details);
}
function metricNumber(metrics, key) {
  if (!metrics || !Object.prototype.hasOwnProperty.call(metrics, key) || metrics[key] === '') return null;
  const n = Number(metrics[key]);
  return Number.isFinite(n) ? n : null;
}
function metricValueText(metrics, key) {
  if (!metrics || !key || !Object.prototype.hasOwnProperty.call(metrics, key) || metrics[key] === null || metrics[key] === undefined) return '';
  return String(metrics[key] || '').trim();
}
function monitorCardSeverity(kind, values) {
  const primary = Number(values && values.primary);
  const secondary = Number(values && values.secondary);
  switch (String(kind || '')) {
    case 'cpu_pct':
      if (!Number.isFinite(primary)) return null;
      return primary >= 90 ? 'sev-danger' : primary >= 70 ? 'sev-warn' : 'sev-ok';
    case 'mem_pct':
      if (!Number.isFinite(primary)) return null;
      return primary >= 90 ? 'sev-danger' : primary >= 75 ? 'sev-warn' : 'sev-ok';
    case 'cpu_temp':
      if (!Number.isFinite(primary)) return null;
      return primary >= 85 ? 'sev-danger' : primary >= 75 ? 'sev-warn' : 'sev-ok';
    case 'traffic_pair':
    case 'disk_io_pair':
      return ((primary || 0) + (secondary || 0)) > 50000 ? 'sev-warn' : 'sev-ok';
    case 'disk_temp':
      if (!Number.isFinite(primary)) return null;
      return primary >= 55 ? 'sev-danger' : primary >= 48 ? 'sev-warn' : 'sev-ok';
    case 'disk_usage':
      if (!Number.isFinite(primary)) return null;
      return primary >= 92 ? 'sev-danger' : primary >= 80 ? 'sev-warn' : 'sev-ok';
    case 'docker_counts':
      return Number(values && values.tertiary || 0) > 0 ? 'sev-warn' : 'sev-ok';
    case 'always_ok':
      return 'sev-ok';
    default:
      return null;
  }
}
function monitorCardSparkValues(s, card) {
  const keys = Array.isArray(card && card.spark_keys) ? card.spark_keys : [];
  if (!keys.length) return [];
  if (keys.length === 1) return historyOf(s, keys[0]);
  const series = keys.map((key) => historyOf(s, key));
  const size = Math.max(...series.map((items) => items.length), 0);
  return Array.from({ length: size }, (_, index) => series.reduce((sum, items) => sum + Number(items[index] || 0), 0));
}
function monitorCardViewModel(card, metrics, workloadMode) {
  const primary = metricNumber(metrics, card.metric_key);
  const secondary = metricNumber(metrics, card.secondary_metric_key);
  const tertiary = metricNumber(metrics, card.tertiary_metric_key);
  const values = { primary, secondary, tertiary };
  const subtextFallback = String(card && card.subtext || '');
  switch (String(card && card.render_kind || '')) {
    case 'percent_one_decimal':
      if (String(card && card.card_id || '') === 'DISKPCT') {
        const diskName = metricValueText(metrics, card.secondary_metric_key);
        return {
          valueText: primary !== null ? `${primary.toFixed(1)}%` : '--',
          subText: primary !== null ? (diskName || subtextFallback || 'Disk') : 'Waiting for telemetry',
          sev: monitorCardSeverity(card && card.severity_kind, values),
        };
      }
      return {
        valueText: primary !== null ? `${primary.toFixed(1)}%` : '--',
        subText: primary !== null ? subtextFallback : 'Waiting for telemetry',
        sev: monitorCardSeverity(card && card.severity_kind, values),
      };
    case 'temp_one_decimal':
      return {
        valueText: primary !== null ? `${primary.toFixed(1)}°C` : '--',
        subText: subtextFallback || 'Temperature',
        sev: monitorCardSeverity(card && card.severity_kind, values),
      };
    case 'uptime':
      return {
        valueText: primary !== null ? fmtUptimeSec(primary) : '--',
        subText: primary !== null ? `${Math.round(primary)}s total` : 'Waiting for telemetry',
        sev: monitorCardSeverity(card && card.severity_kind, values),
      };
    case 'text_metric':
      return {
        valueText: String((card && card.metric_key && Object.prototype.hasOwnProperty.call(metrics, card.metric_key)) ? metrics[card.metric_key] : '--'),
        subText: subtextFallback,
        sev: monitorCardSeverity(card && card.severity_kind, values),
      };
    case 'pair_round':
      if (String(card && card.card_id || '') === 'NET') {
        return {
          valueText: (primary !== null || secondary !== null) ? `${primary !== null ? fmtNetworkThroughputKbps(primary) : '...'} / ${secondary !== null ? fmtNetworkThroughputKbps(secondary) : '...'}` : '--',
          subText: 'RX / TX',
          sev: monitorCardSeverity(card && card.severity_kind, values),
        };
      }
      return {
        valueText: (primary !== null || secondary !== null) ? `${primary !== null ? Math.round(primary) : '...'} / ${secondary !== null ? Math.round(secondary) : '...'}` : '--',
        subText: subtextFallback,
        sev: monitorCardSeverity(card && card.severity_kind, values),
      };
    case 'disk_temp_usage':
      {
        const available = secondary !== null ? secondary > 0 : true;
        const diskName = metricValueText(metrics, card.tertiary_metric_key);
        return {
          valueText: (available && primary !== null) ? `${primary.toFixed(1)}°C` : '--',
          subText: available ? (diskName || subtextFallback || 'Disk sensor') : 'No sensor',
          sev: available ? monitorCardSeverity(card && card.severity_kind, values) : null,
        };
      }
    case 'integer':
      return {
        valueText: primary !== null ? `${Math.round(primary)}` : '--',
        subText: subtextFallback,
        sev: monitorCardSeverity(card && card.severity_kind, values),
      };
    case 'integer_percent':
      return {
        valueText: primary !== null ? `${Math.round(primary)}%` : '--',
        subText: subtextFallback,
        sev: monitorCardSeverity(card && card.severity_kind, values),
      };
    case 'docker_counts':
      return {
        valueText: `${metrics.DOCKRUN ?? '--'} / ${metrics.DOCKSTOP ?? '--'} / ${metrics.DOCKUNH ?? '--'}`,
        subText: subtextFallback,
        sev: monitorCardSeverity(card && card.severity_kind, { primary: metrics.DOCKRUN, secondary: metrics.DOCKSTOP, tertiary: metrics.DOCKUNH }),
      };
    case 'vm_counts':
      return {
        valueText: workloadMode === 'homeassistant'
          ? `${metrics.VMSRUN ?? '--'}`
          : `${metrics.VMSRUN ?? '--'} / ${metrics.VMSPAUSE ?? '--'} / ${metrics.VMSSTOP ?? '--'} / ${metrics.VMSOTHER ?? '--'}`,
        subText: subtextFallback,
        sev: monitorCardSeverity(card && card.severity_kind, values),
      };
    default:
      return {
        valueText: primary !== null ? String(primary) : '--',
        subText: subtextFallback,
        sev: monitorCardSeverity(card && card.severity_kind, values),
      };
  }
}
function updateMonitorCardsFromMetadata(s, workloadMode) {
  const metrics = (s && s.last_metrics && typeof s.last_metrics === 'object') ? s.last_metrics : {};
  visibleMonitorDashboardGroups(s).forEach((group) => {
    const cards = Array.isArray(group && group.cards) ? group.cards : [];
    cards.forEach((card) => {
      const view = monitorCardViewModel(card, metrics, workloadMode);
      setMetricCard(String(card.card_id || ''), view.valueText, view.subText, view.sev);
      const sparkColor = String(card && card.spark_color || '').trim();
      const sparkValues = monitorCardSparkValues(s, card);
      if (sparkColor && sparkValues.length) setSpark(`spark${String(card.card_id || '')}`, sparkValues, sparkColor);
      else if (sparkColor) setSpark(`spark${String(card.card_id || '')}`, [], sparkColor);
    });
  });
}
function updateMonitorDashboard(s) {
  if (!s || typeof s !== 'object') return;
  const modeToken = String((s && s.platform_mode) || '').trim().toLowerCase().replace(/[-_]/g, '');
  const workloadMode = modeToken === 'homeassistant' ? 'homeassistant' : 'host';
  renderMonitorDashboardSections(s);
  renderMonitorDetailSections(s);
  const m = (s.last_metrics && typeof s.last_metrics === 'object') ? s.last_metrics : {};
  updateMonitorCardsFromMetadata(s, workloadMode);
  updateMonitorDetailsFromMetadata(s, workloadMode);
}
async function pollLogs() {
  try {
    const r = await fetch(`${routeUrl('logs', 'api/logs')}?since=${nextLogId}`);
    const data = await r.json();
    for (const row of data.lines) { mainLogRows.push(row); nextLogId = row.id + 1; }
    renderMainLogs();
  } catch (_) {}
}
function isMetricLogRowText(text) {
  const t = String(text || '');
  return /\bBROWSER_METRICS=/.test(t) || /\b[A-Z][A-Z0-9_]*=.*\bPOWER=/.test(t);
}
function isIssueLogRowText(text) {
  return classifyLogSeverity(text).issue;
}
function setLogFilterPillState(btn, active) {
  if (!btn) return;
  btn.classList.toggle('active', !!active);
  btn.setAttribute('aria-pressed', active ? 'true' : 'false');
}
function renderLogControls() {
  setLogFilterPillState(document.getElementById('logsFilterAllBtn'), mainLogFilter === 'all');
  setLogFilterPillState(document.getElementById('logsFilterIssuesBtn'), mainLogFilter === 'issues');
  setLogFilterPillState(document.getElementById('toggleHideMetricLogsBtn'), hideMetricLogs);
  setLogFilterPillState(document.getElementById('toggleLogsFollowBtn'), followMainLogs);
  setLogFilterPillState(document.getElementById('toggleCommFollowBtn'), followCommLogs);
}
function renderMainLogs() {
  const box = document.getElementById('logs');
  if (!box) return;
  const atBottom = Math.abs((box.scrollHeight - box.clientHeight) - box.scrollTop) < 8;
  let rows = mainLogRows;
  if (hideMetricLogs) rows = rows.filter((r)=> !isMetricLogRowText(r && r.text));
  if (mainLogFilter === 'issues') rows = rows.filter((r)=> isIssueLogRowText(r && r.text));
  if (!rows.length) {
    box.textContent = mainLogFilter === 'issues'
      ? 'No warnings or errors in the current log window.'
      : 'No bridge log entries.';
  } else {
    box.innerHTML = rows.map((r)=> renderLogRowHtml(r && r.text)).join('');
  }
  if (followMainLogs || atBottom) box.scrollTop = box.scrollHeight;
}
function renderCommLogs() {
  const box = document.getElementById('commLogs');
  if (!box) return;
  const atBottom = Math.abs((box.scrollHeight - box.clientHeight) - box.scrollTop) < 8;
  if (!commLogRows.length) {
    box.textContent = 'No bridge events.';
  } else {
    box.innerHTML = commLogRows.map((r)=> renderLogRowHtml(r && r.text)).join('');
  }
  if (followCommLogs || atBottom) box.scrollTop = box.scrollHeight;
}
async function pollCommLogs() {
  try {
    const r = await fetch(`${routeUrl('comm_logs', 'api/comm-logs')}?since=${nextCommLogId}`);
    const data = await r.json();
    for (const row of data.lines) { commLogRows.push(row); nextCommLogId = row.id + 1; }
    renderCommLogs();
  } catch (_) {}
}
function setResult(el, text, isError) {
  if (!el) return;
  el.textContent = text;
  el.style.color = isError ? 'var(--danger)' : '';
}
function setActiveSourceHint(id, text, isWarning = false) {
  const el = document.getElementById(id);
  if (!el) return;
  el.textContent = text || '';
  el.style.color = text ? (isWarning ? 'var(--warning)' : 'var(--muted)') : '';
}
function setSensorChip(chipId, mode, text) {
  const el = document.getElementById(chipId);
  if (!el) return;
  el.classList.remove('auto', 'detected', 'missing');
  el.classList.add(mode || 'auto');
  el.textContent = text || 'Auto';
}
function currentSelectValues(selectEl, includeSynthetic = true) {
  if (!selectEl) return [];
  return Array.from(selectEl.options || [])
    .filter((o)=> includeSynthetic || !(o.dataset && o.dataset.synthetic))
    .map((o)=>String(o.value || '').trim())
    .filter(Boolean);
}
function updateSensorValidationChips() {
  const cpuInput = document.getElementById('cpuTempSensorInput');
  const cpuSel = document.getElementById('cpuTempSensorSelect');

  const cpuVal = cpuInput ? String(cpuInput.value || '').trim() : '';
  const cpuChoices = new Set(currentSelectValues(cpuSel, false));

  if (!cpuVal) setSensorChip('cpuTempSensorChip', 'auto', 'Auto');
  else if (cpuChoices.has(cpuVal)) setSensorChip('cpuTempSensorChip', 'detected', 'Detected');
  else setSensorChip('cpuTempSensorChip', 'missing', 'Not detected');
}
function updateSerialPortValidationChip() {
  const input = document.getElementById('serialPortInput');
  const sel = document.getElementById('serialPortsSelect');
  const val = input ? String(input.value || '').trim() : '';
  const choices = new Set(currentSelectValues(sel, false));
  if (!val) setSensorChip('serialPortChip', 'auto', 'Auto');
  else if (choices.has(val)) setSensorChip('serialPortChip', 'detected', 'Detected');
  else setSensorChip('serialPortChip', 'missing', 'Not detected');
}
function fillSelect(selectEl, items, emptyLabel) {
  if (!selectEl) return;
  selectEl.innerHTML = '';
  const rows = Array.isArray(items) ? items : [];
  if (!rows.length) {
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = emptyLabel;
    selectEl.appendChild(opt);
    return;
  }
  for (const item of rows) {
    const opt = document.createElement('option');
    opt.value = String(item || '');
    opt.textContent = String(item || '');
    selectEl.appendChild(opt);
  }
}
function syncSavedSelectOptions(selectEl, values, selectedValue) {
  if (!selectEl) return;
  Array.from(selectEl.options || []).forEach((opt) => {
    if (opt.dataset && opt.dataset.synthetic === 'saved') opt.remove();
  });
  const normalized = [];
  const seen = new Set();
  const source = Array.isArray(values) ? values : [values];
  for (const raw of source) {
    const value = String(raw || '').trim();
    if (!value || seen.has(value)) continue;
    seen.add(value);
    normalized.push(value);
  }
  const existing = currentSelectValues(selectEl);
  for (let i = normalized.length - 1; i >= 0; i -= 1) {
    const value = normalized[i];
    if (existing.includes(value)) continue;
    const opt = document.createElement('option');
    opt.value = value;
    opt.textContent = `${value} (saved)`;
    opt.dataset.synthetic = 'saved';
    selectEl.insertBefore(opt, selectEl.firstChild);
  }
  const preferred = String(selectedValue || '').trim();
  if (preferred) {
    selectEl.value = preferred;
    return;
  }
  if (normalized.length === 1) selectEl.value = normalized[0];
}
function getConfiguredInterfaceValue() {
  const input = document.getElementById('ifaceInput');
  return input ? String(input.value || '').trim() : '';
}
function syncInterfaceSelection(preferredValue) {
  const sel = document.getElementById('ifaceSelect');
  if (!sel) return;
  const value = String(preferredValue || '').trim();
  if (!value) {
    syncSavedSelectOptions(sel, [], '');
    sel.value = '';
    return;
  }
  syncSavedSelectOptions(sel, value, value);
}
function getConfiguredSerialPortValue() {
  const input = document.getElementById('serialPortInput');
  return input ? String(input.value || '').trim() : '';
}
function syncSerialPortSelection(preferredValue) {
  const sel = document.getElementById('serialPortsSelect');
  if (!sel) return;
  const value = String(preferredValue || '').trim();
  if (!value) {
    syncSavedSelectOptions(sel, [], '');
    sel.value = '';
    return;
  }
  syncSavedSelectOptions(sel, value, value);
}
function getConfiguredDiskValues() {
  const diskInput = document.getElementById('diskDeviceInput');
  const tempInput = document.getElementById('diskTempDeviceInput');
  const diskValue = diskInput ? String(diskInput.value || '').trim() : '';
  const tempValue = tempInput ? String(tempInput.value || '').trim() : '';
  return {
    diskValue,
    tempValue,
    values: [diskValue, tempValue].filter(Boolean),
    selectedValue: diskValue || tempValue || '',
  };
}
function syncDiskSelection() {
  const sel = document.getElementById('diskDeviceSelect');
  if (!sel) return;
  const cfg = getConfiguredDiskValues();
  syncSavedSelectOptions(sel, cfg.values, cfg.selectedValue);
}
function getConfiguredCpuSensorValue() {
  const input = document.getElementById('cpuTempSensorInput');
  return input ? String(input.value || '').trim() : '';
}
function syncCpuSensorSelection(preferredValue) {
  const sel = document.getElementById('cpuTempSensorSelect');
  if (!sel) return;
  const value = String(preferredValue || '').trim();
  if (!value) {
    syncSavedSelectOptions(sel, [], '');
    sel.value = '';
    return;
  }
  syncSavedSelectOptions(sel, value, value);
}
function updateTelemetrySourceHints(s) {
  const rows = [
    ['ifaceResultActive', getConfiguredInterfaceValue(), String((s && s.active_iface) || '').trim(), 'interface'],
    ['diskResultActive', getConfiguredDiskValues().selectedValue, String((s && s.active_disk) || '').trim(), 'disk device'],
    ['cpuTempSensorResultActive', getConfiguredCpuSensorValue(), String((s && s.active_cpu_temp_sensor) || '').trim(), 'CPU temp sensor'],
  ];
  rows.forEach(([id, configuredRaw, activeRaw, label]) => {
    const configured = String(configuredRaw || '').trim();
    const active = String(activeRaw || '').trim();
    if (configured && active) {
      setActiveSourceHint(
        String(id),
        configured === active
          ? `Active ${label}: ${active}`
          : `Active ${label}: ${active} (saved override: ${configured})`
      );
      return;
    }
    if (active) {
      setActiveSourceHint(String(id), `Active ${label}: ${active} (auto-detected)`);
      return;
    }
    if (configured) {
      setActiveSourceHint(String(id), `Saved ${label}: ${configured}`);
      return;
    }
    setActiveSourceHint(String(id), '');
  });
}
function getConfiguredDockerSocketValue() {
  const input = document.getElementById('dockerSocketInput');
  return input ? String(input.value || '').trim() : '';
}
function syncDockerSocketSelection(preferredValue) {
  const sel = document.getElementById('dockerSocketSelect');
  if (!sel) return;
  const value = String(preferredValue || '').trim();
  if (!value) {
    syncSavedSelectOptions(sel, [], '');
    sel.value = '';
    return;
  }
  syncSavedSelectOptions(sel, value, value);
}
function getConfiguredVirshBinaryValue() {
  const input = document.getElementById('virshBinaryInput');
  return input ? String(input.value || '').trim() : '';
}
function syncVirshBinarySelection(preferredValue) {
  const sel = document.getElementById('virshBinarySelect');
  if (!sel) return;
  const value = String(preferredValue || '').trim();
  if (!value) {
    syncSavedSelectOptions(sel, [], '');
    sel.value = '';
    return;
  }
  syncSavedSelectOptions(sel, value, value);
}
function getConfiguredVirshUriValue() {
  const input = document.getElementById('virshUriInput');
  return input ? String(input.value || '').trim() : '';
}
function syncVirshUriSelection(preferredValue) {
  const sel = document.getElementById('virshUriSelect');
  if (!sel) return;
  const value = String(preferredValue || '').trim();
  if (!value) {
    syncSavedSelectOptions(sel, [], '');
    sel.value = '';
    return;
  }
  syncSavedSelectOptions(sel, value, value);
}
async function fetchHardwareChoices() {
  const r = await fetch(routeUrl('hardware_choices', 'api/hardware-choices'));
  return await r.json();
}
async function refreshInterfaceChoices() {
  const btn = document.getElementById('refreshIfaceBtn');
  const sel = document.getElementById('ifaceSelect');
  const result = document.getElementById('ifaceResult');
  if (!btn || !sel || !result) return;
  btn.disabled = true;
  setResult(result, 'Refreshing...');
  try {
    const data = await fetchHardwareChoices();
    const rows = data && Array.isArray(data.network_ifaces) ? data.network_ifaces : [];
    fillSelect(sel, rows, '(no interfaces found)');
    const configured = getConfiguredInterfaceValue();
    syncInterfaceSelection(configured);
    if (configured) {
      const detected = rows.includes(configured);
      setResult(
        result,
        detected
          ? `Found ${rows.length} interface(s). Saved interface ${configured} selected.`
          : `Found ${rows.length} interface(s). Saved interface ${configured} is not currently detected.`,
        !detected
      );
    } else {
      setResult(result, rows.length ? `Found ${rows.length} interface(s)` : 'No interfaces detected');
    }
  } catch (_) {
    setResult(result, 'Failed to load interfaces', true);
  } finally {
    btn.disabled = false;
    updateSensorValidationChips();
  }
}
async function refreshDiskChoices() {
  const btn = document.getElementById('refreshDiskBtn');
  const sel = document.getElementById('diskDeviceSelect');
  const result = document.getElementById('diskResult');
  if (!btn || !sel || !result) return;
  btn.disabled = true;
  setResult(result, 'Refreshing...');
  try {
    const data = await fetchHardwareChoices();
    const rows = data && Array.isArray(data.disk_devices) ? data.disk_devices : [];
    fillSelect(sel, rows, '(no disk devices found)');
    const cfg = getConfiguredDiskValues();
    syncDiskSelection();
    if (cfg.values.length) {
      const missing = cfg.values.filter((value) => !rows.includes(value));
      const savedSummary = [];
      if (cfg.diskValue) savedSummary.push(`disk=${cfg.diskValue}`);
      if (cfg.tempValue && cfg.tempValue !== cfg.diskValue) savedSummary.push(`temp=${cfg.tempValue}`);
      setResult(
        result,
        missing.length
          ? `Found ${rows.length} disk device(s). Saved ${savedSummary.join(', ')} is not fully detected.`
          : `Found ${rows.length} disk device(s). Saved ${savedSummary.join(', ')} selected.`,
        missing.length > 0
      );
    } else {
      setResult(result, rows.length ? `Found ${rows.length} disk device(s)` : 'No disk devices detected');
    }
  } catch (_) {
    setResult(result, 'Failed to load disk devices', true);
  } finally {
    btn.disabled = false;
    updateSensorValidationChips();
  }
}
async function refreshCpuSensorChoices() {
  const btn = document.getElementById('refreshCpuTempSensorBtn');
  const sel = document.getElementById('cpuTempSensorSelect');
  const result = document.getElementById('cpuTempSensorResult');
  if (!btn || !sel || !result) return;
  btn.disabled = true;
  setResult(result, 'Refreshing...');
  try {
    const data = await fetchHardwareChoices();
    const rows = data && Array.isArray(data.cpu_temp_sensors) ? data.cpu_temp_sensors : [];
    fillSelect(sel, rows, '(no CPU temp sensors found)');
    const configured = getConfiguredCpuSensorValue();
    syncCpuSensorSelection(configured);
    if (configured) {
      const detected = rows.includes(configured);
      setResult(
        result,
        detected
          ? `Found ${rows.length} CPU temp sensor(s). Saved sensor ${configured} selected.`
          : `Found ${rows.length} CPU temp sensor(s). Saved sensor ${configured} is not currently detected.`,
        !detected
      );
    } else {
      setResult(result, rows.length ? `Found ${rows.length} CPU temp sensor(s)` : 'No CPU temp sensors detected');
    }
  } catch (_) {
    setResult(result, 'Failed to load CPU temp sensors', true);
  } finally {
    btn.disabled = false;
    updateSensorValidationChips();
  }
}
async function refreshDockerSocketChoices() {
  const btn = document.getElementById('refreshDockerSocketBtn');
  const sel = document.getElementById('dockerSocketSelect');
  const result = document.getElementById('dockerSocketResult');
  if (!btn || !sel || !result) return;
  btn.disabled = true;
  setResult(result, 'Refreshing...');
  try {
    const data = await fetchHardwareChoices();
    const rows = data && Array.isArray(data.docker_sockets) ? data.docker_sockets : [];
    fillSelect(sel, rows, '(no docker sockets found)');
    const configured = getConfiguredDockerSocketValue();
    syncDockerSocketSelection(configured);
    if (configured) {
      const detected = rows.includes(configured);
      setResult(
        result,
        detected
          ? `Found ${rows.length} Docker socket(s). Saved socket ${configured} selected.`
          : `Found ${rows.length} Docker socket(s). Saved socket ${configured} is not currently detected.`,
        !detected
      );
    } else {
      setResult(result, rows.length ? `Found ${rows.length} Docker socket(s)` : 'No Docker sockets detected');
    }
  } catch (_) {
    setResult(result, 'Failed to load Docker sockets', true);
  } finally {
    btn.disabled = false;
  }
}
async function refreshVirshBinaryChoices() {
  const btn = document.getElementById('refreshVirshBinaryBtn');
  const sel = document.getElementById('virshBinarySelect');
  const result = document.getElementById('virshBinaryResult');
  if (!btn || !sel || !result) return;
  btn.disabled = true;
  setResult(result, 'Refreshing...');
  try {
    const data = await fetchHardwareChoices();
    const rows = data && Array.isArray(data.virsh_binaries) ? data.virsh_binaries : [];
    fillSelect(sel, rows, '(no virsh binaries found)');
    const configured = getConfiguredVirshBinaryValue();
    syncVirshBinarySelection(configured);
    if (configured) {
      const detected = rows.includes(configured);
      setResult(
        result,
        detected
          ? `Found ${rows.length} virsh binary path(s). Saved binary ${configured} selected.`
          : `Found ${rows.length} virsh binary path(s). Saved binary ${configured} is not currently detected.`,
        !detected
      );
    } else {
      setResult(result, rows.length ? `Found ${rows.length} virsh binary path(s)` : 'No virsh binaries detected');
    }
  } catch (_) {
    setResult(result, 'Failed to load virsh binaries', true);
  } finally {
    btn.disabled = false;
  }
}
async function refreshVirshUriChoices() {
  const btn = document.getElementById('refreshVirshUriBtn');
  const sel = document.getElementById('virshUriSelect');
  const result = document.getElementById('virshUriResult');
  if (!btn || !sel || !result) return;
  btn.disabled = true;
  setResult(result, 'Refreshing...');
  try {
    const data = await fetchHardwareChoices();
    const rows = data && Array.isArray(data.virsh_uris) ? data.virsh_uris : [];
    fillSelect(sel, rows, '(no virsh URIs found)');
    const configured = getConfiguredVirshUriValue();
    syncVirshUriSelection(configured);
    if (configured) {
      const detected = rows.includes(configured);
      setResult(
        result,
        detected
          ? `Found ${rows.length} virsh URI(s). Saved URI ${configured} selected.`
          : `Found ${rows.length} virsh URI(s). Saved URI ${configured} is not currently detected.`,
        !detected
      );
    } else {
      setResult(result, rows.length ? `Found ${rows.length} virsh URI(s)` : 'No virsh URIs detected');
    }
  } catch (_) {
    setResult(result, 'Failed to load virsh URIs', true);
  } finally {
    btn.disabled = false;
  }
}
function copySelected(selectId, inputId, resultId, noun) {
  const sel = document.getElementById(selectId);
  const input = document.getElementById(inputId);
  const result = document.getElementById(resultId);
  if (!sel || !input) return;
  if (!sel.value) {
    setResult(result, `Select a ${noun} first`, true);
    return;
  }
  input.value = sel.value;
  setResult(result, `Copied selected ${noun}`);
  updateSensorValidationChips();
}
function copyDiskSelection(mode) {
  const sel = document.getElementById('diskDeviceSelect');
  const disk = document.getElementById('diskDeviceInput');
  const temp = document.getElementById('diskTempDeviceInput');
  const result = document.getElementById('diskResult');
  if (!sel || !disk || !temp) return;
  if (!sel.value) {
    setResult(result, 'Select a disk device first', true);
    return;
  }
  if (mode === 'disk' || mode === 'both') disk.value = sel.value;
  if (mode === 'temp' || mode === 'both') temp.value = sel.value;
  if (mode === 'both') setResult(result, 'Copied selected disk to both fields');
  else if (mode === 'temp') setResult(result, 'Copied selected disk to disk_temp_device');
  else setResult(result, 'Copied selected disk to disk_device');
}

async function refreshSerialPorts() {
  const sel = document.getElementById('serialPortsSelect');
  const result = document.getElementById('portsResult');
  const btn = document.getElementById('refreshPortsBtn');
  if (!sel || !result || !btn) return;
  result.style.color = '';
  result.textContent = 'Refreshing...';
  btn.disabled = true;
  try {
    const r = await fetch(routeUrl('ports', 'api/ports'));
    const data = await r.json();
    const ports = (data && Array.isArray(data.ports)) ? data.ports : [];
    fillSelect(sel, ports, '(no serial ports found)');
    const configured = getConfiguredSerialPortValue();
    syncSerialPortSelection(configured);
    if (configured) {
      const detected = ports.includes(configured);
      setResult(
        result,
        detected
          ? `Found ${ports.length} port(s). Saved port ${configured} selected.`
          : `Found ${ports.length} port(s). Saved port ${configured} is not currently detected.`,
        !detected
      );
    } else {
      setResult(result, ports.length ? `Found ${ports.length} port(s)` : 'No ports detected');
    }
  } catch (_) {
    setResult(result, 'Failed to load ports', true);
  } finally {
    btn.disabled = false;
    updateSerialPortValidationChip();
  }
}
function useSelectedPort() {
  const sel = document.getElementById('serialPortsSelect');
  const input = document.getElementById('serialPortInput');
  const result = document.getElementById('portsResult');
  if (!sel || !input) return;
  if (!sel.value) {
    if (result) {
      result.textContent = 'Select a port first';
      result.style.color = 'var(--danger)';
    }
    return;
  }
  input.value = sel.value;
  if (result) {
    result.textContent = 'Copied selected port to serial_port';
    result.style.color = 'var(--accent)';
  }
  updateSerialPortValidationChip();
}
async function testSerialPort() {
  const result = document.getElementById('testSerialResult');
  const btn = document.getElementById('testSerialBtn');
  const portEl = document.getElementById('serialPortInput');
  const baudEl = document.getElementById('baudInput');
  if (!result || !btn || !portEl || !baudEl) return;
  result.style.color = '';
  result.textContent = 'Testing...';
  btn.disabled = true;
  try {
    const r = await fetch(routeUrl('test_serial', 'api/test-serial'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ port: portEl.value, baud: Number(baudEl.value || 115200) })
    });
    const data = await r.json();
    result.textContent = (data && data.message) ? data.message : (r.ok ? 'Port opened' : 'Port test failed');
    result.style.color = r.ok ? 'var(--accent)' : 'var(--danger)';
  } catch (_) {
    result.textContent = 'Port test error';
    result.style.color = 'var(--danger)';
  } finally {
    btn.disabled = false;
  }
}
async function detectHostPowerDefaults() {
  const btn = document.getElementById('detectHostPowerBtn');
  const shutdownEl = document.getElementById('shutdownCmdInput');
  const restartEl = document.getElementById('restartCmdInput');
  const sudoEl = document.querySelector('input[name="host_cmd_use_sudo"]');
  const result = document.getElementById('hostPowerDetectResult');
  if (!btn || !shutdownEl || !restartEl || !result) return;
  result.style.color = '';
  result.textContent = 'Detecting...';
  btn.disabled = true;
  try {
    const r = await fetch(routeUrl('host_power_defaults', 'api/host-power-defaults'));
    const data = await r.json();
    const items = Array.isArray(data && data.items) ? data.items : [];
    const byId = Object.create(null);
    for (const item of items) {
      if (!item || typeof item.command_id !== 'string') continue;
      byId[item.command_id] = item;
    }
    if (byId.host_shutdown && typeof byId.host_shutdown.default_command === 'string') shutdownEl.value = byId.host_shutdown.default_command;
    else if (data && typeof data.shutdown_cmd === 'string') shutdownEl.value = data.shutdown_cmd;
    if (byId.host_restart && typeof byId.host_restart.default_command === 'string') restartEl.value = byId.host_restart.default_command;
    else if (data && typeof data.restart_cmd === 'string') restartEl.value = data.restart_cmd;
    if (sudoEl && data && Object.prototype.hasOwnProperty.call(data, 'host_cmd_use_sudo')) {
      sudoEl.checked = Boolean(data.host_cmd_use_sudo);
    }
    const osName = platformModeLabel(data && data.os);
    const loadedCount = items.filter((item) => item && typeof item.default_command === 'string' && item.default_command).length;
    if ((shutdownEl.value || restartEl.value)) {
      result.textContent = `Loaded ${loadedCount || 0} registered host power defaults for ${osName}`;
      result.style.color = 'var(--accent)';
    } else {
      result.textContent = `No defaults available for ${osName}`;
      result.style.color = 'var(--danger)';
    }
  } catch (_) {
    result.textContent = 'Failed to detect host power commands';
    result.style.color = 'var(--danger)';
  } finally {
    btn.disabled = false;
  }
}

async function checkHostPowerPermissions() {
  const btn = document.getElementById('checkHostPowerBtn');
  const shutdownEl = document.getElementById('shutdownCmdInput');
  const restartEl = document.getElementById('restartCmdInput');
  const sudoEl = document.querySelector('input[name="host_cmd_use_sudo"]');
  const result = document.getElementById('hostPowerCheckResult');
  if (!btn || !shutdownEl || !restartEl || !result) return;
  result.style.color = '';
  result.textContent = 'Checking...';
  btn.disabled = true;
  try {
    const r = await fetch(routeUrl('host_power_check', 'api/host-power-check'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        shutdown_cmd: shutdownEl.value || '',
        restart_cmd: restartEl.value || '',
        host_cmd_use_sudo: Boolean(sudoEl && sudoEl.checked)
      })
    });
    const data = await r.json();
    const rows = Array.isArray(data && data.checks) ? data.checks : [];
    const summary = rows.map((row) => {
      const label = row && row.cmd ? String(row.cmd) : 'command';
      const ok = row && row.ok ? 'OK' : 'Issue';
      const message = row && row.message ? String(row.message) : '';
      return `${label}: ${ok}${message ? ` (${message})` : ''}`;
    }).join(' · ');
    result.textContent = summary || (r.ok ? 'Power commands look usable' : 'Power command check failed');
    result.style.color = r.ok ? 'var(--accent)' : 'var(--danger)';
  } catch (_) {
    result.textContent = 'Failed to check host power permissions';
    result.style.color = 'var(--danger)';
  } finally {
    btn.disabled = false;
  }
}

async function clearLogs() {
  const btn = document.getElementById('clearLogsBtn');
  const box = document.getElementById('logs');
  if (!btn || !box) return;
  btn.disabled = true;
  try {
    const r = await fetch(routeUrl('logs_clear', 'api/logs/clear'), { method: 'POST' });
    if (r.ok) {
      mainLogRows = [];
      renderMainLogs();
      nextLogId = 1;
    }
  } catch (_) {
  } finally {
    btn.disabled = false;
  }
}

function downloadLogs() {
  window.location.href = routeUrl('logs_text', 'api/logs/text');
}
function initMainLogsBuffer() {
  const box = document.getElementById('logs');
  if (!box) return;
  const txt = String(box.textContent || '');
  if (!txt || txt === 'No bridge log entries.') {
    mainLogRows = [];
    return;
  }
  const parts = txt.match(/[^\n]*\n|[^\n]+$/g) || [];
  mainLogRows = parts.map((t, i)=>({ id: -(parts.length - i), text: t }));
  renderMainLogs();
}
function initCommLogsBuffer() {
  const box = document.getElementById('commLogs');
  if (!box) return;
  const txt = String(box.textContent || '');
  if (!txt || txt === 'No bridge events.') {
    commLogRows = [];
    return;
  }
  const parts = txt.match(/[^\n]*\n|[^\n]+$/g) || [];
  commLogRows = parts.map((t, i)=>({ id: -(parts.length - i), text: t }));
  renderCommLogs();
}
function setMainLogFilter(mode) {
  mainLogFilter = mode === 'issues' ? 'issues' : 'all';
  try { localStorage.setItem(LOG_FILTER_KEY, mainLogFilter); } catch (_) {}
  renderLogControls();
  renderMainLogs();
}
function toggleHideMetricLogs() {
  hideMetricLogs = !hideMetricLogs;
  try { localStorage.setItem(HIDE_METRIC_LOGS_KEY, hideMetricLogs ? '1' : '0'); } catch (_) {}
  renderLogControls();
  renderMainLogs();
}
function toggleFollowMainLogs() {
  followMainLogs = !followMainLogs;
  try { localStorage.setItem(FOLLOW_MAIN_LOGS_KEY, followMainLogs ? '1' : '0'); } catch (_) {}
  renderLogControls();
  renderMainLogs();
}
function toggleFollowCommLogs() {
  followCommLogs = !followCommLogs;
  try { localStorage.setItem(FOLLOW_COMM_LOGS_KEY, followCommLogs ? '1' : '0'); } catch (_) {}
  renderLogControls();
  renderCommLogs();
}
function initHideMetricLogs() {
  try {
    const v = localStorage.getItem(HIDE_METRIC_LOGS_KEY) || localStorage.getItem(HIDE_METRIC_LOGS_KEY_LEGACY);
    hideMetricLogs = (v === '1');
  } catch (_) {
    hideMetricLogs = false;
  }
  try {
    const v = localStorage.getItem(LOG_FILTER_KEY) || localStorage.getItem(LOG_FILTER_KEY_LEGACY);
    mainLogFilter = (v === 'issues') ? 'issues' : 'all';
  } catch (_) {
    mainLogFilter = 'all';
  }
  try {
    const v = localStorage.getItem(FOLLOW_MAIN_LOGS_KEY) || localStorage.getItem(FOLLOW_MAIN_LOGS_KEY_LEGACY);
    followMainLogs = (v !== '0');
  } catch (_) {
    followMainLogs = true;
  }
  try {
    const v = localStorage.getItem(FOLLOW_COMM_LOGS_KEY) || localStorage.getItem(FOLLOW_COMM_LOGS_KEY_LEGACY);
    followCommLogs = (v !== '0');
  } catch (_) {
    followCommLogs = true;
  }
  renderLogControls();
  renderMainLogs();
  renderCommLogs();
}

async function clearCommLogs() {
  const btn = document.getElementById('clearCommLogsBtn');
  const box = document.getElementById('commLogs');
  if (!btn || !box) return;
  btn.disabled = true;
  try {
    const r = await fetch(routeUrl('comm_logs_clear', 'api/comm-logs/clear'), { method: 'POST' });
    if (r.ok) {
      commLogRows = [];
      renderCommLogs();
      nextCommLogId = 1;
    }
  } catch (_) {
  } finally {
    btn.disabled = false;
  }
}

function downloadCommLogs() {
  window.location.href = routeUrl('comm_logs_text', 'api/comm-logs/text');
}

function secretRevealUrl(fieldName) {
  const template = routeUrl('config_secret_base', 'api/config-secret/__FIELD__');
  return template.replace('__FIELD__', encodeURIComponent(String(fieldName || '')));
}

function setSecretToggleState(btn, input, revealed) {
  if (!btn || !input) return;
  input.type = revealed ? 'text' : 'password';
  btn.setAttribute('data-secret-visible', revealed ? '1' : '0');
  btn.setAttribute('aria-label', revealed ? 'Hide value' : 'Show value');
  btn.setAttribute('title', revealed ? 'Hide value' : 'Show value');
  const icon = btn.querySelector('.mdi');
  if (icon) icon.className = `mdi ${revealed ? 'mdi-eye-outline' : 'mdi-eye-off-outline'}`;
}

function clearStoredRevealedSecret(input) {
  if (!input) return;
  if (String(input.dataset.secretLoaded || '') !== 'stored') return;
  if (String(input.dataset.secretDirty || '') === '1') return;
  input.value = '';
  delete input.dataset.secretLoaded;
  delete input.dataset.secretDirty;
}

function hideAllSecretInputs() {
  const buttons = Array.from(document.querySelectorAll('.secret-toggle-btn'));
  buttons.forEach((btn) => {
    const wrap = btn.closest('.secret-input-wrap');
    const input = wrap ? wrap.querySelector('input') : null;
    if (!input) return;
    clearStoredRevealedSecret(input);
    setSecretToggleState(btn, input, false);
  });
}

async function initSecretToggles() {
  const buttons = Array.from(document.querySelectorAll('.secret-toggle-btn'));
  buttons.forEach((btn) => {
    const wrap = btn.closest('.secret-input-wrap');
    const input = wrap ? wrap.querySelector('input') : null;
    if (!input) return;
    setSecretToggleState(btn, input, false);
    input.addEventListener('input', () => {
      if (String(input.dataset.secretLoaded || '') === 'stored') {
        input.dataset.secretDirty = '1';
      }
    });
    btn.addEventListener('pointerdown', (event) => {
      event.preventDefault();
    });
    btn.addEventListener('click', async () => {
      const revealed = btn.getAttribute('data-secret-visible') === '1';
      if (revealed) {
        clearStoredRevealedSecret(input);
        setSecretToggleState(btn, input, false);
        return;
      }
      const fieldName = String(btn.getAttribute('data-secret-toggle') || input.getAttribute('name') || '').trim();
      const shouldFetchStored = !!fieldName
        && fieldName !== 'webui_password'
        && !String(input.value || '').trim()
        && String(input.getAttribute('placeholder') || '').trim() === '...';
      let canReveal = true;
      if (shouldFetchStored) {
        btn.disabled = true;
        try {
          const resp = await fetch(secretRevealUrl(fieldName), { cache: 'no-store' });
          if (!resp.ok) throw new Error(`secret fetch failed: ${resp.status}`);
          const payload = await resp.json();
          if (payload && payload.ok && String(payload.field || '') === fieldName) {
            const resolvedValue = String(payload.value || '');
            if (!resolvedValue) {
              canReveal = false;
            } else {
              input.value = resolvedValue;
              input.dataset.secretLoaded = 'stored';
              input.dataset.secretDirty = '0';
            }
          } else {
            canReveal = false;
          }
        } catch (err) {
          canReveal = false;
        } finally {
          btn.disabled = false;
        }
      }
      if (!canReveal) {
        setSecretToggleState(btn, input, false);
        return;
      }
      setSecretToggleState(btn, input, true);
    });
  });
}

function initSectionState() {
  try {
    const savedRaw = localStorage.getItem(UI_SECTIONS_KEY) || localStorage.getItem(UI_SECTIONS_KEY_LEGACY);
    const saved = savedRaw ? JSON.parse(savedRaw) : null;
    const sections = document.querySelectorAll('details[data-section-key]');
    sections.forEach((el) => {
      const sectionKey = el.getAttribute('data-section-key');
      if (saved && sectionKey && Object.prototype.hasOwnProperty.call(saved, sectionKey)) {
        el.open = !!saved[sectionKey];
      } else if (saved && sectionKey === 'telemetry' && Object.prototype.hasOwnProperty.call(saved, 'host_metrics')) {
        el.open = !!saved.host_metrics;
      }
      el.addEventListener('toggle', () => {
        try {
          const currentRaw = localStorage.getItem(UI_SECTIONS_KEY) || localStorage.getItem(UI_SECTIONS_KEY_LEGACY);
          const current = currentRaw ? JSON.parse(currentRaw) : {};
          const k = el.getAttribute('data-section-key');
          if (!k) return;
          current[k] = !!el.open;
          localStorage.setItem(UI_SECTIONS_KEY, JSON.stringify(current));
        } catch (_) {}
      });
    });
  } catch (_) {}
}

function initSetupShell() {
  const navButtons = Array.from(document.querySelectorAll('[data-setup-nav]'));
  const panes = Array.from(document.querySelectorAll('[data-setup-pane]'));
  if (!navButtons.length || !panes.length) return;
  const paneKeys = new Set(panes.map((el) => String(el.getAttribute('data-setup-pane') || '')));
  function applyPane(key) {
    const target = paneKeys.has(key) ? key : String(navButtons[0].getAttribute('data-setup-nav') || '');
    hideAllSecretInputs();
    navButtons.forEach((btn) => btn.classList.toggle('active', String(btn.getAttribute('data-setup-nav') || '') === target));
    panes.forEach((pane) => pane.classList.toggle('active', String(pane.getAttribute('data-setup-pane') || '') === target));
    try { localStorage.setItem(SETUP_PANE_KEY, target); } catch (_) {}
  }
  navButtons.forEach((btn) => {
    btn.addEventListener('click', () => {
      applyPane(String(btn.getAttribute('data-setup-nav') || ''));
    });
  });
  let saved = '';
  try {
    saved = localStorage.getItem(SETUP_PANE_KEY) || localStorage.getItem(SETUP_PANE_KEY_LEGACY) || '';
  } catch (_) {
    saved = '';
  }
  applyPane(String(saved || navButtons[0].getAttribute('data-setup-nav') || ''));
}

function initSetupSubnavs() {
  const buttons = Array.from(document.querySelectorAll('[data-subnav-group][data-subnav-target]'));
  if (!buttons.length) return;
  const groups = Array.from(new Set(buttons.map((btn) => String(btn.getAttribute('data-subnav-group') || '')).filter(Boolean)));
  groups.forEach((group) => {
    const groupButtons = buttons.filter((btn) => String(btn.getAttribute('data-subnav-group') || '') === group);
    const panes = Array.from(document.querySelectorAll(`[data-subpane-group="${group}"]`));
    if (!groupButtons.length || !panes.length) return;
    const paneKeys = new Set(panes.map((pane) => String(pane.getAttribute('data-subpane-key') || '')));
    function applySubpane(key) {
      const fallback = String(groupButtons[0].getAttribute('data-subnav-target') || '');
      const target = paneKeys.has(key) ? key : fallback;
      hideAllSecretInputs();
      groupButtons.forEach((btn) => btn.classList.toggle('active', String(btn.getAttribute('data-subnav-target') || '') === target));
      panes.forEach((pane) => pane.classList.toggle('active', String(pane.getAttribute('data-subpane-key') || '') === target));
      try { localStorage.setItem(`${SETUP_SUBPANE_KEY_PREFIX}${group}`, target); } catch (_) {}
    }
    groupButtons.forEach((btn) => {
      btn.addEventListener('click', () => {
        applySubpane(String(btn.getAttribute('data-subnav-target') || ''));
      });
    });
    let saved = '';
    try {
      saved = localStorage.getItem(`${SETUP_SUBPANE_KEY_PREFIX}${group}`)
        || localStorage.getItem(`${SETUP_SUBPANE_KEY_PREFIX_LEGACY}${group}`)
        || '';
    } catch (_) {
      saved = '';
    }
    applySubpane(String(saved || groupButtons[0].getAttribute('data-subnav-target') || ''));
  });
}

const testSerialBtn = document.getElementById('testSerialBtn');
if (testSerialBtn) { testSerialBtn.addEventListener('click', testSerialPort); }
const refreshPortsBtn = document.getElementById('refreshPortsBtn');
if (refreshPortsBtn) { refreshPortsBtn.addEventListener('click', refreshSerialPorts); }
const useSelectedPortBtn = document.getElementById('useSelectedPortBtn');
if (useSelectedPortBtn) { useSelectedPortBtn.addEventListener('click', useSelectedPort); }
const serialPortInput = document.getElementById('serialPortInput');
if (serialPortInput) { serialPortInput.addEventListener('input', function() { updateSerialPortValidationChip(); syncSerialPortSelection(serialPortInput.value); }); }
refreshSerialPorts();
const refreshIfaceBtn = document.getElementById('refreshIfaceBtn');
if (refreshIfaceBtn) { refreshIfaceBtn.addEventListener('click', refreshInterfaceChoices); }
const useIfaceBtn = document.getElementById('useIfaceBtn');
if (useIfaceBtn) { useIfaceBtn.addEventListener('click', function() { copySelected('ifaceSelect', 'ifaceInput', 'ifaceResult', 'interface'); }); }
const ifaceInput = document.getElementById('ifaceInput');
if (ifaceInput) { ifaceInput.addEventListener('input', function() { syncInterfaceSelection(ifaceInput.value); }); }
const refreshDiskBtn = document.getElementById('refreshDiskBtn');
if (refreshDiskBtn) { refreshDiskBtn.addEventListener('click', refreshDiskChoices); }
const useDiskBtn = document.getElementById('useDiskBtn');
if (useDiskBtn) { useDiskBtn.addEventListener('click', function() { copyDiskSelection('disk'); }); }
const useDiskTempBtn = document.getElementById('useDiskTempBtn');
if (useDiskTempBtn) { useDiskTempBtn.addEventListener('click', function() { copyDiskSelection('temp'); }); }
const useDiskBothBtn = document.getElementById('useDiskBothBtn');
if (useDiskBothBtn) { useDiskBothBtn.addEventListener('click', function() { copyDiskSelection('both'); }); }
const refreshCpuTempSensorBtn = document.getElementById('refreshCpuTempSensorBtn');
if (refreshCpuTempSensorBtn) { refreshCpuTempSensorBtn.addEventListener('click', refreshCpuSensorChoices); }
const useCpuTempSensorBtn = document.getElementById('useCpuTempSensorBtn');
if (useCpuTempSensorBtn) { useCpuTempSensorBtn.addEventListener('click', function() { copySelected('cpuTempSensorSelect', 'cpuTempSensorInput', 'cpuTempSensorResult', 'CPU sensor'); }); }
const refreshDockerSocketBtn = document.getElementById('refreshDockerSocketBtn');
if (refreshDockerSocketBtn) { refreshDockerSocketBtn.addEventListener('click', refreshDockerSocketChoices); }
const useDockerSocketBtn = document.getElementById('useDockerSocketBtn');
if (useDockerSocketBtn) { useDockerSocketBtn.addEventListener('click', function() { copySelected('dockerSocketSelect', 'dockerSocketInput', 'dockerSocketResult', 'Docker socket'); }); }
const refreshVirshBinaryBtn = document.getElementById('refreshVirshBinaryBtn');
if (refreshVirshBinaryBtn) { refreshVirshBinaryBtn.addEventListener('click', refreshVirshBinaryChoices); }
const useVirshBinaryBtn = document.getElementById('useVirshBinaryBtn');
if (useVirshBinaryBtn) { useVirshBinaryBtn.addEventListener('click', function() { copySelected('virshBinarySelect', 'virshBinaryInput', 'virshBinaryResult', 'virsh binary'); }); }
const refreshVirshUriBtn = document.getElementById('refreshVirshUriBtn');
if (refreshVirshUriBtn) { refreshVirshUriBtn.addEventListener('click', refreshVirshUriChoices); }
const useVirshUriBtn = document.getElementById('useVirshUriBtn');
if (useVirshUriBtn) { useVirshUriBtn.addEventListener('click', function() { copySelected('virshUriSelect', 'virshUriInput', 'virshUriResult', 'virsh URI'); }); }
const cpuTempSensorInput = document.getElementById('cpuTempSensorInput');
if (cpuTempSensorInput) { cpuTempSensorInput.addEventListener('input', function() { updateSensorValidationChips(); syncCpuSensorSelection(cpuTempSensorInput.value); }); }
const dockerSocketInput = document.getElementById('dockerSocketInput');
if (dockerSocketInput) { dockerSocketInput.addEventListener('input', function() { syncDockerSocketSelection(dockerSocketInput.value); }); }
const virshBinaryInput = document.getElementById('virshBinaryInput');
if (virshBinaryInput) { virshBinaryInput.addEventListener('input', function() { syncVirshBinarySelection(virshBinaryInput.value); }); }
const virshUriInput = document.getElementById('virshUriInput');
if (virshUriInput) { virshUriInput.addEventListener('input', function() { syncVirshUriSelection(virshUriInput.value); }); }
const diskDeviceInput = document.getElementById('diskDeviceInput');
if (diskDeviceInput) { diskDeviceInput.addEventListener('input', syncDiskSelection); }
const diskTempDeviceInput = document.getElementById('diskTempDeviceInput');
if (diskTempDeviceInput) { diskTempDeviceInput.addEventListener('input', syncDiskSelection); }
refreshInterfaceChoices();
refreshDiskChoices();
refreshCpuSensorChoices();
refreshDockerSocketChoices();
refreshVirshBinaryChoices();
refreshVirshUriChoices();
updateSensorValidationChips();
const clearLogsBtn = document.getElementById('clearLogsBtn');
if (clearLogsBtn) { clearLogsBtn.addEventListener('click', clearLogs); }
const downloadLogsBtn = document.getElementById('downloadLogsBtn');
if (downloadLogsBtn) { downloadLogsBtn.addEventListener('click', downloadLogs); }
const logsFilterAllBtn = document.getElementById('logsFilterAllBtn');
if (logsFilterAllBtn) { logsFilterAllBtn.addEventListener('click', function() { setMainLogFilter('all'); }); }
const logsFilterIssuesBtn = document.getElementById('logsFilterIssuesBtn');
if (logsFilterIssuesBtn) { logsFilterIssuesBtn.addEventListener('click', function() { setMainLogFilter('issues'); }); }
const toggleHideMetricLogsBtn = document.getElementById('toggleHideMetricLogsBtn');
if (toggleHideMetricLogsBtn) { toggleHideMetricLogsBtn.addEventListener('click', toggleHideMetricLogs); }
const toggleLogsFollowBtn = document.getElementById('toggleLogsFollowBtn');
if (toggleLogsFollowBtn) { toggleLogsFollowBtn.addEventListener('click', toggleFollowMainLogs); }
const clearCommLogsBtn = document.getElementById('clearCommLogsBtn');
if (clearCommLogsBtn) { clearCommLogsBtn.addEventListener('click', clearCommLogs); }
const downloadCommLogsBtn = document.getElementById('downloadCommLogsBtn');
if (downloadCommLogsBtn) { downloadCommLogsBtn.addEventListener('click', downloadCommLogs); }
const toggleCommFollowBtn = document.getElementById('toggleCommFollowBtn');
if (toggleCommFollowBtn) { toggleCommFollowBtn.addEventListener('click', toggleFollowCommLogs); }
const detectHostPowerBtn = document.getElementById('detectHostPowerBtn');
if (detectHostPowerBtn) { detectHostPowerBtn.addEventListener('click', detectHostPowerDefaults); }
const checkHostPowerBtn = document.getElementById('checkHostPowerBtn');
if (checkHostPowerBtn) { checkHostPowerBtn.addEventListener('click', checkHostPowerPermissions); }
initSecretToggles();
initSectionState();
initSetupShell();
initSetupSubnavs();
initMainLogsBuffer();
initCommLogsBuffer();
initHideMetricLogs();
initThemeMode();
updateSerialPortValidationChip();
window.addEventListener('resize', requestLayoutSync);
const viewSetupBtn = document.getElementById('viewSetupBtn');
if (viewSetupBtn) { viewSetupBtn.addEventListener('click', function() { setMonitorMode('setup'); }); }
const viewFirmwareBtn = document.getElementById('viewFirmwareBtn');
if (viewFirmwareBtn) { viewFirmwareBtn.addEventListener('click', function() { setMonitorMode('firmware'); }); }
const viewMonitorBtn = document.getElementById('viewMonitorBtn');
if (viewMonitorBtn) { viewMonitorBtn.addEventListener('click', function() { setMonitorMode('monitor'); }); }
const viewPagesBtn = document.getElementById('viewPagesBtn');
if (viewPagesBtn) { viewPagesBtn.addEventListener('click', function() { setMonitorMode('pages'); }); }
const viewLogsBtn = document.getElementById('viewLogsBtn');
if (viewLogsBtn) { viewLogsBtn.addEventListener('click', function() { setMonitorMode('logs'); }); }
initViewMode();
requestLayoutSync();
setInterval(pollStatus, 2000);
setInterval(pollLogs, 900);
setInterval(pollCommLogs, 900);
updateMonitorDashboard({ last_metrics: {}, metric_history: {} });
pollStatus();
pollLogs();
pollCommLogs();

// ---- The Firmware tab (firmware_routes.py): the display's facts and settings, its Wake Host network, firmware
// updates over USB, crash records and recovery. What it offers follows the display's DEV (its CAPS). ----
function initFirmwareTab() {
  const root = document.getElementById('firmwareView');
  const base = routeUrl('firmware', '');
  if (!root || !base) return;
  const displayBase = base.replace(/firmware$/, 'display');
  const $ = (id) => document.getElementById(id);
  let last = null;
  let selected = '';
  let settingsTouched = false;
  // The brightness slider is not refreshed from the display while it is dragged, nor until the display's CFG carries
  // the value sent (or 3 s pass), so it does not jump back.
  let brightHeld = false;
  let brightSent = null;
  let brightSentAt = 0;
  let busy = false;

  function durationText(seconds) {
    const n = Number(seconds);
    const [v, unit] = n % 3600 === 0 ? [n / 3600, 'hour'] : n % 60 === 0 ? [n / 60, 'minute'] : [n, 'second'];
    return v + ' ' + unit + (v === 1 ? '' : 's');
  }
  function setSettingValue(input, value) {
    if (input.tagName !== 'SELECT') { input.value = value != null ? value : ''; return; }
    if (value == null) return;
    // A timeout set another way (the display's screen, an older page) that is not in the list is added to it.
    input.querySelectorAll('option[data-extra]').forEach((o) => { if (o.value !== String(value)) o.remove(); });
    if (!Array.from(input.options).some((o) => o.value === String(value))) {
      const opt = document.createElement('option');
      opt.value = String(value);
      opt.textContent = durationText(value);
      opt.setAttribute('data-extra', '1');
      const after = Array.from(input.options).find((o) => Number(o.value) > Number(value));
      input.insertBefore(opt, after || null);
    }
    input.value = String(value);
  }
  function showBright() {
    const v = Number($('fwSetBRIGHT').value);
    $('fwSetBRIGHTValue').textContent = Number.isFinite(v) && $('fwSetBRIGHT').dataset.known ? Math.round(v / 255 * 100) + ' %' : '-';
  }
  // Sleep must come after the screensaver (the display reads an earlier sleep as screensaver + 1 s).
  function limitSleep(pick) {
    const ss = Number($('fwSetSSAVER').value);
    const sleep = $('fwSetSLEEP');
    Array.from(sleep.options).forEach((o) => { o.disabled = Number(o.value) <= ss; });
    if (pick && Number(sleep.value) <= ss) {
      const next = Array.from(sleep.options).find((o) => !o.disabled);
      if (next) sleep.value = next.value;
    }
  }

  function note(id, text, bad) {
    const el = $(id);
    if (!el) return;
    el.textContent = text || '';
    el.style.color = bad ? 'var(--danger)' : '';
  }
  async function call(method, url, body, isForm) {
    const opts = { method: method, headers: {} };
    if (isForm) opts.body = body;
    else if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
    const resp = await fetch(url, opts);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || data.ok === false) throw new Error(data.message || ('HTTP ' + resp.status));
    return data;
  }
  function fact(label, value) {
    return '<div><dt>' + escapeHtml(label) + '</dt><dd>' + escapeHtml(value || '-') + '</dd></div>';
  }
  function kb(n) { return Math.round((Number(n) || 0) / 1024) + ' KB'; }

  function render(s) {
    last = s;
    const d = s.display || {};
    const dev = d.dev || {};
    const caps = d.caps || [];
    const idf = d.kind === 'esp-idf';
    const can = (cap) => idf && caps.includes(cap) && (s.recovery || {}).phase !== 'running';
    const update = (s.jobs || {}).update || null;
    const updating = !!update && (update.phase === 'sending' || update.phase === 'confirming');

    $('fwDisplayKind').textContent = !s.agent_running ? 'Host Bridge\'s agent is not running (start it in Setup).'
      : idf ? 'ESP-IDF firmware'
      : d.kind === 'esphome' ? 'This display sends no DEV: it runs the ESPHome firmware (telemetry only, no firmware actions here), or it is starting up.'
      : 'No display connected.';
    $('fwFacts').innerHTML = idf ? [
      fact('Firmware', dev.FW), fact('Build', dev.BUILD), fact('Slot', dev.SLOT), fact('Image', dev.IMG),
      fact('Layout', dev.LAYOUT), fact('Last reset', dev.RESET),
    ].join('') : '';
    const w = d.wifi || {};
    const wifiText = !w.state ? '-' : (String(w.state).toUpperCase() === 'CONNECTED'
      ? 'Connected to ' + (w.ssid || '?') + (w.ip ? ', ' + w.ip : '') + (w.rssi_dbm != null ? ', ' + w.rssi_dbm + ' dBm' : '')
      : String(w.state).toLowerCase().replace(/^./, (c) => c.toUpperCase()) + (w.ssid ? ' (' + w.ssid + ')' : ''));
    $('fwWifiStatus').textContent = wifiText;
    $('fwWakeBtn').disabled = !can('settings') || updating;

    const st = d.settings || {};
    const bright = $('fwSetBRIGHT');
    const brightWaiting = brightSent != null && Date.now() - brightSentAt < 3000 && String(st.BRIGHT) !== String(brightSent);
    if (!brightHeld && !brightWaiting && st.BRIGHT != null) { bright.value = st.BRIGHT; bright.dataset.known = '1'; }
    bright.disabled = !can('settings') || updating;
    showBright();
    document.querySelectorAll('#fwSettingsCard [data-setting]').forEach((input) => {
      const key = input.getAttribute('data-setting');
      if (key === 'BRIGHT') return;
      if (!settingsTouched && document.activeElement !== input) setSettingValue(input, st[key]);
      input.disabled = !can('settings');
    });
    limitSleep(false);
    $('fwSettingsSaveBtn').disabled = !can('settings') || updating;

    $('fwWifiSaved').textContent = !idf ? '-' : (st.WIFI ? st.WIFI + (st.WIFIPW === '1' ? ' (password saved)' : ' (open network)') : 'None');
    $('fwWifiSaveBtn').disabled = !can('wifi') || updating;
    $('fwWifiForgetBtn').disabled = !can('wifi') || updating || !st.WIFI;

    const releases = s.releases || [];
    if (selected && !releases.some((r) => r.id === selected)) selected = '';
    if (!selected && releases.length) selected = releases[0].id;
    $('fwReleases').innerHTML = releases.length ? releases.map((r) => {
      const current = idf && r.build === dev.BUILD;
      return '<label class="fw-release"><input type="radio" name="fwRelease" value="' + escapeHtml(r.id) + '"' +
        (r.id === selected ? ' checked' : '') + '> <strong>' + escapeHtml(r.version) + '</strong> <code>' +
        escapeHtml(r.build) + '</code> ' + kb(r.size) + ', built ' + escapeHtml(r.date) +
        (r.recoverable ? ', whole archive' : '') + (current ? ' <em>(on the display)</em>' : '') +
        ' <button type="button" class="secondary fw-release-del" data-release="' + escapeHtml(r.id) + '">Remove</button></label>';
    }).join('') : '<div class="hint">No releases added yet.</div>';
    const chosen = releases.find((r) => r.id === selected);
    $('fwInstallBtn').disabled = !can('update') || updating || !chosen || (chosen && chosen.build === dev.BUILD) || dev.IMG === 'pending';

    const wrap = $('fwProgressWrap');
    if (update) {
      const pct = update.size ? Math.min(100, Math.round(100 * (update.sent || 0) / update.size)) : 0;
      wrap.hidden = update.phase !== 'sending';
      $('fwProgressBar').style.width = pct + '%';
      note('fwUpdateNote', (update.phase === 'confirming' ? 'Waiting for the display to confirm the new firmware: ' : '') +
        (update.text || ''), update.phase === 'failed');
    } else {
      wrap.hidden = true;
      if (!busy) note('fwUpdateNote', !idf ? '' : !caps.includes('update') ? 'This display\'s firmware cannot be updated over USB.'
        : dev.IMG === 'pending' ? 'The display\'s firmware has not confirmed itself yet.' : '');
    }

    $('fwCoreState').textContent = !idf ? '-' : !caps.includes('coredump') ? 'This display\'s firmware keeps no crash records.'
      : dev.CORE === '1' ? 'The display kept a crash record: read it to save it here.' : 'The display has no crash record.';
    const core = (s.jobs || {}).core || null;
    $('fwCoreBtn').disabled = !can('coredump') || updating || dev.CORE !== '1' || (core && core.phase === 'reading');
    if (core) note('fwCoreNote', core.text, core.phase === 'failed');
    $('fwCoreList').innerHTML = (s.crash_records || []).map((c) =>
      '<li><a href="' + escapeHtml(base + '/core/' + encodeURIComponent(c.file)) + '">' + escapeHtml(c.file) + '</a> ' +
      kb(c.size) + ', from ' + escapeHtml(c.fw || '?') + ' build ' + escapeHtml(c.build || '?') +
      (c.running_build && c.running_build !== c.build ? ' (the display went back to ' + escapeHtml(c.running_fw || '?') + ')' : '') + ', saved ' +
      escapeHtml(new Date((c.saved_at || 0) * 1000).toLocaleString()) + '</li>').join('');

    const whole = releases.filter((r) => r.recoverable);
    const rec = s.recovery || {};
    for (const [card, kind] of [['fwRecover', 'recover'], ['fwFirst', 'first']]) {
      const sel = $(card + 'Release');
      const keep = sel.value;
      sel.innerHTML = whole.length ? whole.map((r) => '<option value="' + escapeHtml(r.id) + '">' + escapeHtml(r.version + ' ' + r.build) + '</option>').join('')
        : '<option value="">No whole archive added</option>';
      if (keep && whole.some((r) => r.id === keep)) sel.value = keep;
      $(card + 'Btn').disabled = !whole.length || !s.esptool || rec.phase === 'running' || updating;
      const mine = rec.phase && (rec.kind || 'recover') === kind;
      if (mine) note(card + 'Note', rec.text, rec.phase === 'failed');
      else if (!s.esptool) note(card + 'Note', 'esptool is not installed where Host Bridge runs (pip install esptool).', false);
      const log = $(card + 'Log');
      log.hidden = !(mine && rec.log && rec.log.length);
      log.textContent = mine ? (rec.log || []).join('\n') : '';
    }
  }

  async function refresh() {
    if (!document.body.classList.contains('view-firmware') && last) return;
    try { render(await call('GET', base)); } catch (err) { note('fwDisplayNote', 'Could not read the display\'s state: ' + err.message, true); }
  }
  async function act(noteId, fn, okText) {
    busy = true;
    note(noteId, 'Working...');
    try { await fn(); if (okText) note(noteId, okText); } catch (err) { note(noteId, err.message, true); }
    busy = false;
    refresh();
  }

  $('fwReleases').addEventListener('change', (e) => { if (e.target.name === 'fwRelease') { selected = e.target.value; if (last) render(last); } });
  $('fwReleases').addEventListener('click', (e) => {
    const id = e.target.getAttribute && e.target.getAttribute('data-release');
    if (!id) return;
    e.preventDefault();
    if (!window.confirm('Remove release ' + id + ' from Host Bridge? (The display is not changed.)')) return;
    act('fwUpdateNote', () => call('DELETE', base + '/releases/' + encodeURIComponent(id)), 'Removed');
  });
  $('fwReleaseAddBtn').addEventListener('click', () => {
    const input = $('fwReleaseFile');
    if (!input.files || !input.files.length) { note('fwUpdateNote', 'Choose a .bin or .zip file first', true); return; }
    const form = new FormData();
    form.append('file', input.files[0]);
    act('fwUpdateNote', async () => {
      const data = await call('POST', base + '/releases', form, true);
      selected = data.release.id;
      input.value = '';
      note('fwUpdateNote', 'Added ' + data.release.version + ' (' + data.release.build + ')');
    });
  });
  $('fwInstallBtn').addEventListener('click', () => {
    const r = ((last || {}).releases || []).find((x) => x.id === selected);
    const dev = ((last || {}).display || {}).dev || {};
    if (!r || !window.confirm('Install ' + r.version + ' (' + r.build + ') on the display, replacing ' + (dev.FW || '?') +
      '? It takes about half a minute to send, then the display restarts. Keep the cable in until it says installed.')) return;
    act('fwUpdateNote', () => call('POST', base + '/install', { release: r.id }));
  });
  $('fwCoreBtn').addEventListener('click', () => act('fwCoreNote', () => call('POST', base + '/core', {})));
  $('fwRecoverBtn').addEventListener('click', () => {
    const id = $('fwRecoverRelease').value;
    const erase = $('fwRecoverErase').checked;
    if (!id || !window.confirm('Recover the display with ' + id + '? Host Bridge stops its agent, writes the firmware with esptool, and starts it again.' +
      (erase ? ' The display\'s settings, Wi-Fi and pages will be erased.' : ''))) return;
    act('fwRecoverNote', () => call('POST', base + '/recover', { release: id, erase_settings: erase }));
  });
  $('fwFirstBtn').addEventListener('click', () => {
    const id = $('fwFirstRelease').value;
    if (!id || !window.confirm('Install ' + id + ' on a display held in download mode? Host Bridge stops its agent, clears ESPHome\'s settings and writes the release. There is no way back to ESPHome.')) return;
    act('fwFirstNote', () => call('POST', base + '/first-install', { release: id }));
  });
  $('fwWakeBtn').addEventListener('click', () => act('fwDisplayNote', () => call('POST', displayBase + '/wake', {}), 'Wake sent'));
  const brightSlider = $('fwSetBRIGHT');
  brightSlider.addEventListener('input', () => { brightHeld = true; brightSlider.dataset.known = '1'; showBright(); });
  brightSlider.addEventListener('change', () => {
    const value = brightSlider.value;
    act('fwSettingsNote', async () => {
      try { await call('POST', displayBase + '/settings', { BRIGHT: value }); } finally {
        brightHeld = false;
        brightSent = value;
        brightSentAt = Date.now();
      }
    }, 'Brightness sent');
  });
  const timeoutInputs = () => Array.from(document.querySelectorAll('#fwSettingsCard [data-setting]')).filter((i) => i.getAttribute('data-setting') !== 'BRIGHT');
  timeoutInputs().forEach((input) => {
    input.addEventListener('input', () => { settingsTouched = true; });
    input.addEventListener('change', () => { settingsTouched = true; if (input.id === 'fwSetSSAVER') limitSleep(true); });
  });
  $('fwSettingsSaveBtn').addEventListener('click', () => {
    const body = {};
    timeoutInputs().forEach((input) => { body[input.getAttribute('data-setting')] = input.value; });
    act('fwSettingsNote', async () => { await call('POST', displayBase + '/settings', body); settingsTouched = false; }, 'Sent; the display answers with what it saved');
  });
  $('fwWifiSaveBtn').addEventListener('click', () => {
    const ssid = $('fwWifiSsid').value;
    const password = $('fwWifiPass').value;
    act('fwWifiNote', async () => {
      await call('POST', displayBase + '/wifi', { ssid: ssid, password: password });
      $('fwWifiPass').value = '';
    }, 'Sent; the display saves it and joins the network');
  });
  $('fwWifiForgetBtn').addEventListener('click', () => {
    if (!window.confirm('Forget the Wake Host network on the display?')) return;
    act('fwWifiNote', () => call('POST', displayBase + '/wifi', { forget: true }), 'Sent');
  });
  const btn = document.getElementById('viewFirmwareBtn');
  if (btn) btn.addEventListener('click', () => setTimeout(refresh, 0));
  setInterval(refresh, 1000);
  refresh();
}
initFirmwareTab();
