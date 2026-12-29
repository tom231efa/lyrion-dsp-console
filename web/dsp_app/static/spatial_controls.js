/* BRIR binaural room controls (4 built-in rooms + custom WAV/SOFA import) and Auto Loudness Match controls. */

let BRIR_FILES = [];
let LUFS_STATUS_CACHE = null;
let LUFS_COUNTED = null; // the scan that the counts on the page include
let LUFS_ASKED = 0; // when they were asked for in vain, or are being asked for
let BRIR_UPLOAD_SEQ = 0;
let BRIR_UPLOADS_IN_FLIGHT = 0;
let BRIR_MUT_SEQ = 0;
let BRIR_MUTS_IN_FLIGHT = 0;
let BRIR_MUT_OVERLAP_SEQ = 0;
let BRIR_PENDING_RECONCILE = null;
let BRIR_FILES_REQ_SEQ = 0;
let SOFA_IMPORT_ANGLE = 30;

function beginBrirMutSession(fxId, targetPreset, startEpoch, startGen, startStateRef, startRev) {
  const rec = BRIR_PENDING_RECONCILE;
  if (
    rec
    && rec.fxId === fxId
    && rec.preset === targetPreset
    && rec.epoch === startEpoch
    && rec.gen === startGen
    && rec.stateRef === startStateRef
    && rec.expectedRev === startRev
  ) {
    return rec;
  }
  const fresh = {
    fxId,
    preset: targetPreset,
    epoch: startEpoch,
    gen: startGen,
    stateRef: startStateRef,
    expectedRev: startRev,
    uploadedHistory: [],
    deletedWavs: new Set(),
  };
  BRIR_PENDING_RECONCILE = fresh;
  return fresh;
}

function applyBrirReconcileIfQuiescent(rec) {
  if (!rec || rec !== BRIR_PENDING_RECONCILE || BRIR_MUTS_IN_FLIGHT !== 0) return false;
  BRIR_PENDING_RECONCILE = null;
  if (
    !isEditableState()
    || STATE !== rec.stateRef
    || (typeof STATE_EPOCH === 'number' && STATE_EPOCH !== rec.epoch)
    || ACTIVE_PRESET !== rec.preset
    || (typeof VIEW_GEN === 'number' && VIEW_GEN !== rec.gen)
    || (typeof RACK_MODE === 'string' && RACK_MODE !== 'headphone')
    || EDIT_REV !== rec.expectedRev
  ) {
    return false;
  }
  const preset = STATE.config.presets[ACTIVE_PRESET];
  const cur = preset?.effects?.[rec.fxId];
  if (!cur || cur.room !== 'custom') return false;
  const names = new Set(BRIR_FILES.map(f => f.name));
  let targetWav = null;
  let fallbackRoom = false;
  const bestUpload = rec.uploadedHistory
    .slice()
    .sort((a, b) => b.seq - a.seq)
    .find(u => names.has(u.name));
  if (bestUpload) {
    if (cur.wav_file !== bestUpload.name) targetWav = bestUpload.name;
  } else if (cur.wav_file && rec.deletedWavs.has(cur.wav_file) && !names.has(cur.wav_file)) {
    targetWav = BRIR_FILES.length ? BRIR_FILES[0].name : '';
    fallbackRoom = !targetWav;
  }
  if (targetWav === null) return false;
  const prevWav = cur.wav_file;
  const prevRoom = cur.room;
  const beforeConflicts = new Set(detectPresetConflicts(preset));
  const wasProtected = needsHeadroomProtection(preset);
  cur.wav_file = targetWav;
  if (fallbackRoom) cur.room = 'reference_room';
  if (detectPresetConflicts(preset).some(m => !beforeConflicts.has(m))) {
    cur.wav_file = prevWav;
    cur.room = prevRoom;
    return false;
  }
  syncAutoHeadroom(preset, null, wasProtected);
  setDirty(true);
  renderPresetBar();
  renderPresetEditor();
  renderDevicesTab();
  return true;
}

