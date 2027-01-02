/* Frequency-response curve with its reading under the pointer, and the chain of active effects. */

const rateK = hz => `${(hz / 1000).toFixed(hz % 1000 ? 1 : 0)}k`;

const peqRuleCount = () => parsePeqSpecs(STATE.peq_text || '').length;

function skippedPeq(p) {
  const saved = STATE.runtime_config?.presets?.[ACTIVE_PRESET];
  return isOn(p, 'peq') && isPlayingPreset() && PLAYING_SOURCE.peqSkipped && isOn(saved, 'peq') && settings(saved, 'peq').mode === settings(p, 'peq').mode;
}

function renderCurveSvg() {
  const svg = document.getElementById('active-svg');
  if (!svg || !STATE) return;
  const p = STATE.config.presets[ACTIVE_PRESET];
  const state = fid => ({ enabled: false, ...settings(p, fid) });
  const voicing = acts(p, 'chord_voicing') ? state('chord_voicing').voicing : 'wta-ref';
  const upsampler = state('wta_upsampler'), converter = state('r2r_dac'), linkwitz = state('linkwitz_transform'), loudness = state('rme_loudness');
  const mojo2 = state('mojo2_uhd_dsp'), quartet = state('quartet_eq'), room = state('brir'), deemphasis = state('deemphasis');
  const volInfo = resolvePreviewVolumeInfo();
  const fs = previewRate();
  const aPlan = resolvePreviewAnalogPlan(p, fs, volInfo);
  const previewFsOut = aPlan.Fo;
  const previewFsAna = aPlan.Fana;
  const deForceOn = deemphasis.enabled && !deemphasis.mode.startsWith('auto');
  const specs = isOn(p, 'peq') && !skippedPeq(p) ? parsePeqSpecs(STATE.peq_text || '', fs) : [];
  const peqSides = (specs.some(s => s.channels !== 3) ? [1, 2] : [3]).map(side => specs.filter(s => s.channels & side));
  const pultecP = pultecPreviewParams(state('pultec_eqp1a'), previewFsAna);
  const neveP = neve1073PreviewParams(state('neve_1073'), previewFsAna);
  const tubeP = tube300bPreviewParams(state('tube_300b'), previewFsAna);
  const otlP = otlHd820PreviewParams(state('otl_hd820'), hd820ChamberPct(p), previewFsAna);
  const tapeP = tapePreviewParams(state('analog_tape'), previewFsAna);
  const ttDb = turntablePrepare(previewFsAna, state('turntable_vinyl'));
  const shellacDb = shellacPrepare(previewFsAna, state('shellac_78'));
  const fieldDb = fieldPrepareCurve(p, fs, acts(p, 'brir') && roomAtRate(room, previewFsAna));
  const crossfeed = acts(p, 'crossfeed') ? state('crossfeed').level : 'off';
  const brirPrep = brirPrepareCurve(room, previewFsAna);

  const evalDb = (f, side = 0) => {
    const r2rVal = aPlan.dacReq ? r2rDacMagDb(f, converter, fs) : 0;
    if (r2rVal === null) return null;
    const own = Math.min(f, fs / 2); // what works at the rate of the track goes on above half of it as it ends there
    return (aPlan.dacReq ? 0 : interpMagDb(f, upsampler, fs, aPlan.r1))
      + r2rVal
      + voicingDb(f, voicing, previewFsAna)
      + (mojo2.enabled ? mojo2MagDb(f, mojo2.g20, mojo2.g125, mojo2.g3k, mojo2.g20k, previewFsAna, mojo2.fit) : 0)
      + (quartet.enabled ? quartetEqMagDb(f, quartet.gains) : 0)
      + quartetFilterMagDb(f, quartet, fs)
      + linkwitzMagDb(f, linkwitz, fs)
      + rmeLoudnessMagDb(own, loudness, fs, volInfo)
      + (deForceOn ? deemphMagDb(f) : 0)
      + peqMagDb(own, peqSides[side], fs)
      + pultecMagDb(f, pultecP)
      + neve1073MagDb(f, previewFsAna, neveP)
      + tube300bMagDb(f, previewFsAna, tubeP)
      + otlHd820MagDb(f, previewFsAna, otlP)
      + tapeMagDb(f, tapeP)
      + ttDb(f)
      + shellacDb(f)
      + fieldDb(own)
      + crossfeedCentreDb(f, crossfeed, previewFsAna)
      + brirPrep.fn(f);
  };

  const fMin = 20;
  // While playing, draw only the band available from the source and its decoder.
  const sourceLimit = isPlayingPreset() ? Math.min(fs / 2, PLAYING_SOURCE.passband ?? Infinity) : Infinity;
  const fMax = Math.min(80000, previewFsOut / 2, sourceLimit, aPlan.dacReq ? 0.455 * fs : Infinity);
  // Also at the centre of each filter: a narrow one would not show its depth between two points.
  const points = [...specs.map(s => s.freq), ...fieldDb.centres].filter(f => f > fMin && f < fMax);
  for (let i = 0; i <= 180; i++) points.push(fMin * ((fMax / fMin) ** (i / 180)));
  points.sort((a, b) => a - b);
  let lo = -6, hi = 6;
  const samples = peqSides.map(() => []);
  for (const f of points) {
    const levels = peqSides.map((_, side) => evalDb(f, side));
    if (!levels.every(Number.isFinite)) continue; // both lines have the same points
    levels.forEach((db, side) => samples[side].push([f, db]));
    lo = Math.min(lo, ...levels);
    hi = Math.max(hi, ...levels);
  }
  const spanBig = (hi > 6.1 || lo < -11.5);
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
  if (right?.length) {
    out += `<polyline class="c-line c-right" points="${right.join(' ')}"/>`;
    // The letters stand above and below the two lines where these are farthest apart on the chart. Rounding does not move them.
    const [l, r] = samples.map(line => line.map(([, db]) => yOf(db))), gap = i => Math.abs(l[i] - r[i]);
    const at = l.reduce((best, _, i) => (gap(i) > gap(best) + 1e-9 ? i : best), 0);
    const x = xOf(samples[0][at][0]).toFixed(1), lower = l[at] > r[at] ? 'L' : 'R';
    const low = Math.max(padT + 20, Math.min(H - padB - 3, Math.max(l[at], r[at]) + 14));
    const high = Math.max(padT + 8, Math.min(low - 12, Math.min(l[at], r[at]) - 6));
    for (const name of ['L', 'R']) out += `<text class="c-label" x="${x}" y="${(name === lower ? low : high).toFixed(1)}" text-anchor="middle">${name}</text>`;
  }
  out += `<g id="svg-crosshair" class="c-cross" style="display:none;">
    <line id="svg-ch-v" x1="${padL}" y1="${padT}" x2="${padL}" y2="${H - padB}"/>
    <circle id="svg-ch-pt" cx="${padL}" cy="${zeroY}" r="3.5"/>
  </g>`;
  svg.innerHTML = out;

  // A converter without oversampling depends on the rate of the track; before one plays, the curve is that of a CD.
  CHART_NOTE = aPlan.dacReq && !isPlayingPreset() ? tr('{rate} preview', { rate: rateK(fs) }) : '';
  setCurveReadout('');

  LAST_CURVE_CTX = { fMin, fMax, padL, padR, plotW, W, H, stereo: !!right, evalDb, xOf, yOf };
}

