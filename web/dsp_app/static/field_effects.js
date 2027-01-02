/* Sound-field effects: response preview, labels and card bodies. The response mirrors src/hyper_sinc/field_fir.hpp. */

const isFieldEffect = fid => fid === 'headphone_target' || RULES.groups.soundstage.includes(fid);

/* Percentage of the correction for the HD 820's dip alone, which the engine applies next to the output impedance. */
function hd820ChamberPct(p) {
  const st = settings(p, 'headphone_target');
  return st.enabled && st.target === 'chamber' ? 100 * st.strength : 0;
}

const headphone = id => (STATE?.headphones || []).find(h => h.id === id);

/* The sections that play for a target, as chosen() in headphones.py has it. Without a file there are none. */
function headphoneBands({ model, target }, measuredRoom = false) {
  const wanted = { auto: measuredRoom ? ['diffuse', '', 'harman'] : ['harman', '', 'diffuse'], chamber: [] }[target] || [target, ''];
  const curves = headphone(model)?.curves || {};
  return curves[wanted.find(t => curves[t])] || [];
}

/* The targets that can be chosen for a headphone besides the automatic one. */
function headphoneTargets(st) {
  const { one_of, only } = settingsOf('headphone_target').target;
  return one_of.filter(t => headphone(st.model)?.curves[t] || (only[t] && holds(only[t], st)));
}

const CENTRE_TONE_HZ = [630, 800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000, 6300, 8000, 10000, 12500, 14000, 16000];
const CENTRE_TONE_DB = [0, -0.2, -0.3, 0.1, -0.1, 0.5, 0.2, 0.15, -0.85, -1.6, -1.4, -0.4, -0.2, 0.8, -0.4, -1.1];

/* Magnitude in dB of one RBJ cookbook section. */
function rbjDb([type, hz, gainDb, q], f, fs) {
  const A = 10 ** (gainDb / 40), w0 = 2 * Math.PI * Math.min(hz, 0.49 * fs) / fs;
  const c = Math.cos(w0), al = Math.sin(w0) / (2 * q);
  let n, d;
  if (type === 'P') {
    n = [1 + al * A, -2 * c, 1 - al * A];
    d = [1 + al / A, -2 * c, 1 - al / A];
  } else {
    const s = type === 'L' ? 1 : -1, sq = 2 * Math.sqrt(A) * al;
    n = [A * (A + 1 - s * (A - 1) * c + sq), s * 2 * A * (A - 1 - s * (A + 1) * c), A * (A + 1 - s * (A - 1) * c - sq)];
    d = [A + 1 + s * (A - 1) * c + sq, -s * 2 * (A - 1 + s * (A + 1) * c), A + 1 + s * (A - 1) * c - sq];
  }
  const w = 2 * Math.PI * f / fs, c1 = Math.cos(w), s1 = Math.sin(w), c2 = Math.cos(2 * w), s2 = Math.sin(2 * w);
  const pow = k => (k[0] + k[1] * c1 + k[2] * c2) ** 2 + (k[1] * s1 + k[2] * s2) ** 2;
  return 10 * Math.log10(pow(n) / pow(d));
}

function centreToneDb(f) {
  const last = CENTRE_TONE_HZ.length - 1;
  if (f <= CENTRE_TONE_HZ[0]) return CENTRE_TONE_DB[0];
  if (f >= CENTRE_TONE_HZ[last]) return CENTRE_TONE_DB[last];
  const i = CENTRE_TONE_HZ.findIndex(hz => f < hz) - 1;
  const t = Math.log(f / CENTRE_TONE_HZ[i]) / Math.log(CENTRE_TONE_HZ[i + 1] / CENTRE_TONE_HZ[i]);
  return CENTRE_TONE_DB[i] + t * (CENTRE_TONE_DB[i + 1] - CENTRE_TONE_DB[i]);
}

/* Far ear against near ear per unit sine of the loudspeaker's angle, ten nodes per decade from 200 Hz to 8 kHz. */
const FAR_EAR_LOSS_DB = [2.1, 2.4, 3.5, 5.7, 8.8, 8.9, 11.6, 19.0, 9.7, 11.8, 16.5, 16.3, 15.3, 20.4, 22.4, 28.5, 24.7];
const FAR_EAR_DELAY_US = [842, 859, 875, 859, 752, 672, 780, 513, 508, 567, 553, 501, 526, 511, 506, 501, 497];

