/* AniLoader – Professional Dynamic UI */

const API = '';  // Relativer Pfad (same origin)

// ──────────────────────── Intervalle (anpassbar) ────────────────────────
const INTERVAL_STATUS_IDLE    = 10000;  // ms – Status-Polling im Leerlauf
const INTERVAL_STATUS_RUNNING =  2000;  // ms – Status-Polling beim Download
const INTERVAL_LOG_MINI       =  3000;  // ms – Mini-Log im Download-Tab
const INTERVAL_LOG_FULL       =  2000;  // ms – Inkrementelles Log-Polling im Logs-Tab
const INTERVAL_DISK           = 60000;  // ms – Speicherplatz-Anzeige
const INTERVAL_AUTOMATION     = 30000;  // ms – Automation-Status
const INTERVAL_ANIWORLD       = 600000; // ms – gespeicherte aniworld-Version neu laden (GitHub prüft der Server)
const INTERVAL_ANIWORLD_UPDATE =  2000; // ms – Polling während eines aniworld-Updates

// Log-Performance-Konstanten (Byte-Offset-basiert, kein Ganzdatei-Read)
const LOG_TAIL_BYTES     = 131072; // ~128 KB neueste Log-Bytes beim Öffnen (Tail-first)
const LOG_MAX_DOM_LINES  = 12000;  // Max. Zeilen gleichzeitig im DOM (hoch, damit Backfill Platz hat)
const LOG_BACKFILL_LINES = 4000;   // Bis so viele Zeilen ältere automatisch nachladen ("nach und nach")

// ──────────────────────── Hilfsfunktionen ────────────────────────

async function api(path, opts = {}) {
  const url = `${API}${path}`;
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...opts.headers },
    ...opts,
  });
  return res.json();
}

function $(sel) { return document.querySelector(sel); }
function $$(sel) { return document.querySelectorAll(sel); }

// ──────────────────────── Tab-Steuerung ────────────────────────

function initTabs() {
  $$('.tab-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      $$('.tab-btn').forEach(b => b.classList.remove('active'));
      // Smooth tab transition
      const activeTab = $('.tab-content.active');
      if (activeTab) {
        activeTab.style.opacity = '0';
        activeTab.style.transform = 'translateY(4px)';
        setTimeout(() => {
          activeTab.classList.remove('active');
          activeTab.style.opacity = '';
          activeTab.style.transform = '';
          btn.classList.add('active');
          const newTab = $(`#${btn.dataset.tab}`);
          newTab.classList.add('active');
          // Tab-spezifisches Laden
          if (btn.dataset.tab === 'tab-db') loadDatabase();
          if (btn.dataset.tab === 'tab-settings') loadSettings();
          if (btn.dataset.tab === 'tab-automation') {
            loadSettings();
            loadAutomationStatus();
          }
          if (btn.dataset.tab === 'tab-logs') {
            resetLogState();
            refreshFullLog();
            loadArchivedLogs();
            loadLogSettings();
          }
        }, 120);
      } else {
        btn.classList.add('active');
        $(`#${btn.dataset.tab}`).classList.add('active');
      }
    });
  });
}

// ──────────────────────── Download Tab ────────────────────────

let statusInterval = null;
let _statusPollActive = false;  // adaptive polling state
let miniLogInterval = null;
let diskInfoInterval = null;
let automationStatusInterval = null;
let automationHistoryInterval = null;
let aniworldVersionInterval = null;

function stopBackgroundPolling() {
  clearInterval(statusInterval);
  statusInterval = null;
  clearInterval(miniLogInterval);
  miniLogInterval = null;
  clearInterval(logAutoRefreshInterval);
  logAutoRefreshInterval = null;
  clearInterval(diskInfoInterval);
  diskInfoInterval = null;
  clearInterval(automationStatusInterval);
  automationStatusInterval = null;
  clearInterval(automationHistoryInterval);
  automationHistoryInterval = null;
  clearInterval(aniworldVersionInterval);
  aniworldVersionInterval = null;
}

function startBackgroundPolling() {
  if (!statusInterval) {
    refreshStatus();
    statusInterval = setInterval(refreshStatus, INTERVAL_STATUS_IDLE);
  }

  if (!miniLogInterval) {
    refreshLog();
    miniLogInterval = setInterval(refreshLog, INTERVAL_LOG_MINI);
  }

  if (!logAutoRefreshInterval) {
    // Nur aktualisieren wenn der Logs-Tab aktiv ist.
    logAutoRefreshInterval = setInterval(() => {
      if ($('#tab-logs')?.classList.contains('active')) refreshFullLog();
    }, INTERVAL_LOG_FULL);
  }
  if (!diskInfoInterval) {
    refreshDiskInfo();
    diskInfoInterval = setInterval(refreshDiskInfo, INTERVAL_DISK);
  }

  if (!automationStatusInterval) {
    loadAutomationStatus();
    automationStatusInterval = setInterval(loadAutomationStatus, INTERVAL_AUTOMATION);
  }

  if (!aniworldVersionInterval) {
    loadAniworldVersion();
    aniworldVersionInterval = setInterval(loadAniworldVersion, INTERVAL_ANIWORLD);
  }

  if (!automationHistoryInterval) {
    automationHistoryInterval = setInterval(() => {
      const wrap = $('#automation-history-body-wrap');
      if ($('#tab-automation')?.classList.contains('active') && wrap?.style.display !== 'none') loadAutomationHistory();
    }, INTERVAL_AUTOMATION);
  }
}

async function refreshStatus() {
  try {
    const s = await api('/status');
    const badge = $('#status-badge');
    const newClass = 'status-badge badge-' + s.status;
    if (badge.className !== newClass) {
      badge.textContent = s.status;
      badge.className = newClass;
      badge.style.animation = 'none';
      badge.offsetHeight;
      badge.style.animation = 'fadeIn 0.3s ease-out';
    }

    updateText('#dl-mode', s.mode || '–');
    updateText('#dl-title', s.current_title || '–');
    const dlUrlEl = $('#dl-url');
    const dlTitleItem = $('#dl-title-item');
    if (dlUrlEl) dlUrlEl.textContent = s.current_url || '';
    if (dlTitleItem) {
      if (s.current_url) {
        dlTitleItem.style.cursor = 'pointer';
        dlTitleItem.onclick = () => window.open(s.current_url, '_blank', 'noopener');
      } else {
        dlTitleItem.style.cursor = 'default';
        dlTitleItem.onclick = null;
      }
    }
    updateText('#dl-season', s.current_season != null ? `S${String(s.current_season).padStart(2,'0')}` : '–');
    updateText('#dl-episode', s.current_episode != null ? `E${String(s.current_episode).padStart(3,'0')}` : '–');

    // Episode-Fortschrittsbalken (Gesamtfortschritt über alle Staffeln)
    const totalSeasons = s.total_seasons || 0;
    const totalEps = s.total_episodes_in_season || 0;
    const curEp = s.current_episode || 0;
    const totalOverall = s.total_episodes_overall || 0;
    const completedOverall = s.completed_episodes_overall || 0;
    const epWrap = $('#dl-ep-progress-wrap');
    const epBar  = $('#dl-ep-progress-bar');
    if (totalSeasons > 0 && s.current_season != null) {
      const sCur  = `S${String(s.current_season).padStart(2, '0')}`;
      const eCur  = `E${String(curEp).padStart(3, '0')}`;
      const sMax  = `S${String(totalSeasons).padStart(2, '0')}`;
      const eMax  = totalEps > 0 ? `E${String(totalEps).padStart(3, '0')}` : '–––';
      updateText('#dl-ep-total', `von ${sMax}${eMax}`);
      if (epWrap) epWrap.style.display = '';
      if (epBar && totalOverall > 0)
        epBar.style.width = (completedOverall / totalOverall * 100).toFixed(1) + '%';
      else if (epBar && totalEps > 0)
        epBar.style.width = (curEp / totalEps * 100).toFixed(1) + '%';
    } else {
      updateText('#dl-ep-total', '');
      if (epWrap) epWrap.style.display = 'none';
      if (epBar) epBar.style.width = '0%';
    }

    updateText('#dl-started', s.started_at ? formatTimestamp(s.started_at) : '–');
    updateText('#dl-series-started', s.series_started_at ? formatTimestamp(s.series_started_at) : '–');
    updateText('#dl-episode-started', s.episode_started_at ? formatTimestamp(s.episode_started_at) : '–');

    const p = s.progress || {};
    updateText('#prog-series', `${p.current_series_index || 0}/${p.total_series || 0}`);
    updateText('#prog-downloaded', p.downloaded_episodes || 0);
    updateText('#prog-skipped', p.skipped_episodes || 0);
    updateText('#prog-failed', p.failed_episodes || 0);

    // Buttons
    const isRunning = s.status === 'running' || s.status === 'stopping';
    $$('.btn-start').forEach(b => b.disabled = isRunning);
    $('#btn-stop').disabled = !isRunning || s.status === 'stopping';

    // Download-Fortschrittsbalken
    const pb = $('#download-progress-bar');
    if (pb) {
      const total = p.total_series || 0;
      if (isRunning && total > 0) {
        pb.style.width = ((p.current_series_index || 0) / total * 100).toFixed(1) + '%';
        pb.style.opacity = '1';
      } else if (s.status === 'finished') {
        pb.style.width = '100%';
        pb.style.opacity = '1';
      } else {
        pb.style.width = '0%';
        pb.style.opacity = '0';
      }
    }

    // Adaptives Poll-Intervall: schnell beim Laden, langsam im Leerlauf
    const nowActive = isRunning;
    if (nowActive !== _statusPollActive) {
      _statusPollActive = nowActive;
      clearInterval(statusInterval);
      statusInterval = setInterval(refreshStatus, nowActive ? INTERVAL_STATUS_RUNNING : INTERVAL_STATUS_IDLE);
    }

  } catch (e) {
    console.error('Status refresh error:', e);
  }
}

function formatTimestamp(ts) {
  if (!ts) return ts;
  const m = ts.match(/^(\d{4})-(\d{2})-(\d{2}) (\d{2}:\d{2}:\d{2})$/);
  if (!m) return ts;
  return `${m[4]} ${m[3]}.${m[2]}.${m[1].slice(2)}`;
}

// Smooth text update – only update DOM if value changed, with subtle flash
function updateText(sel, value) {
  const el = $(sel);
  if (!el) return;
  const str = String(value);
  if (el.textContent !== str) {
    el.textContent = str;
    el.style.animation = 'none';
    el.offsetHeight;
    el.style.animation = 'fadeIn 0.25s ease-out';
  }
}

async function startDownload(mode) {
  await api('/start_download', {
    method: 'POST',
    body: JSON.stringify({ mode }),
  });
  refreshStatus();
}

async function stopDownload() {
  await api('/stop_download', { method: 'POST' });
  refreshStatus();
}

async function refreshLog() {
  try {
    const data = await api('/last_run?tail_bytes=8192');
    const el = $('#log-output-mini');
    if (el) {
      const lines = (data.text || data.log || '').trim().split('\n');
      el.textContent = lines.slice(-15).map(l =>
        l.replace(/\[(\d{4})-(\d{2})-(\d{2}) (\d{2}:\d{2}:\d{2})\]/g,
          (_, y, mo, d, t) => `[${t} ${d}.${mo}.${y.slice(2)}]`)
      ).join('\n');
      el.scrollTop = el.scrollHeight;
    }
  } catch (e) { /* ignore */ }
}

// ──────────────────────── Logs Tab ────────────────────────

let logLevel = 'all';       // 'all' | 'error' | 'warn' | 'ok' | 'dl'
let rawLogText = '';
let logAutoRefreshInterval = null;
let _logAutoScroll = true;  // Auto-Scroll Zustand
let _parsedLines = [];       // Cache aller geparsten Zeilen (im DOM)
let _renderedCount = 0;      // Anzahl bereits gerenderter Zeilen (ohne Filter)
let _activeFilter = false;   // Ob zuletzt ein Filter aktiv war
let _renderLogTimer = null;
let _logBottomByte = null;   // Byte-Offset bis wohin geladen (Live-Tail-Position); null = noch nichts geladen
let _logTopByte    = null;   // ältester geladener Byte-Offset (für Backfill nach oben)
let _logBof        = false;  // Dateianfang erreicht?
let _logBackfilling = false; // läuft gerade ein Backfill?
let _logCurrentFile = null;  // null = aktueller Lauf (last_run); sonst archivierter Dateiname
let _logViewingArchive = false; // Ob aktuell ein archivierter Log angezeigt wird
function debouncedRenderLog() {
  clearTimeout(_renderLogTimer);
  _renderLogTimer = setTimeout(() => renderFormattedLog(true), 250);
}

