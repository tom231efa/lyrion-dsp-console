/* Dedicated effect slider, quick-preset, and room selection mutation helpers. */

function applyTurntableCondition(fx, defVal, wowVal) {
  if (!isEditableState()) return;
  const preset = STATE.config.presets[ACTIVE_PRESET];
  const eff = preset.effects;
  if (!eff[fx]) eff[fx] = { enabled: true };
  const beforeConflicts = new Set(detectPresetConflicts(preset));
  const wasProtected = needsHeadroomProtection(preset);
  const prevDef = eff[fx].defects, prevWow = eff[fx].wow;
  eff[fx].defects = defVal;
  eff[fx].wow = wowVal;
  const newConflicts = detectPresetConflicts(preset).filter(msg => !beforeConflicts.has(msg));
  if (newConflicts.length) {
    eff[fx].defects = prevDef;
    eff[fx].wow = prevWow;
    renderPresetEditor();
    return toast(newConflicts[0], true);
  }
  const notices = [];
  syncAutoHeadroom(preset, notices, wasProtected);
  setDirty(true);
  renderPresetEditor();
  if (notices.length) toast(notices.join(' · '), false);
}

function onMojoBandSlide(fx, key, val) {
  if (!isEditableState() || !Number.isFinite(val)) return;
  const preset = STATE.config.presets[ACTIVE_PRESET];
  const eff = preset.effects;
  if (!eff[fx]) eff[fx] = { enabled: true };
  const beforeConflicts = new Set(detectPresetConflicts(preset));
  const wasProtected = needsHeadroomProtection(preset);
  const wasEff = isEffectEffective(preset, fx);
  const prevVal = eff[fx][key];
  const nextVal = Math.max(-9, Math.min(9, Math.trunc(val)));
  eff[fx][key] = nextVal;
  const newConflicts = detectPresetConflicts(preset).filter(msg => !beforeConflicts.has(msg));
  if (newConflicts.length) {
    eff[fx][key] = prevVal;
    renderPresetEditor();
    return toast(newConflicts[0], true);
  }
  const nowEff = isEffectEffective(preset, fx);
  const notices = [];
  const hrChanged = syncAutoHeadroom(preset, notices, wasProtected);
  setDirty(true);
  if (wasEff !== nowEff || hrChanged) {
    renderPresetEditor();
    if (notices.length) toast(notices.join(' · '), false);
  }
  // The render above waits while the pointer is down, so the visible values are refreshed here as well
  const el = document.getElementById('mv-' + key);
  if (el) el.textContent = (eff[fx][key] > 0 ? '+' : '') + eff[fx][key] + ' dB';
  updateSignalChainDom();
  renderCurveSvg();
}

function stepMojoBand(fx, key, delta) {
  if (!isEditableState()) return;
  const eff = STATE.config.presets[ACTIVE_PRESET].effects;
  const cur = Number((eff[fx] || {})[key] || 0);
  const nextVal = Math.max(-9, Math.min(9, cur + delta));
  setEffectField(fx, key, nextVal);
}

function resetMojoBands(fx) {
  if (!isEditableState()) return;
  const preset = STATE.config.presets[ACTIVE_PRESET];
  const eff = preset.effects;
  if (!eff[fx]) return;
  const wasProtected = needsHeadroomProtection(preset);
  eff[fx].g20 = eff[fx].g125 = eff[fx].g3k = eff[fx].g20k = 0;
  const notices = [];
  syncAutoHeadroom(preset, notices, wasProtected);
  setDirty(true);
  renderPresetEditor();
  if (notices.length) toast(notices.join(' · '), false);
}

function onQuartetBandSlide(fx, idx, val) {
  if (!isEditableState() || !Number.isFinite(val)) return;
  const preset = STATE.config.presets[ACTIVE_PRESET];
  const eff = preset.effects;
  if (!eff[fx]) eff[fx] = { enabled: true, gains: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0], strict: false, hf: 'off', lf: 'off' };
  if (!Array.isArray(eff[fx].gains) || eff[fx].gains.length !== 10) eff[fx].gains = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
  const wasProtected = needsHeadroomProtection(preset);
  const v = quantizeQuartetGain(val);
  eff[fx].gains[idx] = v;
  const notices = [];
  const hrChanged = syncAutoHeadroom(preset, notices, wasProtected);
  setDirty(true);
  if (hrChanged) {
    renderPresetEditor();
    if (notices.length) toast(notices.join(' · '), false);
  }
  const el = document.getElementById('qv-' + idx);
  if (el) el.textContent = (v > 0 ? '+' : '') + v.toFixed(1);
  updateSignalChainDom();
  renderCurveSvg();
}

