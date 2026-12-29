/* Core preset selection, unified conflict gating, auto-headroom tracking, API sync & delegated events. */

function selectPreset(id, { forceAutoMode = false } = {}) {
  if (RECOVERY_MODE || !STATE?.config?.presets?.[id]) return;
  ACTIVE_PRESET = id;
  VIEW_GEN += 1;
  PEEK_FX.clear();
  COLLAPSED_FX.clear();
  if (typeof syncRackModeForPreset === 'function') {
    syncRackModeForPreset(id, STATE.config.presets[id], { forceAuto: forceAutoMode });
  }
  renderPresetBar();
  renderPresetEditor();
}

function isEditableState() {
  return !RECOVERY_MODE
    && REFRESH_IN_FLIGHT === 0
    && !!(STATE && STATE.config && STATE.config.presets && STATE.config.presets[ACTIVE_PRESET]);
}

function syncActionControlsLock() {
  const saveBtn = document.getElementById('save-btn');
  if (saveBtn) {
    saveBtn.disabled = RECOVERY_MODE || SAVE_IN_FLIGHT > 0 || REFRESH_IN_FLIGHT > 0 || !STATE || !STATE.config;
  }
  const lockEdit = RECOVERY_MODE || REFRESH_IN_FLIGHT > 0;
  for (const sel of ['[data-action="create-preset"]', '[data-action="delete-preset"]']) {
    document.querySelectorAll(sel).forEach(el => { el.disabled = lockEdit; });
  }
  document.querySelectorAll('[data-action="refresh"]').forEach(el => {
    el.disabled = SAVE_IN_FLIGHT > 0 || REFRESH_IN_FLIGHT > 0;
  });
  document.querySelectorAll('[data-action="submit-recovery"], #recovery-json').forEach(el => {
    el.disabled = SAVE_IN_FLIGHT > 0 || REFRESH_IN_FLIGHT > 0;
  });
  for (const paneId of ['pane-rack', 'pane-devices']) {
    const pane = document.getElementById(paneId);
    if (!pane) continue;
    pane.querySelectorAll('button, input, select, textarea').forEach(el => {
      if (el.closest && el.closest('#live-monitor-mount')) return;
      el.disabled = lockEdit || (el.dataset && el.dataset.conflictDisabled === '1');
    });
  }
}

function setPresetField(key, val) {
  if (!isEditableState()) return;
  const pr = STATE.config.presets[ACTIVE_PRESET];
  if (key === 'headroom_db') {
    const numVal = Number(val);
    delete pr.headroom_auto;
    if (numVal === 0 && !needsHeadroomProtection(pr)) {
      PRESET_HEADROOM_MODE.delete(ACTIVE_PRESET);
    } else {
      PRESET_HEADROOM_MODE.set(ACTIVE_PRESET, { mode: 'manual', orig: numVal });
    }
  }
  pr[key] = val;
  setDirty(true);
  renderPresetBar();
  renderPresetEditor();
  renderDevicesTab();
}

function syncAutoHeadroom(preset, notices, wasProtected) {
  const needs = needsHeadroomProtection(preset);
  const rec = PRESET_HEADROOM_MODE.get(ACTIVE_PRESET);
  if (rec && rec.mode === 'manual') return false;
  if (wasProtected === false && needs && Number(preset.headroom_db) === 0) {
    PRESET_HEADROOM_MODE.set(ACTIVE_PRESET, { mode: 'auto', orig: 0 });
    preset.headroom_db = -4.5;
    preset.headroom_auto = true;
    if (notices) notices.push(tr('Digital headroom automatically set to -4.5 dB'));
    return true;
  }
  const isAutoTracked = (rec && rec.mode === 'auto') || (preset.headroom_auto === true);
  if (!needs && isAutoTracked && Math.abs(Number(preset.headroom_db) - (-4.5)) < 1e-9) {
    preset.headroom_db = (rec && typeof rec.orig === 'number') ? rec.orig : 0;
    delete preset.headroom_auto;
    PRESET_HEADROOM_MODE.delete(ACTIVE_PRESET);
    if (notices) notices.push(tr('Digital headroom automatically restored to 0 dB'));
    return true;
  }
  return false;
}

