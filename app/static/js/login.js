// Экран входа и выбора роли.
import { api, ApiError } from './api.js';
import { el, mount } from './ui.js';

const TARGET = { commandant: '/commandant/', worker: '/m/', instructor: '/m/' };
const ROLE_NAME = { commandant: 'Комендант', worker: 'Вахтовик', instructor: 'Инструктор' };

const form = document.getElementById('login-form');
const errorNode = document.getElementById('login-error');
const submit = document.getElementById('login-submit');
const extInput = document.getElementById('ext-id');
const instrSelect = document.getElementById('instructor');
const instrText = document.getElementById('instructor-text');
const instrHint = document.getElementById('instructor-hint');
const roleButtons = [...document.querySelectorAll('.role')];

let role = 'commandant';
let instructorsLoaded = false;
let useInstructorText = false;

function setRole(next, focus = true) {
  role = next;
  for (const b of roleButtons) b.setAttribute('aria-checked', String(b.dataset.role === role));
  for (const f of form.querySelectorAll('[data-for]')) f.hidden = f.dataset.for !== role;
  showError('');
  if (role === 'instructor' && !instructorsLoaded) loadInstructors();
  if (focus) {
    if (role === 'worker') extInput.focus();
    if (role === 'instructor') (useInstructorText ? instrText : instrSelect).focus();
  }
  try { sessionStorage.setItem('jeruy.role', role); } catch { /* недоступно */ }
}

function showError(text) {
  errorNode.textContent = text;
  errorNode.hidden = !text;
}

async function loadInstructors() {
  instructorsLoaded = true;
  instrSelect.disabled = true;
  try {
    const data = await api('/api/login-options');
    const list = (data && data.instructors) || [];
    if (list.length === 0) throw new Error('пустой список');
    mount(instrSelect,
      el('option', { value: '' }, 'Выберите ФИО'),
      list.map((n) => el('option', { value: n }, n)));
    instrSelect.disabled = false;
  } catch (e) {
    // Список недоступен — даём ввести ФИО вручную
    useInstructorText = true;
    instrSelect.hidden = true;
    instrText.hidden = false;
    instrHint.hidden = false;
    instrHint.textContent = 'Список инструкторов не загрузился. Введите ФИО так, как в расписании.';
  }
}

roleButtons.forEach((b, i) => {
  b.addEventListener('click', () => setRole(b.dataset.role));
  b.addEventListener('keydown', (e) => {
    if (e.key !== 'ArrowRight' && e.key !== 'ArrowDown' && e.key !== 'ArrowLeft' && e.key !== 'ArrowUp') return;
    e.preventDefault();
    const d = e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 1 : -1;
    const n = roleButtons[(i + d + roleButtons.length) % roleButtons.length];
    n.focus();
    setRole(n.dataset.role, false);
  });
});

form.addEventListener('submit', async (e) => {
  e.preventDefault();
  showError('');
  let login = '';
  if (role === 'worker') {
    login = extInput.value.trim();
    if (!login) { showError('Введите табельный номер'); extInput.focus(); return; }
  } else if (role === 'instructor') {
    login = (useInstructorText ? instrText.value : instrSelect.value).trim();
    if (!login) { showError('Выберите инструктора'); return; }
  }
  submit.classList.add('is-loading');
  submit.disabled = true;
  try {
    const res = await api('/api/login', { method: 'POST', json: { role, login } });
    // Токен этой вкладки: вахтовик и инструктор в двух окнах одного браузера не вытесняют друг друга (cookie общая).
    try {
      if (res && res.token && role !== 'commandant') sessionStorage.setItem('jeruy.token', res.token);
      else sessionStorage.removeItem('jeruy.token');
    } catch { /* недоступно */ }
    window.location.href = TARGET[role];
  } catch (err) {
    showError(err instanceof ApiError ? err.message : 'Не удалось войти');
    submit.classList.remove('is-loading');
    submit.disabled = false;
  }
});

