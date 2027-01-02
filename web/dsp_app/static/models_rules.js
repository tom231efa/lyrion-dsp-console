/* Models, shared constants, what the rules of the effects say about a preset, and UI helper utilities. */

const params = new URLSearchParams(window.location.search);
if (params.has('player') && !params.has('mac')) params.set('mac', params.get('player'));  // as the pages of LMS name it
if (params.get('embed') === '1' || window.self !== window.top) document.body.classList.add('is-embed');

const API = (path) => new URL(path.replace(/^\//, ''), window.location.href).toString();
// Under an address of its own the panel is not behind LMS; elsewhere "/" is LMS.
if (window.location.pathname === '/') document.getElementById('link-lms').href = `http://${window.location.hostname}:9000/`;
// The older skins of LMS show the console in the frame of their library, which has no other way back.
if (window.name === 'browser' && window.self !== window.top) {
  try {
    document.getElementById('link-lms').href = new URL('home.html', window.parent.location).href;
    document.body.classList.add('in-library');
  } catch (_) {}
}

const TAP_TIERS = [
  { val: 26368,    short: '26k',   sub: 'Mojo' },
  { val: 40960,    short: '41k',   sub: 'Mojo 2' },
  { val: 49152,    short: '49k',   sub: 'Hugo 2' },
  { val: 98304,    short: '98k',   sub: 'Hugo TT 2' },
  { val: 164000,   short: '164k',  sub: 'DAVE' },
  { val: 1015808,  short: '1.01M', sub: 'M Scaler' },
  { val: 1048576,  short: '1M' },
  { val: 4194304,  short: '4M',    sub: 'Quartet' },
  { val: 8388608,  short: '8M' },
  { val: 16777216, short: '16M' },
];

const ALL_VOICINGS = [
  { id: 'wta-ref',        label: tr('DAVE · flat'),  color: '#e8e8ec', meta: '' },
  { id: 'wta-hf',         label: 'DAVE · HF Filter', color: '#5ea87d', meta: tr('20 kHz -0.8 dB, 40 kHz -3 dB') },
  { id: 'wta-warm',       label: tr('Warm filter'),  color: '#d99b43', meta: tr('Slightly warm, 20 kHz -0.6 dB') },
  { id: 'wta-warm-hf',    label: 'Warm + DAVE HF',   color: '#c95d5d', meta: tr('Warm, 20 kHz -1.4 dB') },
  { id: 'hugo2-hf',       label: 'Hugo 2 · Green',   color: '#5ea87d', meta: tr('20 kHz -0.9 dB, 45 kHz -4.7 dB') },
  { id: 'wta-warm-iir',   label: 'Hugo 2 · Orange',  color: '#d99b43', meta: tr('20 kHz -0.1 dB, 45 kHz -1.4 dB') },
  { id: 'hugo2-warm-iir', label: 'Hugo 2 · Red',     color: '#c95d5d', meta: tr('20 kHz -0.9 dB, 45 kHz -4.8 dB') },
  { id: 'mojo1-classic',  label: 'Mojo 1',           color: '#b8843e', meta: tr('20 kHz -0.1 dB, 45 kHz -3.2 dB') },
];
// Two more names of the same curves in saved presets.
const VOICING_ALIASES = { 'lab-orange': 'wta-warm-iir', 'lab-red': 'hugo2-warm-iir' };

const MOJO2_BANDS = [
  { key: 'g20',  label: '20 Hz',  sub: tr('Sub-bass') },
  { key: 'g125', label: '125 Hz', sub: tr('Mid-bass') },
  { key: 'g3k',  label: '3 kHz',  sub: tr('Upper mids') },
  { key: 'g20k', label: '20 kHz', sub: tr('High treble') },
];

const QUARTET_CENTERS = [20, 40, 80, 160, 320, 640, 2000, 4000, 8000, 16000];
const QUARTET_LABELS = ['20 Hz', '40 Hz', '80 Hz', '160 Hz', '320 Hz', '640 Hz', '2 kHz', '4 kHz', '8 kHz', '16 kHz'];

const R2R_MODELS = [
  { id: 'tda1541a',   short: 'TDA1541A',    bits: 16, label: 'Philips CD960 · TDA1541A',  meta: tr('Rich mids, gentle highs') },
  { id: 'pcm63k',     short: 'PCM63P-K',    bits: 20, label: 'Theta Gen III · PCM63P-K',  meta: tr('Fine detail, clean lines') },
  { id: 'holo_may',   short: 'Holo May',    bits: 24, label: 'Holo Audio May KTE',        meta: tr('Neutral tone, quiet background') },
  { id: 'msb_select', short: 'MSB Premier', bits: 24, label: 'MSB Premier DAC',           meta: tr('Wide bandwidth, fine texture') },
];

// Headphones whose impedance neve_otl.hpp knows from measurements
const OTL_LOADS = [
  ['hd820', 'Sennheiser HD 820 · 300 Ω'],
  ['hd800s', 'Sennheiser HD 800 S · 300 Ω'],
  ['hd650', 'Sennheiser HD 650 · 300 Ω'],
  ['hd600', 'Sennheiser HD 600 · 300 Ω'],
  ['hd660s', 'Sennheiser HD 660 S · 150 Ω'],
  ['t1', 'beyerdynamic T1 (2nd gen) · 600 Ω'],
  ['dt880_250', 'beyerdynamic DT 880 Pro · 250 Ω'],
  ['dt990_250', 'beyerdynamic DT 990 Pro · 250 Ω'],
  ['dt990_600', 'beyerdynamic DT 990 · 600 Ω'],
  ['adx5000', 'Audio-Technica ATH-ADX5000 · 420 Ω'],
  ['custom', tr('Custom impedance')],
];

// As in r2r_models.hpp. `stage`: output stage [f0, b, f1]; `os`: ticks per sample of the digital filter, up to `limit` Hz;
// `filter`: cut-off, half length and beta of the design.
const R2R_DAC_TABLE = {
  tda1541a:   { stage: [50930, 1.447, 46540],      os: 4, limit: 192000 },
  pcm63k:     { stage: [285000, 1.7321, 420000],   os: 8, limit: 384000, filter: [1, 40, 11.7] },
  holo_may:   { stage: [52448.7, 1.68444, 420000], os: 8, limit: 384000, filter: [0.98906845, 50.9501745, 13.28016764] },
  msb_select: { stage: [500000, 1.7321, 500000],   os: 8, limit: 384000, filter: [1, 47.5, 13.9] },
};
const R2R_SAA7220 = [
  1659, 1321, 767, 190, -231, -395, -316, -100, 115, 223, 192, 65, -73, -149, -132,
  -46, 52, 108, 97, 35, -38, -80, -73, -26, 29, 61, 55, 20, -22, -46,
  -42, -15, 16, 34, 31, 11, -12, -26, -23, -9, 9, 19, 18, 7, -6,
  -14, -13, -5, 4, 9, 8, 2, -4, -6, -5, -2, 1, 1, 9, 2,
];

function r2rTicks(st, fi) {
  if (st.mode === 'nos') return 1;
  const m = R2R_DAC_TABLE[st.model];
  let ticks = m.os;
  while (ticks > 1 && fi * ticks > m.limit) ticks /= 2;
  return ticks;
}

// As in design_filter(): the CD960 uses the DF1700 response at 2x. Only its filter changes.
function r2rFilterDesign(st, ticks) {
  const model = R2R_DAC_TABLE[st.model];
  return model === R2R_DAC_TABLE.tda1541a && ticks === 2 ? R2R_DAC_TABLE.pcm63k : model;
}

const r2rFilterHalves = new Map(); // half of a symmetrical filter as [time in samples, weight]; the weights add up to 1
function r2rFilterHalf(st, ticks, fi) {
  const m = r2rFilterDesign(st, ticks);
  const edge = st.model === 'msb_select' ? ({ 96000: 28536, 192000: 33103 })[fi] : 0;
  const key = `${st.model} ${ticks} ${edge || 0}`;
  if (!r2rFilterHalves.has(key)) {
    let half;
    if (!m.filter) {
      half = R2R_SAA7220.map((v, k) => [(k + 0.5) / ticks, v]);
    } else {
      const [normal, length, beta] = m.filter;
      const cut = edge ? 2 * edge / fi : normal;
      const i0 = x => { let sum = 1, term = 1; for (let k = 1; term > sum * 1e-15; k++) sum += term *= (x / 2 / k) ** 2; return sum; };
      half = Array.from({ length: Math.floor(length * ticks) + 1 }, (_, k) => {
        const t = k / ticks, x = Math.PI * cut * t;
        return [t, (k ? Math.sin(x) / x : 0.5) * i0(beta * Math.sqrt(Math.max(0, 1 - (t / length) ** 2)))];
      });
    }
    const sum = half.reduce((a, [, v]) => a + v, 0);
    r2rFilterHalves.set(key, half.map(([t, v]) => [t, v / sum]));
  }
  return r2rFilterHalves.get(key);
}

function r2rDacMagDb(f, st, fi) {
  const { mix } = st;
  if (!st.enabled || mix === 0) return 0;
  if (f < 0 || f > 0.455 * fi) return null;
  const [f0, b, f1] = R2R_DAC_TABLE[st.model].stage;
  const ticks = r2rTicks(st, fi);
  const u = f / f0, z = Math.PI * f / (fi * ticks);
  const stage = out => (z === 0 ? 1 : Math.sin(z) / z) / Math.sqrt(((1 - u * u) ** 2 + (b * u) ** 2) * (1 + (2 * out * f / f1) ** 2));
  const dry = ticks > 1 && !r2rFilterDesign(st, ticks).filter ? stage(0.5) : 1; // that filter makes up for the output stage
  const filter = ticks > 1 ? Math.abs(r2rFilterHalf(st, ticks, fi).reduce((a, [t, w]) => a + w * Math.cos(2 * Math.PI * f / fi * t), 0)) : 1;
  return 20 * Math.log10(filter * ((1 - mix) * dry + mix * stage(st.output_stage)));
}

// arm: pivot to tip and overhang (mm), offset (degrees), as in TurntableStage.
// wrms05: wow and flutter of the player alone at half strength, weighted, in per cent
const TURNTABLE_MODELS = [
  { id: 'lp12_mc',     label: 'Linn Sondek LP12 · MC',     meta: tr('Flat bass, bright highs'), wrms05: 0.0206, arm: [229, 18, 24] },
  { id: 'sl1200_mm',   label: 'Technics SL-1200G · MM',    meta: tr('Stable speed, flat response'), wrms05: 0.0108, arm: [230, 15, 22] },
  { id: 'garrard_spu', label: 'Garrard 301 · SPU 124', meta: tr('Gentle highs'), wrms05: 0.0293, arm: [329, 15, 19] },
  { id: 'emt_927',     label: 'EMT 927 · TSD 15',          meta: tr('Solid mids, clear detail'), wrms05: 0.0250, arm: [307, 10, 15.5] },
];

const BRIR_ROOMS = [
  { id: 'studio_nearfield', short: tr('Near-field monitors'), angle: 30, label: tr('Near-field mixing room'),       meta: tr('0.25 s reverb, precise imaging') },
  { id: 'reference_room',   short: tr('Reference listening room'), angle: 30, label: tr('Hi-Fi reference listening room'), meta: tr('0.25 s reverb, standard stereo') },
  { id: 'jazz_salon',       short: tr('Jazz lounge'), angle: 35, label: tr('Wooden jazz lounge'),     meta: tr('0.45 s reverb, natural warmth') },
  { id: 'concert_hall',     short: tr('Concert hall'),   angle: 28, label: tr('Symphony concert hall'),       meta: tr('1.2 s reverb, open and deep') },
  { id: 'custom',           short: tr('Custom room'), angle: 30, label: tr('Import custom room'), meta: 'WAV / SOFA' },
];

const BRIR_HEADS = [
  { id: 'ku100', label: 'Neumann KU 100' },
  { id: 'fabian', label: 'FABIAN' },
];

function clonePreset(p) {
  return JSON.parse(JSON.stringify(p || {}));
}

function fmtPct(v) {
  const n = Number(v || 0);
  if (!Number.isFinite(n) || n <= 0) return '0%';
  if (n < 0.005) return '<1%';
  return Math.round(n * 100) + '%';
}

function quantizeQuartetGain(v) {
  const n = Number(v || 0);
  if (!Number.isFinite(n)) return 0;
  const [lo, hi] = limitsOf('quartet_eq', 'gains'), c = Math.max(lo, Math.min(hi, n));
  const ax = Math.abs(c) * 2;
  const fl = Math.floor(ax);
  const q = ((ax - fl) >= 0.5 ? fl + 1 : fl) * 0.5;
  return q === 0 ? 0 : (c < 0 ? -q : q);
}

function needsHeadroomProtection(p) {
  return Object.keys(p?.effects || {}).some(fid => RULES.effects[fid]?.headroom !== false && acts(p, fid));
}

function fxDisplayName(fid) {
  const item = (STATE?.effects_catalog || []).find(it => it.id === fid);
  return item ? item.name : fid;
}
const fxNames = (ids, sep = tr(', ')) => ids.map(id => tr('“{name}”', { name: fxDisplayName(id) })).join(sep);

/* Programs that work ahead of the engine: those of the user and the chain for SoX. */
function stages() {
  const own = (STATE?.effects_catalog || []).filter(it => it.engine === 'sox' || it.engine === 'cmd').map(it => it.id);
  return [...new Set(['sox_chain', ...own])];
}

/* What is in conflict, one entry for each sentence. Two rules can say the same of an effect. */
function spokenConflicts(p) {
  const said = [];
  for (const [{ text }, [first, ...sides]] of conflictsOf(p, stages())) {
    const same = said.find(s => s.text === text && s.first[0] === first[0]);
    if (same) same.others.push(...sides.flat());
    else said.push({ text, first, others: sides.flat() });
  }
  return said;
}

const conflictText = (p, { text, first, others }) => tr(text, {
  effects: fxNames([...first, ...others], tr(' and ')), first: fxNames(first), others: fxNames(others),
  style: filterLabel(settings(p, 'wta_upsampler').window),
});

const detectPresetConflicts = p => spokenConflicts(p).map(hit => conflictText(p, hit));

const conflictParts = p => new Set(spokenConflicts(p).flatMap(({ text, first, others }) => [...first, ...others].map(fid => text + fid)));

/* What a change has brought into conflict, or ''. `before`: conflictParts() until then. One that has lost an effect is not new. */
function addedConflict(p, before) {
  const hit = spokenConflicts(p).find(({ text, first, others }) => [...first, ...others].some(fid => !before.has(text + fid)));
  return hit ? conflictText(p, hit) : '';
}

/* Why a switch is gray: what it would bring into conflict. */
function getEffectConflictReason(p, fid) {
  if (p?.effects?.[fid]?.enabled) return '';
  const cand = { effects: {}, ...clonePreset(p) };
  cand.effects[fid] = { ...cand.effects[fid], enabled: true };
  if (fid === 'chord_voicing') { // as setEffectField() does
    const up = settings(cand, 'wta_upsampler');
    cand.effects.wta_upsampler = { ...up, enabled: true, window: playedWindow(up.window) };
  }
  return addedConflict(cand, conflictParts(p));
}

function turntablePvcDbJs(d) {
  const x = Number(d || 0);
  if (!Number.isFinite(x) || x <= 1e-9) return null;
  // Same steps as pvc_target_dbfs_a in turntable_defects.hpp.
  if (x <= 0.25) return -86 + 20 * Math.log10(x / 0.25);
  if (x <= 0.55) return -86 + 6 * ((x - 0.25) / 0.30) ** 2;
  return -80 + 16 * (Math.min(1, x) - 0.55) / 0.45;
}

function turntableTrackingDeg(model, groove) {
  const [length, overhang, offset] = (TURNTABLE_MODELS.find(it => it.id === model) || TURNTABLE_MODELS[0]).arm;
  const r = 146 - 86 * groove;
  return Math.asin((r * r + overhang * (2 * length - overhang)) / (2 * length * r)) * 180 / Math.PI - offset;
}

function turntableWrmsPctJs(model, wow, groove) {
  const x = Number(wow || 0);
  if (!Number.isFinite(x) || x <= 1e-9) return 0;
  const m = TURNTABLE_MODELS.find(it => it.id === model) || TURNTABLE_MODELS[0];
  // The record sits off its centre by up to 0.2 mm, which counts for more near the middle; as in WowMod.
  const offCentre = 2.224 / (146 - 86 * groove);
  return Math.hypot(m.wrms05, offCentre) * 2 * Math.min(1, x);
}

let STATE = null;
let ACTIVE_PRESET = 'pcm_768k';
let PLAYING_SOURCE = null; // What the player in the live monitor is converting.
let DIRTY = false;
let RECOVERY_MODE = false;
let RECOVERY_DIGEST = '';
let EDIT_REV = 0;
let STATE_EPOCH = 0;
let SAVE_IN_FLIGHT = 0;
let REFRESH_IN_FLIGHT = 0;
let REFRESH_REQ_SEQ = 0;
let PRESETS_EXPANDED = false;
let LAST_CURVE_CTX = null;
const PEEK_FX = new Set();
const COLLAPSED_FX = new Set();

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

function rangePct(val, min, max) {
  const v = Number(val), lo = Number(min), hi = Number(max);
  if (!Number.isFinite(v) || hi <= lo) return '0%';
  return `${Math.max(0, Math.min(100, ((v - lo) / (hi - lo)) * 100)).toFixed(2)}%`;
}

function syncRangeEl(input) {
  if (!input || input.type !== 'range') return;
  const pct = rangePct(input.value, input.min, input.max);
  const fill = input.parentElement?.querySelector('.range-fill');
  if (fill) fill.style.width = pct;
}

function rangeSliderHtml(min, max, step, val, attrs) {
  const pct = rangePct(val, min, max);
  return `<div class="range-shell"><div class="range-track"><div class="range-fill" style="width:${pct}"></div></div><input type="range" min="${min}" max="${max}" step="${step}" value="${esc(val)}" ${attrs}></div>`;
}

let toastTimer = null;
function toast(msg, isErr = false) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.className = 'show' + (isErr ? ' err' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = ''; }, isErr ? 10000 : 3600);
}

