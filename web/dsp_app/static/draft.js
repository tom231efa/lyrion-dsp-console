/* Unsaved edits: what the save bar says, a copy that outlives the page, and settings that were saved elsewhere. */

let ELSEWHERE = false; // the server has other settings than those this page was loaded with
let SENT = []; // saves without an answer yet: the `id`, which the server keeps with the settings, and the `rev` of the edits in it
let SAVED_REV = -1; // the edits that the server has confirmed
let OTHER_SEQ = 0; // the first answer of the live monitor that said so

function setDirty(flag) {
  DIRTY = flag;
  if (flag) EDIT_REV += 1;
  else { ELSEWHERE = false; OTHER_SEQ = 0; SENT = []; SAVED_REV = -1; }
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
    : DIRTY && ELSEWHERE ? [tr('Changed elsewhere'), 'warn', tr('The settings were changed elsewhere. Click “Reset” to load them; your unsaved changes will be discarded')]
      : pending ? [tr('Not applied'), 'on', tr('The music server did not confirm the settings. Save again; if that fails, restart the music server')] : null;
  if (note) setBadge(el, ...note);
  el.classList.toggle('hidden', !note);
  document.body.classList.toggle('is-dirty', !RECOVERY_MODE && (DIRTY || pending)); // fills the save button
}

/* Material removes the page with its dialog and does not ask. The copy lasts as long as this tab of the browser. */
const DRAFT_KEY = 'hifi_dsp_draft_v1';
let DRAFT_TIMER = null;

const currentDraft = () => ({ digest: STATE.config_digest, config: STATE.config, preset: ACTIVE_PRESET, headroom: [...PRESET_HEADROOM_MODE], rev: EDIT_REV, sent: SENT });
const hasEdits = () => DIRTY && EDIT_REV !== SAVED_REV;

function storeDraft() {
  clearTimeout(DRAFT_TIMER);
  DRAFT_TIMER = null;
  try { sessionStorage.setItem(DRAFT_KEY, JSON.stringify(currentDraft())); } catch (_) {}
}

function keepDraft() {
  clearTimeout(DRAFT_TIMER);
  DRAFT_TIMER = hasEdits() ? setTimeout(storeDraft, 300) : null;
  try { if (!hasEdits()) sessionStorage.removeItem(DRAFT_KEY); } catch (_) {}
}

function readDraft() {
  if (DIRTY && STATE?.config) return hasEdits() ? currentDraft() : null;
  try { return JSON.parse(sessionStorage.getItem(DRAFT_KEY)); } catch (_) { return null; }
}

/* The save of this page that wrote the settings now on the server, if nobody has saved since. */
const ownSave = (sent, { last_save: last, config_digest: digest }) => (last && last.digest === digest ? sent?.find?.(save => save.id === last.id) : undefined);

/* The answer to a save can get lost. If that save came through, the page goes on from there. */
async function settleSaves() {
  const at = STATE, now = await (await fetch(API('api/state'))).json(), own = ownSave(SENT, now);
  if (!own || STATE !== at) return;
  STATE.config_digest = now.config_digest;
  SAVED_REV = own.rev;
  SENT = [];
  keepDraft();
}

/* Puts the edits back into the settings just loaded, still unsaved, unless those are not the ones that were edited. The page may
   have been closed while it saved: then the settings are its own if nobody has saved since, and later edits build on them. */
function restoreDraft(draft) {
  if (!draft?.config?.presets) return;
  const own = ownSave(draft.sent, STATE);
  if (own && own.rev === draft.rev) return;
  if (!own && draft.digest !== STATE.config_digest) return toast(tr('The settings have changed in the meantime. Your unsaved changes could not be restored'), true);
  STATE.config = draft.config;
  ACTIVE_PRESET = draft.preset;
  PRESET_HEADROOM_MODE.clear();
  for (const [id, mode] of draft.headroom) PRESET_HEADROOM_MODE.set(id, mode);
  setDirty(true);
}

/* A number or a name is taken over when its field is left. The dialog can close before that. */
let TYPED = null;
document.addEventListener('input', ev => { if (ev.target.dataset.change && (ev.target.type === 'number' || ev.target.dataset.change === 'preset-name')) TYPED = ev.target; });
for (const done of ['change', 'focusout']) document.addEventListener(done, () => { TYPED = null; });

window.addEventListener('pagehide', () => {
  if (TYPED?.isConnected && TYPED.value.trim() && (TYPED.type !== 'number' || Number.isFinite(Number(TYPED.value)))) TYPED.dispatchEvent(new Event('change', { bubbles: true }));
  if (DRAFT_TIMER !== null) storeDraft();
});
// The copy is gone when the tab is closed.
window.addEventListener('beforeunload', (ev) => { if (hasEdits() || (TYPED?.isConnected && TYPED.value !== TYPED.defaultValue)) ev.preventDefault(); });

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
  else if (OTHER_SEQ !== seq && !(DIRTY && SENT.length)) ELSEWHERE = true; // else it may be a save of this page, which the next one finds out
  if (ELSEWHERE && !DIRTY && !isRenderBlocked()) refreshState(false);
  else showSaveState();
}
