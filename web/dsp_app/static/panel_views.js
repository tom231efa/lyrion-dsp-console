/* Preset list, effect rack, monitor sections, and device binding view rendering. */

/* Full re-renders replace the DOM under the pointer and the caret. While a press is under way, a text field is
 * committing, or a draft is being typed, renders are queued and run once the browser has settled target and focus. */
const isTextField = el => Boolean(el && el.matches && el.matches('.tab-pane :is(input[type=text], input[type=number], textarea)'));
const RENDER_QUEUE = new Set();
let PRESSED_EL = null;
let TYPING_EL = null;
let CLICKED_EL = null; // Safari does not focus what is clicked
let TEXT_COMMITTING = false;
let RENDER_FLUSHING = false;

function isRenderBlocked() {
  const typing = TYPING_EL && TYPING_EL === document.activeElement && !TYPING_EL.disabled;
  return Boolean(PRESSED_EL || TEXT_COMMITTING || typing);
}

/* True when the caller must stop: the render is queued and will run from flushRenderQueue. */
function deferRender(renderFn) {
  if (RENDER_FLUSHING || !isRenderBlocked()) {
    RENDER_QUEUE.delete(renderFn);
    return false;
  }
  RENDER_QUEUE.add(renderFn);
  return true;
}

function flushRenderQueue() {
  if (!RENDER_QUEUE.size || isRenderBlocked()) return;
  const jobs = Array.from(RENDER_QUEUE);
  RENDER_QUEUE.clear();
  RENDER_FLUSHING = true;
  try { jobs.forEach(fn => fn()); } finally { RENDER_FLUSHING = false; }
}

function releasePress() {
  PRESSED_EL = null;
  setTimeout(flushRenderQueue, 0);
}

const isPressedSelect = () => Boolean(PRESSED_EL && PRESSED_EL.matches && PRESSED_EL.matches('select'));

document.addEventListener('pointerdown', (ev) => { PRESSED_EL = ev.target; }, true);
// A select keeps its popup open after pointerup, so it is released by change, focusout, or a key instead.
document.addEventListener('pointerup', () => { if (!isPressedSelect()) setTimeout(releasePress, 0); }, true);
document.addEventListener('pointercancel', releasePress, true);
// The target is settled by now, so click handlers may render straight away.
document.addEventListener('click', (ev) => {
  CLICKED_EL = ev.target.closest('button, input, select');
  if (!isPressedSelect()) releasePress();
}, true);
document.addEventListener('keydown', () => { if (PRESSED_EL) releasePress(); }, true);
document.addEventListener('input', (ev) => { if (isTextField(ev.target)) TYPING_EL = ev.target; }, true);
document.addEventListener('change', (ev) => {
  if (!isTextField(ev.target)) return releasePress();
  TYPING_EL = null;
  TEXT_COMMITTING = true;
  setTimeout(() => { TEXT_COMMITTING = false; flushRenderQueue(); }, 0);
}, true);
document.addEventListener('focusout', (ev) => {
  if (ev.target === TYPING_EL) TYPING_EL = null;
  if (ev.target === PRESSED_EL) PRESSED_EL = null;
  setTimeout(flushRenderQueue, 0);
}, true);

/* After a re-render, find the focused control's twin by data attributes and hand focus and caret back. */
function focusKeyWithin(root, el = document.activeElement) {
  if (!root || !el || el === root || !root.contains(el)) return null;
  const attrs = Array.from(el.attributes)
    .filter(a => a.name.startsWith('data-') && a.name !== 'data-conflict-disabled')
    .map(a => `[${a.name}="${CSS.escape(a.value)}"]`)
    .join('');
  if (!attrs) return null;
  const caret = el.type === 'text' ? [el.selectionStart, el.selectionEnd] : null;
  return { selector: el.tagName.toLowerCase() + attrs, caret, top: el.getBoundingClientRect().top };
}

