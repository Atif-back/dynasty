// Раздел «Ремонт»: план ремонта комнаты с переселением (M01–M10).
// #/repairs — список планов; #/repairs/{id} — план. API — /api/housing/repairs (docs/REPAIRS_API.md).
import { housing } from '/js/api.js';
import {
  el, mount, loading, errorBox, alertBox, stat, table, button, toast, openModal, withBusy,
  dateField, parseDate, fmtDate, fmtDateTime, fmtPeriod, plural,
} from '/js/ui.js';
import { bedCode, outOfProfileTag, pickBedModal } from '../common.js';

const BASE = '/repairs';
const FREE_KEY = 'jeruy.free'; // состояние фильтров раздела «Свободные места»

const PLAN_STATUS = {
  draft: { label: 'Черновик', cls: 'badge-wait' },
  applied: { label: 'Применён', cls: 'badge-ok' },
  rolled_back: { label: 'Откачен', cls: 'badge-neutral' },
};

const FILTERS = [
  { id: '', label: 'Все' },
  { id: 'draft', label: 'Черновики' },
  { id: 'applied', label: 'Применённые' },
  { id: 'rolled_back', label: 'Откаченные' },
];

function planBadge(status) {
  const s = PLAN_STATUS[status] || { label: status || '—', cls: 'badge-neutral' };
  return el('span', { class: `badge ${s.cls}` }, s.label);
}

/** Период ремонта [date_from, date_to); без даты окончания — открытый */
function repairPeriod(from, to) {
  return to ? fmtPeriod(from, to) : `с ${fmtDate(from)}, без даты окончания`;
}

function stayPeriod(from, to) {
  return to ? fmtPeriod(from, to) : `с ${fmtDate(from)}, без даты выезда`;
}

/** Причина отказа сервера: текст, список конфликтов, аудит */
function failureBox(title, err, { note, action } = {}) {
  const body = (err && err.body && typeof err.body === 'object') ? err.body : {};
  const conflicts = Array.isArray(body.conflicts) ? body.conflicts : [];
  const audit = body.audit && typeof body.audit === 'object' ? body.audit : null;
  return alertBox('error', title,
    el('div', null, err && err.message ? err.message : String(err || '')),
    conflicts.length ? [
      el('div', { style: { marginTop: '8px', fontWeight: 500 } }, `Конфликты: ${conflicts.length}`),
      el('ul', { class: 'issues' }, conflicts.map((c) => el('li', { class: 'is-error' }, conflictText(c)))),
    ] : null,
    audit ? auditDetails(audit) : null,
    note ? el('div', { class: 'hint', style: { marginTop: '8px' } }, note) : null,
    action ? el('div', { style: { marginTop: '10px' } }, action) : null);
}

function conflictText(c) {
  if (typeof c === 'string') return c;
  if (c && typeof c === 'object') return c.message || c.detail || JSON.stringify(c);
  return String(c);
}

/** Краткий отчёт аудита: только проверки с нарушениями */
function auditDetails(audit) {
  const checks = Array.isArray(audit.checks) ? audit.checks : [];
  const bad = checks.filter((c) => !c.ok);
  if (!bad.length) {
    return el('div', { class: 'hint', style: { marginTop: '8px' } },
      `Аудит: проверок ${checks.length}, нарушений нет.`);
  }
  return el('div', { style: { marginTop: '8px' } },
    el('div', { style: { fontWeight: 500 } }, `Аудит: нарушений ${audit.total ?? '—'} в ${bad.length} из ${checks.length} проверок`),
    el('ul', { class: 'issues' }, bad.map((c) => {
      const v = Array.isArray(c.violations) ? c.violations : [];
      return el('li', { class: 'is-error' },
        `${c.rule ?? ''} ${c.title || ''}: ${v.length || c.count || ''}`.trim(),
        v.length ? el('ul', { class: 'issues' }, v.slice(0, 10).map((x) => el('li', { class: 'is-error' },
          [x.who, x.bed, x.date ? fmtDate(x.date) : '', x.message].filter(Boolean).join(' · ')))) : null,
        v.length > 10 ? el('div', { class: 'hint' }, `и ещё ${v.length - 10}`) : null);
    })));
}

