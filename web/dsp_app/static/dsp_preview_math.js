// The measured curve of Mojo 2, see mojo2_measured() in voicing.hpp. Cuts mirror boosts.
function mojo2MeasuredDb(f, g20, g125, g3k, g20k) {
  const bell = (f0, Q, g) => {
    const A = 10 ** (Math.abs(g) / 40), x = (f / f0) ** 2, y = (1 - x) ** 2;
    return Math.sign(g) * 10 * Math.log10((y + x * (A / Q) ** 2) / (y + x / (A * Q) ** 2));
  };
  const shelf = (x, low, high) => 10 * Math.log10((10 ** (Math.abs(low) / 10) + 10 ** (Math.abs(high) / 10) * x) / (1 + x));
  return bell(20.72, 0.62, g20) + Math.sign(g125) * shelf((f / 130.5) ** 4, g125, 0)
    + Math.sign(g3k) * shelf((f / (3139 * (1 + 0.0048 * Math.max(g3k, 0)))) ** 4, 0, g3k) + bell(21042, 0.6225, g20k);
}

function mojo2MagDb(f, a, b, c, d, F, fit = 2) {
  if (!(F >= 8000 && F <= 768000 && f >= 0 && f <= F / 2)) return 0;
  if (!(a || b || c || d)) return 0;
  if (fit === 2) return mojo2MeasuredDb(f, a, b, c, d);
  const first125 = fit === 1;
  const p = Math.PI / F;
  const u = x => Math.sin(p * x) ** 2;
  const h = x => (Math.sin(p * x) / (p * x)) ** 4;
  // Same three points below Nyquist as hf_correction() in voicing.hpp.
  const scale = Math.min(1, F / 44100);
  const lo = 6000 * scale, mid = 12000 * scale, hi = 19000 * scale;
  const x = u(lo), y = u(mid), z = u(hi);
  const m = (h(mid) - h(lo)) / (y - x);
  const l = (h(hi) - h(mid)) / (z - y);
  const C = (l - m) / (z - x);
  const B = m - C * (x + y);
  const A = h(lo) - x * (B + C * x);
  const t = u(f);
  const D = A + t * (B + C * t);
  const shelf = (L, H, g) => {
    const G = 10 ** (g / 20);
    return 10 * Math.log10((G * L + H) / (L / G + H));
  };
  const low = (fc, g, n) => g ? shelf(((1 - t) * Math.tan(p * fc) ** 2) ** n, t ** n, g) : 0;
  const high = (fc, g) => g ? shelf((t * t) / (p * fc) ** 4, D, g) : 0;
  return low(first125 ? 55 : 46, a, 2)
       + low(first125 ? 125 : 82, b, first125 ? 1 : 2)
       + high(3000, c)
       + high(8700, d);
}

// Same curves as in voicing.hpp: |1/H|^2 = 1 + a x + b x^2 + c x^3, x = (f / 20 kHz)^2.
const CHORD_ROLLOFF = {
  dave: [0.188626, 0.002472, 0.004227],
  white: [0, 0.013013, 0],
  orange: [0.006136, 0.013013, 0],
  hugo2: [0.210376, 0.005856, 0],
};
const CHORD_VOICING_PARTS = {
  'wta-hf': ['dave'],
  'wta-warm-hf': ['dave'],
  'hugo2-hf': ['white', 'hugo2'],
  'hugo2-warm-hf': ['orange', 'hugo2'],
  'wta-warm-iir': ['orange'],
  'lab-orange': ['orange'],
  'hugo2-warm-iir': ['orange', 'hugo2'],
  'lab-red': ['orange', 'hugo2'],
};
function voicingDb(f, mode, F = 192000) {
  if (f > F / 2) return 0;
  const x = (f / 20000) ** 2;
  if (mode === 'mojo1-classic') return 10 * Math.log10((1 + 0.0605 * x) / (1 + 0.022 * x + 0.0646 * x * x));
  const parts = (CHORD_VOICING_PARTS[mode] || []).map(k => CHORD_ROLLOFF[k]);
  return (mode === 'wta-warm' || mode === 'wta-warm-hf' ? -0.6 * x : 0)
    - parts.reduce((db, [a, b, c]) => db + 10 * Math.log10(1 + x * (a + x * (b + x * c))), 0);
}

