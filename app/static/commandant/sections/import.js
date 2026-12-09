// Раздел «Загрузка Excel»: X01–X19, K01–K06, K14, B11, A02.
import { housing, api, ApiError } from '/js/api.js';
import {
  el, mount, icon, button, withBusy, loading, empty, errorBox, alertBox, stat, table, toast,
  fmtDate, fmtDateTime, fmtPeriod,
} from '/js/ui.js';
import { statusBadge, methodText, outOfProfileTag, bedCode, profileControl } from '../common.js';

// Последний открытый результат — чтобы не терять его при переходах между разделами
const cache = { id: null, view: null, fileName: '', saveResult: null };

const BATCH_STATUS = {
  preview: { label: 'Предпросмотр, не сохранено', cls: 'badge-wait' },
  saved: { label: 'Назначения сохранены', cls: 'badge-ok' },
  discarded: { label: 'Отменено', cls: 'badge-neutral' },
};

const TABS = [
  { id: 'arrivals', title: 'Приезжают' },
  { id: 'departures', title: 'Уезжают' },
  { id: 'guests', title: 'Гости' },
  { id: 'errors', title: 'Ошибки' },
];

const FILTERS = [
  { id: 'all', title: 'Все' },
  { id: 'assigned', title: 'Назначено' },
  { id: 'shortage', title: 'Не хватило мест' },
  { id: 'clarify', title: 'Уточнить профиль' },
  { id: 'issues', title: 'С ошибками' },
  { id: 'pending', title: 'Ожидают подбора' },
];

