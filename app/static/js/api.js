// Обращения к серверу. Все ошибки превращаются в ApiError с понятным текстом на русском.
// Сервер отвечает ошибками вида {"detail": "причина"}; при 409 сохранения — {"detail", "audit"}.

export class ApiError extends Error {
  constructor(status, message, body) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.body = body;
  }
}

const GENERIC = {
  0: 'Нет связи с сервером. Проверьте подключение к сети лагеря.',
  400: 'Сервер отклонил запрос.',
  401: 'Войдите в систему.',
  403: 'Действие недоступно для вашей роли.',
  404: 'Функция пока недоступна на сервере (код 404).',
  405: 'Функция пока недоступна на сервере (код 405).',
  409: 'Действие отклонено: данные изменились или нарушены правила.',
  413: 'Файл слишком большой.',
  422: 'Проверьте введённые данные.',
  500: 'Ошибка на сервере (код 500). Повторите позже или сообщите администратору.',
  502: 'Сервер недоступен (код 502).',
  503: 'Сервер недоступен (код 503).',
};

const hasCyrillic = (s) => /[А-Яа-яЁё]/.test(s);

/** Достаёт текст причины из тела ответа FastAPI */
export function detailText(body) {
  if (!body) return '';
  let d = body.detail !== undefined ? body.detail : body;
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) {
    return d.map((x) => (x && (x.msg || x.message)) || '').filter(Boolean).join('; ');
  }
  if (d && typeof d === 'object') {
    if (typeof d.detail === 'string') return d.detail;
    if (typeof d.message === 'string') return d.message;
    if (typeof d.reason === 'string') return d.reason;
  }
  return '';
}

function messageFor(status, body) {
  const text = detailText(body);
  if (text && hasCyrillic(text)) return text;
  const base = GENERIC[status] || (status >= 500 ? `Ошибка на сервере (код ${status}).` : `Запрос не выполнен (код ${status}).`);
  return base;
}

let on401 = null;
/** Что делать при 401 (например, перейти на страницу входа) */
export function setUnauthorizedHandler(fn) { on401 = fn; }

/**
 * api('/api/housing/imports', {method: 'POST', json: {...}} | {form: FormData})
 * Возвращает разобранный JSON (или текст), бросает ApiError.
 */
export async function api(path, { method = 'GET', json, form, signal, raw = false } = {}) {
  const init = { method, credentials: 'same-origin', headers: { Accept: 'application/json' }, signal };
  if (json !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(json);
  } else if (form) {
    init.body = form;
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch (e) {
    if (e && e.name === 'AbortError') throw e;
    throw new ApiError(0, GENERIC[0], null);
  }
  const ct = res.headers.get('content-type') || '';
  let body = null;
  if (raw && res.ok) return res;
  try {
    body = ct.includes('application/json') ? await res.json() : await res.text();
  } catch {
    body = null;
  }
  if (!res.ok) {
    const objBody = typeof body === 'object' ? body : { detail: typeof body === 'string' ? body.slice(0, 300) : '' };
    if (res.status === 401 && on401) on401();
    throw new ApiError(res.status, messageFor(res.status, objBody), objBody);
  }
  return body;
}

/** Обёртка для модулей расселения: префикс /api/housing */
export const housing = {
  get: (p, opt) => api('/api/housing' + p, opt),
  post: (p, json, opt = {}) => api('/api/housing' + p, { ...opt, method: 'POST', json: json === undefined ? {} : json }),
  upload: (p, form) => api('/api/housing' + p, { method: 'POST', form }),
};

/** Строка запроса без пустых параметров */
export function qs(params) {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params || {})) if (v !== undefined && v !== null && v !== '') p.set(k, v);
  const s = p.toString();
  return s ? '?' + s : '';
}

/** Список из ответа: принимает и массив, и {items: [...]} */
export function listOf(body, key = 'items') {
  if (Array.isArray(body)) return body;
  if (body && Array.isArray(body[key])) return body[key];
  if (body && typeof body === 'object') {
    for (const v of Object.values(body)) if (Array.isArray(v)) return v;
  }
  return [];
}
