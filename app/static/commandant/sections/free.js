// Раздел «Свободные места»: K07, K13, K08.
import { housing, qs } from '/js/api.js';
import { el, mount, loading, empty, errorBox, stat, openModal, dateField, fmtDate, fmtPeriod, plural, icon } from '/js/ui.js';
import { methodText, idLabel, bedCode } from '../common.js';

const SEED_DATE = '2026-12-10'; // исходное состояние данных
const KEY = 'jeruy.free';

// Состояние фильтров сохраняется между переходами
const saved = (() => { try { return JSON.parse(sessionStorage.getItem(KEY) || '{}'); } catch { return {}; } })();
const store = (s) => { try { sessionStorage.setItem(KEY, JSON.stringify(s)); } catch { /* нет */ } };

export default {
  async render(root, ctx) {
    const state = {
      date: saved.date || null,
      camp_id: saved.camp_id || '',
      building: saved.building || '',
      camps: null,      // полный справочник лагерей и корпусов (из первого ответа без фильтров)
      data: null,
    };

    const campSel = el('select', { class: 'select', id: 'free-camp' });
    const bldSel = el('select', { class: 'select', id: 'free-building' });
    let dateCtl = null;
    const controls = el('div', { class: 'row-end' });
    const body = el('div', { class: 'stack' }, loading());

    mount(root,
      el('div', { class: 'page-head' },
        el('div', { class: 'page-head__text' },
          el('div', { class: 'label-accent' }, 'Номерной фонд'),
          el('h1', { class: 'page-title' }, 'Свободные места'))),
      el('div', { class: 'panel' }, controls),
      body);

    const fillSelects = () => {
      const camps = state.camps || [];
      mount(campSel, el('option', { value: '' }, 'Все лагеря'),
        camps.map((c) => el('option', { value: String(c.id), selected: String(c.id) === String(state.camp_id) }, c.name)));
      const blds = camps.filter((c) => !state.camp_id || String(c.id) === String(state.camp_id)).flatMap((c) => c.buildings || []);
      if (state.building && !blds.some((b) => b.code === state.building)) state.building = '';
      mount(bldSel, el('option', { value: '' }, 'Все корпуса'),
        blds.map((b) => el('option', { value: b.code, selected: b.code === state.building }, b.purpose ? `${b.code} · ${b.purpose}` : b.code)));
    };

    const renderControls = () => {
      dateCtl = dateField({ value: state.date, id: 'free-date', label: 'Дата', onChange: (iso) => { state.date = iso; reload(); } });
      mount(controls,
        el('div', { class: 'field', style: { minWidth: '220px' } }, el('label', { for: 'free-camp' }, 'Лагерь'), campSel),
        el('div', { class: 'field', style: { minWidth: '240px' } }, el('label', { for: 'free-building' }, 'Корпус'), bldSel),
        dateCtl.node);
      fillSelects();
    };

    campSel.addEventListener('change', () => { state.camp_id = campSel.value; state.building = ''; fillSelects(); reload(); });
    bldSel.addEventListener('change', () => { state.building = bldSel.value; reload(); });

    let seq = 0;
    const reload = async () => {
      const my = ++seq;
      store({ date: state.date, camp_id: state.camp_id, building: state.building });
      mount(body, loading());
      try {
        const data = await housing.get('/free' + qs({ date: state.date, camp_id: state.camp_id, building: state.building }));
        if (my !== seq || !ctx.isCurrent()) return;
        state.data = data;
        renderData();
      } catch (err) {
        if (my !== seq || !ctx.isCurrent()) return;
        mount(body, errorBox(err, reload, 'Свободные места не получены'));
      }
    };

    const renderData = () => {
      const d = state.data || {};
      const camps = d.camps || [];
      const date = d.date || state.date;
      if (!camps.length) { mount(body, el('div', { class: 'panel' }, empty('Нет данных', 'Сервер не вернул лагеря и корпуса.'))); return; }
      const blocks = [];
      // Итоги по лагерям (K07) и выбранному корпусу (K13)
      const tiles = [];
      for (const c of camps) {
        tiles.push(stat(c.name, c.free, { unit: `из ${c.total ?? '—'}`, caption: `${plural(c.free || 0, ['пустая койка', 'пустые койки', 'пустых коек'])} в работающих комнатах на ${fmtDate(date)}`, tone: 'dark' }));
        for (const b of c.buildings || []) {
          tiles.push(stat(`Корпус ${b.code}`, b.free, { unit: `из ${b.total ?? '—'}`, caption: b.purpose || '', tone: state.building === b.code ? 'yellow' : undefined }));
        }
      }
      blocks.push(el('div', { class: 'stats' }, tiles));
      blocks.push(el('div', { class: 'legend' },
        el('span', null, el('i', { class: 'free' }), 'есть свободные койки'),
        el('span', null, el('i', { class: 'full' }), 'занята полностью'),
        el('span', null, el('i', { class: 'female' }), 'женский этаж'),
        el('span', null, el('i', { class: 'repair' }), 'на ремонте, в подсчёт не входит')));

      for (const c of camps) {
        for (const b of c.buildings || []) {
          const rooms = b.rooms || [];
          const floors = new Map();
          for (const r of rooms) {
            const f = r.floor ?? '';
            if (!floors.has(f)) floors.set(f, []);
            floors.get(f).push(r);
          }
          const floorKeys = [...floors.keys()].sort((a, z) => Number(a) - Number(z));
          blocks.push(el('section', { class: 'card building' },
            el('div', { class: 'building__head' },
              el('span', { class: 'building__code' }, b.code),
              el('span', { class: 'muted' }, [c.name, b.purpose].filter(Boolean).join(' · ')),
              el('span', { class: 'building__count' }, 'свободно ', el('b', null, String(b.free ?? '—')), ` из ${b.total ?? '—'}`)),
            rooms.length === 0 ? el('div', { class: 'hint' }, 'Комнат нет') : floorKeys.map((f) => [
              el('div', { class: 'floor-label' }, f !== '' ? `${f}-й этаж` : 'Этаж не указан'),
              el('div', { class: 'room-grid' }, floors.get(f).map((r) => roomTile(r, date))),
            ])));
        }
      }
      mount(body, blocks);
    };

    const roomTile = (r, date) => {
      const cls = ['room'];
      if (r.on_repair) cls.push('is-repair');
      else if ((r.free || 0) > 0) cls.push('has-free');
      else cls.push('is-full');
      return el('button', {
        class: cls.join(' '), type: 'button', title: `Комната ${r.code}`,
        onclick: () => openRoom(r.code, date),
      },
      el('span', { class: 'room__code' }, r.code),
      el('span', { class: 'room__free' }, r.on_repair ? 'ремонт' : el('span', null, el('b', null, String(r.free ?? 0)), ` / ${r.capacity ?? '—'} свободно`)),
      (r.female_floor || r.on_repair) ? el('span', { class: 'room__marks' },
        r.female_floor ? el('span', { class: 'room__mark is-female' }, 'Женский этаж') : null,
        r.on_repair ? el('span', { class: 'room__mark is-repair' }, 'Ремонт') : null) : null);
    };

    // ------------------------------------------------ старт: дата по умолчанию
    if (!state.date) {
      // Сервер может сам сообщить дату; иначе — 10.12.2026 (исходное состояние)
      try {
        const data = await housing.get('/free');
        if (!ctx.isCurrent()) return;
        state.camps = data.camps || [];
        state.date = data.date || SEED_DATE;
        if (!state.camp_id && !state.building) {
          state.data = data;
          renderControls();
          store({ date: state.date, camp_id: '', building: '' });
          renderData();
          return;
        }
      } catch (err) {
        state.date = SEED_DATE;
      }
    }
    if (!state.camps) {
      try {
        const all = await housing.get('/free' + qs({ date: state.date }));
        state.camps = all.camps || [];
      } catch { state.camps = []; }
      if (!ctx.isCurrent()) return;
    }
    renderControls();
    reload();
  },
};