export default {
  async render(root, ctx) {
    const state = {
      tab: 'arrivals',
      filter: 'all',
      search: '',
      view: null,
      saveResult: null, // {ok, message, audit}
      history: null,
      historyError: null,
      uploadError: null,
      uploading: false,
    };
    const batchId = ctx.params[0] ? String(ctx.params[0]) : null;

    // ------------------------------------------------ каркас
    const head = el('div', { class: 'page-head' },
      el('div', { class: 'page-head__text' },
        el('div', { class: 'label-accent' }, 'Кадровые списки'),
        el('h1', { class: 'page-title' }, 'Загрузка Excel')));
    const uploaderHost = el('div');
    const resultHost = el('div', { class: 'stack' });
    const historyHost = el('section', { class: 'stack-sm' });
    mount(root, head, uploaderHost, resultHost, historyHost);

    // ------------------------------------------------ загрузка файла (X01)
    const fileInput = el('input', { type: 'file', accept: '.xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', id: 'xlsx-input' });
    const fileTitle = el('div', { class: 'uploader__title' });
    const fileSub = el('div', { class: 'hint' });
    const pickBtn = el('label', { class: 'btn btn-primary', for: 'xlsx-input', tabindex: '0', role: 'button' }, icon('upload', 18), 'Загрузить Excel');
    pickBtn.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fileInput.click(); } });
    const uploadStatus = el('div');
    const uploader = el('div', { class: 'uploader' },
      el('div', { class: 'uploader__icon' }, icon('file', 22)),
      el('div', { class: 'uploader__text' }, fileTitle, fileSub),
      pickBtn, fileInput);
    mount(uploaderHost, el('div', { class: 'stack-sm' }, uploader, uploadStatus));

    const renderUploader = () => {
      const name = cache.fileName || (state.view && state.view.batch && state.view.batch.filename) || '';
      uploader.classList.toggle('is-filled', Boolean(name));
      fileTitle.textContent = name ? `Файл: ${name}` : 'Файл не выбран';
      fileSub.textContent = state.uploading
        ? 'Файл загружается и разбирается…'
        : 'Книга .xlsx от отдела кадров с листами «Заезд» и «Выезд». Подбор ничего не сохраняет до нажатия «Сохранить назначения».';
      pickBtn.classList.toggle('is-loading', state.uploading);
      if (state.uploadError) mount(uploadStatus, errorBox(state.uploadError, null, 'Файл не загружен'));
      else mount(uploadStatus);
    };

    const upload = async (file) => {
      if (!file) return;
      cache.fileName = file.name; // имя видно сразу после выбора
      state.uploadError = null;
      if (!/\.xlsx$/i.test(file.name)) {
        state.uploadError = new Error('Нужен файл Excel в формате .xlsx');
        renderUploader();
        return;
      }
      state.uploading = true;
      renderUploader();
      const form = new FormData();
      form.append('file', file, file.name);
      try {
        const view = await housing.upload('/imports', form);
        if (!view || !view.batch) throw new ApiError(500, 'Сервер вернул неполный ответ', view);
        cache.id = String(view.batch.id);
        cache.view = view;
        cache.saveResult = null;
        state.uploading = false;
        toast(`Книга «${file.name}» разобрана`, 'ok');
        if (ctx.params[0] === cache.id) ctx.navigate(`#/import/${cache.id}`);
        else window.location.hash = `#/import/${cache.id}`;
      } catch (err) {
        state.uploading = false;
        state.uploadError = err;
        renderUploader();
      } finally {
        fileInput.value = '';
      }
    };
    fileInput.addEventListener('change', () => upload(fileInput.files && fileInput.files[0]));
    // перетаскивание файла
    uploader.addEventListener('dragover', (e) => { e.preventDefault(); uploader.classList.add('is-drag'); });
    uploader.addEventListener('dragleave', () => uploader.classList.remove('is-drag'));
    uploader.addEventListener('drop', (e) => {
      e.preventDefault();
      uploader.classList.remove('is-drag');
      const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      upload(f);
    });

    // ------------------------------------------------ история загрузок
    const loadHistory = async () => {
      mount(historyHost, el('h2', { class: 'section-title' }, 'Прошлые загрузки'), loading());
      try {
        const list = await housing.get('/imports');
        state.history = Array.isArray(list) ? list : (list && list.items) || [];
        state.historyError = null;
      } catch (err) {
        state.history = null;
        state.historyError = err;
      }
      renderHistory();
    };

    const renderHistory = () => {
      const title = el('div', { class: 'row' }, el('h2', { class: 'section-title' }, 'Прошлые загрузки'), el('span', { class: 'spacer' }),
        button('Обновить', { kind: 'ghost', size: 'sm', icon: 'refresh', onClick: loadHistory }));
      if (state.historyError) { mount(historyHost, title, errorBox(state.historyError, loadHistory, 'Список загрузок не получен')); return; }
      const list = state.history || [];
      const currentId = state.view && state.view.batch ? String(state.view.batch.id) : null;
      mount(historyHost, title, table([
        { title: 'Файл', render: (b) => el('span', null, el('b', null, b.filename || `Загрузка ${b.id}`)) },
        { title: 'Вахта', render: (b) => fmtDate(b.rota_date) || '—' },
        { title: 'Загружено', render: (b) => fmtDateTime(b.created_at) },
        { title: 'Статус', render: (b) => batchBadge(b.status) },
        { title: 'Приезжают', class: 'col-num', render: (b) => cnt(b, 'arrivals') },
        { title: 'Назначено', class: 'col-num', render: (b) => cnt(b, 'assigned') },
        { title: 'Нехватка', class: 'col-num', render: (b) => cnt(b, 'shortage') },
        { title: 'Уточнить', class: 'col-num', render: (b) => cnt(b, 'clarify') },
        { title: 'Ошибки', class: 'col-num', render: (b) => cnt(b, 'errors') },
        { title: '', render: (b) => String(b.id) === currentId
          ? el('span', { class: 'tag' }, 'Открыта')
          : el('a', { class: 'btn btn-secondary btn-sm', href: `#/import/${encodeURIComponent(b.id)}` }, 'Открыть') },
      ], list, {
        emptyText: 'Загрузок пока нет',
        rowClass: (b) => (String(b.id) === currentId ? 'is-focus' : ''),
        onRowClick: (b) => { window.location.hash = `#/import/${encodeURIComponent(b.id)}`; },
      }));
    };

    // ------------------------------------------------ результат разбора
    const renderResult = () => {
      const v = state.view;
      if (!v) {
        mount(resultHost, el('div', { class: 'panel' }, empty('Книга не выбрана', 'Загрузите Excel или откройте одну из прошлых загрузок.')));
        return;
      }
      const b = v.batch || {};
      const counts = computeCounts(v);
      const blocks = [];

      // Шапка книги
      blocks.push(el('div', { class: 'row' },
        el('h2', { class: 'section-title' }, b.filename || `Загрузка ${b.id}`),
        batchBadge(b.status),
        b.rota_date ? el('span', { class: 'muted' }, `Вахта с ${fmtDate(b.rota_date)}`) : null));

      // X05: ошибки листов
      const sheetErrors = b.sheet_errors || [];
      if (sheetErrors.length) {
        blocks.push(alertBox('error', 'Ошибки книги',
          el('ul', null, sheetErrors.map((s) => el('li', null, s.sheet ? `Лист «${s.sheet}»: ${s.message}` : s.message)))));
      }

      // Сводка
      const go = (tab, filter) => () => { state.tab = tab; state.filter = filter; renderResult(); };
      blocks.push(el('div', { class: 'stats' },
        stat('Приезжают', counts.arrivals, { onClick: go('arrivals', 'all') }),
        stat('Уезжают', counts.departures, { onClick: go('departures', 'all') }),
        stat('Гости', counts.guests, { onClick: go('guests', 'all'), caption: counts.guestsAssigned !== null ? `размещено ${counts.guestsAssigned}, нехватка ${counts.guestsShortage}` : undefined }),
        stat('Назначено', counts.assigned, { tone: 'ok', onClick: go('arrivals', 'assigned') }),
        stat('Не хватило мест', counts.shortage, { tone: counts.shortage ? 'bad' : undefined, onClick: go('arrivals', 'shortage') }),
        stat('Уточнить профиль', counts.clarify, { tone: counts.clarify ? 'accent' : undefined, onClick: go('arrivals', 'clarify') }),
        stat('Строки с ошибками', counts.errors, { tone: counts.errors ? 'bad' : undefined, onClick: go('errors', 'all') })));

      // Действия
      const allocBtn = button('Подобрать койки', { kind: 'primary', icon: 'bed' });
      const saveBtn = button('Сохранить назначения', { kind: 'dark' });
      const csvBtn = button('Выгрузить CSV', { kind: 'secondary', icon: 'download' });
      allocBtn.addEventListener('click', () => withBusy(allocBtn, allocate));
      saveBtn.addEventListener('click', () => withBusy(saveBtn, save));
      csvBtn.addEventListener('click', () => withBusy(csvBtn, exportCsv));
      const hasRows = counts.arrivals + counts.guests + counts.departures > 0;
      if (!hasRows) { allocBtn.disabled = true; saveBtn.disabled = true; }
      blocks.push(el('div', { class: 'stack-sm' },
        el('div', { class: 'row' }, allocBtn, saveBtn, csvBtn),
        el('div', { class: 'hint' }, b.status === 'saved'
          ? 'Назначения этой книги сохранены. Повторное сохранение не создаёт второе проживание на ту же вахту.'
          : '«Подобрать койки» только рассчитывает план. Жильцы комнат меняются после «Сохранить назначения».')));

      // Аудит (A02) — результат сохранения или сохранённый отчёт
      const sr = state.saveResult;
      if (sr && !sr.ok) {
        blocks.push(alertBox('error', 'Сохранение заблокировано', el('div', null, sr.message)));
      } else if (sr && sr.ok) {
        blocks.push(alertBox('ok', 'Назначения сохранены', el('div', null, sr.message)));
      }
      const audit = (sr && sr.audit) || v.audit;
      if (audit) blocks.push(auditBlock(audit));

      // Вкладки
      const tabCounts = { arrivals: (v.arrivals || []).length, departures: (v.departures || []).length, guests: (v.guests || []).length, errors: (v.errors || []).length };
      const tabs = el('div', { class: 'tabs', role: 'tablist' }, TABS.map((t) => {
        const c = el('span', { class: `count${t.id === 'errors' && tabCounts.errors ? ' is-bad' : ''}` }, String(tabCounts[t.id] ?? 0));
        return el('button', {
          class: 'tab', type: 'button', role: 'tab', 'aria-selected': String(state.tab === t.id),
          onclick: () => { state.tab = t.id; state.filter = 'all'; renderResult(); },
        }, t.title, c);
      }));
      blocks.push(el('div', { class: 'stack-sm' }, tabs, tabBody(v)));

      mount(resultHost, blocks);
    };

    const tabBody = (v) => {
      if (state.tab === 'errors') return errorsTable(v.errors || []);
      const rows = v[state.tab] || [];
      const searchInput = el('input', { class: 'input', type: 'search', placeholder: 'ФИО, табельный номер или ID', value: state.search, 'aria-label': 'Поиск по списку' });
      searchInput.addEventListener('input', () => {
        state.search = searchInput.value;
        mount(listHost, rowsTable(filterRows(rows), state.tab));
      });
      const filters = state.tab === 'departures' ? [] : FILTERS;
      const pills = el('div', { class: 'pills', role: 'group', 'aria-label': 'Фильтр по статусу' }, filters.map((f) => el('button', {
        class: 'pill', type: 'button', 'aria-pressed': String(state.filter === f.id),
        onclick: () => { state.filter = f.id; renderResult(); },
      }, f.title)));
      const listHost = el('div', null, rowsTable(filterRows(rows), state.tab));
      return el('div', { class: 'stack-sm' },
        el('div', { class: 'row' }, el('div', { class: 'search-field', style: { width: 'min(360px, 100%)' } }, icon('search', 18), searchInput), pills),
        listHost);
    };

    const filterRows = (rows) => {
      const q = state.search.trim().toLowerCase();
      return rows.filter((r) => {
        if (state.filter === 'issues') { if (!(r.errors && r.errors.length) && !(r.warnings && r.warnings.length)) return false; }
        else if (state.filter !== 'all' && r.status !== state.filter) return false;
        if (!q) return true;
        return String(r.ext_id || '').toLowerCase().includes(q) || String(r.full_name || '').toLowerCase().includes(q)
          || String(r.bed_code || '').toLowerCase().includes(q);
      });
    };

    const rowsTable = (rows, tab) => {
      const q = state.search.trim().toLowerCase();
      const cols = [
        { title: 'Стр.', class: 'col-num', render: (r) => r.row_no ?? '' },
        { title: tab === 'guests' ? 'ID' : 'Таб. №', render: (r) => el('span', null,
          el('span', { class: 'mono-code' }, r.ext_id || el('span', { class: 'faint' }, 'нет')),
          r.is_new ? el('span', { class: 'cell-sub' }, el('span', { class: 'tag tag-yellow' }, 'Новичок')) : null) },
        { title: 'ФИО', render: (r) => el('div', { style: { minWidth: '220px' } },
          el('b', { style: { fontWeight: 500 } }, r.full_name || '—'),
          (r.department || r.position) ? el('span', { class: 'cell-sub' }, [r.department, r.position].filter(Boolean).join(' · ')) : null,
          r.note ? el('span', { class: 'cell-sub' }, r.note) : null,
          issuesList(r)) },
        { title: 'Смена, лагерь', render: (r) => el('span', null, r.shift || '—', el('span', { class: 'cell-sub' }, [r.camp, r.gender ? `пол ${r.gender}` : ''].filter(Boolean).join(' · '))) },
        { title: tab === 'departures' ? 'Проживание' : 'Период', render: (r) => el('span', { class: 'nowrap' }, fmtPeriod(r.date_from, r.date_to)) },
        { title: 'Статус', render: (r) => statusBadge(r.status, r.status_label) },
        { title: 'Койка', render: (r) => el('span', null, bedCode(r.bed_code),
          r.out_of_profile ? el('span', { class: 'cell-sub' }, outOfProfileTag()) : null) },
      ];
      if (tab !== 'departures') cols.push({ title: 'Способ', render: (r) => methodText(r.method, r.method_label) || el('span', { class: 'faint' }, '—') });
      cols.push({ title: tab === 'departures' ? 'Примечание' : 'Причина', render: (r) => reasonCell(r) });
      return table(cols, rows, {
        emptyText: state.search || state.filter !== 'all' ? 'Нет строк по условию отбора' : 'Список пуст',
        rowClass: (r) => {
          const cls = [];
          if ((r.errors || []).some((e) => e.blocking !== false)) cls.push('is-error');
          else if ((r.warnings || []).length || (r.errors || []).length) cls.push('is-warn');
          if (q && String(r.ext_id || '').toLowerCase() === q) cls.push('is-focus');
          return cls.join(' ');
        },
      });
    };

    const reasonCell = (r) => {
      const parts = [];
      if (r.reason) parts.push(el('div', { style: { maxWidth: '360px' } }, r.reason));
      if (r.status === 'clarify' && r.ext_id && state.view.batch.status !== 'saved') {
        parts.push(el('div', { style: { marginTop: '8px' } },
          el('div', { class: 'hint', style: { marginBottom: '4px' } }, 'Корпус профиля:'),
          profileControl({
            extId: r.ext_id, camp: r.camp, compact: true,
            onDone: async (building) => {
              toast(`Профиль № ${r.ext_id}: корпус ${building}. Выполняется повторный подбор.`, 'ok');
              await allocate();
            },
          })));
      } else if (r.status === 'clarify' && r.ext_id) {
        parts.push(el('div', { style: { marginTop: '8px' } },
          el('a', { href: `#/people/${encodeURIComponent(r.ext_id)}` }, 'Открыть карточку')));
      }
      return parts.length ? el('div', null, parts) : el('span', { class: 'faint' }, '—');
    };

    // ------------------------------------------------ действия
    const allocate = async () => {
      const id = state.view.batch.id;
      try {
        const view = await housing.post(`/imports/${encodeURIComponent(id)}/allocate`);
        if (!view || !view.batch) throw new ApiError(500, 'Сервер вернул неполный ответ', view);
        setView(view);
        state.saveResult = null;
        cache.saveResult = null;
        const c = computeCounts(view);
        toast(`Подбор выполнен: назначено ${c.assigned}, не хватило мест ${c.shortage}, уточнить профиль ${c.clarify}.`, 'ok');
        renderResult();
      } catch (err) {
        toast(`Подбор не выполнен. ${err.message}`, 'error');
      }
    };

    const save = async () => {
      const id = state.view.batch.id;
      try {
        const res = await housing.post(`/imports/${encodeURIComponent(id)}/save`);
        if (res && res.batch) setView(res);
        const audit = (res && res.audit) || (state.view && state.view.audit) || null;
        const c = computeCounts(state.view);
        state.saveResult = { ok: true, audit, message: `Назначено ${c.assigned}, не хватило мест ${c.shortage}, уточнить профиль ${c.clarify}. Аудит пройден.` };
        cache.saveResult = state.saveResult;
        toast('Назначения сохранены', 'ok');
        loadHistory();
      } catch (err) {
        if (err.status === 409) {
          const body = err.body || {};
          const audit = body.audit || (body.detail && typeof body.detail === 'object' ? body.detail.audit : null);
          state.saveResult = { ok: false, audit, message: err.message };
          cache.saveResult = state.saveResult;
        } else {
          toast(`Назначения не сохранены. ${err.message}`, 'error');
          return;
        }
      }
      renderResult();
    };

    const exportCsv = async () => {
      const b = state.view.batch;
      try {
        const res = await api(`/api/housing/imports/${encodeURIComponent(b.id)}/export.csv`, { raw: true });
        const blob = await res.blob();
        let name = '';
        const cd = res.headers.get('content-disposition') || '';
        const m = /filename\*=UTF-8''([^;]+)|filename="?([^";]+)"?/i.exec(cd);
        if (m) { try { name = decodeURIComponent(m[1] || m[2]); } catch { name = m[1] || m[2]; } }
        if (!name) name = `${String(b.filename || 'загрузка').replace(/\.xlsx$/i, '')}_назначения.csv`;
        const url = URL.createObjectURL(blob);
        const a = el('a', { href: url, download: name });
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 2000);
      } catch (err) {
        toast(`CSV не выгружен. ${err.message}`, 'error');
      }
    };

    const setView = (view) => {
      state.view = view;
      cache.id = String(view.batch.id);
      cache.view = view;
    };

    // ------------------------------------------------ старт
    renderUploader();
    loadHistory();
    if (!batchId) {
      if (cache.view) { window.location.replace(`#/import/${cache.id}`); return; }
      renderResult();
      return;
    }
    if (cache.view && cache.id === batchId) {
      state.view = cache.view;
      state.saveResult = cache.saveResult;
      renderUploader();
      renderResult();
      return;
    }
    mount(resultHost, loading('Открываем загрузку…'));
    try {
      const view = await housing.get(`/imports/${encodeURIComponent(batchId)}`);
      if (!ctx.isCurrent()) return;
      if (!view || !view.batch) throw new ApiError(500, 'Сервер вернул неполный ответ', view);
      setView(view);
      cache.fileName = view.batch.filename || '';
      cache.saveResult = null;
      renderUploader();
      renderResult();
    } catch (err) {
      if (!ctx.isCurrent()) return;
      mount(resultHost, errorBox(err, () => ctx.navigate(`#/import/${batchId}`), 'Загрузка не открылась'));
    }
  },
};