// Matches load_peq_file() in peq_convolver.hpp (REW + Equalizer APO + shorthand). `channels`: 1 = left, 2 = right.
function parsePeqSpecs(txt, fs = 44100) {
  const specs = [];
  let channels = 3;
  // Only what the engine takes for a space.
  const ascii = (r) => new RegExp(r.source.replaceAll('\\s', '[ \\t\\r\\v\\f]'), r.flags);
  const re = ascii(/(?:Filter\s+\d+:\s+|^Filter\s*:\s*)(ON|OFF)\s+(PK|PEQ|LS|HS|LSC|HSC|LP|HP|NOTCH)\s+Fc\s+([0-9.]+)\s*Hz\s*(?:Gain\s+([-+0-9.]+)\s*dB)?\s*(?:(Q|BW\s+Oct)\s+([0-9.]+))?/i);
  const shortRe = ascii(/^\s*(PK|PEQ|LS|HS|LSC|HSC|LP|HP|NOTCH)(?=\s)/i);
  // Three of these follow, and then anything. An exponent without digits makes it no number at all.
  const number = ascii(/\s*[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d*)?/iy);
  let first = true;
  for (const raw of (txt || '').split('\n')) {
    // Keep the original treatment of a BOM for comments, numbered rules and shorthand.
    const original = raw.replace(/^[ \t\r]+/, '');
    const line = first ? original.replace(/^\uFEFF[ \t\r]*/, '') : original;
    first = false;
    if (!line || original.startsWith('#')) continue;
    const names = line.match(ascii(/^Channel\s*:([^#\r]*)/i));
    if (names) {
      const bits = { ALL: 3, L: 1, 1: 1, R: 2, 2: 2 };
      channels = names[1].toUpperCase().split(ascii(/\s+/)).reduce((sum, name) => sum | (bits[name] || 0), 0);
      continue;
    }
    const m = line.match(re);
    if (m) {
      if (m[1].toUpperCase() === 'ON' && channels) {
        const type = m[2].toUpperCase(), freq = parseFloat(m[3]), gain = m[4] ? parseFloat(m[4]) : 0;
        const width = parseFloat(m[6]);
        let q = 0.7071;
        if (m[6] && m[5].toUpperCase() === 'Q') q = width;
        else if (Number.isFinite(width) && width > 0 && (type === 'PK' || type === 'PEQ') && freq > 0 && freq < 0.5 * fs) {
          const w = 2 * Math.PI * freq / fs;
          q = 0.5 / Math.sinh(0.5 * Math.LN2 * width * w / Math.sin(w));
        }
        if ([freq, gain, q].every(Number.isFinite)) specs.push({ type, freq, gain, q, channels });
      }
      continue;
    }
    const sm = original.match(shortRe);
    if (sm && channels) {
      number.lastIndex = sm[0].length;
      const [freq, gain, q] = [0, 0, 0].map(() => Number(number.exec(original)?.[0] ?? NaN));
      if ([freq, gain, q].every(Number.isFinite)) specs.push({ type: sm[1].toUpperCase(), freq, gain, q, channels });
    }
  }
  return specs;
}

// Matches hyper_sinc.cpp BiquadFilter::configure() at the decoded input sample rate
function peqMagDb(f, specs, fs = 44100) {
  if (!specs.length || f >= 0.5 * fs) return 0;
  let totalDb = 0;
  const w = 2 * Math.PI * f / fs;
  const cw = Math.cos(w), sw = Math.sin(w), c2w = Math.cos(2 * w), s2w = Math.sin(2 * w);
  for (const s of specs) {
    if (s.freq <= 0 || s.freq >= 0.499 * fs) continue;
    const A = 10 ** (s.gain / 40);
    const w0 = 2 * Math.PI * s.freq / fs;
    const c0 = Math.cos(w0), s0 = Math.sin(w0);
    const q = Math.max(0.05, s.q);
    const alpha = s0 / (2 * q);
    let b0=1, b1=0, b2=0, a0=1, a1=0, a2=0;
    if (s.type === 'PK' || s.type === 'PEQ') {
      b0 = 1 + alpha * A; b1 = -2 * c0; b2 = 1 - alpha * A;
      a0 = 1 + alpha / A; a1 = -2 * c0; a2 = 1 - alpha / A;
    } else if (s.type === 'LS' || s.type === 'LSC') {
      const beta = Math.sqrt(A) / q;
      b0 = A * ((A+1) - (A-1)*c0 + beta*s0); b1 = 2*A*((A-1) - (A+1)*c0); b2 = A*((A+1) - (A-1)*c0 - beta*s0);
      a0 = (A+1) + (A-1)*c0 + beta*s0;       a1 = -2*((A-1) + (A+1)*c0);  a2 = (A+1) + (A-1)*c0 - beta*s0;
    } else if (s.type === 'HS' || s.type === 'HSC') {
      const beta = Math.sqrt(A) / q;
      b0 = A * ((A+1) + (A-1)*c0 + beta*s0); b1 = -2*A*((A-1) + (A+1)*c0); b2 = A*((A+1) + (A-1)*c0 - beta*s0);
      a0 = (A+1) - (A-1)*c0 + beta*s0;       a1 = 2*((A-1) - (A+1)*c0);    a2 = (A+1) - (A-1)*c0 - beta*s0;
    } else if (s.type === 'LP') {
      b0 = (1 - c0) * 0.5; b1 = 1 - c0; b2 = (1 - c0) * 0.5;
      a0 = 1 + alpha; a1 = -2 * c0; a2 = 1 - alpha;
    } else if (s.type === 'HP') {
      b0 = (1 + c0) * 0.5; b1 = -(1 + c0); b2 = (1 + c0) * 0.5;
      a0 = 1 + alpha; a1 = -2 * c0; a2 = 1 - alpha;
    } else if (s.type === 'NOTCH') {
      b0 = 1; b1 = -2 * c0; b2 = 1;
      a0 = 1 + alpha; a1 = -2 * c0; a2 = 1 - alpha;
    } else continue;
    b0/=a0; b1/=a0; b2/=a0; a1/=a0; a2/=a0;
    const nr = b0 + b1*cw + b2*c2w, ni = -b1*sw - b2*s2w;
    const dr = 1 + a1*cw + a2*c2w,  di = -a1*sw - a2*s2w;
    totalDb += 10 * Math.log10((nr*nr + ni*ni) / Math.max(dr*dr + di*di, 1e-30));
  }
  return totalDb;
}

function quartetEqMagDb(f, gains10) {
  if (!gains10 || gains10.length !== 10) return 0;
  const g = gains10.map(v => typeof quantizeQuartetGain === 'function' ? quantizeQuartetGain(v) : Number(v || 0));
  let db = g[9];
  for (let i = 0; i < 9; ++i) {
    const x = (f * f) / (QUARTET_CENTERS[i] * QUARTET_CENTERS[i + 1]);
    db += (g[i] - g[i + 1]) * (1 + (Math.E / 2 - 1) * x) * Math.exp(-x);
  }
  return db;
}
function quartetFilterMagDb(f, st, fs = 44100) {
  if (!st?.enabled || f <= 0) return 0;
  let db = 0;
  const hfFc = (st.hf === '18k' && 18000 < 0.5 * fs) ? 18000 : (st.hf === '40k' && fs > 80000 ? 40000 : 0);
  if (hfFc > 0) { const r = f / hfFc; db += r >= 4 ? -960 * Math.log10(r) : -10 * Math.log10(1 + r ** 96); }
  const lfFc = (st.lf === '15' || st.lf === '10' || st.lf === '3') ? Number(st.lf) : 0;
  if (lfFc > 0 && f < 0.5 * fs) { const u = Math.tan(Math.PI * f / fs) / Math.tan(Math.PI * lfFc / fs); db += 10 * Math.log10((u ** 4) / (1 + u ** 4)); }
  return db;
}

function deemphMagDb(f) {
  const x = 2 * Math.PI * f;
  return (10 / Math.LN10) * (Math.log1p((15e-6 * x) ** 2) - Math.log1p((50e-6 * x) ** 2));
}

function linkwitzMagDb(f, st, fs = 44100) {
  if (!st || !st.enabled || f < 0 || f >= 0.49 * fs) return 0;
  const f0 = Number(st.f0 || 80), q0 = Number(st.q0 || 0.707);
  const fp = Number(st.fp || 40), qp = Number(st.qp || 0.707);
  if (!(f0 >= 10 && f0 <= 500 && fp >= 10 && fp <= 500 && q0 >= 0.2 && qp >= 0.2)) return 0;
  if (Math.abs(f0 - fp) <= 1e-6 && Math.abs(q0 - qp) <= 1e-6) return 0;
  const t0 = Math.tan(Math.PI * f0 / fs), tp = Math.tan(Math.PI * fp / fs);
  const r = t0 / tp;
  if (f === 0) return 40 * Math.log10(Math.max(r, 1e-12));
  const x = (Math.tan(Math.PI * f / fs) / tp) ** 2;
  const t = r * r;
  const y = Math.sqrt(x);
  const num = Math.hypot(x - t, r * y / q0);
  const den = Math.hypot(x - 1, y / qp);
  return 20 * Math.log10(Math.max(num / Math.max(den, 1e-18), 1e-12));
}

// Where a Linkwitz transform boosts the most: a high target Q peaks above the lowest frequencies.
function linkwitzPeak(st) {
  // Compare with both endpoints, including the 0 dB high-frequency limit.
  let hz = 0, db = Math.max(0, linkwitzMagDb(0, st));
  for (let f = 0.5; f < 21609; f *= 1.02) {
    const at = linkwitzMagDb(f, st);
    if (at > db) [hz, db] = [f, at];
  }
  if (!hz) return { hz, db };
  let lo = hz / 1.02, hi = Math.min(21608, hz * 1.02);
  for (let i = 0; i < 24; ++i) {
    const a = (lo * 2 + hi) / 3, b = (lo + hi * 2) / 3;
    if (linkwitzMagDb(a, st) > linkwitzMagDb(b, st)) hi = b;
    else lo = a;
  }
  hz = (lo + hi) / 2;
  db = linkwitzMagDb(hz, st);
  return { hz: db >= 0.05 && db - linkwitzMagDb(0, st) >= 0.05 ? hz : 0, db };
}

function erfApprox(x) {
  const sgn = x < 0 ? -1 : 1;
  const ax = Math.abs(x);
  const t = 1 / (1 + 0.3275911 * ax);
  const y = 1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-ax * ax);
  return sgn * y;
}

function fluencyM3Js(u) {
  const x = Math.abs(u);
  if (x <= 0.5) return 1 - 1.75 * x * x;
  if (x <= 1.0) { const d = 1 - x; return d * (0.5 + 1.25 * d); }
  if (x <= 1.5) { const d = x - 1; return d * (0.75 * d - 0.5); }
  if (x < 2.0) { const d = 2 - x; return -0.25 * d * d; }
  return 0;
}

// The same zero-sum m=3 correction as fluency_tap, on a 1/16 input-frame grid.
const FLUENCY_CORRECTION = [
  54496332, 53820224, 51335294, 45659724, 34813392, 22721063, 16312105, 15003239,
  19257752, 22076986, 16695277, 4952119, -11616465, -27161147, -38383581, -45761004,
  -50561714, -53259052, -53938516, -53092478, -49719295, -45027006, -42302258, -40142367,
  -38138365, -33796620, -25127337, -13036899, 1376225, 15105277, 26526239, 34366078,
  38288548, 39514709, 39801666, 39906834, 39688113, 37957015, 34331742, 29256743,
  23217745, 16251491, 8828983, 615385, -8570290, -17096479, -24049358, -28587632,
  -29950000, -29327933, -28498846, -26992124, -24616921, -20670457, -14767127, -8451777,
  -2521433, 2946439, 7643723, 11963727, 16369186, 19818556, 21923190, 22763992,
  21993523, 20365484, 18501374, 15725606, 12062452, 7673464, 3055568, -715232,
  -3327406, -5078080, -6212856, -7087560, -8115934, -8620883, -8504404, -7996455,
  -7018523, -6012551, -4977528, -3670315, -2163645, -588038, 704554, 1416056,
  1511707, 1233122, 837626, 527187, 493182, 417429, 264470, 114140,
];

function fluencyTap(n, ratio) {
  return fluencyM3Js(n / ratio) + 1e-9 * FLUENCY_CORRECTION[16 * n / ratio];
}

function apodizingDb(f, fs, ratio) {
  const high = Math.max(0, Math.min(1, (fs - 48000) / (88200 - 48000)));
  const top = Math.max(0, Math.min(1, (fs - 88200) / (96000 - 88200)));
  const width = (1 - high) * (2050 / 44100) + (high - top) * (6100 / 88200) + top * (8470 / 96000);
  const shoulder = cycles => {
    const x = 1 + (cycles - 0.5) / width;
    if (x >= 1.5) return 0;
    const t = cycles * Math.min(fs, 96000) / 20000;
    const droop = 0.17 * t ** 2 + 0.0022 * t ** 8;
    const y = Math.log1p(Math.exp(16 * x)) / 16;
    const cd = 117 * y ** 10 + 7.66 * (1 - erfApprox((0.2268 - x) / 0.115));
    const hd = 136 * y ** 8 + 9.5 * (1 - erfApprox((0.31 - x) / 0.082));
    return Math.exp(-(droop + (1 - high) * cd + high * hd) / 8);
  };
  const z = (f / fs * 44100 - 24600) / 650;
  const base = (1 - high) * 106.2 + high * 110;
  let depth = base + (1 - high) * 3.2 * Math.exp(-0.5 * z * z);
  if (f > fs / 2) {
    const offset = (f / fs - Math.round(f / fs)) / 0.003;
    depth += 42 * Math.exp(-0.5 * offset * offset);
  }
  const level = shoulder(f / fs) + (ratio === 1 ? shoulder(1 - f / fs) : 0);
  return 8 * Math.log((level + Math.exp(-depth / 8)) / (1 + Math.exp(-base / 8)));
}

function resolvePreviewOutputSpec(p, fsIn = 44100, volInfo = null) {
  const up = p?.effects?.wta_upsampler;
  const is441 = (fsIn === 11025 || fsIn === 22050 || fsIn % 44100 === 0);
  if (!up || !up.enabled) {
    return { isDsdOut: false, dsdReachable: false, maxCap: 0, capRate: fsIn, reqDsdRate: 0 };
  }
  const isDsdOut = (up.mode === 'dsd256' || up.mode === 'dsd512');
  let maxCap = 0;
  if (volInfo?.maxRate > 0) {
    maxCap = volInfo.maxRate;
  } else if (volInfo?.mac) {
    const devRates = STATE?.config?.device_max_rates || {};
    if (devRates[volInfo.mac]) maxCap = Number(devRates[volInfo.mac]) || 0;
  }
  const reqDsdRate = !isDsdOut ? 0 : (
    up.mode === 'dsd512'
      ? (is441 ? 22579200 : 24576000)
      : (is441 ? 11289600 : 12288000)
  );
  const dsdReachable = isDsdOut && !(maxCap > 0 && reqDsdRate > maxCap * 32);
  let cap = is441
    ? ((up.mode === 'pcm768' || up.mode === 'dsd512') ? 705600
       : ((up.mode === 'pcm384' || up.mode === 'dsd256') ? 352800 : 176400))
    : ((up.mode === 'pcm768' || up.mode === 'dsd512') ? 768000
       : ((up.mode === 'pcm384' || up.mode === 'dsd256') ? 384000 : 192000));
  if (!isDsdOut) {
    if (maxCap > 0) cap = Math.min(cap, maxCap);
  } else if (!dsdReachable) {
    // Matches ConfigValidator.pm: unreachable DSD tier falls back to FLAC capped by device maxCap
    cap = Math.min(cap, is441 ? 352800 : 384000, maxCap);
  }
  if (!dsdReachable && (fsIn === 11025 || fsIn === 22050) && maxCap >= 48000) {
    cap = Math.min(cap, 48000 * 2 ** Math.min(4, Math.floor(Math.log2(maxCap / 48000))));  // as route_plan.py limits PCM
  }
  return { isDsdOut, dsdReachable, maxCap, capRate: cap, reqDsdRate };
}

function resolvePreviewRatio(p, fsIn = 44100, volInfo = null) {
  const up = p?.effects?.wta_upsampler;
  if (!up || !up.enabled) return 1;
  const spec = resolvePreviewOutputSpec(p, fsIn, volInfo);
  const cap = spec.capRate;
  let r = 1;
  while (r * 2 <= 16 && fsIn * r * 2 <= cap) r *= 2;
  return r;
}

/* Filter length the pipeline asks for (build_hyper_sinc_cmd): shorter for a high source rate or a small ratio. */
function pipelineTaps(taps, fsIn, ratio) {
  const bySource = fsIn >= 352800 ? 2097152 : fsIn >= 176400 ? 4194304 : fsIn >= 88200 ? 8388608 : Infinity;
  return Math.min(Number(taps || 4194304), bySource, ratio > 1 ? 1048576 * ratio : Infinity);
}

// Exact discrete-time magnitude response for NOS ZOH, Fluency M3, Apodizing, and Gaussian-Sinc
// Matches hyper_sinc.cpp: at R == 1 only Apodizing actively filters; NOS/Fluency/Gaussian bypass at 1x!
function interpMagDb(f, upSt, fsIn = 44100, ratio = 4) {
  if (!upSt || !upSt.enabled || f <= 0) return 0;
  const win = upSt.window || 'wta';
  const R = Math.max(1, ratio | 0);
  if (win === 'nos') {
    if (R <= 1) return 0;
    const x = Math.PI * f / fsIn;
    const s = Math.abs(Math.sin(x) / (R * Math.sin(x / R)));
    return 20 * Math.log10(Math.max(s, 1e-6));
  }
  if (win === 'fluency') {
    if (R <= 1) return 0;
    const wOut = 2 * Math.PI * f / (fsIn * R);
    let sum = fluencyTap(0, R);
    for (let n = 1; n < FLUENCY_CORRECTION.length * R / 16; ++n) sum += 2 * fluencyTap(n, R) * Math.cos(wOut * n);
    return 20 * Math.log10(Math.max(Math.abs(sum) / R, 1e-6));
  }
  if (win === 'apodizing') return apodizingDb(f, fsIn, R);
  if (win.startsWith('style:')) return styleMagDb(f, win, fsIn, R);
  if (win === 'gauss' || win === 'gauss150' || win === 'gauss180') {
    if (R <= 1) return 0;
    const fNorm = f / fsIn;
    const sigmaF = (win === 'gauss180') ? (8.8 / (2 * Math.PI * 256)) : 0.00625;
    const mag = 0.5 * (erfApprox((0.45875 - fNorm) / (Math.SQRT2 * sigmaF))
                     + erfApprox((0.45875 + fNorm) / (Math.SQRT2 * sigmaF)));
    return 20 * Math.log10(Math.max(mag, 1e-7));
  }
  return 0;
}

function rmeShelfDb(f, fc, gainDb, high, fs = 44100, Q = 0.7) {
  if (!gainDb || Math.abs(gainDb) < 1e-9 || f > 0.5 * fs) return 0;
  const A = 10 ** (gainDb / 40);
  const t = Math.tan(Math.PI * fc / fs);
  const s = high ? (1 / Math.sqrt(A)) : Math.sqrt(A);
  const z = t * s, p = t / s, mult = high ? (A * A) : 1;
  const d = 1 + p / Q + p * p;
  const b0 = mult * (1 + z / Q + z * z) / d, b1 = 2 * mult * (z * z - 1) / d, b2 = mult * (1 - z / Q + z * z) / d;
  const a1 = 2 * (p * p - 1) / d, a2 = (1 - p / Q + p * p) / d;
  const w = 2 * Math.PI * f / fs;
  const cw = Math.cos(w), sw = Math.sin(w), c2w = Math.cos(2 * w), s2w = Math.sin(2 * w);
  const nr = b0 + b1 * cw + b2 * c2w, ni = -b1 * sw - b2 * s2w;
  const dr = 1 + a1 * cw + a2 * c2w, di = -a1 * sw - a2 * s2w;
  return 10 * Math.log10((nr * nr + ni * ni) / Math.max(dr * dr + di * di, 1e-30));
}

// The low and the high shelf at full boost as [Hz, dB, Q], the same as in RmeLoudness::configure().
const loudnessShelves = (st, fs) => (st.style === 'iso226' ? [[130, 11.5, 0.35], [10000, fs > 20000 ? 4 : 0, 0.85]]
  : [[70, Number(st.bass_db ?? 7), 0.7], [3500, Number(st.treble_db ?? 7), 0.7]]);

function rmeLoudnessMagDb(f, st, fs = 44100, volInfo = null) {
  if (!st || !st.enabled) return 0;
  const [low, high] = loudnessShelves(st, fs);
  if (low[1] <= 1e-9 && high[1] <= 1e-9) return 0;
  const ref = Number(st.ref_db ?? -30);
  let vol = ref;
  if (st.source === 'manual') {
    vol = Number(st.manual_vol_db ?? -25);
  } else if (volInfo && volInfo.known) {
    vol = volInfo.db;
  }
  const w = Number.isFinite(vol) ? Math.max(0, Math.min(1, (ref + 20 - vol) / 20)) : (vol < 0 ? 1 : 0);
  if (w <= 1e-9) return 0;
  return rmeShelfDb(f, low[0], w * low[1], false, fs, low[2]) + rmeShelfDb(f, high[0], w * high[1], true, fs, high[2]);
}

// Shared ascending-power u-plane polynomial helpers (exact match to C++ hyper_sinc.cpp < 1e-8 dB)
function polyMulJs(a, b) {
  const out = new Array(a.length + b.length - 1).fill(0);
  for (let i = 0; i < a.length; ++i) {
    for (let j = 0; j < b.length; ++j) out[i + j] += a[i] * b[j];
  }
  return out;
}

function polyAddJs(a, b) {
  const n = Math.max(a.length, b.length);
  const out = new Array(n).fill(0);
  for (let i = 0; i < n; ++i) out[i] = (i < a.length ? a[i] : 0) + (i < b.length ? b[i] : 0);
  return out;
}

function polyMagUJs(p, t) {
  let re = 0, im = 0, tk = 1;
  for (let k = 0; k < p.length; ++k) {
    const v = p[k] * tk;
    switch (k & 3) {
      case 0: re += v; break;
      case 1: im += v; break;
      case 2: re -= v; break;
      case 3: im -= v; break;
    }
    tk *= t;
  }
  return Math.hypot(re, im);
}

function magDbU(f, F, N, D, gain = 1) {
  if (!Number.isFinite(f) || !(F > 0) || f < 0 || f > F / 2) return 0;
  const a = Math.PI * f / F;
  const s = f === 0 ? 0 : Math.sin(a);
  const c = f === F / 2 ? 0 : Math.cos(a);
  const n = Math.max(N.length, D.length) - 1;
  const mag = (p) => {
    let re = 0, im = 0;
    for (let k = 0; k < p.length; ++k) {
      const v = p[k] * (s ** k) * (c ** (n - k));
      switch (k & 3) {
        case 0: re += v; break;
        case 1: im += v; break;
        case 2: re -= v; break;
        case 3: im -= v; break;
      }
    }
    return Math.hypot(re, im);
  };
  const den = mag(D);
  if (!(den > 0)) return 0;
  return 20 * Math.log10(Math.max(1e-9, Math.abs(gain) * mag(N) / den));
}

function pultecPreviewParams(st, F) {
  if (!st || !st.enabled || !(F > 0)) return { enabled: false };
  const lfFreq = Number(st.lf_freq ?? 60);
  const rawLb = Number(st.lf_boost ?? 0);
  const rawLa = Number(st.lf_atten ?? 0);
  const hfFreq = Number(st.hf_freq ?? 10000);
  const rawHb = Number(st.hf_boost ?? 0);
  const w = Number(st.hf_bw ?? 5) / 10;
  const hfAttenFreq = Number(st.hf_atten_freq ?? 10000);
  const rawHa = Number(st.hf_atten ?? 0);
  const b = rawLb <= 5e-6 ? 0 : rawLb / 10;
  const a = rawLa <= 5e-6 ? 0 : rawLa / 10;
  const h = rawHb <= 5e-6 ? 0 : rawHb / 10;
  const c = rawHa <= 5e-6 ? 0 : rawHa / 10;
  if (b === 0 && a === 0 && h === 0 && c === 0) return { enabled: false };
  if (lfFreq >= 0.49 * F || (h > 0 && hfFreq >= 0.49 * F) || (c > 0 && hfAttenFreq >= 0.49 * F)) {
    return { enabled: false };
  }
  // The engine's network: values fitted to the measured unit, run at 352.8 kHz and up or at 2 or 4 times lower rates.
  F *= F < 88200 ? 4 : (F < 352800 ? 2 : 1);
  const pick = (steps, hz, values) => values[Math.max(0, steps.indexOf(hz))];
  const LF = [20, 30, 60, 100], HF = [3000, 4000, 5000, 8000, 10000, 12000, 16000], CUT = [5000, 10000, 20000];
  const CB = pick(LF, lfFreq, [2.0706e-6, 1.0262e-6, 522.93e-9, 307.01e-9]);
  const CA = pick(LF, lfFreq, [85.958e-9, 41.364e-9, 20.638e-9, 11.775e-9]);
  const LH = pick(HF, hfFreq, [158.48e-3, 90.065e-3, 107.24e-3, 56.241e-3, 36.866e-3, 37.465e-3, 59.804e-3]);
  const CH = pick(HF, hfFreq, [17.713e-9, 17.480e-9, 9.4956e-9, 7.0339e-9, 6.9642e-9, 4.7123e-9, 1.6419e-9]);
  const tankR = pick(HF, hfFreq, [130, 105.2, 119, 103.9, 91.3, 106.2, 195.7]) + 2615 * w;
  const cutC = pick(CUT, hfAttenFreq, [237.03e-9, 135.55e-9, 66.730e-9]);
  const warp = hz => 2 * Math.PI * hz / Math.tan(Math.PI * hz / F);
  const audio = x => (10.62 ** x - 1) / 9.62;
  const loadC = warp(10000) * 1.5682e-9;
  const kLow = warp(lfFreq), kCut = warp(pick(CUT, hfAttenFreq, [8000, 11500, 14500]));
  const angle = 0.5 / (F * Math.sqrt(LH * CH));
  const coil = 2 * F * LH * Math.cos(angle) ** 2;
  const tankC = 1 / (coil * Math.tan(angle) ** 2);

  // Impedances [numerator, denominator]: a resistor across or in series with another branch.
  const across = (r, [n, d]) => [polyMulJs([r], n), polyAddJs(n, polyMulJs([r], d))];
  const behind = (r, [n, d]) => [polyAddJs(n, polyMulJs([r], d)), d];
  const z = [
    behind(130.4 + 10167 * (1 - h), across(10167 * h, [[1, tankR * tankC, coil * tankC], [0, tankC]])),
    behind(1025.1 * (1 - c), across(1025.1 * c, [[1, 84 * kCut * cutC], [0, kCut * cutC]])),
    across(93799 * audio(a) + 965.5, [[1], [0, kLow * CA]]),
    [[8753.6], [1]],
    across(9605.9 * audio(b), [[1], [0, kLow * CB]]),
    [[1, 7068.5 * loadC], [0, loadC]]
  ];
  // Sum over the spanning trees of the network; bit i stands for z[i].
  let N = [0], D = [0];
  for (let tree = 0; tree < 64; ++tree) {
    const branches = z.filter((_, i) => tree >> i & 1).length;
    if (branches !== 3 || [0b010011, 0b100101, 0b001110, 0b111000].includes(tree)) continue;
    const term = z.reduce((acc, [n, d], i) => polyMulJs(acc, tree >> i & 1 ? d : n), [1]);
    D = polyAddJs(D, term);
    if ([0b000111, 0b001101, 0b010101, 0b001011].includes(tree)) N = polyAddJs(N, term);
  }
  return { enabled: true, N: polyMulJs([10 ** ((22.355 - 0.75 * h) / 20)], N), D, F };
}

function pultecMagDb(f, p) {
  return p.enabled ? magDbU(f, p.F, p.N, p.D) : 0;
}

function neve1073PreviewParams(st, F) {
  const mix = Number(st?.mix ?? 0.65);
  if (!st || !st.enabled || mix <= 1e-9 || !(F >= 44100)) return { enabled: false };
  const amount = Math.max(mix, 1e-3);
  const u = hz => Math.tan(Math.PI * hz / F);
  const low = u(8.64 * amount);
  let N = [0, u(6.79 * amount), 1], D = [low * low, low / 0.7036, 1];
  if (F >= 176400) {
    const high = 88770 / amount * u(40000) / 40000;
    N = polyMulJs(N, [high * high]);
    D = polyMulJs(D, [high * high, high / 0.7562, 1]);
  }
  return { enabled: true, N, D };
}

function neve1073MagDb(f, F, p) {
  return p.enabled ? magDbU(f, F, p.N, p.D) : 0;
}

function tube300bPreviewParams(st, F) {
  const mix = Number(st?.mix ?? 0.50);
  if (!st || !st.enabled || mix <= 1e-9 || !(F > 0)) return { enabled: false };
  const warp = f => Math.tan(Math.PI * f / F);
  const treble = f => (1 + 0.08933 * (f / 20000) ** 2) / (1 + 0.18015 * (f / 20000) ** 2);
  const f2 = Math.min(50000, 0.4535 * F), f1 = Math.min(20000, f2 / 2);
  const g1 = (1 - treble(f1)) / warp(f1) ** 2, g2 = (1 - treble(f2)) / warp(f2) ** 2;
  const B = (g1 - g2) / (treble(f1) - treble(f2)), A = Math.max(0, B * treble(f1) - g1);
  const D = polyMulJs([warp(20.581) ** 2, warp(34.365), 1], [1, Math.sqrt(B)]);
  const N = polyMulJs([0, warp(17.457), 1], [1, Math.sqrt(A)]);
  const t1k = warp(1000);
  const K1 = polyMagUJs(D, t1k) / polyMagUJs(N, t1k);
  const Nm = polyAddJs(D.map(v => (1 - mix) * v), N.map(v => mix * K1 * v));
  const Km = polyMagUJs(D, t1k) / polyMagUJs(Nm, t1k);
  return { enabled: true, Nm, D, Km };
}

// Output of a 0 dBFS sine into 8 ohms at this drive.
function fmtTubeWatts(drive) {
  const w = (12.378 * (0.080707 + 0.919293 * drive)) ** 2 / 16;
  const out = w * (1 - 0.003 * w - 0.000035 * w ** 3);
  return out.toFixed(out < 0.995 ? 2 : 1) + ' W';
}

function tube300bMagDb(f, F, p) {
  return p.enabled ? magDbU(f, F, p.Nm, p.D, p.Km) : 0;
}

// Coating: share of the soft limit, and the levels in dB of the soft and the hard one. Heads: bass, which moves with the
// speed, treble in Hz and its Q.
const TAPE_SPEEDS = { 15: [0.1104, 10.989, 15.176, 1, 27438, 0.7645], 30: [0.0973, 14.288, 15.243, 2, 31063, 0.7369] };

// Recording level against that of the calibration.
function tapeLevel(st) {
  return (0.01 + 6 * Number(st.drive ?? 0.5)) / (2 - 1.5 * Number(st.sat ?? 0.8)) / 3.7625;
}

// Small-signal response of the tape machine, mixed as in the engine (within 0.01 dB).
function tapePreviewParams(st, F) {
  const mix = Number(st?.mix ?? 0.25);
  if (!st || !st.enabled || mix <= 1e-9 || !(F > 0)) return { enabled: false };
  let R = F;
  for (let i = 0; R < 176400 && i < 5; i++) R *= 2;
  const t = hz => Math.tan(Math.PI * hz / R);
  const speed = Number(st.speed ?? 15), [share, soft, hard, bass, treble, q] = TAPE_SPEEDS[speed || 15];
  const b2 = (Number(st.asym ?? 0.03) * 4.527 * tapeLevel(st)) ** 2;
  const slope = share / (1 + 10 ** (-soft / 10) * b2) ** 1.5 + (1 - share) / (1 + 10 ** (-hard / 5) * b2 * b2) ** 1.25;
  const low = t(29.295 * bass), dip = t(71.42 * bass), high = t(treble), A = 10 ** (-1 / 40);
  const heads = speed ? [
    [[0, 0, 1], [low * low, low / 0.893, 1]],
    [[dip * dip, dip * A / 1.5, 1], [dip * dip, dip / (A * 1.5), 1]],
    [[high * high], [high * high, high / q, 1]],
  ] : [];
  const power = ([N, D], u) => (polyMagUJs(N, u) / polyMagUJs(D, u)) ** 2;
  return { enabled: true, mix, slope, t, power, heads: heads.map(h => [h, power(h, t(1000))]) };
}

function tapeMagDb(f, p) {
  if (!p.enabled) return 0;
  const u = p.t(f);
  return p.heads.reduce((sum, [h, at1k]) => sum + 10 * Math.log10(1 - p.mix + p.mix * p.power(h, u) / at1k),
    20 * Math.log10(1 - p.mix + p.mix * p.slope));
}

function resolvePreviewAnalogPlan(p, fsIn = 44100, volInfo = null) {
  const L = resolvePreviewRatio(p, fsIn, volInfo);
  const Fo = fsIn * L;
  const eff = p?.effects || {};
  const up = eff.wta_upsampler || {};
  const effWin = up.enabled ? (up.window || 'wta') : 'wta';
  const tapeReq = !!(eff.analog_tape?.enabled && Number(eff.analog_tape?.mix ?? 0.25) > 1e-9);
  const neveReq = !!(eff.neve_1073?.enabled && Number(eff.neve_1073?.mix ?? 0.65) > 1e-9);
  const passReq = !!(eff.pass_h2?.enabled && Number(eff.pass_h2?.level_pct ?? 0.5) > 1e-9);
  const tubeReq = !!(eff.tube_300b?.enabled && Number(eff.tube_300b?.mix ?? 0.50) > 1e-9);
  const pu = eff.pultec_eqp1a || {};
  const pultecReq = !!(pu.enabled && (
    Number(pu.lf_boost ?? 0) > 5e-6 || Number(pu.lf_atten ?? 0) > 5e-6 ||
    Number(pu.hf_boost ?? 0) > 5e-6 || Number(pu.hf_atten ?? 0) > 5e-6
  ));
  const tt = eff.turntable_vinyl || {};
  const ttReq = !!(tt.enabled && (
    Number(tt.mix ?? 0.70) > 1e-9 || Number(tt.crosstalk ?? 0.75) > 1e-9 ||
    Number(tt.subsonic ?? 0) === 1 || Number(tt.defects ?? 0) > 1e-9 || Number(tt.wow ?? 0) > 1e-9
  ));
  const dac = eff.r2r_dac || {};
  const dacReq = !!(dac.enabled && Number(dac.mix ?? 1) > 0);
  const brirReq = !!(eff.brir?.enabled && Number(eff.brir?.mix ?? 1) > 0 && (eff.brir?.room !== 'custom' || Boolean(eff.brir?.wav_file)));
  const anyAnalog = tapeReq || neveReq || passReq || tubeReq || pultecReq || ttReq || !!eff.shellac_78?.enabled || dacReq || brirReq;
  let r1 = L, r2 = 1, Fana = Fo;
  if (anyAnalog && Fo > 192000 && (effWin !== 'nos' || dacReq)) {
    for (const cand of [192000, 176400]) {
      if (cand % fsIn !== 0 || Fo % cand !== 0) continue;
      const a = cand / fsIn, b = Fo / cand;
      if ([1, 2, 4, 8, 16].includes(a) && (b === 2 || b === 4) && a * b === L) {
        Fana = cand; r1 = a; r2 = b;
        break;
      }
    }
  }
  return { L, Fo, r1, r2, Fana, split: r2 !== 1, anyAnalog, dacReq };
}

const HD820_CHAMBER_BANDS = [
  [110, -1.40, 1.10],
  [165, -1.40, 1.40],
  [280, +3.60, 1.45],
  [990, -0.50, 1.20],
  [2050, +0.75, 1.10],
  [4300, -0.50, 2.00],
  [6000, -0.80, 2.80],
];

// OtlLoad in otl_load.hpp. Coil resistance, mH, loss resistance, then [ohms, Hz, Q] per resonance.
const OTL_NETWORKS = {
  hd820: [327.1, 1.735, 420.1, [36.2, 67.77, 2.707], [149.8, 85.73, 0.2483], [46.89, 688.4, 0.8377]],
  hd800s: [315.28, 1.6851, 230.96, [289.87, 109.13, 0.37181]],
  hd650: [307.72, 0.62048, 106.39, [129.16, 94.509, 0.53956]],
  t1: [561.61, 0.26557, 328.34, [353.99, 92.535, 0.45412], [47.161, 5891.6, 1.3649]],
  adx5000: [393.6, 0.64744, 36.377, [431.65, 97.911, 0.88925], [39.323, 3466.5, 4.9009]],
  hd600: [300.13, 0.99835, 82.738, [182.17, 113.05, 0.73007]],
  hd660s: [151.36, 0.82411, 173.03, [224.49, 108.73, 0.91598], [16.089, 321.12, 0.32173], [10.827, 4661.3, 0.91082]],
  dt880_250: [230.78, 0.67263, 130.75, [55.509, 65.299, 0.2593], [6.7878, 5143.9, 1.9076]],
  dt990_250: [233.35, 0.65128, 79.758, [133.81, 67.724, 0.66047]],
  dt990_600: [598.03, 1.0177, 87.823, [231.63, 77.289, 0.68667]],
};

/* The impedance entered by hand as effect_resolver.py uses it: the peak is no lower than the rated impedance and at most ten times that. */
function otlEntered(st) {
  const ohms = Number(st?.load_ohms ?? 300);
  return { ohms, peak: Math.min(Math.max(Number(st?.peak_ohms ?? 480), ohms), 10 * ohms, 2000), hz: Number(st?.peak_hz ?? 100) };
}

function otlDivider(st, F, rOut) {
  const { ohms, peak, hz: peakHz } = otlEntered(st);
  const network = st?.load === 'custom' ? [ohms, 0, 1, [peak - ohms, peakHz, 0.6]]
    : OTL_NETWORKS[st?.load] ?? OTL_NETWORKS.hd820;
  const [r0, mH, loss, ...resonances] = network;
  return hz => {
    let f = hz;
    if (network !== OTL_NETWORKS.hd820) {
      const u2 = Math.tan(Math.PI * hz / F) ** 2;
      f = F / Math.PI * Math.sqrt(u2 * (1 + 0.149737 * u2) / (1 + u2 * (0.792513 + 0.0668578 * u2)));
    }
    const x = 2 * Math.PI * f * mH / 1000, g = loss * x / (loss * loss + x * x);
    let re = r0 + g * x, im = g * loss;
    if (f > 0) for (const [r, fc, q] of resonances) {
      const d = q * (f / fc - fc / f), y = r / (1 + d * d);
      re += y;
      im -= y * d;
    }
    return Math.hypot(re, im) / Math.hypot(re + rOut, im);
  };
}

function otlHd820PreviewParams(st, chPct, F) {
  const rOut = st?.enabled ? Number(st.r_out ?? 43) : 0;
  if ((rOut <= 1e-9 && chPct <= 1e-9) || !(F > 0)) return { enabled: false };
  const t1k = Math.tan(1000 * Math.PI / F);
  const sections = [];
  let gain = 1;
  if (chPct > 1e-9) {
    let eqMag1k = 1;
    for (const [fc, gdb, q] of HD820_CHAMBER_BANDS) {
      if (fc >= 0.48 * F) continue;
      const A = 10 ** (gdb * chPct / 4000);
      const ti = Math.tan(Math.PI * fc / F);
      const ti2 = ti * ti;
      const Nb = [ti2, (A * ti) / q, 1];
      const Db = [ti2, ti / (A * q), 1];
      eqMag1k *= polyMagUJs(Nb, t1k) / polyMagUJs(Db, t1k);
      sections.push({ N: Nb, D: Db });
    }
    gain /= eqMag1k;
  }
  const divider = rOut > 1e-9 ? otlDivider(st, F, rOut) : null;
  if (divider) gain /= divider(1000);
  return { enabled: true, gain, sections, divider };
}

// Fundamental only, as in the loudness estimate. The added H2 is at twice the sine frequency.
function otlHd820MagDb(f, F, p) {
  if (!p.enabled) return 0;
  let v = 20 * Math.log10(p.gain * (p.divider ? p.divider(f) : 1));
  for (const s of p.sections) v += magDbU(f, F, s.N, s.D);
  return v;
}

// Response of TurntableStage in turntable_core.hpp to the same signal on both channels, in dB the mean of the two
function turntablePrepare(F, p) {
  if (!p || p.enabled === false || !(F > 0)) return () => 0;
  const { mix = 0.70, subsonic = 0, groove = 0.35, model = 'lp12_mc' } = p;
  const m = Number(mix), sub = Number(subsonic) === 1;
  if (m <= 1e-9 && !sub) return () => 0;
  // Resonance of the arm [Hz], its Q, bells of each channel [Hz, Q, dB] with a shelf where Q is 0, whether the scanning
  // loss at 127 mm is part of them, stylus radius [um], tracking force [g]
  const kandidLeft = [[446.8, 0.841, 0.125], [3647.1, 1.702, 0.38], [9277.5, 0.775, 2.985], [11758.2, 0.414, -2.307], [14949.2, 2.054, 1.997]];
  const kandidRight = [[896.8, 0.3, 0.152], [1256.7, 1.155, -0.205], [2270.8, 1.224, -0.641], [11338.8, 0.3, 1.675], [14690.4, 1.853, 2.156], [20931.7, 4, 1.476]];
  const v15 = [[60.4, 1.593, 0.675], [71.6, 0.42, -0.361], [3327.4, 2.236, 0.352], [4948, 2.342, -0.514]];
  const spu = [[25, 1.095, 0.528], [103.1, 1.646, 0.261], [3796.6, 2.697, 0.433], [9106.7, 0.964, 3.562], [10294.4, 0.535, -4.624], [18316.9, 2.507, -7.586]];
  const tsd15 = [[88, 0.923, 0.32], [2600, 0.888, 0.61], [16700, 0, -1.05]];
  const spec = {
    lp12_mc: [10, 0.742, [kandidLeft, kandidRight], true, 3, 1.75],
    sl1200_mm: [9.6, 0.74, [v15, v15], true, 5, 1],
    garrard_spu: [8.5, 1.18, [spu, spu], true, 8, 3],
    emt_927: [9.1, 0.86, [tsd15, tsd15], false, 15, 2.5],
  }[model];
  if (!spec) return () => 0;
  const [armHz, armQ, voices, at127, tip, force] = spec;
  const ie = Math.tan(1 / (2 * 0.00795 * F));
  const iec = f => sub ? 1 / Math.hypot(1, ie / Math.tan(Math.PI * f / F)) : 1;
  let H = F;
  while (H < 352800) H *= 2;
  const t = f => Math.tan(Math.PI * f / H);
  // Numerator over denominator in w = tan(pi f / H), lowest power first
  const mag2 = ([n0, n1, n2 = 0], w) => (n0 - n2 * w * w) ** 2 + (n1 * w) ** 2;
  const scan = Math.sqrt(m) * 2 * Math.PI * 18000 / t(18000) * 2.5e-6 * Math.cbrt(tip / 18 * force / 4) / Math.sqrt(5);
  const speed = mm => 2 * Math.PI * mm / 1800;
  const a = t(armHz * Math.max(Math.sqrt(m), 0.01)), sections = m <= 0 ? [] : [
    [[0, 0, 1], [a * a, a / armQ, 1]],
    [[1, at127 ? scan / speed(127) : 0], [1, scan / speed(146 - 86 * Number(groove))]],
  ];
  const voiced = voices.map(bells => [...sections, ...bells.map(([f, q, db]) => {
    const b = t(f), g = 10 ** (m * db / 40);
    return q ? [[b * b, b * g / q, 1], [b * b, b / (g * q), 1]] : [[b, g * g], [b, 1]];
  })]);
  const db = (s, f) => s.reduce((sum, [n, d]) => sum + 10 * Math.log10(mag2(n, t(f)) / mag2(d, t(f))), 0);
  const both = f => (db(voiced[0], f) + db(voiced[1], f)) / 2 + 20 * Math.log10(iec(f));
  const ref = both(1000);
  return f => Math.max(-80, both(f) - ref);
}

