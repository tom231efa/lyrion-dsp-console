/* Sound-field effects: parameter table, rules, response preview, and card bodies.
 * Mirrors web/dsp_app/field_effects.py and src/hyper_sinc/field_fir.hpp. */

const FIELD_FX = Object.freeze({
  speaker_xtc: { mode: 'regularized', span_deg: 30, strength: 0.6 },
  stereo_field: { width_db: 4, centre: 0 },
  speaker_phase: { xo1_hz: 2500, xo1_order: 4, xo2_hz: 300, xo2_order: 0, box: 'none', box_hz: 45, box_q: 0.707 },
  headphone_target: { model: 'hd820', target: 'auto', strength: 1, bass_db: 0 },
});
const SPEAKER_FIELD_FX = ['speaker_xtc', 'stereo_field', 'speaker_phase'];

const isFieldEffect = fid => Object.prototype.hasOwnProperty.call(FIELD_FX, fid);
const fieldParams = (fid, st) => ({ ...FIELD_FX[fid], ...(st || {}) });

function isFieldEffective(p, fid) {
  const st = fieldParams(fid, p?.effects?.[fid]);
  if (!st.enabled) return false;
  if (fid === 'speaker_xtc') return st.strength > 0;
  if (fid === 'stereo_field') return st.width_db > 0 || st.centre > 0;
  if (fid === 'speaker_phase') return st.xo1_order > 0 || st.xo2_order > 0 || st.box !== 'none';
  return st.strength > 0 || st.bass_db > 0;
}

/* Percentage of the correction for the HD 820's dip alone, which the engine applies next to the output impedance. */
function hd820ChamberPct(p) {
  const st = fieldParams('headphone_target', p?.effects?.headphone_target);
  return st.enabled && st.target === 'chamber' ? 100 * st.strength : 0;
}

/* Conflicts beyond the switch groups in models_rules.js. */
function fieldConflicts(p) {
  const out = [];
  if (isBrirEffective(p)) {
    const bad = SPEAKER_FIELD_FX.filter(fid => isFieldEffective(p, fid));
    if (bad.length) out.push(tr('Binaural room (BRIR) cannot be active with {effects}', { effects: fxNames(bad) }));
  }
  return out;
}

const HEADPHONE_MODELS = { hd820: 'HD 820', hd800s: 'HD 800 S', ie900: 'IE 900' };
const HEADPHONE_PRESETS = {
  hd820_harman: [['L', 105, -2.9, 0.70], ['P', 147, -8.6, 1.79], ['P', 294, 7.6, 2.24], ['P', 5732, 1.8, 0.18], ['P', 965, -3.9, 1.74],
    ['H', 10000, -1.1, 0.70], ['P', 74, 6.7, 2.74], ['P', 69, -2.8, 0.80], ['P', 3823, 3.6, 5.33], ['P', 5091, -4.0, 5.68]],
  hd820_diffuse: [['L', 83, -11.4, 0.86], ['P', 165, -4.2, 2.08], ['P', 8718, 3.5, 5.0], ['P', 274, 8.0, 2.24], ['P', 3066, 4.7, 0.58],
    ['P', 972, -5.2, 1.13], ['P', 117, -12.0, 0.81], ['P', 5219, -5.3, 3.97], ['P', 75, 8.0, 2.13], ['H', 10616, 3.0, 0.90]],
  hd800s_harman: [['L', 105, 6.6, 0.70], ['P', 142, -2.3, 0.30], ['P', 1959, 2.5, 0.88], ['P', 5679, -4.4, 4.36], ['P', 212, -0.5, 2.36],
    ['H', 10000, -4.3, 0.70], ['P', 1043, -1.0, 2.89], ['P', 1445, 1.0, 3.43], ['P', 2640, -0.9, 4.01], ['P', 3421, 1.3, 5.47]],
  hd800s_diffuse: [['L', 87, 3.4, 0.90], ['P', 1933, 2.3, 1.11], ['P', 261, -3.2, 0.54], ['P', 8812, 4.0, 4.3], ['P', 5694, -4.9, 2.58],
    ['P', 43, -5.9, 0.44], ['P', 3343, 1.0, 5.0], ['P', 1014, -1.5, 2.32], ['P', 2503, 3.1, 0.69], ['H', 8999, 2.2, 0.90]],
  ie900_harman: [['L', 105, -2.3, 0.70], ['P', 4081, 5.0, 2.86], ['P', 204, -2.6, 1.13], ['P', 1472, -2.7, 2.33], ['P', 2956, 5.2, 2.42],
    ['H', 10000, -4.4, 0.70], ['P', 67, 0.6, 1.76], ['P', 26, -0.9, 3.19], ['P', 729, 0.4, 2.54], ['P', 376, -0.4, 2.69]],
  ie900_diffuse: [['L', 40, -14.0, 0.61], ['P', 95, 1.8, 1.20], ['P', 139, 1.2, 3.65], ['P', 88, -14.0, 0.30], ['P', 401, -1.18, 1.30],
    ['P', 1470, -8.03, 1.00], ['P', 3047, 7.46, 0.83], ['P', 5350, -4.81, 2.88], ['P', 6924, -4.43, 3.89], ['H', 7000, -3.06, 0.90]],
};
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
  if (!spec || f >= fs / 2) return 0;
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

