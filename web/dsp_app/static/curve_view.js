/* Live frequency-response SVG curve, hover crosshair, telemetry strip, and signal-chain badges. */

const rateK = hz => `${(hz / 1000).toFixed(hz % 1000 ? 1 : 0)}k`;

const peqRuleCount = () => parsePeqSpecs(STATE.peq_text || '').length;

function skippedPeq(p) {
  const peq = p.effects?.peq;
  const saved = STATE.runtime_config?.presets?.[ACTIVE_PRESET]?.effects?.peq;
  return peq?.enabled && isPlayingPreset() && PLAYING_SOURCE.peqSkipped && saved?.enabled
    && (saved.mode ?? 'minimum') === (peq.mode ?? 'minimum');
}

function renderCurveSvg() {
  const svg = document.getElementById('active-svg');
  if (!svg || !STATE) return;
  const p = STATE.config.presets[ACTIVE_PRESET];
  const vMode = effectiveVoicing(p);
  const upSt = p.effects?.wta_upsampler || {};
  const m2 = p.effects?.mojo2_uhd_dsp || {};
  const m2On = !!m2.enabled;
  const g20 = m2On ? (m2.g20 | 0) : 0, g125 = m2On ? (m2.g125 | 0) : 0;
  const g3k = m2On ? (m2.g3k | 0) : 0, g20k = m2On ? (m2.g20k | 0) : 0;
  const fit = m2.fit ?? 2;
  const qEq = p.effects?.quartet_eq || {};
  const qGainsOn = !!qEq.enabled && Array.isArray(qEq.gains) && qEq.gains.some(v => Math.abs(quantizeQuartetGain(v)) > 1e-9);
  const qFiltOn = !!qEq.enabled && ((qEq.hf && qEq.hf !== 'off') || (qEq.lf && qEq.lf !== 'off'));
  const ltSt = p.effects?.linkwitz_transform || {};
  const rmeSt = p.effects?.rme_loudness || {};
  const volInfo = resolvePreviewVolumeInfo();
  const fs = previewRate();
  const aPlan = resolvePreviewAnalogPlan(p, fs, volInfo);
  const previewRatio = aPlan.L;
  const previewFsOut = aPlan.Fo;
  const previewFsAna = aPlan.Fana;
  const de = p.effects?.deemphasis || {};
  const deForceOn = !!de.enabled && (de.mode === 'minimum' || de.mode === 'linear');
  const peqOn = !!p.effects?.peq?.enabled;
  const skipPeq = skippedPeq(p);
  const specs = peqOn && !skipPeq ? parsePeqSpecs(STATE.peq_text || '', fs) : [];
  const peqSides = (specs.some(s => s.channels !== 3) ? [1, 2] : [3]).map(side => specs.filter(s => s.channels & side));
  const pultecSt = p.effects?.pultec_eqp1a || {};
  const neveSt = p.effects?.neve_1073 || {};
  const otlSt = p.effects?.otl_hd820 || {};
  const tubeSt = p.effects?.tube_300b || {};
  const r2rSt = p.effects?.r2r_dac || {};
  const ttSt = p.effects?.turntable_vinyl || {};
  const tapeSt = p.effects?.analog_tape || {};
  const brirSt = p.effects?.brir || {};
  const pultecP = pultecPreviewParams(pultecSt, previewFsAna);
  const neveP = neve1073PreviewParams(neveSt, previewFsAna);
  const tubeP = tube300bPreviewParams(tubeSt, previewFsAna);
  const otlP = otlHd820PreviewParams(otlSt, hd820ChamberPct(p), previewFsAna);
  const tapeP = tapePreviewParams(tapeSt, previewFsAna);
  const ttDb = turntablePrepare(previewFsAna, ttSt);
  const shellacDb = shellacPrepare(previewFsAna, p.effects?.shellac_78);
  const roomOn = isBrirEffective(p) && roomAtRate(brirSt, previewFsAna);
  const fieldDb = fieldPrepareCurve(p, fs, roomOn);
  const crossfeedLevel = isEffectEffective(p, 'crossfeed') ? p.effects.crossfeed.level ?? 'low' : 'off';
  const brirPrep = typeof brirPrepareCurve === 'function' ? brirPrepareCurve(brirSt, previewFsAna) : { fn: () => 0, meta: null };

  const warnEl = document.getElementById('dual-eq-warn');
  if (warnEl) warnEl.classList.toggle('hidden', !isDualEqActive(p));

  const evalDb = (f, side = 0) => {
    const r2rVal = aPlan.dacReq ? r2rDacMagDb(f, r2rSt, fs) : 0;
    if (r2rVal === null) return null;
    return (aPlan.dacReq ? 0 : interpMagDb(f, upSt, fs, aPlan.r1))
      + r2rVal
      + voicingDb(f, vMode, previewFsAna)
      + mojo2MagDb(f, g20, g125, g3k, g20k, previewFsAna, fit)
      + (qGainsOn ? quartetEqMagDb(f, qEq.gains) : 0)
      + (qFiltOn ? quartetFilterMagDb(f, qEq, fs) : 0)
      + linkwitzMagDb(f, ltSt, fs)
      + rmeLoudnessMagDb(f, rmeSt, fs, volInfo)
      + (deForceOn ? deemphMagDb(f) : 0)
      + peqMagDb(f, peqSides[side], fs)
      + pultecMagDb(f, pultecP)
      + neve1073MagDb(f, previewFsAna, neveP)
      + tube300bMagDb(f, previewFsAna, tubeP)
      + otlHd820MagDb(f, previewFsAna, otlP)
      + tapeMagDb(f, tapeP)
      + ttDb(f)
      + shellacDb(f)
      + fieldDb(f)
      + crossfeedCentreDb(f, crossfeedLevel, previewFsAna)
      + brirPrep.fn(f);
  };

  const fMin = 20;
  // While playing, draw only the band available from the source and its decoder.
  const sourceLimit = isPlayingPreset() ? Math.min(fs / 2, PLAYING_SOURCE.passband ?? Infinity) : Infinity;
  const fMax = Math.min(80000, previewFsOut / 2, sourceLimit, aPlan.dacReq ? 0.455 * fs : Infinity);
  const titleEl = document.getElementById('chart-title-range');
  if (titleEl) {
    titleEl.textContent = aPlan.dacReq
      ? `20 Hz – ${(fMax / 1000).toFixed(1)} kHz · ${tr('{rate} preview', { rate: rateK(fs) })}`
      : `20 Hz – ${(fMax / 1000).toFixed(fMax < 25000 ? 1 : 0)} kHz`;
  }
  let lo = -6, hi = 6;
  const samples = peqSides.map((_, side) => {
    const line = [];
    for (let i = 0; i <= 180; i++) {
      const f = fMin * ((fMax / fMin) ** (i / 180));
      const db = evalDb(f, side);
      if (db === null || !Number.isFinite(db)) continue;
      line.push([f, db]);
      if (db < lo) lo = db;
      if (db > hi) hi = db;
    }
    return line;
  });
  const spanBig = (hi > 6.5 || lo < -11.5);
  const dbMin = spanBig ? -20 : -12;
  const dbMax = spanBig ? 20 : 6;
  const ticks = spanBig ? [18, 9, 0, -9, -18] : [6, 0, -6, -12];

  // Draw at the element's real pixel size so labels and strokes are never stretched.
  const W = svg.clientWidth || 340, H = svg.clientHeight || 168;
  const padL = 30, padR = 6, padT = 8, padB = 20;
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const xOf = f => padL + plotW * (Math.log10(f / fMin) / Math.log10(fMax / fMin));
  const yOf = db => padT + plotH * (1 - (Math.max(dbMin, Math.min(dbMax, db)) - dbMin) / (dbMax - dbMin));

  let out = '';
  for (const db of ticks) {
    const y = yOf(db).toFixed(1);
    out += `<line class="${db === 0 ? 'c-zero' : 'c-grid'}" x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}"/>`;
    out += `<text class="c-label" x="${padL - 6}" y="${(+y + 3.5).toFixed(1)}" text-anchor="end">${db > 0 ? '+' + db : db}</text>`;
  }
  let labelEnd = -Infinity;
  for (const f of [20, 100, 1000, 10000, 20000, 40000, 60000]) {
    if (f > fMax) continue;
    const x = xOf(f);
    out += `<line class="c-grid" x1="${x.toFixed(1)}" y1="${padT}" x2="${x.toFixed(1)}" y2="${H - padB}"/>`;
    const label = f >= 1000 ? `${f / 1000}k` : String(f);
    const width = label.length * 6.5;
    const anchor = f === 20 ? 'start' : (x + width / 2 > W ? 'end' : 'middle');
    const left = x - ({ start: 0, middle: width / 2, end: width })[anchor];
    if (left < labelEnd + 4) continue;
    labelEnd = left + width;
    out += `<text class="c-label" x="${x.toFixed(1)}" y="${H - 5}" text-anchor="${anchor}">${label}</text>`;
  }
  const [pts, right] = samples.map(line => line.map(([f, db]) => `${xOf(f).toFixed(1)},${yOf(db).toFixed(1)}`));
  const zeroY = yOf(0).toFixed(1);
  if (pts.length) {
    const x0 = pts[0].split(',')[0], x1 = pts[pts.length - 1].split(',')[0];
    out += `<polygon class="c-fill" points="${x0},${zeroY} ${pts.join(' ')} ${x1},${zeroY}"/>`;
  }
  out += `<polyline class="c-line" points="${pts.join(' ')}"/>`;
  if (right) {
    out += `<polyline class="c-line c-right" points="${right.join(' ')}"/>`;
    // Each line has its letter where the two are farthest apart.
    const [l, r] = samples, gap = i => Math.abs(l[i][1] - r[i][1]);
    const at = l.reduce((best, _, i) => (gap(i) > gap(best) ? i : best), 0);
    for (const [name, line, other] of [['L', l, r], ['R', r, l]]) {
      const y = yOf(line[at][1]) + (line[at][1] < other[at][1] ? 14 : -6);
      out += `<text class="c-label" x="${xOf(line[at][0]).toFixed(1)}" y="${Math.max(padT + 8, Math.min(H - padB - 3, y)).toFixed(1)}" text-anchor="middle">${name}</text>`;
    }
  }
  out += `<g id="svg-crosshair" class="c-cross" style="display:none;">
    <line id="svg-ch-v" x1="${padL}" y1="${padT}" x2="${padL}" y2="${H - padB}"/>
    <circle id="svg-ch-pt" cx="${padL}" cy="${zeroY}" r="3.5"/>
  </g>`;
  svg.innerHTML = out;

  const fmtDb = v => (v === null || !Number.isFinite(v)) ? '—' : `${signedNum(v, 2)} dB`;
  const d20h = evalDb(20);
  const d20k = fMax >= 20000 ? evalDb(20000) : null;
  const rateShort = aPlan.dacReq
    ? `${rateK(fs * r2rTicks(r2rSt, fs))} ${(r2rSt.mode || 'nos').toUpperCase()}`
    : (previewRatio > 1 ? `${rateK(fs)} × ${previewRatio}` : (isPlayingPreset() ? rateK(fs) : tr('Source rate')));

  const telRate = document.getElementById('tel-rate');
  const tel20 = document.getElementById('tel-20');
  const tel20k = document.getElementById('tel-20k');
  const telExLbl = document.getElementById('tel-extra-lbl');
  const telEx = document.getElementById('tel-extra');
  if (telRate) telRate.textContent = rateShort;
  if (tel20) tel20.textContent = fmtDb(d20h);
  if (tel20k) tel20k.textContent = fmtDb(d20k);
  if (telExLbl && telEx) {
    if (fMax >= 45000) {
      telExLbl.textContent = '45 kHz';
      telEx.textContent = fmtDb(evalDb(45000));
    } else {
      telExLbl.textContent = tr('Digital headroom');
      telEx.textContent = `${Number(p.headroom_db || 0).toFixed(1)} dB`;
    }
  }

  setCurveReadout('');

  LAST_CURVE_CTX = { fMin, fMax, padL, padR, plotW, W, H, stereo: !!right, evalDb, xOf, yOf };
}

