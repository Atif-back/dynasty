// Реестр разделов интерфейса коменданта.
// Новый раздел = один модуль в этой папке (export default { render(root, ctx) }) + одна строка ниже.
// render может вернуть функцию очистки, она вызывается при уходе из раздела.
// ctx: { params: [...части адреса после #/раздел/], section, navigate(hash), setTitle(text) }

export const SECTIONS = [
  { id: 'import', title: 'Загрузка Excel', load: () => import('./import.js') },
  { id: 'free', title: 'Свободные места', load: () => import('./free.js') },
  { id: 'shortages', title: 'Не хватило мест', load: () => import('./shortages.js') },
  { id: 'people', title: 'Сотрудники', load: () => import('./people.js') },
  { id: 'log', title: 'Журнал', load: () => import('./log.js') },
  // Вторая очередь: модули-заглушки заменяются полноценными разделами
  { id: 'repairs', title: 'Ремонт', later: true, load: () => import('./repairs.js') },
  { id: 'forecast', title: 'Прогноз', later: true, load: () => import('./forecast.js') },
];

export const DEFAULT_SECTION = 'import';