function toggleAutoScroll() {
  _logAutoScroll = !_logAutoScroll;
  const cb = $('#log-autoscroll');
  if (cb) cb.checked = _logAutoScroll;
  if (_logAutoScroll) {
    const container = $('#log-output-full');
    if (container) container.scrollTop = container.scrollHeight;
  }
}

// Tag → CSS-Klasse Mapping
const TAG_CLASSES = {
  'OK': 'tag-ok', 'DONE': 'tag-done', 'DL': 'tag-dl', 'CMD': 'tag-cmd',
  'SKIP': 'tag-skip', 'WARN': 'tag-warn', 'ERROR': 'tag-error', 'FATAL': 'tag-fatal',
  'FAIL': 'tag-fail', 'SERVER': 'tag-server', 'DB': 'tag-db', 'DB-ERROR': 'tag-error',
  'CONFIG': 'tag-config', 'CONFIG-WARN': 'tag-warn', 'IMPORT': 'tag-import',
  'SCRAPER': 'tag-scraper', 'MODE': 'tag-mode', 'START': 'tag-start',
  'STOP': 'tag-stop', 'SERIE': 'tag-serie', 'NEW': 'tag-new',
  'CHECK': 'tag-check', 'GERMAN': 'tag-german', 'ANIWORLD': 'tag-aniworld',
  'ANIWORLD-ERR': 'tag-error', 'AUTOSTART': 'tag-start', 'SUCHE': 'tag-scraper',
  'LOG-ERROR': 'tag-error', 'LANG': 'tag-skip', 'RETRY': 'tag-warn',
  'DOWNLOAD': 'tag-dl',
};

// Tag → Level-Gruppe (für Filter)
const TAG_TO_LEVEL = {
  'ERROR': 'error', 'FATAL': 'error', 'FAIL': 'error',
  'DB-ERROR': 'error', 'ANIWORLD-ERR': 'error', 'LOG-ERROR': 'error',
  'CONFIG-WARN': 'error',
  'WARN': 'warn', 'RETRY': 'warn',
  'OK': 'ok', 'DONE': 'ok', 'START': 'ok', 'NEW': 'ok',
  'DL': 'dl', 'CMD': 'dl', 'ANIWORLD': 'dl', 'LANG': 'dl', 'DOWNLOAD': 'dl',
};

// Trennlinien: ───, ═══ und das ältere === aus archivierten Logs
const SEPARATOR_RE = /^[=─═_-]{5,}$/;

function parseLogLine(rawLine) {
  // Windows schreibt CRLF; nach split('\n') bleibt sonst ein \r am Zeilenende
  const line = rawLine.replace(/\r+$/, '');

  // Format: [2025-03-02 14:30:00] [TAG] message
  const m = line.match(/^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]\s*\[([^\]]+)\]\s*(.*)$/);
  if (m) {
    return { timestamp: m[1], tag: m[2], message: m[3], raw: line };
  }
  // Timestamp ohne Tag – ggf. eine Trennlinie
  const m3 = line.match(/^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]\s*(.*)$/);
  if (m3) {
    const isSeparator = SEPARATOR_RE.test(m3[2].trim());
    return { timestamp: m3[1], tag: null, message: m3[2], raw: line, isSeparator };
  }
  if (SEPARATOR_RE.test(line.trim())) {
    return { timestamp: null, tag: null, message: line, raw: line, isSeparator: true };
  }
  return { timestamp: null, tag: null, message: line, raw: line };
}

function matchesLevel(tag, level) {
  if (level === 'all') return true;
  if (!tag) return level === 'all';
  const tagLevel = TAG_TO_LEVEL[tag.toUpperCase()] || 'all';
  return tagLevel === level;
}

function renderLineHTML(p) {
  if (p.isSeparator) {
    const sepText = p.raw.replace(/(\d{4})-(\d{2})-(\d{2}) (\d{2}:\d{2}:\d{2})/g,
      (_, y, mo, d, t) => `${t} ${d}.${mo}.${y.slice(2)}`);
    return `<div class="log-line log-separator">${escH(sepText)}</div>`;
  }
  const ts = p.timestamp
    ? `<span class="log-ts">${escH(formatTimestamp(p.timestamp))}</span>`
    : '';
  let tagHtml = '';
  if (p.tag) {
    const cls = TAG_CLASSES[p.tag.toUpperCase()] || TAG_CLASSES[p.tag.split('-')[0]?.toUpperCase()] || 'tag-default';
    tagHtml = `<span class="log-tag ${cls}">${escH(p.tag)}</span>`;
  }
  const msg = highlightMessage(p.message || '', p.tag);
  return `<div class="log-line">${ts}${tagHtml}<span class="log-msg">${msg}</span></div>`;
}

function renderFormattedLog(forceFullRender = false) {
  const container = $('#log-output-full');
  if (!container) return;

  const filterText = ($('#log-filter')?.value || '').toLowerCase();
  const hasFilter = filterText.length > 0 || logLevel !== 'all';
  const lines = rawLogText.trim().split('\n').filter(l => l.trim());

  if (!lines.length) {
    container.innerHTML = '<span style="color:#666">Keine Logs vorhanden.</span>';
    updateLogStats([]);
    _parsedLines = [];
    _renderedCount = 0;
    return;
  }

  // Nur neue Zeilen parsen und an Cache anhängen
  if (lines.length > _parsedLines.length) {
    const newParsed = lines.slice(_parsedLines.length).map(parseLogLine);
    _parsedLines = _parsedLines.concat(newParsed);
  } else if (lines.length < _parsedLines.length) {
    // Log wurde zurückgesetzt (neuer Lauf / andere Datei geladen)
    _parsedLines = lines.map(parseLogLine);
    _renderedCount = 0;
    forceFullRender = true;
  }

  // Filter-Zustand hat sich geändert → voll neu rendern
  if (hasFilter !== _activeFilter) forceFullRender = true;
  _activeFilter = hasFilter;

  if (forceFullRender || hasFilter || _renderedCount === 0) {
    // Vollständiger Re-render (bei Filter oder erstem Laden)
    const display = hasFilter
      ? _parsedLines.filter(p => {
          if (logLevel !== 'all' && !matchesLevel(p.tag, logLevel) && !p.isSeparator) return false;
          if (filterText && !p.raw.toLowerCase().includes(filterText)) return false;
          return true;
        })
      : _parsedLines;

    container.innerHTML = display.map(renderLineHTML).join('')
      || '<span style="color:#666">Keine passenden Eintr\u00e4ge.</span>';

    if (!hasFilter) _renderedCount = _parsedLines.length;
  } else {
    // Inkrementell: nur neue Zeilen anhängen, DOM-Knoten bleiben unberührt
    const newLines = _parsedLines.slice(_renderedCount);
    if (newLines.length > 0) {
      container.insertAdjacentHTML('beforeend', newLines.map(renderLineHTML).join(''));
      _renderedCount = _parsedLines.length;

      // DOM-Cap: älteste Zeilen entfernen wenn Limit überschritten
      if (!hasFilter && _renderedCount > LOG_MAX_DOM_LINES) {
        const excess = _renderedCount - LOG_MAX_DOM_LINES;
        const children = container.children;
        for (let i = 0; i < excess && children.length > 0; i++) {
          container.removeChild(children[0]);
        }
        _parsedLines = _parsedLines.slice(excess);
        _renderedCount = _parsedLines.length;
      }
    }
  }

  if ($('#log-autoscroll')?.checked) {
    container.scrollTop = container.scrollHeight;
  }

  updateLogStats(_parsedLines);
}

function highlightMessage(msg, tag) {
  let s = escH(msg);

  // 1. SxxExxx fett – VOR dem Dateinamen-Replace!
  s = s.replace(/(S\d{2}E\d{3})/g, '<strong>$1</strong>');

  // 2. Dateinamen einfärben
  s = s.replace(/([^\s<>]+\.(mkv|mp4|txt))/gi, '<span style="color:#aaf">$1</span>');

  // 3. URLs erkennen
  s = s.replace(/(https?:\/\/[^\s<]+)/g, '<a href="$1" target="_blank" style="color:var(--primary);text-decoration:underline;">$1</a>');

  return s;
} 

function updateLogStats(parsed) {
  const stats = $('#log-stats');
  if (!stats) return;

  let errors = 0, warns = 0, oks = 0, dls = 0, total = parsed.length;
  for (const p of parsed) {
    if (!p.tag) continue;
    const lv = TAG_TO_LEVEL[p.tag.toUpperCase()];
    if (lv === 'error') errors++;
    else if (lv === 'warn') warns++;
    else if (lv === 'ok') oks++;
    else if (lv === 'dl') dls++;
  }

  stats.innerHTML = `
    <span class="log-stat-item"><span class="log-stat-dot" style="background:var(--text-muted)"></span> ${total} Zeilen</span>
    <span class="log-stat-item"><span class="log-stat-dot" style="background:var(--success)"></span> ${oks} Erfolg</span>
    <span class="log-stat-item"><span class="log-stat-dot" style="background:var(--primary)"></span> ${dls} Downloads</span>
    <span class="log-stat-item"><span class="log-stat-dot" style="background:var(--warning)"></span> ${warns} Warnungen</span>
    <span class="log-stat-item"><span class="log-stat-dot" style="background:var(--danger)"></span> ${errors} Fehler</span>
  `;
}

function setLogLevel(level) {
  logLevel = level;
  $$('.log-level-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.level === level);
  });
  renderFormattedLog(true);
}

// URL für aktuellen Lauf oder eine archivierte Datei bauen
function _logUrl(params) {
  const qs = new URLSearchParams(params).toString();
  return _logCurrentFile
    ? `/archived_logs/${encodeURIComponent(_logCurrentFile)}?${qs}`
    : `/last_run?${qs}`;
}

// Initiales Laden: neueste Zeilen (Tail) SOFORT zeigen, dann Ältere "nach und nach" nachladen
async function loadLogInitial() {
  try {
    const data = await api(_logUrl({ tail_bytes: LOG_TAIL_BYTES }));
    rawLogText = data.text || '';
    _logTopByte = data.start || 0;
    _logBottomByte = data.end || 0;
    _logBof = !!data.bof;
    _parsedLines = [];
    _renderedCount = 0;
    renderFormattedLog(true);
    const c = $('#log-output-full');
    if (c) { c.scrollTop = c.scrollHeight; _attachLogScrollHandler(c); }
    backfillProgressively();
  } catch (e) {
    const c = $('#log-output-full');
    if (c && !c.children.length) {
      c.innerHTML = '<span style="color:var(--danger)">Logs konnten nicht geladen werden.</span>';
    }
  }
}

// Live-Tailing des aktuellen Laufs – holt nur NEUE Bytes ab _logBottomByte
async function refreshFullLog() {
  if (_logViewingArchive) return;                 // archivierte Logs: kein Live-Refresh
  if (_logBottomByte === null) { await loadLogInitial(); return; }
  try {
    const data = await api(_logUrl({ after: _logBottomByte }));
    // Rotation erkennen: Datei kleiner als unsere Position → neuer Lauf
    if (data.size !== undefined && data.size < _logBottomByte) {
      resetLogState();
      await loadLogInitial();
      return;
    }
    if (data.text) {
      rawLogText += data.text;                     // Ausschnitte sind zeilenbündig
      _logBottomByte = data.end;
      renderFormattedLog(false);
    } else if (data.end !== undefined) {
      _logBottomByte = data.end;
    }
  } catch (e) { /* transient – nächster Poll versucht es erneut */ }
}

