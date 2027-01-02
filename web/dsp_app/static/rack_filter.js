/* Strictly binary Headphone / Speaker rack view filter (display-only, never mutates preset config). */

const RACK_MODE_STORAGE_KEY = 'hifi_dsp_rack_mode_v1';
const RACK_HP_ONLY_IDS = new Set([...RULES.groups.headphones, 'brir']);
const RACK_SP_ONLY_IDS = new Set(RULES.groups.speakers);

let RACK_MODE = 'headphone';
let VIEW_GEN = 0;
const RACK_MANUAL_MODE = new Map();

function _readRackModePrefs() {
  try {
    if (typeof localStorage === 'undefined') return {};
    const raw = localStorage.getItem(RACK_MODE_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) ? parsed : {};
  } catch (_) {
    return {};
  }
}

function _writeRackModePref(presetId, mode) {
  if (!presetId || (mode !== 'headphone' && mode !== 'speaker')) return;
  try {
    if (typeof localStorage === 'undefined') return;
    const prefs = _readRackModePrefs();
    prefs[presetId] = mode;
    localStorage.setItem(RACK_MODE_STORAGE_KEY, JSON.stringify(prefs));
  } catch (_) {}
}

function removeRackModePref(presetId) {
  if (!presetId) return;
  RACK_MANUAL_MODE.delete(presetId);
  try {
    if (typeof localStorage === 'undefined') return;
    const prefs = _readRackModePrefs();
    if (presetId in prefs) {
      delete prefs[presetId];
      localStorage.setItem(RACK_MODE_STORAGE_KEY, JSON.stringify(prefs));
    }
  } catch (_) {}
}

function isEffectVisibleInRackMode(fid, mode = RACK_MODE) {
  if (mode === 'speaker') return !RACK_HP_ONLY_IDS.has(fid);
  return !RACK_SP_ONLY_IDS.has(fid);
}

function getHiddenEnabledEffects(preset, mode = RACK_MODE) {
  const eff = preset?.effects || {};
  const hiddenSet = (mode === 'speaker') ? RACK_HP_ONLY_IDS : RACK_SP_ONLY_IDS;
  const out = [];
  for (const id of hiddenSet) {
    if (eff[id]?.enabled) out.push({ id, name: fxDisplayName(id) });
  }
  return out;
}

function syncRackModeForPreset(presetId, preset, { forceAuto = false } = {}) {
  if (!presetId || !preset) return RACK_MODE;
  if (!forceAuto && RACK_MANUAL_MODE.has(presetId)) {
    RACK_MODE = RACK_MANUAL_MODE.get(presetId);
    return RACK_MODE;
  }
  const eff = preset.effects || {};
  const hpOn = Array.from(RACK_HP_ONLY_IDS).some(id => !!eff[id]?.enabled);
  const spOn = Array.from(RACK_SP_ONLY_IDS).some(id => !!eff[id]?.enabled);
  if (hpOn && !spOn) {
    RACK_MODE = 'headphone';
  } else if (spOn && !hpOn) {
    RACK_MODE = 'speaker';
  } else {
    const saved = _readRackModePrefs()[presetId];
    RACK_MODE = (saved === 'speaker' || saved === 'headphone') ? saved : 'headphone';
  }
  return RACK_MODE;
}

function setRackMode(mode) {
  const next = (mode === 'speaker') ? 'speaker' : 'headphone';
  if (RACK_MODE === next) return;
  RACK_MODE = next;
  VIEW_GEN += 1;
  if (ACTIVE_PRESET) {
    RACK_MANUAL_MODE.set(ACTIVE_PRESET, next);
    _writeRackModePref(ACTIVE_PRESET, next);
  }
  renderPresetEditor();
}

function jumpToRackEffect(fid) {
  if (!fid) return;
  const targetMode = RACK_SP_ONLY_IDS.has(fid) ? 'speaker' : (RACK_HP_ONLY_IDS.has(fid) ? 'headphone' : RACK_MODE);
  if (RACK_MODE !== targetMode) {
    RACK_MODE = targetMode;
    VIEW_GEN += 1;
    if (ACTIVE_PRESET) {
      RACK_MANUAL_MODE.set(ACTIVE_PRESET, targetMode);
      _writeRackModePref(ACTIVE_PRESET, targetMode);
    }
  }
  COLLAPSED_FX.delete(fid);
  renderPresetEditor();
  const card = document.querySelector(`[data-fx-card="${CSS.escape(fid)}"]`);
  if (card && typeof card.scrollIntoView === 'function') {
    const calm = typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches;
    card.scrollIntoView({ behavior: calm ? 'auto' : 'smooth', block: 'center' });
  }
}
