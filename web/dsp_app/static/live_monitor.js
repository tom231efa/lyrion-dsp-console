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
  if (r >= 22000000) return 'DSD512';
  if (r >= 11000000) return 'DSD256';
  if (r >= 5000000) return 'DSD128';
  if (r >= 2000000) return 'DSD64';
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
  const row = (id, label) => `
    <div class="live-row" id="${id}-row"><dt>${label}</dt><dd class="num" id="${id}">—</dd></div>`;
  const metric = (id, label) => `
    <div class="metric"><dt>${label}</dt><dd class="num" id="${id}">—</dd></div>`;
  mount.innerHTML = `
    <section class="side-section live-panel" id="live-panel">
      <div class="section-head">
        <h2 class="section-title">${tr('Live output')}</h2>
        <span class="badge" id="live-state">${tr('Idle')}</span>
        <span class="section-note num" id="live-vol">${tr('Volume {volume}', { volume: '—' })}</span>
      </div>
      <div class="live-player-tabs" id="live-player-tabs"></div>
      <div class="live-track-title" id="live-track-title">${tr('No track playing')}</div>
      <div class="live-track-sub" id="live-track-sub"></div>
      <div class="live-playhead">
        <div class="live-progress"><div class="live-progress-fill" id="live-progress-fill" style="width:0%"></div></div>
        <div class="live-time num" id="live-time">—:— / —:—</div>
      </div>
      <dl class="live-rows">
        ${row('live-preset', tr('Preset'))}
        ${row('live-in-spec', tr('Input'))}
        ${row('live-out-spec', tr('Output'))}
        ${row('live-fx-spec', tr('Processing'))}
        ${row('live-gain-spec', tr('Gain'))}
        ${row('live-loud-spec', tr('Loudness'))}
      </dl>
      <dl class="metrics metrics-live">
        ${metric('live-gain', tr('Total gain'))}
        ${metric('live-peak', tr('Peak'))}
        ${metric('live-clips', tr('Clipped samples'))}
        ${metric('live-limiter', tr('Max. limiting'))}
        ${metric('live-first', tr('First output'))}
        ${metric('live-rt', tr('Processing speed'))}
      </dl>
    </section>
  `;
  return mount;
}

function liveSetText(id, val) {
  const el = document.getElementById(id);
  if (el && el.textContent !== val) el.textContent = val;
}

/* A detail row disappears when it has nothing to say. */
function liveSetRow(id, val, badges = '') {
  const el = document.getElementById(id), html = [esc(val), badges].filter(Boolean).join(' ');
  if (el && el.dataset.shown !== html) {
    el.dataset.shown = html;
    el.innerHTML = html;
  }
  const row = document.getElementById(`${id}-row`);
  if (row) row.classList.toggle('hidden', !html);
}

function liveSetMetric(id, val, warn = false) {
  liveSetText(id, val);
  const el = document.getElementById(id);
  if (el) el.classList.toggle('is-warn', warn);
}

function liveSetState(text, kind = '', full = '') {
  setBadge(document.getElementById('live-state'), text, kind, full);
}

function liveClearMetrics() {
  for (const id of ['live-gain', 'live-peak', 'live-clips', 'live-limiter', 'live-first', 'live-rt']) {
    liveSetMetric(id, '—');
  }
}