// Einen Block ältere Zeilen OBEN anfügen (Backfill). Gibt true zurück, wenn geladen.
async function backfillOlder() {
  if (_logBof || _logBackfilling || !_logTopByte || _logTopByte <= 0) return false;
  _logBackfilling = true;
  try {
    const data = await api(_logUrl({ before: _logTopByte }));
    if (!data.text) { _logBof = true; return false; }
    const c = $('#log-output-full');
    const prevH = c ? c.scrollHeight : 0;
    const prevTop = c ? c.scrollTop : 0;
    rawLogText = data.text + rawLogText;
    _logTopByte = data.start || 0;
    _logBof = !!data.bof;
    _parsedLines = [];
    _renderedCount = 0;
    renderFormattedLog(true);                       // Prepend → voll neu rendern
    // Scrollposition erhalten (außer Autoscroll ist an → bleibt unten)
    if (c && !$('#log-autoscroll')?.checked) {
      c.scrollTop = prevTop + (c.scrollHeight - prevH);
    }
    return true;
  } catch (e) {
    return false;
  } finally {
    _logBackfilling = false;
  }
}

// Ältere Blöcke schrittweise nachladen, bis Dateianfang oder Zeilen-Cap erreicht
async function backfillProgressively() {
  while (!_logBof) {
    const lineCount = rawLogText ? rawLogText.split('\n').length : 0;
    if (lineCount >= LOG_BACKFILL_LINES) break;
    const ok = await backfillOlder();
    if (!ok) break;
    await new Promise(r => setTimeout(r, 120));     // "nach und nach", UI bleibt responsiv
  }
}

// Scroll-Handler: nahe am oberen Rand automatisch weiter ältere Zeilen nachladen
function _attachLogScrollHandler(c) {
  if (!c || c._backfillBound) return;
  c._backfillBound = true;
  c.addEventListener('scroll', () => {
    if (c.scrollTop < 80 && !_logBof && !_logBackfilling) backfillOlder();
  });
}

function resetLogState() {
  _logBottomByte = null;
  _logTopByte = null;
  _logBof = false;
  _logBackfilling = false;
  _parsedLines = [];
  _renderedCount = 0;
  rawLogText = '';
  _logViewingArchive = false;
  _logCurrentFile = null;
}

function toggleLogAutoRefresh() {
  const enabled = $('#log-auto-refresh')?.checked;
  if (enabled && !logAutoRefreshInterval) {
    logAutoRefreshInterval = setInterval(refreshFullLog, 8000);
  } else if (!enabled && logAutoRefreshInterval) {
    clearInterval(logAutoRefreshInterval);
    logAutoRefreshInterval = null;
  }
}

function copyLogToClipboard(btn) {
  if (!rawLogText.trim()) {
    alert('Kein Log zum Kopieren verfügbar.');
    return;
  }
  
  navigator.clipboard.writeText(rawLogText).then(() => {
    // Feedback geben
    const originalText = btn.textContent;
    btn.textContent = '✓ Kopiert!';
    btn.style.backgroundColor = 'var(--success)';
    
    setTimeout(() => {
      btn.textContent = originalText;
      btn.style.backgroundColor = '';
    }, 2000);
  }).catch(err => {
    console.error('Fehler beim Kopieren:', err);
    alert('Fehler beim Kopieren in die Zwischenablage.');
  });
}

// ──────────────────────── Archivierte Logs ────────────────────────

async function loadArchivedLogs() {
  try {
    const data = await api('/archived_logs');
    const selector = $('#log-selector');
    if (!selector) return;

    // Aktuelle Option beibehalten
    const currentValue = selector.value;
    
    // Dropdown leeren und neu befüllen
    selector.innerHTML = '<option value="current">Aktueller Lauf (last_run.txt)</option>';
    
    if (data.archived_logs && data.archived_logs.length > 0) {
      data.archived_logs.forEach(log => {
        const option = document.createElement('option');
        option.value = log.filename;
        const date = new Date(log.timestamp * 1000).toLocaleString('de-DE');
        const sizeMB = (log.size / 1024 / 1024).toFixed(1);
        option.textContent = `${log.filename} (${date} - ${sizeMB} MB)`;
        selector.appendChild(option);
      });
    }
    
    // Vorherige Auswahl wiederherstellen (falls noch vorhanden)
    if (currentValue && Array.from(selector.options).some(opt => opt.value === currentValue)) {
      selector.value = currentValue;
    }
  } catch (e) {
    console.error('Fehler beim Laden der archivierten Logs:', e);
  }
}

async function loadSelectedLog() {
  const selector = $('#log-selector');
  if (!selector) return;
  
  const selectedLog = selector.value;
  resetLogState();

  if (selectedLog === 'current') {
    // Aktueller Lauf: Tail-first + Backfill + Live-Tailing
    _logCurrentFile = null;
    _logViewingArchive = false;
    await loadLogInitial();
  } else {
    // Archivierter Log: Tail-first + Backfill per Byte-Offset, kein Live-Refresh
    _logCurrentFile = selectedLog;
    _logViewingArchive = true;
    await loadLogInitial();

    const autoRefresh = $('#log-auto-refresh');
    if (autoRefresh && autoRefresh.checked) {
      autoRefresh.checked = false;
      toggleLogAutoRefresh();
    }
  }
}

async function loadLogSettings() {
  try {
    const cfg = await api('/config');
    $('#cfg-log-retention-days').value = cfg.logging?.log_retention_days || 7;
    const lvl = $('#cfg-log-level');
    if (lvl) lvl.value = cfg.logging?.level || 'info';
  } catch (e) {
    console.error('Fehler beim Laden der Log-Einstellungen:', e);
  }
}

async function saveLogSettings() {
  try {
    // Aktuelle Konfiguration laden
    const cfg = await api('/config');
    
    // Nur den Logging-Teil aktualisieren
    cfg.logging = cfg.logging || {};
    cfg.logging.log_retention_days = parseInt($('#cfg-log-retention-days').value) || 7;
    cfg.logging.level = $('#cfg-log-level')?.value || 'info';
    
    // Speichern
    const res = await api('/config', {
      method: 'POST',
      body: JSON.stringify(cfg),
    });
    
    if (res.status === 'ok') {
      // Temporäre Erfolgsmeldung neben dem Speichern-Button anzeigen
      const btn = document.querySelector('button[onclick="saveLogSettings()"]');
      const originalText = btn.textContent;
      btn.textContent = '✓ Gespeichert';
      btn.style.background = 'var(--success)';
      setTimeout(() => {
        btn.textContent = originalText;
        btn.style.background = '';
      }, 2000);
    } else {
      alert('Fehler beim Speichern: ' + (res.errors || []).join(', '));
    }
  } catch (e) {
    alert('Speichern fehlgeschlagen: ' + e.message);
  }
}

function escH(str) {
  const div = document.createElement('div');
  div.textContent = str || '';
  return div.innerHTML;
}

// ──────────────────────── Hinzufügen Tab ────────────────────────

async function addLink() {
  const input = $('#add-url');
  const url = input.value.trim();
  if (!url) return;

  try {
    const res = await api('/add_link', {
      method: 'POST',
      body: JSON.stringify({ url }),
    });
    input.value = '';
    showMsg('#add-msg', res.title ? `Hinzugefügt: ${res.title}` : 'Hinzugefügt', 'success');
  } catch (e) {
    showMsg('#add-msg', 'Fehler beim Hinzufügen', 'danger');
  }
}

async function uploadTxt() {
  const input = $('#file-input');
  if (!input.files.length) return;

  const form = new FormData();
  form.append('file', input.files[0]);

  try {
    const res = await fetch('/upload_txt', { method: 'POST', body: form });
    const data = await res.json();
    showMsg('#upload-msg', `${data.added} Einträge importiert`, 'success');
    input.value = '';
  } catch (e) {
    showMsg('#upload-msg', 'Upload fehlgeschlagen', 'danger');
  }
}

async function searchAnime(limit) {
  const query = $('#search-query').value.trim();
  const platform = $('#search-platform').value;
  if (!query) { $('#search-results').innerHTML = ''; return; }

  if (!limit) $('#search-results').innerHTML = '<p>Suche...</p>';

  try {
    const body = { query, platform };
    if (limit) body.limit = limit;
    const data = await api('/search', {
      method: 'POST',
      body: JSON.stringify(body),
    });
    renderSearchResults(data.results || []);
  } catch (e) {
    $('#search-results').innerHTML = '<p>Suche fehlgeschlagen</p>';
  }
}

let _searchTimer = null;
function liveSearch() {
  clearTimeout(_searchTimer);
  _searchTimer = setTimeout(() => searchAnime(5), 300);
}

function renderSearchResults(results) {
  const container = $('#search-results');
  if (!results.length) {
    container.innerHTML = '<p style="color:var(--text-muted); text-align:center; padding:16px 0;">Keine Ergebnisse</p>';
    return;
  }

  container.innerHTML = results.map((r, i) => `
    <div class="search-result fade-in" style="animation-delay:${i * 40}ms" data-url="${esc(r.url)}">
      <div class="search-poster-wrap">
        <div class="search-poster-placeholder"></div>
        <img class="search-poster" alt="${esc(r.title)}" style="display:none">
      </div>
      <div class="info">
        <span class="title">${esc(r.title)}</span>
        <span class="platform">${esc(r.platform)}</span>
        ${r.description ? `<br><small style="color:var(--text-muted)">${esc(r.description).slice(0,120)}</small>` : ''}
      </div>
      <button class="btn btn-primary btn-sm" onclick="addFromSearch('${esc(r.url)}')">+ Hinzufügen</button>
    </div>
  `).join('');

  // Poster asynchron nachladen
  results.forEach((r, i) => {
    api(`/poster?url=${encodeURIComponent(r.url)}`)
      .then(data => {
        if (!data.poster_url) return;
        const cards = $$('#search-results .search-result');
        const card = cards[i];
        if (!card) return;
        const img = card.querySelector('.search-poster');
        const placeholder = card.querySelector('.search-poster-placeholder');
        if (img) {
          img.src = `/proxy_poster?url=${encodeURIComponent(data.poster_url)}`;
          img.onload = () => {
            img.style.display = 'block';
            if (placeholder) placeholder.style.display = 'none';
          };
          img.onerror = () => { /* bleibt Placeholder */ };
        }
      })
      .catch(() => { /* Poster optional – Fehler ignorieren */ });
  });
}

async function addFromSearch(url) {
  try {
    const res = await api('/add_link', {
      method: 'POST',
      body: JSON.stringify({ url }),
    });
    showMsg('#search-msg', res.title ? `Hinzugefügt: ${res.title}` : 'Hinzugefügt', 'success');
  } catch (e) {
    showMsg('#search-msg', 'Fehler', 'danger');
  }
}

// ──────────────────────── Datenbank Tab ────────────────────────

let dbSortCol = 'id';
let dbSortDir = 'ASC';

function toggleDbOrder() {
  dbSortDir = dbSortDir === 'ASC' ? 'DESC' : 'ASC';
  const btn = $('#db-order-btn');
  if (btn) btn.textContent = dbSortDir === 'ASC' ? '↑ Aufsteigend' : '↓ Absteigend';
  loadDatabase();
}

async function loadDatabase() {
  const search   = $('#db-search')?.value.trim() || '';
  const complete = $('#db-complete')?.value || '';
  const deutsch  = $('#db-deutsch')?.value  || '';
  const sort_by  = $('#db-sort')?.value     || dbSortCol;

  try {
    // Immer gelöschte Einträge mitsenden, außer wenn nach einem Status gefiltert wird
    let url = `/database?q=${encodeURIComponent(search)}&sort=${sort_by}&dir=${dbSortDir}&include_deleted=true`;
    if (complete !== '') url += `&complete=${complete}`;
    if (deutsch  !== '') url += `&deutsch=${deutsch}`;
    const data = await api(url);
    renderDatabase(data);
  } catch (e) {
    console.error('DB load error:', e);
  }
}