// Уже вошли — предложить продолжить
(async () => {
  try {
    const me = await api('/api/me');
    if (me && TARGET[me.role]) {
      const note = document.getElementById('session-note');
      mount(note, el('div', { class: 'alert alert-warn' },
        el('div', { class: 'alert__body' },
          el('div', null, 'Вы уже вошли: ', el('b', null, me.name || ROLE_NAME[me.role]), ` (${ROLE_NAME[me.role].toLowerCase()}).`),
          el('div', { class: 'row', style: { marginTop: '6px' } },
            el('a', { class: 'btn btn-dark btn-sm', href: TARGET[me.role] }, 'Продолжить'),
            el('button', { class: 'btn btn-ghost btn-sm', type: 'button', onclick: async () => {
              try { await api('/api/logout', { method: 'POST' }); } catch { /* не важно */ }
              try { sessionStorage.removeItem('jeruy.token'); } catch { /* нет */ }
              note.hidden = true;
            } }, 'Сменить пользователя')))));
      note.hidden = false;
    }
  } catch { /* не вошли — это нормально */ }
})();

// ---------------------------------------------------------------- время показа
const clockBox = document.getElementById('clock-box');
const clockLabel = document.getElementById('clock-label');
const clockForm = document.getElementById('clock-form');
const clockInput = document.getElementById('clock-input');
const clockHint = document.getElementById('clock-hint');
const clockError = document.getElementById('clock-error');
const CLOCK_HINT = clockHint.textContent;

function ruMoment(s) {
  if (!s) return '';
  const [d, t] = s.split('T');
  const [y, m, dd] = d.split('-');
  return `${dd}.${m}.${y} ${(t || '').slice(0, 5)}`;
}

function showClock(c) {
  clockError.hidden = true;
  const when = ruMoment(c.now);
  if (c.source === 'show') clockLabel.textContent = `Время показа: ${when}`;
  else if (c.source === 'env') clockLabel.textContent = `Время задано при запуске: ${when}`;
  else clockLabel.textContent = `Время: ${when} (часы сервера)`;
  clockInput.value = (c.show || c.now || '').slice(0, 16);
  if (c.min) clockInput.min = c.min.slice(0, 16);
  clockHint.textContent = c.source === 'env'
    ? 'Сервер запущен с JERUY_TODAY или JERUY_NOW — они важнее времени показа. Чтобы время показа действовало, перезапустите сервер без этих переменных.'
    : CLOCK_HINT;
}

async function loadClock() {
  try { showClock(await api('/api/clock')); } catch { clockLabel.textContent = 'Время показа недоступно'; }
}

// Изменение — от имени коменданта (вход без пароля, F14 вне первой версии). Запросы без cookie:
// текущий вход в этом браузере не меняется.
async function commandantFetch(method, body) {
  const lr = await fetch('/api/login', { method: 'POST', credentials: 'omit',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ role: 'commandant', login: '' }) });
  if (!lr.ok) throw new Error('Не удалось войти как комендант');
  const { token } = await lr.json();
  const init = { method, credentials: 'omit', headers: { Authorization: `Bearer ${token}` } };
  if (body !== undefined) { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(body); }
  const r = await fetch('/api/clock', init);
  const data = await r.json().catch(() => null);
  if (!r.ok) throw new Error((data && typeof data.detail === 'string' && data.detail) || `Ошибка (${r.status})`);
  return data;
}

async function changeClock(method, body) {
  clockError.hidden = true;
  try {
    showClock(await commandantFetch(method, body));
    clockBox.open = false;
  } catch (e) {
    clockError.textContent = e.message || 'Не удалось изменить время';
    clockError.hidden = false;
  }
}

clockForm.addEventListener('submit', (e) => {
  e.preventDefault();
  if (!clockInput.value) { clockError.textContent = 'Укажите дату и время'; clockError.hidden = false; return; }
  changeClock('PUT', { now: clockInput.value.slice(0, 16) });
});
document.getElementById('clock-preset').addEventListener('click', () => changeClock('PUT', { now: '2026-12-10T09:00' }));
document.getElementById('clock-reset').addEventListener('click', () => changeClock('DELETE'));
loadClock();

let initial = 'commandant';
try { initial = sessionStorage.getItem('jeruy.role') || 'commandant'; } catch { /* нет */ }
if (!TARGET[initial]) initial = 'commandant';
setRole(initial, false);