async function fetchBrirFiles(rerender = false, opts = null) {
  if (typeof fetch !== 'function') return;
  const reqSeq = ++BRIR_FILES_REQ_SEQ;
  const rec = (opts && opts.reconcile) ? opts.reconcile : BRIR_PENDING_RECONCILE;
  const autoBind = (opts && !opts.reconcile && opts.fxId) ? opts : null;
  try {
    const r = await fetch(API('api/brir/files'), { cache: 'no-store' });
    if (!r.ok) return;
    const j = await r.json();
    if (reqSeq !== BRIR_FILES_REQ_SEQ) return;
    if (j && Array.isArray(j.files)) {
      BRIR_FILES = j.files;
      if (rec && applyBrirReconcileIfQuiescent(rec)) return;
      if (
        autoBind
        && BRIR_MUTS_IN_FLIGHT === 0
        && BRIR_FILES.length > 0
        && isEditableState()
        && STATE === autoBind.stateRef
        && (typeof STATE_EPOCH !== 'number' || STATE_EPOCH === autoBind.epoch)
        && ACTIVE_PRESET === autoBind.preset
        && EDIT_REV === autoBind.rev
        && (typeof VIEW_GEN !== 'number' || VIEW_GEN === autoBind.gen)
      ) {
        const preset = STATE.config.presets[ACTIVE_PRESET];
        const cur = preset?.effects?.[autoBind.fxId];
        if (cur && cur.room === 'custom' && !cur.wav_file) {
          const beforeConflicts = new Set(detectPresetConflicts(preset));
          const wasProtected = needsHeadroomProtection(preset);
          cur.wav_file = BRIR_FILES[0].name;
          if (detectPresetConflicts(preset).some(m => !beforeConflicts.has(m))) {
            cur.wav_file = '';
          } else {
            syncAutoHeadroom(preset, null, wasProtected);
            setDirty(true);
            renderPresetBar();
            renderPresetEditor();
            renderDevicesTab();
            return;
          }
        }
      }
      if (rerender && !RECOVERY_MODE && STATE?.config?.presets?.[ACTIVE_PRESET]?.effects?.brir?.room === 'custom') {
        renderPresetEditor();
      }
    }
  } catch (_) {}
}

async function fetchLufsStatus() {
  if (typeof fetch !== 'function') return;
  LUFS_ASKED = Date.now();
  try {
    const r = await fetch(API('api/lufs/status'), { cache: 'no-store' });
    if (!r.ok) return;
    const j = await r.json();
    if (j && typeof j === 'object') {
      const counted = !j.cache?.error;
      if (!counted) j.cache = LUFS_STATUS_CACHE?.cache;
      LUFS_STATUS_CACHE = j;
      LUFS_COUNTED = counted && !isScanning(j) ? j.updated_at : null;
      if (counted) LUFS_ASKED = 0;
      patchLufsStatusDom(j);
    }
  } catch (_) {}
}

const isScanning = st => Boolean(st) && (st.active || st.state === 'running' || st.state === 'discovering');

function lufsSummaryHtml(st = LUFS_STATUS_CACHE) {
  const n = key => Number((st || {})[key] || 0), cache = (st || {}).cache || {};
  const part = (label, value, kind) => `<span>${label}${badge(value, kind)}</span>`;
  const parts = [];
  if (isScanning(st)) {
    parts.push(part(tr('Scanning'), n('queued') > 0 ? `${n('measured') + n('failed')} / ${n('queued')}` : '…', 'ok'));
  } else if (cache.tracks > 0) {
    parts.push(part(tr('Tracks'), cache.tracks, 'ok'), part(tr('Albums'), cache.albums || 0, 'ok'));
  } else if (cache.missing > 0) {
    parts.push(badge(tr('Music unavailable'), 'warn')); // it was measured, and is on a share that is away
  } else {
    parts.push(badge(tr('Not measured')));
  }
  if (n('failed') > 0) parts.push(part(tr('Failed'), n('failed'), 'warn'));
  return parts.join('');
}