function restoreFocusWithin(root, key) {
  const el = key ? root.querySelector(key.selector) : null;
  if (!el) return;
  el.focus({ preventScroll: true });
  if (key.caret) el.setSelectionRange(key.caret[0], key.caret[1]);
}

/* What was clicked stays under the pointer, however many lines have come or gone above it. */
function holdInPlace(root, key) {
  const el = key ? root.querySelector(key.selector) : null;
  if (el) window.scrollBy(0, el.getBoundingClientRect().top - key.top);
}

/* A vertical wheel scrolls the preset strip sideways; the rail and the expanded list keep native scrolling. */
(function attachPresetStripWheel() {
  const bar = document.getElementById('preset-bar');
  if (!bar) return;
  bar.addEventListener('wheel', (ev) => {
    if (ev.ctrlKey || Math.abs(ev.deltaY) <= Math.abs(ev.deltaX) || bar.scrollWidth <= bar.clientWidth + 1) return;
    const before = bar.scrollLeft;
    bar.scrollLeft += ev.deltaY * (ev.deltaMode === 1 ? 16 : 1);
    if (bar.scrollLeft !== before) ev.preventDefault();
  }, { passive: false });
})();

function renderPresetBar() {
  if (deferRender(renderPresetBar)) return;
  const bar = document.getElementById('preset-bar');
  const presets = STATE.config.presets;
  const bindings = STATE.config.device_bindings || {};
  const defId = STATE.config.default_preset;
  const entries = Object.entries(presets);
  const countMeta = document.getElementById('preset-count-meta');
  if (countMeta) countMeta.textContent = String(entries.length);

  const focusKey = focusKeyWithin(bar);
  bar.classList.toggle('expanded', PRESETS_EXPANDED);
  bar.innerHTML = entries.map(([id, p]) => {
    const cnt = Object.values(bindings).filter(v => v === id).length;
    const isAct = id === ACTIVE_PRESET;
    return `
      <button type="button" class="preset-row ${isAct ? 'active' : ''}" ${isAct ? 'aria-current="true"' : ''} data-action="select-preset" data-id="${esc(id)}">
        <span class="grip" aria-hidden="true"></span>
        <span class="preset-name">${esc(shippedName(p.name))}</span>
        ${id === defId ? badge(tr('Default')) : ''}
        ${cnt ? badge(cnt, 'on', tr('Players bound: {count}', { count: cnt })) : ''}
      </button>
    `;
  }).join('');
  restoreFocusWithin(bar, focusKey);
  if (typeof markPlayingPreset === 'function') markPlayingPreset();

  // The list scrolls vertically in the rail and horizontally in the narrow strip.
  const revealActivePreset = () => {
    const act = bar.querySelector('.preset-row.active');
    if (!act) return;
    const br = bar.getBoundingClientRect(), ar = act.getBoundingClientRect();
    if (bar.scrollHeight > bar.clientHeight + 4) {
      if (ar.top < br.top) bar.scrollTop += ar.top - br.top;
      else if (ar.bottom > br.bottom) bar.scrollTop += ar.bottom - br.bottom;
    }
    const pad = parseFloat(getComputedStyle(bar).paddingLeft) || 0;
    if (bar.scrollWidth > bar.clientWidth + 4 && (ar.left < br.left + pad || ar.right > br.right - pad)) {
      bar.scrollLeft += ar.left - br.left - pad;
    }
  };
  revealActivePreset();
  if (typeof requestAnimationFrame === 'function') requestAnimationFrame(revealActivePreset);
}