// ---------------------------------------------------------------- вспомогательное

function batchBadge(status) {
  const s = BATCH_STATUS[status] || { label: status || '—', cls: 'badge-neutral' };
  return el('span', { class: `badge ${s.cls}` }, s.label);
}

function cnt(b, key) {
  const v = b && b.counts ? b.counts[key] : undefined;
  return v === undefined || v === null ? '—' : String(v);
}

function computeCounts(v) {
  const c = (v.batch && v.batch.counts) || {};
  const arr = v.arrivals || [], dep = v.departures || [], gst = v.guests || [];
  const by = (s) => arr.filter((r) => r.status === s).length;
  const pick = (k, fallback) => (typeof c[k] === 'number' ? c[k] : fallback);
  return {
    arrivals: pick('arrivals', arr.length),
    departures: pick('departures', dep.length),
    guests: typeof c.guests === 'number' ? c.guests : gst.length,
    guestsAssigned: typeof c.guests_assigned === 'number' ? c.guests_assigned : (gst.length ? gst.filter((r) => r.status === 'assigned').length : null),
    guestsShortage: typeof c.guests_shortage === 'number' ? c.guests_shortage : gst.filter((r) => r.status === 'shortage').length,
    errors: pick('errors', arr.concat(dep).filter((r) => (r.errors || []).some((e) => e.blocking !== false)).length),
    assigned: pick('assigned', by('assigned')),
    shortage: pick('shortage', by('shortage')),
    clarify: pick('clarify', by('clarify')),
  };
}