function updateTabIndicator() {
  const bar = document.getElementById('main-tabbar');
  const active = bar?.querySelector('.tab.active');
  const ind = document.getElementById('tab-indicator');
  if (!bar || !active || !ind) return;
  const br = bar.getBoundingClientRect();
  const ar = active.getBoundingClientRect();
  ind.style.width = `${ar.width}px`;
  ind.style.transform = `translateX(${ar.left - br.left}px)`;
}

/* Each tab keeps its scroll position; one opened for the first time starts below the tab bar. */
const TAB_SCROLL = {};
const tabBarTop = () => {
  const bar = document.getElementById('main-tabbar');
  return bar ? bar.getBoundingClientRect().top + window.scrollY : 0;
};

function switchTab(id) {
  const leaving = document.querySelector('.tab-pane.active')?.id;
  if (leaving && leaving !== `pane-${id}`) TAB_SCROLL[leaving] = window.scrollY;
  document.querySelectorAll('.tab').forEach(t => {
    const active = t.dataset.tab === id;
    t.classList.toggle('active', active);
    t.setAttribute('aria-selected', active ? 'true' : 'false');
  });
  document.querySelectorAll('.tab-pane').forEach(p => p.classList.toggle('active', p.id === 'pane-' + id));
  if (leaving !== `pane-${id}`) window.scrollTo(0, TAB_SCROLL[`pane-${id}`] ?? Math.min(window.scrollY, tabBarTop()));
  requestAnimationFrame(updateTabIndicator);
}