const FX_GROUPS = [
  { label: tr('Upsampling and filters'), engines: new Set(['builtin_declip', 'builtin_upsampler', 'builtin_voicing', 'builtin_dsd_plus']) },
  { label: tr('Analog coloration'), engines: new Set(['builtin_tube_300b', 'builtin_pass_h2', 'builtin_pultec', 'builtin_neve_1073', 'builtin_otl_hd820', 'builtin_tape']) },
  { label: tr('Classic sources'), engines: new Set(['builtin_r2r_dac', 'builtin_turntable_vinyl', 'builtin_shellac_78']) },
  { label: tr('EQ and correction'), engines: new Set(['builtin_rme_loudness', 'builtin_linkwitz', 'builtin_quartet_eq', 'builtin_mojo2_eq', 'builtin_peq', 'builtin_fir']) },
  { label: tr('Soundstage'), engines: new Set(['builtin_brir', 'builtin_headphone_target', 'builtin_crossfeed', 'builtin_xtc', 'builtin_stereo_field', 'builtin_speaker_phase']) },
  { label: tr('Loudness and tools'), engines: new Set(['builtin_loudness_match', 'builtin_deemph', 'builtin_phase', 'camilladsp', 'sox', 'cmd']) },
];

/* An effect that works on a file or on arguments of the user's own does nothing before they exist. */
function setupBadge(it, on) {
  const rules = it.engine === 'builtin_peq' ? peqRuleCount() : 0;
  if (rules) return badge(rules, on ? 'on' : '', tr('Filter rules: {count}', { count: rules }));
  if (it.configured && it.engine !== 'builtin_peq') return '';
  return badge(tr('Not set up'), on ? 'warn' : '', it.configured ? tr('The file has no active filter rules') : tr('Not configured or file unavailable'));
}

function renderFxRow(p, it) {
  const st = (p.effects || {})[it.id] || { enabled: false };
  const on = !!st.enabled;
  const conflictMsg = on ? '' : getEffectConflictReason(p, it.id);
  const isConflict = Boolean(conflictMsg);
  const peek = PEEK_FX.has(it.id);
  const collapsed = COLLAPSED_FX.has(it.id);
  const bodyHtml = renderEffectBody(it, st);
  const bodyOpen = Boolean(bodyHtml && on && !collapsed);
  return `
    <div class="fx-card ${on ? 'enabled' : ''} ${isConflict ? 'conflict' : ''} ${peek ? 'peek' : ''} ${collapsed ? 'collapsed' : ''}" data-fx-card="${esc(it.id)}">
      <div class="fx-head">
        <div class="fx-info" data-action="toggle-card-info" data-id="${esc(it.id)}">
          <div class="fx-title-row">
            <strong>${esc(it.name)}</strong>
            <span class="fx-vendor">${esc(it.vendor || '')}</span>
            ${isConflict ? badge(tr('Conflict'), '', conflictMsg) : setupBadge(it, on)}
          </div>
          ${isConflict ? `<div class="fx-why">${esc(conflictMsg)}</div>` : ''}
          <div class="fx-desc">${esc(it.official_desc || '')}</div>
          ${it.config_hint ? `<div class="fx-cfg fx-hint">${esc(it.config_hint)}</div>` : ''}
        </div>
        <div class="fx-head-actions">
          <button type="button" class="fx-chevron" data-action="toggle-card-info" data-id="${esc(it.id)}" aria-expanded="${on ? !collapsed : peek}" aria-label="${on ? tr('{effect} settings', { effect: esc(it.name) }) : tr('{effect} details', { effect: esc(it.name) })}"><svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 4.5 6 7.5 9 4.5"/></svg></button>
          <label class="switch">
            <input type="checkbox" role="switch" aria-label="${esc(it.name)}" ${on ? 'checked' : ''} ${isConflict ? 'disabled data-conflict-disabled="1"' : ''} data-change="toggle-fx" data-fx="${esc(it.id)}">
            <span class="slider"></span>
          </label>
        </div>
      </div>
      ${bodyHtml ? `<div class="fx-body-wrap ${bodyOpen ? 'is-open' : ''}"><div class="fx-body-inner"><div class="fx-body">${bodyHtml}</div></div></div>` : ''}
    </div>
  `;
}

