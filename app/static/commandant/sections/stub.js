// Заготовка раздела второй очереди. Используется модулями repairs.js и forecast.js,
// пока они не заменены полноценной реализацией.
import { el, mount } from '/js/ui.js';

export function stubSection({ label, title, text, criteria }) {
  return {
    render(root) {
      mount(root,
        el('div', { class: 'page-head' },
          el('div', { class: 'page-head__text' },
            el('div', { class: 'label-accent' }, label),
            el('h1', { class: 'page-title' }, title))),
        el('section', { class: 'stub' },
          el('span', { class: 'badge badge-wait' }, 'Вторая очередь'),
          el('h2', null, 'Раздел в работе'),
          el('p', { class: 'muted', style: { margin: 0, maxWidth: '640px' } }, text),
          criteria ? el('div', { class: 'hint' }, `Критерии ТЗ: ${criteria}`) : null));
    },
  };
}
