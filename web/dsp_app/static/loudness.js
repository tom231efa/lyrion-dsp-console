/* The tab of the loudness scan: what it does at the moment, what the library holds, when it begins by itself and what it could not
 * measure. Its settings belong to the server and not to a preset, so they take effect at once. */

let LOUDNESS = null; // the last answer
let LOUDNESS_ASKS = 0, LOUDNESS_TIMER = null;
let SCAN_PLANS = 0, SCAN_PLANS_KEPT = 0, SCAN_PLAN_KEPT = Promise.resolve(); // changes of the schedule, and those that the server has answered

const isScanOpen = () => !document.hidden && Boolean(document.getElementById('pane-scan')?.classList.contains('active'));

/* Asks how things are, and again for as long as somebody looks. */
async function followLoudness() {
  clearTimeout(LOUDNESS_TIMER);
  if (!isScanOpen()) return;
  const ask = ++LOUDNESS_ASKS, kept = SCAN_PLANS_KEPT;
  let told = null;
  try {
    const r = await fetch(API('api/lufs/status'), { cache: 'no-store' });
    if (r.ok) told = await r.json();
  } catch (_) {}
  if (ask !== LOUDNESS_ASKS) return;
  if (told && typeof told === 'object') {
    if (told.cache?.error && LOUDNESS) told.cache = LOUDNESS.cache; // it is being written
    if (kept !== SCAN_PLANS && LOUDNESS) told.schedule = LOUDNESS.schedule; // which the server may not have known yet
    LOUDNESS = told;
    renderLoudness();
  }
  LOUDNESS_TIMER = setTimeout(followLoudness, LOUDNESS?.active ? 2000 : 15000);
}