function renderDatabase(entries) {
  const tbody = $('#db-tbody');
  const countEl = $('#db-count');
  if (countEl) countEl.textContent = entries?.length ? `${entries.length} Einträge` : '';
  // Titel je ID merken – das Sprachen-Modal liest ihn von hier, statt ihn durch
  // ein onclick-Attribut zu schleusen (Titel können Anführungszeichen enthalten).
  dbTitlesById = {};
  (entries || []).forEach(e => { dbTitlesById[e.id] = e.title || ''; });

  if (!entries || !entries.length) {
    tbody.innerHTML = '<tr><td colspan="10" class="db-empty">Keine Einträge gefunden</td></tr>';
    return;
  }

  tbody.innerHTML = entries.map(e => {
    const isDeleted = !!e.deleted;
    const ok  = '<span class="db-bool-yes">✔</span>';
    const no  = '<span class="db-bool-no">✘</span>';
    const komplett = isDeleted ? '<span style="color:var(--text-muted)">del</span>' : (e.complete ? ok : no);
    const deKomp   = e.deutsch_komplett ? ok : no;
    const season   = e.last_season  || 0;
    const episode  = e.last_episode || 0;
    const film     = e.last_film    || 0;
    const se       = `S${String(season).padStart(2,'0')}E${String(episode).padStart(3,'0')}`;

    // Kurz-URL für Anzeige
    const displayUrl = e.url.replace(/^https?:\/\/(www\.)?/, '').replace(/\/$/, '');

    // Fehlende deutsche Folgen formatieren
    let fehlendeDE = '–';
    let missing = [];
    try {
      missing = JSON.parse(e.fehlende_deutsch_folgen || '[]');
      if (missing.length > 0) {
        if (missing.length <= 3) {
          fehlendeDE = missing.map(ep => `E${String(ep).padStart(3,'0')}`).join(', ');
        } else {
          fehlendeDE = `${missing.length} Episoden`;
        }
      }
    } catch (ex) {
      fehlendeDE = '–';
    }

    // Gewünschte Sprachen als kompakte Chips (leer = globale Kaskade)
    const langs = parseEntryLanguages(e.languages);
    const langChips = langs.length
      ? langs.map(l => `<span class="db-lang-chip">${esc(LANG_SHORT[l] || l)}</span>`).join('')
      : '<span class="db-lang-chip db-lang-chip-auto">Kaskade</span>';

    const deletedBadge = isDeleted
      ? `<span class="db-deleted-badge">&#128465; Gelöscht</span> `
      : '';

    const actionBtns = isDeleted
      ? `<button class="db-btn db-btn-restore" onclick="restoreAnime(${e.id})" title="Wiederherstellen und Status zurücksetzen">&#8635; Wiederherstellen</button>
         <button class="db-btn db-btn-hard-del" onclick="hardDeleteAnime(${e.id})" title="Endgültig aus der Datenbank löschen">&#128465; Endgültig löschen</button>`
      : `<button class="db-btn db-btn-del" onclick="deleteAnime(${e.id})" title="Als gelöscht markieren (kann wiederhergestellt werden)">&#10005; Löschen</button>`;

    return `<tr class="${isDeleted ? 'db-row-deleted' : ''}">
      <td class="db-nr">${e.id}</td>
      <td>${deletedBadge}${esc(e.title || '–')}</td>
      <td><a class="db-url-link" href="${e.url}" target="_blank" rel="noreferrer" title="${e.url}">${esc(displayUrl)}</a></td>
      <td style="text-align:center">${komplett}</td>
      <td style="text-align:center">${deKomp}</td>
      <td style="text-align:center">
        <button class="db-lang-btn" onclick="openLanguagesModal(${e.id})"
                title="Gewünschte Sprachen bearbeiten">${langChips}</button>
      </td>
      <td class="db-missing-de" title="${esc(JSON.stringify(missing || []))}">${esc(fehlendeDE)}</td>
      <td class="db-se">${se}</td>
      <td style="text-align:center">${film || '–'}</td>
      <td><div class="db-actions">${actionBtns}</div></td>
    </tr>`;
  }).join('');
}

function sortDb(col) {
  if (dbSortCol === col) {
    dbSortDir = dbSortDir === 'ASC' ? 'DESC' : 'ASC';
  } else {
    dbSortCol = col;
    dbSortDir = 'ASC';
  }
  if ($('#db-sort'))     $('#db-sort').value = col;
  const btn = $('#db-order-btn');
  if (btn) btn.textContent = dbSortDir === 'ASC' ? '↑ Aufsteigend' : '↓ Absteigend';
  loadDatabase();
}

function queueAdd(id) {
  api(`/anime/${id}/queue`, { method: 'POST' }).catch(() => {});
}

async function deleteAnime(id) {
  if (!confirm('Eintrag als gelöscht markieren?\nDer Eintrag bleibt sichtbar und kann jederzeit wiederhergestellt werden.')) return;
  await api(`/anime/${id}`, { method: 'DELETE' });
  loadDatabase();
}

async function hardDeleteAnime(id) {
  if (!confirm('Eintrag endgültig aus der Datenbank entfernen?\nDiese Aktion kann NICHT rückgängig gemacht werden!')) return;
  await api(`/anime/${id}?hard=true`, { method: 'DELETE' });
  loadDatabase();
}

async function restoreAnime(id) {
  if (!confirm('Diesen Eintrag erneut herunterladen? Der Status wird zurückgesetzt.')) return;
  await api(`/anime/${id}/restore`, { method: 'POST' });
  loadDatabase();
}

// ──────────────────────── Sprachen pro Eintrag ────────────────────────

const LANG_ALL = ['German Dub', 'German Sub', 'English Dub', 'English Sub'];

// Kurzform für die Chips in der Tabelle
const LANG_SHORT = {
  'German Dub': 'DE',
  'German Sub': 'DE-Sub',
  'English Dub': 'EN',
  'English Sub': 'EN-Sub',
};

const LANG_LABEL = {
  'German Dub': '🇩🇪 German Dub',
  'German Sub': '🇩🇪 German Sub',
  'English Dub': '🇬🇧 English Dub',
  'English Sub': '🇬🇧 English Sub',
};

const LANG_FILE_HINT = {
  'German Dub': 'S01E001 - Titel.mkv (ohne Suffix)',
  'German Sub': 'S01E001 - Titel [Sub].mkv',
  'English Dub': 'S01E001 - Titel [English Dub].mkv',
  'English Sub': 'S01E001 - Titel [English Sub].mkv',
};

let langModalId = null;
let langModalInitial = [];
let langPreviewSeq = 0;
let dbTitlesById = {};

/** Liest die `languages`-Spalte (JSON-String oder null) als Array. */
function parseEntryLanguages(raw) {
  if (!raw) return [];
  if (Array.isArray(raw)) return raw;
  try {
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : [];
  } catch (e) {
    return [];
  }
}

/** Aktuell im Modal angehakte Sprachen – in fester Prioritätsreihenfolge. */
function selectedLanguages() {
  return LANG_ALL.filter((lang, idx) => $(`#lang-cb-${idx}`)?.checked);
}

async function openLanguagesModal(id) {
  langModalId = id;
  const modal = $('#languages-modal');
  if (!modal) return;

  // Wie beim Serien-Modal: unter <body> hängen, damit position:fixed am Viewport klebt
  if (modal.parentElement !== document.body) document.body.appendChild(modal);

  $('#lang-modal-title').textContent = dbTitlesById[id] || `#${id}`;
  $('#lang-preview').style.display = 'none';
  $('#lang-preview').innerHTML = '';
  $('#lang-modal-msg').style.display = 'none';
  $('#lang-options').innerHTML = '<div class="series-loading">Lade …</div>';
  modal.style.display = 'flex';

  let current = [];
  try {
    const res = await api(`/anime/${id}/languages`);
    current = res.languages || [];
  } catch (e) {
    console.error('Sprachen laden fehlgeschlagen:', e);
  }
  langModalInitial = current.slice();

  $('#lang-options').innerHTML = LANG_ALL.map((lang, idx) => `
    <label class="lang-option" for="lang-cb-${idx}">
      <input type="checkbox" id="lang-cb-${idx}" ${current.includes(lang) ? 'checked' : ''}
             onchange="onLanguageToggle()">
      <span class="lang-option-text">
        <span class="lang-option-name">${LANG_LABEL[lang]}</span>
        <span class="lang-option-file">${esc(LANG_FILE_HINT[lang])}</span>
      </span>
    </label>
  `).join('');

  updateCascadeHint();
}

function closeLanguagesModal() {
  const modal = $('#languages-modal');
  if (modal) modal.style.display = 'none';
  langModalId = null;
  langModalInitial = [];
}

function updateCascadeHint() {
  const hint = $('#lang-cascade-hint');
  if (hint) hint.style.display = selectedLanguages().length ? 'none' : '';
}

/** Bei jeder Änderung: Vorschau der zu löschenden Dateien aktualisieren. */
async function onLanguageToggle() {
  updateCascadeHint();

  const selected = selectedLanguages();
  const removed = langModalInitial.filter(l => !selected.includes(l));
  const preview = $('#lang-preview');
  if (!preview) return;

  // Leere Auswahl = zurück zur globalen Kaskade. Auch dann wird aufgeräumt:
  // pro Folge bleibt die erste verfügbare Sprache der Kaskade, der Rest wird
  // gelöscht. Die Vorschau muss deshalb auch in diesem Fall laufen.
  const toCascade = !selected.length;

  if (!removed.length) {
    preview.style.display = 'none';
    preview.innerHTML = '';
    return;
  }

  preview.style.display = '';
  preview.innerHTML = '<div class="lang-preview-loading">Prüfe betroffene Dateien …</div>';

  // Bei schnellem Klicken darf eine ältere Antwort die neuere nicht überschreiben
  const seq = ++langPreviewSeq;
  const stale = () => seq !== langPreviewSeq || langModalId === null;

  try {
    const res = await api(`/anime/${langModalId}/languages`, {
      method: 'PUT',
      body: JSON.stringify({ languages: selected, dry_run: true }),
    });
    if (stale()) return;

    if (res.status === 'error') {
      preview.innerHTML = `<div class="lang-preview-error">⚠ ${esc(res.message || 'Vorschau fehlgeschlagen')}</div>`;
      return;
    }

    const files = res.deleted_files || [];
    const errors = res.errors || [];
    const removedLabel = removed.join(', ');
    const head = toCascade
      ? 'Auf globale Kaskade reduzieren'
      : `${removedLabel} entfernen`;
    const note = toCascade
      ? 'Pro Folge bleibt die erste verfügbare Sprache der Kaskade. Folgen ohne Kaskaden-Sprache bleiben unverändert.'
      : 'Andere Sprachversionen und Serien bleiben unberührt.';

    if (!files.length) {
      preview.innerHTML = `
        <div class="lang-preview-head">🗑 ${esc(head)}</div>
        <div class="lang-preview-empty">Keine passenden Dateien auf der Platte gefunden.</div>
        ${errors.map(er => `<div class="lang-preview-error">⚠ ${esc(er)}</div>`).join('')}`;
      return;
    }

    preview.innerHTML = `
      <div class="lang-preview-head">
        🗑 <strong>${files.length}</strong> Datei(en) werden gelöscht (${esc(head)})
      </div>
      <div class="lang-preview-list">
        ${files.map(f => `<div class="lang-preview-file">${esc(f.split(/[\\/]/).pop())}</div>`).join('')}
      </div>
      <div class="lang-preview-note">${esc(note)}</div>
      ${errors.map(er => `<div class="lang-preview-error">⚠ ${esc(er)}</div>`).join('')}`;
  } catch (e) {
    if (stale()) return;
    preview.innerHTML = '<div class="lang-preview-error">⚠ Vorschau fehlgeschlagen</div>';
  }
}