function issuesList(r) {
  const errs = r.errors || [];
  const warns = r.warnings || [];
  if (!errs.length && !warns.length) return null;
  return el('ul', { class: 'issues' },
    errs.map((e) => el('li', { class: e.blocking === false ? 'is-warn' : 'is-error' },
      e.field ? `Поле «${e.field}»: ${e.message}` : e.message)),
    warns.map((w) => el('li', { class: 'is-warn' },
      w.message + (w.rows && w.rows.length ? ` (строки ${w.rows.join(', ')})` : ''))));
}

function errorsTable(errors) {
  return table([
    { title: 'Лист', render: (e) => e.sheet || '' },
    { title: 'Строка', class: 'col-num', render: (e) => e.row_no ?? '' },
    { title: 'Поле', render: (e) => e.field ? `«${e.field}»` : '—' },
    { title: 'Ошибка', render: (e) => e.message || '' },
    { title: 'Обработка', render: (e) => e.blocking === false
      ? el('span', { class: 'badge badge-wait' }, 'Предупреждение')
      : el('span', { class: 'badge badge-bad' }, 'Строка не обрабатывается') },
  ], errors, { emptyText: 'Ошибок в строках нет', rowClass: (e) => (e.blocking === false ? 'is-warn' : 'is-error') });
}