function renderRackHtml(p) {
  const catalog = STATE.effects_catalog || [];
  const visible = catalog.filter(it => (typeof isEffectVisibleInRackMode === 'function') ? isEffectVisibleInRackMode(it.id) : true);
  const hiddenOn = (typeof getHiddenEnabledEffects === 'function') ? getHiddenEnabledEffects(p) : [];
  const mode = (typeof RACK_MODE === 'string' && RACK_MODE === 'speaker') ? 'speaker' : 'headphone';
  const conflicts = detectPresetConflicts(p);

  const section = (label, items) => items.length
    ? `<h3 class="fx-group-heading">${esc(label)}</h3>${items.map(it => renderFxRow(p, it)).join('')}`
    : '';
  const isGrouped = it => FX_GROUPS.some(g => g.engines.has(it.engine));
  const listHtml = FX_GROUPS.map(g => section(g.label, visible.filter(it => g.engines.has(it.engine)))).join('')
    + section(tr('Extensions and custom'), visible.filter(it => !isGrouped(it)));

  const modeBtn = (id, label) => `<button type="button" class="mode-seg-btn ${mode === id ? 'active' : ''}" role="radio" aria-checked="${mode === id ? 'true' : 'false'}" data-action="set-rack-mode" data-mode="${id}">${label}</button>`;

  return `
    <div class="section-head rack-head">
      <h2 class="section-title">${tr('Effects')}</h2>
      <div class="mode-seg" role="radiogroup" aria-label="${tr('Headphone or speaker filter')}">
        ${modeBtn('headphone', tr('Headphones'))}${modeBtn('speaker', tr('Speakers'))}
      </div>
      <button type="button" class="btn btn-sm btn-ghost" data-action="collapse-all-fx">${tr('Collapse all')}</button>
    </div>
    ${conflicts.length ? `
    <div class="warn-banner">
      <span>${tr('Effect conflict in this preset: {conflicts}', { conflicts: esc(conflicts.join(tr('; '))) })}</span>
      <button type="button" class="btn btn-sm" data-action="resolve-conflicts">${tr('Resolve conflicts')}</button>
    </div>` : ''}
    ${hiddenOn.length ? `
    <div class="hidden-fx-bar">
      <span>${mode === 'headphone' ? tr('Active speaker effects') : tr('Active headphone effects')}</span>
      ${hiddenOn.map(h => `<button type="button" class="btn btn-sm" data-action="jump-rack-fx" data-id="${esc(h.id)}">${esc(h.name)}</button>`).join('')}
    </div>` : ''}
    <div class="fx-list">${listHtml}</div>
  `;
}

function renderMonitorHtml(p) {
  const chain = signalChainView(p);
  const cell = (id, label, value, labelId = '') => `
    <div class="metric">
      <dt ${labelId ? `id="${labelId}"` : ''}>${label}</dt>
      <dd class="num" id="${id}">${value}</dd>
    </div>`;
  return `
    <section class="side-section">
      <div class="section-head">
        <h2 class="section-title">${tr('Frequency response')}</h2>
        <span class="section-note num" id="chart-title-range"></span>
        <span class="chart-readout num" id="curve-readout"></span>
      </div>
      <svg class="chart-svg" id="active-svg" role="img" aria-label="${tr('Combined frequency response curve')}"></svg>
      <dl class="metrics metrics-4">
        ${cell('tel-rate', tr('Sample format'), '—')}
        ${cell('tel-20', '20 Hz', '0.00 dB')}
        ${cell('tel-20k', '20 kHz', '0.00 dB')}
        ${cell('tel-extra', '45 kHz', '0.00 dB', 'tel-extra-lbl')}
      </dl>
      <div class="warn-banner ${isDualEqActive(p) ? '' : 'hidden'}" id="dual-eq-warn">${tr('Mojo 2 and Quartet EQ are both active; the curve shows their combined response.')}</div>
    </section>
    <section class="side-section">
      <div class="section-head">
        <h2 class="section-title">${tr('Signal chain')}</h2>
        <span class="badge ${chain.count ? 'on' : ''}" id="active-count"${badgeAttrs(chain.countLabel)}>${chain.count}</span>
      </div>
      <ol class="signal-chain num" id="signal-chain-wrap">${chain.html}</ol>
    </section>
  `;
}

