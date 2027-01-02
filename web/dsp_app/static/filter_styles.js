/* Filter styles and DSD modulators: those that are built in, and those that are files. STATE.filter_styles and STATE.dsd_modulators
 * have the files that can be used. */

const FILTER_NAMES = { p20: 'P20', q20: 'Q20', kaiser: 'Kaiser', fluency: 'Fluency', apodizing: 'Apodizing', gauss: 'Gauss-150', gauss150: 'Gauss-150', gauss180: 'Gauss-180', nos: 'NOS' };

const isStyleFile = win => typeof win === 'string' && win.startsWith('style:');
const styleFile = win => (STATE?.filter_styles || []).find(s => s.id === win);
const playedWindow = win => (isStyleFile(win) && !styleFile(win) ? 'wta' : win); // as the engine does without the file
const hasFixedLength = window => !holds(settingsOf('wta_upsampler').taps.when, { window }); // which says nothing then
const worksAt = (win, fs, ratio) => ratio > 1 || win === 'apodizing' || fs >= (styleFile(win)?.at_1x ?? Infinity);
const takesVoicing = window => !conflictsOf({ effects: { wta_upsampler: { enabled: true, window }, chord_voicing: { enabled: true } } }).length;

function filterLabel(win, taps, name = '') {
  if (isStyleFile(win)) return name || styleFile(win)?.short || win.slice(6);
  const known = FILTER_NAMES[win];
  return known && hasFixedLength(win) ? known : `${tapShortLabel(taps)} ${known || 'WTA'}`;
}

function filterMenuHtml(win) {
  const groups = [
    ['Chord', [['wta', tr('Chord WTA (auto)')], ['p20', 'Chord P20'], ['q20', 'Chord Q20']]],
    [tr('Classic'), [['fluency', 'Esoteric Fluency'], ['apodizing', 'Meridian Apodizing'], ['gauss150', 'Gaussian 150 dB'], ['gauss180', 'Gaussian 180 dB'], ['kaiser', 'Kaiser'], ['nos', tr('NOS (no filter)')]]],
  ];
  for (const s of STATE?.filter_styles || []) addToGroup(groups, s.own ? tr('Custom') : s.group, [s.id, s.name]);
  return groupsHtml(groups, win === 'gauss' ? 'gauss150' : win);
}

/* ---------- DSD modulators ---------- */
const builtInModulator = id => settingsOf('wta_upsampler').dsd_modulator.one_of.includes(id);
const modulatorFile = id => (STATE?.dsd_modulators || []).find(m => m.id === id);
const modulatorLabel = id => modulatorFile(id)?.short || id.toUpperCase();

/* What plays. Those that are files need a whole ratio of the DSD rate to that of the engine; without the file, the engine takes the
 * one that it holds itself. */
function playedModulator(id, ratio = 1) {
  if (builtInModulator(id)) return id;
  return (Number.isInteger(ratio) && [id, 'low-noise'].find(modulatorFile)) || 'clans-7';
}

function modulatorMenuHtml(id) {
  const groups = [['', [['clans-7', tr('CLANS-7 · 7th-order')], ['clans-5', tr('CLANS-5 · 5th-order')]]]];
  for (const m of STATE?.dsd_modulators || []) addToGroup(groups, m.own ? tr('Custom') : m.group, [m.id, m.name]);
  return groupsHtml(groups, playedModulator(id));
}

/* ---------- Response ---------- */
/* As the engine works it out, by file, rate and ratio. null: it could not be had. */
const STYLE_RESPONSES = new Map();

async function requestStyleResponse(key, body) {
  STYLE_RESPONSES.set(key, null);
  try {
    const r = await fetch(API('api/styles/response'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (r.status >= 500) throw new Error(r.status);
    const answer = await r.json();
    if (!r.ok || !answer.ok) return;
    STYLE_RESPONSES.set(key, answer);
    renderCurveSvg();
  } catch (_) {
    STYLE_RESPONSES.delete(key); // no answer this time; the next drawing asks again
  }
}

function styleMagDb(f, win, fs, ratio) {
  const style = styleFile(win);
  if (!style || !worksAt(win, fs, ratio) || typeof fetch !== 'function') return 0;
  const key = `${win}|${style.version}|${fs}|${ratio}`;
  if (!STYLE_RESPONSES.has(key)) requestStyleResponse(key, { style: win, rate: fs, ratio });
  const curve = STYLE_RESPONSES.get(key);
  if (!curve) return 0;
  const at = Math.min(f / curve.step_hz, curve.db.length - 1), i = Math.min(Math.floor(at), curve.db.length - 2);
  return curve.db[i] + (at - i) * (curve.db[i + 1] - curve.db[i]);
}
