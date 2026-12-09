# Устройство модулей и соглашения

Заметки для тех, кто будет дорабатывать код. Требования — `docs/TZ.txt`; коды вроде X05, B11, M07
в коде и тестах — это идентификаторы критериев оттуда (группы X/R/B/K/N/M/G/S/V/T/P/A/J). Описание кейса —
`docs/CASE.txt`.

## Основа

- Python 3.11, FastAPI, SQLAlchemy 2.0. Код должен работать и на SQLite, и на PostgreSQL, поэтому
  диалектного SQL в нём нет: ни `ON CONFLICT`, ни partial-индексов.
- Каркас приложения: `app/config.py`, `app/db.py`, `app/models.py`, `app/seed.py`, `app/auth.py`, `app/main.py`.
- В лагере нет интернета (P01, P02). Шрифты, скрипты и стили отдаёт сам сервер, CDN не используем.

## Соглашения

- Период проживания — полуинтервал `[date_from, date_to)`: в день выезда койка уже свободна.
- Даты в JSON — `YYYY-MM-DD`, в интерфейсе — `ДД.ММ.ГГГГ`.
- «Сегодня» — `config.today()`. Это обёртка над `app/clock.py`, она учитывает время показа.
- Ошибки API: код 4xx и тело `{"detail": "причина по-русски"}`. Если ТЗ задаёт текст причины, берём его дословно.
- Права: `Depends(auth.require("commandant"))` и аналогично для других ролей. Пользователь в обработчике —
  dict `{role, name, person_id, ext_id, camp_id}`.
- Тексты интерфейса деловые, без восклицательных знаков и эмодзи.

## Профиль корпуса

В Excel нет категории сотрудника, поэтому таблица профиля выводится из справочника, в коде её нет:

1. Категория новичка — по паре (подразделение, должность) из справочника сотрудников. В данных эта пара однозначна.
2. Корпус — по (лагерь, подразделение, категория): тот, где закреплены койки большинства таких сотрудников-мужчин.
   Например: медслужба ИТР → П3, служба безопасности → П3, ЗИФ рабочий → П2, ЗИФ ИТР → П1.
3. Лагерь 2700: дневная смена → Л1, ночная → Л2 (B07, B08).
4. Женщины — только женский этаж П3 (R04). В Лагере 2700 женского этажа нет (B09).
5. Гости: мужчины → П4, женщины → женский этаж П3 (B04, B05).
6. Если пара (подразделение, должность) неизвестна или корпус неоднозначен, строка получает статус
   «Уточнить профиль» (B11), пока комендант не задаст `Person.profile_override`.

## API расселения

Префикс `/api/housing`, роль `commandant`. Исключение — `my-bed`, он для вахтовика.

Строка списка (`row`):
`{id, sheet, row_no, ext_id, full_name, gender, department, position, shift, camp, date_from, date_to, note,
  is_new, errors:[{field, message, blocking}], warnings:[{message, rows:[int]}],
  status, status_label, bed_code, room_code, building, method, method_label, reason, out_of_profile}`

- `status`: `pending | assigned | shortage | clarify | error | departure`;
- `method_label`: «Закреплённая» | «Свободная» | «Назначена вручную» (K12).

| Метод | Путь | Назначение |
|---|---|---|
| POST | `/imports` (multipart `file`) | X01–X19: разбор книги, предпросмотр → `ImportView` |
| GET | `/imports` | список загрузок `[{id, filename, rota_date, status, created_at, counts}]` |
| GET | `/imports/{id}` | `ImportView` |
| POST | `/imports/{id}/allocate` | «Подобрать койки» (R, B) → `ImportView`; ничего не сохраняет (K04) |
| POST | `/imports/{id}/save` | аудит + «Сохранить назначения» (K05, K06, A02). При нарушениях — 409 `{detail, audit}` |
| GET | `/imports/{id}/export.csv` | K14: UTF-8; колонки: табельный номер, лагерь, корпус, комната, койка, статус, причина |
| GET | `/free?date=&camp_id=&building=` | K07, K13 → `{date, camps:[{id, name, free, total, buildings:[{code, purpose, free, total, rooms:[{code, floor, capacity, free, female_floor, on_repair}]}]}]}` |
| GET | `/rooms/{code}?date=` | K08 → `{room:{code, building, camp, floor, capacity, female_floor, on_repair}, beds:[{code, occupant:{stay_id, kind, ext_id, full_name, shift, date_from, date_to, method_label}|null, pins:[{ext_id, full_name}]}]}` |
| GET | `/people?q=` | поиск по ФИО / табельному / ID → `[{ext_id, full_name, kind, camp, shift, department, position}]` |
| GET | `/people/{ext_id}` | K12: карточка → `{person, profile:{building, source, ambiguous}, pin:{bed_code, partner}|null, current_stay|null, stays:[...]}` |
| POST | `/people/{ext_id}/profile` `{building}` | B11: уточнить профиль |
| GET | `/stays/{id}/options` | варианты переноса: `[{bed_code, room_code, building, out_of_profile, room_shift, free_in_room}]` |
| POST | `/stays/{id}/move` `{bed_code}` | K09, K10: ручной перенос; отказ — 409 с причиной; запись в журнал (F13) |
| GET | `/shortages?status=open` | K02 → `[{id, kind, ext_id, full_name, camp, shift, date_from, date_to, reason}]` |
| GET | `/shortages/{id}/options` | N01, N02: варианты, в т. ч. `out_of_profile: true` |
| POST | `/shortages/{id}/assign` `{bed_code}` | N04: повторная проверка и назначение |
| GET | `/log` | F13: журнал |
| GET | `/my-bed?date=` (роль worker) | K11 → `{camp, building, room_code, bed_code, date_from, date_to}` или 404 |

`ImportView`:
`{batch:{id, filename, rota_date, status, sheet_errors:[{sheet, message}], counts:{arrivals, departures, errors, assigned, shortage, clarify}},
  arrivals:[row], departures:[row], guests:[row], errors:[{sheet, row_no, field, message, blocking}], audit:{ok, checks:[{rule, title, ok, violations:[{rule, who, bed, date, message}]}]}|null}`

`guests` — гостевые брони с заездом на вахту этой книги (`[rota_date, следующая книга)`). Их размещает
тот же подбор (B04, B05, J03).

## Остальные разделы API

- Ремонт комнаты (`/api/housing/repairs`, M01–M10) — `docs/REPAIRS_API.md`.
- «Что освободить» и прогноз (`/api/housing/advice`, `/api/housing/forecast`; N05–N07, G01–G06) — `docs/INSIGHT_API.md`.
- Запись на спорт (`/api/sport`) и время показа (`/api/clock`) — `docs/SPORT_API.md`.

Подбор коек сидит в `app/housing/engine.py`, класс `Planner`. Им же пользуются ремонт, подсказка
и прогноз, так что правила расселения проверяются в одном месте.

## Статика

- `/ds/…` — дизайн-система «Альянс Алтын» в том виде, в каком её выдали (`colors_and_type.css`, `assets/`,
  `fonts/`). Справка — `design-system/README.md`.
- `/css/fonts.css` — локальный `@font-face` для Onest. Каждая страница подключает его и `/ds/colors_and_type.css`.
- `/index.html` — вход и выбор роли. Комендант попадает в `/commandant/`, вахтовик и инструктор — в `/m/`.
- Цвета только из дизайн-системы: #FCB018 основной, #FF760D акцент, белый, чёрный, серые #333333/#646464/#A7A7A7,
  «Норма» #00948D, «Авария» #E22D00. Логотип — только файлы из `/ds/assets`.