function patchLufsStatusDom(st) {
  const box = document.getElementById('lufs-cache-summary');
  if (box && st) box.innerHTML = lufsSummaryHtml(st);
  document.querySelectorAll('[data-action="lufs-scan"]').forEach(btn => {
    btn.dataset.conflictDisabled = isScanning(st) ? '1' : '0';
    btn.disabled = isScanning(st) || RECOVERY_MODE;
  });
}

async function triggerLufsScan(scope = 'library', force = false) {
  if (RECOVERY_MODE) return;
  if (force && !confirm(tr('Measure the whole library again?'))) return;
  try {
    const r = await fetch(API('api/lufs/scan'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ scope, force }),
    });
    const res = await r.json().catch(() => ({}));
    if (r.status === 202 && res.ok) {
      toast(tr('Background library loudness scan started'));
      fetchLufsStatus();
    } else if (r.status === 409) {
      toast(res.message || tr('Background scan is running'), false);
      fetchLufsStatus();
    } else {
      toast(res.message || tr('Failed to start scan (HTTP {status})', { status: r.status }), true);
    }
  } catch (e) {
    toast(tr('Failed to start scan: {error}', { error: e?.message || String(e) }), true);
  }
}

// Sends a file in small requests and returns the name of the upload. The music server does nothing else while it receives one,
// so each is as large as fits into a tenth of a second. The first shows how long an answer takes in any case.
async function sendInParts(file) {
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('');
  let at = 0, size = 1024, wait = Infinity;
  do {
    const part = file.slice(at, at + size), start = performance.now();
    const r = await fetch(API(`api/brir/upload/part?id=${id}&offset=${at}`), { method: 'POST', body: part });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).message || `HTTP ${r.status}`);
    at += part.size;
    const took = performance.now() - start;
    if (wait === Infinity) { wait = took; size = 16384; continue; }
    wait = Math.min(wait, took);
    size = Math.round(Math.min(1048576, 2 * size, Math.max(8192, size * 100 / Math.max(1, took - wait))));
  } while (at < file.size);
  return id;
}