/** Ошибка вариантов с конфликтами — одним текстом для окна выбора койки */
function withConflicts(err) {
  const c = err && err.body && Array.isArray(err.body.conflicts) ? err.body.conflicts : [];
  if (!c.length) return err;
  const e = new Error(`${err.message} Конфликты: ${c.map(conflictText).join('; ')}`);
  e.status = err.status;
  e.body = err.body;
  return e;
}

// ---------------------------------------------------------------- раздел
export default {
  async render(root, ctx) {
    const planId = ctx.params[0] || null;
    if (planId) return renderPlan(root, ctx, planId);
    return renderList(root, ctx);
  },
};

// ---------------------------------------------------------------- список планов
function renderList(root, ctx) {
  const state = { list: null, filter: '' };
  const body = el('div', { class: 'stack' }, loading());
  mount(root,
    el('div', { class: 'page-head' },
      el('div', { class: 'page-head__text' },
        el('div', { class: 'label-accent' }, 'Номерной фонд'),
        el('h1', { class: 'page-title' }, 'Ремонт')),
      el('div', { class: 'row' },
        button('Обновить', { kind: 'ghost', icon: 'refresh', onClick: () => load() }),
        button('Новый план', { kind: 'primary', icon: 'tool', onClick: () => createPlanModal(ctx) }))),
    alertBox('info', 'План ремонта — черновик',
      el('div', null, 'Создание плана, пересчёт и выбор вариантов не меняют подтверждённое состояние: проживания, закрепления пар, список нехватки и статус комнаты. Изменения сохраняются одной операцией только по кнопке «Применить» в плане. Применённый план можно откатить.')),
    body);

  const load = async () => {
    mount(body, loading());
    try {
      const data = await housing.get(BASE);
      if (!ctx.isCurrent()) return;
      state.list = Array.isArray(data) ? data : (data && data.items) || [];
      draw();
    } catch (err) {
      if (!ctx.isCurrent()) return;
      mount(body, errorBox(err, load, 'Список планов не получен'));
    }
  };

  const tableHost = el('div');
  const draw = () => {
    const list = state.list || [];
    const by = (s) => list.filter((p) => p.status === s).length;
    const pills = el('div', { class: 'pills', role: 'group', 'aria-label': 'Статус плана' },
      FILTERS.map((f) => el('button', {
        class: 'pill', type: 'button', 'aria-pressed': String(state.filter === f.id),
        onclick: () => { state.filter = f.id; draw(); },
      }, f.label)));
    mount(body,
      el('div', { class: 'stats' },
        stat('Планов', list.length),
        stat('Черновики', by('draft'), { tone: by('draft') ? 'yellow' : undefined }),
        stat('Применённые', by('applied')),
        stat('Откаченные', by('rolled_back'))),
      pills,
      tableHost);
    drawTable();
  };

  const drawTable = () => {
    const rows = (state.list || []).filter((p) => !state.filter || p.status === state.filter)
      .slice().sort((a, b) => Number(b.id) - Number(a.id));
    const open = (p) => ctx.navigate(`#/repairs/${encodeURIComponent(p.id)}`);
    mount(tableHost, table([
      { title: '№', class: 'col-num', render: (p) => el('span', { class: 'mono-code' }, String(p.id)) },
      { title: 'Комната', render: (p) => el('span', { style: { fontWeight: 500 } }, p.room_code || '—') },
      { title: 'Период ремонта', render: (p) => el('span', { class: 'nowrap' }, repairPeriod(p.date_from, p.date_to)) },
      { title: 'Статус', render: (p) => el('div', null, planBadge(p.status),
        p.applied_at && p.status === 'applied' ? el('span', { class: 'cell-sub' }, `применён ${fmtDateTime(p.applied_at)}`) : null) },
      { title: 'Строки плана', render: (p) => {
        const c = p.counts || {};
        return el('div', null,
          `${c.rows ?? 0} ${plural(c.rows ?? 0, ['строка', 'строки', 'строк'])}, людей ${c.people ?? 0}`,
          el('span', { class: 'cell-sub' }, `переносов ${c.moves ?? 0}, не хватило мест ${c.shortages ?? 0}`
            + (c.out_of_profile ? `, вне профиля ${c.out_of_profile}` : '')));
      } },
      { title: 'Создан', render: (p) => el('span', { class: 'nowrap' }, fmtDateTime(p.created_at)) },
      { title: '', render: (p) => button('Открыть', { kind: 'secondary', size: 'sm', onClick: () => open(p) }) },
    ], rows, {
      onRowClick: open,
      emptyText: state.filter ? 'Планов с таким статусом нет' : 'Планов ремонта пока нет. Нажмите «Новый план».',
    }));
  };

  load();
}

