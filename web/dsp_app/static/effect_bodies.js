/* What can be set on the card of each effect. Limits and usual values come from the rules; what is said of them, the steps and
 * the order stand here. */

/* ---------- Controls ---------- */
const optionsHtml = (choices, val) => choices.map(([v, text]) => `<option value="${esc(v)}" ${String(v) === String(val) ? 'selected' : ''}>${text}</option>`).join('');

/* Options under the names of their groups; a group without a name comes as it is. */
const groupsHtml = (groups, val) => groups.map(([title, items]) => {
  const options = optionsHtml(items.map(([v, text]) => [v, esc(text)]), val);
  return title ? `<optgroup label="${esc(title)}">${options}</optgroup>` : options;
}).join('');

function addToGroup(groups, title, item) {
  const group = groups.find(g => g[0] === title);
  if (group) group[1].push(item);
  else groups.push([title, [item]]);
}

/* A slider between its name and its value, which onFxFloatSlide() keeps up to date. `hint` is for the pointer. */
function sliderRowHtml(fid, st, key, label, step, fmt, { small = '', hint = '' } = {}) {
  const [lo, hi] = limitsOf(fid, key), val = st[key];
  return `
        <div class="mojo-row">
          <div class="mojo-lbl" ${hint ? `id="fl-${esc(fid)}-${key}" title="${hint}"` : ''}>${label}${small ? ` <small>${small}</small>` : ''}</div>
          ${rangeSliderHtml(lo, hi, step, val, `aria-label="${label}" data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="${key}" data-fmt="${fmt}"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-${key}">${esc(formatFxValue(val, fmt, st))}</span></div>
        </div>`;
}

/* Buttons below a slider for its usual values; the one that is set is marked. */
function quickValuesHtml(fid, key, val, choices, beside = '') {
  return `<div class="mojo-quick">${choices.map(([v, label]) => `
          <button type="button" class="tt-cond-btn ${val === v ? 'active' : ''}" data-action="set-fx-float-val" data-fx="${esc(fid)}" data-key="${key}" data-val="${v}">${label}</button>`).join('')}
          ${beside}
        </div>`;
}

/* A list with its name in the column of the sliders' names. */
function listRowHtml(fid, key, label, options, kind = 'str') {
  return `
        <label class="fx-opt-row">
          <span>${label}</span>
          <select data-change="set-fx-${kind}" data-fx="${esc(fid)}" data-key="${key}">${options}</select>
        </label>`;
}

/* A list below its name. Where it has no effect, it is grayed out and `unused` says why to the pointer. */
function listFieldHtml(fid, key, label, options, { kind = 'str', unused = '' } = {}) {
  return `
        <label class="field" ${unused ? `title="${unused}"` : ''}>
          <span class="fld-label">${label}</span>
          <select data-change="set-fx-${kind}" data-fx="${esc(fid)}" data-key="${key}" ${unused ? 'disabled data-conflict-disabled="1"' : ''}>${options}</select>
        </label>`;
}

function numberFieldHtml(fid, st, key, label, step = 1, [lo, hi] = limitsOf(fid, key)) {
  return `
        <label class="field">
          <span class="fld-label">${label}</span>
          <input type="number" class="num" min="${lo}" max="${hi}" step="${step}" value="${esc(st[key])}" data-change="set-fx-float" data-fx="${esc(fid)}" data-key="${key}" data-min="${lo}" data-max="${hi}">
        </label>`;
}

/* The models that an effect offers: the name of each and how it sounds. */
function modelCardsHtml(fid, key, label, models, current, action = m => `data-action="set-fx-str" data-key="${key}" data-val="${esc(m.id)}"`) {
  return `
      <div class="voicing-grid" role="group" aria-label="${label}">${models.map(m => `
        <button type="button" class="voicing-card ${m.id === current ? 'active' : ''}" aria-pressed="${m.id === current}" data-fx="${esc(fid)}" ${action(m)}>
          <strong>${m.color ? `<span class="dot" style="background:${esc(m.color)}"></span>` : ''}${esc(m.label)}</strong><span>${esc(m.meta)}</span>
        </button>`).join('')}
      </div>`;
}

const UPSAMPLER_MODES = [
  ['pcm192', 'PCM 176.4 / 192 kHz · 24-bit'], ['pcm384', 'PCM 352.8 / 384 kHz · 24-bit'], ['pcm768', 'PCM 705.6 / 768 kHz · WAV'],
  ['dsd256', 'DSD256'], ['dsd512', 'DSD512'],
];
const SHAPERS = [
  ['auto', tr('Auto')], ['ns192', tr('11th-order (192k)')], ['ns768', tr('15th-order (384k+)')], ['tpdf', tr('Standard dither')], ['none', tr('Off')],
];

function upsamplerFieldsHtml(fid, st) {
  const { mode, taps } = st, win = playedWindow(st.window);
  const unused = acts(STATE?.config?.presets?.[ACTIVE_PRESET], 'r2r_dac') ? tr('No effect while the R-2R DAC is on') : '';
  const tiers = TAP_TIERS.map(t => [t.val, [t.short, t.sub].filter(Boolean).join(' · ')]);
  if (!TAP_TIERS.some(t => t.val === taps)) tiers.unshift([taps, tapShortLabel(taps)]);
  // What a choice adds or takes away stands behind it, so that the list in use stays where it is.
  const fields = [
    // No oversampling rules out the OS mode of the converter, so that it can be changed at any time.
    listFieldHtml(fid, 'window', tr('Filter style'), filterMenuHtml(win), { unused: win === 'nos' ? '' : unused }),
    !hasFixedLength(win) && listFieldHtml(fid, 'taps', tr('Tap length'), optionsHtml(tiers, taps), { kind: 'int', unused }),
    listFieldHtml(fid, 'mode', tr('Output sample rate'), optionsHtml(UPSAMPLER_MODES, mode)),
    listFieldHtml(fid, 'shaper', tr('Noise shaping'), optionsHtml(SHAPERS, st.shaper)),
    mode.startsWith('dsd') && listFieldHtml(fid, 'dsd_modulator', tr('DSD modulator'), modulatorMenuHtml(st.dsd_modulator)),
  ].filter(Boolean);
  return `<div class="field-grid">${fields.join('')}</div>`;
}

/* ---------- Effects ---------- */
function renderEffectBody(item, set) {
  const eng = item.engine;
  const fid = item.id;
  const st = { ...usual(fid), ...set };
  const slider = (...args) => sliderRowHtml(fid, st, ...args);
  const percent = (key, label) => slider(key, label, 0.01, 'pct');
  const number = (...args) => numberFieldHtml(fid, st, ...args);

  if (eng === 'builtin_upsampler') return upsamplerFieldsHtml(fid, st);

  if (eng === 'builtin_rme_loudness') {
    const iso226 = st.style === 'iso226';
    return `
      <div class="field-grid">
        ${listFieldHtml(fid, 'style', tr('Curve'), optionsHtml([['rme', 'RME ADI-2'], ['iso226', tr('Equal loudness (ISO 226)')]], st.style))}
        ${listFieldHtml(fid, 'source', tr('Volume tracking'), optionsHtml([['auto', tr('Follow player volume')], ['manual', tr('Manual (fixed volume)')]], st.source))}
      </div>
      <div class="mojo-grid">
        ${iso226 ? '' : slider('bass_db', tr('Max. bass boost'), 0.5, 'db1', { small: '70 Hz' }) + slider('treble_db', tr('Max. treble boost'), 0.5, 'db1', { small: '3.5 kHz' })}
        ${slider('ref_db', tr('Full compensation volume'), 1, 'db0', { hint: rmeRangeText(st.ref_db) })}
        ${st.source === 'manual' ? slider('manual_vol_db', tr('Manual volume'), 1, 'db0') : ''}
      </div>`;
  }

  if (eng === 'builtin_linkwitz') {
    const lt = { ...st, enabled: true };
    const dcDb = linkwitzMagDb(0, lt), peak = linkwitzPeak(lt);
    const highBoost = peak.db > 18;
    const note = {
      gain: esc((dcDb>=0?'+':'')+dcDb.toFixed(1)),
      peak_hz: esc(peak.hz.toFixed(0)),
      peak_gain: esc(peak.db.toFixed(1)),
      warning: highBoost ? tr('. Large boost; check amp and speaker limits') : '',
    };
    return `
      <div class="field-grid">
        ${number('f0', tr('Original resonance f0 (Hz)'))}
        ${number('q0', tr('Original Q0'), 0.01)}
        ${number('fp', tr('Target cutoff fp (Hz)'))}
        ${number('qp', tr('Target Qp'), 0.01)}
      </div>
      <div class="fx-cfg ${highBoost ? 'is-warn' : ''}">${peak.hz
        ? tr('Lowest-frequency gain {gain} dB; peak +{peak_gain} dB near {peak_hz} Hz{warning}', note)
        : tr('Lowest-frequency gain {gain} dB{warning}', note)}</div>`;
  }

  if (eng === 'builtin_tape') {
    return `
      <div class="mojo-grid">
        ${slider('drive', tr('Drive'), 0.01, 'f2')}
        ${slider('sat', tr('Tape saturation'), 0.01, 'f2')}
        ${slider('width', tr('Hysteresis width'), 0.01, 'f2')}
        ${percent('mix', tr('Mix'))}
        ${slider('asym', tr('Even harmonics'), 0.01, 'f2s')}
      </div>
      ${listRowHtml(fid, 'speed', tr('Tape speed'), optionsHtml([[0, tr('Off')], [15, '15 ips'], [30, '30 ips']], st.speed), 'int')}`;
  }

  if (eng === 'builtin_tube_300b') {
    return `
      <div class="mojo-grid">
        ${slider('drive', tr('Full-scale power'), 0.01, 'tube_w')}
        ${percent('mix', tr('Mix'))}
      </div>`;
  }

  if (eng === 'builtin_pass_h2') {
    return `
      <div class="mojo-grid">${slider('level_pct', tr('2nd harmonic level'), 0.05, 'pct2')}</div>
      ${listRowHtml(fid, 'polarity', tr('Sound character'),
        optionsHtml([['neg', tr('Negative phase · relaxed, deep')], ['pos', tr('Positive phase · forward vocals')]], st.polarity))}`;
  }

  if (eng === 'builtin_pultec') {
    const list = (key, label, text) => listFieldHtml(fid, key, label, optionsHtml(settingsOf(fid)[key].one_of.map(v => [v, text(v)]), st[key]), { kind: 'int' });
    const kHz = v => `${v / 1000} kHz`;
    return `
      <div class="field-grid-3">
        ${list('lf_freq', tr('Low frequency'), v => `${v} Hz`)}
        ${list('hf_freq', tr('High boost frequency'), kHz)}
        ${list('hf_atten_freq', tr('High attenuation freq.'), kHz)}
      </div>
      <div class="mojo-grid">
        ${slider('lf_boost', tr('Low boost'), 0.25, 'f2')}
        ${slider('lf_atten', tr('Low attenuation'), 0.25, 'f2')}
        ${slider('hf_boost', tr('High boost'), 0.25, 'f2')}
        ${slider('hf_bw', tr('High bandwidth'), 0.5, 'f1')}
        ${slider('hf_atten', tr('High attenuation'), 0.25, 'f2')}
      </div>
      <div class="mojo-foot">
        <button type="button" class="btn btn-sm btn-subtle" data-action="pultec-trick" data-fx="${esc(fid)}">${tr('Apply classic bass')}</button>
        <button type="button" class="btn btn-sm btn-ghost" data-action="pultec-reset" data-fx="${esc(fid)}">${tr('Zero')}</button>
      </div>`;
  }

  if (eng === 'builtin_neve_1073') {
    return `
      <div class="mojo-grid">
        ${percent('drive', tr('Drive'))}
        ${percent('mix', tr('Mix'))}
      </div>`;
  }

  if (eng === 'builtin_otl_hd820') {
    const own = otlEntered(st);
    return `
      <div class="field-grid">
        ${listFieldHtml(fid, 'load', tr('Headphone model'), optionsHtml(OTL_LOADS, st.load))}
        ${st.load === 'custom' ? `
        ${number('load_ohms', tr('Rated impedance (Ω)'))}
        ${numberFieldHtml(fid, { peak_ohms: own.peak }, 'peak_ohms', tr('Bass peak impedance (Ω)'), 1, [own.ohms, own.most])}
        ${number('peak_hz', tr('Bass peak frequency (Hz)'))}` : ''}
      </div>
      ${st.load === 'custom' ? `<p class="fx-cfg fx-note">${tr('For planar headphones, set the bass peak impedance to the rated impedance')}</p>` : ''}
      <div class="mojo-grid">
        ${slider('r_out', tr('Output impedance'), 1, 'ohm')}
        ${quickValuesHtml(fid, 'r_out', st.r_out, [25, 43, 120].map(v => [v, `${v} Ω`]))}
      </div>`;
  }

  if (eng === 'builtin_r2r_dac') {
    return `
      ${modelCardsHtml(fid, 'model', tr('DAC model'), R2R_MODELS, st.model)}
      ${listRowHtml(fid, 'mode', tr('Operating mode'), optionsHtml([['nos', tr('NOS · no upsampling')], ['os', tr('OS · built-in upsampling')]], st.mode))}
      <div class="mojo-grid">
        ${percent('mix', tr('Mix'))}
        ${percent('tolerance', tr('Resistor tolerance'))}
        ${percent('output_stage', tr('Analog output stage'))}
      </div>`;
  }

  if (eng === 'builtin_shellac_78') return renderShellacBody(fid, st);

  if (eng === 'builtin_turntable_vinyl') {
    const condition = (defects, wow, label) => `
            <button type="button" class="tt-cond-btn ${Math.abs(st.defects - defects) < 1e-6 && Math.abs(st.wow - wow) < 1e-6 ? 'active' : ''}" data-action="tt-condition" data-fx="${esc(fid)}" data-def="${defects}" data-wow="${wow}">${label}</button>`;
    return `
      ${modelCardsHtml(fid, 'model', tr('Turntable, tonearm, and cartridge'), TURNTABLE_MODELS, st.model)}
      <div class="mojo-grid">
        ${percent('mix', tr('Emulation depth'))}
        ${slider('groove', tr('Groove position'), 0.01, 'groove')}
        ${quickValuesHtml(fid, 'groove', st.groove, [[0, tr('Outer')], [0.5, tr('Middle')], [1, tr('Inner')]],
          `<span>${tr('Tracking error')} <span class="num" id="fv-${esc(fid)}-tracking">${turntableTrackingDeg(st.model, st.groove).toFixed(2)}°</span></span>`)}
        ${percent('crosstalk', tr('Channel crosstalk'))}
      </div>
      ${listRowHtml(fid, 'subsonic', tr('Subsonic filter'), optionsHtml([[0, tr('Off')], [1, tr('20 Hz · IEC standard')]], st.subsonic), 'int')}
      <div class="fx-opt-row">
        <span>${tr('Record defects')}</span>
        <div class="tt-cond-chips" role="group" aria-label="${tr('Record defects')}">${condition(0, 0, tr('Clean (off)'))}${condition(0.25, 0.20, tr('Mint pressing'))}${condition(0.55, 0.45, tr('Classic record'))}${condition(0.85, 0.75, tr('Vintage record'))}
        </div>
      </div>
      <div class="mojo-grid">
        ${slider('defects', tr('Surface defects'), 0.01, 'tt_def')}
        ${slider('wow', tr('Wow and flutter'), 0.01, 'tt_wow')}
      </div>`;
  }

  if (eng === 'builtin_voicing') return modelCardsHtml(fid, 'voicing', esc(item.name), ALL_VOICINGS, VOICING_ALIASES[st.voicing] || st.voicing);

  if (eng === 'builtin_quartet_eq') {
    const [lo, hi] = limitsOf(fid, 'gains');
    return `
      <div class="mojo-grid">
        ${QUARTET_LABELS.map((lbl, idx) => {
          const val = quantizeQuartetGain(st.gains[idx]);
          const sign = val > 0 ? '+' : '';
          return `
            <div class="mojo-row">
              <div class="mojo-lbl">${esc(lbl)}</div>
              ${rangeSliderHtml(lo, hi, 0.5, val, `data-input="quartet-slide" data-fx="${esc(fid)}" data-idx="${idx}"`)}
              <div class="mojo-ctrl num">
                <button type="button" class="btn btn-xs btn-subtle" data-action="quartet-step" data-fx="${esc(fid)}" data-idx="${idx}" data-delta="-0.5">−</button>
                <span class="mojo-val" id="qv-${idx}">${esc(sign + val.toFixed(1))}</span>
                <button type="button" class="btn btn-xs btn-subtle" data-action="quartet-step" data-fx="${esc(fid)}" data-idx="${idx}" data-delta="0.5">+</button>
              </div>
            </div>
          `;
        }).join('')}
      </div>
      <div class="field-grid-3">
        ${listFieldHtml(fid, 'hf', tr('Ultrasonic filter'), optionsHtml([['off', tr('Off')], ['40k', tr('Above 40 kHz (high-rate only)')], ['18k', tr('Above 18 kHz')]], st.hf))}
        ${listFieldHtml(fid, 'lf', tr('Subsonic filter'), optionsHtml([['off', tr('Off')], ['3', tr('Below 3 Hz')], ['10', tr('Below 10 Hz')], ['15', tr('Below 15 Hz')]], st.lf))}
        ${listFieldHtml(fid, 'strict', tr('Response style'), optionsHtml([[0, tr('Standard')], [1, tr('No overshoot')]], st.strict ? 1 : 0), { kind: 'bool' })}
      </div>
      <button type="button" class="btn btn-sm btn-subtle" data-action="quartet-reset" data-fx="${esc(fid)}">${tr('Zero all')}</button>`;
  }

  if (eng === 'builtin_mojo2_eq') {
    return `
      <div class="mojo-grid">
        ${MOJO2_BANDS.map(b => {
          const val = st[b.key];
          const sign = val > 0 ? '+' : '';
          return `
            <div class="mojo-row">
              <div class="mojo-lbl">${esc(b.label)} <small>${esc(b.sub)}</small></div>
              ${rangeSliderHtml(...limitsOf(fid, b.key), 1, val, `data-input="mojo-slide" data-fx="${esc(fid)}" data-key="${esc(b.key)}"`)}
              <div class="mojo-ctrl num">
                <button type="button" class="btn btn-xs btn-subtle" data-action="mojo-step" data-fx="${esc(fid)}" data-key="${esc(b.key)}" data-delta="-1">−</button>
                <span class="mojo-val" id="mv-${esc(b.key)}">${esc(sign + val + ' dB')}</span>
                <button type="button" class="btn btn-xs btn-subtle" data-action="mojo-step" data-fx="${esc(fid)}" data-key="${esc(b.key)}" data-delta="1">+</button>
              </div>
            </div>
          `;
        }).join('')}
      </div>
      <div class="mojo-foot">
        ${listRowHtml(fid, 'fit', tr('Curve style'), optionsHtml([[2, tr('Measured curve')], [0, tr('Standard curve')], [1, tr('Gentle bass')]], st.fit), 'int')}
        <button type="button" class="btn btn-sm btn-ghost" data-action="mojo-reset" data-fx="${esc(fid)}">${tr('Zero all')}</button>
      </div>`;
  }

  if (isFieldEffect(fid)) return renderFieldBody(fid, st);
  if (eng === 'builtin_brir') return renderBrirBody(fid, st);
  if (eng === 'builtin_loudness_match') return renderLoudnessBody(fid, st);

  const opt = item.options;
  if (opt) {
    const curVal = st[opt.key] ?? opt.default ?? '';
    const choices = (Array.isArray(opt.choices) ? opt.choices : []).filter(Boolean).map(c => [c.value, esc(c.label || c.value)]);
    if (curVal !== '' && !choices.some(([v]) => v === curVal)) choices.unshift([curVal, curVal === 'off' ? tr('Off (bypass)') : esc(curVal)]);
    return listRowHtml(fid, esc(opt.key), esc(opt.label || opt.key), optionsHtml(choices, curVal));
  }
  return '';
}