async function saveLanguages() {
  if (langModalId === null) return;

  const selected = selectedLanguages();
  const removed = langModalInitial.filter(l => !selected.includes(l));
  const added = selected.filter(l => !langModalInitial.includes(l));

  if (!removed.length && !added.length) {
    closeLanguagesModal();
    return;
  }

  // Löschungen ausdrücklich bestätigen lassen
  if (removed.length) {
    const fileCount = $$('#lang-preview .lang-preview-file').length;
    let msg;
    if (!selected.length) {
      // Wechsel zur Kaskade raeumt jetzt auf – das muss bestaetigt werden.
      msg = fileCount
        ? `Auf globale Kaskade umstellen?\n\n${fileCount} Datei(en) werden GELÖSCHT.\nPro Folge bleibt nur die erste verfügbare Sprache der Kaskade.`
        : 'Auf globale Kaskade umstellen?';
    } else {
      msg = fileCount
        ? `${removed.join(', ')} entfernen?\n\n${fileCount} Datei(en) dieser Sprache(n) werden GELÖSCHT.\nAndere Sprachen und Serien bleiben unberührt.`
        : `${removed.join(', ')} aus der Auswahl entfernen?`;
    }
    if (!confirm(msg)) return;
  }

  const btn = $('#lang-save-btn');
  if (btn) { btn.disabled = true; btn.textContent = 'Speichere …'; }

  try {
    const res = await api(`/anime/${langModalId}/languages`, {
      method: 'PUT',
      body: JSON.stringify({ languages: selected }),
    });

    if (res.status === 'error') {
      showMsg('#lang-modal-msg', res.message || 'Fehler', 'danger');
      return;
    }

    const parts = [];
    if (res.deleted_files?.length) parts.push(`${res.deleted_files.length} Datei(en) gelöscht`);
    if (added.length) parts.push(`${added.length} Sprache(n) ergänzt – wird beim nächsten Lauf nachgeladen`);
    if (res.errors?.length) parts.push(`${res.errors.length} Fehler (siehe Logs)`);

    closeLanguagesModal();
    loadDatabase();
    showMsg('#db-msg', parts.length ? parts.join(' · ') : 'Sprachen gespeichert', 'success');
  } catch (e) {
    showMsg('#lang-modal-msg', 'Speichern fehlgeschlagen', 'danger');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Speichern'; }
  }
}

// ──────────────────────── Einstellungen Tab ────────────────────────

let currentConfig = {};

function initSettingsPills() {
  $$('.settings-pill').forEach(pill => {
    pill.addEventListener('click', () => {
      $$('.settings-pill').forEach(p => p.classList.remove('active'));
      $$('.settings-panel').forEach(p => p.classList.remove('active'));
      pill.classList.add('active');
      const panel = $(`#${pill.dataset.settings}`);
      if (panel) panel.classList.add('active');
    });
  });
}

async function loadSettings() {
  loadAniworldVersion();
  try {
    currentConfig = await api('/config');
    renderSettings(currentConfig);
  } catch (e) {
    console.error('Config load error:', e);
  }
}

function renderSettings(cfg) {
  // Server
  $('#cfg-port').value = cfg.server?.port || 5050;
  const originsField = $('#cfg-allowed-origins');
  if (originsField) originsField.value = (cfg.server?.allowed_origins || []).join('\n');
  const currentOrigin = $('#cfg-current-origin');
  if (currentOrigin) currentOrigin.textContent = window.location.origin;

  // Konten (Tokens kommen vom Server nur maskiert)
  renderAccountTokens(cfg);

  // Storage
  $('#cfg-storage-mode').value = cfg.storage?.mode || 'standard';
  $('#cfg-download-path').value = cfg.storage?.download_path || '';
  $('#cfg-anime-path').value = cfg.storage?.anime_path || '';
  $('#cfg-series-path').value = cfg.storage?.series_path || '';
  $('#cfg-anime-movies-path').value = cfg.storage?.anime_movies_path || '';
  $('#cfg-serien-movies-path').value = cfg.storage?.serien_movies_path || '';
  $('#cfg-anime-sep-movies').checked = cfg.storage?.anime_separate_movies || false;
  $('#cfg-serien-sep-movies').checked = cfg.storage?.serien_separate_movies || false;
  $('#cfg-film-naming-mode').value = cfg.storage?.film_naming_mode || 'local';

  // Download
  $('#cfg-min-free').value = cfg.download?.min_free_gb || 2.0;
  $('#cfg-timeout').value = cfg.download?.timeout_seconds || 900;
  $('#cfg-autostart').value = cfg.download?.autostart_mode || '';
  $('#cfg-refresh-titles').checked = cfg.download?.refresh_titles || false;

  // Storage mode visibility
  toggleStoragePaths();

  // Film-Benennung Preview + Migrations-Hinweis
  updateFilmNamingPreview();

  // Languages (sortable)
  renderLanguages(cfg.languages || []);

  // Automation
  renderAutomationSettings(cfg.automation || {});
}

function toggleStoragePaths() {
  const mode = $('#cfg-storage-mode').value;
  const sep = $('#separate-paths');
  if (sep) sep.style.display = mode === 'separate' ? 'block' : 'none';
}

// ──────────────────────── Film-Benennung ────────────────────────

function updateFilmNamingPreview() {
  const select = $('#cfg-film-naming-mode');
  const preview = $('#film-naming-preview');
  const migrateWrap = $('#film-naming-migrate-wrap');
  if (!select || !preview) return;

  const mode = select.value;
  const savedMode = currentConfig.storage?.film_naming_mode || 'local';

  if (mode === 'jellyfin') {
    preview.innerHTML =
      'Season 00/<br>' +
      '&nbsp;&nbsp;S00E001 - Film-Titel.mkv<br>' +
      '&nbsp;&nbsp;S00E002 - Film-Titel 2.mkv';
  } else {
    preview.innerHTML =
      'Filme/<br>' +
      '&nbsp;&nbsp;Film01 - Film-Titel.mkv<br>' +
      '&nbsp;&nbsp;Film02 - Film-Titel 2.mkv';
  }

  // Migrations-Hinweis nur zeigen, wenn sich der Modus vom gespeicherten unterscheidet
  if (migrateWrap) {
    migrateWrap.style.display = (mode !== savedMode) ? 'block' : 'none';
    const msgEl = $('#migrate-msg');
    if (msgEl) msgEl.textContent = '';
  }
}

async function migrateFilmNaming() {
  const select = $('#cfg-film-naming-mode');
  const btn = $('#btn-migrate-films');
  const msgEl = $('#migrate-msg');
  if (!select) return;

  const target_mode = select.value;

  if (!confirm(
    `Alle vorhandenen Film-Dateien werden jetzt von "${target_mode === 'jellyfin' ? 'Lokal' : 'Jellyfin'}" → "${target_mode === 'jellyfin' ? 'Jellyfin' : 'Lokal'}" migriert.\n\nDies kann nicht automatisch rückgängig gemacht werden. Fortfahren?`
  )) return;

  if (btn) { btn.disabled = true; btn.textContent = '⏳ Migriere…'; }
  if (msgEl) msgEl.textContent = '';

  try {
    const res = await api('/migrate_film_naming', {
      method: 'POST',
      body: JSON.stringify({ target_mode }),
    });

    if (res.status === 'ok') {
      const info = `✓ ${res.renamed} umbenannt, ${res.skipped} übersprungen`;
      if (msgEl) { msgEl.textContent = info; msgEl.style.color = 'var(--success)'; }

      if (res.errors && res.errors.length) {
        console.warn('Migrationswarnungen:', res.errors);
      }

      // Config speichern mit neuem film_naming_mode
      const cfg = buildConfigFromForm();
      await api('/config', { method: 'POST', body: JSON.stringify(cfg) });
      currentConfig = _maskAccountTokens(cfg);

      // UI-Status aktualisieren: kein Migrations-Hinweis mehr nötig
      const migrateWrap = $('#film-naming-migrate-wrap');
      if (migrateWrap) migrateWrap.style.display = 'none';
    } else {
      if (msgEl) { msgEl.textContent = `Fehler: ${res.message || 'unbekannt'}`; msgEl.style.color = 'var(--danger)'; }
    }
  } catch (e) {
    if (msgEl) { msgEl.textContent = `Fehler: ${e.message}`; msgEl.style.color = 'var(--danger)'; }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '🔄 Dateien jetzt umbenennen & verschieben'; }
  }
}

function renderLanguages(langs) {
  const list = $('#lang-list');
  list.innerHTML = langs.map((l, i) => `
    <li class="lang-item" draggable="true" data-index="${i}">
      <span class="grip">☰</span>
      <span>${i + 1}. ${l}</span>
    </li>
  `).join('');

  // Drag & Drop
  let dragIdx = null;
  list.querySelectorAll('.lang-item').forEach(item => {
    item.addEventListener('dragstart', e => {
      dragIdx = parseInt(e.target.dataset.index);
      e.target.style.opacity = '0.5';
    });
    item.addEventListener('dragend', e => {
      e.target.style.opacity = '1';
    });
    item.addEventListener('dragover', e => e.preventDefault());
    item.addEventListener('drop', e => {
      e.preventDefault();
      const dropIdx = parseInt(e.target.closest('.lang-item')?.dataset.index);
      if (dragIdx !== null && dropIdx !== undefined && dragIdx !== dropIdx) {
        const arr = [...currentConfig.languages];
        const [moved] = arr.splice(dragIdx, 1);
        arr.splice(dropIdx, 0, moved);
        currentConfig.languages = arr;
        renderLanguages(arr);
      }
    });
  });
}

// ──────────────────────── Einstellungen Validierung ────────────────────────

/**
 * Prüft ob das finale Pfadsegment (letzter Ordnername) mit '.' beginnt.
 * Erlaubt: /app/Downloads, /app/.hidden/lokal
 * Verboten: /app/.Downloads
 */
function _finalComponentStartsWithDot(path) {
  if (!path || typeof path !== 'string') return false;
  const parts = path.trim().replace(/\\/g, '/').split('/').filter(p => p.length > 0);
  if (!parts.length) return false;
  return parts[parts.length - 1].startsWith('.');
}

function _validateStoragePaths(cfg) {
  const errors = [];
  const storage = cfg.storage || {};

  const toCheck = [
    { key: 'storage.download_path', value: storage.download_path },
  ];

  if (storage.mode === 'separate') {
    toCheck.push({ key: 'storage.anime_path',   value: storage.anime_path });
    toCheck.push({ key: 'storage.series_path',  value: storage.series_path });
    if (storage.anime_separate_movies) {
      toCheck.push({ key: 'storage.anime_movies_path',   value: storage.anime_movies_path });
    }
    if (storage.serien_separate_movies) {
      toCheck.push({ key: 'storage.serien_movies_path',  value: storage.serien_movies_path });
    }
  }

  for (const { key, value } of toCheck) {
    if (_finalComponentStartsWithDot(value)) {
      errors.push(`${key}: Der finale Ordnername darf nicht mit '.' beginnen`);
    }
  }
  return errors;
}

// ──────────────── Erlaubte Origins (Reverse Proxy) ────────────────

function _normalizeOrigin(value) {
  // "https://Host.example.com/pfad" → "https://host.example.com"
  try {
    const u = new URL(value.trim());
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return null;
    return u.origin;
  } catch (e) {
    return null;
  }
}

function _readAllowedOrigins() {
  const raw = ($('#cfg-allowed-origins')?.value || '').split(/[\n,]+/);
  const result = [];
  for (const line of raw) {
    if (!line.trim()) continue;
    const origin = _normalizeOrigin(line) || line.trim();  // Ungültiges bleibt stehen → Validierung meldet es
    if (!result.includes(origin)) result.push(origin);
  }
  return result;
}

function addCurrentOrigin() {
  const field = $('#cfg-allowed-origins');
  if (!field) return;
  const origins = _readAllowedOrigins();
  if (!origins.includes(window.location.origin)) origins.push(window.location.origin);
  field.value = origins.join('\n');
}

// ── Konto-Token (remember_token) ──
// Der Server liefert gespeicherte Tokens nur als ACCOUNT_TOKEN_MASK. Bleibt die
// Maske im Feld stehen, behält der Server den gespeicherten Wert; ein leeres
// Feld löscht ihn, ein neuer Wert ersetzt ihn.
const ACCOUNT_TOKEN_MASK = '********';
const ACCOUNT_SITES = {
  aniworld: 'aniworld_remember_token',
  serienstream: 'serienstream_remember_token',
};

function renderAccountTokens(cfg) {
  for (const [site, key] of Object.entries(ACCOUNT_SITES)) {
    const field = $(`#cfg-token-${site}`);
    if (!field) continue;
    field.value = cfg.accounts?.[key] ? ACCOUNT_TOKEN_MASK : '';
    field.dataset.dirty = '';
    _updateAccountTokenStatus(site);
    field.oninput = () => { field.dataset.dirty = '1'; _updateAccountTokenStatus(site); };
  }
}

