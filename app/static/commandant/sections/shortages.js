// Раздел «Не хватило мест»: K02, N01–N04, подсказка «Что освободить» (N05–N07).
import { housing, qs } from '/js/api.js';
import {
  el, mount, loading, errorBox, alertBox, stat, table, button, toast, icon, fmtPeriod, openModal, withBusy, plural,
} from '/js/ui.js';
import { idLabel, isGuest, pickBedModal, outOfProfileTag, bedCode } from '../common.js';

// В ответе сервера kind — вид записи (shortage | clarify), вид человека — person_kind
const pk = (s) => s.person_kind || (s.kind === 'employee' || s.kind === 'guest' ? s.kind : undefined);

export default {
  async render(root, ctx) {
    // deselected — записи, с которых комендант снял отметку; остальные открытые отмечены по умолчанию
    const state = { list: null, search: '', deselected: new Set() };
    const body = el('div', { class: 'stack' }, loading());
    mount(root,
      el('div', { class: 'page-head' },
        el('div', { class: 'page-head__text' },
          el('div', { class: 'label-accent' }, 'Нехватка'),
          el('h1', { class: 'page-title' }, 'Не хватило мест')),
        button('Обновить', { kind: 'ghost', icon: 'refresh', onClick: () => load() })),
      body);

    const load = async () => {
      mount(body, loading());
      try {
        const data = await housing.get('/shortages' + qs({ status: 'open' }));
        if (!ctx.isCurrent()) return;
        state.list = Array.isArray(data) ? data : (data && data.items) || [];
        const ids = new Set(state.list.map((s) => String(s.id)));
        for (const id of [...state.deselected]) if (!ids.has(id)) state.deselected.delete(id);
        renderList();
      } catch (err) {
        if (!ctx.isCurrent()) return;
        mount(body, errorBox(err, load, 'Список не получен'));
      }
    };

    const selectedIds = () => (state.list || []).map((s) => String(s.id)).filter((id) => !state.deselected.has(id));

    const listHost = el('div');
    const adviceBar = el('div', { class: 'row' });
    const renderList = () => {
      const list = state.list || [];
      const guests = list.filter((s) => isGuest(pk(s), s.ext_id)).length;
      const search = el('input', { class: 'input', type: 'search', placeholder: 'ФИО, табельный номер или ID', value: state.search, 'aria-label': 'Поиск' });
      search.addEventListener('input', () => { state.search = search.value; renderTable(); });
      mount(body,
        el('div', { class: 'stats' },
          stat('Без места', list.length, { tone: list.length ? 'bad' : 'ok' }),
          stat('Сотрудники', list.length - guests),
          stat('Гости', guests)),
        el('div', { class: 'hint' }, 'Автоматического заселения вне профиля нет. Комендант выбирает вариант вручную; до выбора человек остаётся в списке.'),
        el('div', { class: 'row' },
          el('div', { class: 'search-field', style: { width: 'min(360px, 100%)' } }, icon('search', 18), search),
          el('span', { class: 'spacer' }),
          adviceBar),
        listHost);
      renderAdviceBar();
      renderTable();
    };

    const renderAdviceBar = () => {
      const total = (state.list || []).length;
      const n = selectedIds().length;
      mount(adviceBar,
        el('span', { class: 'hint' }, total ? `Отмечено ${n} из ${total}` : ''),
        button('Что освободить', { kind: 'dark', icon: 'bed', disabled: !n, title: n ? undefined : 'Отметьте хотя бы одну запись', onClick: () => openAdvice(selectedIds()) }));
    };

    const renderTable = () => {
      const q = state.search.trim().toLowerCase();
      const rows = (state.list || []).filter((s) => !q
        || String(s.ext_id || '').toLowerCase().includes(q) || String(s.full_name || '').toLowerCase().includes(q));
      const allOn = rows.length > 0 && rows.every((s) => !state.deselected.has(String(s.id)));
      const headBox = el('input', { type: 'checkbox', class: 'adv-check', checked: allOn, 'aria-label': 'Отметить все показанные записи', title: 'Отметить все показанные' });
      headBox.addEventListener('change', () => {
        for (const s of rows) {
          if (headBox.checked) state.deselected.delete(String(s.id)); else state.deselected.add(String(s.id));
        }
        renderTable();
        renderAdviceBar();
      });
      mount(listHost, table([
        { title: headBox, render: (s) => {
          const box = el('input', { type: 'checkbox', class: 'adv-check', checked: !state.deselected.has(String(s.id)), 'aria-label': `Учитывать в подсказке: ${s.full_name || s.ext_id}` });
          box.addEventListener('change', () => {
            if (box.checked) state.deselected.delete(String(s.id)); else state.deselected.add(String(s.id));
            headBox.checked = rows.every((r) => !state.deselected.has(String(r.id)));
            renderAdviceBar();
          });
          return box;
        } },
        { title: 'ФИО', render: (s) => el('div', null,
          el('a', { href: `#/people/${encodeURIComponent(s.ext_id)}`, style: { fontWeight: 500 } }, s.full_name || '—'),
          el('span', { class: 'cell-sub' }, isGuest(pk(s), s.ext_id) ? 'Гость' : 'Сотрудник'),
          s.kind === 'clarify' ? el('span', { class: 'cell-sub' }, el('span', { class: 'badge badge-wait' }, s.kind_label || 'Уточнить профиль')) : null) },
        { title: 'Таб. № / ID', render: (s) => el('span', { class: 'mono-code' }, s.ext_id || '') },
        { title: 'Лагерь, смена', render: (s) => el('span', null, s.camp || '—', s.shift ? el('span', { class: 'cell-sub' }, `${s.shift} смена`) : null) },
        { title: 'Период', render: (s) => el('span', { class: 'nowrap' }, fmtPeriod(s.date_from, s.date_to)) },
        { title: 'Причина (при подборе)', render: (s) => el('div', { style: { maxWidth: '420px' } }, s.reason || el('span', { class: 'faint' }, 'Причина не указана')) },
        { title: '', render: (s) => button('Подобрать', { kind: 'primary', size: 'sm', onClick: () => pick(s) }) },
      ], rows, { emptyText: state.search ? 'Никого не найдено' : 'Все люди из загруженных списков размещены' }));
    };

    const pick = (s) => {
      pickBedModal({
        title: `Подбор койки: ${s.full_name || s.ext_id}`,
        sub: [idLabel(pk(s), s.ext_id), s.camp, s.shift ? `${s.shift} смена` : '', fmtPeriod(s.date_from, s.date_to)].filter(Boolean).join(' · '),
        intro: 'Варианты рассчитаны заново по текущим назначениям: койки, доступные на весь срок, в том числе вне профиля корпуса. Причина в списке — оценка на момент подбора. Перед назначением сервер повторно проверяет правила.',
        load: () => housing.get(`/shortages/${encodeURIComponent(s.id)}/options`),
        confirm: (bed) => housing.post(`/shortages/${encodeURIComponent(s.id)}/assign`, { bed_code: bed }),
        confirmLabel: 'Подтвердить назначение',
        onDone: async (opt) => {
          toast(`${s.full_name || s.ext_id}: назначена койка ${opt.bed_code}${opt.out_of_profile ? ' (вне профиля)' : ''}`, 'ok');
          await load();
        },
      });
    };

    // ------------------------------------------------ подсказка «Что освободить» (N05–N07)
    const openAdvice = (ids) => {
      const closeBtn = button('Закрыть', { kind: 'secondary' });
      const modal = openModal({
        title: 'Что освободить',
        sub: `Записей в расчёте: ${ids.length}`,
        wide: true,
        body: loading('Подбираем вариант размещения…'),
        actions: [closeBtn],
      });
      closeBtn.addEventListener('click', modal.close);
      const run = async () => {
        mount(modal.body, loading('Подбираем вариант размещения…'));
        modal.setActions([closeBtn]);
        try {
          const res = await housing.post('/advice', { shortage_ids: ids.map(Number) });
          showAdvice(modal, res, closeBtn);
        } catch (err) {
          mount(modal.body, errorBox(err, run, 'Подсказка не получена'));
        }
      };
      run();
    };

    const showAdvice = (modal, res, closeBtn) => {
      const moves = res.moves || [];
      const placements = res.placements || [];
      const canApply = res.status === 'ok' && Boolean(res.how_to_apply) && (moves.length + placements.length) > 0;
      const applyHost = el('div');
      mount(modal.body, adviceView(res), applyHost);
      if (!canApply) { modal.setActions([closeBtn]); return; }
      const applyBtn = button('Применить вариант', { kind: 'primary' });
      applyBtn.addEventListener('click', () => confirmApply(modal, res, applyHost, closeBtn));
      modal.setActions([closeBtn, applyBtn]);
    };

    const confirmApply = (modal, res, applyHost, closeBtn) => {
      const moves = res.moves || [];
      const placements = res.placements || [];
      const back = button('Отмена', { kind: 'secondary' });
      const go = button('Подтвердить и применить', { kind: 'primary' });
      mount(applyHost, alertBox('warn', 'Применить вариант',
        el('div', null, `Будут выполнены по порядку: ${moves.length} ${plural(moves.length, ['переселение', 'переселения', 'переселений'])}, затем ${placements.length} ${plural(placements.length, ['назначение', 'назначения', 'назначений'])}. `
          + 'Каждое действие сервер проверяет заново. При первом отказе применение останавливается; уже выполненные действия остаются в силе и видны в журнале.')));
      applyHost.scrollIntoView({ block: 'nearest' });
      back.addEventListener('click', () => { mount(applyHost); modal.setActions([closeBtn, applyBtnAgain()]); });
      const applyBtnAgain = () => {
        const b = button('Применить вариант', { kind: 'primary' });
        b.addEventListener('click', () => confirmApply(modal, res, applyHost, closeBtn));
        return b;
      };
      go.addEventListener('click', () => withBusy(go, async () => {
        back.disabled = true;
        await applyVariant(res, applyHost);
        modal.setActions([closeBtn]);
        await load();
      }));
      modal.setActions([back, go]);
    };

    load();
  },
};

