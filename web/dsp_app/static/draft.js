/* Unsaved edits: what the save bar says, a copy that outlives the page, and settings that were saved elsewhere. */

let ELSEWHERE = false; // the server has other settings than those this page was loaded with
let SENT = null; // the settings that are being saved
let OTHER_SEQ = 0; // the first answer of the live monitor that said so

function setDirty(flag) {
  DIRTY = flag;
  if (flag) EDIT_REV += 1;
  else { ELSEWHERE = false; OTHER_SEQ = 0; SENT = null; }
  showSaveState();
  keepDraft();
}

function showSaveState() {
  const pending = !DIRTY && Boolean(STATE?.restart_pending);
  const [colour, text] = RECOVERY_MODE ? ['--err-ink', tr('Read-only recovery mode')]
    : DIRTY ? ['--accent', tr('Unsaved changes')]
      : pending ? ['--accent', tr('Settings saved')] : ['--ok-ink', tr('Up to date')];
  document.getElementById('dirty-dot').style.background = `var(${colour})`;
  const said = document.getElementById('dirty-text'), el = document.getElementById('save-note');
  if (said.textContent !== text) said.textContent = text;
  const note = RECOVERY_MODE ? null
    : DIRTY && ELSEWHERE ? [tr('Changed elsewhere'), 'warn', tr('The settings were changed elsewhere. Click “Reset” to load them; your unsaved changes will be discarded.')]
      : pending ? [tr('Not applied'), 'on', tr('The music server did not confirm the settings. Save again; if that fails, restart the music server.')] : null;
  if (note) setBadge(el, ...note);
  el.classList.toggle('hidden', !note);
  document.body.classList.toggle('is-dirty', !RECOVERY_MODE && (DIRTY || pending)); // fills the save button
}

/* Material removes the page with its dialog and does not ask. The copy lasts as long as this tab of the browser. */
const DRAFT_KEY = 'hifi_dsp_draft_v1';
let DRAFT_TIMER = null;

const currentDraft = () => ({ digest: STATE.config_digest, config: STATE.config, preset: ACTIVE_PRESET, headroom: [...PRESET_HEADROOM_MODE], sent: SENT });

function storeDraft() {
  clearTimeout(DRAFT_TIMER);
  DRAFT_TIMER = null;
  try { sessionStorage.setItem(DRAFT_KEY, JSON.stringify(currentDraft())); } catch (_) {}
}

function keepDraft() {
  clearTimeout(DRAFT_TIMER);
  DRAFT_TIMER = DIRTY ? setTimeout(storeDraft, 300) : null;
  try { if (!DIRTY) sessionStorage.removeItem(DRAFT_KEY); } catch (_) {}
}

function readDraft() {
  if (DIRTY && STATE?.config) return currentDraft();
  try { return JSON.parse(sessionStorage.getItem(DRAFT_KEY)); } catch (_) { return null; }
}

/* Whether the settings on the server are those of the draft. The server completes effects, so that they may hold more there. */
function isSaved(now, was, more = false) {
  if (Object(was) !== was) return now === was;
  const keys = o => Object.keys(o).sort().join();
  return Object(now) === now && (more || keys(now) === keys(was)) && Object.keys(was).every(k => isSaved(now[k], was[k], more || k === 'effects'));
}

/* Puts the edits back into the settings just loaded, still unsaved. A page that was closed while it saved may find them there already. */
function restoreDraft(draft) {
  const ids = config => Object.keys(config.presets).join();
  const onServer = config => isSaved(STATE.config, config) && ids(STATE.config) === ids(config);
  if (!draft?.config?.presets || onServer(draft.config)) return;
  // The page may have been closed while it saved earlier edits; the later ones build on those.
  if (draft.digest !== STATE.config_digest && !(draft.sent && onServer(draft.sent))) return toast(tr('The settings have changed in the meantime. Your unsaved changes could not be restored.'), true);
  STATE.config = draft.config;
  ACTIVE_PRESET = draft.preset;
  PRESET_HEADROOM_MODE.clear();
  for (const [id, mode] of draft.headroom) PRESET_HEADROOM_MODE.set(id, mode);
  setDirty(true);
}

/* A field takes a number over when it is left. The dialog can close before that. */
let TYPED = null;
document.addEventListener('input', ev => { if (ev.target.type === 'number' && ev.target.dataset.change) TYPED = ev.target; });
for (const done of ['change', 'focusout']) document.addEventListener(done, () => { TYPED = null; });

window.addEventListener('pagehide', () => {
  if (TYPED?.isConnected && TYPED.value.trim() && Number.isFinite(Number(TYPED.value))) TYPED.dispatchEvent(new Event('change', { bubbles: true }));
  if (DRAFT_TIMER !== null) storeDraft();
});
// The copy is gone when the tab is closed.
window.addEventListener('beforeunload', (ev) => { if (DIRTY) ev.preventDefault(); });

/* Notices from an answer of the live monitor that the settings were saved by another page or program. One answer can be older
   than a save of this page, so it takes two. Without edits the page loads the new settings by itself. */
function followSettings({ config_revision, seq, restart_pending }) {
  if (!config_revision || !STATE?.config_digest || RECOVERY_MODE) return;
  if (SAVE_IN_FLIGHT || REFRESH_IN_FLIGHT || BRIR_MUTS_IN_FLIGHT || BRIR_PENDING_RECONCILE) {
    OTHER_SEQ = 0;
    return;
  }
  if (STATE.config_digest.startsWith(config_revision)) {
    OTHER_SEQ = 0;
    ELSEWHERE = false;
    STATE.restart_pending = restart_pending;
  } else if (!OTHER_SEQ) OTHER_SEQ = seq;
  else if (OTHER_SEQ !== seq) ELSEWHERE = true;
  if (ELSEWHERE && !DIRTY && !isRenderBlocked()) refreshState(false);
  else showSaveState();
}