/* Response of the whole sound-field stage for a centred sound. */
function fieldPrepareCurve(p, fs, roomOn = isBrirEffective(p)) {
  const fx = fid => fieldParams(fid, p?.effects?.[fid]);
  const xtc = isFieldEffective(p, 'speaker_xtc') ? fx('speaker_xtc') : null;
  const centre = isFieldEffective(p, 'stereo_field') ? fx('stereo_field').centre : 0;
  const bands = [];
  if (isFieldEffective(p, 'headphone_target')) {
    const st = fx('headphone_target');
    const target = st.target !== 'auto' ? st.target : (roomOn && p.effects.brir.room === 'custom' ? 'diffuse' : 'harman');
    if (st.strength > 0) (HEADPHONE_PRESETS[`${st.model}_${target}`] || []).forEach(b => bands.push([b, st.strength]));
    if (st.bass_db > 0) bands.push([['L', 105, st.bass_db, 0.70], 1]);
  }
  return f => {
    if (f >= fs / 2) return 0;
    return (xtc ? xtcCentreDb(f, xtc) : 0) + centre * centreToneDb(f)
      + bands.reduce((sum, [b, k]) => sum + k * rbjDb(b, f, fs), 0);
  };
}

/* Short label for the signal chain; empty when the effect does nothing. */
function fieldChainLabel(p, fid) {
  if (!isFieldEffective(p, fid)) return '';
  const st = fieldParams(fid, p.effects[fid]);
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
  if (st.strength > 0 && st.target !== 'chamber') labels.push(tr('{model} target curve', { model: HEADPHONE_MODELS[st.model] }));
  if (hd820ChamberPct(p)) labels.push(tr('HD 820 dip correction ({strength})', { strength: fmtPct(hd820ChamberPct(p) / 100) }));
  if (st.bass_db > 0) labels.push(tr('Bass +{gain} dB', { gain: st.bass_db }));
  return labels.join(' · ');
}

