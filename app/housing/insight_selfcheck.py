"""Самопроверка «Что освободить» (N05–N07) и прогноза (G01–G06) на своей базе.

Запуск из каталога проекта (PowerShell):
    $env:DATABASE_URL='sqlite:///var/insight.db'; $env:JERUY_TODAY='2026-12-10'; python -m app.housing.insight_selfcheck
База пересоздаётся (app.seed.reset). При любом нарушении — код возврата 1.
"""
import io
import os
import sys
import time

os.environ.setdefault("DATABASE_URL", "sqlite:///var/insight.db")
os.environ.setdefault("JERUY_TODAY", "2026-12-10")

from datetime import date, timedelta  # noqa: E402

import openpyxl  # noqa: E402

from app import config, db, seed  # noqa: E402
from app.housing import advice as adv  # noqa: E402
from app.housing import forecast as fc  # noqa: E402
from app.housing import service as svc  # noqa: E402
from app.housing.engine import Planner  # noqa: E402
from app.models import (BedPin, Camp, GuestBooking, ImportBatch, ImportRow, Person, RoomRepair, Shortage,  # noqa: E402
                        Stay)

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

FAILS: list[str] = []
TIMES: list[tuple[str, float]] = []
D = date.fromisoformat
P1, P2, P3 = D("2027-03-01"), D("2027-03-16"), D("2027-03-31")   # период без исходных проживаний
L27, PIO = "Лагерь 2700", "Пионерский лагерь"


