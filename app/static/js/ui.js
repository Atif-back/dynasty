// Общие помощники интерфейса: построение DOM, даты, иконки, уведомления, модальные окна.
// Без зависимостей и без сети.

/** el('div', {class: 'x', onclick: fn}, child1, 'текст', [child2, child3]) */
export function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === 'class') node.className = v;
      else if (k === 'dataset') Object.assign(node.dataset, v);
      else if (k === 'style' && typeof v === 'object') Object.assign(node.style, v);
      else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2), v);
      else if (k === 'html') node.innerHTML = v;
      else if (k === 'value') node.value = v;
      else if (k === 'checked' || k === 'disabled' || k === 'selected') node[k] = Boolean(v);
      else node.setAttribute(k, v === true ? '' : String(v));
    }
  }
  append(node, children);
  return node;
}

function append(node, children) {
  for (const c of children) {
    if (c === null || c === undefined || c === false || c === '') continue;
    if (Array.isArray(c)) append(node, c);
    else if (c instanceof Node) node.appendChild(c);
    else node.appendChild(document.createTextNode(String(c)));
  }
}

export function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
  return node;
}

export function mount(node, ...children) {
  clear(node);
  append(node, children);
  return node;
}

// ---------------------------------------------------------------- даты
// В API: YYYY-MM-DD; в интерфейсе: ДД.ММ.ГГГГ.

export function fmtDate(iso) {
  if (!iso) return '';
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso));
  return m ? `${m[3]}.${m[2]}.${m[1]}` : String(iso);
}

export function fmtDateTime(iso) {
  if (!iso) return '';
  const m = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/.exec(String(iso));
  return m ? `${m[3]}.${m[2]}.${m[1]} ${m[4]}:${m[5]}` : fmtDate(iso);
}

/** Период проживания [date_from, date_to): «12.12.2026 – 27.12.2026» */
export function fmtPeriod(from, to) {
  if (!from && !to) return '';
  return `${fmtDate(from) || '…'} – ${fmtDate(to) || '…'}`;
}

/** «ДД.ММ.ГГГГ» → «YYYY-MM-DD» или null, если дата некорректна */
export function parseDate(text) {
  const m = /^\s*(\d{1,2})\.(\d{1,2})\.(\d{4})\s*$/.exec(text || '');
  if (!m) return null;
  const d = Number(m[1]), mo = Number(m[2]), y = Number(m[3]);
  const dt = new Date(Date.UTC(y, mo - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) return null;
  return isoOf(dt);
}

function isoOf(dt) {
  return `${dt.getUTCFullYear()}-${String(dt.getUTCMonth() + 1).padStart(2, '0')}-${String(dt.getUTCDate()).padStart(2, '0')}`;
}

export function addDays(iso, n) {
  const [y, m, d] = iso.split('-').map(Number);
  return isoOf(new Date(Date.UTC(y, m - 1, d + n)));
}

/** Поле даты ДД.ММ.ГГГГ со стрелками «день назад / вперёд». onChange(iso) */
export function dateField({ value, onChange, label = 'Дата', id }) {
  let current = value;
  const input = el('input', {
    class: 'input', id, type: 'text', inputmode: 'numeric', placeholder: 'ДД.ММ.ГГГГ',
    value: fmtDate(value), 'aria-label': label, maxlength: 10, autocomplete: 'off',
  });
  const err = el('div', { class: 'field-error', hidden: true }, 'Введите дату в формате ДД.ММ.ГГГГ');
  const set = (iso, notify = true) => {
    current = iso;
    input.value = fmtDate(iso);
    input.classList.remove('is-error');
    err.hidden = true;
    if (notify) onChange(iso);
  };
  const commit = () => {
    const iso = parseDate(input.value);
    if (!iso) { input.classList.add('is-error'); err.hidden = false; return; }
    if (iso !== current) set(iso); else set(iso, false);
  };
  input.addEventListener('change', commit);
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); commit(); } });
  const prev = el('button', { class: 'icon-btn', type: 'button', title: 'Предыдущий день', 'aria-label': 'Предыдущий день', onclick: () => set(addDays(current, -1)) }, icon('chevronLeft'));
  const next = el('button', { class: 'icon-btn', type: 'button', title: 'Следующий день', 'aria-label': 'Следующий день', onclick: () => set(addDays(current, 1)) }, icon('chevronRight'));
  const node = el('div', { class: 'field' },
    el('label', { for: id }, label),
    el('div', { class: 'date-field' }, prev, input, next),
    err);
  return { node, set: (iso) => set(iso, false), get: () => current };
}

// ---------------------------------------------------------------- иконки
// Линейные иконки 20×20, толщина линии около 1.5, цвет — currentColor.