function _updateAccountTokenStatus(site) {
  const field = $(`#cfg-token-${site}`);
  const status = $(`#cfg-token-${site}-status`);
  if (!field || !status) return;
  const value = field.value.trim();
  if (value === ACCOUNT_TOKEN_MASK) {
    status.textContent = '✅ Token gespeichert';
  } else if (value) {
    status.textContent = '✏️ Neuer Token – wird beim Speichern übernommen';
  } else {
    status.textContent = '— Kein Token (Download als Gast)';
  }
}

function clearAccountToken(site) {
  const field = $(`#cfg-token-${site}`);
  if (!field) return;
  field.value = '';
  field.dataset.dirty = '1';
  _updateAccountTokenStatus(site);
}

// Nur Felder schicken, die im Formular geändert wurden. Fehlt ein Schlüssel,
// behält der Server den gespeicherten Wert – so löscht z.B. das Speichern der
// Automation keinen Token, den Tampermonkey inzwischen gesendet hat.
function _readAccountTokens() {
  const accounts = {};
  for (const [site, key] of Object.entries(ACCOUNT_SITES)) {
    const field = $(`#cfg-token-${site}`);
    if (field && field.dataset.dirty) accounts[key] = field.value.trim();
  }
  return accounts;
}

// Nach dem Speichern keine Klartext-Tokens im Speicher/Formular behalten.
function _maskAccountTokens(cfg) {
  const accounts = { ...(currentConfig.accounts || {}), ...(cfg.accounts || {}) };
  for (const key of Object.values(ACCOUNT_SITES)) {
    if (accounts[key]) accounts[key] = ACCOUNT_TOKEN_MASK;
  }
  return { ...cfg, accounts };
}

function buildConfigFromForm() {
  return {
    // Alle Bereiche, die das Formular nicht selbst bearbeitet (z. B. domains),
    // unverändert aus der geladenen Config übernehmen – sonst fehlen sie im
    // POST und die Server-Validierung schlägt fehl.
    ...currentConfig,
    server: {
      ...(currentConfig.server || {}),
      port: parseInt($('#cfg-port').value) || 5050,
      allowed_origins: _readAllowedOrigins(),
    },
    languages: currentConfig.languages || [],
    storage: {
      mode: $('#cfg-storage-mode').value,
      download_path: $('#cfg-download-path').value,
      anime_path: $('#cfg-anime-path').value,
      series_path: $('#cfg-series-path').value,
      anime_movies_path: $('#cfg-anime-movies-path').value,
      serien_movies_path: $('#cfg-serien-movies-path').value,
      anime_separate_movies: $('#cfg-anime-sep-movies').checked,
      serien_separate_movies: $('#cfg-serien-sep-movies').checked,
      film_naming_mode: $('#cfg-film-naming-mode').value || 'local',
    },
    download: {
      min_free_gb: parseFloat($('#cfg-min-free').value) || 2.0,
      timeout_seconds: parseInt($('#cfg-timeout').value) || 900,
      autostart_mode: $('#cfg-autostart').value || null,
      refresh_titles: $('#cfg-refresh-titles').checked,
    },
    accounts: _readAccountTokens(),
    aniworld_update: {
      mode: $('#cfg-aw-mode')?.value || currentConfig.aniworld_update?.mode || 'manual',
      version: $('#cfg-aw-version')?.value || currentConfig.aniworld_update?.version || 'latest',
    },
    data: currentConfig.data || {},
    logging: currentConfig.logging || { log_retention_days: 7, level: 'info' },
    automation: collectAutomationSettings(),
  };
}

async function saveSettings() {
  const cfg = buildConfigFromForm();

  // Client-seitige Pfad-Validierung (nur letztes Pfadsegment)
  const clientErrors = _validateStoragePaths(cfg);
  for (const origin of cfg.server.allowed_origins) {
    if (!_normalizeOrigin(origin)) {
      clientErrors.push(`Ungültige Adresse: ${origin} (muss mit http:// oder https:// beginnen)`);
    }
  }
  if (clientErrors.length) {
    showMsg('#settings-msg', `Fehler: ${clientErrors.join(' | ')}`, 'danger');
    return;
  }

  try {
    const res = await api('/config', {
      method: 'POST',
      body: JSON.stringify(cfg),
    });
    if (res.status === 'ok') {
      showMsg('#settings-msg', 'Einstellungen gespeichert', 'success');
      currentConfig = _maskAccountTokens(cfg);
      renderAccountTokens(currentConfig);
      ['#cfg-aw-mode', '#cfg-aw-version'].forEach(sel => { const el = $(sel); if (el) delete el.dataset.dirty; });
      setTimeout(loadAniworldVersion, 1500);  // Automatik startet ggf. sofort
    } else {
      showMsg('#settings-msg', `Fehler: ${(res.errors||[]).join(', ') || res.message || 'unbekannt'}`, 'danger');
    }
  } catch (e) {
    showMsg('#settings-msg', 'Speichern fehlgeschlagen', 'danger');
  }
}

// ──────────────────────── Automation Tab ────────────────────────

function automationModes() {
  return ['german', 'new', 'german_new'];
}

function getSelectedScheduleType(mode) {
  const cronBtn = $(`#auto-${mode}-type-cron`);
  return cronBtn?.classList.contains('active') ? 'cron' : 'interval';
}

function setScheduleType(mode, type) {
  const cronBtn = $(`#auto-${mode}-type-cron`);
  const intervalBtn = $(`#auto-${mode}-type-interval`);
  if (type === 'interval') {
    if (cronBtn) cronBtn.classList.remove('active');
    if (intervalBtn) intervalBtn.classList.add('active');
  } else {
    if (cronBtn) cronBtn.classList.add('active');
    if (intervalBtn) intervalBtn.classList.remove('active');
  }
  toggleAutomationScheduleType(mode);
}

function toggleAutomationScheduleType(mode, selectedType = null) {
  const isInterval = selectedType
    ? selectedType === 'interval'
    : getSelectedScheduleType(mode) === 'interval';
  const cronBtn = $(`#auto-${mode}-type-cron`);
  const intervalBtn = $(`#auto-${mode}-type-interval`);
  const cronWrap = $(`#auto-${mode}-cron-wrap`);
  const intervalWrap = $(`#auto-${mode}-interval-wrap`);
  
  if (cronBtn) cronBtn.classList.toggle('active', !isInterval);
  if (intervalBtn) intervalBtn.classList.toggle('active', isInterval);
  if (cronWrap) cronWrap.style.display = isInterval ? 'none' : '';
  if (intervalWrap) intervalWrap.style.display = isInterval ? '' : 'none';
}

function toggleAutomationFilterList(mode, listType) {
  const showWhitelist = listType === 'whitelist';
  const showBlacklist = listType === 'blacklist';
  const filterMode = listType === 'off' ? 'off' : (showBlacklist ? 'blacklist' : 'whitelist');
  const whitelistPanel = $(`#auto-${mode}-whitelist-panel`);
  const blacklistPanel = $(`#auto-${mode}-blacklist-panel`);
  const whitelistBtn = $(`#auto-${mode}-whitelist-btn`);
  const blacklistBtn = $(`#auto-${mode}-blacklist-btn`);
  const offBtn = $(`#auto-${mode}-off-btn`);

  if (whitelistPanel) whitelistPanel.style.display = showWhitelist ? '' : 'none';
  if (blacklistPanel) blacklistPanel.style.display = showBlacklist ? '' : 'none';
  if (whitelistBtn) whitelistBtn.classList.toggle('active', showWhitelist);
  if (blacklistBtn) blacklistBtn.classList.toggle('active', showBlacklist);
  if (offBtn) offBtn.classList.toggle('active', filterMode === 'off');

  const toggle = $(`#auto-${mode}-whitelist-btn`)?.closest('.automation-filter-toggle');
  if (toggle) toggle.dataset.filterMode = filterMode;
}

function getSelectedFilterMode(mode) {
  const toggle = $(`#auto-${mode}-whitelist-btn`)?.closest('.automation-filter-toggle');
  const modeValue = (toggle?.dataset?.filterMode || 'whitelist').toLowerCase();
  return ['whitelist', 'blacklist', 'off'].includes(modeValue) ? modeValue : 'whitelist';
}

const automationFilterSelections = {
  german: { whitelist: [], blacklist: [] },
  new: { whitelist: [], blacklist: [] },
  german_new: { whitelist: [], blacklist: [] },
};

function normalizeSeriesList(list) {
  if (!Array.isArray(list)) return [];
  const unique = [];
  const seen = new Set();
  for (const raw of list) {
    const value = String(raw || '').trim();
    if (!value) continue;
    const key = value.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    unique.push(value);
  }
  return unique.sort((a, b) => a.localeCompare(b, 'de', { sensitivity: 'base' }));
}

function ensureAutomationFilterState(mode) {
  if (!automationFilterSelections[mode]) {
    automationFilterSelections[mode] = { whitelist: [], blacklist: [] };
  }
  return automationFilterSelections[mode];
}

function setAutomationFilterList(mode, type, list) {
  const state = ensureAutomationFilterState(mode);
  state[type] = normalizeSeriesList(list);
  renderAutomationFilterTiles(mode, type);
}

function addAutomationFilterItems(mode, type, items) {
  const state = ensureAutomationFilterState(mode);
  const current = state[type] || [];
  const merged = normalizeSeriesList([...current, ...items]);
  const addedCount = Math.max(0, merged.length - current.length);
  state[type] = merged;
  renderAutomationFilterTiles(mode, type);
  return addedCount;
}

function removeAutomationFilterItem(mode, type, title) {
  const state = ensureAutomationFilterState(mode);
  const key = String(title || '').trim().toLowerCase();
  state[type] = (state[type] || []).filter(item => item.toLowerCase() !== key);
  renderAutomationFilterTiles(mode, type);
}

function renderAutomationFilterTiles(mode, type) {
  const wrap = $(`#auto-${mode}-${type}-tiles`);
  if (!wrap) return;

  const state = ensureAutomationFilterState(mode);
  const list = normalizeSeriesList(state[type] || []);
  state[type] = list;

  if (!list.length) {
    wrap.innerHTML = '<div class="automation-filter-empty">Keine Serien ausgewählt</div>';
    return;
  }

  wrap.innerHTML = list.map(item => `
    <span class="automation-filter-tile">
      <span class="automation-filter-tile-label" title="${esc(item)}">${esc(item)}</span>
      <button type="button" class="automation-filter-remove" data-mode="${esc(mode)}" data-type="${esc(type)}" data-title="${esc(item)}" aria-label="${esc(item)} entfernen">×</button>
    </span>
  `).join('');
}

function renderAutomationSettings(automationCfg) {
  const autoCfg = automationCfg || {};
  const globalEnabled = !!autoCfg.enabled;
  if ($('#cfg-automation-enabled')) {
    $('#cfg-automation-enabled').checked = globalEnabled;
  }

  automationModes().forEach(mode => {
    const modeCfg = autoCfg[mode] || {};
    const enabled = !!modeCfg.enabled;
    const schedule = modeCfg.schedule || '';
    const interval = Number(modeCfg.interval_minutes || 0);
    const webhook = modeCfg.discord_webhook || '';
    const notifyEmpty = !!modeCfg.notify_on_empty;
    const hideFailed = !!modeCfg.hide_failed_checks;
    const whitelist = modeCfg.whitelist || [];
    const blacklist = modeCfg.blacklist || [];

    if ($(`#auto-${mode}-enabled`)) $(`#auto-${mode}-enabled`).checked = enabled;
    if ($(`#auto-${mode}-schedule`)) $(`#auto-${mode}-schedule`).value = schedule;
    if ($(`#auto-${mode}-interval`)) $(`#auto-${mode}-interval`).value = interval;
    if ($(`#auto-${mode}-webhook`)) $(`#auto-${mode}-webhook`).value = webhook;
    if ($(`#auto-${mode}-notify-empty`)) $(`#auto-${mode}-notify-empty`).checked = notifyEmpty;
    if ($(`#auto-${mode}-hide-failed`)) $(`#auto-${mode}-hide-failed`).checked = hideFailed;

    setAutomationFilterList(mode, 'whitelist', whitelist);
    setAutomationFilterList(mode, 'blacklist', blacklist);

    setScheduleType(mode, interval > 0 ? 'interval' : 'cron');
    const filterMode = (modeCfg.filter_mode || 'whitelist').toLowerCase();
    toggleAutomationFilterList(mode, ['whitelist', 'blacklist', 'off'].includes(filterMode) ? filterMode : 'whitelist');
  });
}

