'use strict';

// Before first paint: the theme picked in the DSP console, else the system's.
(function () {
  let theme = '';
  try { theme = window.localStorage.getItem('hifi_dsp_theme_v1') || ''; } catch (_) {}
  if (theme !== 'light' && theme !== 'dark') {
    theme = window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  }
  document.documentElement.setAttribute('data-theme', theme);
  document.querySelector('meta[name="theme-color"]').content = theme === 'light' ? '#f5f5f4' : '#17181a';
})();

document.addEventListener('DOMContentLoaded', () => {
  const $ = (id) => document.getElementById(id);
  const VIEWS = { idle: 'setup', preparing: 'preparing', testing: 'testing', done: 'done' };
  const TEXTS = JSON.parse($('texts').textContent);  // empty in English, which is what the sources are in
  const STEPS = ['a', 'b', 'match'];
  const PICKS = 'hifi_abx_picks';
  const LISTEN_MS = 1000;

  let state = null;
  let options = null;
  let startTouched = false;
  let busy = false;
  let offline = false;
  let timer = 0;
  let answerFrom = 0;
  let endAsked = false;
  let picks = {};
  try { picks = JSON.parse(window.localStorage.getItem(PICKS)) || {}; } catch (_) {}

  function tr(text, values = {}) {
    return (TEXTS[text] || text).replace(/\{(\w+)\}/g, (slot, name) => (name in values ? values[name] : slot));
  }

  /** Leaves an element alone when nothing changes, so polling does not make a screen reader repeat it. */
  function put(id, text) {
    if ($(id).textContent !== String(text)) $(id).textContent = text;
  }

  const clock = (sec) => `${Math.floor(sec / 60)}:${String(Math.floor(sec % 60)).padStart(2, '0')}`;

  function notice(text) {
    put('notice', text || '');
    $('notice').hidden = !text;
  }

  async function request(path, body) {
    const init = body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {};
    let data = null;
    try {
      const resp = await fetch(`api/${path}`, init);
      data = await resp.json();
      if (resp.ok) return data;
    } catch (_) {}
    throw new Error((data && data.error) || tr('The test service is not responding. Please try again later.'));
  }

  // ---- setup ----

  function fill(select, rows, wanted) {
    const key = JSON.stringify(rows);
    if (select.dataset.key === key) return;
    const keep = select.value || wanted;
    select.dataset.key = key;
    select.replaceChildren(...rows.map((r) => {
      const o = new Option(r.why ? tr('{name} ({reason})', { name: r.name, reason: r.why }) : r.name, r.id);
      o.disabled = Boolean(r.why) && select.id !== 'player';
      return o;
    }));
    const usable = rows.filter((r) => !r.why);
    const found = rows.some((r) => r.id === keep && (!r.why || select.id === 'player'));
    select.value = found ? keep : (usable[0] || rows[0] || { id: '' }).id;
  }

  function segments(box, name, items, wanted) {
    if (box.childElementCount) return;
    items.forEach(([value, text]) => {
      const label = document.createElement('label');
      const input = Object.assign(document.createElement('input'), { type: 'radio', name, value, checked: value === wanted });
      label.append(input, text);
      box.append(label);
    });
    if (!box.querySelector(':checked')) box.querySelector('input').checked = true;
  }

  const chosen = (name) => Number(document.querySelector(`input[name="${name}"]:checked`).value);
  const player = () => options.players.find((p) => p.id === $('player').value);

  function drawSetup() {
    if (!options) return;
    const ready = options.players.filter((p) => !p.why);
    const usual = ready.find((p) => p.id === picks.player) || ready[0] || { id: picks.player };
    fill($('player'), options.players.map(({ id, name }) => ({ id, name })), usual.id);
    const p = player();
    fill($('a'), options.presets, picks.a || (p && p.preset));
    fill($('b'), options.presets, picks.b || (options.presets.find((x) => !x.why && x.id !== $('a').value) || {}).id);
    segments($('seconds'), 'seconds', options.seconds.map((n) => [n, tr('{count} s', { count: n })]), picks.seconds || 15);
    segments($('trials'), 'trials', options.trials.map((t) => [t.count, t.count]), picks.trials || 16);

    const track = p && p.track;
    const title = track ? [track.title, track.artist].filter(Boolean).join(' · ') : '';
    put('track', !p ? tr('No player was found.') : p.why || tr('Current track: {title}', { title }));
    $('track').classList.toggle('stop', !p || Boolean(p.why));
    $('start-field').hidden = !p || Boolean(p.why);
    if (track && !p.why) {
      for (const input of $('seconds').querySelectorAll('input')) {
        input.disabled = Number(input.value) > track.duration;
        input.parentElement.hidden = input.disabled;
      }
      if (chosen('seconds') > track.duration) $('seconds').querySelector('input:enabled').checked = true;
      const last = Math.max(0, Math.floor(track.duration - chosen('seconds') - 1));
      $('start').max = last;
      if (!startTouched) $('start').value = Math.min(last, Math.floor(track.position));
      const from = clock(Number($('start').value));
      put('start-out', `${from} / ${clock(track.duration)}`);
      $('start').setAttribute('aria-valuetext', from);
    }
    const count = chosen('trials');
    put('needed', options.trials.find((t) => t.count === count).needed);
    $('same').hidden = !$('a').value || $('a').value !== $('b').value;
    $('go').disabled = busy || !p || Boolean(p.why) || !$('a').value || !$('b').value || $('a').value === $('b').value;
  }

  async function loadOptions() {
    const fresh = await request('options');
    const before = options && player();
    options = fresh;
    const after = before && options.players.find((p) => p.id === before.id);
    if (before && after && before.track && after.track && before.track.title !== after.track.title) startTouched = false;
    drawSetup();
  }

  // ---- test ----

  function drawPreparing(s) {
    put('step', s.step === 'a' ? tr('Preparing preset A') : s.step === 'b' ? tr('Preparing preset B') : tr('Matching the loudness of both presets'));
    const n = Math.max(0, STEPS.indexOf(s.step));
    $('step-bar').value = n;
    put('step-count', `${n + 1} / ${STEPS.length}`);
  }

  function drawTesting(s) {
    put('count', `${s.trial} / ${s.trials}`);
    put('count-spoken', tr('Question {number} of {total}', { number: s.trial, total: s.trials }));
    $('bar').max = s.trials;
    $('bar').value = s.trial - 1;
    for (const side of ['a', 'b']) {
      put(`name-${side}`, s.names[side]);
      $(`name-${side}`).title = s.names[side];
    }
    document.querySelectorAll('[data-play]').forEach((b) => {
      b.classList.toggle('on', s.now === b.dataset.play);
      b.setAttribute('aria-pressed', String(s.now === b.dataset.play));
      b.setAttribute('aria-disabled', String(busy));
    });
    const wait = answerFrom - Date.now();
    document.querySelectorAll('[data-answer]').forEach((b) => { b.setAttribute('aria-disabled', String(busy || !s.heard_x || wait > 0)); });
    if (s.heard_x && wait > 0) setTimeout(() => { if (state && state.phase === 'testing') drawTesting(state); }, wait + 20);
    put('now', busy && s.rates.a !== s.rates.b ? tr('Switching…')
      : s.now ? tr('Playing {clip} on repeat', { clip: s.now.toUpperCase() })
        : tr('Select A, B or X, or press its key, to listen.'));
    $('rates').hidden = s.rates.a === s.rates.b;
  }

  /** Both sides in one line, in the units that are the same in every language. */
  const pair = (a, b, unit) => `A\u00a0${a}\u00a0${unit} · B\u00a0${b}\u00a0${unit}`;

  function drawDone(s) {
    const r = s.result;
    const passed = r.complete && r.correct >= r.needed;
    const uneven = r.rates.a !== r.rates.b;
    put('outcome', !r.complete ? tr('Ended early') : passed ? tr('Passed') : tr('Not passed'));
    put('score', `${r.complete ? r.correct : r.answered} / ${s.trials}`);
    $('score').classList.toggle('ok', passed);
    put('score-spoken', r.complete
      ? tr('{correct} of {total} answers correct', { correct: r.correct, total: s.trials })
      : tr('{answered} of {total} questions answered', { answered: r.answered, total: s.trials }));
    put('verdict', !r.complete ? tr('This test is not scored.')
      : !passed ? tr('No audible difference between the two presets was confirmed.')
        : uneven ? tr('The output sample rates differ, so the result is for reference only.')
          : tr('The difference between the two presets was audible.'));
    $('chance').hidden = !r.complete;
    if (r.complete) {
      put('chance', r.guess < 0.001 ? tr('Less than 0.1% chance of guessing this score')
        : tr('{chance}% chance of guessing this score', { chance: (r.guess * 100).toFixed(r.guess < 0.1 ? 1 : 0) }));
    }
    const facts = [
      [tr('Preset A'), s.names.a], [tr('Preset B'), s.names.b], [tr('Track'), s.track],
      [tr('Clip'), `${clock(s.start)}–${clock(s.start + s.seconds)}`],
      [tr('Loudness adjustment'), r.gains.a || r.gains.b ? pair(r.gains.a, r.gains.b, 'dB') : tr('Not needed')],
    ];
    if (uneven) facts.push([tr('Output sample rate'), pair(r.rates.a / 1000, r.rates.b / 1000, 'kHz')]);
    $('facts').replaceChildren(...facts.flatMap(([k, v]) => {
      const dt = document.createElement('dt');
      const dd = document.createElement('dd');
      dt.textContent = k;
      dd.textContent = v;
      return [dt, dd];
    }));
  }

  // ---- shared ----

  function draw(s) {
    // The language of LMS was changed: the server sends the whole page anew in it. The test itself is kept there.
    if (s.lang && s.lang !== document.documentElement.lang) {
      window.location.reload();
      return;
    }
    const changed = !state || state.phase !== s.phase;
    const last = state;
    state = s;
    // Give every new X a moment to be heard, so a double click cannot answer the next question as well.
    if (s.phase === 'testing' && s.heard_x && (changed || !last.heard_x || last.trial !== s.trial)) answerFrom = Date.now() + LISTEN_MS;
    Object.entries(VIEWS).forEach(([phase, id]) => { $(id).hidden = phase !== s.phase; });
    if (s.phase === 'idle') {
      $('setup').hidden = !options;
      drawSetup();
    }
    if (s.phase !== 'idle') startTouched = false;
    if (s.phase === 'preparing') drawPreparing(s);
    if (s.phase === 'testing') drawTesting(s);
    if (s.phase === 'done') drawDone(s);
    if (changed && s.notice) notice(s.notice);
    if (changed && last) (s.phase === 'idle' ? $('title') : $(VIEWS[s.phase]).querySelector('h2')).focus();
  }

  async function poll() {
    clearTimeout(timer);
    if (document.hidden) return;
    try {
      if (!busy) {
        const s = await request('state');
        if (s.phase === 'idle') await loadOptions();
        if (offline) notice('');
        offline = false;
        if (!busy) draw(s);
      }
    } catch (err) {
      offline = true;
      notice(err.message);
    }
    clearTimeout(timer);
    timer = setTimeout(poll, state && state.phase === 'preparing' ? 700 : 3000);
  }

  async function act(path, body) {
    if (busy) {
      endAsked = endAsked || path === 'finish';
      return;
    }
    busy = true;
    notice('');
    if (state) draw(state);
    try {
      const s = await request(path, body || {});
      busy = false;
      draw(s);
    } catch (err) {
      busy = false;
      if (state) draw(state);
      notice(err.message);
    }
    clearTimeout(timer);
    timer = setTimeout(poll, 300);
    if (endAsked) {
      endAsked = false;
      if (state && state.phase === 'testing') act('finish');
    }
  }

  $('setup').addEventListener('input', (ev) => {
    if (ev.target === $('start') || ev.target === $('player')) startTouched = ev.target === $('start');
    drawSetup();
  });

  $('setup').addEventListener('submit', (ev) => {
    ev.preventDefault();
    if (!options || $('go').disabled) return;
    picks = { player: $('player').value, a: $('a').value, b: $('b').value, seconds: chosen('seconds'), trials: chosen('trials') };
    try { window.localStorage.setItem(PICKS, JSON.stringify(picks)); } catch (_) {}
    act('start', { ...picks, start: startTouched ? Number($('start').value) : null });
  });

  document.addEventListener('click', (ev) => {
    const b = ev.target.closest('button');
    if (!b || b.getAttribute('aria-disabled') === 'true') return;
    if (b.dataset.play) act('play', { which: b.dataset.play });
    if (b.dataset.answer) act('answer', { choice: b.dataset.answer, trial: state.trial });
    if (b.dataset.post) act(b.dataset.post);
  });

  document.addEventListener('keydown', (ev) => {
    const key = ev.key.toLowerCase();
    if (!state || state.phase !== 'testing' || ev.repeat || ev.ctrlKey || ev.metaKey || ev.altKey) return;
    if (key === 'a' || key === 'b' || key === 'x') act('play', { which: key });
  });

  // Without nginx the page is at the root of a port of its own.
  if (window.location.pathname === '/') $('console').port = $('console').dataset.port;

  document.addEventListener('visibilitychange', poll);
  poll();
});