function togglePresetsExpand() {
  PRESETS_EXPANDED = !PRESETS_EXPANDED;
  const bar = document.getElementById('preset-bar');
  const btn = document.getElementById('toggle-presets-btn');
  if (bar) bar.classList.toggle('expanded', PRESETS_EXPANDED);
  if (btn) btn.textContent = PRESETS_EXPANDED ? tr('Single row') : tr('Expand all');
}

function toggleCardInfo(id) {
  if (RECOVERY_MODE) return;
  const p = STATE?.config?.presets?.[ACTIVE_PRESET];
  const st = p?.effects?.[id];
  if (st?.enabled) {
    const willCollapse = !COLLAPSED_FX.has(id);
    if (willCollapse) COLLAPSED_FX.add(id);
    else COLLAPSED_FX.delete(id);
    const card = document.querySelector(`[data-fx-card="${CSS.escape(id)}"]`);
    if (card) {
      card.classList.toggle('collapsed', willCollapse);
      card.querySelector('.fx-body-wrap')?.classList.toggle('is-open', !willCollapse);
      card.querySelector('.fx-chevron')?.setAttribute('aria-expanded', String(!willCollapse));
      return;
    }
  } else {
    if (PEEK_FX.has(id)) PEEK_FX.delete(id);
    else PEEK_FX.add(id);
  }
  renderPresetEditor();
}