/* Hover value replaces the range note in the chart heading, so the layout below never moves. */
function setCurveReadout(text) {
  const el = document.getElementById('curve-readout');
  if (el) el.textContent = text;
  const range = document.getElementById('chart-title-range');
  if (range) range.classList.toggle('hidden', Boolean(text));
}

function attachCurveSvg(svg) {
  svg.addEventListener('pointermove', handleCurveHover);
  svg.addEventListener('pointerleave', handleCurveLeave);
  if (typeof ResizeObserver !== 'function') return;
  if (attachCurveSvg.observer) attachCurveSvg.observer.disconnect();
  attachCurveSvg.observer = new ResizeObserver(() => {
    const ctx = LAST_CURVE_CTX;
    if (!svg.clientWidth || (ctx && ctx.W === svg.clientWidth && ctx.H === svg.clientHeight)) return;
    renderCurveSvg();
  });
  attachCurveSvg.observer.observe(svg);
}

function handleCurveHover(ev) {
  const ctx = LAST_CURVE_CTX;
  const svg = document.getElementById('active-svg');
  if (!ctx || !svg || typeof svg.getBoundingClientRect !== 'function') return;
  const rect = svg.getBoundingClientRect();
  if (!rect.width) return;
  const svgX = ((ev.clientX - rect.left) / rect.width) * ctx.W;
  const clamped = Math.max(ctx.padL, Math.min(ctx.W - ctx.padR, svgX));
  const frac = (clamped - ctx.padL) / ctx.plotW;
  const freq = ctx.fMin * ((ctx.fMax / ctx.fMin) ** frac);
  const db = ctx.evalDb(freq);
  if (db === null || !Number.isFinite(db)) return;
  const ch = document.getElementById('svg-crosshair');
  const ln = document.getElementById('svg-ch-v');
  const pt = document.getElementById('svg-ch-pt');
  if (ch && ln && pt) {
    const px = clamped.toFixed(1), py = ctx.yOf(db).toFixed(1);
    ln.setAttribute('x1', px);
    ln.setAttribute('x2', px);
    pt.setAttribute('cx', px);
    pt.setAttribute('cy', py);
    ch.style.display = 'inline';
  }
  const fStr = freq >= 1000 ? `${(freq / 1000).toFixed(freq >= 10000 ? 1 : 2)} kHz` : `${Math.round(freq)} Hz`;
  const value = v => Number.isFinite(v) ? signedNum(v, 2) : '—';
  setCurveReadout(ctx.stereo
    ? `${fStr} · ${tr('L {left} / R {right} dB', { left: value(db), right: value(ctx.evalDb(freq, 1)) })}`
    : `${fStr} · ${value(db)} dB`);
}