const ICONS = {
  upload: '<path d="M10 13V3M6 7l4-4 4 4M3 13v3a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-3"/>',
  download: '<path d="M10 3v10M6 9l4 4 4-4M3 13v3a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-3"/>',
  file: '<path d="M5 2.5h6.5L15.5 6.5V17a.5.5 0 0 1-.5.5H5a.5.5 0 0 1-.5-.5V3a.5.5 0 0 1 .5-.5z"/><path d="M11.5 2.5v4h4M7.5 10.5l5 4M12.5 10.5l-5 4"/>',
  close: '<path d="M5 5l10 10M15 5L5 15"/>',
  chevronLeft: '<path d="M12.5 4.5L7 10l5.5 5.5"/>',
  chevronRight: '<path d="M7.5 4.5L13 10l-5.5 5.5"/>',
  search: '<circle cx="9" cy="9" r="5.5"/><path d="M13 13l4 4"/>',
  alert: '<path d="M10 2.8L18 16.5H2L10 2.8z"/><path d="M10 8v4M10 14.2v.3"/>',
  check: '<circle cx="10" cy="10" r="7.5"/><path d="M6.5 10.2l2.4 2.3 4.6-4.8"/>',
  info: '<circle cx="10" cy="10" r="7.5"/><path d="M10 9v5M10 6.2v.3"/>',
  bed: '<path d="M2.5 15.5v-10M2.5 12.5h15v3M17.5 12.5V10a2 2 0 0 0-2-2H9v4.5"/><circle cx="5.8" cy="9.8" r="1.6"/>',
  logout: '<path d="M8 3.5H4.5a1 1 0 0 0-1 1v11a1 1 0 0 0 1 1H8M12.5 6.5L16 10l-3.5 3.5M16 10H7.5"/>',
  arrowRight: '<path d="M4 10h12M11 5l5 5-5 5"/>',
  refresh: '<path d="M16 10a6 6 0 1 1-1.8-4.3M16 3.5v3h-3"/>',
  user: '<circle cx="10" cy="7" r="3.5"/><path d="M3.5 17c.8-3 3.4-4.8 6.5-4.8s5.7 1.8 6.5 4.8"/>',
  tool: '<path d="M12.5 3a4 4 0 0 0-3.8 5.3L3.5 13.5a1.5 1.5 0 0 0 2.1 2.1l5.2-5.2A4 4 0 0 0 16 6.5l-2.3 2.3-2.2-.3-.3-2.2L13.5 4"/>',
  chart: '<path d="M3 17h14M5.5 14V9M9 14V5M12.5 14v-3M16 14V7.5"/>',
};

export function icon(name, size = 20) {
  const span = document.createElement('span');
  span.style.display = 'inline-flex';
  span.style.lineHeight = '0';
  span.setAttribute('aria-hidden', 'true');
  span.innerHTML = `<svg width="${size}" height="${size}" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">${ICONS[name] || ''}</svg>`;
  return span;
}

// ---------------------------------------------------------------- типовые блоки

export function button(label, { kind = 'primary', size, onClick, icon: ic, title, type = 'button', disabled } = {}) {
  const cls = ['btn', `btn-${kind}`, size ? `btn-${size}` : ''].filter(Boolean).join(' ');
  return el('button', { class: cls, type, title, disabled, onclick: onClick }, ic ? icon(ic, 18) : null, label);
}

/** Блокирует кнопку на время выполнения fn; возвращает результат fn */
export async function withBusy(btn, fn) {
  if (!btn) return fn();
  btn.classList.add('is-loading');
  btn.disabled = true;
  try { return await fn(); } finally { btn.classList.remove('is-loading'); btn.disabled = false; }
}

export function loading(text = 'Загрузка…') {
  return el('div', { class: 'loading', role: 'status' }, el('span', { class: 'spinner' }), text);
}

export function empty(title, text) {
  return el('div', { class: 'empty' }, el('div', { class: 'empty__title' }, title), text ? el('div', null, text) : null);
}

/** Блок ошибки с причиной и (необязательно) кнопкой «Повторить» */
export function errorBox(err, retry, title = 'Не удалось выполнить действие') {
  const msg = err && err.message ? err.message : String(err || '');
  return el('div', { class: 'alert alert-error', role: 'alert' },
    el('span', { class: 'alert__icon' }, icon('alert')),
    el('div', { class: 'alert__body' },
      el('div', { class: 'alert__title' }, title),
      el('div', null, msg),
      retry ? el('div', { style: { marginTop: '8px' } }, button('Повторить', { kind: 'secondary', size: 'sm', icon: 'refresh', onClick: retry })) : null));
}

