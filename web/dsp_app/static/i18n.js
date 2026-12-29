/* Texts of the panel, and the badges that hold the shortest of them. The source is English; a file such as zh_CN.js, loaded before this one, holds another language. */

const LOCALE = (typeof window !== 'undefined' && window.HIFI_LOCALE) || {};

function tr(text, values) {
  const out = LOCALE[text] || text;
  return values ? out.replace(/\{(\w+)\}/g, (slot, name) => (name in values ? String(values[name]) : slot)) : out;
}

// The English term that goes beside a label in another language, and a small text beside a label.
const term = word => (typeof window !== 'undefined' && window.HIFI_LOCALE ? word : '');
const aside = text => (text ? ` <small>${text}</small>` : '');

// A scheme keeps the name that it was shipped with, in one language; this is that name in the language of the page.
function shippedName(name) {
  const names = (typeof STATE !== 'undefined' && STATE?.shipped_names) || {};
  return Object.hasOwn(names, name) ? names[name] : name;
}

/* What a badge says in one word or number stands in full in `full`, for the pointer and for screen readers. */
const badgeAttrs = full => (full ? ` role="img" title="${esc(full)}" aria-label="${esc(full)}"` : '');
const badge = (text, kind = '', full = '') => `<span class="badge ${kind}"${badgeAttrs(full)}>${esc(text)}</span>`;

function setBadge(el, text, kind = '', full = '') {
  if (!el) return;
  el.className = `badge ${kind}`;
  if (el.textContent !== text) el.textContent = text;
  for (const [name, value] of [['role', 'img'], ['title', full], ['aria-label', full]]) {
    if (full) el.setAttribute(name, value); else el.removeAttribute(name);
  }
}