function nViol(c) {
  return typeof c.count === 'number' ? c.count : (c.violations || []).length;
}

function auditBlock(audit) {
  const checks = audit.checks || [];
  const bad = checks.filter((c) => !c.ok);
  const total = typeof audit.total === 'number' ? audit.total : checks.reduce((s, c) => s + nViol(c), 0);
  const head = el('div', { class: 'card__head' },
    el('div', { class: 'stack-sm', style: { gap: '4px' } },
      el('div', { class: 'label-accent' }, 'Аудит плана'),
      el('h2', { class: 'section-title' }, audit.ok !== false && bad.length === 0
        ? `Проверок: ${checks.length}. Нарушений нет`
        : `Нарушений: ${total} в ${bad.length} из ${checks.length} проверок`)),
    el('span', { class: `badge ${audit.ok !== false && bad.length === 0 ? 'badge-ok' : 'badge-bad'}` },
      audit.ok !== false && bad.length === 0 ? 'Норма' : 'Сохранение блокируется'));
  const list = el('div', { class: 'audit-list' }, checks.map((c) => {
    const v = c.violations || [];
    const n = nViol(c);
    const item = el('details', { class: `audit-item${c.ok ? '' : ' is-bad'}` },
      el('summary', null,
        el('span', { class: 'audit-item__rule' }, c.rule ?? ''),
        el('span', { class: 'audit-item__title' }, c.title || ''),
        el('span', { class: 'audit-item__n' }, `нарушений: ${n}`),
        el('span', { class: `badge ${c.ok ? 'badge-ok' : 'badge-bad'}` }, c.ok ? 'Норма' : 'Нарушение')),
      v.length ? table([
        { title: 'Правило', render: (x) => x.rule ?? c.rule ?? '' },
        { title: 'Кто', render: (x) => x.who || '' },
        { title: 'Койка', render: (x) => bedCode(x.bed) },
        { title: 'Дата', render: (x) => fmtDate(x.date) },
        { title: 'Описание', render: (x) => x.message || '' },
      ], v) : el('div', { class: 'hint', style: { padding: '0 16px 12px' } }, 'Нарушений нет'));
    if (!c.ok) item.open = true;
    return item;
  }));
  return el('section', { class: 'card' }, head, checks.length ? list : el('div', { class: 'hint' }, 'Сервер не вернул результаты проверок'));
}
