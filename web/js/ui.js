// Small page helpers shared by the live and replay views.
import { TRUST } from './attitude.js';

export const $ = (id) => document.getElementById(id);

// A status is never shown by colour alone: every level has its own icon and a text.
export const ICON = { good: '●', warn: '▲', serious: '◆', critical: '✕', off: '○' };

export function setChip(el, level, text) {
  el.className = el.className.replace(/\bs-\w+/g, '').trim() + ' s-' + level;
  const icon = el.querySelector('.icon');
  const label = el.querySelector('.text');
  if (icon.textContent !== ICON[level]) icon.textContent = ICON[level];
  if (label.textContent !== text) label.textContent = text;
}

const TRUST_LEVEL = { [TRUST.REF]: 'good', [TRUST.GYRO]: 'warn', [TRUST.DRIFT]: 'serious', [TRUST.LOST]: 'critical' };
export const trustLevel = (trust) => TRUST_LEVEL[trust] || 'off';

export function setText(el, text) {
  if (el.textContent !== text) el.textContent = text;
}

/** The cells of a live panel, {name: {text, level, note}}, into its elements `<prefix>-<name>` and `<prefix>-<name>-note`.
 *  A warning carries its icon. Level "off" (old, pending or no value) is grey; its text or note says why. */
export function drawCells(prefix, cells) {
  for (const [name, c] of Object.entries(cells)) {
    const value = $(`${prefix}-${name}`);
    const mark = c.level === 'warn' || c.level === 'critical' ? ICON[c.level] + ' ' : '';
    setText(value, mark + c.text);
    value.classList.toggle('off', c.level === 'off');
    setText($(`${prefix}-${name}-note`), c.note || ' ');
  }
}

export function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

/** A stat tile: label, value with a unit, and a note underneath. */
export function tile(label, value, unit, note) {
  const t = el('div', 'tile');
  t.append(el('div', 'label', label));
  const v = el('div', 'value', value);
  if (unit) v.append(el('small', '', unit));
  t.append(v);
  t.append(el('div', 'note', note || ' '));
  return t;
}
