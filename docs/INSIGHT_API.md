# API: «Что освободить» (N05–N07) и прогноз (G01–G06)

Префикс `/api/housing`, роль `commandant` (иначе 401/403). Код: `app/housing/advice.py`, `app/housing/forecast.py`,
роутер `app/housing/insight_router.py` (`router`, подключается в `app/main.py`: `app.include_router(insight_router)`).
**Ни один эндпоинт не пишет в БД** (N05 «ничего не меняет без решения коменданта», G05). Даты в JSON — `YYYY-MM-DD`.
Ошибки — `{"detail": "текст по-русски"}`. Самопроверка: `python -m app.housing.insight_selfcheck`.

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/advice?ids=1,2` или `?shortage_ids=1&shortage_ids=2`, `&max_k=3&time_limit=4` | N05–N07 по выбранным записям нехватки; без списка — все открытые |
| POST | `/advice` `{shortage_ids: [int]\|null, max_k: 3, time_limit: 4.0}` | то же |
| GET | `/forecast?date=&camp_id=` | G01–G05: прогноз на дату заезда |
| GET | `/forecast/overview?days=30&camp_id=` | обзор горизонта: даты ожидаемых заездов и где ожидается нехватка |
| GET | `/forecast/compare/{batch_id}` | G06: оценка на дату книги по состоянию без неё рядом с фактом по книге |

Ошибки: 404 «Запись о нехватке не найдена: 5», 409 «Запись о нехватке уже закрыта: 5», 400 «Неверный номер записи
нехватки: x», 400 «Прогноз строится на сегодняшнюю или будущую дату», 404 «Загрузка не найдена»,
409 «В книге не определена дата вахты: сравнивать не с чем». `max_k` ограничивается 1–4, `time_limit` — 0,5–10 с,
`days` — 1–90.

## `/advice` — «Что освободить»

```json
{
  "status": "ok | infeasible | not_found",
  "message": "Освободить 1 койку",
  "beds_to_free": 1,                 // null, если status != ok
  "minimum_proven": true,            // меньшие уровни перебраны полностью (в рамках модели, см. ниже)
  "verified": true,                  // вариант применён к свежему Planner: все check() пройдены, аудит без новых нарушений
  "verification": {"ok": true, "checks_passed": 3, "actions": 3, "problems": [], "audit_ok_after": true, "new_violations": 0},
  "today": "2026-12-10", "max_k": 3,
  "requests":   [{"shortage_id", "ext_id", "full_name", "kind", "camp", "shift", "date_from", "date_to"}],
  "placements": [{"shortage_id", "ext_id", "full_name", "bed_code", "room_code", "building", "camp",
                  "date_from", "date_to", "out_of_profile", "out_of_profile_label": "Вне профиля" | "",
                  "profile_unknown", "freed_bed"}],
  "moves":      [{"stay_id", "ext_id", "full_name", "from_bed", "from_room", "to_bed", "bed_code", "room_code",
                  "building", "camp", "date_from", "date_to", "out_of_profile", "out_of_profile_label", "freed_bed"}],
  "freed_beds": [{"bed_code", "room_code", "building", "camp",
                  "residents": [{"stay_id", "ext_id", "full_name", "date_from", "date_to"}]}],
  "deficit":    [{"camp", "camp_id", "group": "дневная смена", "date_from", "date_to", "count",
                  "people": [{"shortage_id", "ext_id", "full_name"}],
                  "text": "Лагерь 2700 · дневная смена · 01.03.2027–16.03.2027 · не хватает 2 мест"}],
  "camps": [{"camp", "camp_id", "requests", "status", "beds_to_free", "minimum_proven",
             "levels": [{"k", "sets_total", "sets_checked", "exhaustive", "note"?}],
             "deficit_without_moves"?, "deficit_lower_bound"?}],
  "how_to_apply": "Сначала переселения (POST /stays/{stay_id}/move {bed_code: to_bed, date_from}), затем назначения (POST /shortages/{shortage_id}/assign {bed_code})",
  "elapsed_ms": 125
}
```

Тексты `message`:
- `ok`, 0 — «Освобождать ничего не нужно: все размещаются на свободные койки» (+ «(часть — вне профиля, по решению коменданта)»);
- `ok`, k ≥ 1 — «Освободить 1 койку» / «2 койки» / «5 коек»; если перебор меньших k прерван по времени — с пометкой, что минимум не доказан;
- `infeasible` — «Текущими переселениями разместить всех нельзя» (N07) + `deficit` по лагерю, смене (женщины — отдельно) и периоду;
- `not_found` (N08) — «В пределах перебора план не найден (до 3 освобождаемых коек на лагерь, бюджет 4 с). Это не доказывает, что плана нет: можно ли разместить всех, не установлено» + `deficit`.

`minimum_label` (N05, ТЗ второго дня): при `ok` — ровно «Минимум доказан» (все меньшие варианты модели поиска перебраны полностью) или «Минимум не доказан»; при `not_found` — «Минимум не доказан»; при `infeasible` — «Невозможность доказана» / «Невозможность не доказана». `time_limit` — использованный бюджет, с.

При `status != ok` `placements`, `moves`, `freed_beds` пусты (частичный вариант не выдаётся за план).
`moves` упорядочены так, что на освобождаемую койку переселяют только после отъезда её жильца; переселение
начинается с `max(заезд жильца, сегодня)` — так же, как `POST /stays/{id}/move`.

**Что считается.** Разные занятые койки, которые нужно освободить на нужные даты (N06). Одна койка не используется
дважды на пересекающиеся даты; двое с непересекающимися вахтами могут занять одну койку. Ответ 0, если всех можно
разместить ручным выбором свободных коек, в т. ч. вне профиля (обязательные правила — лагерь, смена в комнате,
женский этаж, даты, ремонт, закрепление за парой — соблюдаются всегда).

**Алгоритм и честные границы.** По лагерям независимо: (0) точный поиск с возвратом «самый ограниченный —
первым», с учётом совместимости смен в комнате (назначение одного меняет допустимость комнаты для других);
(k = 1…max_k) перебор наборов из k занятых коек, пригодных кому-то из списка, жильцы переселяются на свободные
или другие освобождаемые койки набора; наборы отсекаются необходимым условием «паросочетание по дням».
Невозможность доказывается, если даже при переселении всех жильцов незакреплённых коек лагеря по какому-то дню
людей больше, чем коек, или если все пригодные занятые койки (≤ max_k) перебраны. Не рассматриваются цепочки
через койки, непригодные никому из списка (например, освобождение койки другого этажа ради жильца). Лимиты:
`time_limit` (по умолчанию 4 с) и 20 000 узлов на набор — при их срабатывании `minimum_proven=false`.

## `/forecast?date=` — прогноз на дату

```json
{
  "date": "2027-01-19", "today": "2026-12-10", "camp_id": null, "camp": null, "arrival_date": true,
  "summary": {"expected": 129, "confirmed": 2, "estimated": 127, "assigned": 128, "shortage": 1, "clarify": 0,
              "by_schedule": true, "label": "по графику", "shortage_is_lower_bound": false, "unique_people": true,
              "text": "19.01: ожидается нехватка 1 места"},
  "groups": [{"camp_id", "camp", "building": "П2", "female_floor": false, "shift": "Дневная",
              "shift_label": "дневная смена", "expected": 19, "confirmed": 0, "estimated": 19,
              "assigned_pinned": 17, "assigned_free": 1, "shortage": 1, "clarify": 0,
              "by_schedule": true, "label": "по графику",
              "text": "19.01 · П2 · дневная смена · ожидается нехватка 1 места",
              "people": [{"ext_id", "full_name", "source": "stay|booking|shortage|own|partner|group",
                          "source_label", "source_detail", "status": "assigned|shortage|clarify",
                          "status_label", "bed_code", "reason"}]}],
  "incomplete": {"complete": false, "count": 2, "no_cycle_date": 1, "no_profile": 1,
                 "items": [{"code": "no_cycle_date|no_profile", "camp", "camp_id", "shift", "count", "reason",
                            "people": ["U001"], "details"?: ["Уточнить профиль: …"]}],
                 "note": "Данные неполные: для 1 человека нет исходной даты цикла; … нехватка может быть больше"},
  "replaced_by_confirmed": 0,
  "nearest_arrival_dates": ["…"],    // только если на дату заездов нет
  "method": "…", "elapsed_ms": 200
}
```

Модель (G01–G04):
- Дата цикла сотрудника: свой последний известный заезд (проживание или запись нехватки) → иначе заезд сменщика
  + 15 суток → иначе преобладающая дата вахтовой группы. Ожидаемые вахты: a+30, a+60, … по 15 суток. `source`
  показывает, откуда оценка; группа с хотя бы одной оценкой помечается «по графику».
- G02: если у человека есть проживание или запись нехватки, пересекающие ожидаемую вахту, оценка не создаётся;
  если на дату сохранена книга — оценки на эту дату не нужны. Человек учитывается один раз (`unique_people`).
- Доступность: известные проживания с датами выездов, ремонты, закрепления; неразмещённые гостевые брони и открытая
  нехватка — подтверждённый спрос. Все даты заездов с сегодняшнего дня до даты прогноза обрабатываются по порядку
  тем же `Planner.allocate`: закреплённая койка (если допустима), затем свободные койки профиля; вне профиля
  автоматически не селим — такие люди дают нехватку.
- G04: люди без даты цикла не попадают в спрос, но показаны в `incomplete` (они могут приехать на любую дату);
  ожидаемые без профиля — группа «профиль не определён». В обоих случаях `shortage_is_lower_bound=true`, текст
  «(не менее)».

## `/forecast/overview?days=30`

```json
{"date_from", "date_to", "today", "camp_id",
 "dates": [{"date", "expected", "confirmed", "estimated", "assigned", "shortage", "clarify", "by_schedule", "label",
            "shortage_is_lower_bound", "unique_people", "text", "replaced_by_confirmed",
            "shortage_groups": [группа без people], "lines": ["19.01 · П2 · дневная смена · ожидается нехватка 1 места · по графику"]}],
 "total_shortage": 1, "dates_with_shortage": ["2027-01-19"], "incomplete": {…}, "elapsed_ms": 240}