function setEffectField(fx, key, val) {
  if (!isEditableState()) return;
  const preset = STATE.config.presets[ACTIVE_PRESET];
  const eff = preset.effects;
  if (!eff[fx]) eff[fx] = { enabled: false };

  const beforeConflicts = new Set(detectPresetConflicts(preset));
  const wasProtected = needsHeadroomProtection(preset);
  const snapshotEff = JSON.stringify(eff);
  const prevHeadroom = preset.headroom_db;
  const notices = [];

  const before = { ...eff[fx] };
  eff[fx][key] = val;

  if (key === 'enabled' && val === true) {
    COLLAPSED_FX.delete(fx);
    if (fx === 'chord_voicing') {
      if (!eff.wta_upsampler) {
        eff.wta_upsampler = { enabled: false, mode: 'pcm192', taps: 4194304, window: 'wta', shaper: 'auto', dsd_modulator: 'clans-7' };
      }
      if (!eff.wta_upsampler.enabled) {
        eff.wta_upsampler.enabled = true;
        notices.push(tr('Long-tap upsampling also enabled'));
      }
    }
  } else if (fx === 'wta_upsampler' && key === 'enabled' && val === false) {
    if (eff.chord_voicing?.enabled) {
      eff.chord_voicing.enabled = false;
      notices.push(tr('WTA filter voicing also disabled'));
    }
  } else if (fx === 'wta_upsampler' && key === 'window' && NON_CHORD_WINDOWS.has(val)) {
    if (eff.chord_voicing?.enabled) {
      eff.chord_voicing.enabled = false;
      notices.push(tr('Filter style switched to {style}; WTA filter voicing also disabled', { style: val }));
    }
  } else if (fx === 'headphone_target' && key === 'model' && val !== 'hd820' && eff[fx].target === 'chamber') {
    eff[fx].target = 'auto';
    notices.push(tr('“Dip correction only” is not available for this model; switched to Auto'));
  } else if (fx === 'otl_hd820' && key === 'load_ohms') {
    // The peak follows while it has the usual height, or none as on a planar headphone. Any other was entered and stays.
    const follows = [ohms => Math.round(1.6 * ohms), ohms => ohms].find(peak => peak(before.load_ohms ?? 300) === (before.peak_ohms ?? 480));
    if (follows) eff[fx].peak_ohms = follows(val);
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
}

function resolveCurrentPresetConflicts() {
  if (!isEditableState()) return;
  const preset = STATE.config.presets[ACTIVE_PRESET];
  const wasProtected = needsHeadroomProtection(preset);
  const eff = preset.effects;
  if (eff.chord_voicing?.enabled) {
    if (!eff.wta_upsampler?.enabled || NON_CHORD_WINDOWS.has(eff.wta_upsampler?.window)) {
      eff.chord_voicing.enabled = false;
    }
  }
  if (isR2rEffective(preset)) {
    if (isTurntableEffective(preset)) eff.turntable_vinyl.enabled = false;
    if (isTapeEffective(preset)) eff.analog_tape.enabled = false;
    if (eff.shellac_78?.enabled) eff.shellac_78.enabled = false;
    if (isChordVoicingEffective(preset)) eff.chord_voicing.enabled = false;
    const rMode = eff.r2r_dac?.mode || 'nos';
    if (rMode === 'nos' && isMojo2Effective(preset)) eff.mojo2_uhd_dsp.enabled = false;
    if (rMode === 'os' && eff.wta_upsampler?.enabled && eff.wta_upsampler.window === 'nos') {
      eff.r2r_dac.enabled = false;
    }
  }
  if (isBrirEffective(preset) && isEffectEffective(preset, 'crossfeed')) eff.crossfeed.enabled = false;
  if (eff.declip_restore?.enabled) {
    for (const eid of getExternalPrestageIds()) {
      if (eff[eid]?.enabled) eff[eid].enabled = false;
    }
  }
  const hasHp = isBrirEffective(preset) || FX_HP_ONLY.some(id => eff[id]?.enabled);
  if (hasHp) {
    for (const sp of FX_SP_ONLY) {
      if (eff[sp]?.enabled) eff[sp].enabled = false;
    }
  }
  for (const grp of FX_MUTEX_GROUPS) {
    let kept = false;
    for (const id of grp) {
      if (eff[id]?.enabled) {
        if (!kept) kept = true;
        else eff[id].enabled = false;
      }
    }
  }
  syncAutoHeadroom(preset, null, wasProtected);
  setDirty(true);
  renderAll();
  const remaining = detectPresetConflicts(preset);
  toast(remaining[0] || tr('Conflicts resolved. Click “Save and apply” to apply.'), remaining.length > 0);
}

function setAsDefaultPreset(id) {
  if (RECOVERY_MODE || !STATE?.config?.presets?.[id]) return;
  STATE.config.default_preset = id;
  setDirty(true);
  renderAll();
}

function toggleBindHere(mac) {
  if (RECOVERY_MODE || !STATE?.config) return;
  const b = STATE.config.device_bindings || (STATE.config.device_bindings = {});
  if (b[mac] === ACTIVE_PRESET) delete b[mac];
  else b[mac] = ACTIVE_PRESET;
  setDirty(true);
  renderAll();
}

function bindDeviceToPreset(mac, presetId) {
  if (RECOVERY_MODE || !STATE?.config) return;
  const b = STATE.config.device_bindings || (STATE.config.device_bindings = {});
  if (!presetId) delete b[mac];
  else b[mac] = presetId;
  setDirty(true);
  renderAll();
}

function setDeviceMaxRate(mac, rateStr) {
  if (RECOVERY_MODE || !STATE?.config) return;
  const r = STATE.config.device_max_rates || (STATE.config.device_max_rates = {});
  if (!rateStr) delete r[mac];
  else r[mac] = parseInt(rateStr, 10);
  setDirty(true);
  renderDevicesTab();
  updateSignalChainDom();
  renderCurveSvg();
}

function editDevicePreset(pid) {
  if (RECOVERY_MODE || !STATE?.config?.presets?.[pid]) return;
  switchTab('rack');
  selectPreset(pid);
  window.scrollTo({ top: 0, behavior: 'smooth' });
}

function createPreset() {
  if (RECOVERY_MODE || !STATE?.config?.presets) return;
  if (Object.keys(STATE.config.presets).length >= 64) return toast(tr('You can save up to 64 presets'), true);
  const base = JSON.parse(JSON.stringify(STATE.config.presets[ACTIVE_PRESET] || Object.values(STATE.config.presets)[0]));
  const rawName = prompt(tr('Enter new preset name:'), tr('{name} copy', { name: shippedName(base.name) }));
  if (!rawName || !rawName.trim()) return;
  const cleanName = Array.from(rawName.trim()).slice(0, 80).join('');
  if (!cleanName) return;
  let id = 'custom_' + Date.now().toString(36);
  while (STATE.config.presets[id]) id += '_x';
  base.name = cleanName;
  STATE.config.presets[id] = base;
  ACTIVE_PRESET = id;
  VIEW_GEN += 1;
  if (typeof syncRackModeForPreset === 'function') syncRackModeForPreset(id, base);
  setDirty(true);
  renderAll();
}

function deleteCurrentPreset() {
  if (RECOVERY_MODE || !STATE?.config?.presets) return;
  const keys = Object.keys(STATE.config.presets);
  if (keys.length <= 1) return toast(tr('At least one preset is required'), true);
  if (ACTIVE_PRESET === STATE.config.default_preset) {
    return toast(tr('Set another preset as default before deleting this one'), true);
  }
  if (!confirm(tr('Delete preset “{name}”?', { name: shippedName(STATE.config.presets[ACTIVE_PRESET].name) }))) return;
  const doomed = ACTIVE_PRESET;
  delete STATE.config.presets[doomed];
  PRESET_HEADROOM_MODE.delete(doomed);
  if (typeof removeRackModePref === 'function') removeRackModePref(doomed);
  for (const [m, pid] of Object.entries(STATE.config.device_bindings || {})) {
    if (pid === doomed) delete STATE.config.device_bindings[m];
  }
  ACTIVE_PRESET = STATE.config.default_preset;
  VIEW_GEN += 1;
  if (typeof syncRackModeForPreset === 'function') {
    syncRackModeForPreset(ACTIVE_PRESET, STATE.config.presets[ACTIVE_PRESET]);
  }
  setDirty(true);
  renderAll();
}

async function refreshState(initial = false, expectedRev = null) {
  const isUserReset = (expectedRev === null);
  const opening = initial || RECOVERY_MODE; // "Recheck" opens the settings anew as well
  const reqSeq = ++REFRESH_REQ_SEQ;
  if (isUserReset) {
    STATE_EPOCH += 1;
    VIEW_GEN += 1;
    if (typeof BRIR_UPLOAD_SEQ === 'number') BRIR_UPLOAD_SEQ += 1;
    if (typeof BRIR_MUT_SEQ === 'number') BRIR_MUT_SEQ += 1;
    if (typeof BRIR_PENDING_RECONCILE !== 'undefined') BRIR_PENDING_RECONCILE = null;
    REFRESH_IN_FLIGHT += 1;
    syncActionControlsLock();
    if (typeof fetchBrirFiles === 'function') fetchBrirFiles(true);
  }
  try {
    let r, nextState;
    try {
      r = await fetch(API('api/state'));
      nextState = await r.json();
    } catch (e) {
      if (reqSeq !== REFRESH_REQ_SEQ) return;
      showRecoveryBanner(tr('Cannot connect to console service: {error}', { error: e?.message || String(e) }), true);
      return;
    }
    if (reqSeq !== REFRESH_REQ_SEQ) return;
    if (!r.ok || !nextState || typeof nextState.config !== 'object' || !nextState.config || !nextState.config.presets) {
      const errMsg = (nextState && nextState.message) ? String(nextState.message) : tr('Failed to load configuration (HTTP {status})', { status: r.status });
      const rbOk = !(nextState && nextState.rollback_ok === false);
      if (nextState && typeof nextState.config_digest === 'string') RECOVERY_DIGEST = nextState.config_digest;
      showRecoveryBanner(errMsg, rbOk);
      return;
    }
    const draft = opening ? readDraft() : null;
    hideRecoveryBanner();
    if (expectedRev !== null && EDIT_REV !== expectedRev) {
      const diskDiverged = Boolean(
        STATE && STATE.config_digest &&
        typeof nextState.config_digest === 'string' && nextState.config_digest &&
        nextState.config_digest !== STATE.config_digest
      );
      if (STATE && STATE.config) {
        STATE.players = nextState.players;
        STATE.player_caps = nextState.player_caps;
        STATE.effects_catalog = nextState.effects_catalog;
        STATE.peq_text = nextState.peq_text;
        STATE.telemetry = nextState.telemetry;
        renderDevicesTab();
      }
      toast(
        diskDiverged
          ? tr('Updated in another tab. Draft kept; click “Reset” to load the latest.')
          : tr('Previous changes were saved, but you still have unsaved edits'),
        diskDiverged
      );
      return;
    }
    STATE = nextState;
    rememberPlayerNames();
    VIEW_GEN += 1;
    PRESET_HEADROOM_MODE.clear();
    COMMITTED_HEADROOM_MODE.clear();
    for (const [pid, loaded] of Object.entries(STATE.config.presets || {})) {
      if (loaded && loaded.headroom_auto === true && Math.abs(Number(loaded.headroom_db) - (-4.5)) < 1e-9) {
        PRESET_HEADROOM_MODE.set(pid, { mode: 'auto', orig: 0 });
        COMMITTED_HEADROOM_MODE.set(pid, { mode: 'auto', orig: 0, hr: -4.5 });
      }
    }
    setDirty(false);
    const presetChanged = opening || !STATE.config.presets[ACTIVE_PRESET];
    if (presetChanged) {
      // The preset of the player that the monitor shows first: one that plays, else one that is paused, which still has a route.
      const online = (STATE.players || []).filter(pl => pl.connected);
      const paused = pl => STATE.player_caps?.[(pl.playerid || '').toLowerCase()]?.live_route;
      const shown = online.find(pl => pl.isplaying) || online.find(paused) || online[0];
      const mac = ((params.get('mac') || '').trim() || shown?.playerid || '').toLowerCase();
      ACTIVE_PRESET = (STATE.config.device_bindings || {})[mac] || STATE.config.default_preset || Object.keys(STATE.config.presets)[0];
    }
    restoreDraft(draft);
    if (typeof syncRackModeForPreset === 'function') {
      syncRackModeForPreset(ACTIVE_PRESET, STATE.config.presets[ACTIVE_PRESET], { forceAuto: opening });
    }
    renderAll();
  } finally {
    if (isUserReset) {
      REFRESH_IN_FLIGHT = Math.max(0, REFRESH_IN_FLIGHT - 1);
    }
    syncActionControlsLock();
  }
}

async function saveAll(applyLms = true) {
  if (REFRESH_IN_FLIGHT > 0) {
    toast(tr('Refreshing configuration, please wait'), false);
    return;
  }
  if (SAVE_IN_FLIGHT > 0) return;
  if (RECOVERY_MODE || !STATE || !STATE.config) {
    toast(tr('Read-only recovery mode or config not loaded. Submit a repair above or reload the page.'), true);
    return;
  }
  const btn = document.getElementById('save-btn');
  SAVE_IN_FLIGHT += 1;
  if (btn) btn.textContent = tr('Saving…');
  syncActionControlsLock();
  try {
    if (SENT.length) await settleSaves();
    const saveRev = EDIT_REV;
    const saveEpoch = STATE_EPOCH;
    const saveStateRef = STATE;
    const payloadCfg = JSON.parse(JSON.stringify(STATE.config));
    const draftHrSnap = Array.from(PRESET_HEADROOM_MODE.entries(), ([k, v]) => [k, { ...v }]);
    const save = { id: Date.now().toString(36) + Math.random().toString(36).slice(2), rev: saveRev };
    const saveBody = { apply_lms: applyLms, recovery: false, save_id: save.id };
    if (typeof STATE.config_digest === 'string' && STATE.config_digest) {
      saveBody.expected_digest = STATE.config_digest;
    }
    SENT.push(save);
    if (hasEdits()) storeDraft(); // the page may be closed before the answer
    const saved = await postConfig(saveBody, JSON.stringify(payloadCfg));
    SENT = SENT.filter(s => s !== save); // the answer tells what became of it
    if (!saved) return;
    const { r, res } = saved;
    const sameContext = (STATE_EPOCH === saveEpoch && STATE === saveStateRef);
    if (!sameContext) {
      if (r.ok && (res.ok || res.saved === true)) {
        toast(tr('Previous save was written to disk; current draft is from reset. Review before saving.'), true);
      }
      return;
    }
    if (r.ok && (res.ok || res.saved === true)) {
      if (typeof res.config_digest === 'string' && res.config_digest) {
        STATE.config_digest = res.config_digest;
      }
      STATE.runtime_config = payloadCfg;
      STATE.restart_pending = res.restart_pending === true;
      SENT = [];
      SAVED_REV = saveRev;
      keepDraft(); // edits made meanwhile belong to the new revision
      COMMITTED_HEADROOM_MODE.clear();
      for (const [pid, rec] of draftHrSnap) {
        const savedPr = payloadCfg.presets?.[pid];
        if (savedPr) COMMITTED_HEADROOM_MODE.set(pid, { mode: rec.mode, orig: rec.orig, hr: Number(savedPr.headroom_db) });
      }
    }
    if (r.ok && res.ok) {
      if (EDIT_REV === saveRev) {
        toast(res.message || tr('Settings saved'), false);
        await refreshState(false, saveRev);
      } else {
        toast(tr('Previous changes were saved, but you still have unsaved edits'), false);
      }
    } else if (r.ok && res.saved === true) {
      if (EDIT_REV === saveRev) setDirty(false);
      toast(res.message || tr('Settings saved, but playback status sync failed'), true);
    } else if (r.status === 409) {
      if (res && res.conflict_reason === 'disk_invalid') {
        if (typeof res.config_digest === 'string') RECOVERY_DIGEST = res.config_digest;
        showRecoveryBanner(res.message || tr('Disk configuration is invalid; console locked in recovery mode'), true);
      } else {
        ELSEWHERE = res.conflict_reason === 'digest_mismatch';
        showSaveState();
        toast(tr('{message} (draft kept; click “Reset” to load the latest)', { message: res.message || tr('Disk configuration changed externally') }), true);
      }
    } else if (res && res.rollback_ok === false) {
      showRecoveryBanner(res.message || tr('Save failed and rollback verification did not pass (HTTP {status})', { status: r.status }), false);
    } else {
      toast(res.message || tr('Save failed (HTTP {status})', { status: r.status }), true);
    }
  } catch (e) {
    toast(tr('Save failed: {error}', { error: e.message }), true);
  } finally {
    if (btn) btn.textContent = tr('Save and apply');
    SAVE_IN_FLIGHT = Math.max(0, SAVE_IN_FLIGHT - 1);
    syncActionControlsLock();
  }
}

document.addEventListener('click', (ev) => {
  const el = ev.target.closest('[data-action]');
  if (!el) return;
  const act = el.dataset.action;
  if (act === 'switch-tab') switchTab(el.dataset.tab);
  else if (act === 'toggle-presets-expand') togglePresetsExpand();
  else if (act === 'collapse-all-fx') collapseAllActiveCards();
  else if (act === 'set-rack-mode' && typeof setRackMode === 'function') setRackMode(el.dataset.mode);
  else if (act === 'jump-rack-fx' && typeof jumpToRackEffect === 'function') jumpToRackEffect(el.dataset.id);
  else if (act === 'create-preset') createPreset();
  else if (act === 'delete-preset') deleteCurrentPreset();
  else if (act === 'refresh') refreshState(false);
  else if (act === 'save-all') saveAll(true);
  else if (act === 'submit-recovery') submitRecoveryConfig();
  else if (act === 'select-preset') selectPreset(el.dataset.id);
  else if (act === 'toggle-card-info') toggleCardInfo(el.dataset.id);
  else if (act === 'set-default-preset') setAsDefaultPreset(el.dataset.id);
  else if (act === 'toggle-bind-here') toggleBindHere(el.dataset.mac);
  else if (act === 'edit-device-preset') editDevicePreset(el.dataset.id);
  else if (act === 'set-fx-int') setEffectField(el.dataset.fx, el.dataset.key, parseInt(el.dataset.val, 10));
  else if (act === 'set-fx-float-val') setEffectField(el.dataset.fx, el.dataset.key, parseFloat(el.dataset.val));
  else if (act === 'set-fx-str') setEffectField(el.dataset.fx, el.dataset.key, el.dataset.val);
  else if (act === 'pultec-trick') applyPultecTrick(el.dataset.fx);
  else if (act === 'pultec-reset') resetPultec(el.dataset.fx);
  else if (act === 'tt-condition') applyTurntableCondition(el.dataset.fx, parseFloat(el.dataset.def), parseFloat(el.dataset.wow));
  else if (act === 'resolve-conflicts') resolveCurrentPresetConflicts();
  else if (act === 'mojo-step') stepMojoBand(el.dataset.fx, el.dataset.key, parseInt(el.dataset.delta, 10));
  else if (act === 'mojo-reset') resetMojoBands(el.dataset.fx);
  else if (act === 'quartet-step') stepQuartetBand(el.dataset.fx, parseInt(el.dataset.idx, 10), parseFloat(el.dataset.delta));
  else if (act === 'quartet-reset') resetQuartetBands(el.dataset.fx);
  else if (act === 'select-brir-room') selectBrirRoom(el.dataset.fx, el.dataset.room, parseFloat(el.dataset.defAng));
  else if (act === 'delete-brir-wav' && typeof deleteBrirWavFile === 'function') deleteBrirWavFile(el.dataset.fx, el.dataset.wav);
  else if (act === 'lufs-scan' && typeof triggerLufsScan === 'function') triggerLufsScan(el.dataset.scope || 'missing', el.dataset.force === '1');
  else if (act === 'live-select-player' && typeof selectLivePlayer === 'function') selectLivePlayer(el.dataset.mac);
});

// The field shows a shipped name in the language of the page. Unless it is changed, the name stays as it was stored.
function typedPresetName(el) {
  if (el.storedName === undefined) el.storedName = STATE.config.presets[ACTIVE_PRESET].name;
  const clean = Array.from(el.value.trim()).slice(0, 80).join('');
  return clean === shippedName(el.storedName) ? el.storedName : clean;
}

document.addEventListener('change', (ev) => {
  const el = ev.target.closest('[data-change]');
  if (!el) return;
  const act = el.dataset.change;
  if (act === 'toggle-fx') setEffectField(el.dataset.fx, 'enabled', el.checked);
  else if (act === 'set-fx-check') setEffectField(el.dataset.fx, el.dataset.key, el.checked);
  else if (act === 'upload-brir-wav' && typeof uploadBrirWavFile === 'function') {
    const f = el.files && el.files[0];
    if (f) uploadBrirWavFile(el.dataset.fx, f);
    el.value = '';
  }
  else if (act === 'set-sofa-import-angle') {
    const v = parseInt(el.value, 10);
    if (Number.isFinite(v) && v >= 15 && v <= 45) SOFA_IMPORT_ANGLE = v;
  }
  else if (act === 'set-fx-str') setEffectField(el.dataset.fx, el.dataset.key, el.value);
  else if (act === 'set-fx-int') setEffectField(el.dataset.fx, el.dataset.key, parseInt(el.value, 10));
  else if (act === 'set-fx-float') {
    const v = Number(el.value);
    const lo = Number(el.dataset.min), hi = Number(el.dataset.max);
    if (!el.value.trim() || !Number.isFinite(v)) {
      renderPresetEditor();
      return toast(tr('Enter a valid number'), true);
    }
    setEffectField(el.dataset.fx, el.dataset.key, Math.max(lo, Math.min(hi, v)));
  } else if (act === 'set-fx-bool') setEffectField(el.dataset.fx, el.dataset.key, el.value === '1');
  else if (act === 'bind-device') bindDeviceToPreset(el.dataset.mac, el.value);
  else if (act === 'set-device-rate') setDeviceMaxRate(el.dataset.mac, el.value);
  else if (act === 'preset-name') {
    if (!isEditableState()) return;
    const clean = typedPresetName(el);
    if (!clean) {
      el.value = shippedName(STATE.config.presets[ACTIVE_PRESET].name);
      return toast(tr('Preset name cannot be empty'), true);
    }
    setPresetField('name', clean);
  } else if (act === 'preset-headroom') {
    if (!isEditableState()) return;
    const num = Number(el.value);
    if (!el.value.trim() || !Number.isFinite(num)) {
      el.value = String(STATE.config.presets[ACTIVE_PRESET].headroom_db);
      return toast(tr('Digital headroom must be a valid number (-24 to 0 dB)'), true);
    }
    setPresetField('headroom_db', Math.max(-24, Math.min(0, num)));
  }
});

document.addEventListener('input', (ev) => {
  const el = ev.target.closest('[data-input]');
  if (!el) return;
  if (el.type === 'range') syncRangeEl(el);
  const act = el.dataset.input;
  if (act === 'mojo-slide') onMojoBandSlide(el.dataset.fx, el.dataset.key, parseInt(el.value, 10));
  else if (act === 'quartet-slide') onQuartetBandSlide(el.dataset.fx, parseInt(el.dataset.idx, 10), parseFloat(el.value));
  else if (act === 'fx-float-slide') onFxFloatSlide(el.dataset.fx, el.dataset.key, parseFloat(el.value), el.dataset.fmt || '');
  else if (act === 'preset-name') {
    if (!isEditableState()) return;
    setDirty(true);
    const clean = typedPresetName(el);
    if (clean) STATE.config.presets[ACTIVE_PRESET].name = clean;
  } else if (act === 'preset-headroom') {
    if (!isEditableState()) return;
    const pr = STATE.config.presets[ACTIVE_PRESET];
    const num = Number(el.value);
    if (el.value.trim() && Number.isFinite(num)) {
      delete pr.headroom_auto;
      if (num === 0 && !needsHeadroomProtection(pr)) PRESET_HEADROOM_MODE.delete(ACTIVE_PRESET);
      else PRESET_HEADROOM_MODE.set(ACTIVE_PRESET, { mode: 'manual', orig: num });
    }
    setDirty(true);
  }
});

/* On a touch screen a slider jumps to the finger before the browser can tell that the finger scrolls the page. */
let TOUCHED = null;
document.addEventListener('pointerdown', (ev) => {
  const rng = ev.target.closest && ev.target.closest('input[type="range"]');
  if (rng) {
    if (ev.pointerType === 'touch') TOUCHED = { rng, value: rng.value, config: JSON.stringify([STATE?.config, STATE?.config_digest]), dirty: DIRTY, rev: EDIT_REV };
    const row = rng.closest('.mojo-row');
    if (row) row.classList.add('is-scrubbing');
  }
});
function undoScrolledSlider() {
  const was = TOUCHED;
  if (!was || was.rng.value === was.value) return;
  was.rng.value = was.value;
  was.rng.dispatchEvent(new Event('input', { bubbles: true }));
  if (was.dirty || SAVE_IN_FLIGHT || JSON.stringify([STATE.config, STATE.config_digest]) !== was.config) return;
  EDIT_REV = was.rev;
  setDirty(false);
}
const clearScrubbing = () => {
  TOUCHED = null;
  document.querySelectorAll('.mojo-row.is-scrubbing').forEach(r => r.classList.remove('is-scrubbing'));
};
document.addEventListener('pointerup', clearScrubbing);
document.addEventListener('pointercancel', () => { undoScrolledSlider(); clearScrubbing(); });
window.addEventListener('resize', updateTabIndicator);

updateTabIndicator();
refreshState(true);
if (typeof fetchLufsStatus === 'function') fetchLufsStatus();
if (typeof startLiveMonitor === 'function') startLiveMonitor();
