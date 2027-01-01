/* The card for shellac records and gramophones: what it offers, how it is shown, and its response for the preview. */

const SHELLAC_MODELS = [
  { id: 'acoustic_1910', label: tr('1910 external-horn gramophone'), short: tr('1910 gramophone'), meta: tr('Narrow band, horn tone') },
  { id: 'orthophonic_1926', label: tr('1926 cabinet gramophone'), short: tr('1926 gramophone'), meta: tr('Warm tone, forward vocals') },
  { id: 'radiogram_1938', label: tr('1938 radiogram'), short: tr('1938 phonograph'), meta: tr('Full and rounded') },
];
const SHELLAC_NEEDLES = [['soft', tr('Soft')], ['medium', tr('Medium')], ['loud', tr('Loud')]];

function shellacLabel(id) {
  return tr('Shellac record ({machine})', { machine: (SHELLAC_MODELS.find(x => x.id === id) || SHELLAC_MODELS[1]).short });
}

/* 1 is what such a machine does. */
function shellacAmount(v) {
  return v <= 1e-9 ? tr('Off') : `${Math.round(v * 100)}%`;
}

function renderShellacBody(fid, st) {
  const slider = (key, label, range, otherwise, fmt, more) => sliderRowHtml(fid, key, label, range, Number(st[key] ?? otherwise), fmt, more);
  return `
      ${modelCardsHtml(fid, 'model', tr('Era and model'), SHELLAC_MODELS, st.model || 'orthophonic_1926')}
      ${listRowHtml(fid, 'needle', tr('Needle'), optionsHtml(SHELLAC_NEEDLES, st.needle || 'medium'))}
      <div class="mojo-grid">
        ${slider('level_db', tr('Cutting level'), [-6, 6, 0.5], 0, 'db1', { hint: tr('Higher adds distortion') })}
        ${slider('noise', tr('Surface noise'), [0, 2, 0.05], 1, 'times')}
        ${slider('crackle', tr('Crackle and scratches'), [0, 2, 0.05], 1, 'times')}
        ${slider('wow', tr('Speed variation'), [0, 2, 0.05], 1, 'times')}
      </div>`;
}

/* Response of ShellacStage in shellac.hpp, in dB from that at 1 kHz. */
function shellacPrepare(F, p) {
  if (!p?.enabled || !Number.isFinite(F) || F <= 0) return () => 0;
  let rate = F;
  while (rate < 176400) rate *= 2;
  while (rate >= 352800) rate /= 2;
  const sections = [];
  const warp = f => Math.tan(Math.PI * f / rate) ** 2;
  const add = (hz, power) => {
    const corner = warp(hz);
    sections.push(w => power(w / corner));
  };
  const bell = (hz, q, db) => {
    const g = 10 ** (db / 20);
    add(hz, x => ((1 - x) ** 2 + x * g / (q * q)) / ((1 - x) ** 2 + x / (g * q * q)));
  };
  const shelf = (hz, db) => {
    const g = 10 ** (db / 20);
    add(hz, x => (1 + x * g) / (1 + x / g));
  };
  const hp = (hz, q) => add(hz, x => x * x / ((1 - x) ** 2 + x / (q * q)));
  const lp = (hz, q) => add(hz, x => 1 / ((1 - x) ** 2 + x / (q * q)));
  const lowpass = (hz, order) => add(hz, x => 1 / (1 + x ** order));

  const steel = p.needle === 'soft' ? -1 : p.needle === 'loud' ? 1 : 0;
  if (steel) {
    shelf(2456, 5.52 * steel);
    bell(1176, 1.095, -0.62 * steel);
    bell(3887, 1.294, 1.28 * steel);
  }
  if (p.model === 'acoustic_1910') {
    hp(381.02, 1.068);
    bell(250.95, 0.9677, -11.47);
    bell(331.18, 2.701, 5.45);
    bell(1578.94, 1.2552, -4.38);
    lp(2802.58, 1.263);
    lp(1555.2, 0.5979);
    bell(387, 12, 2.68);
    bell(444, 10, -3.12);
    bell(519, 10, 6.41);
    bell(614, 8, -4.44);
    bell(722, 12, 2.06);
    bell(817, 10, -3.63);
    bell(912, 11, 5.9);
    bell(978, 13, -2.25);
    bell(1091, 11, 4.55);
    bell(1204, 10, -6.32);
    bell(1275, 11, 6.58);
    bell(1393, 10, -2.96);
    bell(2343, 15, -4.8);
    hp(532.56, 0.6844);
    add(278.78, x => x / (1 + x));
    bell(444.76, 2.7026, -3.96);
    bell(627.51, 2.2883, -5.93);
    bell(1320.47, 1.9588, 5.54);
    bell(1157, 5.5, 1.3);
    bell(2616, 5, 1.5);
    bell(1498.61, 2.4383, -2.91);
    bell(2774.17, 1.506, -3.54);
    lowpass(2830, 6);
  } else if (p.model === 'radiogram_1938') {
    add(608.35, x => x / (1 + x));
    bell(322.34, 0.753, 1.11);
    shelf(3157.64, 10.21);
    bell(5825.15, 2.3028, 1.22);
    bell(8562.77, 7.6435, 6.07);
    bell(9399.39, 5.5725, -11.1);
    lowpass(8480, 10);
    hp(91.24, 0.9429);
    shelf(1011.3, -21.89);
    bell(135.98, 3.3056, 7.56);
    bell(196.61, 4.4033, 2.37);
    bell(357.78, 2.818, 5.54);
    bell(492.22, 4.1056, -2.47);
    bell(582.69, 2.3295, 3.14);
    bell(1274.25, 4.4115, -1.19);
    bell(2233.4, 2.0235, -1.78);
    bell(4178.63, 3.5534, 7.6);
    lp(5208.93, 2.7611);
    lp(3906.04, 0.5875);
    lp(3685.47, 0.7124);
  } else {
    hp(125.49, 0.4958);
    bell(142.25, 3.089, 2.9);
    bell(477.29, 2.2362, -1.08);
    shelf(4581.97, 14);
    bell(1589.73, 1.0042, 1.18);
    bell(6771.33, 1.1263, 7.04);
    lowpass(4420, 6);
    hp(141.12, 0.3045);
    hp(147.32, 0.7916);
    hp(131.85, 2.1336);
    bell(113.68, 3.4452, 7.93);
    bell(422.2, 0.8784, -4.93);
    bell(638.02, 4.2371, -2.62);
    bell(861.26, 2.3916, 1.7);
    bell(1697.29, 3.6959, 5.03);
    bell(2107.65, 0.9713, -7.65);
    bell(3642.76, 2.4003, -3.96);
    lowpass(3600, 6);
  }
  const wear = 0.275 * (2 * Math.PI * 0.085 * 78.26 / 60) / 13e-6;
  add(wear, x => 1 / (1 + x));
  if (F < 44100) {
    // Image and alias guards. In the passband their combined ripple is below 0.006 dB.
    add(0.43 * F, x => x <= 1 ? 1 : (1 + Math.expm1(0.0003 * Math.LN10) * Math.cosh(28 * Math.acosh(Math.sqrt(x))) ** 2) ** -2);
  }
  const power = f => {
    const w = warp(f);
    return sections.reduce((a, section) => a * section(w), 1);
  };
  const ref = power(1000);
  return f => f > 0 && f < rate / 2 ? 10 * Math.log10(Math.max(1e-8, power(f) / ref)) : -80;
}