async function uploadBrirWavFile(fxId, file) {
  if (!isEditableState() || !file) return;
  const isSofa = /\.sofa$/i.test(file.name);
  const isWav = /\.wav$/i.test(file.name);
  if (!isWav && !isSofa) {
    toast(tr('Only .wav or .sofa files are supported'), true);
    return;
  }
  const uploadSeq = ++BRIR_UPLOAD_SEQ;
  const mutSeq = ++BRIR_MUT_SEQ;
  BRIR_UPLOADS_IN_FLIGHT += 1;
  BRIR_MUTS_IN_FLIGHT += 1;
  if (BRIR_MUTS_IN_FLIGHT > 1) BRIR_MUT_OVERLAP_SEQ = mutSeq;
  BRIR_FILES_REQ_SEQ += 1;
  const targetPreset = ACTIVE_PRESET;
  const startRev = EDIT_REV;
  const startGen = typeof VIEW_GEN === 'number' ? VIEW_GEN : 0;
  const startEpoch = typeof STATE_EPOCH === 'number' ? STATE_EPOCH : 0;
  const startStateRef = STATE;
  const rec = beginBrirMutSession(fxId, targetPreset, startEpoch, startGen, startStateRef, startRev);
  const hadPendingRec = (rec.uploadedHistory.length > 0 || rec.deletedWavs.size > 0);
  let triggeredFetch = false;
  renderPresetEditor();
  try {
    const fd = new FormData();
    fd.append('upload_id', new Blob([await sendInParts(file)]), file.name);
    if (isSofa) fd.append('angle_deg', String(SOFA_IMPORT_ANGLE));
    const r = await fetch(API('api/brir/upload'), { method: 'POST', body: fd });
    const res = await r.json().catch(() => ({}));
    if (r.ok && res.ok) {
      const isLatestUpload = (uploadSeq === BRIR_UPLOAD_SEQ);
      const isLatestMut = (mutSeq === BRIR_MUT_SEQ);
      const hadOverlap = hadPendingRec || (BRIR_MUTS_IN_FLIGHT > 1) || (BRIR_MUT_OVERLAP_SEQ >= mutSeq);
      const uploadedName = res.file?.name || file.name;
      if (typeof invalidateBrirPreviewCache === 'function') invalidateBrirPreviewCache(uploadedName);
      if (rec === BRIR_PENDING_RECONCILE) {
        rec.uploadedHistory.push({ seq: uploadSeq, name: uploadedName });
      }
      const canBind = isLatestUpload
        && isLatestMut
        && isEditableState()
        && STATE === startStateRef
        && (typeof STATE_EPOCH !== 'number' || STATE_EPOCH === startEpoch)
        && ACTIVE_PRESET === targetPreset
        && EDIT_REV === startRev
        && (typeof VIEW_GEN !== 'number' || VIEW_GEN === startGen)
        && (typeof RACK_MODE !== 'string' || RACK_MODE === 'headphone');
      const deferBindForDelete = hadOverlap && rec === BRIR_PENDING_RECONCILE && rec.deletedWavs.has(uploadedName);
      if (isLatestMut && !hadOverlap && Array.isArray(res.files)) {
        BRIR_FILES_REQ_SEQ += 1;
        BRIR_FILES = res.files;
        if (rec === BRIR_PENDING_RECONCILE) BRIR_PENDING_RECONCILE = null;
        if (canBind) {
          setEffectField(fxId, 'wav_file', uploadedName);
        } else if (STATE && !RECOVERY_MODE) {
          renderPresetEditor();
        }
      } else {
        if (canBind && !deferBindForDelete) {
          setEffectField(fxId, 'wav_file', uploadedName);
          if (rec === BRIR_PENDING_RECONCILE) rec.expectedRev = EDIT_REV;
        }
        triggeredFetch = true;
        fetchBrirFiles(!RECOVERY_MODE, { reconcile: BRIR_PENDING_RECONCILE });
      }
      if (res.sofa) {
        const angUsed = res.sofa.angle_deg ?? SOFA_IMPORT_ANGLE;
        toast(tr('Converted and imported {file} (±{angle}° · {rate} Hz)', { file: uploadedName, angle: angUsed, rate: res.file?.samplerate || '?' }));
      } else {
        toast(tr('Imported {file} ({channels} ch · {duration} ms)', { file: uploadedName, channels: res.file?.channels || '?', duration: res.file?.duration_ms || '?' }));
      }
    } else {
      toast(res.message || tr('Import failed (HTTP {status})', { status: r.status }), true);
    }
  } catch (e) {
    toast(tr('Import failed: {error}', { error: e?.message || String(e) }), true);
  } finally {
    BRIR_UPLOADS_IN_FLIGHT = Math.max(0, BRIR_UPLOADS_IN_FLIGHT - 1);
    if (STATE && !RECOVERY_MODE) renderPresetEditor();
    BRIR_MUTS_IN_FLIGHT = Math.max(0, BRIR_MUTS_IN_FLIGHT - 1);
    if (BRIR_MUTS_IN_FLIGHT === 0 && BRIR_PENDING_RECONCILE && !triggeredFetch) {
      if (BRIR_PENDING_RECONCILE.uploadedHistory.length > 0 || BRIR_PENDING_RECONCILE.deletedWavs.size > 0) {
        fetchBrirFiles(!RECOVERY_MODE, { reconcile: BRIR_PENDING_RECONCILE });
      } else {
        BRIR_PENDING_RECONCILE = null;
      }
    }
  }
}

