/* The DSP button in the toolbar of the Material skin: the preset of the player shown, in its tip what that does to the
 * sound, and the way to the console. Loaded by the plug-in with ?panel=<address of the console>.
 */
(function () {
  "use strict";

  var LS = "lms-material::";
  var PANEL = new URL(document.currentScript.src).searchParams.get("panel");

  // Texts are English in the code. The other language is that of the server, as everywhere in the skin.
  var CHINESE = {
    "DSP Console": "DSP 控制台",
    "Click to open the DSP Console": "点击打开 DSP 控制台",
    "Near-field monitors": "近场监听",
    "Reference listening room": "参考听音室",
    "Jazz lounge": "爵士沙龙",
    "Concert hall": "音乐厅",
    "Custom room": "自定义房间",
    "Loading": "加载中",
    "Switching": "切换中",
    "Switching player status…": "正在切换播放器…",
    "No player": "无播放器",
    "No player found": "未找到播放器",
    "Live data unavailable": "实时数据不可用",
    "Offline": "离线",
    "{player} is offline": "{player} 当前离线",
    "Selected player is offline": "所选播放器当前离线",
    "Idle": "待机",
    "{player} idle · Preset: {scheme}": "{player} 待机 · 方案：{scheme}",
    "Bit-perfect": "原码直通",
    "Output: {format} bit-perfect": "输出：{format} 原码直通",
    "Output: {format}": "输出：{format}",
    "Unprocessed": "未处理",
    "Source: {format}, without effects": "音源：{format}，未经效果器处理",
    "Preset: {scheme}": "方案：{scheme}",
    "Filter: {filter}": "滤波：{filter}",
    "Clipping repair: on": "削波重建：已启用",
    "BRIR: {room} ({mix}%)": "BRIR：{room}（{mix}%）",
    "Loudness: {gains}": "响度：{gains}",
    "Auto {gain}": "自动 {gain}",
    "Album {gain}": "专辑 {gain}",
    "Track {gain}": "单曲 {gain}",
    "Peak: {peak} dBFS · Clipped samples: {count}": "峰值：{peak} dBFS · 削波样本：{count}"
  };
  var TEXTS = typeof LMS_LANG !== "undefined" && LMS_LANG === "ZH_CN" ? CHINESE : {};

  function say(text, values) {
    return (TEXTS[text] || text).replace(/\{(\w+)\}/g, function (slot, name) {
      return values && values[name] !== undefined ? values[name] : slot;
    });
  }

  // The look of the button. A theme may override it. Where room is short it gives way before the name of the player does.
  var style = document.createElement("style");
  style.textContent =
    "#hifi-dsp-chip{display:inline-flex;align-items:center;justify-content:center;height:30px;padding:0 13px;margin:0 8px 0 4px;border-radius:15px;" +
    "background-color:color-mix(in srgb,currentColor 6%,transparent);border:1px solid color-mix(in srgb,currentColor 14%,transparent);" +
    "color:inherit;font-family:inherit;font-size:12px;font-weight:500;font-variant-numeric:tabular-nums;letter-spacing:.01em;cursor:pointer;" +
    "white-space:nowrap;flex-shrink:1000000;min-width:78px;max-width:280px;transition:background-color .18s,border-color .18s}" +
    "#hifi-dsp-chip:hover{background-color:color-mix(in srgb,currentColor 11%,transparent);border-color:var(--active-color,currentColor)}" +
    "#hifi-dsp-chip .hifi-mode-label{overflow:hidden;text-overflow:ellipsis}";
  document.head.insertBefore(style, document.head.firstChild);

  function formatHz(hz) {
    var r = Number(hz || 0);
    if (r >= 22000000) return "DSD512";
    if (r >= 11000000) return "DSD256";
    if (r >= 5000000) return "DSD128";
    if (r >= 2000000) return "DSD64";
    if (r <= 0) return "";
    var khz = r / 1000;
    return (Math.abs(khz - Math.round(khz)) < 0.05 ? String(Math.round(khz)) : khz.toFixed(1)) + "k";
  }

  function formatDb(v) {
    if (typeof v !== "number" || !Number.isFinite(v)) return "";
    var s = v.toFixed(1);
    return (Number(s) === 0 ? s.replace("-", "") : (v > 0 ? "+" : "") + s) + " dB";
  }

  // The names that the console uses; see models_rules.js there.
  var FORMATS = { flc: "FLAC", aif: "AIFF", alc: "ALAC", alcx: "ALAC", wvp: "WavPack" };
  var ROOMS = { studio_nearfield: say("Near-field monitors"), reference_room: say("Reference listening room"), jazz_salon: say("Jazz lounge"), concert_hall: say("Concert hall") };

  var FILTERS = { fluency: "Fluency", apodizing: "Apodizing", gauss150: "Gauss-150", gauss180: "Gauss-180", nos: "NOS" }; // their length says nothing

  function formatTaps(t) {
    var n = Number(t || 0), m = n / 1048576;
    if (n === 1015808) return "1.01M"; // M Scaler tier in TAP_TIERS
    if (n < 1000000) return Math.round(n / 1000) + "k";
    return (Math.abs(m - Math.round(m)) < 0.05 ? String(Math.round(m)) : m.toFixed(1)) + "M";
  }

  function formatFilter(tel) {
    var name = tel.window === "kaiser" ? "Kaiser" : String(tel.window || "WTA").toUpperCase();
    return tel.window_name || FILTERS[tel.window] || formatTaps(tel.requested_taps) + " " + name;
  }

  function formatType(t) {
    return FORMATS[t] || String(t || "").toUpperCase();
  }

  // Every tip ends with what a click does.
  function tip(text) {
    return (text ? text + " · " : "") + say("Click to open the DSP Console");
  }

  function pageState() {
    return (window.bus && window.bus.$store && window.bus.$store.state) || {};
  }

  // The player that this page shows. Until the page has its list of players, the note that the browser keeps for
  // all windows has to do.
  function selectedPlayer() {
    var state = pageState();
    if (state.player && state.player.id) return String(state.player.id).toLowerCase();
    if (state.players) return "";
    try {
      return (window.localStorage.getItem(LS + "player") || "").trim().toLowerCase();
    } catch (e) {
      return "";
    }
  }

  function pickPlayerStrict(players) {
    if (!Array.isArray(players) || !players.length) return { player: null, missingSelected: false };
    var curId = selectedPlayer();
    if (curId) {
      var exact = players.find(function (p) { return (p.id || "").toLowerCase() === curId; });
      if (exact) return { player: exact, missingSelected: false };
      return { player: null, missingSelected: true };
    }
    if (players.length === 1) return { player: players[0], missingSelected: false };
    var chosen =
      players.find(function (p) { return p.connected && p.mode === "play"; }) ||
      players.find(function (p) { return p.connected; }) ||
      players[0];
    return { player: chosen, missingSelected: false };
  }

  function summarizePlayerLive(pl) {
    if (!pl) return { text: say("No player"), tip: tip(say("No player found")) };
    if (!pl.connected || pl.mode === "offline") return { text: say("Offline"), tip: tip(say("{player} is offline", { player: pl.name })) };
    var route = pl.route || null;
    var tel = pl.fresh ? (pl.telemetry || null) : null;
    var tr = pl.track || {};
    var srcStr = formatHz(tr.samplerate) || formatType(tr.type);

    if (pl.mode !== "play" && pl.mode !== "pause") {
      if (!pl.preset_name) return { text: say("Idle"), tip: tip(pl.name) };
      return { text: pl.preset_name, tip: tip(say("{player} idle · Preset: {scheme}", { player: pl.name, scheme: pl.preset_name })) };
    }

    if (route && route.native_passthrough) {
      var native = (formatHz(route.out_rate || tr.samplerate) || srcStr) + " " + formatType(route.format || tr.type);
      var passedOn = [say("Output: {format} bit-perfect", { format: native.trim() })];
      if (pl.preset_name) passedOn.push(say("Preset: {scheme}", { scheme: pl.preset_name }));
      return { text: pl.preset_name || say("Bit-perfect"), tip: passedOn.concat(tip("")).join("\n") };
    }

    // Lossy files, radio and streams: Lyrion plays them itself, and it may convert them.
    if (pl.freshness_reason === "no_live_route") {
      var source = (formatHz(tr.samplerate) + " " + formatType(tr.type)).trim();
      return { text: say("Unprocessed"), tip: tip(source ? say("Source: {format}, without effects", { format: source }) : "") };
    }

    var outStr = route ? formatHz(route.dsd_out_rate || route.out_rate) : "";
    var tipLines = [];
    var modTip = (route && route.kind !== "slice_dsf" && route.dsd_modulator) ? (" " + String(route.dsd_modulator).toUpperCase()) : "";
    tipLines.push(say("Output: {format}", { format: (srcStr ? srcStr + " → " : "") + (outStr || "DSP") + (route && route.format ? " " + formatType(route.format) : "") + modTip }));
    if (route && route.declip_active) tipLines.push(say("Clipping repair: on"));
    if (pl.preset_name) tipLines.push(say("Preset: {scheme}", { scheme: pl.preset_name }));
    if (tel) {
      if (tel.actual_taps > 1 && !tel.r2r_active) tipLines.push(say("Filter: {filter}", { filter: formatFilter(tel) }));
      if (tel.brir_active) {
        tipLines.push(say("BRIR: {room} ({mix}%)", {
          room: tel.brir_room === "custom" ? (tel.brir_wav || say("Custom room")) : (ROOMS[tel.brir_room] || tel.brir_room),
          mix: Math.round((tel.brir_mix || 0) * 100)
        }));
      }
      if (tel.loudness_match_active) {
        var lp = [];
        if (tel.loudness_dsp_auto_gain) lp.push(say("Auto {gain}", { gain: formatDb(tel.loudness_dsp_gain_db) }));
        if (tel.loudness_track_mode && tel.loudness_track_mode !== "off") {
          lp.push(say(tel.loudness_track_mode === "album" ? "Album {gain}" : "Track {gain}", { gain: formatDb(tel.loudness_track_gain_db) }));
        }
        if (lp.length) tipLines.push(say("Loudness: {gains}", { gains: lp.join(" / ") }));
      }
      if (typeof tel.peak_dbfs === "number" && Number.isFinite(tel.peak_dbfs)) {
        tipLines.push(say("Peak: {peak} dBFS · Clipped samples: {count}", { peak: tel.peak_dbfs.toFixed(1), count: Number(tel.clipped_samples || 0) }));
      }
    }
    tipLines.push(tip(""));
    return { text: pl.preset_name || "DSP", tip: tipLines.join("\n") };
  }

  var activeMac = "";
  var liveAbort = null;
  var idle = 5; // half seconds since the last reading; the first one is due
  var reqSeq = 0;
  var appliedSeq = 0;

  function openDspModal() {
    var mac = selectedPlayer() || (pageState().players ? "" : activeMac);
    var targetUrl = PANEL + "?embed=1" + (mac ? "&mac=" + encodeURIComponent(mac) : "");
    if (typeof window.bus !== "undefined" && window.bus && typeof window.bus.$emit === "function") {
      try {
        window.bus.$emit("dlg.open", "iframe", targetUrl, say("DSP Console"), undefined, true);
        return;
      } catch (e) {}
    }
    window.open(targetUrl, "_blank", "noopener");
  }

  function ensureDspChip() {
    var existing = document.getElementById("hifi-dsp-chip");
    if (window.innerWidth < 680 || pageState().desktopLayout === false) {
      if (existing) existing.remove();
      return null;
    }
    if (existing) return existing;
    var tb = document.querySelector(".lms-toolbar .v-toolbar__content");
    if (!tb) return null;

    var chip = document.createElement("button");
    chip.id = "hifi-dsp-chip";
    chip.type = "button";
    chip.title = tip("");
    chip.innerHTML = '<span class="hifi-mode-label"></span>';
    chip.querySelector(".hifi-mode-label").textContent = say("Loading");
    chip.addEventListener("click", openDspModal);

    var btns = tb.querySelectorAll(":scope > button, :scope > .v-menu");
    if (btns.length >= 2) {
      tb.insertBefore(chip, btns[btns.length - 2]);
    } else {
      tb.appendChild(chip);
    }
    return chip;
  }

  function setChipState(chip, label, tip) {
    var mEl = chip.querySelector(".hifi-mode-label");
    if (mEl && mEl.textContent !== label) mEl.textContent = label;
    if (chip.title !== tip) chip.title = tip;
  }

  function refreshDspChip() {
    var chip = ensureDspChip();
    if (!chip) return;
    idle = 0;
    if (liveAbort) {
      liveAbort._superseded = true;
      try { liveAbort.abort(); } catch (e) {}
    }
    var ctrl = typeof window.AbortController === "function" ? new window.AbortController() : null;
    if (ctrl) {
      ctrl._superseded = false;
      ctrl._timedOut = false;
    }
    liveAbort = ctrl;
    var seq = ++reqSeq;
    var timer = ctrl ? setTimeout(function () {
      ctrl._timedOut = true;
      try { ctrl.abort(); } catch (e) {}
    }, 2500) : null;

    fetch(PANEL + "api/live", { cache: "no-store", signal: ctrl ? ctrl.signal : undefined })
      .then(function (r) {
        if (!r.ok) throw new Error("http_" + r.status);
        return r.json();
      })
      .then(function (live) {
        if (seq !== reqSeq || (ctrl && ctrl.signal.aborted)) return;
        appliedSeq = seq;
        if (!live || !Array.isArray(live.players)) {
          setChipState(chip, say("Live data unavailable"), tip(""));
          return;
        }
        var picked = pickPlayerStrict(live.players);
        if (live.partial && (!picked.player || picked.player.mode === "unknown")) {
          setChipState(chip, say("Live data unavailable"), tip(say("Live data unavailable")));
          return;
        }
        if (picked.missingSelected) {
          activeMac = "";
          setChipState(chip, say("Offline"), tip(say("Selected player is offline")));
          return;
        }
        var pl = picked.player;
        activeMac = pl ? (pl.id || "") : "";
        var sum = summarizePlayerLive(pl);
        setChipState(chip, sum.text, sum.tip);
      })
      .catch(function () {
        if (ctrl && ctrl._superseded) return;
        if (seq !== reqSeq) return;
        appliedSeq = seq;
        setChipState(chip, say("Live data unavailable"), tip(say("Live data unavailable")));
      })
      .finally(function () {
        if (timer) clearTimeout(timer);
        if (liveAbort === ctrl) liveAbort = null;
      });
  }

  if (window.bus && typeof window.bus.$on === "function") {
    window.bus.$on("playerChanged", function () {
      var chip = ensureDspChip();
      if (chip) setChipState(chip, say("Switching"), say("Switching player status…"));
      if (!document.hidden) refreshDspChip();
    });
  }

  document.addEventListener("visibilitychange", function () {
    if (document.hidden) {
      if (liveAbort) {
        liveAbort._superseded = true;
        try { liveAbort.abort(); } catch (e) {}
        liveAbort = null;
      }
    } else {
      refreshDspChip();
    }
  });

  // Looks for room for the button all the time, so that it follows the width of the window, and reads every 3 s.
  setInterval(function () {
    if (document.hidden) return;
    var had = document.getElementById("hifi-dsp-chip");
    if (ensureDspChip() && (++idle > 5 || !had)) refreshDspChip();
  }, 500);
})();
