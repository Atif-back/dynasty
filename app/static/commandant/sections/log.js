// Раздел «Журнал» (F13): автор, время, сотрудник, прежняя и новая койки.
import { housing } from '/js/api.js';
import { el, mount, loading, errorBox, table, button, icon, fmtDateTime } from '/js/ui.js';
import { bedCode, idLabel } from '../common.js';

const ACTIONS = {
  move: 'Ручной перенос',
  manual_move: 'Ручной перенос',
  assign: 'Назначение из списка нехватки',
  shortage_assign: 'Назначение из списка нехватки',
  save: 'Сохранение назначений',
  import_save: 'Сохранение назначений',
  profile: 'Уточнение профиля',
  import: 'Загрузка Excel',
  repair_apply: 'Применение плана ремонта',
  repair_rollback: 'Откат плана ремонта',
  reset: 'Возврат к исходному состоянию',
};

export default {
  async render(root, ctx) {
    let all = [];
    let q = '';
    const body = el('div', { class: 'stack-sm' }, loading());
    mount(root,
      el('div', { class: 'page-head' },
        el('div', { class: 'page-head__text' },
          el('div', { class: 'label-accent' }, 'Изменения'),
          el('h1', { class: 'page-title' }, 'Журнал')),
        button('Обновить', { kind: 'ghost', icon: 'refresh', onClick: () => load() })),
      body);

    const listHost = el('div');
    const renderTable = () => {
      const s = q.trim().toLowerCase();
      const rows = s ? all.filter((r) => JSON.stringify(r).toLowerCase().includes(s)) : all;
      mount(listHost, table([
        { title: 'Время', render: (r) => el('span', { class: 'nowrap' }, fmtDateTime(r.at || r.created_at || r.time)) },
        { title: 'Автор', render: (r) => r.actor || r.author || '—' },
        { title: 'Действие', render: (r) => r.action_label || ACTIONS[r.action] || r.action || '—' },
        { title: 'Сотрудник', render: (r) => personCell(r) },
        { title: 'Прежняя койка', render: (r) => bedCode(r.old_bed) },
        { title: 'Новая койка', render: (r) => bedCode(r.new_bed) },
        { title: 'Подробности', render: (r) => el('div', { style: { maxWidth: '360px' } }, r.details || r.reason || '') },
      ], rows, { emptyText: s ? 'Нет записей по условию отбора' : 'Записей пока нет' }));
    };

    const load = async () => {
      mount(body, loading());
      try {
        const data = await housing.get('/log');
        if (!ctx.isCurrent()) return;
        all = Array.isArray(data) ? data : (data && data.items) || [];
        const search = el('input', { class: 'input', type: 'search', placeholder: 'Поиск по журналу', value: q, 'aria-label': 'Поиск по журналу' });
        search.addEventListener('input', () => { q = search.value; renderTable(); });
        mount(body,
          el('div', { class: 'row' }, el('div', { class: 'search-field', style: { width: 'min(360px, 100%)' } }, icon('search', 18), search),
            el('span', { class: 'muted' }, `Записей: ${all.length}`)),
          listHost);
        renderTable();
      } catch (err) {
        if (!ctx.isCurrent()) return;
        mount(body, errorBox(err, load, 'Журнал не получен'));
      }
    };
    load();
  },
};

function personCell(r) {
  const p = r.person && typeof r.person === 'object' ? r.person : null;
  const name = (p && p.full_name) || r.full_name || r.person_name || (typeof r.person === 'string' ? r.person : '');
  const ext = (p && p.ext_id) || r.ext_id || '';
  if (!name && !ext) return el('span', { class: 'faint' }, '—');
  return el('span', null,
    ext ? el('a', { href: `#/people/${encodeURIComponent(ext)}` }, name || ext) : name,
    ext ? el('span', { class: 'cell-sub' }, idLabel((p && p.kind) || r.kind, ext)) : null);
}