export function alertBox(kind, title, ...body) {
  const ic = kind === 'ok' ? 'check' : kind === 'error' ? 'alert' : kind === 'warn' ? 'alert' : 'info';
  return el('div', { class: `alert alert-${kind}`, role: kind === 'error' ? 'alert' : 'status' },
    el('span', { class: 'alert__icon' }, icon(ic)),
    el('div', { class: 'alert__body' }, title ? el('div', { class: 'alert__title' }, title) : null, ...body));
}

export function stat(label, value, { unit, caption, tone, onClick } = {}) {
  const tag = onClick ? 'button' : 'div';
  return el(tag, { class: `stat${tone ? ' stat--' + tone : ''}${onClick ? ' is-button' : ''}`, type: onClick ? 'button' : undefined, onclick: onClick },
    el('div', { class: 'stat__label' }, label),
    el('div', { class: 'stat__value' }, value === null || value === undefined ? '—' : String(value), unit ? el('span', { class: 'stat__unit' }, unit) : null),
    caption ? el('div', { class: 'stat__caption' }, caption) : null);
}

/** Таблица: columns = [{title, render(row) -> Node|string, class}] */
export function table(columns, rows, { rowClass, onRowClick, emptyText = 'Нет данных' } = {}) {
  if (!rows || rows.length === 0) return el('div', { class: 'table-wrap' }, empty(emptyText));
  const thead = el('thead', null, el('tr', null, columns.map((c) => el('th', { class: c.class }, c.title))));
  const tbody = el('tbody', null, rows.map((r, i) => {
    const tr = el('tr', { class: [rowClass ? rowClass(r) : '', onRowClick ? 'row-click' : ''].filter(Boolean).join(' ') || undefined },
      columns.map((c) => el('td', { class: c.class }, c.render ? c.render(r, i) : (r[c.key] ?? ''))));
    if (onRowClick) tr.addEventListener('click', (e) => { if (!e.target.closest('button, a, select, input, label')) onRowClick(r, e); });
    return tr;
  }));
  return el('div', { class: 'table-wrap' }, el('table', { class: 'table' }, thead, tbody));
}

// ---------------------------------------------------------------- уведомления

let toastHost = null;
export function toast(message, kind = 'info', timeout = 4000) {
  if (!toastHost) {
    toastHost = el('div', { class: 'toasts', 'aria-live': 'polite' });
    document.body.appendChild(toastHost);
  }
  const node = el('div', { class: `toast is-${kind}`, role: kind === 'error' ? 'alert' : 'status' },
    el('div', null, message),
    el('button', { class: 'toast__close', type: 'button', 'aria-label': 'Закрыть', onclick: () => node.remove() }, icon('close', 16)));
  toastHost.appendChild(node);
  while (toastHost.children.length > 3) toastHost.firstChild.remove();
  if (timeout) setTimeout(() => node.remove(), kind === 'error' ? timeout * 2 : timeout);
  return node;
}

// ---------------------------------------------------------------- модальное окно

/** openModal({title, sub, body: Node, actions: [Node], wide}) → {close, body, foot, setActions} */
export function openModal({ title, sub, body, actions = [], wide = false, onClose } = {}) {
  const bodyNode = el('div', { class: 'modal__body' }, body);
  const foot = el('div', { class: 'modal__foot' }, actions);
  const close = () => {
    backdrop.remove();
    document.removeEventListener('keydown', onKey);
    if (!document.querySelector('.modal-backdrop')) document.body.classList.remove('has-modal');
    if (onClose) onClose();
  };
  const onKey = (e) => { if (e.key === 'Escape') close(); };
  const dialog = el('div', { class: `modal${wide ? ' is-wide' : ''}`, role: 'dialog', 'aria-modal': 'true', 'aria-label': title },
    el('div', { class: 'modal__head' },
      el('div', null, el('h2', { class: 'modal__title' }, title), sub ? el('div', { class: 'modal__sub' }, sub) : null),
      el('button', { class: 'icon-btn modal__close', type: 'button', 'aria-label': 'Закрыть', onclick: close }, icon('close'))),
    bodyNode, foot);
  const backdrop = el('div', { class: 'modal-backdrop', onclick: (e) => { if (e.target === backdrop) close(); } }, dialog);
  document.body.appendChild(backdrop);
  document.body.classList.add('has-modal');
  document.addEventListener('keydown', onKey);
  foot.hidden = actions.length === 0;
  return {
    close, body: bodyNode, foot,
    setActions(nodes) { mount(foot, nodes); foot.hidden = nodes.length === 0; },
  };
}

export function debounce(fn, ms = 300) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

/** Склонение: plural(5, ['койка', 'койки', 'коек']) */
export function plural(n, forms) {
  const a = Math.abs(n) % 100, b = a % 10;
  if (a > 10 && a < 20) return forms[2];
  if (b > 1 && b < 5) return forms[1];
  if (b === 1) return forms[0];
  return forms[2];
}
