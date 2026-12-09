// Раздел «Прогноз»: G01–G06. Оценка спроса на койки до загрузки очередной книги (цикл 15/15).
// Только чтение: ни один запрос раздела не меняет проживания, закрепления и брони (G05).
import { housing, qs } from '/js/api.js';
import {
  el, mount, loading, empty, errorBox, alertBox, stat, table, button, dateField, fmtDate, fmtDateTime, fmtPeriod, plural,
} from '/js/ui.js';
import { bedCode } from '../common.js';

const KEY = 'jeruy.forecast';
const saved = (() => { try { return JSON.parse(sessionStorage.getItem(KEY) || '{}'); } catch { return {}; } })();
const store = (s) => { try { sessionStorage.setItem(KEY, JSON.stringify(s)); } catch { /* нет */ } };

const TABS = [
  { id: 'date', title: 'Прогноз на дату' },
  { id: 'overview', title: 'Обзор на 30 дней' },
  { id: 'compare', title: 'Сравнение с фактом' },
];

const BATCH_STATUS = { preview: 'предпросмотр', saved: 'сохранена', discarded: 'отменена' };
const STATUS_BADGE = { assigned: 'badge-ok', shortage: 'badge-bad', clarify: 'badge-wait' };

/** «19.01» из YYYY-MM-DD */
const dm = (iso) => { const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || ''); return m ? `${m[3]}.${m[2]}` : ''; };
const people = (n) => `${n} ${plural(n, ['человек', 'человека', 'человек'])}`;