function collapseAllActiveCards() {
  if (RECOVERY_MODE) return;
  const p = STATE?.config?.presets?.[ACTIVE_PRESET];
  if (!p) return;
  const eff = p.effects || {};
  COLLAPSED_FX.clear();
  for (const [id, st] of Object.entries(eff)) {
    if (st?.enabled) COLLAPSED_FX.add(id);
  }
  renderPresetEditor();
}

function tapShortLabel(val) {
  const found = TAP_TIERS.find(t => t.val === Number(val));
  if (found) return found.short;
  return Number(val) >= 1000000 ? Number((Number(val) / 1048576).toFixed(1)) + 'M' : Math.round(Number(val) / 1000) + 'k';
}

function turntableLabel(id) {
  return tr('{turntable} vinyl', { turntable: (TURNTABLE_MODELS.find(x => x.id === id) || TURNTABLE_MODELS[0]).label.split(' · ')[0] });
}

/* With its sign, unless it rounds to nothing. */
function signedNum(v, digits) {
  const s = v.toFixed(digits);
  return Number(s) === 0 ? s.replace('-', '') : (v > 0 ? '+' : '') + s;
}

function lmsVolumeDbJs(v, curve = 'squeezeplay') {
  if (!(v > 0)) return -Infinity;
  const vc = Math.min(100, v);
  if (curve === 'squeezebox2') return 50 * (vc - 100) / 101;
  return (vc <= 25) ? (-74 + 37 * vc / 25) : (37 * (vc - 100) / 75);
}

