/* BRIR binaural room controls (4 built-in rooms + custom WAV/SOFA import) and Auto Loudness Match controls. */

let BRIR_FILES = [];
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
  const beforeConflicts = conflictParts(preset);
  const wasProtected = needsHeadroomProtection(preset);
  cur.wav_file = targetWav;
  if (fallbackRoom) cur.room = usual('brir').room;
  if (addedConflict(preset, beforeConflicts)) {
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
          const beforeConflicts = conflictParts(preset);
          const wasProtected = needsHeadroomProtection(preset);
          cur.wav_file = BRIR_FILES[0].name;
          if (addedConflict(preset, beforeConflicts)) {
            cur.wav_file = '';
          } else {
            const notices = [];
            syncAutoHeadroom(preset, notices, wasProtected);
            setDirty(true);
            renderPresetBar();
            renderPresetEditor();
            renderDevicesTab();
            if (notices.length) toast(notices.join(' · '), false);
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
            if (!nextWav && cur.room === 'custom') cur.room = usual('brir').room;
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

function renderBrirBody(fid, st) {
  const { room, wav_file: wavFile } = st;
  const isCustom = room === 'custom';
  const importing = BRIR_UPLOADS_IN_FLIGHT > 0;
  const slider = (...args) => sliderRowHtml(fid, st, ...args);

  const files = BRIR_FILES.map(f => [f.name, tr('{file} ({channels} ch · {duration} ms)', { file: esc(f.name), channels: esc(f.channels), duration: esc(f.duration_ms) })]);
  if (wavFile && !files.some(([name]) => name === wavFile)) files.unshift([wavFile, esc(wavFile)]);
  if (!wavFile) files.unshift(['', files.length ? tr('Select a file') : tr('Import a .wav or .sofa file first')]);

  return `
    ${modelCardsHtml(fid, 'room', tr('Acoustic space'), BRIR_ROOMS, room, r => `data-action="select-brir-room" data-room="${esc(r.id)}" data-def-ang="${esc(r.angle)}"`)}
    ${isCustom ? `
      <div class="fx-opt-row">
        <span>${tr('Imported file')}</span>
        <div class="btn-row">
          <select aria-label="${tr('Imported file')}" data-change="set-fx-str" data-fx="${esc(fid)}" data-key="wav_file">${optionsHtml(files, wavFile)}</select>
          ${wavFile ? `<button type="button" class="btn btn-ghost" data-action="delete-brir-wav" data-fx="${esc(fid)}" data-wav="${esc(wavFile)}">${tr('Delete')}</button>` : ''}
          <label class="btn">
            ${tr('Import WAV / SOFA')}
            <input type="file" accept=".wav,.sofa,audio/wav" style="display:none;" ${importing ? 'disabled data-conflict-disabled="1"' : ''} data-change="upload-brir-wav" data-fx="${esc(fid)}">
          </label>
          <select title="${tr('SOFA single-side azimuth')}" data-change="set-sofa-import-angle">${optionsHtml([15, 20, 25, 30, 35, 40, 45].map(v => [v, `SOFA ±${v}°`]), SOFA_IMPORT_ANGLE)}</select>
          ${importing ? badge(tr('Importing'), 'on') : ''}
        </div>
      </div>` : ''}
    <div class="mojo-grid">
      ${slider('mix', tr('Room mix'), 0.01, 'pct')}
      ${slider('ambience', tr('Reflections and reverb'), 0.01, 'pct')}
      ${isCustom ? '' : slider('angle_deg', tr('Speaker azimuth'), 1, 'deg')}
    </div>
    ${isCustom ? '' : listRowHtml(fid, 'head', tr('Head model'), optionsHtml(BRIR_HEADS.map(h => [h.id, esc(h.label)]), st.head))}
  `;
}

function renderLoudnessBody(fid, st) {
  const toggle = (key, text) => `<label class="fx-switch-row">
        <span class="switch"><input type="checkbox" ${st[key] ? 'checked' : ''} data-change="set-fx-check" data-fx="${esc(fid)}" data-key="${key}"><span class="slider"></span></span>
        ${text}
      </label>`;

  return `
    ${toggle('dsp_auto_gain', tr('Compensate for volume changes from effects'))}
    ${listRowHtml(fid, 'track_mode', tr('Track loudness alignment'), optionsHtml([['off', tr('Off')], ['track', tr('By track')], ['album', tr('By album')]], st.track_mode))}
    ${st.track_mode === 'off' ? '' : `
    <div class="mojo-grid">${sliderRowHtml(fid, st, 'target_lufs', tr('Target loudness'), 0.5, 'lufs')}</div>
    ${toggle('prevent_clipping', tr('Prevent clipping'))}`}
  `;
}
