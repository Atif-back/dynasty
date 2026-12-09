// Каркас SPA коменданта: шапка, меню, hash-навигация, проверка входа.
import { api, setUnauthorizedHandler } from '/js/api.js';
import { el, mount, errorBox, loading, toast } from '/js/ui.js';
import { SECTIONS, DEFAULT_SECTION } from './sections/index.js';

const view = document.getElementById('view');
const nav = document.getElementById('nav');
const APP_TITLE = 'Комендант — Джеруй: расселение';

let redirecting = false;
setUnauthorizedHandler(() => {
  if (redirecting) return;
  redirecting = true;
  window.location.href = '/';
});

// ---------------------------------------------------------------- меню
const links = new Map();
for (const s of SECTIONS) {
  const a = el('a', { href: `#/${s.id}` }, s.title);
  links.set(s.id, a);
  nav.appendChild(a);
}

document.getElementById('logout').addEventListener('click', async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  try {
    await api('/api/logout', { method: 'POST' });
  } catch (err) {
    // даже при ошибке уходим на экран входа
  }
  window.location.href = '/';
});

// ---------------------------------------------------------------- маршрутизация
let cleanup = null;
let renderSeq = 0;

function parseHash() {
  const raw = (window.location.hash || '').replace(/^#\/?/, '');
  const [path] = raw.split('?');
  const parts = path.split('/').filter(Boolean).map((p) => {
    try { return decodeURIComponent(p); } catch { return p; }
  });
  return { id: parts[0] || DEFAULT_SECTION, params: parts.slice(1) };
}

export function navigate(hash) {
  if (window.location.hash === hash) route();
  else window.location.hash = hash;
}

async function route() {
  const { id, params } = parseHash();
  const section = SECTIONS.find((s) => s.id === id);
  if (!section) { navigate(`#/${DEFAULT_SECTION}`); return; }

  for (const [sid, a] of links) {
    if (sid === id) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  }
  document.title = `${section.title} — ${APP_TITLE}`;

  if (typeof cleanup === 'function') {
    try { cleanup(); } catch { /* ничего */ }
  }
  cleanup = null;
  const seq = ++renderSeq;
  mount(view, loading());

  let mod;
  try {
    mod = await section.load();
  } catch (err) {
    if (seq !== renderSeq) return;
    mount(view, errorBox(new Error('Не удалось загрузить модуль раздела. Обновите страницу.'), () => route()));
    return;
  }
  if (seq !== renderSeq) return;
  const root = el('div', { class: 'stack' });
  mount(view, root);
  try {
    const ctx = {
      params, section, navigate,
      isCurrent: () => seq === renderSeq,
      setTitle: (t) => { document.title = `${t} — ${APP_TITLE}`; },
    };
    cleanup = await mod.default.render(root, ctx);
  } catch (err) {
    if (seq !== renderSeq) return;
    console.error(err);
    mount(view, errorBox(err, () => route(), 'Раздел не открылся'));
  }
}

window.addEventListener('hashchange', route);
window.addEventListener('unhandledrejection', (e) => {
  const r = e.reason;
  if (r && r.name === 'AbortError') return;
  if (r && r.status === 401) return;
  toast(r && r.message ? r.message : 'Непредвиденная ошибка интерфейса', 'error');
});

// ---------------------------------------------------------------- старт
(async () => {
  try {
    const me = await api('/api/me');
    if (me && me.role !== 'commandant') {
      mount(view, errorBox(new Error('Этот раздел доступен только коменданту. Войдите под ролью «Комендант».'), null, 'Нет доступа'),
        el('p', null, el('a', { class: 'btn btn-primary', href: '/' }, 'Перейти ко входу')));
      return;
    }
    if (me && me.name && me.name !== 'Комендант') document.getElementById('user-name').textContent = me.name;
    else document.querySelector('.app-user__role').hidden = true;
  } catch (err) {
    if (err && err.status === 401) return; // переход на вход уже начат
    // Сервер ответил ошибкой, но интерфейс всё равно открываем
    toast(`Не удалось проверить вход: ${err.message}`, 'error');
  }
  if (!window.location.hash) history.replaceState(null, '', `#/${DEFAULT_SECTION}`);
  route();
})();
