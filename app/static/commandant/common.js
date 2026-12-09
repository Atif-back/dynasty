// Общие элементы разделов коменданта: статусы, способы, выбор койки, профиль корпуса.
import { housing, api, qs } from '/js/api.js';
import { el, mount, openModal, button, table, loading, errorBox, alertBox, fmtPeriod, withBusy, empty } from '/js/ui.js';

export const STATUS = {
  assigned: { label: 'Назначена', cls: 'badge-ok' },
  shortage: { label: 'Не хватило мест', cls: 'badge-bad' },
  clarify: { label: 'Уточнить профиль', cls: 'badge-wait' },
  error: { label: 'Ошибка', cls: 'badge-bad' },
  pending: { label: 'Ожидает подбора', cls: 'badge-neutral' },
  departure: { label: 'Выезд', cls: 'badge-neutral' },
};

export function statusBadge(status, label) {
  const s = STATUS[status] || { label: status || '—', cls: 'badge-neutral' };
  return el('span', { class: `badge ${s.cls}` }, label || s.label);
}

export const METHOD = { pinned: 'Закреплённая', free: 'Свободная', manual: 'Назначена вручную' };
export const methodText = (method, label) => label || METHOD[method] || '';

export function isGuest(kind, extId) {
  if (kind === 'guest') return true;
  if (kind === 'employee') return false;
  return /^[ГгG]/.test(String(extId || ''));
}

/** «Таб. № 1003» или «ID гостя Г-073» */
export function idLabel(kind, extId) {
  if (!extId) return '';
  return isGuest(kind, extId) ? `ID гостя ${extId}` : `Таб. № ${extId}`;
}

export function outOfProfileTag() {
  return el('span', { class: 'tag tag-accent', title: 'Корпус не соответствует профилю по подразделению или должности' }, 'Вне профиля');
}

export function bedCode(code) {
  return code ? el('span', { class: 'mono-code' }, code) : el('span', { class: 'faint' }, '—');
}

export function shiftText(shift) {
  return shift || '';
}

// ---------------------------------------------------------------- справочник корпусов
// Берём из /free (лагеря и корпуса); при ошибке — список корпусов из кейса.
const FALLBACK_BUILDINGS = [
  { code: 'П1', camp: 'Пионерский лагерь', purpose: 'Инженеры и руководители' },
  { code: 'П2', camp: 'Пионерский лагерь', purpose: 'Фабрика, энергетика, ремонт' },
  { code: 'П3', camp: 'Пионерский лагерь', purpose: 'Транспорт, хозслужба; 2-й этаж женский' },
  { code: 'П4', camp: 'Пионерский лагерь', purpose: 'Гости и подрядчики' },
  { code: 'Л1', camp: 'Лагерь 2700', purpose: 'Рудник, дневная смена' },
  { code: 'Л2', camp: 'Лагерь 2700', purpose: 'Рудник, ночная смена' },
];
let buildingsPromise = null;

export function loadBuildings() {
  if (!buildingsPromise) {
    buildingsPromise = housing.get('/free').then((data) => {
      const out = [];
      for (const c of (data && data.camps) || []) {
        for (const b of c.buildings || []) out.push({ code: b.code, camp: c.name, camp_id: c.id, purpose: b.purpose || '' });
      }
      return out.length ? out : FALLBACK_BUILDINGS;
    }).catch(() => {
      buildingsPromise = null; // попробуем снова в следующий раз
      return FALLBACK_BUILDINGS;
    });
  }
  return buildingsPromise;
}

/** Выбор корпуса и POST /people/{ext_id}/profile. onDone(building) */
export function profileControl({ extId, camp, current, onDone, compact = false }) {
  const select = el('select', { class: 'select', 'aria-label': 'Корпус профиля', style: { minWidth: '150px', height: compact ? '34px' : '44px' } },
    el('option', { value: '' }, 'Корпус…'));
  const btn = button('Уточнить', { kind: 'dark', size: compact ? 'sm' : undefined });
  const msg = el('div', { class: 'field-error', hidden: true });
  loadBuildings().then((list) => {
    const filtered = camp ? list.filter((b) => !b.camp || b.camp === camp) : list;
    const use = filtered.length ? filtered : list;
    for (const b of use) {
      select.appendChild(el('option', { value: b.code, selected: b.code === current }, b.purpose ? `${b.code} · ${b.purpose}` : b.code));
    }
  });
  btn.addEventListener('click', () => withBusy(btn, async () => {
    msg.hidden = true;
    if (!select.value) { msg.textContent = 'Выберите корпус'; msg.hidden = false; return; }
    try {
      await housing.post(`/people/${encodeURIComponent(extId)}/profile`, { building: select.value });
      await onDone(select.value);
    } catch (err) {
      msg.textContent = err.message;
      msg.hidden = false;
    }
  }));
  return el('div', { class: 'stack-sm', style: { gap: '6px' } },
    el('div', { class: 'row', style: { gap: '6px', flexWrap: 'nowrap' } }, select, btn), msg);
}