function renderPlayersHtml() {
  const bindings = STATE.config.device_bindings || {};
  const isDef = STATE.config.default_preset === ACTIVE_PRESET;
  return `
    <section class="side-section">
      <h2 class="section-title">${tr('Bound players')}</h2>
      <div class="bind-list">
        <button type="button" class="bind-row ${isDef ? 'bound' : ''}" aria-pressed="${isDef}" data-action="set-default-preset" data-id="${esc(ACTIVE_PRESET)}">
          <span class="bind-mark" aria-hidden="true"></span>
          <span class="bind-name">${tr('Default preset')}</span>
        </button>
        ${allKnownDevices().map(d => {
          const boundHere = bindings[d.mac] === ACTIVE_PRESET;
          return `
            <button type="button" class="bind-row ${boundHere ? 'bound' : ''}" aria-pressed="${boundHere}" data-action="toggle-bind-here" data-mac="${esc(d.mac)}">
              <span class="bind-mark" aria-hidden="true"></span>
              <span class="bind-name">${esc(d.name)}</span>
              ${d.name === d.mac ? '' : `<span class="bind-mac">${esc(d.mac.slice(-5))}</span>`}
              ${badge(d.online ? tr('Online') : tr('Offline'), d.online ? 'ok' : '')}
            </button>
          `;
        }).join('')}
      </div>
    </section>
  `;
}

function renderSettingsHtml(p) {
  return `
    <section class="side-section">
      <h2 class="section-title">${tr('Preset settings')}</h2>
      <div class="settings-fields">
        <label class="field">
          <span class="fld-label">${tr('Preset name')}</span>
          <input type="text" value="${esc(shippedName(p.name))}" data-change="preset-name" data-input="preset-name">
        </label>
        <label class="field">
          <span class="fld-label">${tr('Digital headroom (dB)')}</span>
          <input type="number" class="num" step="0.5" min="-24" max="0" value="${esc(p.headroom_db)}" data-change="preset-headroom" data-input="preset-headroom">
        </label>
      </div>
    </section>
  `;
}

function reapplyControlLocks() {
  if (RECOVERY_MODE && typeof setRecoveryUiLocked === 'function') setRecoveryUiLocked(true);
  else if (typeof syncActionControlsLock === 'function' && (REFRESH_IN_FLIGHT > 0 || SAVE_IN_FLIGHT > 0)) syncActionControlsLock();
}

function renderPresetEditor() {
  if (deferRender(renderPresetEditor)) return;
  const p = STATE.config.presets[ACTIVE_PRESET];
  if (!p) return;
  const pane = document.getElementById('pane-rack');
  const rack = document.getElementById('preset-editor');
  const focusKey = focusKeyWithin(pane);
  const heldKey = focusKeyWithin(rack) || focusKeyWithin(rack, CLICKED_EL);
  rack.innerHTML = renderRackHtml(p);
  document.getElementById('preset-players').innerHTML = renderPlayersHtml();
  document.getElementById('preset-monitor').innerHTML = renderMonitorHtml(p);
  document.getElementById('preset-settings').innerHTML = renderSettingsHtml(p);

  renderCurveSvg();
  if (typeof patchLufsStatusDom === 'function' && typeof LUFS_STATUS_CACHE !== 'undefined' && LUFS_STATUS_CACHE) {
    patchLufsStatusDom(LUFS_STATUS_CACHE);
  }
  attachCurveSvg(document.getElementById('active-svg'));
  reapplyControlLocks();
  restoreFocusWithin(pane, focusKey);
  holdInPlace(rack, heldKey);
}