// ---------------------------------------------------------------- применение варианта

function stepsOf(res) {
  const steps = [];
  for (const m of res.moves || []) {
    const bed = m.to_bed || m.bed_code;
    steps.push({
      text: `Переселить ${m.full_name || m.ext_id} с ${m.from_bed} на ${bed}${m.date_from ? `, ${fmtPeriod(m.date_from, m.date_to)}` : ''}`,
      run: () => housing.post(`/stays/${encodeURIComponent(m.stay_id)}/move`, { bed_code: bed, date_from: m.date_from || undefined }),
    });
  }
  for (const p of res.placements || []) {
    steps.push({
      text: `Назначить ${p.full_name || p.ext_id} койку ${p.bed_code}${p.out_of_profile ? ' (вне профиля)' : ''}`,
      run: () => housing.post(`/shortages/${encodeURIComponent(p.shortage_id)}/assign`, { bed_code: p.bed_code }),
    });
  }
  return steps;
}

async function applyVariant(res, host) {
  const steps = stepsOf(res);
  const items = steps.map((s) => el('li', { class: 'is-wait' }, el('span', { class: 'adv-steps__mark' }), el('span', null, s.text)));
  const status = el('div');
  mount(host, el('div', { class: 'stack-sm' },
    el('div', { class: 'label-caps' }, 'Применение варианта'),
    el('ol', { class: 'adv-steps' }, items), status));
  let done = 0;
  for (let i = 0; i < steps.length; i += 1) {
    items[i].className = 'is-run';
    try {
      await steps[i].run();
      items[i].className = 'is-ok';
      done += 1;
    } catch (err) {
      items[i].className = 'is-bad';
      items[i].appendChild(el('div', { class: 'field-error' }, err.message));
      for (let j = i + 1; j < steps.length; j += 1) items[j].className = 'is-skip';
      mount(status, alertBox('error', `Применение остановлено на шаге ${i + 1} из ${steps.length}`,
        el('div', null, `Причина: ${err.message}`),
        el('div', null, done
          ? `Уже применено: ${done} ${plural(done, ['действие', 'действия', 'действий'])} (отмечены выше). Они остаются в силе; при необходимости переселите людей обратно вручную или запросите подсказку заново.`
          : 'Ничего не применено.')));
      toast('Применение варианта остановлено', 'error');
      return false;
    }
  }
  mount(status, alertBox('ok', 'Вариант применён',
    el('div', null, `Выполнено действий: ${done}. Список «Не хватило мест» обновлён, изменения записаны в журнал.`)));
  toast('Вариант применён', 'ok');
  return true;
}