// ---------------------------------------------------------------- создание плана (M01)
function localToday() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

let roomsPromise = null;
function loadRooms() {
  if (!roomsPromise) {
    roomsPromise = housing.get('/free').then((data) => {
      const rooms = [];
      for (const c of (data && data.camps) || []) {
        for (const b of c.buildings || []) {
          for (const r of b.rooms || []) rooms.push({ code: r.code, building: b.code, camp: c.name, capacity: r.capacity, free: r.free, on_repair: r.on_repair });
        }
      }
      return { date: data && data.date, rooms };
    }).catch(() => { roomsPromise = null; return { date: null, rooms: [] }; });
  }
  return roomsPromise;
}

function createPlanModal(ctx) {
  const listId = 'repair-room-list';
  const roomInput = el('input', {
    class: 'input', id: 'repair-room', type: 'text', list: listId, placeholder: 'Например, Л2-219',
    autocomplete: 'off', 'aria-label': 'Код комнаты',
  });
  const datalist = el('datalist', { id: listId });
  const roomInfo = el('div', { class: 'hint' }, 'Подсказки комнат загружаются…');
  const roomErr = el('div', { class: 'field-error', hidden: true });
  let rooms = [];
  let fromIso = null;
  const fromHost = el('div');
  const toInput = el('input', {
    class: 'input', id: 'repair-to', type: 'text', inputmode: 'numeric', placeholder: 'ДД.ММ.ГГГГ',
    maxlength: 10, autocomplete: 'off', 'aria-label': 'Дата окончания ремонта',
  });
  const toErr = el('div', { class: 'field-error', hidden: true });
  const status = el('div');
  const createBtn = button('Создать план', { kind: 'primary' });
  const cancelBtn = button('Отмена', { kind: 'secondary' });

  const modal = openModal({
    title: 'Новый план ремонта',
    sub: 'Черновик плана: подтверждённое состояние не меняется до «Применить»',
    body: el('div', { class: 'stack-sm' },
      el('div', { class: 'field' }, el('label', { for: 'repair-room' }, 'Комната'), roomInput, datalist, roomErr, roomInfo),
      fromHost,
      el('div', { class: 'field' },
        el('label', { for: 'repair-to' }, 'Дата окончания (необязательно)'), toInput, toErr,
        el('div', { class: 'hint' }, 'С этой даты комната снова доступна для заселения. Пусто — ремонт без даты окончания.')),
      status),
    actions: [cancelBtn, createBtn],
  });
  cancelBtn.addEventListener('click', modal.close);

  const setFrom = (iso) => {
    fromIso = iso;
    const f = dateField({ value: iso, id: 'repair-from', label: 'Дата начала ремонта', onChange: (v) => { fromIso = v; } });
    mount(fromHost, f.node);
  };
  setFrom(null);

  const describeRoom = () => {
    const code = roomInput.value.trim();
    roomErr.hidden = true;
    const r = rooms.find((x) => x.code.toLowerCase() === code.toLowerCase());
    if (!code) { roomInfo.textContent = rooms.length ? `Комнат в справочнике: ${rooms.length}. Начните вводить код.` : ''; return; }
    roomInfo.textContent = r
      ? [r.camp, `корпус ${r.building}`, r.capacity ? `${r.capacity} ${plural(r.capacity, ['место', 'места', 'мест'])}` : '',
        r.on_repair ? 'сейчас на ремонте' : `свободно ${r.free ?? 0}`].filter(Boolean).join(' · ')
      : 'Комната не найдена в справочнике; сервер проверит код при создании.';
  };
  roomInput.addEventListener('input', describeRoom);
  toInput.addEventListener('input', () => { toErr.hidden = true; });

  loadRooms().then(({ date, rooms: list }) => {
    rooms = list;
    mount(datalist, list.map((r) => el('option', { value: r.code }, `${r.building} · ${r.on_repair ? 'на ремонте' : `свободно ${r.free ?? 0} из ${r.capacity ?? '—'}`}`)));
    if (!fromIso) setFrom(date || localToday());
    describeRoom();
  });

  const submit = () => withBusy(createBtn, async () => {
    mount(status);
    roomErr.hidden = true;
    toErr.hidden = true;
    const code = roomInput.value.trim();
    if (!code) { roomErr.textContent = 'Укажите код комнаты'; roomErr.hidden = false; roomInput.focus(); return; }
    const fromInput = fromHost.querySelector('input');
    const from = fromInput ? parseDate(fromInput.value) : fromIso;
    if (!from) { mount(status, alertBox('error', 'Проверьте дату начала', el('div', null, 'Введите дату начала ремонта в формате ДД.ММ.ГГГГ.'))); return; }
    let to = null;
    if (toInput.value.trim()) {
      to = parseDate(toInput.value);
      if (!to) { toErr.textContent = 'Введите дату в формате ДД.ММ.ГГГГ или оставьте поле пустым'; toErr.hidden = false; return; }
      if (to <= from) { toErr.textContent = 'Дата окончания должна быть позже даты начала'; toErr.hidden = false; return; }
    }
    const known = rooms.find((x) => x.code.toLowerCase() === code.toLowerCase());
    try {
      const view = await housing.post(BASE, { room_code: known ? known.code : code, date_from: from, date_to: to });
      modal.close();
      const id = view && view.plan && view.plan.id;
      toast(`План ремонта комнаты ${(view && view.plan && view.plan.room_code) || code} создан. Подтверждённое состояние не изменено.`, 'ok');
      if (id !== undefined && id !== null) ctx.navigate(`#/repairs/${encodeURIComponent(id)}`);
    } catch (err) {
      mount(status, failureBox('План не создан', err));
    }
  });
  createBtn.addEventListener('click', submit);
  roomInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); submit(); } });
  setTimeout(() => roomInput.focus(), 0);
}