```

## `/forecast/compare/{batch_id}` — G06

```json
{"batch": {"id", "filename", "rota_date", "status"}, "date": "2026-12-12",
 "fact_source": "предпросмотр подбора по книге (ничего не сохранено)" | "сохранённые назначения книги",
 "estimate": {"expected": 135, "estimated": 135, "shortage": 0, "clarify": 0, "incomplete": {…}, "groups": [...]},
 "fact": {"arrivals": 137, "errors": 0, "new": 2, "new_people": ["2019", "2020"], "assigned": 137, "shortage": 0,
          "clarify": 0, "groups": [...]},
 "comparison": [{"camp", "building", "female_floor", "shift_label", "estimate_expected", "estimate_shortage",
                 "estimate_by_schedule", "fact_expected", "fact_shortage", "fact_clarify"}],
 "people": {"matched": 135, "estimated_not_in_book": [], "in_book_not_estimated": ["2019", "2020"]},
 "notes": ["…"], "elapsed_ms": 340}
```

Оценка строится по состоянию без этой книги (её проживания и записи нехватки исключены; досрочные выезды из листа
«Выезд» сохранённой книги не откатываются). Для книги в предпросмотре факт пересчитывается подбором в транзакции,
которая откатывается. Сравниваются сотрудники листа «Заезд»; гости — отдельной группой в оценке.

Контрольные числа (исходное состояние, сегодня 10.12.2026): прогноз на 12.12 — 135 по графику; книга
`Вахта_2026-12-12.xlsx` — 137 заездов, из них 2 новичка (2019, 2020), совпало 135, нехватки нет ни в оценке, ни в факте.