async function deleteBrirWavFile(fxId, wavName) {
  if (!isEditableState() || !wavName) return;
  if (!confirm(tr('Delete BRIR file “{file}”?', { file: wavName }))) return;
  if (!isEditableState()) return;
  const mutSeq = ++BRIR_MUT_SEQ;
  BRIR_MUTS_IN_FLIGHT += 1;
  if (BRIR_MUTS_IN_FLIGHT > 1) BRIR_MUT_OVERLAP_SEQ = mutSeq;
  BRIR_FILES_REQ_SEQ += 1;
  const targetPreset = ACTIVE_PRESET;
  const startRev = EDIT_REV;
  const startGen = typeof VIEW_GEN === 'number' ? VIEW_GEN : 0;
  const startEpoch = typeof STATE_EPOCH === 'number' ? STATE_EPOCH : 0;
  const startStateRef = STATE;
  const rec = beginBrirMutSession(fxId, targetPreset, startEpoch, startGen, startStateRef, startRev);
  const hadPendingRec = (rec.uploadedHistory.length > 0 || rec.deletedWavs.size > 0);
  let triggeredFetch = false;
  try {
    const r = await fetch(API('api/brir/files/' + encodeURIComponent(wavName)), { method: 'POST' });
    const res = await r.json().catch(() => ({}));
    if (r.ok && res.ok) {
      if (typeof invalidateBrirPreviewCache === 'function') invalidateBrirPreviewCache(wavName);
      if (rec === BRIR_PENDING_RECONCILE) rec.deletedWavs.add(wavName);
      const isLatestMut = (mutSeq === BRIR_MUT_SEQ);
      const hadOverlap = hadPendingRec || (BRIR_MUTS_IN_FLIGHT > 1) || (BRIR_MUT_OVERLAP_SEQ >= mutSeq);
      if (isLatestMut && !hadOverlap && Array.isArray(res.files)) {
        BRIR_FILES_REQ_SEQ += 1;
        BRIR_FILES = res.files;
        if (rec === BRIR_PENDING_RECONCILE) BRIR_PENDING_RECONCILE = null;
        const canMutateDraft = isEditableState()
          && STATE === startStateRef
          && (typeof STATE_EPOCH !== 'number' || STATE_EPOCH === startEpoch)
          && ACTIVE_PRESET === targetPreset
          && EDIT_REV === startRev
          && (typeof VIEW_GEN !== 'number' || VIEW_GEN === startGen)
          && (typeof RACK_MODE !== 'string' || RACK_MODE === 'headphone');
        if (canMutateDraft) {
          const preset = STATE.config.presets[ACTIVE_PRESET];
          const cur = preset?.effects?.[fxId];
          if (cur && cur.wav_file === wavName && !BRIR_FILES.some(f => f.name === wavName)) {
            const wasProtected = needsHeadroomProtection(preset);
            const nextWav = BRIR_FILES.length ? BRIR_FILES[0].name : '';
            cur.wav_file = nextWav;
            if (!nextWav && cur.room === 'custom') cur.room = 'reference_room';
            syncAutoHeadroom(preset, null, wasProtected);
            setDirty(true);
          }
        }
        if (STATE && !RECOVERY_MODE) renderPresetEditor();
      } else {
        triggeredFetch = true;
        fetchBrirFiles(!RECOVERY_MODE, { reconcile: BRIR_PENDING_RECONCILE });
      }
      toast(tr('Deleted {file}', { file: wavName }));
    } else {
      toast(res.message || tr('Delete failed (HTTP {status})', { status: r.status }), true);
    }
  } catch (e) {
    toast(tr('Delete failed: {error}', { error: e?.message || String(e) }), true);
  } finally {
    BRIR_MUTS_IN_FLIGHT = Math.max(0, BRIR_MUTS_IN_FLIGHT - 1);
    if (BRIR_MUTS_IN_FLIGHT === 0 && BRIR_PENDING_RECONCILE && !triggeredFetch) {
      if (BRIR_PENDING_RECONCILE.uploadedHistory.length > 0 || BRIR_PENDING_RECONCILE.deletedWavs.size > 0) {
        fetchBrirFiles(!RECOVERY_MODE, { reconcile: BRIR_PENDING_RECONCILE });
      } else {
        BRIR_PENDING_RECONCILE = null;
      }
    }
  }
}