// ---------------------------------------------------------------- план (M02–M10)
function renderPlan(root, ctx, planId) {
  const state = { view: null, failure: null };
  const url = `${BASE}/${encodeURIComponent(planId)}`;
  const head = el('div', { class: 'page-head' },
    el('div', { class: 'page-head__text' },
      el('div', { class: 'label-accent' }, `Ремонт · план № ${planId}`),
      el('h1', { class: 'page-title' }, 'План ремонта')),
    button('Все планы', { kind: 'ghost', icon: 'chevronLeft', onClick: () => ctx.navigate('#/repairs') }));
  const body = el('div', { class: 'stack' }, loading());
  mount(root, head, body);

  const load = async () => {
    mount(body, loading());
    try {
      const view = await housing.get(url);
      if (!ctx.isCurrent()) return;
      state.view = view;
      draw();
    } catch (err) {
      if (!ctx.isCurrent()) return;
      mount(body, errorBox(err, load, 'План не получен'));
    }
  };

  const setView = (view) => {
    if (view && view.plan) state.view = view;
    draw();
  };

  // ---- действия
  const recalc = (btn) => withBusy(btn, async () => {
    try {
      const view = await housing.post(`${url}/recalc`);
      if (!ctx.isCurrent()) return;
      state.failure = null;
      setView(view);
      toast('План пересчитан по текущему состоянию. Подтверждённое состояние не изменено.', 'ok');
    } catch (err) {
      if (!ctx.isCurrent()) return;
      state.failure = { title: 'Пересчёт не выполнен', err, note: 'План и подтверждённое состояние не изменены.' };
      draw();
    }
  });

  const apply = () => {
    const v = state.view;
    const c = v.counts || {};
    const okBtn = button('Применить', { kind: 'primary' });
    const cancelBtn = button('Отмена', { kind: 'secondary' });
    const m = openModal({
      title: `Применить план ремонта комнаты ${v.plan.room_code}`,
      sub: repairPeriod(v.plan.date_from, v.plan.date_to),
      body: el('div', { class: 'stack-sm' },
        el('div', null, 'Одной операцией будут сохранены: период ремонта комнаты, переносы закреплений пар, закрытие прежних проживаний с даты начала ремонта (история до неё сохраняется), новые назначения и записи о нехватке.'),
        el('ul', { class: 'issues' },
          el('li', null, `Переносов: ${c.moves ?? 0}`),
          el('li', null, `Не хватило мест: ${c.shortages ?? 0}`),
          c.out_of_profile ? el('li', null, `Вне профиля по выбору коменданта: ${c.out_of_profile}`) : null),
        el('div', { class: 'hint' }, 'Перед записью сервер повторно сверяет план со свежими данными и выполняет аудит. При расхождении ни одно изменение не применяется.')),
      actions: [cancelBtn, okBtn],
    });
    cancelBtn.addEventListener('click', m.close);
    okBtn.addEventListener('click', () => withBusy(okBtn, async () => {
      try {
        const view = await housing.post(`${url}/apply`);
        m.close();
        if (!ctx.isCurrent()) return;
        state.failure = null;
        setView(view);
        toast(`План применён: комната ${v.plan.room_code} на ремонте ${repairPeriod(v.plan.date_from, v.plan.date_to)}.`, 'ok');
      } catch (err) {
        m.close();
        if (!ctx.isCurrent()) return;
        state.failure = {
          title: 'Применение отклонено', err, recalc: true,
          note: 'Ни одно изменение этого плана не применено. Пересчитайте план по текущему состоянию и проверьте строки перед повторным применением.',
        };
        draw();
      }
    }));
  };

  const rollback = () => {
    const v = state.view;
    const okBtn = button('Откатить', { kind: 'danger' });
    const cancelBtn = button('Отмена', { kind: 'secondary' });
    const m = openModal({
      title: `Откатить план ремонта комнаты ${v.plan.room_code}`,
      sub: `Применён ${fmtDateTime(v.plan.applied_at)}`,
      body: el('div', { class: 'stack-sm' },
        el('div', null, 'Одной операцией будут восстановлены прежний статус комнаты, назначения, закрепления пар и состав списка нехватки.'),
        el('div', { class: 'hint' }, 'Если после применения затронутые записи изменялись, откат будет отклонён целиком с перечнем конфликтов; более поздние изменения сохранятся.')),
      actions: [cancelBtn, okBtn],
    });
    cancelBtn.addEventListener('click', m.close);
    okBtn.addEventListener('click', () => withBusy(okBtn, async () => {
      try {
        const view = await housing.post(`${url}/rollback`);
        m.close();
        if (!ctx.isCurrent()) return;
        state.failure = null;
        setView(view);
        toast(`План откачен: прежнее состояние комнаты ${v.plan.room_code} восстановлено.`, 'ok');
      } catch (err) {
        m.close();
        if (!ctx.isCurrent()) return;
        state.failure = { title: 'Откат отклонён', err, note: 'Ни одно изменение не откачено; более поздние изменения сохранены.' };
        draw();
      }
    }));
  };

  const options = (it) => {
    pickBedModal({
      title: `Варианты: ${it.who || ''}`,
      sub: [it.kind_label, stayPeriod(it.date_from, it.date_to), it.old_bed ? `прежняя койка ${it.old_bed}` : ''].filter(Boolean).join(' · '),
      intro: 'Сначала показаны койки профильного корпуса, затем варианты иного профиля с пометкой «Вне профиля». Выбор меняет только черновик плана; подтверждённое состояние изменится после «Применить».',
      load: async () => {
        try { return await housing.get(`${url}/items/${encodeURIComponent(it.id)}/options`); } catch (err) { throw withConflicts(err); }
      },
      confirm: async (bed) => {
        try { return await housing.post(`${url}/items/${encodeURIComponent(it.id)}/choose`, { bed_code: bed }); } catch (err) { throw withConflicts(err); }
      },
      confirmLabel: 'Выбрать вариант',
      onDone: (opt, view) => {
        if (!ctx.isCurrent()) return;
        state.failure = null;
        setView(view);
        toast(`${it.who || 'Строка плана'}: выбрана койка ${opt.bed_code}${opt.out_of_profile ? ' (вне профиля)' : ''}. Изменение в черновике плана.`, 'ok');
      },
    });
  };

  // ---- отрисовка
  const draw = () => {
    const v = state.view || {};
    const p = v.plan || {};
    const c = v.counts || {};
    const items = Array.isArray(v.items) ? v.items : [];
    const isDraft = p.status === 'draft';
    const isApplied = p.status === 'applied';
    ctx.setTitle(`Ремонт ${p.room_code || ''}`);
    mount(head.querySelector('.page-title'), `Комната ${p.room_code || '—'}`);

    const actions = el('div', { class: 'row' });
    if (isDraft) {
      const rb = button('Пересчитать', { kind: 'secondary', icon: 'refresh' });
      rb.addEventListener('click', () => recalc(rb));
      actions.append(rb, button('Применить', { kind: 'primary', onClick: apply }));
    } else if (isApplied) {
      actions.append(button('Откатить', { kind: 'danger', onClick: rollback }));
    }
    if (p.status !== 'draft') {
      actions.append(button(`Свободные места на ${fmtDate(freeDate(p))}`, { kind: 'ghost', icon: 'bed', onClick: () => openFree(ctx, p) }));
    }

    const facts = el('dl', { class: 'kv' },
      el('dt', null, 'Статус'), el('dd', null, planBadge(p.status)),
      el('dt', null, 'Период ремонта'), el('dd', null, repairPeriod(p.date_from, p.date_to)),
      el('dt', null, 'Корпус'), el('dd', null, p.building || '—'),
      el('dt', null, 'Создан'), el('dd', null, fmtDateTime(p.created_at) || '—'),
      p.applied_at ? [el('dt', null, 'Применён'), el('dd', null, fmtDateTime(p.applied_at))] : null,
      p.rolled_back_at ? [el('dt', null, 'Откачен'), el('dd', null, fmtDateTime(p.rolled_back_at))] : null);

    const notice = isDraft
      ? alertBox('info', 'Черновик плана',
        el('div', null, 'До нажатия «Применить» подтверждённое состояние не меняется: проживания, закрепления пар, список нехватки и статус комнаты остаются прежними. Перед применением сервер повторно сверяет план со свежими данными.'))
      : isApplied
        ? alertBox('ok', 'План применён',
          el('div', null, `Комната ${p.room_code} на ремонте ${repairPeriod(p.date_from, p.date_to)}; новые заезды не получают в ней койку в этот период. Откат возможен, пока затронутые записи не менялись после применения.`))
        : alertBox('info', 'План откачен',
          el('div', null, 'Прежний статус комнаты, назначения, закрепления пар и список нехватки восстановлены. Для нового ремонта создайте новый план.'));

    const failure = state.failure ? failureBox(state.failure.title, state.failure.err, {
      note: state.failure.note,
      action: state.failure.recalc && isDraft ? (() => {
        const b = button('Пересчитать план', { kind: 'primary', icon: 'refresh' });
        b.addEventListener('click', () => recalc(b));
        return b;
      })() : null,
    }) : null;

    mount(body,
      el('div', { class: 'card' },
        el('div', { class: 'card__head' }, facts, actions)),
      notice,
      failure,
      el('div', { class: 'stats' },
        stat('Строк плана', c.rows ?? items.length),
        stat('Людей', c.people ?? 0),
        stat('Переносов', c.moves ?? 0, { tone: 'ok' }),
        stat('Не хватило мест', c.shortages ?? 0, { tone: c.shortages ? 'bad' : undefined }),
        stat('Пар сменщиков', c.pairs ?? 0),
        stat('Вне профиля', c.out_of_profile ?? 0, { tone: c.out_of_profile ? 'yellow' : undefined })),
      el('h2', { class: 'section-title' }, 'Изменения по плану'),
      itemsTable(items, { isDraft, onOptions: options }),
      v.audit ? el('div', { class: 'card' }, el('div', { class: 'label-accent' }, 'Аудит при применении'), auditDetails(v.audit)) : null);
    if (failure) failure.scrollIntoView({ block: 'nearest' });
  };

  load();
}

