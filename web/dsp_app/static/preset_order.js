/* The list of presets: their names, and their order, which is changed by dragging with the mouse or with Alt and the arrow keys. */

/* A name is written in its row. Leaving the field or Enter takes it over; Escape leaves the old one. */
let RENAMING = '';

function renamePreset(id) {
  if (!isEditableState() || !STATE.config.presets[id]) return;
  RENAMING = id;
  renderPresetBar();
}

function takePresetName(el) {
  const preset = STATE?.config?.presets?.[el.dataset.id], name = Array.from(el.value.trim()).slice(0, 80).join('');
  if (!preset || !isEditableState()) return;
  if (!name) return toast(tr('Preset name cannot be empty'), true);
  // A shipped name is shown in the language of the page. Unless it is changed, it stays as it was stored.
  if (name === shippedName(preset.name)) return;
  preset.name = name;
  setDirty(true);
  renderAll();
}

const isNameField = el => Boolean(el.matches && el.matches('.preset-field'));
document.addEventListener('focusout', (ev) => {
  if (!isNameField(ev.target)) return;
  RENAMING = '';
  RENDER_QUEUE.add(renderPresetBar); // runs as soon as it is settled where the focus goes
});
document.addEventListener('keydown', (ev) => {
  const el = ev.target;
  // Enter also ends the input of a Chinese or Japanese word.
  if (!isNameField(el) || ev.isComposing || ev.keyCode === 229 || !['Enter', 'Escape'].includes(ev.key)) return;
  ev.preventDefault();
  if (ev.key === 'Escape') el.value = el.defaultValue;
  el.blur();
  setTimeout(() => document.querySelector(`#preset-bar .preset-pick[data-id="${CSS.escape(el.dataset.id)}"]`)?.focus(), 0);
});

/* Touch screens have no reordering. */

const SORTS_WITH_MOUSE = typeof window.matchMedia === 'function' ? window.matchMedia('(hover: hover) and (pointer: fine)') : { matches: false };
const canSortPresets = () => SORTS_WITH_MOUSE.matches && isEditableState();
const presetRows = bar => [...bar.querySelectorAll('.preset-row')];

function orderPresets(ids) {
  const presets = STATE.config.presets;
  if (ids.join() === Object.keys(presets).join()) return;
  STATE.config.presets = Object.fromEntries(ids.map(id => [id, presets[id]]));
  setDirty(true);
  renderPresetBar();
  renderDevicesTab();
}

function movePreset(id, step) {
  const ids = Object.keys(STATE.config.presets), from = ids.indexOf(id), to = from + step;
  if (from < 0 || to < 0 || to >= ids.length) return;
  ids.splice(to, 0, ...ids.splice(from, 1));
  orderPresets(ids);
}

(() => {
  const bar = document.getElementById('preset-bar');
  if (!bar || !bar.addEventListener) return;
  const START_PX = 5, EDGE_PX = 28;
  let drag = null, sorted = false;

  // The row stands in its new place already; it is only drawn under the pointer.
  function follow() {
    const { row, x, y, grabX, grabY, upright } = drag;
    row.style.transform = '';
    const at = row.getBoundingClientRect();
    row.style.transform = upright ? `translateY(${y - grabY - at.top}px)` : `translate(${x - grabX - at.left}px, ${y - grabY - at.top}px)`;
  }

  function place() {
    const { row, x, y, upright } = drag;
    const others = presetRows(bar).filter(r => r !== row);
    const next = others.find(r => {
      const b = r.getBoundingClientRect();
      return upright ? y < b.top + b.height / 2 : y < b.top || (y <= b.bottom && x < b.left + b.width / 2);
    }) || null;
    if (next === row.nextElementSibling) return;
    const before = new Map(others.map(r => [r, r.getBoundingClientRect()]));
    bar.insertBefore(row, next);
    for (const [r, was] of before) {
      const is = r.getBoundingClientRect();
      if ((was.top !== is.top || was.left !== is.left) && r.animate) {
        r.animate([{ transform: `translate(${was.left - is.left}px, ${was.top - is.top}px)` }, { transform: 'none' }], { duration: 120, easing: 'ease-out' });
      }
    }
  }

  function scrollAtEdge() {
    if (!drag || !drag.moving) return;
    const box = bar.getBoundingClientRect(), { x, y, upright } = drag;
    const [at, from, to] = upright ? [y, box.top, box.bottom] : [x, box.left, box.right];
    const step = at < from + EDGE_PX ? -6 : at > to - EDGE_PX ? 6 : 0;
    if (step) {
      const was = bar.scrollTop + bar.scrollLeft;
      if (upright) bar.scrollTop += step; else bar.scrollLeft += step;
      if (bar.scrollTop + bar.scrollLeft !== was) { place(); follow(); }
    }
    requestAnimationFrame(scrollAtEdge);
  }

  function end(keep) {
    if (!drag) return;
    const { row, moving, was } = drag;
    drag = null;
    if (!moving) return;
    row.style.transform = '';
    row.classList.remove('dragging');
    bar.classList.remove('sorting');
    sorted = true; // the click that follows does not select the preset
    setTimeout(() => { sorted = false; }, 0);
    if (keep && isEditableState()) orderPresets(presetRows(bar).map(r => r.dataset.id));
    else was.forEach(r => bar.append(r));
  }

  bar.addEventListener('pointerdown', (ev) => {
    const row = ev.target.closest('.preset-rename, .preset-field') ? null : ev.target.closest('.preset-row');
    if (!row || ev.button !== 0 || ev.pointerType !== 'mouse' || !canSortPresets()) return;
    const at = row.getBoundingClientRect();
    drag = { row, x: ev.clientX, y: ev.clientY, grabX: ev.clientX - at.left, grabY: ev.clientY - at.top, was: presetRows(bar), moving: false };
  });
  document.addEventListener('pointermove', (ev) => {
    if (!drag) return;
    if (!(ev.buttons & 1)) return end(false);
    const far = Math.hypot(ev.clientX - drag.x, ev.clientY - drag.y);
    if (!drag.moving && far < START_PX) return;
    Object.assign(drag, { x: ev.clientX, y: ev.clientY });
    if (!drag.moving) {
      Object.assign(drag, { moving: true, upright: getComputedStyle(bar).display === 'block' });
      drag.row.classList.add('dragging');
      bar.classList.add('sorting');
      requestAnimationFrame(scrollAtEdge);
    }
    place();
    follow();
  });
  document.addEventListener('pointerup', () => end(true), true);
  document.addEventListener('pointercancel', () => end(false), true);
  window.addEventListener('blur', () => end(false));
  bar.addEventListener('click', (ev) => { if (sorted) { ev.stopPropagation(); ev.preventDefault(); } }, true);
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && drag) return end(false);
    const row = ev.target.closest && ev.target.closest('#preset-bar button');
    if (!row || !ev.altKey || !['ArrowUp', 'ArrowDown'].includes(ev.key) || !canSortPresets()) return;
    ev.preventDefault();
    movePreset(row.dataset.id, ev.key === 'ArrowUp' ? -1 : 1);
  });
})();
