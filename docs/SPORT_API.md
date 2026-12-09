# API записи на спорт — префикс `/api/sport`

Код: `app/sport/router.py` (эндпоинты), `app/sport/service.py` (БД, атомарная запись), `app/sport/rules.py`
(правила допуска без обращения к БД), `app/sport/race.py` (гонка за последнее место).
Экраны: `/m/` (`app/static/m/index.html`, `app.js`, `m.css`).

Даты — `YYYY-MM-DD`, время — `HH:MM`, местное время лагеря. Ошибки — `{"detail": "причина"}`.
«Сейчас» и «сегодня» — единый источник `app/clock.py` (`clock.now()`, `clock.today()`; `config.today()` — обёртка):
1) `JERUY_NOW=ГГГГ-ММ-ДДTЧЧ:ММ` / `JERUY_TODAY=ГГГГ-ММ-ДД` (тесты); 2) время показа, сохранённое комендантом
(`var/clock.json`, путь меняется `JERUY_CLOCK_FILE`; часы стоят на заданной минуте); 3) часы сервера, не раньше 10.12.2026.

Время показа — префикс `/api`:

| Метод | Путь | Роль | Назначение → ответ |
|---|---|---|---|
| GET | `/api/clock` | без входа | `{now, today, source: env\|show\|real, show, fixed, min}` |
| PUT | `/api/clock` `{now: "2026-12-10T09:00"}` | commandant | установить время показа → то же; неверный формат или раньше 10.12.2026 — 422 |
| DELETE | `/api/clock` | commandant | сбросить к часам сервера → то же |

Пример (PowerShell, сервер на :8000):
```
$t = (Invoke-RestMethod -Method Post http://localhost:8000/api/login -ContentType 'application/json' -Body '{"role":"commandant"}').token
Invoke-RestMethod -Method Put http://localhost:8000/api/clock -Headers @{Authorization="Bearer $t"} -ContentType 'application/json' -Body '{"now":"2026-12-10T09:00"}'
```
Или на экране входа: «Время: … · Изменить» → «10.12.2026 09:00».

Эндпоинты записи на спорт — префикс `/api/sport`:

| Метод | Путь | Роль | Назначение → ответ |
|---|---|---|---|
| GET | `/now` | любая | `{today, now}` |
| GET | `/schedule?date=` | worker | S01–S04, S11 → `Schedule` |
| POST | `/bookings` `{slot_id, date}` | worker | S05–S08, S12–S14, V01–V09 → 201 `Booking`; отказ 409/403 с причиной |
| GET | `/bookings/my?include_past=false` | worker | S09 → `[Booking]` (с сегодняшнего дня) |
| DELETE | `/bookings/{id}` | worker | S10 → `{ok, booking_id}`; после начала — 409 |
| GET | `/instructor/slots` | instructor | T01 → `{instructor, today, facilities:[{id, name, camp, capacity, slots:[Slot + next_dates]}]}` |
| GET | `/instructor/session?slot_id=&date=` | instructor | T02, T04 → `Slot + {date, booked, remaining, attended_count, participants:[{booking_id, ext_id, full_name, attended, by_schedule}]}` |
| POST | `/instructor/bookings/{id}/attended` `{attended: bool}` | instructor | T03, T05 → `{booking_id, attended}`; места не меняются |
| GET | `/instructor/stats?camp_id=&date=&hour=` | instructor, commandant | F11 → `{camp, camps, date, weekday, hour, hours, items:[Slot + {date, booked, attended, remaining, status: empty\|full\|""}], totals}`; `hour` — занятия, задевающие час `[hour:00, hour+1:00)` |
| GET | `/camps` | любая | V07 → `[{id, name, arrival_time, departure_time}]` |
| PUT | `/camps/{id}` `{arrival_time?, departure_time?}` | commandant | V07 → `{id, name, arrival_time, departure_time}`; неверный формат — 422 |

`Slot`: `{slot_id, facility_id, facility, kind, camp_id, instructor, weekday (0=Пн), weekday_label, start, end, capacity}`.

`Schedule`: `{date, weekday, now, camp:{id, name, arrival_time, departure_time}, person:{ext_id, full_name, shift},
presence:{code, kind: present|home|absent|nodata, by_schedule, from, to, message, next_arrival?},
items:[Slot + {date, booked, remaining, my_booking_id|null, can_book, code, reason, by_schedule, can_cancel}]}`.
`remaining` = лимит объекта − активные записи на этот слот и эту дату.

`Booking`: `Slot + {date, booking_id, attended, by_schedule, can_cancel, past}` (POST возвращает без `can_cancel/past`).

## Коды и причины отказа (`code`, `reason` / `detail`)

| code | Причина | HTTP при записи |
|---|---|---|
| `camp` | Занятие другого лагеря (S12) | 403 |
| `already` | Вы уже записаны на это занятие (S06) | 409 |
| `past` | Занятие уже началось / Занятие уже прошло | 409 |
| `V04` | Нет данных о вахте | 409 |
| `V02` | Нет подтверждённого заселения на эту дату | 409 |
| `V05` | Вы на вахте с ДД.ММ[ (по графику)]. Запись откроется с началом вахты | 409 |
| `V06` | то же сообщение: сотрудник сейчас дома, запись на следующую вахту закрыта | 409 |
| `V08` | Занятие вне времени пребывания | 409 |
| `V09` | В это время у вас рабочая смена | 409 |
| `S13` | В это время у вас другое занятие | 409 |
| `S07` | Мест нет | 409 |
| `V01` / `V03` | запись разрешена; `V03` — по графику 15/15, `by_schedule: true` | 201 |

Прочие: 404 «Занятие не найдено», 400 «В этот день занятие не проводится», 404 «Запись не найдена».

## Правила допуска (кратко)
- Присутствие: активные `Stay` `[date_from, date_to)`, смежные склеиваются; окно в лагере —
  `date_from + Camp.arrival_time … date_to + Camp.departure_time`; всё занятие должно быть внутри окна (касание допустимо).
- Горизонт H = max(`Stay.date_from` активных проживаний сотрудников, `ImportBatch.rota_date` сохранённых книг).
  Последний заезд до даты `a`: дата в `[b, a+30)` → V05; дата ≥ a+30 и a+30 ≤ H → V02; a+30 > H → цикл 15/15 (V03).
- Смена: дневная 08:00–20:00, ночная 20:00–08:00; пересечение запрещено, касание допустимо.
- Место: строка `SportSession` (создаётся при отсутствии) и `UPDATE … SET booked = booked + 1 WHERE booked < capacity`
  с проверкой rowcount; отмена — DELETE записи и `booked − 1` в той же транзакции.

## Проверка

Модуль проверяется `app/sport/selfcheck.py`:

```
$env:DATABASE_URL='sqlite:///var/sport.db'; python -m app.sport.selfcheck          # всё, включая гонку на :8102
python -m app.sport.selfcheck --no-race
python -m app.sport.race                                                          # только гонка
```

Гонку за последнее место (J04) `tests.py` запускает через `run_race` из `app/sport/race.py`. Если база
не передана, гонка идёт на `var/sport_race.db` и каждый раз её сбрасывает. Результат —
`{ok, success, full, rows, unique, counter, capacity, …}`.