function handleCurveLeave() {
  const ch = document.getElementById('svg-crosshair');
  if (ch) ch.style.display = 'none';
  setCurveReadout('');
}

function computeActiveChain(p) {
  const eff = p.effects || {};
  const catalog = STATE.effects_catalog || [];
  const engineRank = {
    builtin_dsd_plus: 10,
    builtin_declip: 15,
    camilladsp: 20,
    sox: 21,
    cmd: 22,
    builtin_deemph: 30,
    builtin_linkwitz: 31,
    builtin_rme_loudness: 32,
    builtin_peq: 33,
    builtin_fir: 34,
    builtin_quartet_eq: 35,
    builtin_xtc: 36,
    builtin_stereo_field: 36.1,
    builtin_speaker_phase: 36.2,
    builtin_headphone_target: hd820ChamberPct(p) > 0 ? 69.1 : 36.3,
    builtin_r2r_dac: 39,
    builtin_upsampler: 40,
    builtin_mojo2_eq: 50,
    builtin_voicing: 51,
    builtin_tape: 60,
    builtin_turntable_vinyl: 60.5,
    builtin_shellac_78: 60.6,
    builtin_neve_1073: 61,
    builtin_pultec: 62,
    builtin_tube_300b: 63,
    builtin_pass_h2: 63.5,
    builtin_crossfeed: 65,
    builtin_brir: 65.2,
    builtin_otl_hd820: 69,
    builtin_loudness_match: 68,
    builtin_phase: 70,
  };
  const ordered = catalog.slice().sort((a, b) => (engineRank[a.engine] ?? 99) - (engineRank[b.engine] ?? 99));
  const activeChain = [];
  for (const it of ordered) {
    const st = eff[it.id] || {};
    if (!st.enabled || (it.engine === 'builtin_peq' && (skippedPeq(p) || !peqRuleCount()))) continue;
    if (it.engine === 'builtin_declip') {
      activeChain.push(tr('Clip repair'));
    } else if (it.engine === 'builtin_upsampler') {
      const volInfo = resolvePreviewVolumeInfo(), fs = previewRate();
      const outSpec = resolvePreviewOutputSpec(p, fs, volInfo);
      const { L, Fo, r1 } = resolvePreviewAnalogPlan(p, fs, volInfo);
      const limited = outSpec.isDsdOut ? !outSpec.dsdReachable : outSpec.capRate < resolvePreviewOutputSpec(p, fs).capRate;
      const outTag = outSpec.isDsdOut && outSpec.dsdReachable
        ? `${st.mode.toUpperCase()} ${String(st.dsd_modulator || 'clans-7').toUpperCase()}`
        : limited ? tr('{rate} (player limit {limit})', { rate: rateK(Fo), limit: rateK(outSpec.maxCap) }) : rateK(Fo);
      const win = st.window || 'wta', taps = pipelineTaps(st.taps, fs, L);
      const resolved = win !== 'wta' ? win : (L >= 16 && taps <= 1048576 ? 'q20' : 'p20'); // as the engine chooses
      // The R-2R converter has its own filter or none. Of the others only Apodizing works on a source that has the rate of the effects already.
      const filtered = !isR2rEffective(p) && (r1 > 1 || win === 'apodizing');
      activeChain.push(filtered ? `${filterLabel(resolved, taps)} · ${outTag}` : outTag);
    } else if (it.engine === 'builtin_r2r_dac') {
      const rMix = Number(st.mix ?? 1.0);
      if (rMix > 0) {
        const rm = R2R_MODELS.find(x => x.id === st.model) || R2R_MODELS[0];
        const rMode = (st.mode || 'nos').toUpperCase();
        const mixNote = rMix < 0.999 ? ` ${fmtPct(rMix)}` : '';
        activeChain.push(`${rm.short} ${rMode}${mixNote}`);
      }
    } else if (it.engine === 'builtin_voicing') {
      if ((st.voicing || 'wta-ref') === 'wta-ref') continue;
      const f = ALL_VOICINGS.find(x => x.id === (VOICING_ALIASES[st.voicing] || st.voicing));
      activeChain.push(f ? f.label : it.name);
    } else if (it.engine === 'builtin_dsd_plus') {
      activeChain.push(tr('DSD+ {band} kHz (DSD tracks only)', { band: st.mode === 'dsd-50k' ? 50 : 30 }));
    } else if (it.engine === 'builtin_quartet_eq') {
      const gs = Array.isArray(st.gains) ? st.gains : [];
      const cnt = gs.filter(v => Math.abs(quantizeQuartetGain(v)) > 1e-9).length;
      const parts = [];
      if (cnt > 0) parts.push(tr('bands: {count}', { count: cnt }));
      if (st.hf && st.hf !== 'off') parts.push(st.hf === '40k' ? 'HF 40K (>80k)' : `HF ${st.hf.toUpperCase()}`);
      if (st.lf && st.lf !== 'off') parts.push(`LF ${st.lf} Hz`);
      if (parts.length) activeChain.push(tr('Quartet EQ ({settings})', { settings: parts.join(' · ') }));
    } else if (it.engine === 'builtin_mojo2_eq') {
      const vals = [st.g20 | 0, st.g125 | 0, st.g3k | 0, st.g20k | 0];
      if (vals.some(v => v !== 0)) activeChain.push(tr('Mojo 2 EQ ({gains})', { gains: vals.map(v => (v > 0 ? '+' : '') + v).join('/') }));
    } else if (it.engine === 'builtin_rme_loudness') {
      const b = Number(st.bass_db ?? 7), treble = Number(st.treble_db ?? 7);
      const ref = Number(st.ref_db ?? -30), mvol = Number(st.manual_vol_db ?? -25);
      const manualZero = (st.source === 'manual') && (mvol >= ref + 20 - 1e-9);
      if ((b > 1e-9 || treble > 1e-9) && !manualZero) {
        activeChain.push(tr('RME loudness (+{bass}/+{treble} dB)', { bass: b.toFixed(1), treble: treble.toFixed(1) }));
      }
    } else if (it.engine === 'builtin_linkwitz') {
      const f0 = Number(st.f0 ?? 80), q0 = Number(st.q0 ?? 0.707);
      const fp = Number(st.fp ?? 40), qp = Number(st.qp ?? 0.707);
      if (Math.abs(f0 - fp) > 1e-6 || Math.abs(q0 - qp) > 1e-6) {
        activeChain.push(`Linkwitz ${f0.toFixed(0)}→${fp.toFixed(0)} Hz`);
      }
    } else if (it.engine === 'builtin_tape') {
      const mix = Number(st.mix ?? 0.25);
      if (mix > 1e-9) {
        const sp = Number(st.speed ?? 15);
        const mixPct = fmtPct(mix);
        activeChain.push(sp ? tr('Tape emulation {speed} ips ({mix})', { speed: sp, mix: mixPct }) : tr('Tape emulation ({mix})', { mix: mixPct }));
      }
    } else if (it.engine === 'builtin_neve_1073') {
      const mix = Number(st.mix ?? 0.65);
      if (mix > 1e-9) activeChain.push(tr('Neve 1073 ({mix})', { mix: fmtPct(mix) }));
    } else if (it.engine === 'builtin_pass_h2') {
      const lvl = Number(st.level_pct ?? 0.5);
      if (lvl > 1e-9) {
        const polS = st.polarity === 'pos' ? '+' : '-';
        activeChain.push(`Pass ${polS}H2 ${lvl.toFixed(2)}%`);
      }
    } else if (it.engine === 'builtin_tube_300b') {
      const mix = Number(st.mix ?? 0.50);
      if (mix > 1e-9) activeChain.push(tr('WE 300B ({mix})', { mix: fmtPct(mix) }));
    } else if (it.engine === 'builtin_pultec') {
      const lb = Number(st.lf_boost ?? 0), la = Number(st.lf_atten ?? 0);
      const hb = Number(st.hf_boost ?? 0), ha = Number(st.hf_atten ?? 0);
      if (lb > 5e-6 || la > 5e-6 || hb > 5e-6 || ha > 5e-6) {
        activeChain.push(tr('Pultec EQP-1A ({freq} Hz)', { freq: Number(st.lf_freq ?? 60) }));
      }
    } else if (it.engine === 'builtin_otl_hd820') {
      const rOut = Number(st.r_out ?? 43);
      if (rOut > 1e-9) activeChain.push(tr('OTL ({impedance} Ω)', { impedance: rOut.toFixed(0) }));
    } else if (it.engine === 'builtin_shellac_78') {
      activeChain.push(shellacLabel(st.model));
    } else if (it.engine === 'builtin_turntable_vinyl') {
      const ttm = Number(st.mix ?? 0.70), ttc = Number(st.crosstalk ?? 0.75);
      const ttd = Number(st.defects ?? 0), ttw = Number(st.wow ?? 0), tts = Number(st.subsonic ?? 0);
      if (ttm > 1e-9 || ttc > 1e-9 || tts === 1 || ttd > 1e-9 || ttw > 1e-9) {
        activeChain.push(turntableLabel(st.model));
      }
    } else if (it.engine === 'builtin_crossfeed') {
      const lv = st.level || 'low';
      if (lv !== 'off') {
        activeChain.push(lv.startsWith('meier') ? tr('Meier crossfeed') : (lv.startsWith('bs2b') ? tr('BS2B crossfeed') : tr('X-PHD ({level})', { level: lv })));
      }
    } else if (isFieldEffect(it.id)) {
      const label = fieldChainLabel(p, it.id);
      if (label) activeChain.push(label);
    } else if (it.engine === 'builtin_brir') {
      const mix = Number(st.mix ?? 1);
      if (isBrirEffective(p) && roomAtRate(st, resolvePreviewAnalogPlan(p, previewRate(), resolvePreviewVolumeInfo()).Fana)) {
        const rm = BRIR_ROOMS.find(x => x.id === (st.room || 'reference_room')) || BRIR_ROOMS[1];
        const lbl = st.room === 'custom' ? (st.wav_file || tr('Custom room')) : rm.short;
        activeChain.push(tr('BRIR {room} ({mix})', { room: lbl, mix: fmtPct(mix) }));
      }
    } else if (it.engine === 'builtin_loudness_match') {
      const dOn = st.dsp_auto_gain !== false;
      const tm = st.track_mode || 'off';
      if (dOn || tm !== 'off') {
        const parts = [];
        if (dOn) parts.push(tr('Auto'));
        const target = Number(st.target_lufs ?? -18).toFixed(0);
        if (tm !== 'off') parts.push(tm === 'album' ? tr('Album ~{target} LUFS', { target }) : tr('Track ~{target} LUFS', { target }));
        activeChain.push(tr('Loudness matching ({settings})', { settings: parts.join(' + ') }));
      }
    } else if (it.engine === 'builtin_deemph') {
      activeChain.push((st.mode || 'auto_min').startsWith('auto') ? tr('De-emphasis (auto)') : tr('De-emphasis 50/15 µs'));
    } else if (it.configured) {
      activeChain.push(it.name);
    }
  }
  return activeChain;
}

