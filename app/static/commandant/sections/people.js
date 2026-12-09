// Раздел «Сотрудники»: поиск, карточка (K12), история проживаний, ручной перенос (K09, K10), профиль (B11).
import { housing, qs } from '/js/api.js';
import { el, mount, loading, empty, errorBox, table, button, toast, icon, debounce, fmtPeriod, alertBox } from '/js/ui.js';
import { idLabel, isGuest, methodText, outOfProfileTag, bedCode, pickBedModal, profileControl } from '../common.js';

const KEY = 'jeruy.people.q';
const PROFILE_SOURCE = {
  override: 'задан комендантом', manual: 'задан комендантом', directory: 'по справочнику', pin: 'по закреплённой койке',
  rule: 'по правилу профиля', guest: 'гостевой корпус', camp: 'по лагерю и смене',
};

export default {
  async render(root, ctx) {
    const extId = ctx.params[0] || null;
    let q = '';
    try { q = sessionStorage.getItem(KEY) || ''; } catch { /* нет */ }

    const input = el('input', { class: 'input', type: 'search', placeholder: 'ФИО, табельный номер или ID гостя', value: q, 'aria-label': 'Поиск сотрудника', autocomplete: 'off' });
    const results = el('div');
    const card = el('div', { class: 'stack' });

    mount(root,
      el('div', { class: 'page-head' },
        el('div', { class: 'page-head__text' },
          el('div', { class: 'label-accent' }, 'Жильцы'),
          el('h1', { class: 'page-title' }, 'Сотрудники'))),
      el('div', { class: 'split' },
        el('div', { class: 'stack-sm' }, el('div', { class: 'search-field' }, icon('search', 18), input), results),
        card));

    // ------------------------------------------------ поиск
    let seq = 0;
    const search = async () => {
      const text = input.value.trim();
      try { sessionStorage.setItem(KEY, text); } catch { /* нет */ }
      const my = ++seq;
      if (!text) { mount(results, el('div', { class: 'hint' }, 'Введите ФИО, табельный номер или ID гостя.')); return; }
      mount(results, loading('Поиск…'));
      try {
        const data = await housing.get('/people' + qs({ q: text }));
        if (my !== seq || !ctx.isCurrent()) return;
        const list = Array.isArray(data) ? data : (data && data.items) || [];
        if (!list.length) { mount(results, empty('Никого не найдено')); return; }
        mount(results, el('div', { class: 'hint', style: { marginBottom: '6px' } }, `Найдено: ${list.length}`), table([
          { title: 'ФИО', render: (p) => el('span', null, el('b', { style: { fontWeight: 500 } }, p.full_name || '—'),
            el('span', { class: 'cell-sub' }, [idLabel(p.kind, p.ext_id), p.camp, p.shift].filter(Boolean).join(' · ')),
            (p.department || p.position) ? el('span', { class: 'cell-sub' }, [p.department, p.position].filter(Boolean).join(' · ')) : null) },
        ], list, {
          rowClass: (p) => (String(p.ext_id) === String(extId) ? 'is-focus' : ''),
          onRowClick: (p) => { window.location.hash = `#/people/${encodeURIComponent(p.ext_id)}`; },
        }));
      } catch (err) {
        if (my !== seq || !ctx.isCurrent()) return;
        mount(results, errorBox(err, search, 'Поиск не выполнен'));
      }
    };
    input.addEventListener('input', debounce(search, 300));
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && /^\s*\S+\s*$/.test(input.value) && /\d/.test(input.value)) {
        window.location.hash = `#/people/${encodeURIComponent(input.value.trim())}`;
      }
    });
    search();

    // ------------------------------------------------ карточка
    const loadCard = async () => {
      if (!extId) {
        mount(card, el('div', { class: 'panel' }, empty('Сотрудник не выбран', 'Найдите человека по ФИО, табельному номеру или ID гостя.')));
        return;
      }
      mount(card, loading());
      try {
        const data = await housing.get(`/people/${encodeURIComponent(extId)}`);
        if (!ctx.isCurrent()) return;
        renderCard(data);
      } catch (err) {
        if (!ctx.isCurrent()) return;
        mount(card, errorBox(err, loadCard, err.status === 404 ? 'Карточка не найдена' : 'Карточка не открылась'));
      }
    };

    const renderCard = (data) => {
      const p = data.person || {};
      const prof = data.profile || null;
      const pin = data.pin || null;
      const cur = data.current_stay || null;
      const next = data.next_stay || null;
      const shown = cur || next;
      const stays = data.stays || [];
      const guest = isGuest(p.kind, p.ext_id || extId);
      ctx.setTitle(p.full_name || extId);

      const head = el('section', { class: 'card' },
        el('div', { class: 'card__head' },
          el('div', { class: 'stack-sm', style: { gap: '4px' } },
            el('div', { class: 'label-caps' }, guest ? 'Гость' : 'Сотрудник'),
            el('h2', { class: 'page-title' }, p.full_name || extId),
            el('div', { class: 'muted' }, idLabel(p.kind, p.ext_id || extId))),
          el('div', { class: 'row' },
            p.is_new || p.source === 'excel' ? el('span', { class: 'tag tag-yellow' }, 'Новичок') : null)),
        el('dl', { class: 'kv' }, kvRows(guest ? [
          ['Организация', p.organization], ['Цель', p.purpose], ['Пол', genderText(p.gender)], ['Лагерь', p.camp || p.camp_name],
        ] : [
          ['Подразделение', p.department], ['Должность', p.position], ['Категория', p.category],
          ['Лагерь', p.camp || p.camp_name], ['Смена', p.shift], ['Пол', genderText(p.gender)],
          ['Вахтовая группа', p.rota_group], ['Сменщик', partnerText(p.partner || p.partner_ext_id)],
        ])));

      // Текущее проживание (K12) и перенос (K09, K10)
      let stayBlock;
      if (shown) {
        const cur = shown;
        const moveBtn = button('Перенести на другую койку', { kind: 'primary', onClick: () => move(cur, p) });
        stayBlock = el('section', { class: 'card' },
          el('div', { class: 'card__head' },
            el('div', { class: 'stack-sm', style: { gap: '4px' } },
              el('div', { class: 'label-accent' }, cur === next ? 'Предстоящее проживание' : 'Текущая койка'),
              el('div', { class: 'bed-code-lg' }, cur.bed_code || '—')),
            moveBtn),
          el('dl', { class: 'kv' }, kvRows([
            ['Способ получения', el('span', { class: 'badge badge-dark no-dot' }, methodText(cur.method, cur.method_label) || '—')],
            ['Комната', cur.room_code], ['Корпус', cur.building], ['Лагерь', cur.camp],
            ['Период', fmtPeriod(cur.date_from, cur.date_to)],
            ['Профиль', cur.out_of_profile ? outOfProfileTag() : null],
          ])));
      } else {
        stayBlock = el('section', { class: 'card' },
          el('div', { class: 'label-accent', style: { marginBottom: '8px' } }, 'Текущая койка'),
          el('div', { class: 'muted' }, 'Сейчас не проживает в лагере.'));
      }

      // Профиль корпуса (B11) и закрепление
      const profBlock = el('section', { class: 'card' },
        el('div', { class: 'label-accent', style: { marginBottom: '12px' } }, 'Профиль и закрепление'),
        el('dl', { class: 'kv' }, kvRows([
          ['Корпус профиля', prof && prof.building ? prof.building : el('span', { class: 'badge badge-wait' }, 'Уточнить профиль')],
          ['Основание', prof ? (prof.source_label || PROFILE_SOURCE[prof.source] || prof.source) : null],
          ['Пояснение', prof && prof.reason ? prof.reason : null],
          ['Закреплённая койка', pin && pin.bed_code ? bedCode(pin.bed_code) : 'нет'],
          ['Сменщик по койке', pin ? partnerText(pin.partner) : null],
        ])),
        prof && prof.ambiguous ? el('div', { style: { marginTop: '12px' } },
          alertBox('warn', 'Профиль корпуса неоднозначен', el('div', null, 'До уточнения комендантом койка новичку не назначается.'))) : null,
        guest ? null : el('div', { class: 'stack-sm', style: { marginTop: '16px' } },
          el('div', { class: 'field__label' }, prof && prof.building && !prof.ambiguous ? 'Изменить профиль корпуса' : 'Уточнить профиль корпуса'),
          profileControl({
            extId: p.ext_id || extId, camp: p.camp || p.camp_name, current: prof && prof.building,
            onDone: async (b) => { toast(`Профиль корпуса: ${b}. Для назначения выполните подбор в загрузке.`, 'ok'); await loadCard(); },
          })));

      // История проживаний
      const history = el('section', { class: 'stack-sm' },
        el('h2', { class: 'section-title' }, 'История проживаний'),
        table([
          { title: 'Койка', render: (s) => el('span', null, bedCode(s.bed_code), s.out_of_profile ? el('span', { class: 'cell-sub' }, outOfProfileTag()) : null) },
          { title: 'Период', render: (s) => el('span', { class: 'nowrap' }, fmtPeriod(s.date_from, s.date_to)) },
          { title: 'Способ', render: (s) => methodText(s.method, s.method_label) || '—' },
          { title: 'Статус', render: (s) => stayStatus(s, cur, next) },
        ], stays, { emptyText: 'Проживаний нет', rowClass: (s) => (shown && s.id === shown.id ? 'is-focus' : '') }));

      const open = data.shortages || [];
      const shortBlock = open.length ? alertBox('warn', 'В списке «Не хватило мест»',
        el('ul', null, open.map((s) => el('li', null, `${fmtPeriod(s.date_from, s.date_to)}: ${s.reason || s.kind_label || ''}`))),
        el('a', { href: '#/shortages' }, 'Перейти к списку')) : null;
      mount(card, head, shortBlock, el('div', { class: 'grid-2' }, stayBlock, profBlock), history);
    };

    const move = (stay, p) => {
      pickBedModal({
        title: `Перенос: ${p.full_name || extId}`,
        sub: `Сейчас ${stay.bed_code} · ${fmtPeriod(stay.date_from, stay.date_to)}`,
        intro: 'Допустимые койки на оставшийся период проживания. Вариант вне профиля касается только корпуса по подразделению или должности; остальные правила сервер проверяет повторно.',
        load: () => housing.get(`/stays/${encodeURIComponent(stay.id)}/options`),
        confirm: (bed) => housing.post(`/stays/${encodeURIComponent(stay.id)}/move`, { bed_code: bed }),
        confirmLabel: 'Перенести',
        onDone: async (opt) => {
          toast(`${p.full_name || extId}: перенос ${stay.bed_code} → ${opt.bed_code} сохранён и записан в журнал`, 'ok');
          await loadCard();
        },
      });
    };

    loadCard();
  },
};

function kvRows(pairs) {
  return pairs.filter(([, v]) => v !== undefined && v !== null && v !== '').map(([k, v]) => [el('dt', null, k), el('dd', null, v)]);
}

function genderText(g) {
  if (g === 'М') return 'мужской';
  if (g === 'Ж') return 'женский';
  return g || null;
}

function partnerText(partner) {
  if (!partner) return null;
  if (typeof partner === 'string') return `№ ${partner}`;
  const id = partner.ext_id ? `№ ${partner.ext_id}` : '';
  return partner.full_name ? `${partner.full_name}${id ? ` (${id})` : ''}` : id || null;
}

function stayStatus(s, cur, next) {
  if (s.status === 'cancelled') return el('span', { class: 'badge badge-neutral' }, 'Отменено');
  if (cur && s.id === cur.id) return el('span', { class: 'badge badge-ok' }, 'Текущее');
  if (next && s.id === next.id) return el('span', { class: 'badge badge-wait' }, 'Предстоящее');
  if (s.status_label) return el('span', { class: 'badge badge-neutral' }, s.status_label);
  return el('span', { class: 'badge badge-neutral' }, s.status === 'active' ? 'Действует' : (s.status || '—'));
}