// ---------------------------------------------------------------- карточка комнаты (K08)
async function openRoom(code, date) {
  const modal = openModal({ title: `Комната ${code}`, sub: `На ${fmtDate(date)}`, body: loading() });
  try {
    const data = await housing.get(`/rooms/${encodeURIComponent(code)}` + qs({ date }));
    const room = data.room || {};
    const beds = data.beds || [];
    const facts = [
      room.camp, room.building ? `корпус ${room.building}` : '', room.floor !== undefined && room.floor !== null ? `${room.floor}-й этаж` : '',
      room.capacity ? `${room.capacity} ${plural(room.capacity, ['место', 'места', 'мест'])}` : '',
    ].filter(Boolean).join(' · ');
    const marks = el('div', { class: 'row' },
      room.female_floor ? el('span', { class: 'tag tag-yellow' }, 'Женский этаж') : null,
      room.on_repair ? el('span', { class: 'tag tag-dark' }, 'На ремонте') : null);
    mount(modal.body,
      el('div', { class: 'muted' }, facts),
      marks,
      beds.length ? el('div', { class: 'bed-list' }, beds.map((b) => bedRow(b, modal))) : empty('Коек нет'));
  } catch (err) {
    mount(modal.body, errorBox(err, () => { modal.close(); openRoom(code, date); }, 'Комната не открылась'));
  }
}

function bedRow(b, modal) {
  const o = b.occupant;
  const pins = b.pins || [];
  const who = o
    ? el('div', { class: 'stack-sm', style: { gap: '2px' } },
      el('div', null,
        el('a', { href: `#/people/${encodeURIComponent(o.ext_id)}`, onclick: () => modal.close(), style: { fontWeight: 500 } }, o.full_name || o.ext_id),
        el('span', { class: 'muted' }, ` · ${idLabel(o.kind, o.ext_id)}`)),
      el('div', { class: 'hint' }, [o.shift ? `${o.shift} смена` : '', fmtPeriod(o.date_from, o.date_to), methodText(o.method, o.method_label)].filter(Boolean).join(' · ')))
    : el('div', null, el('span', { class: 'badge badge-ok' }, 'Свободна'));
  const pinNode = pins.length
    ? el('div', { class: 'hint', style: { marginTop: '6px' } }, icon('user', 14), ' Закреплена за парой: ',
      pins.map((p, i) => [i ? ', ' : '', `${p.full_name || ''} (№ ${p.ext_id})`]))
    : null;
  return el('div', { class: `bed${o ? '' : ' is-free'}` },
    el('div', { class: 'bed__code' }, bedCode(b.code)),
    el('div', null, who, pinNode));
}
