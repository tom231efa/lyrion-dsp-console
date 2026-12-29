/* Room response in the panel's chart: the engine averages the power over a sixth of an octave once per room, mix and ambience are applied here. */

const BRIR_PREVIEW_CACHE = new Map();
let BRIR_PREVIEW_ABORT = null;
let BRIR_PREVIEW_PENDING_KEY = '';
let BRIR_PREVIEW_WANTED_KEY = '';
let BRIR_WAV_REV = 0;

function invalidateBrirPreviewCache(wavName = '') {
  BRIR_WAV_REV += 1;
  if (wavName) {
    for (const k of Array.from(BRIR_PREVIEW_CACHE.keys())) {
      if (k.includes(`|${wavName}|`)) BRIR_PREVIEW_CACHE.delete(k);
    }
  } else {
    BRIR_PREVIEW_CACHE.clear();
  }
  BRIR_PREVIEW_PENDING_KEY = '';
  if (BRIR_PREVIEW_ABORT) {
    try { BRIR_PREVIEW_ABORT.abort(); } catch (_) {}
    BRIR_PREVIEW_ABORT = null;
  }
}

function brirPreviewKey(st, rate) {
  const room = st?.room || 'reference_room';
  const wav = room === 'custom' ? (st?.wav_file || '') : '';
  const ang = room === 'custom' ? 30 : Math.round(Number(st?.angle_deg ?? 30) * 100) / 100;
  const rev = room === 'custom' ? BRIR_WAV_REV : 0;
  const head = room === 'custom' ? '' : (st?.head || 'ku100');
  return `${room}|${wav}|${head}|${ang}|${rate}|${rev}`;
}

/* One at a time: the engine finishes a request even when nobody waits for it any more. */
async function requestBrirPreview(st, rate) {
  if (typeof fetch !== 'function' || !st || !st.enabled) return;
  const room = st.room || 'reference_room';
  const wav = room === 'custom' ? (st.wav_file || '') : '';
  if (room === 'custom' && !wav) return;
  const ang = room === 'custom' ? 30 : Math.round(Number(st.angle_deg ?? 30) * 100) / 100;
  const key = brirPreviewKey(st, rate);
  BRIR_PREVIEW_WANTED_KEY = key;
  if (BRIR_PREVIEW_CACHE.has(key) || BRIR_PREVIEW_PENDING_KEY) return;

  const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
  BRIR_PREVIEW_ABORT = ctrl;
  BRIR_PREVIEW_PENDING_KEY = key;
  const startRev = BRIR_WAV_REV;
  try {
    const r = await fetch(API('api/brir/preview'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ room, head: st.head || 'ku100', wav_file: wav, angle_deg: ang, rate }),
      signal: ctrl ? ctrl.signal : undefined,
    });
    if (!r.ok) return;
    const j = await r.json();
    if (ctrl && ctrl.signal.aborted) return;
    if (room === 'custom' && BRIR_WAV_REV !== startRev) return;
    if (j && j.ok && j.preview && Array.isArray(j.preview.hz)) {
      BRIR_PREVIEW_CACHE.set(key, j.preview);
      if (BRIR_PREVIEW_CACHE.size > 24) {
        const firstKey = BRIR_PREVIEW_CACHE.keys().next().value;
        BRIR_PREVIEW_CACHE.delete(firstKey);
      }
    }
  } catch (_) {
  } finally {
    if (BRIR_PREVIEW_PENDING_KEY === key) BRIR_PREVIEW_PENDING_KEY = '';
    if (BRIR_PREVIEW_ABORT === ctrl) BRIR_PREVIEW_ABORT = null;
    // Drawing asks for what is wanted by now. After a failure nothing is asked for twice.
    if (BRIR_PREVIEW_CACHE.has(key) || BRIR_PREVIEW_WANTED_KEY !== key) renderCurveSvg();
  }
}

function roomAtRate(st, rate) {
  return rate >= 44100 && (st?.room !== 'custom' || [44100, 48000, 88200, 96000, 176400, 192000, 352800, 384000, 705600, 768000].includes(rate));
}

function brirPrepareCurve(st, rate) {
  if (!st || !st.enabled || Number(st.mix ?? 1) <= 0 || !roomAtRate(st, rate)) {
    return { fn: () => 0, meta: null };
  }
  let data = BRIR_PREVIEW_CACHE.get(brirPreviewKey(st, rate));
  if (!data) {
    requestBrirPreview(st, rate);
    // Until it arrives the same room at another rate will do: they are within 0.1 dB of each other up to 20 kHz.
    // Failing that, the room as it was drawn last, from another angle or with another head.
    const [exact, rev] = brirPreviewKey(st, '*').split('*');
    const room = exact.split('|', 2).join('|') + '|';
    const seen = start => [...BRIR_PREVIEW_CACHE].findLast(([key]) => key.startsWith(start) && key.endsWith(rev))?.[1];
    data = seen(exact) ?? seen(room);
    if (!data) return { fn: () => 0, meta: null };
  }

  const mix = Math.max(0, Math.min(1, Number(st.mix ?? 1)));
  const amb = Math.max(0, Math.min(1, Number(st.ambience ?? 1)));
  const [ed, edt, et] = data.energy || [1, 0, 0];
  const eWet = Math.max(1e-18, ed + 2 * amb * edt + amb * amb * et);
  const s = 1 / Math.sqrt(eWet);

  const freqs = data.hz || [];
  const wet = mix * s, dry = 1 - mix;
  const dbs = (data.power || []).map(([direct, cross, tail, directDry, tailDry]) => 10 * Math.log10(Math.max(1e-12,
    wet * wet * (direct + 2 * amb * cross + amb * amb * tail) + 2 * wet * dry * (directDry + amb * tailDry) + dry * dry)));

  const fn = (f) => {
    let lo = 0, hi = freqs.length - 1;
    if (hi < 0) return 0;
    if (f <= freqs[lo]) return dbs[lo];
    if (f >= freqs[hi]) return dbs[hi];
    while (lo + 1 < hi) {
      const mid = (lo + hi) >> 1;
      if (freqs[mid] <= f) lo = mid;
      else hi = mid;
    }
    const f0 = freqs[lo], f1 = freqs[hi];
    if (f1 <= f0) return dbs[lo];
    const t = Math.log(f / f0) / Math.log(f1 / f0);
    return dbs[lo] + t * (dbs[hi] - dbs[lo]);
  };

  return {
    fn,
    meta: { taps: data.taps, ic1khz: data.ic_1khz, channels: data.channels },
  };
}