function itemsTable(items, { isDraft, onOptions }) {
  return table([
    { title: 'Кто', render: (it) => whoCell(it) },
    { title: 'Даты', render: (it) => datesCell(it) },
    { title: 'Прежняя койка', render: (it) => bedCode(it.old_bed) },
    { title: 'Новая койка', render: (it) => newBedCell(it) },
    { title: 'Причина', render: (it) => el('div', { style: { maxWidth: '420px' } }, it.reason || el('span', { class: 'faint' }, 'Причина не указана')) },
    isDraft ? { title: '', render: (it) => el('div', null,
      button('Варианты', { kind: it.status === 'shortage' ? 'primary' : 'secondary', size: 'sm', onClick: () => onOptions(it) }),
      (it.options_in_profile !== undefined || it.options_out_of_profile !== undefined)
        ? el('span', { class: 'cell-sub nowrap' }, `в профиле ${it.options_in_profile ?? 0}, вне ${it.options_out_of_profile ?? 0}`)
        : null) } : null,
  ].filter(Boolean), items, {
    rowClass: (it) => (it.status === 'shortage' ? 'is-error' : it.out_of_profile ? 'is-warn' : ''),
    emptyText: 'В комнате нет проживаний и закреплений, пересекающих период ремонта',
  });
}

function whoCell(it) {
  const people = Array.isArray(it.people) ? it.people : [];
  const names = people.length
    ? people.map((pp) => el('div', { class: 'nowrap' },
      el('a', { href: `#/people/${encodeURIComponent(pp.ext_id)}`, style: { fontWeight: 500 } }, pp.full_name || pp.ext_id),
      el('span', { class: 'muted' }, ` · № ${pp.ext_id}`),
      pp.at_home ? el('span', { class: 'tag', style: { marginLeft: '6px' } }, 'дома') : null))
    : el('div', null, it.who || '—');
  const shift = people.find((x) => x.shift);
  return el('div', null, names,
    el('span', { class: 'cell-sub' }, [it.kind_label, shift ? `${shift.shift} смена` : ''].filter(Boolean).join(' · ')));
}