function renderDevicesTab() {
  if (deferRender(renderDevicesTab)) return;
  const devices = allKnownDevices();
  const presets = STATE.config.presets;
  const bindings = STATE.config.device_bindings || {};
  const maxRates = STATE.config.device_max_rates || {};
  const defId = STATE.config.default_preset;
  const el = document.getElementById('devices-binding-list');
  const focusKey = focusKeyWithin(el);

  const presetOptions = (selectedId) =>
    `<option value="" ${!selectedId ? 'selected' : ''}>${tr('Default ({name})', { name: esc(shippedName(presets[defId]?.name) || defId) })}</option>` +
    Object.entries(presets).map(([id, p]) =>
      `<option value="${esc(id)}" ${selectedId === id ? 'selected' : ''}>${esc(shippedName(p.name))}</option>`
    ).join('');

  const rateChoices = [
    { val: '', label: tr('Limit: auto-detect') },
    { val: '44100', label: tr('Limit: {rate}', { rate: '44.1 kHz' }) },
    { val: '48000', label: tr('Limit: {rate}', { rate: '48 kHz' }) },
    { val: '96000', label: tr('Limit: {rate}', { rate: '96 kHz' }) },
    { val: '192000', label: tr('Limit: {rate}', { rate: '192 kHz' }) },
    { val: '384000', label: tr('Limit: {rate}', { rate: '384 kHz' }) },
    { val: '768000', label: tr('Limit: {rate}', { rate: '768 kHz' }) },
  ];

  if (!devices.length) {
    el.innerHTML = `<div class="empty-box">${tr('No players found. Players appear here as soon as they connect.')}</div>`;
    return;
  }

  el.innerHTML = devices.map(d => {
    const boundId = bindings[d.mac] || '';
    const curRate = maxRates[d.mac] ? String(maxRates[d.mac]) : '';
    const hasCurChoice = !curRate || rateChoices.some(c => c.val === curRate);
    const meta = [d.name !== d.mac && d.mac, d.ip, d.maxRate && tr('Max. ~{rate} kHz', { rate: Math.round(d.maxRate / 1000) })];
    const effPresetId = boundId || defId;
    return `
      <div class="device-row">
        <div class="device-main">
          <div class="device-title">${esc(d.name)}${badge(d.online ? tr('Online') : tr('Offline'), d.online ? 'ok' : '')}${syncBadge(d.leader)}</div>
          <div class="device-meta num">${esc(meta.filter(Boolean).join(' · '))}</div>
        </div>
        <select aria-label="${tr('Preset for {device}', { device: esc(d.name) })}" data-change="bind-device" data-mac="${esc(d.mac)}">
          ${presetOptions(boundId)}
        </select>
        <select aria-label="${tr('Max. sample rate for {device}', { device: esc(d.name) })}" data-change="set-device-rate" data-mac="${esc(d.mac)}">
          ${rateChoices.map(c => `<option value="${esc(c.val)}" ${curRate === c.val ? 'selected' : ''}>${esc(c.label)}</option>`).join('')}
          ${hasCurChoice ? '' : `<option value="${esc(curRate)}" selected>${tr('Limit: {rate}', { rate: `${esc(curRate)} Hz` })}</option>`}
        </select>
        <button type="button" class="btn btn-sm btn-ghost" data-action="edit-device-preset" data-id="${esc(effPresetId)}">${tr('Edit preset')}</button>
      </div>
    `;
  }).join('');
  reapplyControlLocks();
  restoreFocusWithin(el, focusKey);
}

function renderAll() {
  if (!STATE.config.presets[ACTIVE_PRESET]) {
    ACTIVE_PRESET = STATE.config.default_preset || Object.keys(STATE.config.presets)[0];
  }
  renderPresetBar();
  renderPresetEditor();
  renderDevicesTab();
}