async function askScanner(what, body = {}) {
  let message = '';
  try {
    const r = await fetch(API(`api/lufs/${what}`), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const told = await r.json().catch(() => ({}));
    if (r.ok && told.ok) return told;
    message = told.message || `HTTP ${r.status}`;
  } catch (e) {
    message = e?.message || String(e);
  }
  toast(message, true);
  return null;
}

async function startLoudnessScan(scope, force) {
  if (force && !confirm(tr('Scan the whole library again?'))) return;
  if (await askScanner('scan', { scope, force })) toast(tr('The scan has started'));
  followLoudness();
}

async function stopLoudnessScan() {
  if (await askScanner('stop')) toast(tr('The scan was stopped'));
  followLoudness();
}

async function forgetLoudness() {
  const n = LOUDNESS?.cache?.missing || 0;
  if (!confirm(tr('Clear the results for {n} tracks that are not in the library? Tracks on an offline share will have to be scanned again', { n }))) return;
  if (await askScanner('forget')) toast(tr('The results were cleared'));
  followLoudness();
}

function setScanPlan(key, value) {
  const was = LOUDNESS?.schedule;
  if (!was || value === '' || was[key] === value) return;
  const plan = LOUDNESS.schedule = { ...was, [key]: value }, change = ++SCAN_PLANS;
  renderScanPlan();
  const typed = key === 'time' && new Promise(done => setTimeout(done, 900)); // or it is still being typed
  SCAN_PLAN_KEPT = SCAN_PLAN_KEPT.then(async () => {
    await typed;
    if (change !== SCAN_PLANS) return; // the next change holds this one
    if (await askScanner('schedule', plan)) toast(tr('The schedule was saved'));
    SCAN_PLANS_KEPT = change;
    followLoudness();
  });
}

/* ---------- What is shown ---------- */
/* Times come as the clock of the server shows them, whatever that of the reader says. */
function scanTime(at, clock) {
  const day = text => Date.parse(`${text.slice(0, 10)}T00:00Z`) / 864e5, away = day(at) - day(clock), time = at.slice(11, 16);
  const near = { '-1': tr('Yesterday {time}', { time }), 0: tr('Today {time}', { time }), 1: tr('Tomorrow {time}', { time }) }[away];
  if (near) return near;
  return `${new Intl.DateTimeFormat(document.documentElement.lang || 'en', { month: 'short', day: 'numeric', timeZone: 'UTC' }).format(new Date(`${at.slice(0, 10)}T00:00Z`))} ${time}`;
}

function scanLength(sec) {
  if (sec < 60) return tr('{n} s', { n: Math.max(1, Math.round(sec)) });
  const min = Math.round(sec / 60), hours = Math.floor(min / 60);
  return [hours && tr('{n} h', { n: hours }), (min % 60 || !hours) && tr('{n} min', { n: min % 60 })].filter(Boolean).join(' ');
}

const scanReason = why => ({
  changed: tr('Changed during the scan'), unreadable: tr('Not readable'), broken: tr('Damaged or unknown format'), timeout: tr('Took too long'),
}[why] || tr('Not measurable'));

const scanFileHtml = path => {
  const at = path.lastIndexOf('/');
  return `<div class="scan-file"><span>${esc(path.slice(at + 1))}</span>${at > 0 ? `<span class="scan-folder">${esc(path.slice(0, at))}</span>` : ''}</div>`;
};

/* While it looks for music, what it has done by then says nothing about the whole. */
const isMeasuring = st => Boolean(st.active) && st.state !== 'discovering' && Number(st.tracks?.queued) > 0;

function loudnessFacts(st) {
  const n = key => Number(st.tracks?.[key] || 0), cache = st.cache || {}, last = st.last, facts = [];
  const count = (label, value, kind, full) => `<span>${label}${badge(value, kind, full)}</span>`;
  const lufs = val => val.toFixed(1).replace('-', '−');
  if (isMeasuring(st)) {
    const failed = n('done') - n('measured');
    const left = typeof st.eta_sec === 'number' ? tr('about {time} left', { time: scanLength(st.eta_sec) }) : '';
    facts.push([tr('Progress'), `<span class="badge-list"><span>${esc([`${n('done')} / ${n('queued')}`, left].filter(Boolean).join(' · '))}</span>${failed > 0 ? count(tr('Failed'), failed, 'warn') : ''}</span>`]);
  }
  if (st.active && st.current?.length) facts.push([tr('Being measured'), st.current.map(scanFileHtml).join('')]);
  const library = [count(tr('Tracks'), cache.tracks || 0, cache.tracks ? 'ok' : ''), count(tr('Albums'), cache.albums || 0, cache.albums ? 'ok' : '')];
  if (typeof cache.median_lufs === 'number') {
    library.push(count(tr('Median'), `${lufs(cache.median_lufs)} LUFS`, '', tr('From {low} to {high} LUFS', { low: lufs(cache.range_lufs[0]), high: lufs(cache.range_lufs[1]) })));
  }
  if (cache.missing > 0) {
    library.push(count(tr('Not in the library'), cache.missing, 'warn', tr('Scanned earlier, but the files cannot be found at the moment')));
    library.push(`<button type="button" class="btn btn-sm btn-ghost" data-action="scan-forget" ${st.active ? 'disabled' : ''}>${tr('Clear')}</button>`);
  }
  facts.push([tr('Library'), `<span class="badge-list">${library.join('')}</span>`]);
  if (last) {
    const cut = last.error === 'interrupted', known = { interrupted: tr('Interrupted'), root_unavailable: tr('Music folder unavailable') }[last.error];
    const how = last.state === 'stopped' ? [badge(tr('Stopped'))] : last.state === 'failed' ? [badge(known || tr('Failed'), 'warn', known ? '' : last.error)] : [];
    if (last.measured > 0) how.push(count(last.force ? tr('Scanned') : tr('New'), last.measured, 'ok'));
    if (last.failed > 0) how.push(count(tr('Failed'), last.failed, 'warn'));
    const time = scanTime(last.started, st.clock), when = cut ? time : tr('{time} · took {length}', { time, length: scanLength(last.seconds) }); // until when it ran is not known
    facts.push([tr('Last scan'), `<span class="badge-list"><span>${esc(when)}</span>${how.join('')}</span>`]);
  } else if (!st.active && !cache.tracks) {
    facts.push([tr('Last scan'), tr('None yet')]);
  }
  const plan = st.schedule || {};
  const next = st.next ? scanTime(st.next, st.clock) : st.waiting_for_use ? tr('Once a preset has Track loudness alignment on') : plan.after_update ? tr('After the next library update') : tr('Manual only');
  facts.push([tr('Next scan'), esc(next)]);
  return facts;
}

function renderLoudness() {
  const st = LOUDNESS;
  if (!st) return;
  const { done = 0, queued = 0, failed: bad = 0 } = st.tracks || {}, part = isMeasuring(st) ? done / queued : null;
  setBadge(document.getElementById('scan-state'), !st.active ? '' : part === null ? tr('Looking for music') : `${Math.floor(part * 100)}%`, 'ok');
  document.getElementById('scan-bar').hidden = part === null;
  document.getElementById('scan-bar-fill').style.width = `${((part || 0) * 100).toFixed(1)}%`;
  document.querySelectorAll('#scan-actions [data-action]').forEach(el => {
    el.hidden = (el.dataset.action === 'scan-stop') !== Boolean(st.active);
  });
  const facts = document.getElementById('scan-facts'), focusKey = focusKeyWithin(facts);
  liveSetHtml('scan-facts', loudnessFacts(st).map(([name, value]) => `<div><dt>${name}</dt><dd>${value}</dd></div>`).join(''));
  restoreFocusWithin(facts, focusKey);
  renderScanPlan();
  const failed = st.failures || [], all = Math.max(failed.length, (st.active ? bad : st.last?.failed) || 0);
  liveSetHtml('scan-failures', !failed.length ? '' : `
    <h2 class="section-title">${tr('Tracks that could not be measured')} ${badge(all, 'warn')}</h2>
    <ol class="scan-list">${failed.map(f => `<li>${scanFileHtml(f.path)}${badge(scanReason(f.reason))}</li>`).join('')}</ol>
    ${all > failed.length ? `<p class="scan-folder">${tr('Only the first {n} are listed', { n: failed.length })}</p>` : ''}`);
}

function renderScanPlan() {
  const plan = LOUDNESS?.schedule, box = document.getElementById('scan-plan');
  if (!plan || !box) return;
  const day = n => new Intl.DateTimeFormat(document.documentElement.lang || 'en', { weekday: 'long', timeZone: 'UTC' }).format(new Date(Date.UTC(2024, 0, 1 + n))); // a Monday
  const list = (key, label, choices) => `<select aria-label="${label}" data-change="scan-plan" data-key="${key}">${optionsHtml(choices, plan[key])}</select>`;
  const html = `
    <h2 class="section-title">${tr('Automatic scans')}</h2>
    <div class="fx-opt-row">
      <span>${tr('After library updates')}</span>
      <label class="switch"><input type="checkbox" aria-label="${tr('After library updates')}" data-change="scan-plan" data-key="after_update" ${plan.after_update ? 'checked' : ''}><span class="slider"></span></label>
    </div>
    <div class="fx-opt-row">
      <span>${tr('Schedule')}</span>
      ${list('repeat', tr('Schedule'), [['off', tr('Off')], ['12h', tr('Every 12 hours')], ['day', tr('Every day')], ['week', tr('Every week')]])}
      ${plan.repeat === 'week' ? list('weekday', tr('Day'), Array.from({ length: 7 }, (_, n) => [n, day(n)])) : ''}
      ${['day', 'week'].includes(plan.repeat) ? `<input type="time" required aria-label="${tr('Time')}" data-change="scan-plan" data-input="scan-plan" data-key="time">` : ''}
    </div>
    <div class="fx-opt-row">
      <span>${tr('Tracks at the same time')}</span>
      ${list('parallel', tr('Tracks at the same time'), [1, 2, 4].map(n => [n, n]))}
    </div>`;
  const anew = box.dataset.shown !== html;
  if (anew) {
    const focusKey = focusKeyWithin(box);
    box.innerHTML = box.dataset.shown = html;
    restoreFocusWithin(box, focusKey);
  }
  const time = box.querySelector('[data-key="time"]');
  if (time && (anew || time !== document.activeElement)) time.value = plan.time; // one that is being typed is left alone
}

/* From one of the fields above. A time that is not complete counts for nothing. */
function takeScanPlan(el) {
  const key = el.dataset.key;
  setScanPlan(key, el.type === 'checkbox' ? el.checked : ['weekday', 'parallel'].includes(key) ? Number(el.value) : el.value);
}

document.addEventListener('visibilitychange', followLoudness);