def ok(name: str, cond: bool, detail: str = ""):
    print(f"  [{'OK ' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILS.append(f"{name}: {detail}")


def timed(label: str, fn, *a, **kw):
    t = time.perf_counter()
    r = fn(*a, **kw)
    dt = time.perf_counter() - t
    TIMES.append((label, dt))
    print(f"      время: {label} — {dt:.2f} с")
    return r


def reset():
    seed.reset(db.engine)


def snapshot() -> dict:
    """Слепок таблиц, которые подсказка и прогноз не должны менять."""
    with db.tx() as s:
        return {
            "stay": sorted((x.id, x.person_id, x.bed_code, x.date_from, x.date_to, x.method, x.status, x.version,
                            x.batch_id, x.out_of_profile) for x in s.query(Stay)),
            "bed_pin": sorted((x.id, x.bed_code, x.person_id) for x in s.query(BedPin)),
            "shortage": sorted((x.id, x.person_id, x.date_from, x.date_to, x.kind, x.status, x.reason, x.batch_id)
                               for x in s.query(Shortage)),
            "guest_booking": sorted((x.id, x.person_id, x.date_from, x.date_to, x.status, x.stay_id)
                                    for x in s.query(GuestBooking)),
            "import_batch": sorted((x.id, x.status, str(x.audit)[:2000]) for x in s.query(ImportBatch)),
            "import_row": sorted((x.id, x.status, x.bed_code, x.method, x.reason) for x in s.query(ImportRow)),
            "room_repair": sorted((x.id, x.room_code, x.date_from, x.date_to, x.active) for x in s.query(RoomRepair)),
            "person": sorted((x.id, x.ext_id, x.profile_override) for x in s.query(Person)),
        }


def camp_id(s, name):
    return s.query(Camp).filter(Camp.name == name).one().id


def add_person(s, ext, name, gender, camp, shift, dept="Рудник", pos="Горнорабочий", kind="employee",
               partner=None, group=""):
    p = Person(kind=kind, ext_id=ext, full_name=name, gender=gender, department=dept, position=pos,
               camp_id=camp, shift=shift, source="excel", partner_ext_id=partner, rota_group=group)
    s.add(p)
    s.flush()
    return p


def add_stay(s, p, bed, d1, d2):
    s.add(Stay(person_id=p.id, bed_code=bed, date_from=d1, date_to=d2, method="free", status="active"))


def add_shortage(s, p, d1, d2) -> Shortage:
    sh = Shortage(person_id=p.id, date_from=d1, date_to=d2, kind="shortage", reason="Синтетическая нехватка",
                  status="open")
    s.add(sh)
    s.flush()
    return sh


def unpinned_2700(s) -> dict[str, list[str]]:
    """Незакреплённые койки Лагеря 2700 не на ремонте: комната -> койки."""
    pl = Planner.load(s)
    cid = camp_id(s, L27)
    out = {}
    for code, b in sorted(pl.beds.items()):
        if b.camp_id == cid and not pl.pins_by_bed.get(code) and not pl.on_repair(b.room, P1, P3):
            out.setdefault(b.room, []).append(code)
    return out


def fill_2700(s, keep_free: set[str], night_rooms_prefix="Л2", d1=P1, d2=P3, special: dict | None = None):
    """Занять все незакреплённые койки Лагеря 2700, кроме keep_free: в Л1 — дневная смена, в Л2 — ночная.
    special: bed -> (ext, name, shift) — особые жильцы."""
    cid = camp_id(s, L27)
    n = 0
    for room, beds in unpinned_2700(s).items():
        for bed in beds:
            if bed in keep_free:
                continue
            if special and bed in special:
                ext, name, shift = special[bed]
                p = add_person(s, ext, name, "М", cid, shift)
            else:
                n += 1
                shift = "Ночная" if room.startswith(night_rooms_prefix) else "Дневная"
                p = add_person(s, f"F{n:03d}", f"Жилец {n}", "М", cid, shift)
            add_stay(s, p, bed, d1, d2)


def print_advice(r: dict):
    print(f"      Ответ: {r['message']} (статус {r['status']}, освободить: {r['beds_to_free']}, "
          f"минимум доказан: {r['minimum_proven']}, проверено: {r['verified']}, {r['elapsed_ms']} мс)")
    for m in r["moves"]:
        print(f"        переселить {m['full_name']} ({m['ext_id']}): {m['from_bed']} → {m['to_bed']} "
              f"с {m['date_from']} по {m['date_to']}" + (f" · {m['out_of_profile_label']}" if m["out_of_profile"] else ""))
    for p in r["placements"]:
        print(f"        {p['full_name']} ({p['ext_id']}) → {p['bed_code']} {p['date_from']}–{p['date_to']}"
              + (f" · {p['out_of_profile_label']}" if p["out_of_profile"] else "")
              + (" · освобождённая койка" if p["freed_bed"] else ""))
    for d in r["deficit"]:
        print(f"        дефицит: {d['text']}")
    for c in r["camps"]:
        print(f"        лагерь {c['camp']}: {c['status']}, уровни: "
              + "; ".join(f"k={lv['k']} наборов {lv['sets_checked']}/{lv['sets_total']}"
                          f"{'' if lv['exhaustive'] else ' (прерван)'}" for lv in c["levels"]))


# =========================================================================== «Что освободить»


def t_advice_min1():
    print("N05/N06: пример из ТЗ — двое ожидающих, одна подходящая свободная койка и одна занятая с допустимой "
          "заменой для жильца → «освободить 1 койку»")
    reset()
    with db.tx() as s:
        cid = camp_id(s, L27)
        # A = Л1-222-1 свободна; Л1-223-1 — жилец ночной смены R, Л1-223-2 свободна (но в комнате ночная смена);
        # Л2-220-1 = C свободна в комнате ночной смены (для дневных недопустима, для R — допустима).
        fill_2700(s, keep_free={"Л1-222-1", "Л1-223-2", "Л2-220-1"},
                  special={"Л1-223-1": ("R001", "Ночной Жилец", "Ночная")})
        x1 = add_person(s, "X001", "Ожидающий Первый", "М", cid, "Дневная")
        x2 = add_person(s, "X002", "Ожидающий Второй", "М", cid, "Дневная")
        ids = [add_shortage(s, x1, P1, P2).id, add_shortage(s, x2, P1, P2).id]
    before = snapshot()
    with db.tx() as s:
        r = timed("подсказка (пример ТЗ)", adv.advise, s, ids)
    print_advice(r)
    ok("Ответ — освободить 1 койку", r["status"] == "ok" and r["beds_to_free"] == 1, r["message"])
    ok("Текст «Освободить 1 койку»", r["message"].startswith("Освободить 1 койку"), r["message"])
    ok("Минимум доказан (уровень 0 перебран полностью)", r["minimum_proven"])
    ok("Размещены оба, у каждого своя койка", len(r["placements"]) == 2
       and len({p["bed_code"] for p in r["placements"]}) == 2)
    ok("Есть переселение жильца с указанием куда", len(r["moves"]) >= 1 and all(m["to_bed"] for m in r["moves"]))
    ok("Вариант проверен гипотетическим применением (check + аудит)", r["verified"]
       and r["verification"]["new_violations"] == 0 and r["verification"]["checks_passed"] ==
       r["verification"]["actions"], str(r["verification"]))
    ok("База не изменилась", snapshot() == before)
    # тот же вариант реально применим существующими эндпоинтами (в отдельной копии не проверяем — только порядок)
    ok("Порядок применения указан", bool(r["how_to_apply"]))


def t_advice_apply_real():
    print("N05: найденный вариант действительно применяется сервисом расселения (move_stay, assign_shortage)")
    with db.tx() as s:
        ids = [x.id for x in s.query(Shortage).filter(Shortage.status == "open")]
        r = adv.advise(s, ids)
    try:
        for m in r["moves"]:
            svc.move_stay(m["stay_id"], m["to_bed"], date_from=D(m["date_from"]))
        for p in r["placements"]:
            svc.assign_shortage(p["shortage_id"], p["bed_code"])
        applied = True
        err = ""
    except svc.ApiError as e:
        applied, err = False, e.detail
    ok("Переселения и назначения прошли повторную проверку сервиса", applied, err)
    with db.tx() as s:
        left = s.query(Shortage).filter(Shortage.status == "open").count()
        from app.housing.audit import run_audit
        a = run_audit(Planner.load(s), since=config.today())
    ok("Нехватка закрыта, аудит базы без нарушений", left == 0 and a["ok"], f"open={left} audit={a['ok']}")


def t_advice_zero_oop():
    print("N05: ответ 0, если всех можно разместить ручным выбором свободных коек вне профиля")
    reset()
    arr = [emp(f"41{i:02d}", f"Новичок ЗИФ {i}", "ЗИФ", "Аппаратчик", "Дневная", PIO, "12.12.2026", "27.12.2026")
           for i in range(8)]
    v = svc.create_import(make_book(arr, []), "Вахта_2026-12-12.xlsx")
    svc.save_batch(v["batch"]["id"])
    with db.tx() as s:
        n_open = s.query(Shortage).filter(Shortage.status == "open").count()
    print(f"      Открытая нехватка после книги с 8 новичками ЗИФ: {n_open}")
    ok("Есть нехватка (в П2 мало незакреплённых коек)", n_open >= 1, str(n_open))
    before = snapshot()
    with db.tx() as s:
        r = timed("подсказка (вне профиля)", adv.advise, s)
    print_advice(r)
    ok("Ответ 0", r["status"] == "ok" and r["beds_to_free"] == 0, r["message"])
    ok("Все из списка размещены, часть — с пометкой «Вне профиля»", len(r["placements"]) == n_open
       and any(p["out_of_profile"] and p["out_of_profile_label"] == "Вне профиля" for p in r["placements"]))
    ok("Переселений нет", not r["moves"])
    ok("Вариант проверен", r["verified"], str(r["verification"]))
    ok("База не изменилась", snapshot() == before)


def t_advice_shared_bed():
    print("N05: двое с непересекающимися вахтами занимают одну койку")
    reset()
    with db.tx() as s:
        cid = camp_id(s, L27)
        fill_2700(s, keep_free={"Л1-222-1"})
        x3 = add_person(s, "X003", "Вахта Первая", "М", cid, "Дневная")
        x4 = add_person(s, "X004", "Вахта Вторая", "М", cid, "Дневная")
        ids = [add_shortage(s, x3, P1, P2).id, add_shortage(s, x4, P2, P3).id]
    before = snapshot()
    with db.tx() as s:
        r = timed("подсказка (одна койка на две вахты)", adv.advise, s, ids)
    print_advice(r)
    ok("Ответ 0", r["status"] == "ok" and r["beds_to_free"] == 0, r["message"])
    ok("Оба — на Л1-222-1", [p["bed_code"] for p in r["placements"]] == ["Л1-222-1", "Л1-222-1"],
       str([p["bed_code"] for p in r["placements"]]))
    ok("Вариант проверен (пересечений нет)", r["verified"], str(r["verification"]))
    ok("База не изменилась", snapshot() == before)


def t_advice_k2():
    print("N05: четверо ожидающих, одна свободная койка, две комнаты с жильцом ночной смены → освободить 2 койки; "
          "при пределе k=1 — честное «не найдено в пределах»")
    reset()
    with db.tx() as s:
        cid = camp_id(s, L27)
        fill_2700(s, keep_free={"Л1-222-1", "Л1-223-2", "Л1-224-2", "Л2-220-1", "Л2-221-1"},
                  special={"Л1-223-1": ("R001", "Ночной Первый", "Ночная"),
                           "Л1-224-1": ("R002", "Ночной Второй", "Ночная")})
        ids = [add_shortage(s, add_person(s, f"X3{i}", f"Ожидающий {i}", "М", cid, "Дневная"), P1, P2).id
               for i in range(4)]
    before = snapshot()
    with db.tx() as s:
        r = timed("подсказка (k=2)", adv.advise, s, ids)
    print_advice(r)
    ok("Ответ — освободить 2 койки, минимум доказан", r["status"] == "ok" and r["beds_to_free"] == 2
       and r["minimum_proven"], r["message"])
    ok("Четверо размещены на разных койках", len({p["bed_code"] for p in r["placements"]}) == 4)
    ok("Вариант проверен", r["verified"], str(r["verification"]))
    with db.tx() as s:
        r1 = timed("подсказка (k=2, предел k=1)", adv.advise, s, ids, max_k=1)
    print_advice(r1)
    ok("Предел k=1: «в пределах перебора план не найден» (N08), «Минимум не доказан»",
       r1["status"] == "not_found" and not r1["minimum_proven"]
       and r1["message"].startswith("В пределах перебора план не найден (до 1 освобождаемой койки на лагерь")
       and r1["minimum_label"] == "Минимум не доказан", r1["message"])
    ok("N05: при доказанном минимуме статус «Минимум доказан»", r["minimum_label"] == "Минимум доказан",
       r["minimum_label"])
    ok("База не изменилась", snapshot() == before)


def t_advice_n07():
    print("N07: полного плана нет — «Текущими переселениями разместить всех нельзя» и дефицит")
    reset()
    with db.tx() as s:
        cid = camp_id(s, L27)
        fill_2700(s, keep_free={"Л1-222-1"})
        ids = []
        for i in range(3):
            x = add_person(s, f"X10{i}", f"Без места {i}", "М", cid, "Дневная")
            ids.append(add_shortage(s, x, P1, P2).id)
        w = add_person(s, "X200", "Сотрудница Рудника", "Ж", cid, "Дневная")
        ids.append(add_shortage(s, w, P1, P2).id)
    before = snapshot()
    with db.tx() as s:
        r = timed("подсказка (N07)", adv.advise, s, ids)
    print_advice(r)
    ok("Текст N07", r["status"] == "infeasible" and r["message"] == "Текущими переселениями разместить всех нельзя",
       r["message"])
    ok("Невозможность доказана (не упёрлись в предел)", r["minimum_proven"])
    texts = [d["text"] for d in r["deficit"]]
    ok("Дефицит по лагерю, смене и периоду: 2 места дневной смены",
       "Лагерь 2700 · дневная смена · 01.03.2027–16.03.2027 · не хватает 2 мест" in texts, str(texts))
    ok("Дефицит для сотрудницы (нет женского этажа в лагере)",
       any("(женщины)" in t and "не хватает 1 места" in t for t in texts), str(texts))
    ok("Частичный вариант не выдаётся за план", not r["placements"] and not r["moves"])
    ok("База не изменилась", snapshot() == before)


# =========================================================================== прогноз


def show_forecast(r: dict, only_short=False):
    sm = r["summary"]
    print(f"      {sm['text']} · ожидается {sm['expected']} (подтверждено {sm['confirmed']}, по графику "
          f"{sm['estimated']}), нехватка {sm['shortage']}, профиль не определён {sm['clarify']}, {r['elapsed_ms']} мс")
    for g in r["groups"]:
        if only_short and not (g["shortage"] or g["clarify"]):
            continue
        print(f"        {g['text']}" + (f" · {g['label']}" if g["label"] else "")
              + f"  [ожидается {g['expected']}: подтв. {g['confirmed']}, по графику {g['estimated']}]")
    if not r["incomplete"]["complete"]:
        print(f"      {r['incomplete']['note']}")


def t_forecast_vs_reality():
    print("G01 + сравнение с реальностью: прогноз на 12.12.2026 по исходному состоянию и книга Вахта_2026-12-12")
    reset()
    before = snapshot()
    with db.tx() as s:
        r = timed("прогноз на 12.12", fc.forecast, s, D("2026-12-12"))
    show_forecast(r)
    p = config.EXCEL_DIR / "Вахта_2026-12-12.xlsx"
    v = svc.create_import(p.read_bytes(), p.name)
    c = v["batch"]["counts"]
    new = [x["ext_id"] for x in v["arrivals"] if x["is_new"]]
    print(f"      Реальность (книга): в «Заезде» {c['arrivals']} человек, из них новичков {len(new)} ({', '.join(new)}) — "
          f"их прогноз знать не может")
    print(f"      Прогноз: {r['summary']['expected']} по графику; совпадает с книгой без новичков: "
          f"{r['summary']['expected'] == c['arrivals'] - len(new)}")
    ok("G01: спрос оценён по графику (не пусто)", r["summary"]["estimated"] > 0 and r["summary"]["by_schedule"])
    ok("Прогноз = 137 − 2 новичка = 135", r["summary"]["expected"] == 135 and c["arrivals"] == 137 and len(new) == 2,
       f"{r['summary']['expected']} vs {c['arrivals']}")
    # G06 на реальной книге (предпросмотр)
    bid = v["batch"]["id"]
    snap_before_cmp = snapshot()
    with db.tx() as s:
        cmp_ = timed("сравнение с книгой 12.12 (G06, предпросмотр)", fc.compare, s, bid)
    print_compare(cmp_)
    ok("G06: факт по книге — 137 заездов, 2 новичка", cmp_["fact"]["arrivals"] == 137 and cmp_["fact"]["new"] == 2,
       str(cmp_["fact"]["arrivals"]))
    ok("G06: оценка 135, совпало 135, вне оценки — только новички",
       cmp_["estimate"]["expected"] == 135 and cmp_["people"]["matched"] == 135
       and cmp_["people"]["in_book_not_estimated"] == sorted(new), str(cmp_["people"]))
    ok("G06: сравнение не меняет базу (предпросмотр откатывается)", snapshot() == snap_before_cmp)
    ok("G05: прогноз не меняет проживания, закрепления, брони", {k: v for k, v in snapshot().items()
                                                                 if k in ("stay", "bed_pin", "guest_booking", "shortage")}
       == {k: v for k, v in before.items() if k in ("stay", "bed_pin", "guest_booking", "shortage")})
    return bid


def print_compare(c: dict):
    e, f = c["estimate"], c["fact"]
    print(f"      Оценка (без книги): ожидается {e['expected']} сотрудников, нехватка {e['shortage']}, "
          f"профиль не определён {e['clarify']}")
    print(f"      Факт ({c['fact_source']}): {f['arrivals']} заездов, новичков {f['new']}, назначено {f['assigned']}, "
          f"нехватка {f['shortage']}, уточнить профиль {f['clarify']}, ошибок {f['errors']}")
    print(f"      {'Лагерь':18} {'Корпус':22} {'Смена':14} {'Оценка':>6} {'Нехв.':>5} | {'Факт':>4} {'Нехв.':>5}")
    for r in c["comparison"]:
        b = (r["building"] or "—") + (" (жен.)" if r["female_floor"] else "")
        print(f"      {r['camp'] or '—':18} {b:22} {r['shift_label'] or '':14} {r['estimate_expected']:6} "
              f"{r['estimate_shortage']:5} | {r['fact_expected']:4} {r['fact_shortage']:5}")
    print(f"      Люди: совпало {c['people']['matched']}, в оценке, но не в книге: "
          f"{c['people']['estimated_not_in_book'][:10]}, в книге, но не в оценке: {c['people']['in_book_not_estimated']}")


def t_g02(bid: int):
    print("G02: после сохранения книги 12.12 подтверждённые заезды заменяют оценки, человек учитывается один раз")
    svc.save_batch(bid)
    before = snapshot()
    with db.tx() as s:
        r = timed("прогноз на 12.12 после сохранения", fc.forecast, s, D("2026-12-12"))
        rows = [x.ext_id for x in s.query(ImportRow).filter(ImportRow.batch_id == bid, ImportRow.sheet == "Заезд")]
    show_forecast(r)
    people = [p["ext_id"] for g in r["groups"] for p in g["people"]]
    ok("Каждый человек один раз", len(people) == len(set(people)) and r["summary"]["unique_people"])
    ok("Все 137 из книги — подтверждённые", set(rows) <= set(people) and r["summary"]["confirmed"] >= 137,
       f"confirmed={r['summary']['confirmed']}")
    ok("Оценок по графику на 12.12 не осталось (заменены)", r["summary"]["estimated"] == 0
       and r["replaced_by_confirmed"] >= 135, f"estimated={r['summary']['estimated']} replaced={r['replaced_by_confirmed']}")
    with db.tx() as s:
        r27 = fc.forecast(s, D("2026-12-27"))
    ok("27.12: сотрудники книги 12.12 не ожидаются снова (их вахта до 27.12), новички 2019/2020 — тоже",
       not ({"2019", "2020"} & {p["ext_id"] for g in r27["groups"] for p in g["people"]}))
    with db.tx() as s:
        c = timed("сравнение с сохранённой книгой 12.12 (G06)", fc.compare, s, bid)
    print_compare(c)
    ok("G06 для сохранённой книги: оценка по состоянию без неё = 135", c["estimate"]["expected"] == 135
       and c["fact"]["arrivals"] == 137, f"{c['estimate']['expected']} / {c['fact']['arrivals']}")
    ok("База не изменилась", snapshot() == before)


def _g03_setup():
    """Двое новых рабочих ЗИФ дневной смены заезжали 20.12 → по графику ждём их 19.01; в П2 к 19.01 остаётся
    одна допустимая для них койка."""
    reset()
    t19 = D("2027-01-19")
    with db.tx() as s:
        pio = camp_id(s, PIO)
        w = [add_person(s, f"W00{i}", f"Рабочий ЗИФ {i}", "М", pio, "Дневная", "ЗИФ", "Аппаратчик") for i in (1, 2)]
        pl = Planner.load(s)
        used = set()
        for p in w:
            rq = pl.req_for(p.ext_id, D("2026-12-20"), D("2027-01-04"))
            bed = next(c["bed_code"] for c in pl.candidates(rq, include_out_of_profile=True) if c["bed_code"] not in used)
            used.add(bed)
            pl.add_stay(rq, bed)
            add_stay(s, p, bed, D("2026-12-20"), D("2027-01-04"))
    with db.tx() as s:
        m = fc.Model(s, config.today())
        fc.simulate(m, config.today(), t19)
        pl = m.pl
        mine = {x.id for x in pl.stays.values() if x.ext_id in ("W001", "W002") and x.d1 == t19}
        probe = pl.req_for("W001", t19, t19 + timedelta(days=15))
        beds = [c["bed_code"] for c in pl.candidates(probe, ignore=mine) if not c["out_of_profile"]]
        print(f"      Допустимые незакреплённые койки П2 для дневной смены на 19.01: {beds}")
        g = add_person(s, "Г-ФИЛ", "Гость-заполнитель", "М", pio, None, kind="guest")
        for bed in beds[1:]:
            add_stay(s, g, bed, t19, t19 + timedelta(days=15))
    return beds


def t_g03():
    print("G03: ожидаются двое дневной смены в П2 на 19.01 при одной допустимой койке")
    beds = _g03_setup()
    ok("Сконструировано: в П2 была хотя бы одна допустимая койка", len(beds) >= 1, str(beds))
    before = snapshot()
    with db.tx() as s:
        r = timed("прогноз на 19.01", fc.forecast, s, D("2027-01-19"))
    show_forecast(r, only_short=True)
    g = next((g for g in r["groups"] if g["building"] == "П2" and g["shift"] == "Дневная"), None)
    ok("Текст «19.01 · П2 · дневная смена · ожидается нехватка 1 места»",
       g is not None and g["text"] == "19.01 · П2 · дневная смена · ожидается нехватка 1 места", g and g["text"])
    ok("Пометка «по графику»", g is not None and g["by_schedule"] and g["label"] == "по графику")
    ok("В группе ожидаемые W001 и W002 — по графику", g is not None and {"W001", "W002"} <=
       {p["ext_id"] for p in g["people"] if p["source"] == "own"})
    ok("G05: база не изменилась", snapshot() == before)
    with db.tx() as s:
        o = timed("обзор на 45 дней", fc.overview, s, 45)
    print("      Обзор: даты с нехваткой — " + ", ".join(o["dates_with_shortage"]))
    for d in o["dates"]:
        for line in d["lines"]:
            print(f"        {line}")
    ok("Обзор показывает 19.01 с нехваткой", "2027-01-19" in o["dates_with_shortage"])


def t_g04():
    print("G04: часть людей без исходной даты цикла и без профиля — неполнота видна, прогноз по известной части")
    _g03_setup()
    with db.tx() as s:
        pio = camp_id(s, PIO)
        add_person(s, "U001", "Без Графика", "М", pio, "Дневная", "ЗИФ", "Аппаратчик")          # нет заездов
        u2 = add_person(s, "U002", "Без Профиля", "М", pio, "Дневная", "Новый отдел", "Новая должность")
        pl = Planner.load(s)
        rq = pl.req_for("U002", D("2026-12-20"), D("2027-01-04"))
        bed = pl.candidates(rq, include_out_of_profile=True)[0]["bed_code"]
        add_stay(s, u2, bed, D("2026-12-20"), D("2027-01-04"))
    before = snapshot()
    with db.tx() as s:
        r = timed("прогноз на 19.01 (неполные данные)", fc.forecast, s, D("2027-01-19"))
    show_forecast(r, only_short=True)
    inc = r["incomplete"]
    for it in inc["items"]:
        print(f"        неполнота: {it['camp']} · {it['shift']} · {it['count']} — {it['reason']}")
    ok("Неполнота показана", not inc["complete"] and inc["count"] >= 2, str(inc["count"]))
    ok("U001 — нет исходной даты цикла", any(it["code"] == "no_cycle_date" and "U001" in it["people"]
                                             for it in inc["items"]))
    ok("U002 — нет профиля", any(it["code"] == "no_profile" and "U002" in it["people"] for it in inc["items"]))
    ok("Нехватка — оценка снизу, не ноль для неизвестного", r["summary"]["shortage_is_lower_bound"]
       and r["summary"]["shortage"] >= 1 and "(не менее)" in r["summary"]["text"], r["summary"]["text"])
    ok("Известная часть посчитана (П2 · дневная — нехватка 1)", any(
        g["building"] == "П2" and g["shift"] == "Дневная" and g["shortage"] == 1 for g in r["groups"]))
    ok("G05: база не изменилась", snapshot() == before)


# =========================================================================== HTTP


def t_http():
    print("HTTP через TestClient (FastAPI() + auth.router + insight_router; main.py не используется)")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app import auth
    from app.housing.insight_router import router
    app = FastAPI()
    app.include_router(auth.router)
    app.include_router(router)
    reset()
    with db.tx() as s:
        cid = camp_id(s, L27)
        fill_2700(s, keep_free={"Л1-222-1", "Л1-223-2", "Л2-220-1"},
                  special={"Л1-223-1": ("R001", "Ночной Жилец", "Ночная")})
        ids = [add_shortage(s, add_person(s, f"X00{i}", f"Ожидающий {i}", "М", cid, "Дневная"), P1, P2).id
               for i in (1, 2)]
    p = config.EXCEL_DIR / "Вахта_2026-12-12.xlsx"
    bid = svc.create_import(p.read_bytes(), p.name)["batch"]["id"]
    before = snapshot()
    with TestClient(app) as cl:
        ok("Без входа — 401", cl.get("/api/housing/advice").status_code == 401)
        wt = cl.post("/api/login", json={"role": "worker", "login": "1003"}).json()["token"]
        ok("Вахтовику — 403", cl.get("/api/housing/forecast", headers={"Authorization": f"Bearer {wt}"}).status_code
           == 403)
        tok = cl.post("/api/login", json={"role": "commandant"}).json()["token"]
        h = {"Authorization": f"Bearer {tok}"}

        def call(label, method, url, **kw):
            t = time.perf_counter()
            r = cl.request(method, url, headers=h, **kw)
            dt = time.perf_counter() - t
            TIMES.append((f"HTTP {label}", dt))
            print(f"      {method} {url} → {r.status_code}, {dt:.2f} с")
            return r
        r = call("GET /advice", "GET", "/api/housing/advice", params={"ids": ",".join(map(str, ids))})
        ok("GET /advice?ids= — освободить 1 койку", r.status_code == 200 and r.json()["beds_to_free"] == 1
           and r.json()["verified"], r.text[:300])
        r = call("POST /advice", "POST", "/api/housing/advice", json={"shortage_ids": ids, "max_k": 2})
        ok("POST /advice", r.status_code == 200 and r.json()["beds_to_free"] == 1, r.text[:300])
        r = call("GET /advice (все открытые)", "GET", "/api/housing/advice")
        ok("GET /advice без списка — все открытые", r.status_code == 200 and len(r.json()["requests"]) == 2)
        r = call("GET /advice 404", "GET", "/api/housing/advice", params={"shortage_ids": [999999]})
        ok("Неизвестная запись — 404 с текстом", r.status_code == 404 and "не найдена" in r.json()["detail"], r.text)
        r = call("GET /forecast", "GET", "/api/housing/forecast", params={"date": "2026-12-12"})
        ok("GET /forecast?date=2026-12-12", r.status_code == 200 and r.json()["summary"]["expected"] == 135,
           r.text[:300])
        r = call("GET /forecast camp", "GET", "/api/housing/forecast", params={"date": "2026-12-12", "camp_id": cid})
        ok("GET /forecast с лагерем — только Лагерь 2700", r.status_code == 200 and r.json()["groups"]
           and all(g["camp_id"] == cid for g in r.json()["groups"]))
        r = call("GET /forecast прошлое", "GET", "/api/housing/forecast", params={"date": "2026-12-01"})
        ok("Прошедшая дата — 400 с текстом", r.status_code == 400 and r.json()["detail"], r.text)
        r = call("GET /forecast/overview", "GET", "/api/housing/forecast/overview", params={"days": 30})
        ok("GET /forecast/overview", r.status_code == 200 and len(r.json()["dates"]) >= 8)
        r = call("GET /forecast/compare", "GET", f"/api/housing/forecast/compare/{bid}")
        ok("GET /forecast/compare/{id}", r.status_code == 200 and r.json()["fact"]["arrivals"] == 137, r.text[:300])
        r = call("GET /forecast/compare 404", "GET", "/api/housing/forecast/compare/999999")
        ok("Неизвестная книга — 404", r.status_code == 404 and r.json()["detail"] == "Загрузка не найдена")
    ok("HTTP-вызовы не изменили базу", snapshot() == before)


# =========================================================================== книга для синтетики

HEADER = ["№", "Таб. №", "ФИО", "Пол", "Подразделение", "Должность", "Смена", "Лагерь", "Дата заезда",
          "Дата выезда", "Примечание"]


def emp(tab, fio, dep, pos, shift, camp, d1, d2, sex="М"):
    return {"Таб. №": tab, "ФИО": fio, "Пол": sex, "Подразделение": dep, "Должность": pos, "Смена": shift,
            "Лагерь": camp, "Дата заезда": d1, "Дата выезда": d2}


def make_book(arrivals: list[dict], departures: list[dict]) -> bytes:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for title, rows in (("Заезд", arrivals), ("Выезд", departures)):
        ws = wb.create_sheet(title)
        ws.append(["Список на вахту"])
        ws.append(HEADER)
        for n, r in enumerate(rows, 1):
            ws.append([n if h == "№" else r.get(h) for h in HEADER])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def main():
    print(f"База: {db.engine.url}; сегодня: {config.today()}")
    t_advice_min1()
    t_advice_apply_real()
    t_advice_zero_oop()
    t_advice_shared_bed()
    t_advice_k2()
    t_advice_n07()
    bid = t_forecast_vs_reality()
    t_g02(bid)
    t_g03()
    t_g04()
    t_http()
    print()
    print("Время ответа:")
    for label, dt in TIMES:
        print(f"  {label:55} {dt:6.2f} с")
    slow = [(l, dt) for l, dt in TIMES if dt > 5.0]
    ok("Каждый вызов укладывается в 5 с", not slow, str(slow))
    print()
    if FAILS:
        print(f"НЕ ПРОЙДЕНО: {len(FAILS)}")
        for f in FAILS:
            print("  - " + f)
        sys.exit(1)
    print("Все проверки пройдены")


if __name__ == "__main__":
    main()
