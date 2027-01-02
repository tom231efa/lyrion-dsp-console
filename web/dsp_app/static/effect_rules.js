/* The rules of the effects: RULES is effect_rules.json, which the server puts into the page. It is read as in
 * scripts/hifi_pipeline/effect_rules.py and EffectRules.pm; tests/test_effect_rules.py compares the three. What the page has
 * from the server is valid already. */

/* Without an effect it is the preset itself that is meant. */
const settingsOf = fid => (fid ? RULES.effects[fid]?.settings : RULES.preset) || {};
const usual = fid => Object.fromEntries(Object.entries(settingsOf(fid)).map(([key, d]) => [key, d.default]));
const limitsOf = (fid, key) => settingsOf(fid)[key].range || settingsOf(fid)[key].whole;

/* What an effect is set to. `rate`: that of the track, where known; what needs a higher one is not used then. */
function settings(p, fid, rate = 0) {
  const st = { ...usual(fid), ...(fid ? p?.effects?.[fid] : p) };
  if (rate) for (const [key, d] of Object.entries(settingsOf(fid))) if (rate <= d.above?.[st[key]]) st[key] = d.default;
  return st;
}

const isOn = (p, fid) => p?.effects?.[fid]?.enabled === true;

/* A condition such as "mix <= 1e-9 and mode = nos,os or box != none"; "and" binds closer. A list counts with its largest magnitude. */
const holds = (sentence, st) => sentence.split(' or ').some(part => part.split(' and ').every(test => holdsTest(st, ...test.split(' '))));

function holdsTest(st, left, op, right, ...more) {
  const v = Array.isArray(st[left]) ? Math.max(...st[left].map(Math.abs)) : st[left];
  if (op === '=' || op === '!=') return (op === '=') === right.split(',').some(w => (typeof v === 'number' ? Number(w) === v : w === String(v)));
  let limit = right in st ? st[right] : Number(right);
  for (let i = 0; i < more.length; i += 2) limit += more[i] === '-' ? -more[i + 1] : Number(more[i + 1]);
  return { '<': v < limit, '<=': v <= limit, '>': v > limit, '>=': v >= limit, '~': Math.abs(v - limit) <= 1e-6 }[op];
}

/* Whether an effect is on and does something. */
function acts(p, fid, rate = 0) {
  if (!isOn(p, fid)) return false;
  const st = settings(p, fid, rate), { idle } = RULES.effects[fid] || {};
  const missing = Object.entries(settingsOf(fid)).some(([key, d]) => d.needed && !st[key] && holds(d.needed, st)); // nothing chosen yet
  return !missing && !(idle && holds(idle, st));
}

/* The combinations that cannot be saved, as [rule, the effects on each side]. `stages`: programs ahead of the engine. */
function conflictsOf(p, stages = []) {
  const groups = { ...RULES.groups, stages };
  return RULES.conflicts.filter(rule => rule.at !== 'play').flatMap(rule => {
    const counts = fid => (rule.at === 'save' ? isOn : acts)(p, fid);
    const used = rule.sides.map(side => side.flatMap(name => groups[name] || [name]).filter(counts)).filter(side => side.length);
    const all = () => Object.fromEntries(used.flat().flatMap(fid => Object.entries(settings(p, fid)).map(([key, v]) => [`${fid}.${key}`, v])));
    const hit = rule.needs ? used.length && !isOn(p, rule.needs) : used.length > 1 && (!rule.if || holds(rule.if, all()));
    return hit ? [[rule, used]] : [];
  });
}

/* Switches off what stands in the way: the first side of each rule stays. */
function withoutConflicts(p, stages) {
  for (let hit; (hit = conflictsOf(p, stages)[0]);) {
    for (const fid of hit[0].needs ? hit[1][0] : hit[1].slice(1).flat()) p.effects[fid].enabled = false;
  }
}
