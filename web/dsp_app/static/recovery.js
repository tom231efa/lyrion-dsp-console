/* Read-only recovery mode UI lock, banner rendering, and explicit recovery config submission. */

function setRecoveryUiLocked(locked) {
  RECOVERY_MODE = !!locked;
  const saveBtn = document.getElementById('save-btn');
  if (saveBtn) {
    const busy = (typeof SAVE_IN_FLIGHT === 'number' && SAVE_IN_FLIGHT > 0)
      || (typeof REFRESH_IN_FLIGHT === 'number' && REFRESH_IN_FLIGHT > 0);
    saveBtn.disabled = RECOVERY_MODE || busy || !STATE || !STATE.config;
  }
  for (const sel of ['[data-action="create-preset"]', '[data-action="delete-preset"]']) {
    document.querySelectorAll(sel).forEach(el => { el.disabled = RECOVERY_MODE; });
  }
  for (const paneId of ['pane-rack', 'pane-devices']) {
    const pane = document.getElementById(paneId);
    if (!pane) continue;
    pane.querySelectorAll('button, input, select, textarea').forEach(el => {
      if (el.closest && el.closest('#live-monitor-mount')) return;
      el.disabled = RECOVERY_MODE || (el.dataset && el.dataset.conflictDisabled === '1');
    });
  }
  showSaveState();
}

function showRecoveryBanner(msg, rollbackOk = true, preserveJson = null) {
  if (typeof BRIR_PENDING_RECONCILE !== 'undefined') BRIR_PENDING_RECONCILE = null;
  const existingJson = (preserveJson !== null)
    ? preserveJson
    : (document.getElementById('recovery-json')?.value || '');
  setRecoveryUiLocked(true);
  const box = document.getElementById('recovery-banner');
  if (box) {
    const diskHint = (rollbackOk === false)
      ? tr('Save failed; the file on disk may have changed. Check profiles.json, or paste a full copy below.')
      : tr('Click “Recheck” first. If the error remains, fix profiles.json or paste a full copy below.');
    box.classList.remove('hidden');
    box.innerHTML = `
      <div class="section-head">
        <h2 class="section-title recovery-title">${tr('Configuration unavailable (read-only recovery mode)')}</h2>
        <button type="button" class="btn btn-sm btn-ghost" data-action="refresh">${tr('Recheck')}</button>
      </div>
      <p class="recovery-msg">${esc(msg)}</p>
      <p class="recovery-hint">${diskHint} ${tr('If effects.json is damaged, restore it from backup first, then click “Recheck”.')}</p>
      <textarea id="recovery-json" rows="6" aria-label="${tr('Complete configuration JSON')}" placeholder='{"version":15,"default_preset":"...","presets":{...}}'></textarea>
      <div class="recovery-actions">
        <button type="button" class="btn btn-primary btn-sm" data-action="submit-recovery">${tr('Submit repaired config')}</button>
      </div>
    `;
    const ta = document.getElementById('recovery-json');
    if (ta && existingJson) ta.value = existingJson;
  }
  toast(msg, true);
}

function hideRecoveryBanner() {
  RECOVERY_DIGEST = '';
  const box = document.getElementById('recovery-banner');
  if (box) {
    box.classList.add('hidden');
    box.innerHTML = '';
  }
  setRecoveryUiLocked(false);
}

// Keep pasted JSON intact for the server's duplicate key check. A confirmed retry uses the same draft and revision.
async function postConfig(options, raw) {
  for (const allow_restart of [false, true]) {
    const header = JSON.stringify({ ...options, allow_restart });
    const r = await fetch(API('api/save'), {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: header.slice(0, -1) + ',"config":' + raw + '}',
    });
    const res = await r.json();
    if (allow_restart || r.status !== 409 || res.conflict_reason !== 'restart_required') return { r, res };
    if (!confirm(res.message)) return null;
  }
}

async function submitRecoveryConfig() {
  if (!RECOVERY_MODE || SAVE_IN_FLIGHT || REFRESH_IN_FLIGHT) return;
  if (!RECOVERY_DIGEST) return toast(tr('Click “Recheck” to verify the file on disk before submitting'), true);
  const ta = document.getElementById('recovery-json');
  const raw = (ta && typeof ta.value === 'string') ? ta.value.trim() : '';
  if (!raw) return toast(tr('Paste the complete configuration JSON first'), true);
  try {
    JSON.parse(raw);
  } catch (e) {
    return toast(tr('Invalid JSON format: {error}', { error: e.message }), true);
  }
  SAVE_IN_FLIGHT += 1;
  syncActionControlsLock();
  try {
    const saved = await postConfig({ apply_lms: true, recovery: true, expected_digest: RECOVERY_DIGEST }, raw);
    if (!saved) return;
    const { r, res } = saved;
    if (r.ok && (res.ok || res.saved === true)) {
      RECOVERY_DIGEST = '';
      COMMITTED_HEADROOM_MODE.clear();
      toast(res.message || tr('Configuration repaired; normal editing has been restored'), !res.ok);
      await refreshState(true);
      return;
    }
    if (r.status === 409) {
      if (res.conflict_reason === 'disk_invalid') {
        if (typeof res.config_digest === 'string') RECOVERY_DIGEST = res.config_digest;
        showRecoveryBanner(res.message || tr('The configuration on disk has changed; verify it before submitting a repair'), true, raw);
      } else {
        toast(res.message || tr('The configuration on disk has been updated; review the current settings'), true);
        await refreshState(true);
      }
      return;
    }
    if (res && res.rollback_ok === false) {
      showRecoveryBanner(res.message || tr('Recovery failed and rollback verification did not pass (HTTP {status})', { status: r.status }), false, raw);
      return;
    }
    toast(res.message || tr('Recovery failed (HTTP {status})', { status: r.status }), true);
  } catch (e) {
    toast(tr('Recovery failed: {error}', { error: e.message }), true);
  } finally {
    SAVE_IN_FLIGHT -= 1;
    syncActionControlsLock();
  }
}