export default {
  async render(root, ctx) {
    const state = {
      tab: TABS.some((t) => t.id === saved.tab) ? saved.tab : 'date',
      date: saved.date || null,
      camp_id: saved.camp_id || '',
      batch_id: saved.batch_id || '',
      camps: [],
      forecast: null,
      overview: null,
      overviewKey: '',
      imports: null,
      compare: null,
      today: null,
    };
    const persist = () => store({ tab: state.tab, date: state.date, camp_id: state.camp_id, batch_id: state.batch_id });

    const tabsHost = el('div');
    const controls = el('div', { class: 'row-end' });
    const body = el('div', { class: 'stack' }, loading());
    mount(root,
      el('div', { class: 'page-head' },
        el('div', { class: 'page-head__text' },
          el('div', { class: 'label-accent' }, 'Планирование'),
          el('h1', { class: 'page-title' }, 'Прогноз'))),
      alertBox('info', 'Прогноз ничего не меняет',
        el('div', null, 'Проживания, закрепления и брони остаются прежними: расчёт выполняется без записи в базу. '
          + 'Спрос оценивается по последним известным заездам и циклу 15/15. Число новых сотрудников до получения списка от отдела кадров неизвестно, поэтому новички в прогноз не входят.')),
      tabsHost,
      el('div', { class: 'panel' }, controls),
      body);

    // ------------------------------------------------ вкладки
    const renderTabs = () => {
      mount(tabsHost, el('div', { class: 'tabs', role: 'tablist' }, TABS.map((t) => el('button', {
        class: 'tab', type: 'button', role: 'tab', 'aria-selected': String(state.tab === t.id),
        onclick: () => { if (state.tab !== t.id) { state.tab = t.id; persist(); show(); } },
      }, t.title))));
    };

    const campSelect = (id) => {
      const sel = el('select', { class: 'select', id },
        el('option', { value: '' }, 'Все лагеря'),
        state.camps.map((c) => el('option', { value: String(c.id), selected: String(c.id) === String(state.camp_id) }, c.name)));
      sel.addEventListener('change', () => { state.camp_id = sel.value; persist(); refresh(); });
      return el('div', { class: 'field', style: { minWidth: '220px' } }, el('label', { for: id }, 'Лагерь'), sel);
    };

    let seq = 0;
    const show = () => { renderTabs(); refresh(); };
    const refresh = () => {
      if (state.tab === 'date') return showDate();
      if (state.tab === 'overview') return showOverview();
      return showCompare();
    };

    // ------------------------------------------------ прогноз на дату (G01–G05)
    const showDate = async (force = false) => {
      const my = ++seq;
      const dateCtl = dateField({ value: state.date, id: 'fc-date', label: 'Дата заезда', onChange: (iso) => { state.date = iso; persist(); showDate(); } });
      mount(controls, dateCtl.node, campSelect('fc-camp'),
        button('Пересчитать', { kind: 'secondary', icon: 'refresh', onClick: () => showDate(true) }));
      if (!state.date) { mount(body, el('div', { class: 'panel' }, empty('Выберите дату', 'Укажите будущую дату заезда.'))); return; }
      const key = `${state.date}|${state.camp_id}`;
      if (!force && state.forecast && state.forecast.key === key) { renderForecast(state.forecast.data); return; }
      mount(body, loading('Строим прогноз…'));
      try {
        const data = await housing.get('/forecast' + qs({ date: state.date, camp_id: state.camp_id }));
        if (my !== seq || !ctx.isCurrent()) return;
        state.forecast = { key, data };
        if (data.today) state.today = data.today;
        renderForecast(data);
      } catch (err) {
        if (my !== seq || !ctx.isCurrent()) return;
        mount(body, errorBox(err, () => showDate(true), 'Прогноз не получен'));
      }
    };

    const openDate = (iso) => { state.date = iso; state.tab = 'date'; persist(); show(); };

    const renderForecast = (d) => {
      const s = d.summary || {};
      const blocks = [];
      const lower = Boolean(s.shortage_is_lower_bound);
      blocks.push(el('div', { class: `fc-summary${s.shortage ? ' is-short' : ''}` },
        el('div', { class: 'label-caps' }, [`Прогноз на ${fmtDate(d.date)}`, d.camp].filter(Boolean).join(' · ')),
        el('div', { class: 'fc-summary__text' }, s.text || '—',
          lower && !/не менее/.test(s.text || '') ? ' (не менее)' : ''),
        el('div', { class: 'row', style: { gap: '8px' } },
          s.by_schedule ? el('span', { class: 'tag tag-accent' }, s.label || 'по графику') : el('span', { class: 'tag' }, 'только подтверждённые данные'),
          s.unique_people ? el('span', { class: 'hint' }, 'Каждый человек учтён один раз') : null)));

      blocks.push(el('div', { class: 'stats' },
        stat('Ожидается', s.expected ?? 0, { caption: 'человек на дату заезда' }),
        stat('Подтверждено', s.confirmed ?? 0, { caption: 'проживания, брони, записи нехватки' }),
        stat('По графику', s.estimated ?? 0, { tone: s.estimated ? 'accent' : undefined, caption: 'оценка по циклу 15/15' }),
        stat('Койка есть', s.assigned ?? 0, { tone: 'ok' }),
        stat('Ожидается нехватка', s.shortage ?? 0, { tone: s.shortage ? 'bad' : undefined, caption: lower ? 'не менее: данные неполные' : 'мест' }),
        stat('Уточнить профиль', s.clarify ?? 0, { tone: s.clarify ? 'accent' : undefined })));

      if (d.replaced_by_confirmed) {
        blocks.push(el('div', { class: 'hint' }, `Подтверждённые данные заменили оценок: ${d.replaced_by_confirmed}.`));
      }
      if (d.arrival_date === false || (d.nearest_arrival_dates && d.nearest_arrival_dates.length)) {
        const near = d.nearest_arrival_dates || [];
        blocks.push(alertBox('info', 'На эту дату массового заезда не ожидается',
          near.length ? el('div', { class: 'row', style: { gap: '6px' } }, 'Ближайшие даты заездов:',
            near.map((iso) => button(fmtDate(iso), { kind: 'secondary', size: 'sm', onClick: () => openDate(iso) }))) : null));
      }

      const inc = incompleteBlock(d.incomplete);
      if (inc) blocks.push(inc);

      const groups = d.groups || [];
      if (!groups.length) {
        blocks.push(el('div', { class: 'panel' }, empty('Заездов не ожидается', 'По известным данным на эту дату никто не приезжает.')));
      } else {
        const byCamp = new Map();
        for (const g of groups) {
          const k = g.camp || 'Лагерь не указан';
          if (!byCamp.has(k)) byCamp.set(k, []);
          byCamp.get(k).push(g);
        }
        for (const [camp, list] of byCamp) {
          const short = list.reduce((n, g) => n + (g.shortage || 0), 0);
          blocks.push(el('section', { class: 'stack-sm' },
            el('div', { class: 'row' },
              el('h2', { class: 'section-title' }, camp),
              short ? el('span', { class: 'badge badge-bad' }, `нехватка ${short}`) : el('span', { class: 'badge badge-ok' }, 'мест хватает')),
            el('div', { class: 'fc-groups' }, list.map(groupCard))));
        }
      }
      if (d.method) blocks.push(el('details', { class: 'adv-details' }, el('summary', null, 'Как считается прогноз'), el('div', { class: 'hint' }, d.method)));
      mount(body, blocks);
    };

    const groupCard = (g) => {
      const ppl = g.people || [];
      const meta = [
        `ожидается ${g.expected ?? 0}`,
        `подтверждено ${g.confirmed ?? 0}`,
        `по графику ${g.estimated ?? 0}`,
        `койка есть: закреплённая ${g.assigned_pinned ?? 0}, свободная ${g.assigned_free ?? 0}`,
      ];
      if (g.clarify) meta.push(`уточнить профиль ${g.clarify}`);
      const det = el('details', { class: 'fc-group__people' },
        el('summary', null, `Кто ожидается: ${people(ppl.length)}`),
        table([
          { title: 'ФИО', render: (p) => el('div', null,
            p.ext_id ? el('a', { href: `#/people/${encodeURIComponent(p.ext_id)}`, style: { fontWeight: 500 } }, p.full_name || p.ext_id) : (p.full_name || '—'),
            el('span', { class: 'cell-sub' }, p.ext_id || '')) },
          { title: 'Откуда известно', render: (p) => el('span', null, p.source_label || p.source || '',
            p.source_detail ? el('span', { class: 'cell-sub' }, p.source_detail) : null) },
          { title: 'Итог', render: (p) => el('span', { class: `badge ${STATUS_BADGE[p.status] || 'badge-neutral'}` }, p.status_label || p.status || '—') },
          { title: 'Койка', render: (p) => bedCode(p.bed_code) },
          { title: 'Причина', render: (p) => p.reason ? el('div', { style: { maxWidth: '360px' } }, p.reason) : el('span', { class: 'faint' }, '—') },
        ], ppl, {
          emptyText: 'Список людей не передан',
          rowClass: (p) => (p.status === 'shortage' ? 'is-error' : p.status === 'clarify' ? 'is-warn' : ''),
        }));
      if (g.shortage) det.open = true;
      return el('article', { class: `fc-group${g.shortage ? ' is-short' : g.clarify ? ' is-warn' : ''}` },
        el('div', { class: 'fc-group__head' },
          el('span', { class: 'fc-group__line' }, g.text || [dm(g.date), g.building, g.shift_label].filter(Boolean).join(' · ')),
          g.by_schedule ? el('span', { class: 'tag tag-accent' }, g.label || 'по графику') : null,
          g.female_floor ? el('span', { class: 'tag tag-yellow' }, 'Женский этаж') : null),
        el('div', { class: 'fc-group__meta' }, meta.join(' · ')),
        det);
    };

    // ------------------------------------------------ обзор горизонта
    const showOverview = async (force = false) => {
      const my = ++seq;
      mount(controls, campSelect('fc-camp-ov'),
        button('Пересчитать', { kind: 'secondary', icon: 'refresh', onClick: () => showOverview(true) }));
      const key = `30|${state.camp_id}`;
      if (!force && state.overview && state.overviewKey === key) { renderOverview(state.overview); return; }
      mount(body, loading('Считаем обзор на 30 дней…'));
      try {
        const data = await housing.get('/forecast/overview' + qs({ days: 30, camp_id: state.camp_id }));
        if (my !== seq || !ctx.isCurrent()) return;
        state.overview = data;
        state.overviewKey = key;
        if (data.today) state.today = data.today;
        renderOverview(data);
      } catch (err) {
        if (my !== seq || !ctx.isCurrent()) return;
        mount(body, errorBox(err, () => showOverview(true), 'Обзор не получен'));
      }
    };

    const renderOverview = (d) => {
      const dates = d.dates || [];
      const withShort = d.dates_with_shortage || dates.filter((x) => x.shortage).map((x) => x.date);
      const blocks = [];
      blocks.push(el('div', { class: 'stats' },
        stat('Период', `${dm(d.date_from)}–${dm(d.date_to)}`, { caption: fmtPeriod(d.date_from, d.date_to) }),
        stat('Дат заездов', dates.length),
        stat('Даты с нехваткой', withShort.length, { tone: withShort.length ? 'bad' : 'ok' }),
        stat('Нехватка мест всего', d.total_shortage ?? 0, { tone: d.total_shortage ? 'bad' : 'ok', caption: 'сумма по датам' })));
      if (withShort.length) {
        blocks.push(alertBox('warn', 'Ожидается нехватка',
          el('ul', null, dates.filter((x) => x.shortage).flatMap((x) => (x.lines && x.lines.length ? x.lines : [x.text]).map((line) =>
            el('li', null, el('a', { href: '#', onclick: (e) => { e.preventDefault(); openDate(x.date); } }, line)))))));
      }
      const inc = incompleteBlock(d.incomplete);
      if (inc) blocks.push(inc);
      blocks.push(el('div', { class: 'hint' }, 'Нажмите на дату, чтобы открыть прогноз на неё с разбивкой по корпусам и сменам.'));
      blocks.push(table([
        { title: 'Дата', render: (x) => el('button', { class: 'fc-date-btn', type: 'button', onclick: () => openDate(x.date) }, fmtDate(x.date)) },
        { title: 'Ожидается', class: 'col-num', render: (x) => String(x.expected ?? 0) },
        { title: 'Подтверждено', class: 'col-num', render: (x) => String(x.confirmed ?? 0) },
        { title: 'По графику', class: 'col-num', render: (x) => String(x.estimated ?? 0) },
        { title: 'Нехватка', class: 'col-num', render: (x) => (x.shortage
          ? el('span', { class: 'badge badge-bad' }, `${x.shortage}${x.shortage_is_lower_bound ? ', не менее' : ''}`)
          : (x.shortage_is_lower_bound ? el('span', { class: 'hint' }, '0, не менее') : '0')) },
        { title: 'Где', render: (x) => ((x.lines && x.lines.length)
          ? el('div', null, x.lines.map((l) => el('div', null, l)))
          : el('span', { class: 'muted' }, x.text || '')) },
        { title: '', render: (x) => (x.by_schedule ? el('span', { class: 'tag tag-accent' }, x.label || 'по графику') : el('span', { class: 'tag' }, 'подтверждено')) },
      ], dates, {
        emptyText: 'В ближайшие 30 дней заездов не ожидается',
        rowClass: (x) => (x.shortage ? 'is-error' : ''),
        onRowClick: (x) => openDate(x.date),
      }));
      mount(body, blocks);
    };

    // ------------------------------------------------ сравнение с фактом (G06)
    const showCompare = async () => {
      const my = ++seq;
      mount(controls, loading('Загружаем список книг…'));
      mount(body);
      if (!state.imports) {
        try {
          const list = await housing.get('/imports');
          if (my !== seq || !ctx.isCurrent()) return;
          state.imports = Array.isArray(list) ? list : (list && list.items) || [];
        } catch (err) {
          if (my !== seq || !ctx.isCurrent()) return;
          mount(controls, errorBox(err, () => { state.imports = null; showCompare(); }, 'Список загрузок не получен'));
          return;
        }
      }
      const list = state.imports;
      if (!list.length) {
        mount(controls, el('div', { class: 'hint' }, 'Загруженных книг пока нет.'));
        mount(body, el('div', { class: 'panel' }, empty('Сравнивать не с чем', 'Загрузите книгу в разделе «Загрузка Excel», затем вернитесь сюда.')));
        return;
      }
      if (state.batch_id && !list.some((b) => String(b.id) === String(state.batch_id))) state.batch_id = '';
      const sel = el('select', { class: 'select', id: 'fc-batch' },
        el('option', { value: '' }, 'Выберите книгу…'),
        list.map((b) => el('option', { value: String(b.id), selected: String(b.id) === String(state.batch_id) },
          `${b.filename || `Загрузка ${b.id}`}${b.rota_date ? ` · вахта ${fmtDate(b.rota_date)}` : ''} · ${BATCH_STATUS[b.status] || b.status || ''}`)));
      sel.addEventListener('change', () => { state.batch_id = sel.value; persist(); state.compare = null; runCompare(); });
      mount(controls,
        el('div', { class: 'field', style: { minWidth: 'min(520px, 100%)' } }, el('label', { for: 'fc-batch' }, 'Загруженная книга'), sel),
        button('Обновить список', { kind: 'ghost', icon: 'refresh', onClick: () => { state.imports = null; showCompare(); } }));
      runCompare();
    };

    const runCompare = async () => {
      const my = ++seq;
      if (!state.batch_id) {
        mount(body, el('div', { class: 'panel' }, empty('Книга не выбрана', 'Выберите загруженную книгу: оценка на дату её вахты будет показана рядом с фактом по списку.')));
        return;
      }
      if (state.compare && String(state.compare.batch && state.compare.batch.id) === String(state.batch_id)) { renderCompare(state.compare); return; }
      mount(body, loading('Строим оценку без этой книги и сравниваем с фактом…'));
      try {
        const data = await housing.get(`/forecast/compare/${encodeURIComponent(state.batch_id)}`);
        if (my !== seq || !ctx.isCurrent()) return;
        state.compare = data;
        renderCompare(data);
      } catch (err) {
        if (my !== seq || !ctx.isCurrent()) return;
        mount(body, errorBox(err, () => { state.compare = null; runCompare(); }, 'Сравнение не получено'));
      }
    };

    const renderCompare = (d) => {
      const b = d.batch || {};
      const est = d.estimate || {};
      const fact = d.fact || {};
      const ppl = d.people || {};
      const blocks = [];
      blocks.push(el('div', { class: 'row' },
        el('h2', { class: 'section-title' }, b.filename || `Загрузка ${b.id}`),
        el('span', { class: 'muted' }, `Вахта ${fmtDate(d.date || b.rota_date)}`),
        el('span', { class: 'tag' }, d.fact_source || '')));
      const estLower = est.incomplete && est.incomplete.complete === false;
      blocks.push(el('div', { class: 'fc-cmp-stats' },
        el('div', { class: 'stack-sm' },
          el('div', { class: 'label-caps' }, 'Оценка до списка'),
          el('div', { class: 'stats' },
            stat('Ожидалось', est.expected ?? 0, { caption: `по графику ${est.estimated ?? 0}` }),
            stat('Нехватка', est.shortage ?? 0, { tone: est.shortage ? 'bad' : undefined, caption: estLower ? 'не менее: данные неполные' : undefined }),
            stat('Уточнить', est.clarify ?? 0))),
        el('div', { class: 'stack-sm' },
          el('div', { class: 'label-caps' }, 'Факт по книге'),
          el('div', { class: 'stats' },
            stat('Заезды', fact.arrivals ?? 0, { caption: `новых сотрудников ${fact.new ?? 0}` }),
            stat('Нехватка', fact.shortage ?? 0, { tone: fact.shortage ? 'bad' : undefined }),
            stat('Уточнить', fact.clarify ?? 0),
            fact.errors ? stat('Строки с ошибками', fact.errors, { tone: 'bad' }) : null))));

      const rows = d.comparison || [];
      const diff = (r) => (r.estimate_expected ?? 0) !== (r.fact_expected ?? 0) || (r.estimate_shortage ?? 0) !== (r.fact_shortage ?? 0);
      blocks.push(el('section', { class: 'stack-sm' },
        el('h3', { class: 'adv-h' }, 'Оценка и факт по группам'),
        table([
          { title: 'Лагерь', render: (r) => r.camp || '—' },
          { title: 'Корпус', render: (r) => el('span', null, r.building || 'не определён', r.female_floor ? el('span', { class: 'cell-sub' }, 'женский этаж') : null) },
          { title: 'Смена', render: (r) => r.shift_label || '—' },
          { title: 'Оценка: ожидалось', class: 'col-num', render: (r) => el('span', null, String(r.estimate_expected ?? 0),
            r.estimate_by_schedule ? el('span', { class: 'cell-sub' }, 'по графику') : null) },
          { title: 'Факт: заезды', class: 'col-num', render: (r) => String(r.fact_expected ?? 0) },
          { title: 'Оценка: нехватка', class: 'col-num', render: (r) => numCell(r.estimate_shortage) },
          { title: 'Факт: нехватка', class: 'col-num', render: (r) => numCell(r.fact_shortage) },
          { title: 'Факт: уточнить', class: 'col-num', render: (r) => String(r.fact_clarify ?? 0) },
        ], rows, { emptyText: 'Групп для сравнения нет', rowClass: (r) => (diff(r) ? 'is-warn' : '') }),
        el('div', { class: 'hint' }, 'Строки с расхождением отмечены слева. Расхождение в числе заездов обычно означает новичков или изменения в графике, которых до списка знать нельзя.')));

      const notIn = ppl.estimated_not_in_book || [];
      const notEst = ppl.in_book_not_estimated || [];
      blocks.push(el('section', { class: 'stack-sm' },
        el('h3', { class: 'adv-h' }, 'Люди'),
        el('dl', { class: 'kv' },
          el('dt', null, 'Совпало с оценкой'), el('dd', null, String(ppl.matched ?? 0)),
          el('dt', null, 'Ожидались, но нет в книге'), el('dd', null, notIn.length ? idsList(notIn) : '0'),
          el('dt', null, 'В книге, но не ожидались'), el('dd', null, notEst.length ? idsList(notEst) : '0'),
          fact.new_people && fact.new_people.length
            ? [el('dt', null, 'Из них новые сотрудники'), el('dd', null, idsList(fact.new_people))] : null)));

      const inc = incompleteBlock(est.incomplete);
      if (inc) blocks.push(inc);
      const notes = d.notes || [];
      if (notes.length) blocks.push(el('div', { class: 'hint' }, el('ul', { class: 'adv-list' }, notes.map((n) => el('li', null, n)))));
      blocks.push(el('div', { class: 'hint' }, 'Сравнение только читает данные: для книги в предпросмотре факт пересчитывается подбором, который не сохраняется.'
        + (b.created_at ? ` Книга загружена ${fmtDateTime(b.created_at)}.` : '')));
      mount(body, blocks);
    };

    // ------------------------------------------------ старт
    try {
      const free = await housing.get('/free');
      state.camps = ((free && free.camps) || []).map((c) => ({ id: c.id, name: c.name }));
      if (free && free.date) state.today = free.date;
    } catch { state.camps = []; }
    if (!ctx.isCurrent()) return;
    if (state.today && state.date && state.date < state.today) state.date = null;
    if (!state.date) {
      // Дата по умолчанию — ближайшая дата ожидаемого заезда после сегодняшней
      try {
        const ov = await housing.get('/forecast/overview' + qs({ days: 30, camp_id: state.camp_id }));
        if (!ctx.isCurrent()) return;
        state.overview = ov;
        state.overviewKey = `30|${state.camp_id}`;
        state.today = ov.today || state.today;
        const next = (ov.dates || []).find((x) => x.date > (ov.today || '') && x.estimated > 0) || (ov.dates || [])[0];
        state.date = next ? next.date : ov.today || null;
      } catch { state.date = state.today; }
      persist();
    }
    show();
  },
};