function collectAutomationSettings() {
  const automation = {
    enabled: !!$('#cfg-automation-enabled')?.checked,
  };

  automationModes().forEach(mode => {
    const scheduleType = getSelectedScheduleType(mode);
    const rawSchedule = ($(`#auto-${mode}-schedule`)?.value || '').trim();
    const rawInterval = parseInt($(`#auto-${mode}-interval`)?.value || '0', 10);
    const state = ensureAutomationFilterState(mode);

    automation[mode] = {
      enabled: !!$(`#auto-${mode}-enabled`)?.checked,
      schedule: scheduleType === 'cron' ? rawSchedule : '',
      interval_minutes: scheduleType === 'interval' && Number.isFinite(rawInterval) && rawInterval > 0 ? rawInterval : 0,
      discord_webhook: ($(`#auto-${mode}-webhook`)?.value || '').trim(),
      notify_on_empty: !!$(`#auto-${mode}-notify-empty`)?.checked,
      hide_failed_checks: !!$(`#auto-${mode}-hide-failed`)?.checked,
      filter_mode: getSelectedFilterMode(mode),
      whitelist: normalizeSeriesList(state.whitelist || []),
      blacklist: normalizeSeriesList(state.blacklist || []),
    };
  });

  return automation;
}

async function saveAutomationSettings() {
  const cfg = buildConfigFromForm();
  try {
    const res = await api('/config', {
      method: 'POST',
      body: JSON.stringify(cfg),
    });
    if (res.status === 'ok') {
      showMsg('#automation-msg', 'Automation gespeichert', 'success');
      currentConfig = _maskAccountTokens(cfg);
      await loadAutomationStatus();
      await loadAutomationHistory();
    } else {
      showMsg('#automation-msg', `Fehler: ${(res.errors||[]).join(', ')}`, 'danger');
    }
  } catch (e) {
    showMsg('#automation-msg', 'Speichern fehlgeschlagen', 'danger');
  }
}

function setAutomationNextRun(mode, value) {
  const el = $(`#auto-${mode}-next`);
  if (!el) return;
  el.textContent = value ? formatTimestamp(value) : '–';
}

async function loadAutomationStatus() {
  try {
    const data = await api('/automation/status');
    const jobs = data.jobs || {};
    automationModes().forEach(mode => {
      const job = jobs[mode] || {};
      setAutomationNextRun(mode, job.next_run || null);
    });
  } catch (e) {
    console.error('Automation status error:', e);
  }
}

function toggleAutomationHistory() {
  const wrap  = $('#automation-history-body-wrap');
  const arrow = $('#automation-history-arrow');
  const header = $('#automation-history-header');
  if (!wrap) return;
  const isOpen = wrap.style.display !== 'none';
  wrap.style.display = isOpen ? 'none' : '';
  arrow.classList.toggle('open', !isOpen);
  header.setAttribute('aria-expanded', String(!isOpen));
  if (!isOpen) loadAutomationHistory();
}

async function loadAutomationHistory() {
  try {
    const data = await api('/automation/history?limit=30');
    const history = data.history || [];
    const tbody = $('#automation-history-body');
    if (!tbody) return;

    if (!history.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="db-empty">Noch keine Automation-Läufe vorhanden</td></tr>';
      return;
    }

    tbody.innerHTML = history.map(item => `
      <tr>
        <td>${esc(item.timestamp || '–')}</td>
        <td>${esc(item.mode || '–')}</td>
        <td>${esc(item.source || '–')}</td>
        <td>${esc(String(item.downloaded_count ?? 0))}</td>
        <td>${esc(String(item.failed_count ?? 0))}</td>
        <td>${esc(item.status || '–')}</td>
      </tr>
    `).join('');
  } catch (e) {
    console.error('Automation history error:', e);
  }
}

async function triggerAutomation(mode) {
  if (!confirm(`Automation-Lauf für '${mode}' jetzt starten?`)) return;

  try {
    const res = await api(`/automation/trigger/${encodeURIComponent(mode)}`, { method: 'POST' });
    if (res.status === 'ok') {
      showMsg('#automation-msg', `Lauf gestartet (${mode})`, 'success');
      loadAutomationStatus();
      setTimeout(loadAutomationHistory, 1500);
    } else {
      showMsg('#automation-msg', res.message || 'Start fehlgeschlagen', 'danger');
    }
  } catch (e) {
    showMsg('#automation-msg', 'Start fehlgeschlagen', 'danger');
  }
}

// ──────────────────────── Serien-Auswahl Modal ────────────────────────

let currentSeriesMode = null;
let currentSeriesType = null;
let allSeries = [];

async function openSeriesSelector(mode, type) {
  currentSeriesMode = mode;
  currentSeriesType = type;
  const modal = $('#series-selector-modal');
  if (modal) {
    // Move modal under body so fixed positioning is always viewport-based.
    if (modal.parentElement !== document.body) {
      document.body.appendChild(modal);
    }
    modal.style.display = 'flex';
    await loadSeriesList();
    const searchInput = $('#series-search');
    if (searchInput) {
      searchInput.value = '';
      searchInput.focus();
      filterSeriesList(); // Suchfeld leeren = alle anzeigen
    }
  }
}

function closeSeriesSelector() {
  const modal = $('#series-selector-modal');
  if (modal) modal.style.display = 'none';
  currentSeriesMode = null;
  currentSeriesType = null;
}

async function loadSeriesList() {
  const seriesList = $('#series-list');
  if (!seriesList) return;

  seriesList.innerHTML = '<div class="series-loading">Lade Serien...</div>';

  try {
    const res = await api('/series');
    allSeries = normalizeSeriesList((res.series || []).map(s => s?.title || ''));

    if (allSeries.length === 0) {
      seriesList.innerHTML = '<div class="series-empty">Keine Serien gefunden</div>';
      return;
    }

    const state = ensureAutomationFilterState(currentSeriesMode || '');
    const selectedList = state[currentSeriesType || 'whitelist'] || [];
    const selectedSet = new Set(selectedList.map(v => String(v || '').trim().toLowerCase()));

    seriesList.innerHTML = allSeries.map((title, idx) => {
      const isChecked = selectedSet.has(String(title).toLowerCase());
      return `
        <div class="series-item">
          <input type="checkbox" id="series-${idx}" data-title="${esc(title)}" ${isChecked ? 'checked' : ''}>
          <label for="series-${idx}">${esc(title)}</label>
        </div>
      `;
    }).join('');
  } catch (e) {
    console.error('Series loading error:', e);
    seriesList.innerHTML = '<div class="series-empty">Fehler beim Laden</div>';
  }
}

function filterSeriesList() {
  // Einträge ein-/ausblenden ohne die Liste neu zu laden → Häkchen bleiben erhalten
  const query = ($('#series-search')?.value || '').toLowerCase().trim();
  $$('#series-list .series-item').forEach(item => {
    const label = item.querySelector('label')?.textContent?.toLowerCase() || '';
    item.style.display = (!query || label.includes(query)) ? '' : 'none';
  });
}

function addSelectedSeriesToFilter() {
  if (!currentSeriesMode || !currentSeriesType) {
    alert('Fehler: Modus oder Typ nicht gesetzt');
    return;
  }

  // Alle Checkboxen lesen (auch aktuell ausgeblendete)
  const checkboxes = $$('#series-list input[type="checkbox"]:checked');
  if (checkboxes.length === 0) {
    alert('Keine Serien ausgewählt');
    return;
  }

  const selectedTitles = Array.from(checkboxes).map(cb => cb.dataset.title).filter(Boolean);
  const addedCount = addAutomationFilterItems(currentSeriesMode, currentSeriesType, selectedTitles);

  closeSeriesSelector();
  showMsg('#automation-msg', `${addedCount} Serie(n) hinzugefügt`, 'success');
}

// ──────────────────────── Hilfsfunktionen ────────────────────────

function esc(str) {
  const div = document.createElement('div');
  div.textContent = str || '';
  return div.innerHTML;
}

function showMsg(sel, text, type) {
  const el = $(sel);
  if (!el) return;
  el.textContent = text;
  el.className = `toast-msg toast-${type}`;
  el.style.display = 'inline-block';
  el.style.animation = 'none';
  el.offsetHeight; // trigger reflow
  el.style.animation = 'fadeIn 0.2s ease-out';
  clearTimeout(el._hideTimer);
  el._hideTimer = setTimeout(() => {
    el.style.opacity = '0';
    el.style.transition = 'opacity 0.3s';
    setTimeout(() => { el.style.display = 'none'; el.style.opacity = ''; el.style.transition = ''; }, 300);
  }, 3500);
}

// ──────────────────────── Upload Drag & Drop ────────────────────────

function initUpload() {
  const area = $('#upload-area');
  const input = $('#file-input');
  if (!area) return;

  area.addEventListener('click', () => input.click());
  area.addEventListener('dragover', e => { e.preventDefault(); area.classList.add('dragover'); });
  area.addEventListener('dragleave', () => area.classList.remove('dragover'));
  area.addEventListener('drop', e => {
    e.preventDefault();
    area.classList.remove('dragover');
    input.files = e.dataTransfer.files;
    uploadTxt();
  });
}

// ──────────────────────── Ordner-Picker ────────────────────────

let _folderPickerTarget = null;  // ID des Input-Feldes
let _folderPickerPath = '';       // Aktueller Pfad im Browser

function openFolderPicker(inputId) {
  _folderPickerTarget = inputId;
  const currentValue = $(`#${inputId}`)?.value || '';
  const overlay = $('#folder-picker-overlay');
  overlay.style.display = 'flex';

  // ESC zum Schließen
  document.addEventListener('keydown', _folderPickerEsc);

  // Starte beim aktuellen Wert oder Root
  browseTo(currentValue || '');
}

function closeFolderPicker() {
  const overlay = $('#folder-picker-overlay');
  overlay.style.display = 'none';
  _folderPickerTarget = null;
  document.removeEventListener('keydown', _folderPickerEsc);
}

function _folderPickerEsc(e) {
  if (e.key === 'Escape') closeFolderPicker();
}

function selectFolder() {
  if (_folderPickerTarget && _folderPickerPath) {
    $(`#${_folderPickerTarget}`).value = _folderPickerPath;
    // Flash-Feedback auf dem Input
    const input = $(`#${_folderPickerTarget}`);
    input.style.borderColor = 'var(--success)';
    input.style.boxShadow = '0 0 0 3px rgba(52,208,88,0.15)';
    setTimeout(() => { input.style.borderColor = ''; input.style.boxShadow = ''; }, 1200);
  }
  closeFolderPicker();
}

async function browseTo(path) {
  const listEl = $('#folder-list');
  listEl.innerHTML = '<li class="folder-empty">Lade...</li>';

  try {
    const data = await api('/browse', {
      method: 'POST',
      body: JSON.stringify({ path }),
    });

    _folderPickerPath = data.path || '';
    $('#folder-current-path').textContent = _folderPickerPath || '(Root)';

    // Breadcrumb rendern
    renderBreadcrumb(data.path, data.parent);

    // Ordnerliste rendern
    if (!data.dirs || !data.dirs.length) {
      listEl.innerHTML = '<li class="folder-empty">Keine Unterordner</li>';
      return;
    }

    let html = '';

    // Elternordner (zurück)
    if (data.parent !== null && data.parent !== undefined) {
      html += `<li class="folder-item" ondblclick="browseTo('${escAttr(data.parent)}')" onclick="this.classList.toggle('selected')">
        <span class="folder-icon">⬆️</span>
        <span class="folder-name">..</span>
      </li>`;
    }

    for (const dir of data.dirs) {
      const icon = dir.is_drive ? '💾' : '📁';
      html += `<li class="folder-item" ondblclick="browseTo('${escAttr(dir.path)}')" onclick="previewFolder('${escAttr(dir.path)}')">
        <span class="folder-icon">${icon}</span>
        <span class="folder-name">${esc(dir.name)}</span>
      </li>`;
    }

    listEl.innerHTML = html;

  } catch (e) {
    listEl.innerHTML = `<li class="folder-empty" style="color:var(--danger)">Fehler: ${esc(e.message || 'Unbekannt')}</li>`;
  }
}

