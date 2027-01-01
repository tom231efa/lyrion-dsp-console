/* Filter styles: those built into the engine, and those that are files. STATE.filter_styles has the files that can be used. */

const NON_CHORD_WINDOWS = new Set(['fluency', 'apodizing', 'nos']);
const FILTER_NAMES = { p20: 'P20', q20: 'Q20', kaiser: 'Kaiser', fluency: 'Fluency', apodizing: 'Apodizing', gauss: 'Gauss-150', gauss150: 'Gauss-150', gauss180: 'Gauss-180', nos: 'NOS' };
const FIXED_FILTERS = new Set(['fluency', 'apodizing', 'gauss', 'gauss150', 'gauss180', 'nos']); // their length says nothing

const isStyleFile = win => typeof win === 'string' && win.startsWith('style:');
const styleFile = win => (STATE?.filter_styles || []).find(s => s.id === win);
const playedWindow = win => (isStyleFile(win) && !styleFile(win) ? 'wta' : win); // as the engine does without the file
const hasFixedLength = win => FIXED_FILTERS.has(win) || isStyleFile(win);
const worksAt = (win, fs, ratio) => ratio > 1 || win === 'apodizing' || fs >= (styleFile(win)?.at_1x ?? Infinity);
const takesVoicing = win => !NON_CHORD_WINDOWS.has(win) && !isStyleFile(win);

function filterLabel(win, taps, name = '') {
  if (isStyleFile(win)) return name || styleFile(win)?.short || win.slice(6);
  return FIXED_FILTERS.has(win) ? FILTER_NAMES[win] : `${tapShortLabel(taps)} ${FILTER_NAMES[win] || 'WTA'}`;
}

function filterMenuHtml(win) {
  const groups = [
    ['Chord', [['wta', tr('Chord WTA (auto)')], ['p20', 'Chord P20'], ['q20', 'Chord Q20']]],
    [tr('Classic'), [['fluency', 'Esoteric Fluency'], ['apodizing', 'Meridian Apodizing'], ['gauss150', 'Gaussian 150 dB'], ['gauss180', 'Gaussian 180 dB'], ['kaiser', 'Kaiser'], ['nos', tr('NOS (no filter)')]]],
  ];
  for (const s of STATE?.filter_styles || []) {
    const title = s.own ? tr('Custom') : s.group;
    let group = groups.find(g => g[0] === title);
    if (!group) groups.push(group = [title, []]);
    group[1].push([s.id, s.name]);
  }
  const at = win === 'gauss' ? 'gauss150' : win;
  return groups.map(([title, items]) => `<optgroup label="${esc(title)}">${items.map(([id, name]) =>
    `<option value="${esc(id)}" ${at === id ? 'selected' : ''}>${esc(name)}</option>`).join('')}</optgroup>`).join('');
}

/* The response as the engine works it out, by file, rate and ratio. null: it could not be had. */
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