/* What crosstalk cancellation does to a centred sound, in dB. */
function xtcCentreDb(f, st) {
  if (f <= 180 || f >= 27500) return 0;
  const race = st.mode === 'race', beta = race ? 0 : 0.05;
  const sine = Math.sin(st.span_deg * Math.PI / 360);
  const pos = Math.max(0, Math.min(16, 10 * Math.log10(f) - 23)), i = Math.min(Math.floor(pos), 15);
  const at = v => sine * (v[i] + (pos - i) * (v[i + 1] - v[i]));
  const rise = Math.min(1, Math.log2(f / 180));
  const a = st.strength * (2 - st.strength) * rise * rise * (3 - 2 * rise) * Math.exp(-0.5 * (f / 5500) ** 2)
    * 10 ** (-Math.max(at(FAR_EAR_LOSS_DB), race ? 1.5 : 0) / 20);
  const phase = -2e-6 * Math.PI * f * at(FAR_EAR_DELAY_US);
  const m = Math.hypot(1 + a * Math.cos(phase), a * Math.sin(phase));
  return 20 * Math.log10((1 + beta) * m ** 1.5 / (m * m + beta));
}

/* What a crossfeed does to a centred sound, in dB: only X-PHD and the plain BS2B settings change it. Mirrors ExtendedCrossfeed. */
function crossfeedCentreDb(f, level, fs) {
  const spec = {
    low: [650, 9.5], mid: [700, 6], high: [700, 4.5],
    'bs2b-default': [700, 4.5], 'bs2b-cmoy': [700, 6], 'bs2b-jmeier': [650, 9.5],
  }[level];
  if (!spec || f > fs / 2) return 0;
  const [fc, feed] = spec, u = -3 - 5 * feed / 6;
  const G = 10 ** (u / 20), D = 1 - 10 ** ((-3 + feed / 6) / 20);
  const fh = fc * 2 ** ((u - 20 * Math.log10(D)) / 12);
  if (!level.startsWith('bs2b')) {
    const t = Math.tan(Math.PI * f / fs), a = t / Math.tan(Math.PI * fc / fs), b = t / Math.tan(Math.PI * fh / fs);
    const l = G / (1 + a * a), h = D / (1 + b * b);
    return 20 * Math.log10(Math.hypot(1 + l - h, a * l - b * h) / (1 - D + G));
  }
  const p = Math.exp(-2 * Math.PI * fc / fs), q = Math.exp(-2 * Math.PI * fh / fs);
  const c = Math.cos(2 * Math.PI * f / fs), s = Math.sin(2 * Math.PI * f / fs);
  // hp + lp over the common denominator (1 - q/z)(1 - p/z)
  const h0 = 1 - D * (1 - q), l0 = G * (1 - p);
  const n = [h0 + l0, -(q + h0 * p + l0 * q), q * p], d = [1, -(p + q), p * q];
  const mag = k => Math.hypot(k[0] + k[1] * c + k[2] * (2 * c * c - 1), k[1] * s + k[2] * 2 * s * c);
  return 20 * Math.log10(mag(n) / mag(d) / (1 - D + G));
}

/* Response of the whole sound-field stage for a centred sound, with the centres of its filters. */
function fieldPrepareCurve(p, fs, roomOn = acts(p, 'brir')) {
  const xtc = acts(p, 'speaker_xtc') ? settings(p, 'speaker_xtc') : null;
  const centre = acts(p, 'stereo_field') ? settings(p, 'stereo_field').centre : 0;
  const bands = [];
  if (acts(p, 'headphone_target')) {
    const st = settings(p, 'headphone_target');
    if (st.strength > 0) headphoneBands(st, roomOn && settings(p, 'brir').room === 'custom').forEach(b => bands.push([b, st.strength]));
    if (st.bass_db > 0) bands.push([['L', 105, st.bass_db, 0.70], 1]);
  }
  const db = f => {
    if (f > fs / 2) return 0;
    return (xtc ? xtcCentreDb(f, xtc) : 0) + centre * centreToneDb(f)
      + bands.reduce((sum, [b, k]) => sum + k * rbjDb(b, f, fs), 0);
  };
  db.centres = bands.map(([[, hz]]) => Math.min(hz, 0.49 * fs));
  return db;
}

