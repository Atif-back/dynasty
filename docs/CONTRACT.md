# Контракт модулей

Источник требований — `docs/TZ.txt` (ID критериев X/R/B/K/N/M/G/S/V/T/P/A/J). Кейс — `docs/CASE.txt`.
Каркас: `app/config.py`, `app/db.py`, `app/models.py`, `app/seed.py`, `app/auth.py`, `app/main.py`.

## Общие правила
- Python 3.11, FastAPI, SQLAlchemy 2.0. Код обязан работать и на SQLite, и на PostgreSQL:
  никакого сырого SQL с диалектными конструкциями, никаких `ON CONFLICT`, partial-индексов и т. п.
- Запускать только командой `python` из PATH — в нём уже есть все зависимости. Сети нет: `pip install` не работает,
  CDN недоступны и запрещены (P01, P02) — шрифты, скрипты и стили только локальные.
- Своя тестовая база у каждого: `DATABASE_URL=sqlite:///var/<имя>.db`. Чужие файлы не править.
  `app/models.py` — только добавлять поля/таблицы, если без этого нельзя, и сообщить об этом в отчёте.
- Период проживания — полуинтервал `[date_from, date_to)`. Даты в JSON — `YYYY-MM-DD`, в интерфейсе — `ДД.ММ.ГГГГ`.
- «Сегодня» — `config.today()`.
- Ошибки API: HTTP 4xx с телом `{"detail": "текст причины по-русски"}`. Тексты причин — дословно из ТЗ, где они заданы.
- Авторизация: `Depends(auth.require("commandant"))` и т. п.; пользователь — dict `{role, name, person_id, ext_id, camp_id}`.
- Тон текстов: деловой, без восклицательных знаков и эмодзи.

## Профиль корпуса (решение команды)
Таблица профиля выводится из справочника, а не зашивается в код:
1. Категория новичка: по паре (подразделение, должность) из справочника сотрудников — в данных она однозначна.
2. Корпус: по (лагерь, подразделение, категория) — корпус, где закреплены койки большинства таких сотрудников-мужчин.
   Пример: медслужба ИТР → П3, служба безопасности → П3, ЗИФ рабочий → П2, ЗИФ ИТР → П1.
3. Лагерь 2700: дневная смена → Л1, ночная → Л2 (B07, B08).
4. Женщины — только женский этаж П3 (R04); в Лагере 2700 женского этажа нет (B09).
5. Гости: мужчины → П4, женщины → женский этаж П3 (B04, B05).
6. Пара (подразделение, должность) неизвестна или корпус неоднозначен → статус «Уточнить профиль» (B11),
   пока комендант не задаст `Person.profile_override`.

## API расселения — префикс `/api/housing` (роль commandant, кроме `my-bed`)

Строка списка (`row`):
`{id, sheet, row_no, ext_id, full_name, gender, department, position, shift, camp, date_from, date_to, note,
  is_new, errors:[{field, message, blocking}], warnings:[{message, rows:[int]}],
  status, status_label, bed_code, room_code, building, method, method_label, reason, out_of_profile}`
`status`: `pending | assigned | shortage | clarify | error | departure`.
`method_label`: «Закреплённая» | «Свободная» | «Назначена вручную» (K12).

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

`guests` — гостевые брони, чей заезд приходится на вахту этой книги (`[rota_date, следующая книга)`; размещаются тем же подбором, B04, B05, J03).

Вторая очередь (тот же префикс): `/repairs…` (M01–M10), `/advice` (N05–N07), `/forecast` (G01–G06).
Поэтому ядро подбора в `app/housing/engine.py` должно быть переиспользуемым (см. задание имплементатору).

## API спорта — префикс `/api/sport`
Определяет имплементатор спорта вместе со своими экранами `/m/…`; сводка эндпоинтов — в `docs/SPORT_API.md`.

## Статика
- `/ds/…` — дизайн-система как выдана (`colors_and_type.css`, `assets/`, `fonts/`). Справка: `design-system/README.md`.
- `/css/fonts.css` — локальный `@font-face` Onest (делает имплементатор интерфейса коменданта). Все страницы подключают
  `/css/fonts.css` и `/ds/colors_and_type.css`.
- `/index.html` — вход и выбор роли; комендант → `/commandant/`, вахтовик и инструктор → `/m/`.
- Цвета только из дизайн-системы: #FCB018 основной, #FF760D акцент, белый, чёрный, серые #333333/#646464/#A7A7A7,
  «Норма» #00948D, «Авария» #E22D00. Логотип — только файлы из `/ds/assets`.