/* Heading badge and node list for the signal chain; shared by the full render and live slider updates. */
function signalChainView(p) {
  const activeChain = computeActiveChain(p);
  const hasHeadroom = Math.abs(Number(p.headroom_db || 0)) > 1e-6;
  const isBypass = activeChain.length === 0 && !hasHeadroom;
  const nodes = isBypass
    ? [{ label: tr('Source'), dim: true }, { label: tr('No active effects'), dim: false }]
    : [
        { label: tr('Source'), dim: true },
        ...(hasHeadroom ? [{ label: tr('Headroom {gain} dB', { gain: p.headroom_db }), dim: activeChain.length > 0 }] : []),
        ...activeChain.map(label => ({ label, dim: false })),
      ];
  return {
    count: activeChain.length,
    countLabel: isBypass ? tr('No active effects') : (activeChain.length ? tr('{count} active', { count: activeChain.length }) : tr('Headroom only')),
    html: nodes.map(n => `<li class="sig-node ${n.dim ? 'dim' : ''}">${esc(n.label)}</li>`).join(''),
  };
}

function updateSignalChainDom() {
  const p = STATE?.config?.presets?.[ACTIVE_PRESET];
  if (!p) return;
  const view = signalChainView(p);
  const chainEl = document.getElementById('signal-chain-wrap');
  if (chainEl) chainEl.innerHTML = view.html;
  setBadge(document.getElementById('active-count'), String(view.count), view.count ? 'on' : '', view.countLabel);
}