// ---------------------------------------------------------------- вид подсказки

function adviceView(res) {
  const blocks = [];
  const tone = res.status === 'ok' ? (res.beds_to_free ? 'is-warn' : 'is-ok') : 'is-bad';
  blocks.push(el('div', { class: `adv-answer ${tone}` },
    el('div', { class: 'label-caps' }, 'Ответ'),
    el('div', { class: 'adv-answer__text' }, res.message || '—'),
    el('div', { class: 'row', style: { gap: '8px' } },
      el('span', { class: `badge ${res.minimum_proven ? 'badge-ok' : 'badge-wait'}`, 'data-minimum': '' }, res.minimum_label || (
        res.status === 'ok'
          ? (res.minimum_proven ? 'Минимум доказан' : 'Минимум не доказан')
          : res.status === 'infeasible'
            ? (res.minimum_proven ? 'Невозможность доказана' : 'Невозможность не доказана')
            : 'Минимум не доказан')),
      res.status === 'ok' && (res.moves || []).length + (res.placements || []).length
        ? el('span', { class: `badge ${res.verified ? 'badge-ok' : 'badge-bad'}` }, res.verified ? 'Вариант проверен правилами' : 'Вариант не прошёл проверку')
        : null,
      res.max_k ? el('span', { class: 'hint' }, `Перебор до ${res.max_k} ${plural(res.max_k, ['освобождаемой койки', 'освобождаемых коек', 'освобождаемых коек'])} на лагерь`
        + (res.time_limit ? `, бюджет ${String(res.time_limit).replace('.', ',')} с` : '')) : null)));

  blocks.push(el('div', { class: 'hint' },
    'Подсказка ничего не меняет: проживания, закрепления и записи нехватки остаются прежними, пока комендант не примет решение. '
    + 'Считаются разные занятые койки, которые нужно освободить; одна койка не используется дважды на пересекающиеся даты.'));

  const ver = res.verification;
  if (res.status === 'ok' && ver && ver.ok === false) {
    blocks.push(alertBox('error', 'Вариант не прошёл повторную проверку',
      el('ul', null, (ver.problems || []).map((p) => el('li', null, typeof p === 'string' ? p : (p.message || JSON.stringify(p)))))));
  }

  // N07 / не найдено: дефицит по лагерю, смене и периоду
  const deficit = res.deficit || [];
  if (deficit.length) {
    blocks.push(el('section', { class: 'stack-sm' },
      el('h3', { class: 'adv-h' }, 'Где остаётся дефицит'),
      el('ul', { class: 'adv-list' }, deficit.map((d) => el('li', null,
        el('b', { style: { fontWeight: 500 } }, d.text || `${d.camp || ''} · ${d.group || ''} · ${fmtPeriod(d.date_from, d.date_to)} · не хватает ${d.count}`),
        (d.people || []).length ? el('div', { class: 'hint' }, d.people.map((p) => `${p.full_name || ''} (${p.ext_id})`).join(', ')) : null)))));
  }

  const moves = res.moves || [];
  if (moves.length) {
    blocks.push(el('section', { class: 'stack-sm' },
      el('h3', { class: 'adv-h' }, `Шаг 1. Переселить жильцов: ${moves.length}`),
      table([
        { title: '№', class: 'col-num', render: (m, i) => String(i + 1) },
        { title: 'Жилец', render: (m) => el('div', null, el('a', { href: `#/people/${encodeURIComponent(m.ext_id)}`, style: { fontWeight: 500 } }, m.full_name || m.ext_id), el('span', { class: 'cell-sub' }, idLabel(undefined, m.ext_id))) },
        { title: 'Откуда', render: (m) => bedCode(m.from_bed) },
        { title: 'Куда', render: (m) => el('span', null, bedCode(m.to_bed || m.bed_code),
          el('span', { class: 'cell-sub' }, [m.building ? `корпус ${m.building}` : '', m.room_code ? `комната ${m.room_code}` : ''].filter(Boolean).join(', ')),
          m.out_of_profile ? el('span', { class: 'cell-sub' }, outOfProfileTag()) : null) },
        { title: 'Период', render: (m) => el('span', { class: 'nowrap' }, fmtPeriod(m.date_from, m.date_to)) },
      ], moves)));
  }

  const placements = res.placements || [];
  if (placements.length) {
    blocks.push(el('section', { class: 'stack-sm' },
      el('h3', { class: 'adv-h' }, `${moves.length ? 'Шаг 2. ' : ''}Дать койки людям из списка: ${placements.length}`),
      table([
        { title: '№', class: 'col-num', render: (p, i) => String(i + 1) },
        { title: 'Кто', render: (p) => el('div', null, el('a', { href: `#/people/${encodeURIComponent(p.ext_id)}`, style: { fontWeight: 500 } }, p.full_name || p.ext_id), el('span', { class: 'cell-sub' }, idLabel(undefined, p.ext_id))) },
        { title: 'Койка', render: (p) => el('span', null, bedCode(p.bed_code),
          el('span', { class: 'cell-sub' }, [p.camp, p.building ? `корпус ${p.building}` : '', p.room_code ? `комната ${p.room_code}` : ''].filter(Boolean).join(', '))) },
        { title: 'Отметки', render: (p) => el('div', { class: 'row', style: { gap: '6px' } },
          p.out_of_profile ? outOfProfileTag() : null,
          p.freed_bed ? el('span', { class: 'tag' }, 'Освобождаемая койка') : null,
          p.profile_unknown ? el('span', { class: 'badge badge-wait' }, 'Профиль не определён') : null,
          !p.out_of_profile && !p.freed_bed && !p.profile_unknown ? el('span', { class: 'faint' }, '—') : null) },
        { title: 'Период', render: (p) => el('span', { class: 'nowrap' }, fmtPeriod(p.date_from, p.date_to)) },
      ], placements)));
  }

  const freed = res.freed_beds || [];
  if (freed.length) {
    blocks.push(el('div', { class: 'hint' }, 'Освобождаемые койки: ',
      freed.map((f, i) => [i ? '; ' : '', el('b', { style: { fontWeight: 500 } }, f.bed_code),
        (f.residents || []).length ? ` (сейчас: ${f.residents.map((r) => `${r.full_name || r.ext_id}, ${fmtPeriod(r.date_from, r.date_to)}`).join('; ')})` : ''])));
  }

  if (res.status === 'ok' && !moves.length && !placements.length && !(res.requests || []).length) {
    blocks.push(el('div', { class: 'hint' }, 'В выбранном списке нет открытых записей.'));
  }

  // Как считалось — по лагерям
  const camps = res.camps || [];
  if (camps.length) {
    blocks.push(el('details', { class: 'adv-details' },
      el('summary', null, 'Как считалось по лагерям'),
      table([
        { title: 'Лагерь', render: (c) => c.camp || 'Лагерь не указан' },
        { title: 'Записей', class: 'col-num', render: (c) => String(c.requests ?? '') },
        { title: 'Результат', render: (c) => c.status === 'ok'
          ? `освободить ${c.beds_to_free ?? 0}`
          : c.status === 'infeasible' ? 'разместить всех нельзя' : 'не найдено в пределах перебора' },
        { title: 'Минимум', render: (c) => (c.minimum_proven ? 'доказан' : 'не доказан') },
        { title: 'Перебор', render: (c) => el('div', null, (c.levels || []).map((l) => el('div', { class: 'hint' },
          `k = ${l.k}: проверено ${l.sets_checked ?? '—'} из ${l.sets_total ?? '—'} наборов${l.exhaustive ? ', полностью' : ', не полностью'}${l.note ? ` (${l.note})` : ''}`))) },
        { title: 'Без переселений не хватает', class: 'col-num', render: (c) => (c.deficit_without_moves ?? '—') },
      ], camps),
      res.elapsed_ms !== undefined ? el('div', { class: 'hint', style: { marginTop: '8px' } }, `Время расчёта: ${(res.elapsed_ms / 1000).toFixed(1).replace('.', ',')} с.`) : null));
  }
  return el('div', { class: 'stack' }, blocks);
}