/* Dot on the preset the monitored player is running, which is not always the one being edited. */
function markPlayingPreset() {
  document.querySelectorAll('#preset-bar .preset-row').forEach(row => {
    const on = Boolean(LIVE_PRESET) && LIVE_PRESET === row.dataset.id;
    row.classList.toggle('is-live', on);
    if (on) row.title = tr('Now playing');
    else row.removeAttribute('title');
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

function liveClearUi(pillText, titleText, subText = '', kind = '') {
  if (!liveEnsureMount()) return;
  liveSetState(pillText, kind);
  liveSetText('live-vol', tr('Volume {volume}', { volume: '—' }));
  liveSetText('live-track-title', titleText);
  liveSetText('live-track-sub', subText);
  liveSetRow('live-preset', '');
  liveSetRow('live-in-spec', '—');
  liveSetRow('live-out-spec', '—');
  liveSetRow('live-fx-spec', '');
  liveSetRow('live-gain-spec', '');
  liveSetRow('live-loud-spec', '');
  LIVE_PRESET = '';
  liveSetSource(null);
  markPlayingPreset();
  liveClearMetrics();
  liveSetText('live-time', '—:— / —:—');
  const bar = document.getElementById('live-progress-fill');
  if (bar) bar.style.width = '0%';
}

function liveInputText(pl, active) {
  const track = pl.track || {};
  if (!active || !(track.samplerate > 0 || track.type)) return '—';
  const parts = [];
  const isDsd = track.type === 'dsf' || track.type === 'dff';
  if (track.type) parts.push(liveFmtType(track.type));
  if (track.samplerate > 0) parts.push(liveFmtRate(track.samplerate));
  if (isDsd) parts.push('1-bit');
  else if (track.samplesize > 0) parts.push(`${track.samplesize}-bit`);
  if (track.channels > 0) parts.push(`${track.channels}ch`);
  return parts.join(' · ');
}

const LIVE_SHAPERS = { ns192: tr('11th-order noise shaper'), ns768: tr('15th-order noise shaper'), tpdf: tr('Standard dither') };

/* No bogus 24-bit on MP3 or PCM DSD64 on DSF slice. */
function liveOutputText(route, tel) {
  if (route.native_passthrough) {
    return [route.format && liveFmtType(route.format), liveFmtRate(route.out_rate), tr('Bit-perfect')].filter(Boolean).join(' · ');
  }
  if (route.dsd_out_rate > 0) {
    const isRealPcmMid = route.out_rate > 0 && route.out_rate < 2000000 && route.out_rate !== route.dsd_out_rate;
    const modPart = (route.kind !== 'slice_dsf' && route.dsd_modulator) ? ` · ${String(route.dsd_modulator).toUpperCase()}` : '';
    const output = `${liveFmtRate(route.dsd_out_rate)} ${route.kind === 'slice_dsf' ? tr('DSF slice passthrough') : 'DSF'}${modPart}`;
    return isRealPcmMid ? tr('{output} (PCM {rate})', { output, rate: liveFmtRate(route.out_rate) }) : output;
  }
  if (route.out_rate > 0) {
    const fmtLow = String(route.format || 'flc').toLowerCase();
    const parts = [liveFmtType(fmtLow), liveFmtRate(route.out_rate)];
    if (fmtLow !== 'mp3' && Number(route.out_bits) > 0) parts.push(`${route.out_bits}-bit`);
    if (fmtLow !== 'mp3' && LIVE_SHAPERS[tel?.shaper]) parts.push(LIVE_SHAPERS[tel.shaper]);
    return parts.join(' · ');
  }
  return tr('Awaiting output confirmation…');
}

/* All that is done to the sound in the order in which it is applied, each with the engine's switch and what that says when
   it is off. Those without one are named by the pipeline in `unreported_effects`. */
const LIVE_FX = [
  ['declip_restore'], ['dsd_plus'], ['external'], ['deemphasis'], ['linkwitz_transform', 'linkwitz_active', false],
  ['rme_loudness', 'rme_loudness_active', false], ['peq', 'peq_bands', 0], ['room_fir', 'room_conv_active', false], ['quartet_eq'],
  ['field', 'field_active', false], ['r2r_dac', 'r2r_active', false], ['filter', 'actual_taps', 1],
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
  filter: tel => (tel.r2r_active ? '' : filterLabel(tel.window, tel.requested_taps)),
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
  const on = ([id, key, off]) => (id === 'declip_restore' ? Boolean(route?.declip_active) : key ? (tel[key] ?? off) !== off : more.includes(id));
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
  if (tel.loudness_cache === 'miss') badges.push(tel.loudness_miss_reason === 'declip_unmeasured' ? badge(tr('Unmeasured after repair')) : badge(tr('Not cached'), '', tr('The loudness of this track has not been measured')));
  else if (tel.loudness_cache === 'unavailable') badges.push(badge(tr('Invalid measurement'), 'warn'));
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

function livePatchMetrics(tel, route) {
  const num = v => (typeof v === 'number' && Number.isFinite(v) ? v : null);
  const peak = num(tel.peak_dbfs);
  const clips = Number(tel.clipped_samples || 0);
  const first = num(tel.first_output_ms);
  const limited = num(tel.limiter_peak_reduction_db);
  /* DSD output is paced by the modulator after the engine, which this figure cannot see. */
  const rt = route && route.dsd_out_rate > 0 ? 0 : (num(tel.dsp_realtime_factor) || 0);
  liveSetMetric('live-gain', liveFmtDb(liveTotalGain(tel), 1));
  liveSetMetric('live-peak', peak !== null ? `${peak.toFixed(1)}\u00a0dBFS` : '—');
  liveSetMetric('live-clips', String(clips), clips > 0);
  liveSetMetric('live-limiter', limited === null ? '—' : (limited < 0.05 ? tr('None') : liveFmtDb(-limited, 1)));
  liveSetMetric('live-first', first > 0 ? `${Math.round(first)} ms` : '—');
  liveSetMetric('live-rt', rt > 0 ? `${rt.toFixed(rt < 2 ? 2 : 1)}×` : '—', rt > 0 && rt < 1.5);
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
  liveSetText('live-time', cur !== null ? `${liveFmtTime(cur)} / ${dur > 0 ? liveFmtTime(dur) : '—:—'}` : '—:— / —:—');
  const bar = document.getElementById('live-progress-fill');
  if (bar) {
    const pct = (cur !== null && dur > 0) ? Math.max(0, Math.min(100, (cur / dur) * 100)) : 0;
    bar.style.width = `${pct.toFixed(1)}%`;
  }
}

function patchLiveDom(data) {
  if (!liveEnsureMount()) return;
  LIVE_SNAPSHOT = data;
  LIVE_SNAPSHOT_AT = typeof performance !== 'undefined' ? performance.now() : Date.now();

  if (data && data.scanner && typeof patchLufsStatusDom === 'function') {
    LUFS_STATUS_CACHE = { ...(LUFS_STATUS_CACHE || {}), ...data.scanner, active: isScanning(data.scanner) };
    patchLufsStatusDom(LUFS_STATUS_CACHE);
    // How many tracks are measured now. A short scan can begin and end between two answers.
    if (!LUFS_STATUS_CACHE.active && data.scanner.updated_at !== LUFS_COUNTED && Date.now() - LUFS_ASKED > 30000) fetchLufsStatus();
  }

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
        return `<button type="button" class="live-ptab ${act ? 'active' : ''}" aria-pressed="${Boolean(act)}" data-action="live-select-player" data-mac="${esc(p.id)}"><span class="dot ${dotCls}" aria-hidden="true"></span>${esc(p.name)}</button>`;
      }).join('');
      restoreFocusWithin(tabsEl, focusKey);
    }
  }

  if (!pl && data && data.partial && !players.length) {
    liveClearUi(tr('Disconnected'), tr('Cannot connect to the music server; retrying'), '', 'warn');
    return;
  }
  if (!pl) {
    liveClearUi(
      picked.missingSelected ? tr('Not online') : tr('No players'),
      picked.missingSelected ? tr('Selected player is not online') : tr('No players online'),
      picked.missingSelected ? (LIVE_SELECTED_MAC || (params.get('mac') || '').trim().toLowerCase()) : ''
    );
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

  if (!pl.connected) liveSetState(tr('Offline'));
  else if (!active) liveSetState(tr('Idle'));
  else if (unprocessed) liveSetState(tr('Unprocessed'), '', tr('This track does not pass through the DSP, so no preset applies to it.'));
  else if (pl.freshness_reason === 'switching') liveSetState(tr('Switching…'));
  else if (isPaused) liveSetState(tr('Paused'));
  else liveSetState(route && route.native_passthrough ? tr('Bit-perfect') : tel ? tr('Live DSP') : tr('Playing'), 'ok');

  liveSetText('live-vol', tr('Volume {volume}', { volume: (typeof pl.volume === 'number' && Number.isFinite(pl.volume)) ? `${pl.volume}%` : '—' }));

  liveSetText('live-track-title', active && track.title ? track.title
    : (pl.connected ? tr('{player} is idle', { player: pl.name }) : tr('{player} is offline', { player: pl.name })));
  liveSetText('live-track-sub', active ? [track.artist, track.album].filter(Boolean).join(' · ') : '');

  liveSetRow('live-preset', unprocessed ? '' : pl.preset_name || '', syncBadge(syncLeader(pl, players)));
  liveSetRow('live-in-spec', liveInputText(pl, active));
  const idleOut = !active && pl.effective_max_rate ? tr('Max. {rate}', { rate: liveFmtRate(pl.effective_max_rate) }) : '—';
  liveSetRow('live-out-spec', route && active ? liveOutputText(route, tel) : idleOut);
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
      passband: mode ? Number(mode[1]) * 1000 : null, peqSkipped: tel?.peq_bands === 0 });
  } else if (PLAYING_SOURCE && (PLAYING_SOURCE.player !== pl.id || PLAYING_SOURCE.track !== track.id ||
             unprocessed || (route && route.preset_id !== PLAYING_SOURCE.preset))) {
    liveSetSource(null);
  }
  if (tel) {
    liveSetRow('live-fx-spec', liveProcessingText(route, tel));
    liveSetRow('live-gain-spec', liveGainText(tel), liveGainBadges(tel));
    liveSetRow('live-loud-spec', liveLufsText(tel));
    livePatchMetrics(tel, route);
  } else {
    liveSetRow('live-fx-spec', '');
    liveSetRow('live-gain-spec', '');
    liveSetRow('live-loud-spec', '');
    liveClearMetrics();
  }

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
      liveClearUi(tr('Connection error'), tr('Live output unavailable (HTTP {status})', { status: r.status }), '', 'warn');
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
    liveClearUi(tr('Unavailable'), (ctrl && ctrl._timedOut) ? tr('Live output request timed out') : tr('Live output unavailable'), '', 'warn');
  } finally {
    if (timer) clearTimeout(timer);
    if (LIVE_ABORT === ctrl) LIVE_ABORT = null;
  }
}

function selectLivePlayer(mac) {
  LIVE_SELECTED_MAC = (mac || '').trim().toLowerCase();
  if (LIVE_SNAPSHOT) patchLiveDom(LIVE_SNAPSHOT);
  else liveClearUi(tr('Switching…'), tr('Loading selected player status…'));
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