/* Short label for the signal chain. Empty for a headphone without a file, unless there is more bass. */
function fieldChainLabel(p, fid) {
  const st = settings(p, fid);
  if (fid === 'speaker_xtc') return tr('Crosstalk cancellation {angle}° ({strength})', { angle: st.span_deg.toFixed(0), strength: fmtPct(st.strength) });
  if (fid === 'stereo_field') {
    const parts = [];
    if (st.width_db > 0) parts.push(tr('Bass +{gain} dB', { gain: st.width_db.toFixed(1) }));
    if (st.centre > 0) parts.push(tr('Center {strength}', { strength: fmtPct(st.centre) }));
    return tr('Stereo soundstage ({settings})', { settings: parts.join(' · ') });
  }
  if (fid === 'speaker_phase') {
    const xo = [1, 2].filter(i => st[`xo${i}_order`] > 0).map(i => `${st[`xo${i}_hz`]} Hz`);
    return tr('Phase linearization ({settings})', { settings: [...xo, st.box !== 'none' && tr('Enclosure')].filter(Boolean).join(' · ') });
  }
  const labels = [];
  if (st.strength > 0 && headphoneBands(st).length) labels.push(tr('{model} target curve', { model: headphone(st.model).short || headphone(st.model).name }));
  if (hd820ChamberPct(p)) labels.push(tr('HD 820 dip correction ({strength})', { strength: fmtPct(st.strength) }));
  if (st.bass_db > 0) labels.push(tr('Bass +{gain} dB', { gain: st.bass_db }));
  return labels.join(' · ');
}

/* The headphones by group. One without a file is not among them: the list shows that nothing is chosen. */
function headphoneMenuHtml(model) {
  const groups = [];
  for (const h of STATE?.headphones || []) addToGroup(groups, h.group || (h.own ? tr('Custom') : ''), [h.id, h.name]);
  return (headphone(model) ? '' : '<option selected hidden></option>') + groupsHtml(groups, model);
}

function renderFieldBody(fid, st) {
  const slider = (...args) => sliderRowHtml(fid, st, ...args);
  const number = (...args) => numberFieldHtml(fid, st, ...args);
  const list = (key, label, choices, kind) => listFieldHtml(fid, key, label, optionsHtml(choices, st[key]), { kind });

  if (fid === 'speaker_xtc') {
    return `
      <div class="field-grid">${list('mode', tr('Style'), [['regularized', tr('Standard · flatter tone')], ['race', 'RACE']])}</div>
      <div class="mojo-grid">
        ${slider('span_deg', tr('Speaker span angle'), 1, 'span')}
        ${slider('strength', tr('Cancellation level'), 0.01, 'pct')}
      </div>
      <p class="fx-cfg fx-note">${tr('Enter the full L–R angle from the listening seat and stay centered')}</p>`;
  }
  if (fid === 'stereo_field') {
    return `
      <div class="mojo-grid">
        ${slider('width_db', tr('Bass widening'), 0.5, 'db1', { small: tr('Below ~600 Hz') })}
        ${slider('centre', tr('Center correction'), 0.01, 'pct')}
      </div>`;
  }
  if (fid === 'speaker_phase') {
    const orders = [[0, tr('Off')], [2, 'LR2 · 12 dB/oct'], [4, 'LR4 · 24 dB/oct'], [8, 'LR8 · 48 dB/oct']];
    const boxed = st.box !== 'none';
    const boxNote = st.box === 'sealed' ? tr('. With Linkwitz transform, enter target fp and Qp') : '';
    return `
      <div class="field-grid">
        ${list('xo1_order', tr('Crossover 1'), orders, 'int')}${number('xo1_hz', tr('Crossover 1 freq. (Hz)'), 10)}
        ${list('xo2_order', tr('Crossover 2'), orders, 'int')}${number('xo2_hz', tr('Crossover 2 freq. (Hz)'), 10)}
        ${list('box', tr('Enclosure'), [['none', tr('No correction')], ['sealed', tr('Sealed')], ['vented', tr('Ported')]])}
        ${boxed ? number('box_hz', st.box === 'sealed' ? tr('System resonance Fc (Hz)') : tr('Tuning frequency Fb (Hz)')) : ''}
        ${st.box === 'sealed' ? number('box_q', tr('System Qtc'), 0.01) : ''}
      </div>
      <p class="fx-cfg fx-note">${tr('Use speaker specs (Linkwitz-Riley only); wrong values degrade transients{box_note}', { box_note: boxNote })}</p>`;
  }
  const offered = headphoneTargets(st);
  const targets = [['auto', tr('Auto (recommended)')], ['harman', 'Harman'], ['diffuse', tr('Diffuse field')], ['chamber', tr('Dip correction only')]]
    .filter(([t]) => ['auto', st.target, ...offered].includes(t));
  return `
    <div class="field-grid">
      ${listFieldHtml(fid, 'model', tr('Headphone model'), headphoneMenuHtml(st.model))}
      ${offered.length ? list('target', tr('Target curve'), targets) : ''}
    </div>
    <div class="mojo-grid">
      ${slider('strength', tr('Correction level'), 0.01, 'pct')}
      ${slider('bass_db', tr('Extra bass'), 0.5, 'db1')}
    </div>`;
}