// ---------------------------------------------------------------- общие блоки

function numCell(n) {
  return n ? el('span', { class: 'badge badge-bad' }, String(n)) : '0';
}

function idsList(ids) {
  return el('span', null, ids.map((id, i) => [i ? ', ' : '', el('a', { href: `#/people/${encodeURIComponent(id)}` }, id)]));
}

/** G04: неполнота данных — сколько людей и почему; нехватка «не менее» */
function incompleteBlock(inc) {
  if (!inc || inc.complete !== false) return null;
  const items = inc.items || [];
  return alertBox('warn', `Данные неполные: ${people(inc.count || 0)} не учтено полностью, нехватка может быть больше (не менее)`,
    inc.note ? el('div', null, inc.note) : null,
    el('div', { class: 'hint' }, [
      inc.no_cycle_date ? `нет исходной даты цикла: ${inc.no_cycle_date}` : '',
      inc.no_profile ? `не определён профиль: ${inc.no_profile}` : '',
    ].filter(Boolean).join(' · ')),
    items.length ? el('ul', null, items.map((it) => el('li', null,
      el('b', { style: { fontWeight: 500 } }, [it.camp, it.shift ? `${String(it.shift).toLowerCase()} смена` : '', people(it.count || (it.people || []).length)].filter(Boolean).join(' · ')),
      it.reason ? ` — ${it.reason}` : '',
      (it.people || []).length ? el('div', { class: 'hint' }, 'Таб. №: ', idsList(it.people)) : null,
      (it.details || []).length ? el('div', { class: 'hint' }, it.details.join('; ')) : null))) : null);
}
