/* Dedicated Live Per-Player Output Monitor (polls /api/live every 3s without disturbing editor drafts). */

let LIVE_POLL_TIMER = null;
let LIVE_TICK_TIMER = null;
let LIVE_ABORT = null;
let LIVE_REQ_SEQ = 0;
let LIVE_SNAPSHOT = null;
let LIVE_SNAPSHOT_AT = 0;
let LIVE_SELECTED_MAC = '';
let LIVE_PRESET = '';

function liveFmtRate(hz) {
  const r = Number(hz || 0);
  if (r >= 2000000) return `DSD${64 * 2 ** Math.round(Math.log2(r / 2822400))}`;
  if (!(r > 0)) return '—';
  const k = r / 1000;
  if (r === 11025 || r === 22050) return String(k) + '\u00a0kHz';
  return (Math.abs(k - Math.round(k)) < 0.05 ? String(Math.round(k)) : k.toFixed(1)) + '\u00a0kHz';
}

function liveFmtTime(sec) {
  if (typeof sec !== 'number' || !Number.isFinite(sec) || sec < 0) return '—:—';
  const s = Math.floor(sec);
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${m}:${rem < 10 ? '0' : ''}${rem}`;
}

function liveFmtDb(v, digits = 2) {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—';
  return `${signedNum(v, digits)}\u00a0dB`;
}

/* LMS has names of its own for some file types. */
function liveFmtType(type) {
  return ({ flc: 'FLAC', aif: 'AIFF', alc: 'ALAC', alcx: 'ALAC', wvp: 'WavPack' })[type] || String(type).toUpperCase();
}

function liveEnsureMount() {
  const mount = document.getElementById('live-monitor-mount');
  if (!mount) return null;
  if (mount.dataset.built === '1') return mount;
  mount.dataset.built = '1';
  const level = (id, label) => `
          <div class="live-level"><dt>${label}</dt><dd class="num" id="${id}"></dd></div>`;
  mount.innerHTML = `
    <section class="panel live-panel" aria-label="${tr('Live output')}">
      <div class="live-top">
        <div class="live-player-tabs" id="live-player-tabs"></div>
        <span class="badge" id="live-state" data-room="${tr('Paused')}"></span>
      </div>
      <div class="live-track">
        <img class="live-cover" id="live-cover" alt="" hidden>
        <div class="live-names">
          <div class="live-track-title" id="live-track-title"></div>
          <div class="live-track-sub" id="live-track-sub"></div>
        </div>
      </div>
      <div class="live-playhead" id="live-playhead" hidden>
        <div class="live-progress"><div class="live-progress-fill" id="live-progress-fill"></div></div>
        <span class="num" id="live-time"></span>
      </div>
      <div class="live-path num" id="live-path"></div>
      <div class="live-levels" id="live-levels" hidden>
        <dl>${level('live-gain', tr('Gain'))}${level('live-peak', tr('Peak'))}${level('live-rt', tr('Speed'))}
        </dl>
        <span class="live-notes" id="live-notes"></span>
      </div>
    </section>
  `;
  document.getElementById('live-cover').onerror = ev => { ev.target.hidden = true; };
  return mount;
}

/* What has nothing to say takes no room. */
function liveSetHtml(id, html, hint = '') {
  const el = document.getElementById(id);
  if (!el) return;
  if (el.dataset.shown !== html) el.innerHTML = el.dataset.shown = html;
  if (el.title !== hint) el.title = hint;
  el.hidden = !html;
}

const liveSetText = (id, text, hint) => liveSetHtml(id, esc(text), hint);

function liveSetLevel(id, val, { warn = false, hint = '' } = {}) {
  liveSetText(id, val, hint);
  const el = document.getElementById(id);
  if (!el) return;
  el.classList.toggle('is-warn', warn);
  if (el.parentElement) el.parentElement.hidden = !val;
}

function liveSetState(text, kind = '', full = '') {
  setBadge(document.getElementById('live-state'), text, kind, full);
}

/* LMS has a number for the cover of a track and an address for that of a stream. The console is beside LMS, unless it runs by itself. */
function liveSetCover(pl) {
  const el = document.getElementById('live-cover'), [root, inLms] = (window.location.pathname || '').split('/plugins/'), cover = pl?.track?.cover || '';
  const path = /^-?\w+$/.test(cover) ? `music/${cover}/cover.jpg` : /^https?:/.test(cover) ? `imageproxy/${encodeURIComponent(cover)}/image.jpg` : cover.replace(/^\/+/, '');
  const src = inLms && /^[^?#]+$/.test(path) ? `${root}/${path.replace(/(\.\w+)$/, '_150x150_o$1')}` : ''; // a station cannot send a command this way
  if (!el || (el.dataset.src || '') === src) return;
  el.dataset.src = src;
  el.hidden = !src;
  if (src) el.src = src;
}

/* Dot on the preset the monitored player is running, which is not always the one being edited. */
function markPlayingPreset() {
  document.querySelectorAll('#preset-bar .preset-row').forEach(row => {
    const on = Boolean(LIVE_PRESET) && LIVE_PRESET === row.dataset.id;
    row.classList.toggle('is-live', on);
    if (on) row.title = tr('Now playing');
    else row.removeAttribute('title');
    // The dot and the badges stand beside the button with the name.
    const states = [...row.querySelectorAll('.badge')].map(b => b.title || b.textContent).concat(on ? tr('Now playing') : []);
    row.querySelector('.preset-pick')?.setAttribute('aria-description', states.join(', '));
  });
}

function livePickPlayer(players) {
  if (!Array.isArray(players) || !players.length) return { player: null, missingSelected: Boolean(LIVE_SELECTED_MAC || (params.get('mac') || '').trim()) };
  const qMac = (params.get('mac') || '').trim().toLowerCase();
  const preferred = LIVE_SELECTED_MAC || qMac;
  if (preferred) {
    const exact = players.find(p => (p.id || '').toLowerCase() === preferred);
    if (exact) return { player: exact, missingSelected: false };
    // NEVER silently jump to another device when user explicitly selected a missing player
    return { player: null, missingSelected: true };
  }
  const chosen = (
    players.find(p => p.connected && p.mode === 'play') ||
    players.find(p => p.connected && p.mode === 'pause') ||
    players.find(p => p.connected) ||
    players[0]
  );
  return { player: chosen, missingSelected: false };
}

/* The chart and the signal chain of the preset that is playing go by the sample rate of its track and by its player. */
function liveSetSource(source) {
  const was = PLAYING_SOURCE;
  PLAYING_SOURCE = source;
  if (JSON.stringify(was) === JSON.stringify(source) || ![was?.preset, source?.preset].includes(ACTIVE_PRESET)) return;
  updateSignalChainDom();
  renderCurveSvg();
}

/* Nothing but a word on why there is nothing to show. */
function liveClearUi(why, sub = '', isFault = false) {
  if (!liveEnsureMount()) return;
  liveSetState('');
  liveSetText('live-track-title', '');
  liveSetHtml('live-track-sub', isFault ? `<span class="is-warn">${esc(why)}</span>` : esc([why, sub].filter(Boolean).join(' · ')));
  liveSetHtml('live-path', '');
  for (const id of ['live-playhead', 'live-levels']) document.getElementById(id).hidden = true;
  liveSetCover(null);
  LIVE_PRESET = '';
  liveSetSource(null);
  markPlayingPreset();
}

const LIVE_LOSSLESS = new Set(['flc', 'wav', 'aif', 'alc', 'alcx', 'wvp', 'ape', 'pcm', 'dsf', 'dff']);

/* Files hardly ever have six or eight channels that are anything else. */
const liveChannels = count => ({ 6: '5.1', 8: '7.1' })[count] || `${count}ch`;

/* `brief` leaves out what goes without saying. */
function liveInputText(pl, brief = false) {
  const track = pl.track || {}, isDsd = track.type === 'dsf' || track.type === 'dff';
  const parts = [];
  if (track.type && !(brief && LIVE_LOSSLESS.has(track.type))) parts.push(liveFmtType(track.type));
  if (track.samplerate > 0) parts.push(liveFmtRate(track.samplerate));
  if (isDsd && !brief) parts.push('1-bit');
  else if (!isDsd && track.samplesize > 0 && LIVE_LOSSLESS.has(track.type)) parts.push(`${track.samplesize}-bit`); // LMS has one for AAC as well
  if (track.channels > 0 && !(brief && track.channels === 2)) parts.push(liveChannels(track.channels));
  return parts.join(' · ');
}

const LIVE_SHAPERS = { ns192: tr('11th-order noise shaper'), ns768: tr('15th-order noise shaper'), tpdf: tr('Standard dither') };

/* What becomes of more than two channels is said as well. */
function liveOutputText(route, tel, brief = false) {
  const heard = { mix: tr('Stereo'), room: tr('Binaural'), discrete: liveChannels(route.channels) }[route.surround];
  return [liveOutputFormat(route, tel, brief), heard].filter(Boolean).join(' · ');
}

/* No bogus 24-bit on MP3 or PCM DSD64 on DSF slice. */
function liveOutputFormat(route, tel, brief) {
  if (route.native_passthrough) { // the badge says so
    return brief ? '' : [route.format && liveFmtType(route.format), liveFmtRate(route.out_rate), tr('Bit-perfect')].filter(Boolean).join(' · ');
  }
  if (route.dsd_out_rate > 0) {
    if (brief) return liveFmtRate(route.dsd_out_rate);
    const isRealPcmMid = route.out_rate > 0 && route.out_rate < 2000000 && route.out_rate !== route.dsd_out_rate;
    const modPart = (route.kind !== 'slice_dsf' && route.dsd_modulator) ? ` · ${route.modulator_name || String(route.dsd_modulator).toUpperCase()}` : '';
    const output = `${liveFmtRate(route.dsd_out_rate)} ${route.kind === 'slice_dsf' ? tr('DSF slice passthrough') : 'DSF'}${modPart}`;
    return isRealPcmMid ? tr('{output} (PCM {rate})', { output, rate: liveFmtRate(route.out_rate) }) : output;
  }
  if (route.out_rate > 0) {
    const fmtLow = String(route.format || 'flc').toLowerCase(), isMp3 = fmtLow === 'mp3';
    const parts = [liveFmtRate(route.out_rate)];
    if (isMp3 || !brief) parts.unshift(liveFmtType(fmtLow));
    if (!isMp3 && Number(route.out_bits) > 0) parts.push(`${route.out_bits}-bit`);
    if (!isMp3 && !brief && LIVE_SHAPERS[tel?.shaper]) parts.push(LIVE_SHAPERS[tel.shaper]);
    return parts.join(' · ');
  }
  return tr('Awaiting output confirmation…');
}

/* All that is done to the sound in the order in which it is applied, each with the engine's switch and what that says when
   it is off. Those without one are named by the pipeline in `unreported_effects`. */
const LIVE_FX = [
  ['declip_restore'], ['dsd_plus'], ['external'], ['deemphasis'], ['linkwitz_transform', 'linkwitz_active', false],
  ['rme_loudness', 'rme_loudness_active', false], ['peq', 'peq_bands', 0], ['quartet_eq'],
  ['field', 'field_active', false], ['room_fir', 'room_conv_active', false], ['camilladsp'], ['r2r_dac', 'r2r_active', false], ['filter', 'actual_taps', 1],
  ['mojo2_uhd_dsp'], ['chord_voicing', 'voicing', 'wta-ref'], ['analog_tape', 'tape_active', false], ['turntable_vinyl', 'turntable_active', false], ['shellac_78', 'shellac_active', false],
  ['neve_1073', 'neve_1073_active', false], ['pultec_eqp1a', 'pultec_active', false], ['tube_300b', 'tube_300b_active', false],
  ['pass_h2', 'pass_h2_active', false], ['crossfeed', 'crossfeed', 'off'], ['brir', 'brir_active', false],
  ['otl_hd820', 'otl_hd820_active', false], ['headphone_target'], ['phase_invert'],
];

/* Those that say more than the name of their card, or do not have one. */
const LIVE_FX_TEXT = {
  declip_restore: () => tr('Clip repair'),
  external: () => tr('External effect'),
  field: () => tr('Soundstage effect'),
  r2r_dac: tel => `R-2R ${(R2R_MODELS.find(x => x.id === tel.r2r_model) || {}).short || tel.r2r_model} ${(tel.r2r_mode || '').toUpperCase()}`,
  // Not `actual_taps`, which is the length of the first stage when there are two.
  filter: tel => (tel.r2r_active ? '' : filterLabel(tel.window, tel.requested_taps, tel.window_name)),
  turntable_vinyl: tel => turntableLabel(tel.turntable_model),
  shellac_78: tel => shellacLabel(tel.shellac_model),
  otl_hd820: tel => (tel.otl_hd820_h2_pct_fs > 0 ? fxDisplayName('otl_hd820') : ''), // without it only the HD 820 correction runs there
  brir: tel => {
    const room = tel.brir_room === 'custom' ? (tel.brir_wav || tr('Custom room')) : ((BRIR_ROOMS.find(x => x.id === tel.brir_room) || {}).short || tel.brir_room);
    return `BRIR ${room} ${Math.round((tel.brir_mix || 0) * 100)}%`;
  },
};

function liveEffectNames(route, tel) {
  const more = route?.unreported_effects || [];
  const on = ([id, key, off]) => (id === 'declip_restore' ? Boolean(route?.declip_active) : id === 'room_fir' && more.includes('camilladsp') ? false : key ? (tel[key] ?? off) !== off : more.includes(id));
  return LIVE_FX.filter(on).map(([id]) => (LIVE_FX_TEXT[id] ? LIVE_FX_TEXT[id](tel) : fxDisplayName(id))).filter(Boolean);
}

/* What happens to a track without any effect. */
function liveConversions(route, tel) {
  const parts = [];
  const isDsd = route?.in_type === 'dsf' || route?.in_type === 'dff';
  if (isDsd) parts.push(tr('DSD to PCM'));
  else if (route?.dec_rate > 0 && route.source_rate > 0 && route.dec_rate !== route.source_rate) parts.push(tr('Sample rate conversion'));
  if (route?.dsd_out_rate > 0 && !isDsd) parts.push(tr('PCM to DSD'));
  if (route?.format === 'mp3') parts.push(tr('MP3 encoding'));
  if (tel.base_headroom_db < 0) parts.push(tr('Volume reduced by {level} dB', { level: Number((-tel.base_headroom_db).toFixed(2)) }));
  return parts;
}

function liveProcessingText(route, tel) {
  const parts = liveEffectNames(route, tel);
  if (parts.length && !STATE) return ''; // the names arrive with the settings, a moment after the page
  if (!parts.length) parts.push(...liveConversions(route, tel));
  // Said only when the engine and the pipeline have told of everything.
  const told = [...LIVE_FX.map(fx => fx[1]), 'loudness_match_active'];
  const allTold = Array.isArray(route?.unreported_effects) && tel.base_headroom_db === 0 && told.every(key => !key || tel[key] != null);
  if (!parts.length && !tel.loudness_match_active && allTold) parts.push(tr('No active effects'));
  return parts.join(' · ');
}

/* What the total gain is made of, unless that is the headroom of the preset alone. */
function liveGainText(tel) {
  const parts = [];
  const add = (name, db) => { if (Math.abs(db) >= 0.05) parts.push(`${name} ${liveFmtDb(db, 1)}`); };
  add(tr('Headroom'), tel.base_headroom_db);
  add(tr('Effect headroom'), tel.headroom_db - tel.base_headroom_db + (tel.shellac_makeup_db ?? 0));
  if (!tel.loudness_match_active) return parts.length > 1 ? parts.join(' · ') : '';
  if (tel.loudness_dsp_auto_gain) add(tr('Loudness matching'), tel.loudness_dsp_gain_db);
  if (tel.loudness_track_mode && tel.loudness_track_mode !== 'off') {
    const isAlbum = tel.loudness_track_mode === 'album', gain = liveFmtDb(tel.loudness_track_gain_db, 1);
    if (tel.loudness_cache === 'hit') parts.push(isAlbum ? tr('Album {gain}', { gain }) : tr('Track {gain}', { gain }));
  }
  return parts.join(' · ');
}

/* Why the gain of a track is missing or reduced. */
function liveGainBadges(tel) {
  if (!tel.loudness_match_active || !tel.loudness_track_mode || tel.loudness_track_mode === 'off') return '';
  const badges = [];
  if (tel.loudness_cache === 'miss') {
    const why = tel.loudness_miss_reason ?? '';
    if (why === 'declip_unmeasured') badges.push(badge(tr('Unmeasured after repair')));
    else if (why === 'cue_slice') badges.push(badge(tr('Not aligned'), '', tr('Tracks of a CUE sheet are not aligned')));
    else badges.push(badge(tr('Not cached'), '', /^album_/.test(why) ? tr('The loudness data of this album is incomplete')
      : why === 'track_unavailable' ? tr('The loudness of this track cannot be measured')
      : /^(db_error|stat_error|budget_)/.test(why) ? tr('The loudness data could not be read') : tr('The loudness of this track has not been measured')));
  } else if (tel.loudness_cache === 'unavailable') badges.push(badge(tr('Invalid measurement'), 'warn'));
  if (tel.loudness_clip_capped) badges.push(badge(tr('Peak-limited'), 'on', tr('Gain reduced to prevent clipping')));
  return badges.join(' ');
}

function liveLufsText(tel) {
  if (!tel.loudness_match_active || !tel.loudness_track_mode || tel.loudness_track_mode === 'off') return '';
  const parts = [];
  if (typeof tel.loudness_track_lufs === 'number') parts.push(tr('Track {loudness}', { loudness: `${tel.loudness_track_lufs.toFixed(1)}\u00a0LUFS` }));
  if (tel.loudness_track_mode === 'album' && typeof tel.loudness_album_lufs === 'number') parts.push(tr('Album {loudness}', { loudness: `${tel.loudness_album_lufs.toFixed(1)}\u00a0LUFS` }));
  return parts.join(' · ');
}

/* Level of the output against that of the file: what the preset and its effects take away, and what loudness matching adds.
   The shellac record gives back what it reserves. */
function liveTotalGain(tel) {
  if (typeof tel.headroom_db !== 'number') return null;
  return tel.headroom_db + (tel.shellac_makeup_db ?? 0) + (tel.loudness_match_active ? Number(tel.loudness_total_gain_db ?? 0) : 0);
}

function livePatchLevels(pl, tel, route, none = '') {
  const num = v => (typeof v === 'number' && Number.isFinite(v) ? v : null);
  const peak = num(tel.peak_dbfs), gain = liveTotalGain(tel), clips = Number(tel.clipped_samples || 0), limited = num(tel.limiter_peak_reduction_db);
  // DSD is made in the engine, which then tells its rate, or by a program behind it. The slower of the two sets the pace.
  const rt = Math.min(num(tel.dsp_realtime_factor) || 0, route && route.dsd_out_rate > 0 && !tel.dsd_rate ? num(route.dsd_speed) || 0 : Infinity);
  liveSetLevel('live-gain', gain === null ? none : liveFmtDb(gain, 1), { hint: [liveGainText(tel), liveLufsText(tel)].filter(Boolean).join('\n') });
  liveSetLevel('live-peak', peak === null ? none : `${peak.toFixed(1)}\u00a0dBFS`);
  liveSetLevel('live-rt', rt > 0 ? `${rt.toFixed(rt < 2 ? 2 : 1)}×` : none, { warn: rt > 0 && rt < 1.5, hint: tr('Processing speed') });
  // What is not always so.
  const notes = [liveGainBadges(tel)];
  if (clips > 0) notes.push(badge(tr('Clipped {count}', { count: clips }), 'warn', tr('Clipped samples')));
  if (limited >= 0.05) notes.push(badge(tr('Limited {level}', { level: liveFmtDb(-limited, 1) }), 'on', tr('Max. limiting')));
  if (num(pl.volume) !== null && pl.volume < 100) notes.push(badge(pl.volume < 0 ? tr('Muted') : tr('Volume {volume}', { volume: `${pl.volume}%` })));
  liveSetHtml('live-notes', notes.filter(Boolean).join(' '));
}

function liveUpdatePlayhead() {
  if (!LIVE_SNAPSHOT) return;
  const picked = livePickPlayer(LIVE_SNAPSHOT.players);
  const pl = picked.player;
  if (!pl) return;
  const dur = typeof pl.duration === 'number' && Number.isFinite(pl.duration) && pl.duration > 0 ? pl.duration : 0;
  let cur = typeof pl.time === 'number' && Number.isFinite(pl.time) ? pl.time : null;
  if (cur !== null && pl.mode === 'play' && LIVE_SNAPSHOT_AT > 0) {
    const dt = Math.max(0, (performance.now() - LIVE_SNAPSHOT_AT) / 1000);
    cur = dur > 0 ? Math.min(dur, cur + dt) : (cur + dt);
  }
  document.getElementById('live-playhead').hidden = cur === null || !['play', 'pause'].includes(pl.mode);
  if (cur !== null) liveSetText('live-time', (dur > 0 ? [cur, dur] : [cur]).map(liveFmtTime).join(' / '));
  const bar = document.getElementById('live-progress-fill');
  if (bar) bar.style.width = `${cur !== null && dur > 0 ? Math.max(0, Math.min(100, (cur / dur) * 100)).toFixed(1) : 0}%`;
}

function patchLiveDom(data) {
  if (!liveEnsureMount()) return;
  LIVE_SNAPSHOT = data;
  LIVE_SNAPSHOT_AT = typeof performance !== 'undefined' ? performance.now() : Date.now();

  const players = (data && Array.isArray(data.players)) ? data.players : [];
  const picked = livePickPlayer(players);
  const pl = picked.player;

  const tabsEl = document.getElementById('live-player-tabs');
  if (tabsEl) {
    const sig = players.map(p => `${p.id}:${p.name}:${p.mode}:${pl && p.id === pl.id ? 1 : 0}`).join('|');
    if (tabsEl.dataset.sig !== sig) {
      const focusKey = focusKeyWithin(tabsEl);
      tabsEl.dataset.sig = sig;
      tabsEl.innerHTML = players.map(p => {
        const act = pl && p.id === pl.id;
        const dotCls = p.mode === 'play' ? 'is-ok' : (p.mode === 'pause' ? 'is-paused' : '');
        return `<button type="button" class="live-ptab ${act ? 'active' : ''}" aria-pressed="${Boolean(act)}" data-action="live-select-player" data-mac="${esc(p.id)}"><span class="dot ${dotCls}" aria-hidden="true"></span><span>${esc(p.name)}</span></button>`;
      }).join('');
      restoreFocusWithin(tabsEl, focusKey);
    }
  }

  if (!pl && data && data.partial && !players.length) {
    liveClearUi(tr('Cannot connect to the music server; retrying'), '', true);
    return;
  }
  if (!pl) {
    if (picked.missingSelected) liveClearUi(tr('Selected player is not online'), LIVE_SELECTED_MAC || (params.get('mac') || '').trim().toLowerCase());
    else liveClearUi(tr('No players online'));
    return;
  }

  const route = pl.route || null;
  const tel = pl.fresh ? (pl.telemetry || null) : null;
  const isPlaying = pl.mode === 'play';
  const isPaused = pl.mode === 'pause';

  const active = isPlaying || isPaused;
  const track = pl.track || {};
  // MP3 files, radio and streams go to the player without the pipeline.
  const unprocessed = active && pl.freshness_reason === 'no_live_route';

  // Playing is the usual state, which the dot and the progress show.
  if (!pl.connected) liveSetState(tr('Offline'));
  else if (pl.mode === 'unknown') liveSetState(tr('Live output unavailable'));
  else if (!active) liveSetState(tr('Idle'));
  else if (unprocessed) liveSetState(tr('Unprocessed'), '', tr('This track does not pass through the DSP, so no preset applies to it'));
  else if (pl.freshness_reason === 'switching') liveSetState(tr('Switching…'));
  else if (isPaused) liveSetState(tr('Paused'));
  else liveSetState(route && route.native_passthrough ? tr('Bit-perfect') : '', 'ok');

  const title = active ? track.title || '—' : '', sub = active ? [track.artist, track.album].filter(Boolean).join(' · ') : '';
  liveSetText('live-track-title', title, title);
  liveSetText('live-track-sub', sub, sub);
  liveSetCover(active ? pl : null);
  // What goes in and comes out, and by which preset. The hint has the rest.
  const ends = brief => (active ? [liveInputText(pl, brief), route ? liveOutputText(route, tel, brief) : ''].filter(Boolean) : []);
  const path = [ends(true).map(esc).join('<span class="arrow">→</span>')].filter(Boolean).map(text => `<span>${text}</span>`);
  if (active && !unprocessed && pl.preset_name) path.push(`<span class="live-preset">${esc(pl.preset_name)}${syncBadge(syncLeader(pl, players))}</span>`);
  liveSetHtml('live-path', path.join(''), [ends(false).join(' → '), tel && active ? liveProcessingText(route, tel) : ''].filter(Boolean).join('\n'));
  LIVE_PRESET = active && !unprocessed ? pl.preset_id || '' : '';
  markPlayingPreset();
  const rate = route ? route.dec_rate || (route.native_passthrough ? route.out_rate : 0) : 0;
  if (!active || rate > 768000) liveSetSource(null); // DSD that is passed on as it is has no chart
  else if (rate > 0) {
    const mode = /^dsd_plus_v2_dsd-(30|50)k_/.exec(route.decode_method || '');
    // The sync master runs the DSP. As in DsdFormat.pm, muting leaves its loudness compensation unchanged.
    const mac = route.shared_from || pl.id;
    const volume = players.find(p => p.id === mac)?.volume;
    liveSetSource({ preset: route.preset_id, mac, player: pl.id, track: track.id, rate,
      volume: Number.isFinite(volume) ? Math.min(100, Math.abs(volume)) : null,
      passband: mode ? Number(mode[1]) * 1000 : null, peqSkipped: tel?.peq_bands === 0,
      notStereo: track.channels > 0 && track.channels !== 2, allChannels: route.surround === 'discrete' });
  } else if (PLAYING_SOURCE && (PLAYING_SOURCE.player !== pl.id || PLAYING_SOURCE.track !== track.id ||
             unprocessed || (route && route.preset_id !== PLAYING_SOURCE.preset))) {
    liveSetSource(null);
  }
  // A dash stands for a figure of the engine that is still to come, so that nothing moves when it does. Without the engine, only the volume can be told.
  const processed = active && !unprocessed && (!route || ['hyper', 'starting'].includes(route.kind));
  const levels = processed || (active && typeof pl.volume === 'number' && pl.volume < 100);
  document.getElementById('live-levels').hidden = !levels;
  if (levels) livePatchLevels(pl, tel || {}, route, processed ? '—' : '');

  liveUpdatePlayhead();
}

async function pollLiveOnce() {
  if (typeof fetch !== 'function' || document.hidden) return;
  if (LIVE_ABORT) {
    LIVE_ABORT._superseded = true;
    try { LIVE_ABORT.abort(); } catch (_) {}
  }
  const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
  if (ctrl) {
    ctrl._superseded = false;
    ctrl._timedOut = false;
  }
  LIVE_ABORT = ctrl;
  const seq = ++LIVE_REQ_SEQ;
  const selectedAtReq = LIVE_SELECTED_MAC;
  const timer = ctrl ? setTimeout(() => {
    ctrl._timedOut = true;
    try { ctrl.abort(); } catch (_) {}
  }, 2500) : null;
  try {
    const r = await fetch(API('api/live'), { cache: 'no-store', signal: ctrl ? ctrl.signal : undefined });
    if (seq !== LIVE_REQ_SEQ || (ctrl && ctrl.signal.aborted)) return;
    if (!r.ok) {
      LIVE_SNAPSHOT = null;
      liveClearUi(tr('Live output unavailable (HTTP {status})', { status: r.status }), '', true);
      return;
    }
    const data = await r.json();
    if (seq !== LIVE_REQ_SEQ || (ctrl && ctrl.signal.aborted) || selectedAtReq !== LIVE_SELECTED_MAC) return;
    patchLiveDom(data);
    followPlayers(data);
    followSettings(data);
  } catch (_) {
    if (ctrl && ctrl._superseded) return;
    if (seq !== LIVE_REQ_SEQ) return;
    LIVE_SNAPSHOT = null;
    liveClearUi((ctrl && ctrl._timedOut) ? tr('Live output request timed out') : tr('Live output unavailable'), '', true);
  } finally {
    if (timer) clearTimeout(timer);
    if (LIVE_ABORT === ctrl) LIVE_ABORT = null;
  }
}

function selectLivePlayer(mac) {
  LIVE_SELECTED_MAC = (mac || '').trim().toLowerCase();
  if (LIVE_SNAPSHOT) patchLiveDom(LIVE_SNAPSHOT);
  else liveClearUi(tr('Switching…'));
  pollLiveOnce();
}

function startLiveMonitor() {
  if (!liveEnsureMount()) return;
  pollLiveOnce();
  if (!LIVE_POLL_TIMER) {
    LIVE_POLL_TIMER = setInterval(() => {
      if (!document.hidden) pollLiveOnce();
    }, 3000);
  }
  if (!LIVE_TICK_TIMER) {
    LIVE_TICK_TIMER = setInterval(() => {
      if (!document.hidden) liveUpdatePlayhead();
    }, 1000);
  }
}

document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    if (LIVE_ABORT) {
      LIVE_ABORT._superseded = true;
      try { LIVE_ABORT.abort(); } catch (_) {}
      LIVE_ABORT = null;
    }
  } else {
    pollLiveOnce();
  }
});
