/* ==========================================================
   NBA 3-2-1 Draft Lottery — front-end
   All lottery rules AND all user data live on the Python backend: every browser
   gets a private profile (a JSON file on the server, found through an HttpOnly
   cookie). This file only renders what the API returns.
   ========================================================== */
'use strict';

/* ── State ─────────────────────────────────────────────── */
let teams = [];              // editable standings: [{ team, conf, wins, order }]
let loser7v8 = {};
let draftHistory = [];       // annotated entries from the server: [{ year, picks, top: [{team, pick, flag}] }]
let view = null;             // latest standings analysis from the server (enriched + pool)
let hasDraw = false;
let years = [];              // this user's draft years, ascending
let activeYear = null;       // the draft year currently open
let tabbing = false;         // true while the user is tabbing through win inputs
let poolReq = 0;             // latest-request-wins guard
let saving = Promise.resolve(); // saves run strictly one after another, so the file never ends up out of order

const $  = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const esc = (v) => String(v).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const drawYear = () => new Date().getFullYear() + 1;

async function api(path, method = 'GET', body) {
  const res = await fetch(path, {
    method,
    credentials: 'same-origin',               // sends the profile cookie
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

/* ── Init / update ─────────────────────────────────────── */
const EMPTY_RESULTS = $('#results-inner').innerHTML;

/** Show one draft year's state (as returned by the server). */
function applyState(state) {
  ++poolReq;                                   // anything still in flight for another year is now stale
  $('#profile-id').textContent = state.user.id;
  years = state.years;
  activeYear = state.active_year;
  teams = state.standings.teams;
  loser7v8 = state.standings.loser_7v8;
  view = state.standings;
  draftHistory = state.history;
  hasDraw = !!state.last_draw;

  document.title = `NBA 3-2-1 Draft Lottery · ${activeYear}`;
  $('#save-banner').classList.remove('visible');
  renderYears();
  renderStandings();
  renderPool();
  renderHistory();
  if (hasDraw) renderResults(state.last_draw.results, state.last_draw.year);
  else $('#results-inner').innerHTML = EMPTY_RESULTS;
  $('#sim-label').textContent = hasDraw ? 'Run Again' : 'Run Lottery';
}

async function init() {
  try { applyState(await api('/api/state')); }
  catch (err) { showPoolError(err); }
}

async function resetToDefaults() {
  const id = ++poolReq;
  const year = activeYear;
  try {
    await saving;
    const data = await api(`/api/years/${year}/standings`, 'DELETE');
    if (id !== poolReq) return;
    teams = data.teams; loser7v8 = data.loser_7v8; view = data;
    renderStandings(); renderPool();
  } catch (err) { showPoolError(err); }
}

/** Save this year's standings (the server stores them in the user's file) and get the fresh pool back. */
function update() {
  const id = ++poolReq;
  const year = activeYear;
  const snapshot = JSON.parse(JSON.stringify({ teams, loser_7v8: loser7v8 }));
  saving = saving
    .then(() => api(`/api/years/${year}/standings`, 'PUT', snapshot))
    .then((data) => {
      if (id !== poolReq) return;
      view = data;
      loser7v8 = data.loser_7v8;              // the server resolves a stale 7v8 pick
      renderStandings();
      renderPool();
    })
    .catch((err) => { if (id === poolReq) showPoolError(err); });
  return saving;
}

/* ── Draft years ───────────────────────────────────────── */
function renderYears() {
  $('#year-select').innerHTML = years.map((y) => `<option value="${y}" ${y === activeYear ? 'selected' : ''}>${y}</option>`).join('');
  const i = years.indexOf(activeYear);
  $('#yr-prev').disabled = i <= 0;
  $('#yr-next').disabled = i >= years.length - 1;
  $('#yr-del').disabled = years.length <= 1;
}

/** Open a draft year (creating it if new). Pending saves finish first so nothing lands on the wrong year. */
async function openYear(year) {
  if (year === activeYear && years.includes(year)) return true;
  try {
    await saving;
    applyState(await api('/api/active-year', 'PUT', { year }));
    return true;
  } catch (err) {
    console.error(err);
    alert(err.message);
    renderYears();                             // snap the dropdown back
    return false;
  }
}

$('#year-select').addEventListener('change', (e) => openYear(+e.target.value));
$('#yr-prev').addEventListener('click', () => openYear(years[years.indexOf(activeYear) - 1]));
$('#yr-next').addEventListener('click', () => openYear(years[years.indexOf(activeYear) + 1]));

$('#yr-del').addEventListener('click', async () => {
  if (years.length <= 1) return;
  if (!confirm(`Remove the ${activeYear} draft? Its standings and draw are deleted. History is kept.`)) return;
  try {
    await saving;
    applyState(await api(`/api/years/${activeYear}`, 'DELETE'));
  } catch (err) { console.error(err); alert(err.message); }
});

const yearOverlay = $('#year-overlay');
function openYearModal() {
  $('#year-input').value = Math.min(2099, Math.max(...years) + 1);
  yearOverlay.classList.add('open');
  $('#year-input').focus();
  $('#year-input').select();
}
const closeYearModal = () => yearOverlay.classList.remove('open');

async function submitYearModal() {
  const year = +$('#year-input').value;
  if (!Number.isInteger(year) || year < 2000 || year > 2099) return alert('Enter a valid year (2000–2099).');
  if (await openYear(year)) closeYearModal();
}
$('#yr-add').addEventListener('click', openYearModal);
$('#year-x').addEventListener('click', closeYearModal);
$('#year-cancel').addEventListener('click', closeYearModal);
$('#year-submit').addEventListener('click', submitYearModal);
yearOverlay.addEventListener('click', (e) => { if (e.target === yearOverlay) closeYearModal(); });
$('#year-input').addEventListener('keydown', (e) => { if (e.key === 'Enter') submitYearModal(); });

function showPoolError(err) {
  console.error(err);
  $('#pool-meta').textContent = err.message;
}

/* ── Tabs ──────────────────────────────────────────────── */
function switchTab(id) {
  $$('.tab').forEach((b) => {
    const on = b.dataset.tab === id;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', on);
  });
  $$('.panel').forEach((p) => p.classList.toggle('active', p.id === 'tab-' + id));
  $('.main-scroll').scrollTop = 0;
}

/* ── Badges ────────────────────────────────────────────── */
const badgeKey = (e) => (e.status === 'lottery' ? (e.zone === 'relegation' ? 'rel' : 'mid') : e.status);
const BADGES = {
  playoff:          ['',             'tag-mute', 'Playoff'],
  playin_winner:    ['z-winner',     'tag-mute', 'Play-in ✓'],
  playin_7_8_loser: ['z-playin',     'tag-ink',  '7v8 loser · 1'],
  playin_9_10:      ['z-playin',     'tag-ink',  'Play-in · 2'],
  mid:              ['z-mid',        'tag-blue', 'Lottery · 3'],
  rel:              ['z-relegation', 'tag-red',  'Relegation · 2'],
};

/* ── Standings (rendered from the backend's seeded list) ── */
function renderStandings() {
  const parts = [];

  for (const conf of ['E', 'W']) {
    const ranked = view.enriched.filter((t) => t.conf === conf).sort((a, b) => a.seed - b.seed);
    parts.push(`<div class="conf-head conf-${conf}"><span class="conf-dot"></span>
      <span class="conf-label">${conf === 'E' ? 'Eastern' : 'Western'}</span><div class="conf-rule"></div></div>`);

    const opts = ranked.filter((t) => t.seed === 7 || t.seed === 8).map((t) =>
      `<option value="${esc(t.team)}" ${loser7v8[conf] === t.team ? 'selected' : ''}>${esc(t.team)}</option>`).join('');
    if (opts) {
      parts.push(`<div class="loser-wrap"><span>7v8 play-in loser</span>
        <select class="loser-sel" data-conf="${conf}" aria-label="${conf === 'E' ? 'Eastern' : 'Western'} 7v8 play-in loser">${opts}</select></div>`);
    }

    const groups = [];                      // consecutive equal-win teams
    for (const t of ranked) {
      const last = groups[groups.length - 1];
      if (last && last[0].wins === t.wins) last.push(t); else groups.push([t]);
    }
    for (const g of groups) {
      if (g.length > 1) {
        parts.push(`<div class="tie-group"><div class="tie-banner">Tied at ${g[0].wins}W <span>drag or use arrows · top = better seed</span></div>`);
        g.forEach((t, i) => parts.push(teamRow(t, true, i, g.length)));
        parts.push('</div>');
      } else {
        parts.push(teamRow(g[0], false));
      }
    }
  }
  standings.innerHTML = parts.join('');
}

function teamRow(t, tied, idx = 0, len = 0) {
  const b = BADGES[badgeKey(t)];
  const name = esc(t.team);
  const mv = tied ? `<span class="mv">
      <button type="button" data-move="-1" data-team="${name}" aria-label="Move ${name} up" ${idx === 0 ? 'disabled' : ''}>▲</button>
      <button type="button" data-move="1" data-team="${name}" aria-label="Move ${name} down" ${idx === len - 1 ? 'disabled' : ''}>▼</button></span>` : '';
  return `<div class="team-row ${b[0]}${tied ? ' draggable' : ''}" ${tied ? 'draggable="true"' : ''} data-team="${name}">
    ${mv}
    <span class="tr-rank">${t.seed}</span>
    <span class="tr-name" title="${name}">${name}</span>
    <div class="tr-wins">
      <input class="wins-input" type="number" inputmode="numeric" min="0" max="82" value="${t.wins}" data-team="${name}" aria-label="${name} wins">
      <span class="tr-wins-label">W</span>
    </div>
    <span class="tr-losses">${82 - t.wins}L</span>
    <div><span class="tag ${b[1]}">${b[2]}</span></div>
  </div>`;
}

/* ── Standings events (delegated) ──────────────────────── */
const standings = $('#standings-body');
const teamByName = (name) => teams.find((x) => x.team === name);

standings.addEventListener('keydown', (e) => {
  if (!e.target.matches('.wins-input')) return;
  if (e.key === 'Enter') e.target.blur();
  tabbing = e.key === 'Tab' && !e.shiftKey;
});

standings.addEventListener('change', async (e) => {
  if (e.target.matches('.wins-input')) {
    const t = teamByName(e.target.dataset.team);
    if (!t) return;
    // remember where Tab was heading: the re-render replaces every input
    const inputs = $$('.wins-input', standings);
    const next = tabbing ? inputs[inputs.indexOf(e.target) + 1]?.dataset.team : null;
    tabbing = false;
    t.wins = Math.max(0, Math.min(82, Math.round(+e.target.value) || 0));
    await update();
    if (next && document.activeElement === document.body) {
      $$('.wins-input', standings).find((i) => i.dataset.team === next)?.focus();
    }
  } else if (e.target.matches('.loser-sel')) {
    loser7v8[e.target.dataset.conf] = e.target.value;
    update();
  }
});

function applyGroupOrder(names) {
  names.forEach((name, i) => { const t = teamByName(name); if (t) t.order = i; });
  update();
}

standings.addEventListener('click', (e) => {
  const btn = e.target.closest('[data-move]');
  if (!btn || btn.disabled) return;
  const names = $$('.team-row', btn.closest('.tie-group')).map((r) => r.dataset.team);
  const i = names.indexOf(btn.dataset.team);
  const j = i + +btn.dataset.move;
  if (j < 0 || j >= names.length) return;
  [names[i], names[j]] = [names[j], names[i]];
  applyGroupOrder(names);
});

let dragSrc = null;
const clearDragOver = () => $$('.drag-over', standings).forEach((r) => r.classList.remove('drag-over'));

standings.addEventListener('dragstart', (e) => {
  const row = e.target.closest('.team-row.draggable'); if (!row) return;
  dragSrc = row; row.classList.add('dragging');
  e.dataTransfer.effectAllowed = 'move';
  e.dataTransfer.setData('text/plain', row.dataset.team);
});
standings.addEventListener('dragend', () => { dragSrc?.classList.remove('dragging'); dragSrc = null; clearDragOver(); });
standings.addEventListener('dragover', (e) => {
  const row = e.target.closest('.team-row.draggable');
  if (!row || !dragSrc || row === dragSrc || row.closest('.tie-group') !== dragSrc.closest('.tie-group')) return;
  e.preventDefault(); e.dataTransfer.dropEffect = 'move';
  if (!row.classList.contains('drag-over')) { clearDragOver(); row.classList.add('drag-over'); }
});
standings.addEventListener('drop', (e) => {
  const row = e.target.closest('.team-row.draggable');
  if (!row || !dragSrc || row === dragSrc) return;
  const group = dragSrc.closest('.tie-group');
  if (row.closest('.tie-group') !== group) return;
  e.preventDefault();
  const names = $$('.team-row', group).map((r) => r.dataset.team);
  names.splice(names.indexOf(dragSrc.dataset.team), 1);
  names.splice(names.indexOf(row.dataset.team), 0, dragSrc.dataset.team);
  applyGroupOrder(names);
});

$('#btn-reset').addEventListener('click', resetToDefaults);

/* ── Pool ──────────────────────────────────────────────── */
const ZONES = {
  mid:        { label: 'Mid · 3 balls',        head: 'zh-mid',        c: 'c-mid',        tag: 'tag-blue', short: 'Mid' },
  relegation: { label: 'Relegation · 2 balls', head: 'zh-relegation', c: 'c-relegation', tag: 'tag-red',  short: 'Relegation' },
  playin:     { label: 'Play-in · 1–2 balls',  head: 'zh-playin',     c: 'c-playin',     tag: 'tag-ink',  short: 'Play-in' },
};

function renderPool() {
  const { pool, total_balls: total } = view;
  const parts = [];
  for (const zone of ['relegation', 'mid', 'playin']) {
    const grp = pool.filter((t) => t.zone === zone).sort((a, b) => b.balls - a.balls || a.wins - b.wins);
    if (!grp.length) continue;
    const z = ZONES[zone];
    parts.push(`<div class="zone-group"><div class="zone-head ${z.head}">${z.label}</div>`);
    grp.forEach((t, i) => parts.push(`<div class="odds-row ${z.c}">
        <span class="odds-i">${i + 1}</span>
        <span class="odds-name" style="color:var(--ink)">${esc(t.team)}</span>
        <span class="odds-wins">${t.wins}W</span>
        <span class="balls" aria-label="${t.balls} balls">${'<i class="ball"></i>'.repeat(t.balls)}</span>
        <div class="odds-bar-wrap"><div class="odds-bar" style="width:${(t.balls / 3 * 100).toFixed(0)}%"></div></div>
        <span class="odds-pct">${t.odds.toFixed(1)}%</span>
      </div>`));
    parts.push('</div>');
  }
  $('#pool-meta').innerHTML = `<strong>${pool.length}</strong> teams · ${total} balls`;
  $('#odds-list').innerHTML = parts.join('');
}

/* ── Lottery ───────────────────────────────────────────── */
const simBtn = $('#sim-btn');

function renderResults(results, year) {
  const head = `<div class="results-head"><span>${year} Draft</span><span>${results.length} picks</span></div>`;
  $('#results-inner').innerHTML = head + results.map((r, i) => {
    const z = ZONES[r.zone] || ZONES.playin;
    const c = r.constraint || {};
    const cls = r.pick === 1 ? 'first top' : r.pick <= 5 ? 'top' : '';
    const note = c.blocked ? `<div class="pick-note block">⛔ ${esc(c.reason)}</div>`
               : c.warning ? `<div class="pick-note warn">⚠ ${esc(c.warning)}</div>` : '';
    return `<div class="pick ${cls}" style="--i:${i}">
      <div class="pick-n">${r.pick}</div>
      <div>
        <div class="pick-label">Pick</div>
        <div class="pick-team">${esc(r.team)}</div>
        <div class="pick-sub">${r.conf === 'E' ? 'East' : 'West'} · ${r.wins}W · ${r.balls} ball${r.balls !== 1 ? 's' : ''}</div>
      </div>
      <span class="tag ${z.tag}">${z.short}</span>
      ${note}
    </div>`;
  }).join('');
}

async function runLottery() {
  const year = activeYear;
  simBtn.disabled = true;
  $('#sim-label').textContent = 'Drawing…';
  switchTab('results');
  const wrap = $('#results-inner');
  wrap.innerHTML = `<div class="drawing"><div class="dots"><i></i><i></i><i></i></div><div class="empty-sub">Drawing balls…</div></div>`;

  try {
    await saving;                              // the draw uses the standings saved on the server
    const [{ results }] = await Promise.all([
      api(`/api/years/${year}/lottery`, 'POST'),
      sleep(700),                              // short suspense beat
    ]);
    if (year !== activeYear) return;           // the user moved to another draft year meanwhile
    hasDraw = true;
    renderResults(results, year);
    $('#save-text').textContent = `Save the ${year} draw to history?`;
    $('#save-banner').classList.add('visible');
  } catch (err) {
    console.error(err);
    if (year === activeYear) wrap.innerHTML = `<div class="empty"><div class="empty-title">Something went wrong</div><div class="empty-sub">${esc(err.message)}</div></div>`;
  } finally {
    simBtn.disabled = false;
    if (year === activeYear) $('#sim-label').textContent = hasDraw ? 'Run Again' : 'Run Lottery';
  }
}
simBtn.addEventListener('click', runLottery);
$$('.tab').forEach((b) => b.addEventListener('click', () => switchTab(b.dataset.tab)));

/* ── History (stored in the user's file; the server flags every pick) ── */
const EMPTY_HISTORY = `<div class="empty"><div class="empty-num" style="font-size:90px">0</div>
  <div class="empty-title">No history</div>
  <div class="empty-sub">Run a lottery or add a past year to start tracking the rules.</div></div>`;

function renderHistory() {
  $('#history-body').innerHTML = !draftHistory.length ? EMPTY_HISTORY : draftHistory.map((entry) => {
    const rows = entry.top.map((r) => {
      const flag = r.flag === 'blocked' ? '<span class="tag tag-solid-red">Blocked</span>'
                 : r.flag === 'watch' ? '<span class="tag tag-blue">Watch</span>' : '';
      return `<div class="h-row"><span class="h-num">${r.pick}</span><span>${esc(r.team)}</span>${flag}</div>`;
    }).join('');
    return `<div class="h-entry"><div class="h-head"><span class="h-year">${entry.year} Draft</span>
      <button class="h-del" type="button" data-del="${entry.year}" aria-label="Remove ${entry.year}">✕</button></div>${rows}</div>`;
  }).join('');
}

async function changeHistory(path, method, body) {
  try {
    draftHistory = (await api(path, method, body)).history;
    renderHistory();
    return true;
  } catch (err) {
    console.error(err);
    alert(err.message);
    return false;
  }
}

$('#btn-save').addEventListener('click', async () => {
  if (await changeHistory(`/api/years/${activeYear}/save-draw`, 'POST')) $('#save-banner').classList.remove('visible');
});
$('#btn-dismiss').addEventListener('click', () => $('#save-banner').classList.remove('visible'));

$('#history-body').addEventListener('click', (e) => {
  const del = e.target.closest('[data-del]');
  if (del) changeHistory(`/api/history/${+del.dataset.del}`, 'DELETE');
});

/* ── Export / import (the profile as a .json file) ──────── */
const toastEl = $('#toast');
let toastTimer;
function toast(msg) {
  toastEl.textContent = msg;
  toastEl.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastEl.classList.remove('show'), 4500);
}

$('#btn-export').addEventListener('click', async (e) => {
  e.preventDefault();
  await saving;                                // make sure the latest edit is on the server before it's exported
  window.location.assign('/api/export');       // the server answers with an attachment, so the page stays put
});

const importOverlay = $('#import-overlay');
const IMPORT_MAX_BYTES = 1024 * 1024;
let importData = null;
let previewReq = 0;
const importMode = () => $('input[name="import-mode"]:checked').value;
const list = (ys) => (ys.length ? ys.join(', ') : 'none');

function setImportError(msg) {
  $('#import-error').textContent = msg || '';
  if (msg) { $('#import-summary').hidden = true; $('#import-submit').disabled = true; }
}

function openImportModal() {
  importData = null;
  $('#import-file').value = '';
  $('#import-summary').hidden = true;
  $('input[name="import-mode"][value="merge"]').checked = true;
  setImportError('');
  $('#import-submit').disabled = true;
  importOverlay.classList.add('open');
  $('#import-file').focus();
}
const closeImportModal = () => importOverlay.classList.remove('open');

/** Ask the server to validate the file and say what would change. Nothing is saved yet. */
async function previewImport() {
  if (!importData) return;
  const id = ++previewReq;
  const mode = importMode();
  $('#import-submit').disabled = true;
  setImportError('');
  try {
    const { summary: s } = await api('/api/import', 'POST', { mode, data: importData, dry_run: true });
    if (id !== previewReq) return;
    const affected = s.affects.draft_years.length || s.affects.history_years.length;
    const warn = !affected ? '' : mode === 'replace'
      ? `Everything you have now will be removed (draft years: ${esc(list(s.affects.draft_years))}; history: ${esc(list(s.affects.history_years))}).`
      : `These will be overwritten by the file (draft years: ${esc(list(s.affects.draft_years))}; history: ${esc(list(s.affects.history_years))}).`;
    const box = $('#import-summary');
    box.innerHTML = `<dl>
      <dt>Draft years in the file</dt><dd>${esc(list(s.draft_years))}</dd>
      <dt>Saved draws</dt><dd>${esc(list(s.draws))}</dd>
      <dt>History</dt><dd>${esc(list(s.history_years))}</dd></dl>${warn ? `<div class="import-warn">${warn}</div>` : ''}`;
    box.hidden = false;
    $('#import-submit').disabled = false;
  } catch (err) {
    if (id === previewReq) setImportError(err.message);
  }
}

$('#import-file').addEventListener('change', async (e) => {
  const file = e.target.files[0];
  importData = null;
  previewReq++;
  setImportError('');
  $('#import-summary').hidden = true;
  $('#import-submit').disabled = true;
  if (!file) return;
  if (file.size > IMPORT_MAX_BYTES) return setImportError('That file is too large (1 MB maximum).');
  try { importData = JSON.parse(await file.text()); }
  catch { return setImportError("That file isn't valid JSON."); }
  previewImport();
});
$$('input[name="import-mode"]').forEach((r) => r.addEventListener('change', previewImport));

async function submitImport() {
  if (!importData || $('#import-submit').disabled) return;
  const mode = importMode();
  if (mode === 'replace' && !confirm('Replace ALL your current data with this file? This cannot be undone.')) return;
  $('#import-submit').disabled = true;
  try {
    await saving;                              // don't let a pending edit land on top of the import
    const state = await api('/api/import', 'POST', { mode, data: importData });
    applyState(state);
    closeImportModal();
    const n = state.imported;
    toast(`Imported ${n.draft_years.length} draft year${n.draft_years.length === 1 ? '' : 's'} and ${n.history_years.length} history year${n.history_years.length === 1 ? '' : 's'}.`);
  } catch (err) {
    setImportError(err.message);
  }
}
$('#btn-import').addEventListener('click', openImportModal);
$('#import-x').addEventListener('click', closeImportModal);
$('#import-cancel').addEventListener('click', closeImportModal);
$('#import-submit').addEventListener('click', submitImport);
importOverlay.addEventListener('click', (e) => { if (e.target === importOverlay) closeImportModal(); });

/* ── Modal ─────────────────────────────────────────────── */
const overlay = $('#modal-overlay');

function openModal() {
  const opts = ['—', ...teams.map((t) => t.team)].map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join('');
  $('#modal-picks').innerHTML = [1, 2, 3, 4, 5, 6].map((p) =>
    `<div class="modal-pick"><span>${p}</span><select class="modal-sel" id="modal-pick-${p}" aria-label="Pick ${p}">${opts}</select></div>`).join('');
  $('#modal-year').value = activeYear - 1;
  overlay.classList.add('open');
  $('#modal-year').focus();
}
const closeModal = () => overlay.classList.remove('open');

async function submitModal() {
  const year = +$('#modal-year').value;
  if (!Number.isInteger(year) || year < 2000 || year > 2099) return alert('Enter a valid year (2000–2099).');
  const picks = {};
  for (let p = 1; p <= 6; p++) {
    const v = $('#modal-pick-' + p).value;
    if (v && v !== '—') {
      if (picks[v]) return alert(`${v} is selected more than once.`);
      picks[v] = p;
    }
  }
  if (!Object.keys(picks).length) return alert('Enter at least one pick.');
  if (await changeHistory(`/api/history/${year}`, 'PUT', { picks })) closeModal();
}

$('#btn-add-year').addEventListener('click', openModal);
$('#modal-x').addEventListener('click', closeModal);
$('#modal-cancel').addEventListener('click', closeModal);
$('#modal-submit').addEventListener('click', submitModal);
overlay.addEventListener('click', (e) => { if (e.target === overlay) closeModal(); });
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') { closeModal(); closeYearModal(); closeImportModal(); } });

/* ── Go ────────────────────────────────────────────────── */
init();