const LEGACY_MODEL_MAX = {
  slimp3: 48000, squeezebox: 48000, squeezebox2: 48000, boom: 48000,
  receiver: 48000, softsqueeze: 48000, squeezeslave: 48000,
  fab4: 96000, baby: 96000, transporter: 96000,
};

const isPlayingPreset = () => PLAYING_SOURCE?.preset === ACTIVE_PRESET;

/* Sample rate for which the chart and the signal chain are drawn: that of the track while the preset is playing, else CD. */
function previewRate() {
  return isPlayingPreset() ? PLAYING_SOURCE.rate : 44100;
}

function resolvePreviewVolumeInfo() {
  const rawCaps = STATE?.player_caps || {};
  const rawBindings = STATE?.config?.device_bindings || {};
  const rawRates = STATE?.config?.device_max_rates || {};
  const caps = {};
  for (const [k, v] of Object.entries(rawCaps)) caps[k.trim().toLowerCase()] = v;
  const bindings = {};
  for (const [k, v] of Object.entries(rawBindings)) bindings[k.trim().toLowerCase()] = v;
  const devRates = {};
  for (const [k, v] of Object.entries(rawRates)) devRates[k.trim().toLowerCase()] = v;
  const qMac = (params.get('mac') || '').trim().toLowerCase();

  const inspectMac = (m) => {
    const ml = (m || '').trim().toLowerCase();
    const c = caps[ml] || {};
    // Full transitive bidirectional sync-group closure so multi-hop / asymmetric snapshots
    // match hifi-pipeline.py and backend effective_dsp_signature identically.
    const members = new Set([ml]);
    let changed = true;
    while (changed) {
      changed = false;
      for (const [cm, ci] of Object.entries(caps)) {
        const smList = Array.isArray(ci?.sync_members)
          ? ci.sync_members.filter(x => typeof x === 'string' && x.trim()).map(x => x.trim().toLowerCase())
          : [];
        if (!smList.includes(cm)) continue;  // switched off: it is told who plays without it
        if (members.has(cm) || smList.some(x => members.has(x))) {
          const before = members.size;
          members.add(cm);
          for (const sm of smList) members.add(sm);
          if (members.size !== before) changed = true;
        }
      }
    }

    const capCandidates = [];
    for (const mm of members) {
      if (typeof devRates[mm] === 'number' && Number.isFinite(devRates[mm]) && devRates[mm] > 0) {
        capCandidates.push(devRates[mm]);
      }
      const mc = caps[mm] || {};
      if (typeof mc.group_max_rate === 'number' && Number.isFinite(mc.group_max_rate) && mc.group_max_rate > 0) {
        capCandidates.push(mc.group_max_rate);
      }
      if (typeof mc.max_rate === 'number' && Number.isFinite(mc.max_rate) && mc.max_rate > 0) {
        capCandidates.push(mc.max_rate);
      }
      const modelKey = typeof mc.model === 'string' ? mc.model.trim().toLowerCase() : '';
      if (modelKey && LEGACY_MODEL_MAX[modelKey]) {
        capCandidates.push(LEGACY_MODEL_MAX[modelKey]);
      }
    }
    const maxRate = capCandidates.length ? Math.min(...capCandidates) : 0;

    const volume = isPlayingPreset() ? PLAYING_SOURCE.volume ?? c.volume : c.volume;
    if (Number.isFinite(volume)) {
      const curve = c.volume_curve || 'squeezeplay';
      return { known: true, mac: ml, pct: volume, db: lmsVolumeDbJs(volume, curve), curve, maxRate };
    }
    // Preserve known device/group maxRate even when volume telemetry is absent!
    return { known: false, mac: ml, pct: null, db: null, curve: 'squeezeplay', maxRate };
  };

  if (isPlayingPreset()) return { ...inspectMac(PLAYING_SOURCE.mac), allChannels: PLAYING_SOURCE.allChannels };

  // When ?mac= is explicit, ONLY use that exact device (never substitute another device)
  if (qMac) {
    return inspectMac(qMac);
  }

  // Check total candidate count FIRST before inspecting player_caps so a shared preset
  // with 2 bound devices (only 1 having caps) NEVER misattributes the single online device!
  const candidates = new Set();
  for (const [m, pid] of Object.entries(bindings)) {
    if (pid === ACTIVE_PRESET) candidates.add(m.toLowerCase());
  }
  if (STATE?.config?.default_preset === ACTIVE_PRESET) {
    for (const d of allKnownDevices()) {
      const ml = d.mac.toLowerCase();
      if (!bindings[ml]) candidates.add(ml);
    }
    for (const m of Object.keys(caps)) {
      const ml = m.toLowerCase();
      if (!bindings[ml]) candidates.add(ml);
    }
  }
  if (candidates.size === 1) {
    const [onlyMac] = Array.from(candidates);
    return inspectMac(onlyMac);
  }
  return { known: false, mac: '', pct: null, db: null, curve: 'squeezeplay', maxRate: 0 };
}