/* In the corner of the chart: the value under the pointer, or else what the curve is for. */
let CHART_NOTE = '';
function setCurveReadout(text) {
  const el = document.getElementById('chart-note');
  if (el) el.textContent = text || CHART_NOTE;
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

/* The names in the order of processing. */
function computeActiveChain(p) {
  const catalog = STATE.effects_catalog || [];
  const engineRank = {
    builtin_dsd_plus: 10,
    builtin_declip: 15,
    sox: 21,
    cmd: 22,
    builtin_deemph: 30,
    builtin_linkwitz: 31,
    builtin_rme_loudness: 32,
    builtin_peq: 33,
    builtin_quartet_eq: 35,
    builtin_xtc: 36,
    builtin_stereo_field: 36.1,
    builtin_speaker_phase: 36.2,
    builtin_headphone_target: hd820ChamberPct(p) > 0 ? 69.1 : 36.3,
    builtin_fir: 37,
    camilladsp: 37,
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
  const without = conflictsOf(p).map(([rule]) => rule.without); // a preset of an older version, which plays without them
  const activeChain = [], rate = isPlayingPreset() ? PLAYING_SOURCE.rate : 0;
  for (const it of ordered) {
    if (!acts(p, it.id, rate) || without.includes(it.id) || (it.engine === 'builtin_peq' && (skippedPeq(p) || !peqRuleCount()))) continue;
    const st = settings(p, it.id, rate);
    if (it.engine === 'builtin_declip') {
      if (!(isPlayingPreset() && PLAYING_SOURCE.notStereo)) activeChain.push(tr('Clip repair'));
    } else if (it.engine === 'builtin_upsampler') {
      const volInfo = resolvePreviewVolumeInfo(), fs = previewRate();
      const outSpec = resolvePreviewOutputSpec(p, fs, volInfo);
      const { L, Fo, r1 } = resolvePreviewAnalogPlan(p, fs, volInfo);
      const limited = outSpec.isDsdOut ? !outSpec.dsdReachable : outSpec.capRate < resolvePreviewOutputSpec(p, fs, { allChannels: volInfo.allChannels }).capRate;
      const outTag = outSpec.isDsdOut && outSpec.dsdReachable
        ? `${st.mode.toUpperCase()} ${modulatorLabel(playedModulator(st.dsd_modulator, outSpec.reqDsdRate / Fo))}`
        : limited ? tr('{rate} (player limit {limit})', { rate: rateK(Fo), limit: rateK(outSpec.maxCap) }) : rateK(Fo);
      const win = playedWindow(st.window), taps = pipelineTaps(st.taps, fs, L);
      const resolved = win !== 'wta' ? win : (L >= 16 && taps <= 1048576 ? 'q20' : 'p20'); // as the engine chooses
      // The R-2R converter has its own filter or none. Most others do nothing on a source that has the rate of the effects already.
      const filtered = !acts(p, 'r2r_dac') && worksAt(win, fs, r1);
      activeChain.push(filtered ? `${filterLabel(resolved, taps)} · ${outTag}` : outTag);
    } else if (it.engine === 'builtin_r2r_dac') {
      const rm = R2R_MODELS.find(x => x.id === st.model);
      activeChain.push(`${rm.short} ${st.mode.toUpperCase()}${st.mix < 0.999 ? ` ${fmtPct(st.mix)}` : ''}`);
    } else if (it.engine === 'builtin_voicing') {
      const f = ALL_VOICINGS.find(x => x.id === (VOICING_ALIASES[st.voicing] || st.voicing));
      activeChain.push(f ? f.label : it.name);
    } else if (it.engine === 'builtin_dsd_plus') {
      const most = resolvePreviewVolumeInfo().maxRate;
      if (!most || most >= 176400) activeChain.push(`DSD+ ${st.mode === 'dsd-50k' ? 50 : 30} kHz`);
    } else if (it.engine === 'builtin_quartet_eq') {
      const count = st.gains.filter(quantizeQuartetGain).length;
      const parts = [];
      if (count) parts.push(tr('bands: {count}', { count }));
      if (st.hf !== 'off') parts.push(st.hf === '40k' ? 'HF 40K (>80k)' : `HF ${st.hf.toUpperCase()}`);
      if (st.lf !== 'off') parts.push(`LF ${st.lf} Hz`);
      activeChain.push(tr('Quartet EQ ({settings})', { settings: parts.join(' · ') }));
    } else if (it.engine === 'builtin_mojo2_eq') {
      activeChain.push(tr('Mojo 2 EQ ({gains})', { gains: MOJO2_BANDS.map(({ key }) => (st[key] > 0 ? '+' : '') + st[key]).join('/') }));
    } else if (it.engine === 'builtin_rme_loudness') {
      activeChain.push(st.style === 'iso226' ? tr('ISO 226 loudness')
        : tr('RME loudness (+{bass}/+{treble} dB)', { bass: st.bass_db.toFixed(1), treble: st.treble_db.toFixed(1) }));
    } else if (it.engine === 'builtin_linkwitz') {
      activeChain.push(`Linkwitz ${st.f0.toFixed(0)}→${st.fp.toFixed(0)} Hz`);
    } else if (it.engine === 'builtin_tape') {
      const mix = fmtPct(st.mix);
      activeChain.push(st.speed ? tr('Tape emulation {speed} ips ({mix})', { speed: st.speed, mix }) : tr('Tape emulation ({mix})', { mix }));
    } else if (it.engine === 'builtin_neve_1073') {
      activeChain.push(tr('Neve 1073 ({mix})', { mix: fmtPct(st.mix) }));
    } else if (it.engine === 'builtin_pass_h2') {
      activeChain.push(`Pass ${st.polarity === 'pos' ? '+' : '-'}H2 ${st.level_pct.toFixed(2)}%`);
    } else if (it.engine === 'builtin_tube_300b') {
      activeChain.push(tr('WE 300B ({mix})', { mix: fmtPct(st.mix) }));
    } else if (it.engine === 'builtin_pultec') {
      activeChain.push(tr('Pultec EQP-1A ({freq} Hz)', { freq: st.lf_freq }));
    } else if (it.engine === 'builtin_otl_hd820') {
      activeChain.push(tr('OTL ({impedance} Ω)', { impedance: st.r_out.toFixed(0) }));
    } else if (it.engine === 'builtin_shellac_78') {
      activeChain.push(shellacLabel(st.model));
    } else if (it.engine === 'builtin_turntable_vinyl') {
      activeChain.push(turntableLabel(st.model));
    } else if (it.engine === 'builtin_crossfeed') {
      const lv = st.level;
      activeChain.push(lv.startsWith('meier') ? tr('Meier crossfeed') : (lv.startsWith('bs2b') ? tr('BS2B crossfeed') : tr('X-PHD ({level})', { level: lv })));
    } else if (isFieldEffect(it.id)) {
      const label = fieldChainLabel(p, it.id);
      if (label) activeChain.push(label);
    } else if (it.engine === 'builtin_brir') {
      if (!roomAtRate(st, resolvePreviewAnalogPlan(p, previewRate(), resolvePreviewVolumeInfo()).Fana)) continue;
      const room = st.room === 'custom' ? st.wav_file : BRIR_ROOMS.find(x => x.id === st.room).short;
      activeChain.push(tr('BRIR {room} ({mix})', { room, mix: fmtPct(st.mix) }));
    } else if (it.engine === 'builtin_loudness_match') {
      const parts = st.dsp_auto_gain ? [tr('Auto')] : [];
      const target = st.target_lufs.toFixed(0);
      if (st.track_mode !== 'off') parts.push(st.track_mode === 'album' ? tr('Album ~{target} LUFS', { target }) : tr('Track ~{target} LUFS', { target }));
      activeChain.push(tr('Loudness matching ({settings})', { settings: parts.join(' + ') }));
    } else if (it.engine === 'builtin_deemph') {
      activeChain.push(st.mode.startsWith('auto') ? tr('Auto de-emphasis') : tr('De-emphasis'));
    } else if (it.configured) {
      activeChain.push(it.name);
    }
  }
  return activeChain;
}

/* How many effects are active, for the heading of the rack, and which, in the order of processing. */
function signalChainView(p) {
  const chain = computeActiveChain(p);
  return {
    count: chain.length,
    countLabel: tr('{count} in the signal chain', { count: chain.length }),
    html: (chain.length ? chain : [tr('No active effects')]).map(label => `<li class="sig-node"${label.startsWith('DSD+ ') ? ` title="${tr('DSD tracks only')}"` : ''}>${esc(label)}</li>`).join(''),
  };
}

function updateSignalChainDom() {
  const p = STATE?.config?.presets?.[ACTIVE_PRESET];
  if (!p) return;
  const view = signalChainView(p);
  const chainEl = document.getElementById('signal-chain-wrap');
  if (chainEl) chainEl.innerHTML = view.html;
  setBadge(document.getElementById('active-count'), String(view.count || ''), 'on', view.countLabel);
}
