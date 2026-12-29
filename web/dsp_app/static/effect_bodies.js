/* Buttons below a slider for its usual values; the one that is set is marked. */
function quickValuesHtml(fid, key, val, choices, beside = '') {
  return `<div class="mojo-quick">${choices.map(([v, label]) => `
          <button type="button" class="tt-cond-btn ${val === v ? 'active' : ''}" data-action="set-fx-float-val" data-fx="${esc(fid)}" data-key="${key}" data-val="${v}">${label}</button>`).join('')}
          ${beside}
        </div>`;
}

function renderEffectBody(item, st) {
  const eng = item.engine;
  const fid = item.id;

  if (eng === 'builtin_upsampler') {
    const mode = st.mode || 'pcm192';
    const taps = Number(st.taps || 4194304);
    const win = st.window || 'wta';
    const shaper = st.shaper || 'auto';
    const dsdMod = st.dsd_modulator || 'clans-7';
    const curP = STATE?.config?.presets?.[ACTIVE_PRESET];
    const r2rOn = isR2rEffective(curP);
    const hideTaps = r2rOn || FIXED_FILTERS.has(win);
    return `
      ${r2rOn ? `<div class="fx-cfg">${esc(tr('Discrete R-2R DAC is active; tap length and filter style do not apply.'))}</div>` : ''}
      ${hideTaps ? '' : `
      <div class="voicing-group-label">${tr('Tap length')}</div>
      <div class="tap-grid num">
        ${TAP_TIERS.map(t => `
          <button type="button" class="tap-btn ${taps===t.val?'active':''}"
            data-action="set-fx-int" data-fx="${esc(fid)}" data-key="taps" data-val="${esc(t.val)}">
            <strong>${esc(t.short)}</strong><span>${esc(t.sub)}</span>
          </button>
        `).join('')}
      </div>`}
      <div class="field-grid-3">
        <div class="field">
          <label class="fld-label">${tr('Output sample rate')}</label>
          <select data-change="set-fx-str" data-fx="${esc(fid)}" data-key="mode">
            <option value="pcm192" ${mode==='pcm192'?'selected':''}>PCM 176.4 / 192 kHz · 24-bit</option>
            <option value="pcm384" ${mode==='pcm384'?'selected':''}>PCM 352.8 / 384 kHz · 24-bit</option>
            <option value="pcm768" ${mode==='pcm768'?'selected':''}>PCM 705.6 / 768 kHz · WAV</option>
            <option value="dsd256" ${mode==='dsd256'?'selected':''}>DSD256</option>
            <option value="dsd512" ${mode==='dsd512'?'selected':''}>DSD512</option>
          </select>
        </div>
        <div class="field">
          <label class="fld-label">${tr('Filter style')}</label>
          <select data-change="set-fx-str" data-fx="${esc(fid)}" data-key="window">
            <option value="wta" ${win==='wta'?'selected':''}>${tr('Chord WTA (auto)')}</option>
            <option value="fluency" ${win==='fluency'?'selected':''}>Esoteric Fluency</option>
            <option value="apodizing" ${win==='apodizing'?'selected':''}>Meridian Apodizing</option>
            <option value="gauss150" ${(win==='gauss'||win==='gauss150')?'selected':''}>Gaussian 150 dB</option>
            <option value="gauss180" ${win==='gauss180'?'selected':''}>Gaussian 180 dB</option>
            <option value="nos" ${win==='nos'?'selected':''}>${tr('NOS (no filter)')}</option>
            <option value="p20" ${win==='p20'?'selected':''}>Chord P20</option>
            <option value="q20" ${win==='q20'?'selected':''}>Chord Q20</option>
            <option value="kaiser" ${win==='kaiser'?'selected':''}>Kaiser</option>
          </select>
        </div>
        <div class="field">
          <label class="fld-label">${tr('Noise shaping')}</label>
          <select data-change="set-fx-str" data-fx="${esc(fid)}" data-key="shaper">
            <option value="auto" ${shaper==='auto'?'selected':''}>${tr('Auto')}</option>
            <option value="ns192" ${shaper==='ns192'?'selected':''}>${tr('11th-order (192k)')}</option>
            <option value="ns768" ${shaper==='ns768'?'selected':''}>${tr('15th-order (384k+)')}</option>
            <option value="tpdf" ${shaper==='tpdf'?'selected':''}>${tr('Standard dither')}</option>
            <option value="none" ${shaper==='none'?'selected':''}>${tr('Off')}</option>
          </select>
        </div>
      </div>
      ${(mode === 'dsd256' || mode === 'dsd512') ? `
      <div class="fx-opt-row">
        <label>${tr('DSD modulator')}</label>
        <select data-change="set-fx-str" data-fx="${esc(fid)}" data-key="dsd_modulator">
          <option value="clans-7" ${dsdMod==='clans-7'?'selected':''}>${tr('CLANS-7 · 7th-order')}</option>
          <option value="clans-5" ${dsdMod==='clans-5'?'selected':''}>${tr('CLANS-5 · 5th-order')}</option>
        </select>
      </div>` : ''}
    `;
  }

  if (eng === 'builtin_rme_loudness') {
    const bass = Number(st.bass_db ?? 7.0);
    const treble = Number(st.treble_db ?? 7.0);
    const ref = Number(st.ref_db ?? -30.0);
    const src = st.source || 'auto';
    const mvol = Number(st.manual_vol_db ?? -25.0);
    return `
      <div class="mojo-grid">
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Max. bass boost')} <small>70 Hz</small></div>
          ${rangeSliderHtml(0, 10, 0.5, bass, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="bass_db" data-fmt="db1"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-bass_db">+${esc(bass.toFixed(1))} dB</span></div>
        </div>
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Max. treble boost')} <small>3.5 kHz</small></div>
          ${rangeSliderHtml(0, 10, 0.5, treble, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="treble_db" data-fmt="db1"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-treble_db">+${esc(treble.toFixed(1))} dB</span></div>
        </div>
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Full compensation volume')}${aside(term('Low Vol Ref'))}</div>
          ${rangeSliderHtml(-90, -20, 1, ref, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="ref_db" data-fmt="db0"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-ref_db">${esc(ref.toFixed(0))} dB</span></div>
        </div>
        ${src === 'manual' ? `
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Manual volume')}${aside(term('Volume'))}</div>
          ${rangeSliderHtml(-120, 0, 1, mvol, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="manual_vol_db" data-fmt="db0"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-manual_vol_db">${esc(mvol.toFixed(0))} dB</span></div>
        </div>` : ''}
      </div>
      <div class="mojo-foot">
        <div class="fx-opt-row">
          <label>${tr('Volume tracking')}</label>
          <select data-change="set-fx-str" data-fx="${esc(fid)}" data-key="source">
            <option value="auto" ${src==='auto'?'selected':''}>${tr('Follow player volume')}</option>
            <option value="manual" ${src==='manual'?'selected':''}>${tr('Manual (fixed volume)')}</option>
          </select>
        </div>
      </div>
      <div class="fx-cfg" id="rme-ref-note">${tr('Full boost below {full} dB; off above {none} dB.', { full: esc(ref.toFixed(0)), none: esc((ref+20).toFixed(0)) })}</div>
    `;
  }

  if (eng === 'builtin_linkwitz') {
    const f0 = Number(st.f0 ?? 80), q0 = Number(st.q0 ?? 0.707);
    const fp = Number(st.fp ?? 40), qp = Number(st.qp ?? 0.707);
    const lt = { enabled: true, f0, q0, fp, qp };
    const dcDb = linkwitzMagDb(0, lt), peak = linkwitzPeak(lt);
    const highBoost = peak.db > 18;
    const note = {
      gain: esc((dcDb>=0?'+':'')+dcDb.toFixed(1)),
      peak_hz: esc(peak.hz.toFixed(0)),
      peak_gain: esc(peak.db.toFixed(1)),
      warning: highBoost ? tr(' Large boost; check amp and speaker limits.') : '',
    };
    return `
      <div class="field-grid">
        <div class="field">
          <label class="fld-label">${tr('Original resonance f0 (Hz)')}</label>
          <input type="number" min="10" max="500" step="1" value="${esc(f0)}" data-change="set-fx-float" data-fx="${esc(fid)}" data-key="f0" data-min="10" data-max="500">
        </div>
        <div class="field">
          <label class="fld-label">${tr('Original Q0')}</label>
          <input type="number" min="0.2" max="5" step="0.01" value="${esc(q0)}" data-change="set-fx-float" data-fx="${esc(fid)}" data-key="q0" data-min="0.2" data-max="5">
        </div>
        <div class="field">
          <label class="fld-label">${tr('Target cutoff fp (Hz)')}</label>
          <input type="number" min="10" max="500" step="1" value="${esc(fp)}" data-change="set-fx-float" data-fx="${esc(fid)}" data-key="fp" data-min="10" data-max="500">
        </div>
        <div class="field">
          <label class="fld-label">${tr('Target Qp')}</label>
          <input type="number" min="0.2" max="5" step="0.01" value="${esc(qp)}" data-change="set-fx-float" data-fx="${esc(fid)}" data-key="qp" data-min="0.2" data-max="5">
        </div>
      </div>
      <div class="fx-cfg ${highBoost ? 'is-warn' : ''}">${peak.hz
        ? tr('Lowest-frequency gain {gain} dB; peak +{peak_gain} dB near {peak_hz} Hz.{warning}', note)
        : tr('Lowest-frequency gain {gain} dB.{warning}', note)}</div>
    `;
  }

  if (eng === 'builtin_tape') {
    const drive = Number(st.drive ?? 0.5);
    const sat = Number(st.sat ?? 0.8);
    const width = Number(st.width ?? 0.17);
    const mix = Number(st.mix ?? 0.25);
    const asym = Number(st.asym ?? 0.03);
    const speed = Number(st.speed ?? 15);
    return `
      <div class="mojo-grid">
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Drive')}${aside(term('Drive'))}</div>
          ${rangeSliderHtml(0, 1, 0.01, drive, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="drive" data-fmt="f2"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-drive">${esc(drive.toFixed(2))}</span></div>
        </div>
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Tape saturation')}${aside(term('Saturation'))}</div>
          ${rangeSliderHtml(0, 1, 0.01, sat, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="sat" data-fmt="f2"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-sat">${esc(sat.toFixed(2))}</span></div>
        </div>
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Hysteresis width')}${aside(term('Width'))}</div>
          ${rangeSliderHtml(0, 0.96, 0.01, width, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="width" data-fmt="f2"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-width">${esc(width.toFixed(2))}</span></div>
        </div>
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Mix')}${aside(term('Dry/Wet'))}</div>
          ${rangeSliderHtml(0, 1, 0.01, mix, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="mix" data-fmt="pct"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-mix">${esc(fmtPct(mix))}</span></div>
        </div>
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Even harmonics')}${aside(term('Asym'))}</div>
          ${rangeSliderHtml(-0.15, 0.15, 0.01, asym, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="asym" data-fmt="f2s"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-asym">${esc((asym>=0?'+':'')+asym.toFixed(2))}</span></div>
        </div>
      </div>
      <div class="mojo-foot">
        <div class="fx-opt-row">
          <label>${tr('Tape speed')}</label>
          <select data-change="set-fx-int" data-fx="${esc(fid)}" data-key="speed">
            <option value="0" ${speed===0?'selected':''}>${tr('Off')}</option>
            <option value="15" ${speed===15?'selected':''}>15 ips</option>
            <option value="30" ${speed===30?'selected':''}>30 ips</option>
          </select>
        </div>
      </div>
    `;
  }

  if (eng === 'builtin_tube_300b') {
    const drive = Number(st.drive ?? 0.35);
    const mix = Number(st.mix ?? 0.50);
    return `
      <div class="mojo-grid">
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Drive')} <small>${tr('Full-scale power')}</small></div>
          ${rangeSliderHtml(0, 1, 0.01, drive, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="drive" data-fmt="tube_w"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-drive">${esc(fmtTubeWatts(drive))}</span></div>
        </div>
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Mix')}${aside(term('Dry/Wet'))}</div>
          ${rangeSliderHtml(0, 1, 0.01, mix, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="mix" data-fmt="pct"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-mix">${esc(fmtPct(mix))}</span></div>
        </div>
      </div>
    `;
  }

  if (eng === 'builtin_pass_h2') {
    const lvl = Number(st.level_pct ?? 0.5);
    const pol = (st.polarity === 'pos') ? 'pos' : 'neg';
    return `
      <div class="mojo-grid">
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('2nd harmonic level')}${aside(term('H2 %'))}</div>
          ${rangeSliderHtml(0, 5, 0.05, lvl, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="level_pct" data-fmt="pct2"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-level_pct">${esc(lvl.toFixed(2))}%</span></div>
        </div>
      </div>
      <div class="mojo-foot">
        <div class="fx-opt-row">
          <label>${tr('Sound character')}</label>
          <select data-change="set-fx-str" data-fx="${esc(fid)}" data-key="polarity">
            <option value="neg" ${pol==='neg'?'selected':''}>${tr('Negative phase · relaxed, deep')}</option>
            <option value="pos" ${pol==='pos'?'selected':''}>${tr('Positive phase · forward vocals')}</option>
          </select>
        </div>
      </div>
    `;
  }

  if (eng === 'builtin_pultec') {
    const lfFreq = Number(st.lf_freq ?? 60);
    const lfBoost = Number(st.lf_boost ?? 0);
    const lfAtten = Number(st.lf_atten ?? 0);
    const hfFreq = Number(st.hf_freq ?? 10000);
    const hfBoost = Number(st.hf_boost ?? 0);
    const hfBw = Number(st.hf_bw ?? 5);
    const hfAF = Number(st.hf_atten_freq ?? 10000);
    const hfAtten = Number(st.hf_atten ?? 0);
    return `
      <div class="field-grid-3">
        <div class="field">
          <label class="fld-label">${tr('Low frequency (CPS)')}</label>
          <select data-change="set-fx-int" data-fx="${esc(fid)}" data-key="lf_freq">
            ${[20,30,60,100].map(v => `<option value="${v}" ${lfFreq===v?'selected':''}>${v} Hz</option>`).join('')}
          </select>
        </div>
        <div class="field">
          <label class="fld-label">${tr('High boost frequency (KCS)')}</label>
          <select data-change="set-fx-int" data-fx="${esc(fid)}" data-key="hf_freq">
            ${[3000,4000,5000,8000,10000,12000,16000].map(v => `<option value="${v}" ${hfFreq===v?'selected':''}>${v/1000} kHz</option>`).join('')}
          </select>
        </div>
        <div class="field">
          <label class="fld-label">${tr('High attenuation freq.')}</label>
          <select data-change="set-fx-int" data-fx="${esc(fid)}" data-key="hf_atten_freq">
            ${[5000,10000,20000].map(v => `<option value="${v}" ${hfAF===v?'selected':''}>${v/1000} kHz</option>`).join('')}
          </select>
        </div>
      </div>
      <div class="mojo-grid">
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Low boost')}${aside(term('LF Boost'))}</div>
          ${rangeSliderHtml(0, 10, 0.25, lfBoost, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="lf_boost" data-fmt="f2"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-lf_boost">${esc(lfBoost.toFixed(2))}</span></div>
        </div>
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Low attenuation')}${aside(term('LF Atten'))}</div>
          ${rangeSliderHtml(0, 10, 0.25, lfAtten, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="lf_atten" data-fmt="f2"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-lf_atten">${esc(lfAtten.toFixed(2))}</span></div>
        </div>
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('High boost')}${aside(term('HF Boost'))}</div>
          ${rangeSliderHtml(0, 10, 0.25, hfBoost, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="hf_boost" data-fmt="f2"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-hf_boost">${esc(hfBoost.toFixed(2))}</span></div>
        </div>
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('High bandwidth')}${aside(term('Bandwidth'))}</div>
          ${rangeSliderHtml(0, 10, 0.5, hfBw, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="hf_bw" data-fmt="f1"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-hf_bw">${esc(hfBw.toFixed(1))}</span></div>
        </div>
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('High attenuation')}${aside(term('HF Atten'))}</div>
          ${rangeSliderHtml(0, 10, 0.25, hfAtten, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="hf_atten" data-fmt="f2"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-hf_atten">${esc(hfAtten.toFixed(2))}</span></div>
        </div>
      </div>
      <div class="mojo-foot">
        <button type="button" class="btn btn-sm btn-subtle" data-action="pultec-trick" data-fx="${esc(fid)}">${tr('Apply classic bass')}</button>
        <button type="button" class="btn btn-sm btn-ghost" data-action="pultec-reset" data-fx="${esc(fid)}">${tr('Zero')}</button>
      </div>
    `;
  }

  if (eng === 'builtin_neve_1073') {
    const drive = Number(st.drive ?? 0.45);
    const mix = Number(st.mix ?? 0.65);
    return `
      <div class="mojo-grid">
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Drive')}${aside(term('Drive'))}</div>
          ${rangeSliderHtml(0, 1, 0.01, drive, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="drive" data-fmt="pct"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-drive">${esc(fmtPct(drive))}</span></div>
        </div>
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Mix')}${aside(term('Dry/Wet'))}</div>
          ${rangeSliderHtml(0, 1, 0.01, mix, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="mix" data-fmt="pct"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-mix">${esc(fmtPct(mix))}</span></div>
        </div>
      </div>
    `;
  }

  if (eng === 'builtin_otl_hd820') {
    const rOut = Number(st.r_out ?? 43);
    const load = st.load || 'hd820', own = otlEntered(st);
    const number = (key, label, val, lo, hi) => `
        <label class="field">
          <span class="fld-label">${label}</span>
          <input type="number" class="num" min="${lo}" max="${hi}" step="1" value="${esc(val)}" data-change="set-fx-float" data-fx="${esc(fid)}" data-key="${key}" data-min="${lo}" data-max="${hi}">
        </label>`;
    return `
      <div class="field-grid">
        <label class="field">
          <span class="fld-label">${tr('Headphone model')}</span>
          <select data-change="set-fx-str" data-fx="${esc(fid)}" data-key="load">
            ${OTL_LOADS.map(([v, text]) => `<option value="${v}" ${load === v ? 'selected' : ''}>${esc(text)}</option>`).join('')}
          </select>
        </label>
        ${load === 'custom' ? `
        ${number('load_ohms', tr('Rated impedance (Ω)'), own.ohms, 16, 1000)}
        ${number('peak_ohms', tr('Bass peak impedance (Ω)'), own.peak, own.ohms, Math.min(2000, 10 * own.ohms))}
        ${number('peak_hz', tr('Bass peak frequency (Hz)'), own.hz, 20, 300)}` : ''}
      </div>
      ${load === 'custom' ? `<p class="fx-cfg fx-note">${tr('For planar headphones, set the bass peak impedance to the rated impedance.')}</p>` : ''}
      <div class="mojo-grid">
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Output impedance')}${aside(term('OTL R_out'))}</div>
          ${rangeSliderHtml(0, 120, 1, rOut, `aria-label="${tr('Output impedance (ohms)')}" data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="r_out" data-fmt="ohm"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-r_out">${esc(rOut.toFixed(0))} Ω</span></div>
        </div>
        ${quickValuesHtml(fid, 'r_out', rOut, [25, 43, 120].map(v => [v, `${v} Ω`]))}
      </div>
    `;
  }

  if (eng === 'builtin_r2r_dac') {
    const mdl = st.model || 'tda1541a';
    const mode = st.mode || 'nos';
    const mix = Number(st.mix ?? 1.0);
    const tol = Number(st.tolerance ?? 0.5);
    const outStg = Number(st.output_stage ?? 0.5);
    return `
      <div class="voicing-group-label">${tr('DAC model')}</div>
      <div class="voicing-grid">
        ${R2R_MODELS.map(m => `
          <button type="button" class="voicing-card ${mdl===m.id?'active':''}"
            data-action="set-fx-str" data-fx="${esc(fid)}" data-key="model" data-val="${esc(m.id)}">
            <div class="voicing-top">${esc(m.label)}</div>
            <div class="voicing-meta">${esc(m.meta)}</div>
          </button>
        `).join('')}
      </div>
      <div class="fx-opt-row">
        <label>${tr('Operating mode')}</label>
        <select data-change="set-fx-str" data-fx="${esc(fid)}" data-key="mode">
          <option value="nos" ${mode==='nos'?'selected':''}>${tr('NOS · no upsampling')}</option>
          <option value="os" ${mode==='os'?'selected':''}>${tr('OS · built-in upsampling')}</option>
        </select>
      </div>
      <div class="mojo-grid">
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Mix')}${aside(term('Mix'))}</div>
          ${rangeSliderHtml(0, 1, 0.01, mix, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="mix" data-fmt="pct"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-mix">${esc(fmtPct(mix))}</span></div>
        </div>
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Resistor tolerance')}${aside(term('Tolerance'))}</div>
          ${rangeSliderHtml(0, 1, 0.01, tol, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="tolerance" data-fmt="pct"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-tolerance">${esc(fmtPct(tol))}</span></div>
        </div>
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Analog output stage')}${aside(term('Output Stage'))}</div>
          ${rangeSliderHtml(0, 1, 0.01, outStg, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="output_stage" data-fmt="pct"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-output_stage">${esc(fmtPct(outStg))}</span></div>
        </div>
      </div>
    `;
  }

  if (eng === 'builtin_shellac_78') return renderShellacBody(fid, st);

  if (eng === 'builtin_turntable_vinyl') {
    const mdl = st.model || 'lp12_mc';
    const mix = Number(st.mix ?? 0.70);
    const groove = Number(st.groove ?? 0.35);
    const ct = Number(st.crosstalk ?? 0.75);
    const sub = Number(st.subsonic ?? 0);
    const def = Number(st.defects ?? 0.0);
    const wow = Number(st.wow ?? 0.0);
    const radMm = (146 - 86 * groove).toFixed(0);
    const defDb = turntablePvcDbJs(def);
    const wrms = turntableWrmsPctJs(mdl, wow, groove);
    const chipOn = (d, w) => (Math.abs(def - d) < 1e-6 && Math.abs(wow - w) < 1e-6 ? 'active' : ''); // as while dragging
    return `
      <div class="voicing-group-label">${tr('Turntable, tonearm, and cartridge')}</div>
      <div class="voicing-grid">
        ${TURNTABLE_MODELS.map(m => `
          <button type="button" class="voicing-card ${mdl===m.id?'active':''}"
            data-action="set-fx-str" data-fx="${esc(fid)}" data-key="model" data-val="${esc(m.id)}">
            <div class="voicing-top">${esc(m.label)}</div>
            <div class="voicing-meta">${esc(m.meta)}</div>
          </button>
        `).join('')}
      </div>
      <div class="mojo-grid">
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Emulation depth')} <small>${tr('100% matches hardware')}</small></div>
          ${rangeSliderHtml(0, 1, 0.01, mix, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="mix" data-fmt="pct"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-mix">${esc(fmtPct(mix))}</span></div>
        </div>
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Groove position')} <small>${tr('Outer → inner')}</small></div>
          ${rangeSliderHtml(0, 1, 0.01, groove, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="groove" data-fmt="groove"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-groove">${esc(radMm)} mm</span></div>
        </div>
        ${quickValuesHtml(fid, 'groove', groove, [[0, tr('Outer')], [0.5, tr('Middle')], [1, tr('Inner')]],
          `<span>${tr('Tracking error')} <span class="num" id="fv-${esc(fid)}-tracking">${turntableTrackingDeg(mdl, groove).toFixed(2)}°</span></span>`)}
        <div class="mojo-row">
          <div class="mojo-lbl">${tr('Channel crosstalk')}${aside(term('Crosstalk'))}</div>
          ${rangeSliderHtml(0, 1, 0.01, ct, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="crosstalk" data-fmt="pct"`)}
          <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-crosstalk">${esc(fmtPct(ct))}</span></div>
        </div>
      </div>
      <div class="mojo-foot">
        <div class="fx-opt-row">
          <label>${tr('Subsonic filter')}</label>
          <select data-change="set-fx-int" data-fx="${esc(fid)}" data-key="subsonic">
            <option value="0" ${sub===0?'selected':''}>${tr('Off')}</option>
            <option value="1" ${sub===1?'selected':''}>${tr('20 Hz · IEC standard')}</option>
          </select>
        </div>
      </div>
      <div class="tt-subbox">
        <div class="tt-subhead">
          <span class="tt-title">${tr('Record defects')}</span>
        </div>
        <div class="tt-cond-chips">
          <button type="button" class="tt-cond-btn ${chipOn(0, 0)}" data-action="tt-condition" data-fx="${esc(fid)}" data-def="0" data-wow="0">${tr('Clean (off)')}</button>
          <button type="button" class="tt-cond-btn ${chipOn(0.25, 0.20)}" data-action="tt-condition" data-fx="${esc(fid)}" data-def="0.25" data-wow="0.20">${tr('Mint pressing')}</button>
          <button type="button" class="tt-cond-btn ${chipOn(0.55, 0.45)}" data-action="tt-condition" data-fx="${esc(fid)}" data-def="0.55" data-wow="0.45">${tr('Classic record')}</button>
          <button type="button" class="tt-cond-btn ${chipOn(0.85, 0.75)}" data-action="tt-condition" data-fx="${esc(fid)}" data-def="0.85" data-wow="0.75">${tr('Vintage record')}</button>
        </div>
        <div class="mojo-grid">
          <div class="mojo-row">
            <div class="mojo-lbl">${tr('Surface defects')} <small>${tr('Hiss · dust · echo')}</small></div>
            ${rangeSliderHtml(0, 1, 0.01, def, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="defects" data-fmt="tt_def"`)}
            <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-defects">${defDb===null?tr('Off'):esc(defDb.toFixed(0)+' dBFS(A)')}</span></div>
          </div>
          <div class="mojo-row">
            <div class="mojo-lbl">${tr('Wow and flutter')}${aside(term('Wow/Flutter'))}</div>
            ${rangeSliderHtml(0, 1, 0.01, wow, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="wow" data-fmt="tt_wow"`)}
            <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-wow">${wow<=1e-9?tr('Off'):esc(wrms.toFixed(3)+'%')}</span></div>
          </div>
        </div>
      </div>
    `;
  }

  if (eng === 'builtin_voicing') {
    const vCur = VOICING_ALIASES[st.voicing] || st.voicing || 'wta-warm-iir';
    return VOICING_GROUPS.map(g => `
      <div class="voicing-group-label">${esc(g.title)}</div>
      <div class="voicing-grid">
        ${g.items.map(v => `
          <button type="button" class="voicing-card ${vCur===v.id?'active':''}"
            data-action="set-fx-str" data-fx="${esc(fid)}" data-key="voicing" data-val="${esc(v.id)}">
            <div class="voicing-top"><span class="dot" style="background:${esc(v.color)}"></span>${esc(v.label)}</div>
            <div class="voicing-meta">${esc(v.meta)}</div>
          </button>
        `).join('')}
      </div>
    `).join('');
  }

  if (eng === 'builtin_quartet_eq') {
    const gains = (Array.isArray(st.gains) && st.gains.length === 10) ? st.gains : [0,0,0,0,0,0,0,0,0,0];
    const strict = !!st.strict;
    const qHf = st.hf || 'off';
    const qLf = st.lf || 'off';
    return `
      <div class="mojo-grid">
        ${QUARTET_LABELS.map((lbl, idx) => {
          const val = quantizeQuartetGain(gains[idx]);
          const sign = val > 0 ? '+' : '';
          return `
            <div class="mojo-row">
              <div class="mojo-lbl">${esc(lbl)}</div>
              ${rangeSliderHtml(-18, 18, 0.5, val, `data-input="quartet-slide" data-fx="${esc(fid)}" data-idx="${idx}"`)}
              <div class="mojo-ctrl num">
                <button type="button" class="btn btn-xs btn-subtle" data-action="quartet-step" data-fx="${esc(fid)}" data-idx="${idx}" data-delta="-0.5">−</button>
                <span class="mojo-val" id="qv-${idx}">${esc(sign + val.toFixed(1))}</span>
                <button type="button" class="btn btn-xs btn-subtle" data-action="quartet-step" data-fx="${esc(fid)}" data-idx="${idx}" data-delta="0.5">+</button>
              </div>
            </div>
          `;
        }).join('')}
      </div>
      <div class="mojo-foot">
        <div class="fx-opt-row">
          <label>${tr('Ultrasonic filter')}</label>
          <select data-change="set-fx-str" data-fx="${esc(fid)}" data-key="hf">
            <option value="off" ${qHf==='off'?'selected':''}>${tr('Off')}</option>
            <option value="40k" ${qHf==='40k'?'selected':''}>${tr('Above 40 kHz (high-rate only)')}</option>
            <option value="18k" ${qHf==='18k'?'selected':''}>${tr('Above 18 kHz')}</option>
          </select>
        </div>
        <div class="fx-opt-row">
          <label>${tr('Subsonic filter')}</label>
          <select data-change="set-fx-str" data-fx="${esc(fid)}" data-key="lf">
            <option value="off" ${qLf==='off'?'selected':''}>${tr('Off')}</option>
            <option value="3" ${qLf==='3'?'selected':''}>${tr('Below 3 Hz')}</option>
            <option value="10" ${qLf==='10'?'selected':''}>${tr('Below 10 Hz')}</option>
            <option value="15" ${qLf==='15'?'selected':''}>${tr('Below 15 Hz')}</option>
          </select>
        </div>
        <div class="fx-opt-row">
          <label>${tr('Response style')}</label>
          <select data-change="set-fx-bool" data-fx="${esc(fid)}" data-key="strict">
            <option value="0" ${!strict?'selected':''}>${tr('Standard')}</option>
            <option value="1" ${strict?'selected':''}>${tr('No overshoot')}</option>
          </select>
        </div>
        <button type="button" class="btn btn-sm btn-ghost" data-action="quartet-reset" data-fx="${esc(fid)}">${tr('Zero all')}</button>
      </div>
    `;
  }

  if (eng === 'builtin_mojo2_eq') {
    const fit = Number(st.fit ?? 2);
    return `
      <div class="mojo-grid">
        ${MOJO2_BANDS.map(b => {
          const val = Number(st[b.key] || 0);
          const sign = val > 0 ? '+' : '';
          return `
            <div class="mojo-row">
              <div class="mojo-lbl">${esc(b.label)} <small>${esc(b.sub)}</small></div>
              ${rangeSliderHtml(-9, 9, 1, val, `data-input="mojo-slide" data-fx="${esc(fid)}" data-key="${esc(b.key)}"`)}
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
        <div class="fx-opt-row">
          <label>${tr('Curve style')}</label>
          <select data-change="set-fx-int" data-fx="${esc(fid)}" data-key="fit">
            <option value="2" ${fit===2?'selected':''}>${tr('Measured curve')}</option>
            <option value="0" ${fit===0?'selected':''}>${tr('Standard curve')}</option>
            <option value="1" ${fit===1?'selected':''}>${tr('Gentle bass')}</option>
          </select>
        </div>
        <button type="button" class="btn btn-sm btn-ghost" data-action="mojo-reset" data-fx="${esc(fid)}">${tr('Zero all')}</button>
      </div>
    `;
  }

  if (isFieldEffect(fid)) return renderFieldBody(item, st);
  if (eng === 'builtin_brir' && typeof renderBrirBody === 'function') {
    return renderBrirBody(item, st);
  }
  if (eng === 'builtin_loudness_match' && typeof renderLoudnessBody === 'function') {
    return renderLoudnessBody(item, st);
  }

  const opt = item.options;
  if (opt) {
    const curVal = st[opt.key] ?? opt.default ?? '';
    const choices = Array.isArray(opt.choices) ? opt.choices.slice() : [];
    if (curVal !== '' && !choices.some(c => c && c.value === curVal)) {
      choices.unshift({ value: curVal, label: curVal === 'off' ? tr('Off (bypass)') : String(curVal) });
    }
    return `
      <div class="fx-opt-row">
        <label>${esc(opt.label || '')}</label>
        <select data-change="set-fx-str" data-fx="${esc(fid)}" data-key="${esc(opt.key)}">
          ${choices.map(c => `<option value="${esc(c.value)}" ${curVal===c.value?'selected':''}>${esc(c.label)}</option>`).join('')}
        </select>
      </div>
    `;
  }
  return '';
}