function renderBrirBody(item, st) {
  const fid = item.id;
  const room = st.room || 'reference_room';
  const wavFile = st.wav_file || '';
  const mix = Number(st.mix ?? 1);
  const amb = Number(st.ambience ?? 1);
  const ang = Number(st.angle_deg ?? 30.0);
  const isCustom = room === 'custom';
  const importing = BRIR_UPLOADS_IN_FLIGHT > 0;

  const fileChoices = BRIR_FILES.slice();
  if (wavFile && !fileChoices.some(f => f.name === wavFile)) {
    fileChoices.unshift({ name: wavFile, channels: '?', duration_ms: '?' });
  }

  return `
    <div class="voicing-group-label">${tr('Acoustic space')}</div>
    <div class="voicing-grid">
      ${BRIR_ROOMS.map(r => `
        <button type="button" class="voicing-card ${room === r.id ? 'active' : ''}"
          data-action="select-brir-room" data-fx="${esc(fid)}" data-room="${esc(r.id)}" data-def-ang="${esc(r.angle)}">
          <div class="voicing-top">${esc(r.label)}</div>
          <div class="voicing-meta">${esc(r.meta)}</div>
        </button>
      `).join('')}
    </div>
    ${isCustom ? `
      <div class="tt-subbox">
        <div class="tt-subhead">
          <span class="tt-title">${tr('Custom room file')}${importing ? badge(tr('Importing'), 'on') : ''}</span>
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
            <select style="width:auto;height:30px;padding:0 26px 0 9px;font-size:12px;" title="${tr('SOFA single-side azimuth')}" data-change="set-sofa-import-angle">
              ${[15,20,25,30,35,40,45].map(v => `<option value="${v}" ${SOFA_IMPORT_ANGLE===v?'selected':''}>SOFA ±${v}°</option>`).join('')}
            </select>
            <label class="btn btn-sm btn-subtle">
              ${tr('Import WAV / SOFA')}
              <input type="file" accept=".wav,.sofa,audio/wav" style="display:none;" ${importing ? 'disabled data-conflict-disabled="1"' : ''} data-change="upload-brir-wav" data-fx="${esc(fid)}">
            </label>
            ${wavFile ? `<button type="button" class="btn btn-sm btn-ghost" data-action="delete-brir-wav" data-fx="${esc(fid)}" data-wav="${esc(wavFile)}">${tr('Delete')}</button>` : ''}
          </div>
        </div>
        <div class="fx-opt-row">
          <label>${tr('Imported file')}</label>
          <select data-change="set-fx-str" data-fx="${esc(fid)}" data-key="wav_file">
            ${(!wavFile || fileChoices.length === 0)
              ? `<option value="" ${!wavFile ? 'selected' : ''}>${fileChoices.length === 0 ? tr('Import a .wav or .sofa file first') : tr('Select a file')}</option>`
              : ''}
            ${fileChoices.map(f => `<option value="${esc(f.name)}" ${wavFile === f.name ? 'selected' : ''}>${tr('{file} ({channels} ch · {duration} ms)', { file: esc(f.name), channels: esc(f.channels), duration: esc(f.duration_ms) })}</option>`).join('')}
          </select>
        </div>
      </div>
    ` : ''}
    <div class="mojo-grid">
      <div class="mojo-row">
        <div class="mojo-lbl">${tr('Room mix')}${aside(term('Mix'))}</div>
        ${rangeSliderHtml(0, 1, 0.01, mix, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="mix" data-fmt="pct"`)}
        <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-mix">${esc(fmtPct(mix))}</span></div>
      </div>
      <div class="mojo-row">
        <div class="mojo-lbl">${tr('Reflections and reverb')}${aside(term('Ambience'))}</div>
        ${rangeSliderHtml(0, 1, 0.01, amb, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="ambience" data-fmt="pct"`)}
        <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-ambience">${esc(fmtPct(amb))}</span></div>
      </div>
      ${isCustom ? '' : `
      <div class="mojo-row">
        <div class="mojo-lbl">${tr('Speaker azimuth')}${aside(term('Angle'))}</div>
        ${rangeSliderHtml(15, 45, 1, ang, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="angle_deg" data-fmt="deg"`)}
        <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-angle_deg">±${esc(ang.toFixed(0))}°</span></div>
      </div>`}
    </div>
    ${isCustom ? '' : `
    <div class="fx-opt-row">
      <label>${tr('Head model')}</label>
      <select aria-label="${tr('Head model')}" data-change="set-fx-str" data-fx="${esc(fid)}" data-key="head">
        ${BRIR_HEADS.map(h => `<option value="${h.id}" ${(st.head || 'ku100') === h.id ? 'selected' : ''}>${esc(h.label)}</option>`).join('')}
      </select>
    </div>`}
  `;
}

function renderLoudnessBody(item, st) {
  const fid = item.id;
  const dspAuto = st.dsp_auto_gain !== false;
  const trackMode = st.track_mode || 'off';
  const targetLufs = Number(st.target_lufs ?? -18.0);
  const preventClip = st.prevent_clipping !== false;
  const trackDim = trackMode === 'off';
  const toggle = (key, on, text, dim = false) => `<label class="fx-switch-row"${dim ? ' style="opacity:0.55;"' : ''}>
        <span class="switch"><input type="checkbox" ${on ? 'checked' : ''} data-change="set-fx-check" data-fx="${esc(fid)}" data-key="${key}"><span class="slider"></span></span>
        ${text}
      </label>`;

  return `
    <div class="field-grid">
      ${toggle('dsp_auto_gain', dspAuto, tr('Compensate for volume changes from effects'))}
      ${toggle('prevent_clipping', preventClip, tr('Prevent clipping'), trackDim)}
    </div>
    <div class="fx-opt-row">
      <label>${tr('Track loudness alignment')}</label>
      <select data-change="set-fx-str" data-fx="${esc(fid)}" data-key="track_mode">
        <option value="off" ${trackMode === 'off' ? 'selected' : ''}>${tr('Off')}</option>
        <option value="track" ${trackMode === 'track' ? 'selected' : ''}>${tr('By track')}</option>
        <option value="album" ${trackMode === 'album' ? 'selected' : ''}>${tr('By album')}</option>
      </select>
    </div>
    <div class="mojo-grid" style="${trackDim ? 'opacity:0.5;' : ''}">
      <div class="mojo-row">
        <div class="mojo-lbl">${tr('Target loudness')} <small>EBU R128</small></div>
        ${rangeSliderHtml(-23, -14, 0.5, targetLufs, `data-input="fx-float-slide" data-fx="${esc(fid)}" data-key="target_lufs" data-fmt="lufs"`)}
        <div class="mojo-ctrl num"><span class="mojo-val" id="fv-${esc(fid)}-target_lufs">${esc(targetLufs.toFixed(1))} LUFS</span></div>
      </div>
    </div>
    <div class="mojo-foot">
      <div class="badge-list" id="lufs-cache-summary">${lufsSummaryHtml()}</div>
      <div style="display:flex;gap:6px;">
        <button type="button" class="btn btn-sm btn-subtle" data-action="lufs-scan" data-scope="missing">${tr('Scan new tracks')}</button>
        <button type="button" class="btn btn-sm btn-ghost" data-action="lufs-scan" data-scope="library" data-force="1">${tr('Rescan all')}</button>
      </div>
    </div>
  `;
}