function previewFolder(path) {
  _folderPickerPath = path;
  $('#folder-current-path').textContent = path;
}

function renderBreadcrumb(fullPath, parent) {
  const bc = $('#folder-breadcrumb');
  if (!fullPath) {
    bc.innerHTML = '<span onclick="browseTo(\'\')">🖥️ Computer</span>';
    return;
  }

  // Pfad in Teile zerlegen
  const isWindows = fullPath.includes('\\');
  const sep = isWindows ? '\\' : '/';
  const parts = fullPath.split(/[/\\]/).filter(Boolean);

  let html = `<span onclick="browseTo('')">🖥️</span><span class="sep">/</span>`;
  let accumulated = '';

  for (let i = 0; i < parts.length; i++) {
    if (isWindows) {
      accumulated = i === 0 ? parts[0] + '\\' : accumulated + parts[i] + (i < parts.length - 1 ? '\\' : '');
    } else {
      accumulated += '/' + parts[i];
    }
    const isLast = i === parts.length - 1;
    html += `<span onclick="browseTo('${escAttr(accumulated)}')" style="${isLast ? 'color:var(--text);font-weight:600;' : ''}">${esc(parts[i])}</span>`;
    if (!isLast) html += '<span class="sep">/</span>';
  }

  bc.innerHTML = html;
}

function escAttr(str) {
  return (str || '').replace(/\\/g, '\\\\').replace(/'/g, "\\'");
}

// ──────────────────────── Init ────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  initTabs();
  initUpload();
  initSettingsPills();
  ['#cfg-aw-mode', '#cfg-aw-version'].forEach(sel => {
    $(sel)?.addEventListener('change', e => { e.target.dataset.dirty = '1'; });
  });

  // Auto-Scroll deaktivieren wenn User manuell nach oben scrollt
  const logContainer = $('#log-output-full');
  if (logContainer) {
    let _userScrolling = false;
    logContainer.addEventListener('wheel', () => { _userScrolling = true; });
    logContainer.addEventListener('touchmove', () => { _userScrolling = true; });
    logContainer.addEventListener('scroll', () => {
      if (!_userScrolling) return;
      _userScrolling = false;
      const atBottom = logContainer.scrollHeight - logContainer.scrollTop - logContainer.clientHeight < 40;
      if (!atBottom && _logAutoScroll) {
        _logAutoScroll = false;
        const cb = $('#log-autoscroll');
        if (cb) cb.checked = false;
      }
    });
  }

  startBackgroundPolling();

  // Polling pausieren, wenn die Seite nicht aktiv ist.
  // Das verhindert Request-Stürme während Server-Shutdown.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') {
      stopBackgroundPolling();
    } else {
      startBackgroundPolling();
    }
  });
  window.addEventListener('blur', () => {
    if (!document.hasFocus()) stopBackgroundPolling();
  });
  window.addEventListener('focus', () => {
    startBackgroundPolling();
  });
  window.addEventListener('beforeunload', () => {
    stopBackgroundPolling();
  });

  // Enter-Key für Suche (alle Ergebnisse)
  $('#search-query')?.addEventListener('keydown', e => {
    if (e.key === 'Enter') searchAnime();
  });
  // Live-Suche beim Tippen (max 5)
  $('#search-query')?.addEventListener('input', liveSearch);
  $('#add-url')?.addEventListener('keydown', e => {
    if (e.key === 'Enter') addLink();
  });

  document.addEventListener('click', e => {
    const removeBtn = e.target.closest('.automation-filter-remove');
    if (!removeBtn) return;

    const mode = removeBtn.dataset.mode || '';
    const type = removeBtn.dataset.type || '';
    const title = removeBtn.dataset.title || '';
    if (!mode || !type || !title) return;

    removeAutomationFilterItem(mode, type, title);
  });
});

// ──────────────────────── aniworld-Update ────────────────────────

let _aniworldUpdatePoll = null;

function _fmtDateTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleString('de-DE', { dateStyle: 'short', timeStyle: 'short' });
}

async function loadAniworldVersion() {
  try {
    renderAniworld(await api('/aniworld/version'));
  } catch (e) {
    console.error('aniworld version error:', e);
  }
}

let _aniworldInfo = null;

function _renderAniworldVersionSelect(info) {
  const select = $('#cfg-aw-version');
  if (!select) return;
  // Während der Nutzer etwas auswählt, die Liste nicht neu aufbauen.
  if (document.activeElement === select) return;
  const wanted = select.dataset.dirty ? select.value : (info.version || 'latest');
  const versions = [...(info.versions || [])];
  if (wanted !== 'latest' && !versions.includes(wanted)) versions.unshift(wanted);
  if (info.installed && !versions.includes(info.installed)) versions.push(info.installed);
  select.innerHTML = '';
  const latestOpt = document.createElement('option');
  latestOpt.value = 'latest';
  latestOpt.textContent = info.versions?.length ? `Neueste (latest – ${info.versions[0]})` : 'Neueste (latest)';
  select.appendChild(latestOpt);
  for (const v of versions) {
    const opt = document.createElement('option');
    opt.value = v;
    opt.textContent = v === info.installed ? `${v} (installiert)` : v;
    select.appendChild(opt);
  }
  select.value = wanted;
}

function renderAniworld(info) {
  if (!info) return;
  _aniworldInfo = info;
  const update = info.update || {};
  const running = !!update.running;

  // Hinweis auf der Startseite
  const banner = $('#aw-banner');
  if (banner) {
    if (info.show_hint) {
      const text = $('#aw-banner-text');
      if (info.auto_failed) {
        banner.classList.add('aw-banner-error');
        text.textContent = `⚠️ Automatisches aniworld-Update fehlgeschlagen (installiert: ${info.installed || '?'}). Details in den Einstellungen.`;
      } else {
        banner.classList.remove('aw-banner-error');
        text.textContent = `⬆️ Neue aniworld-Version ${info.latest} verfügbar (installiert: ${info.installed}).`;
      }
      // "Jetzt aktualisieren" nur, wenn die neue Version schon auf PyPI liegt
      $('#aw-banner-update').style.display = info.latest_installable ? '' : 'none';
      if (!info.latest_installable && !info.auto_failed) {
        text.textContent += ' Noch nicht auf PyPI – Installation folgt, sobald sie dort erscheint.';
      }
      banner.style.display = '';
    } else {
      banner.style.display = 'none';
    }
  }

  const installed = $('#aw-installed');
  if (!installed) return;
  const modeSelect = $('#cfg-aw-mode');
  if (modeSelect && !modeSelect.dataset.dirty && document.activeElement !== modeSelect) {
    modeSelect.value = info.mode || 'manual';
  }
  _renderAniworldVersionSelect(info);

  installed.textContent = info.installed || 'nicht gefunden';
  $('#aw-latest').textContent = info.latest || '–';

  const state = $('#aw-state');
  if (info.latest && info.installed) {
    state.style.display = '';
    state.className = 'aw-pill ' + (info.update_available ? 'aw-new' : 'aw-ok');
    state.textContent = info.update_available ? 'Update verfügbar' : 'Aktuell';
  } else {
    state.style.display = 'none';
  }

  const checked = $('#aw-checked');
  if (info.check_error) {
    checked.textContent = `Letzte Prüfung ${_fmtDateTime(info.checked_at)} unvollständig: ${info.check_error}`;
  } else if (info.checked_at) {
    checked.textContent = `Zuletzt geprüft: ${_fmtDateTime(info.checked_at)} (automatisch alle ${info.check_interval_hours} Std.)`;
  } else {
    checked.textContent = 'Noch nicht geprüft.';
  }

  const updBtn = $('#aw-update-btn');
  updBtn.disabled = running;
  updBtn.textContent = running ? '⏳ Installiere …' : '⬆️ Gewählte Version installieren';
  $('#aw-check-btn').disabled = running;

  const msg = $('#aw-message');
  let text = update.message || '';
  if (!text && info.last_update && info.last_update.ok === false) {
    text = `Letztes Update (${_fmtDateTime(info.last_update.at)}) fehlgeschlagen.`;
  }
  if (!running && info.restart_recommended) {
    text = (text ? text + ' ' : '') + 'Neustart von AniLoader empfohlen, damit auch Suche/Titelabfrage die neue Version nutzen.';
  }
  msg.textContent = text;
  msg.style.display = text ? '' : 'none';
  msg.style.color = (update.ok === false || (!update.message && info.last_update?.ok === false)) ? 'var(--danger)' : '';

  const out = $('#aw-output');
  const lines = update.output || [];
  if (lines.length) {
    out.textContent = lines.join('\n');
    out.style.display = '';
    out.scrollTop = out.scrollHeight;
  } else {
    out.style.display = 'none';
  }

  if (running && !_aniworldUpdatePoll) {
    _aniworldUpdatePoll = setInterval(loadAniworldVersion, INTERVAL_ANIWORLD_UPDATE);
  } else if (!running && _aniworldUpdatePoll) {
    clearInterval(_aniworldUpdatePoll);
    _aniworldUpdatePoll = null;
  }
}

async function checkAniworldVersion() {
  const btn = $('#aw-check-btn');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Prüfe …'; }
  try {
    renderAniworld(await api('/aniworld/check', { method: 'POST' }));
  } catch (e) {
    console.error('aniworld check error:', e);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '🔍 Jetzt prüfen'; }
  }
}

async function updateAniworld(version) {
  // Ohne Angabe: die im Auswahlfeld gewählte Version (auch ungespeichert)
  const wanted = version || $('#cfg-aw-version')?.value || 'latest';
  const label = wanted === 'latest' ? 'die neueste Version' : `Version ${wanted}`;
  if (!confirm(`aniworld jetzt auf ${label} setzen?\nWährend der Installation können keine Downloads gestartet werden.`)) return;
  const msg = $('#aw-message');
  try {
    const res = await api('/aniworld/update', { method: 'POST', body: JSON.stringify({ version: wanted }) });
    if (res.status !== 'ok') {
      const text = res.message || 'Update konnte nicht gestartet werden.';
      if (msg) {
        msg.textContent = text;
        msg.style.color = 'var(--danger)';
        msg.style.display = '';
      }
      if (!$('#tab-settings')?.classList.contains('active')) alert(text);
      return;
    }
  } catch (e) {
    console.error('aniworld update error:', e);
  }
  loadAniworldVersion();
}

function openAniworldSettings() {
  const tabBtn = $('.tab-btn[data-tab="tab-settings"]');
  if (tabBtn && !tabBtn.classList.contains('active')) tabBtn.click();
  setTimeout(() => {
    $('.settings-pill[data-settings="settings-system"]')?.click();
    $('#aniworld-card')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }, 200);
}

// Disk Info – periodisch aktualisieren (alle 60s)
function refreshDiskInfo() {
  api('/disk').then(d => {
    const el = $('#disk-info');
    if (!el || d.free_gb === undefined) return;
    const gb = parseFloat(d.free_gb);
    el.textContent = `💾 ${d.free_gb} GB frei`;
    el.style.color = gb < 5 ? 'var(--danger)' : gb < 20 ? 'var(--warning)' : '';
  }).catch(() => {});
}

// ──────────────────────── Export-Funktionen ────────────────────────

function exportDatabase() {
  // Direkter Download der Datenbank-Datei
  const link = document.createElement('a');
  link.href = '/export/database';
  link.download = 'AniLoader.db';
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
}

function exportLinks() {
  // Direkter Download der Links-Datei
  const link = document.createElement('a');
  link.href = '/export/links';
  link.download = 'AniLoader.txt';
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
}