function stepQuartetBand(fx, idx, delta) {
  if (!isEditableState() || !Number.isFinite(delta)) return;
  const preset = STATE.config.presets[ACTIVE_PRESET];
  const eff = preset.effects;
  const gs = (eff[fx] && Array.isArray(eff[fx].gains) && eff[fx].gains.length === 10)
    ? eff[fx].gains
    : [0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
  const wasProtected = needsHeadroomProtection(preset);
  const cur = quantizeQuartetGain(gs[idx]);
  const next = quantizeQuartetGain(cur + delta);
  if (!eff[fx]) eff[fx] = { enabled: true, gains: gs.slice(), strict: false, hf: 'off', lf: 'off' };
  else if (!Array.isArray(eff[fx].gains) || eff[fx].gains.length !== 10) eff[fx].gains = gs.slice();
  eff[fx].gains[idx] = next;
  syncAutoHeadroom(preset, null, wasProtected);
  setDirty(true);
  renderPresetEditor();
}

function resetQuartetBands(fx) {
  if (!isEditableState()) return;
  const preset = STATE.config.presets[ACTIVE_PRESET];
  const eff = preset.effects;
  if (!eff[fx]) return;
  const wasProtected = needsHeadroomProtection(preset);
  eff[fx].gains = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
  eff[fx].hf = 'off';
  eff[fx].lf = 'off';
  syncAutoHeadroom(preset, null, wasProtected);
  setDirty(true);
  renderPresetEditor();
}

/* Text shown beside a slider. `st` supplies the turntable model that its wow figure depends on. */
function formatFxValue(val, fmt, st = {}) {
  switch (fmt) {
    case 'db1': return (val >= 0 ? '+' : '') + val.toFixed(1) + ' dB';
    case 'db0': return val.toFixed(0) + ' dB';
    case 'pct': return fmtPct(val);
    case 'pct0': return val.toFixed(0) + '%';
    case 'pct2': return val.toFixed(2) + '%';
    case 'times': return shellacAmount(val);
    case 'tube_w': return fmtTubeWatts(val);
    case 'ohm': return val.toFixed(0) + ' Ω';
    case 'deg': return '±' + val.toFixed(0) + '°';
    case 'span': return val.toFixed(0) + '°';
    case 'lufs': return val.toFixed(1) + ' LUFS';
    case 'groove': return (146 - 86 * val).toFixed(0) + ' mm';
    case 'tt_def': {
      const db = turntablePvcDbJs(val);
      return db === null ? tr('Off') : db.toFixed(0) + ' dBFS(A)';
    }
    case 'tt_wow': return val <= 1e-9 ? tr('Off') : turntableWrmsPctJs(st.model || 'lp12_mc', val, st.groove).toFixed(3) + '%';
    case 'f1': return val.toFixed(1);
    case 'f2s': return (val >= 0 ? '+' : '') + val.toFixed(2);
    default: return val.toFixed(2);
  }
}

const rmeRangeText = ref => tr('Full boost below {full} dB; off above {none} dB', { full: ref.toFixed(0), none: (ref + 20).toFixed(0) });

function onFxFloatSlide(fx, key, val, fmt) {
  if (!isEditableState() || !Number.isFinite(val)) return;
  const preset = STATE.config.presets[ACTIVE_PRESET];
  const eff = preset.effects;
  if (!eff[fx]) eff[fx] = { enabled: true };
  const beforeConflicts = new Set(detectPresetConflicts(preset));
  const wasProtected = needsHeadroomProtection(preset);
  const wasEff = isEffectEffective(preset, fx);
  const prevVal = eff[fx][key];
  eff[fx][key] = val;

  const newConflicts = detectPresetConflicts(preset).filter(msg => !beforeConflicts.has(msg));
  if (newConflicts.length) {
    eff[fx][key] = prevVal;
    renderPresetEditor();
    return toast(newConflicts[0], true);
  }

  const nowEff = isEffectEffective(preset, fx);
  const notices = [];
  const hrChanged = syncAutoHeadroom(preset, notices, wasProtected);
  setDirty(true);
  if (wasEff !== nowEff || hrChanged) {
    renderPresetEditor();
    if (notices.length) toast(notices.join(' · '), false);
  }

  // The render above waits while the pointer is down, so the visible values are refreshed here as well
  const el = document.getElementById(`fv-${fx}-${key}`);
  if (el) el.textContent = formatFxValue(val, fmt, eff[fx]);
  document.querySelectorAll(`[data-action="set-fx-float-val"][data-fx="${fx}"][data-key="${key}"]`).forEach(btn => {
    btn.classList.toggle('active', Number(btn.dataset.val) === val);
  });
  if (fx === 'rme_loudness' && key === 'ref_db') {
    const label = document.getElementById(`fl-${fx}-${key}`);
    if (label) label.title = rmeRangeText(val);
  }
  if (fx === 'turntable_vinyl' && key === 'groove') {
    const angle = document.getElementById(`fv-${fx}-tracking`);
    if (angle) angle.textContent = turntableTrackingDeg(eff[fx].model, val).toFixed(2) + '°';
    const wow = document.getElementById(`fv-${fx}-wow`); // a record off its centre varies more in speed further in
    if (wow) wow.textContent = formatFxValue(Number(eff[fx].wow ?? 0), 'tt_wow', eff[fx]);
  }
  if (fx === 'turntable_vinyl' && (key === 'defects' || key === 'wow')) {
    const dCur = Number(eff[fx].defects ?? 0);
    const wCur = Number(eff[fx].wow ?? 0);
    document.querySelectorAll('[data-action="tt-condition"]').forEach(btn => {
      const match = Math.abs(dCur - Number(btn.dataset.def)) < 1e-6 && Math.abs(wCur - Number(btn.dataset.wow)) < 1e-6;
      btn.classList.toggle('active', match);
    });
  }
  updateSignalChainDom();
  renderCurveSvg();
}

function applyPultecTrick(fx) {
  if (!isEditableState()) return;
  const preset = STATE.config.presets[ACTIVE_PRESET];
  const eff = preset.effects;
  if (!eff[fx]) eff[fx] = { enabled: true };
  const wasProtected = needsHeadroomProtection(preset);
  eff[fx].lf_freq = 20;
  eff[fx].lf_boost = 3.0;
  eff[fx].lf_atten = 3.0;
  eff[fx].hf_freq = 12000;
  eff[fx].hf_boost = 2.0;
  eff[fx].hf_bw = 5.0;
  eff[fx].hf_atten_freq = 20000;
  eff[fx].hf_atten = 0.0;
  syncAutoHeadroom(preset, null, wasProtected);
  setDirty(true);
  renderPresetEditor();
}

function resetPultec(fx) {
  if (!isEditableState()) return;
  const preset = STATE.config.presets[ACTIVE_PRESET];
  const eff = preset.effects;
  if (!eff[fx]) return;
  const wasProtected = needsHeadroomProtection(preset);
  eff[fx].lf_boost = 0.0;
  eff[fx].lf_atten = 0.0;
  eff[fx].hf_boost = 0.0;
  eff[fx].hf_atten = 0.0;
  syncAutoHeadroom(preset, null, wasProtected);
  setDirty(true);
  renderPresetEditor();
}

function selectBrirRoom(fx, room, defAngle) {
  if (!isEditableState()) return;
  const preset = STATE.config.presets[ACTIVE_PRESET];
  const eff = preset.effects;
  if (!eff[fx]) eff[fx] = { enabled: true };
  const beforeConflicts = new Set(detectPresetConflicts(preset));
  const wasProtected = needsHeadroomProtection(preset);
  const snapshotEff = JSON.stringify(eff);
  const prevHeadroom = preset.headroom_db;
  const notices = [];

  eff[fx].room = room;
  if (room !== 'custom' && Number.isFinite(defAngle)) {
    eff[fx].angle_deg = defAngle;
  }

  const newConflicts = detectPresetConflicts(preset).filter(msg => !beforeConflicts.has(msg));
  if (newConflicts.length) {
    preset.effects = JSON.parse(snapshotEff);
    preset.headroom_db = prevHeadroom;
    renderPresetEditor();
    return toast(newConflicts[0], true);
  }

  syncAutoHeadroom(preset, notices, wasProtected);
  setDirty(true);
  renderPresetBar();
  renderPresetEditor();
  renderDevicesTab();
  if (notices.length) toast(notices.join(' · '), false);
  if (room === 'custom' && typeof fetchBrirFiles === 'function') {
    const autoBind = !eff[fx].wav_file ? {
      fxId: fx,
      preset: ACTIVE_PRESET,
      epoch: typeof STATE_EPOCH === 'number' ? STATE_EPOCH : 0,
      rev: EDIT_REV,
      gen: typeof VIEW_GEN === 'number' ? VIEW_GEN : 0,
      stateRef: STATE,
    } : null;
    fetchBrirFiles(true, autoBind);
  }
}