function datesCell(it) {
  const segs = Array.isArray(it.segments) ? it.segments : [];
  const rel = Array.isArray(it.relabel) ? it.relabel : [];
  return el('div', null,
    el('span', { class: 'nowrap' }, stayPeriod(it.date_from, it.date_to)),
    segs.map((s) => el('span', { class: 'cell-sub' },
      `${s.full_name || s.ext_id}: ${stayPeriod(s.date_from, s.date_to)}; `
      + (s.kept_before ? `на прежней койке до ${fmtDate(s.start)}, ` : 'прежний заезд отменяется, ')
      + (it.new_bed ? `на новой с ${fmtDate(s.start)}` : `без места с ${fmtDate(s.start)}`))),
    rel.length ? el('span', { class: 'cell-sub' },
      `${rel.length} ${plural(rel.length, ['проживание', 'проживания', 'проживаний'])} до начала ремонта остаются на прежней койке со способом «Свободная»`) : null);
}

function newBedCell(it) {
  if (it.status === 'shortage' || !it.new_bed) {
    return el('div', null, el('span', { class: 'badge badge-bad' }, it.status_label || 'Не хватило мест'),
      it.shortage_kind === 'clarify' ? el('span', { class: 'cell-sub' }, 'Уточнить профиль') : null);
  }
  return el('div', null,
    el('span', { class: 'nowrap' }, bedCode(it.new_bed), it.out_of_profile ? el('span', { style: { marginLeft: '8px' } }, outOfProfileTag()) : null),
    el('span', { class: 'cell-sub' }, [
      it.new_building && it.new_room ? `${it.new_building}, комната ${it.new_room}` : it.new_room,
      it.choice === 'manual' ? 'выбрано комендантом' : 'подобрано автоматически',
      it.method_label,
      it.pins_move ? 'закрепление переносится' : '',
    ].filter(Boolean).join(' · ')));
}

// ---------------------------------------------------------------- переход в «Свободные места»
function freeDate(p) {
  return p.date_from || null;
}

function openFree(ctx, p) {
  // Раздел «Свободные места» хранит фильтры в sessionStorage; показываем дату начала ремонта
  try {
    const prev = JSON.parse(sessionStorage.getItem(FREE_KEY) || '{}') || {};
    sessionStorage.setItem(FREE_KEY, JSON.stringify({ ...prev, date: freeDate(p), camp_id: '', building: p.building || prev.building || '' }));
  } catch { /* нет хранилища — откроется дата по умолчанию */ }
  ctx.navigate('#/free');
}