// ---------------------------------------------------------------- выбор койки
/**
 * Модальное окно выбора койки из вариантов.
 * load() → [{bed_code, room_code, building, out_of_profile, room_shift, free_in_room}]
 * confirm(bed_code) → ответ сервера; ошибка показывается в окне с причиной.
 */
export function pickBedModal({ title, sub, intro, load, confirm, confirmLabel = 'Назначить', onDone }) {
  let selected = null;
  let options = [];
  const status = el('div');
  const listHost = el('div', null, loading('Подбираем допустимые койки…'));
  const confirmBtn = button(confirmLabel, { kind: 'primary', disabled: true });
  const cancelBtn = button('Отмена', { kind: 'secondary' });
  const note = el('div', { class: 'hint' });
  const modal = openModal({
    title, sub, wide: true,
    body: el('div', { class: 'stack-sm' }, intro ? el('div', { class: 'muted' }, intro) : null, status, listHost, note),
    actions: [cancelBtn, confirmBtn],
  });
  cancelBtn.addEventListener('click', modal.close);

  const select = (opt) => {
    selected = opt;
    confirmBtn.disabled = !opt;
    for (const tr of listHost.querySelectorAll('tr.opt-row')) {
      const on = tr.dataset.bed === (opt && opt.bed_code);
      tr.classList.toggle('is-selected', on);
      const r = tr.querySelector('input[type=radio]');
      if (r) r.checked = on;
    }
    note.textContent = opt && opt.out_of_profile
      ? 'Выбран вариант вне профиля корпуса. Лагерь, смена, женский этаж, даты, ремонт и закрепление за парой соблюдены; назначение выполняется только по решению коменданта.'
      : '';
  };

  const render = () => {
    if (!options.length) {
      mount(listHost, alertBox('warn', 'Допустимых коек на весь срок нет', el('div', null, 'Человек остаётся в списке «Не хватило мест».')));
      return;
    }
    const inProfile = options.filter((o) => !o.out_of_profile).length;
    const t = table([
      { title: '', render: (o) => el('input', { type: 'radio', name: 'bed-option', value: o.bed_code, 'aria-label': `Койка ${o.bed_code}` }) },
      { title: 'Койка', render: (o) => el('span', null, bedCode(o.bed_code), o.out_of_profile ? el('span', { style: { marginLeft: '8px' } }, outOfProfileTag()) : null) },
      { title: 'Комната', render: (o) => o.room_code || '' },
      { title: 'Корпус', render: (o) => o.building || '' },
      { title: 'Смена в комнате', render: (o) => o.room_shift || el('span', { class: 'muted' }, 'комната пуста') },
      { title: 'Свободно в комнате', class: 'col-num', render: (o) => (o.free_in_room ?? '') },
    ], options, { rowClass: () => 'opt-row', onRowClick: (o) => select(o) });
    // клики по радио тоже выбирают
    t.querySelectorAll('tr.opt-row').forEach((tr, i) => {
      tr.dataset.bed = options[i].bed_code;
      const r = tr.querySelector('input[type=radio]');
      r.addEventListener('change', () => select(options[i]));
    });
    mount(listHost,
      el('div', { class: 'hint', style: { marginBottom: '8px' } },
        `Вариантов: ${options.length}, из них в профиле корпуса: ${inProfile}, вне профиля: ${options.length - inProfile}.`),
      t);
  };

  (async () => {
    try {
      const data = await load();
      options = Array.isArray(data) ? data : (data && (data.options || data.items)) || [];
      render();
    } catch (err) {
      mount(listHost, errorBox(err, null, 'Варианты не получены'));
    }
  })();

  confirmBtn.addEventListener('click', () => withBusy(confirmBtn, async () => {
    if (!selected) return;
    mount(status);
    try {
      const res = await confirm(selected.bed_code, selected);
      modal.close();
      if (onDone) await onDone(selected, res);
    } catch (err) {
      mount(status, alertBox('error', 'Назначение отклонено', el('div', null, err.message)));
    }
  }));
  return modal;
}

export { housing, api, qs, empty, fmtPeriod };