function renderFieldBody(item, raw) {
  const fid = item.id;
  const st = fieldParams(fid, raw);
  const attrs = key => `data-fx="${esc(fid)}" data-key="${key}"`;
  const slider = (key, label, small, lo, hi, step, fmt) => `
    <div class="mojo-row">
      <div class="mojo-lbl">${label}${aside(small)}</div>
      ${rangeSliderHtml(lo, hi, step, st[key], `aria-label="${label}" data-input="fx-float-slide" ${attrs(key)} data-fmt="${fmt}"`)}
      <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-${key}">${esc(formatFxValue(st[key], fmt))}</span></div>
    </div>`;
  const select = (key, label, choices, kind = 'str') => `
    <label class="field">
      <span class="fld-label">${label}</span>
      <select data-change="set-fx-${kind}" ${attrs(key)}>
        ${choices.map(([v, text]) => `<option value="${v}" ${st[key] === v ? 'selected' : ''}>${text}</option>`).join('')}
      </select>
    </label>`;
  const number = (key, label, lo, hi, step) => `
    <label class="field">
      <span class="fld-label">${label}</span>
      <input type="number" class="num" min="${lo}" max="${hi}" step="${step}" value="${esc(st[key])}" data-change="set-fx-float" ${attrs(key)} data-min="${lo}" data-max="${hi}">
    </label>`;

  if (fid === 'speaker_xtc') {
    return `
      <div class="field-grid">${select('mode', tr('Style'), [['regularized', tr('Standard · flatter tone')], ['race', 'RACE']])}</div>
      <div class="mojo-grid">
        ${slider('span_deg', tr('Speaker span angle'), term('Span'), 10, 70, 1, 'span')}
        ${slider('strength', tr('Cancellation level'), term('Strength'), 0, 1, 0.01, 'pct')}
      </div>
      <p class="fx-cfg fx-note">${tr('Enter the full L–R angle from the listening seat and stay centered.')}</p>`;
  }
  if (fid === 'stereo_field') {
    return `
      <div class="mojo-grid">
        ${slider('width_db', tr('Bass widening'), tr('Below ~600 Hz'), 0, 8, 0.5, 'db1')}
        ${slider('centre', tr('Center correction'), term('Centre'), 0, 1, 0.01, 'pct')}
      </div>`;
  }
  if (fid === 'speaker_phase') {
    const orders = [[0, tr('Off')], [2, 'LR2 · 12 dB/oct'], [4, 'LR4 · 24 dB/oct'], [8, 'LR8 · 48 dB/oct']];
    const boxed = st.box !== 'none';
    const boxNote = st.box === 'sealed' ? tr(' With Linkwitz transform, enter target fp and Qp.') : '';
    return `
      <div class="field-grid">
        ${select('xo1_order', tr('Crossover 1'), orders, 'int')}${number('xo1_hz', tr('Crossover 1 freq. (Hz)'), 40, 12000, 10)}
        ${select('xo2_order', tr('Crossover 2'), orders, 'int')}${number('xo2_hz', tr('Crossover 2 freq. (Hz)'), 40, 12000, 10)}
        ${select('box', tr('Enclosure'), [['none', tr('No correction')], ['sealed', tr('Sealed')], ['vented', tr('Ported')]])}
        ${boxed ? number('box_hz', st.box === 'sealed' ? tr('System resonance Fc (Hz)') : tr('Tuning frequency Fb (Hz)'), 20, 200, 1) : ''}
        ${st.box === 'sealed' ? number('box_q', tr('System Qtc'), 0.3, 2, 0.01) : ''}
      </div>
      <p class="fx-cfg fx-note">${tr('Use speaker specs (Linkwitz-Riley only); wrong values degrade transients.{box_note}', { box_note: boxNote })}</p>`;
  }
  return `
    <div class="field-grid">
      ${select('model', tr('Headphone model'), Object.entries(HEADPHONE_MODELS).map(([id, name]) => [id, `Sennheiser ${name}`]))}
      ${select('target', tr('Target curve'), [['auto', tr('Auto (recommended)')], ['harman', 'Harman'], ['diffuse', tr('Diffuse field')],
        ...(st.model === 'hd820' ? [['chamber', tr('Dip correction only')]] : [])])}
    </div>
    <div class="mojo-grid">
      ${slider('strength', tr('Correction level'), term('Strength'), 0, 1, 0.01, 'pct')}
      ${slider('bass_db', tr('Extra bass'), '', 0, 6, 0.5, 'db1')}
    </div>
    <p class="fx-cfg fx-note">${tr('Auto uses diffuse field with an imported room, and Harman otherwise.')}</p>`;
}
