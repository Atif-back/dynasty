"""Самопроверка расселения на своей базе.

Запуск из каталога проекта (PowerShell):
    $env:DATABASE_URL='sqlite:///var/housing.db'; python -m app.housing.selfcheck
По умолчанию берётся sqlite:///var/housing.db. База пересоздаётся. При любом нарушении — код возврата 1.
"""
import io
import os
import sys

os.environ.setdefault("DATABASE_URL", "sqlite:///var/housing.db")
os.environ.setdefault("JERUY_TODAY", "2026-12-10")

from collections import Counter  # noqa: E402
from datetime import date, datetime  # noqa: E402
from pathlib import Path  # noqa: E402

import openpyxl  # noqa: E402

from app import config, db, seed  # noqa: E402
from app.housing import service as svc  # noqa: E402
from app.housing.engine import Planner, Req  # noqa: E402
from app.models import AuditLog, GuestBooking, Person, Shortage, Stay  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

FAILS: list[str] = []
D = date.fromisoformat


def ok(name: str, cond: bool, detail: str = ""):
    print(f"  [{'OK ' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILS.append(f"{name}: {detail}")


def reset():
    seed.reset(db.engine)


def excel_files() -> list[Path]:
    return sorted(config.EXCEL_DIR.glob("*.xlsx"))


def book_path(name: str) -> Path:
    return next(p for p in excel_files() if name in p.name)


def load_book(p: Path) -> dict:
    return svc.create_import(p.read_bytes(), p.name)


HEADER = ["№", "Таб. №", "ФИО", "Пол", "Подразделение", "Должность", "Смена", "Лагерь", "Дата заезда",
          "Дата выезда", "Примечание"]


def make_book(arrivals: list[dict], departures: list[dict] | None, service_rows: int = 2,
              header: list[str] = HEADER) -> bytes:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for title, rows in (("Заезд", arrivals), ("Выезд", departures)):
        if rows is None:
            continue
        ws = wb.create_sheet(title)
        for i in range(service_rows):
            ws.append([f"Служебная строка {i + 1}"])
        ws.append(header)
        for n, r in enumerate(rows, 1):
            ws.append([n if h == "№" else r.get(h) for h in header])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def emp(tab, fio, sex, dep, pos, shift, camp, d1, d2, note=None):
    return {"Таб. №": tab, "ФИО": fio, "Пол": sex, "Подразделение": dep, "Должность": pos, "Смена": shift,
            "Лагерь": camp, "Дата заезда": d1, "Дата выезда": d2, "Примечание": note}


PIO, L27 = "Пионерский лагерь", "Лагерь 2700"


def row_of(view, ext_id, sheet="arrivals"):
    return next((r for r in view[sheet] if r["ext_id"] == ext_id), None)


def active_stays(s, ext_id):
    p = s.query(Person).filter(Person.ext_id == ext_id).first()
    if not p:
        return []
    return s.query(Stay).filter(Stay.person_id == p.id, Stay.status == "active").all()


def expect_error(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except svc.ApiError as e:
        return e
    return None


# =========================================================================== сценарии


def t_control_numbers():
    print("Контрольные числа 10.12.2026 (K07, K13)")
    reset()
    with db.tx() as s:
        fr = svc.free_places(s, D("2026-12-10"))
    camps = {c["name"]: c for c in fr["camps"]}
    pio = camps["Пионерский лагерь"]
    p4 = next(b for b in pio["buildings"] if b["code"] == "П4")
    ok("Пионерский: свободно 64", pio["free"] == 64, str(pio["free"]))
    ok("П4: свободно 49", p4["free"] == 49, str(p4["free"]))
    ok("Лагерь 2700: свободна 21", camps["Лагерь 2700"]["free"] == 21, str(camps["Лагерь 2700"]["free"]))
    with db.tx() as s:
        one = svc.free_places(s, D("2026-12-10"), building="П4")
    ok("Фильтр по корпусу П4", len(one["camps"]) == 1 and one["camps"][0]["buildings"][0]["free"] == 49)


def t_book_1212():
    print("Книга 12.12 (X02–X04, X09, R08, K01, K04, K05, K06, K11, K14, A06)")
    reset()
    v = load_book(book_path("2026-12-12"))
    c = v["batch"]["counts"]
    ok("Приезжают 137", c["arrivals"] == 137, str(c["arrivals"]))
    ok("Уезжают 135", c["departures"] == 135, str(c["departures"]))
    ok("Первая запись — первый сотрудник под заголовком (X04)", v["arrivals"][0]["ext_id"] == "1003"
       and v["arrivals"][0]["row_no"] == 5, str(v["arrivals"][0]["row_no"]))
    ok("Ошибок в книге нет", c["errors"] == 0 and not v["batch"]["sheet_errors"])
    for t in ("2019", "2020"):
        r = row_of(v, t)
        ok(f"№ {t} — новичок", r is not None and r["is_new"])
    with db.tx() as s:
        n_before = s.query(Stay).count()
    v = svc.allocate_batch(v["batch"]["id"])
    with db.tx() as s:
        ok("Подбор ничего не сохраняет (K04)", s.query(Stay).count() == n_before)
    r = row_of(v, "1003")
    ok("№ 1003 получает П1-201-2", r["bed_code"] == "П1-201-2", f"{r['bed_code']} {r['reason']}")
    ok("№ 1003 — «Закреплённая»", r["method_label"] == "Закреплённая", r["method_label"])
    for t in ("2019", "2020"):
        r = row_of(v, t)
        ok(f"№ {t} имеет исход подбора", r["status"] in ("assigned", "shortage", "clarify"),
           f"{r['status']} {r['reason']}")
        print(f"      № {t}: {r['status_label']} {r['bed_code'] or ''} {r['reason']}")
    ok("Аудит предпросмотра без нарушений", v["audit"]["ok"], str(v["audit"]))
    ok("У каждой строки «Заезда» код койки или причина",
       all(r["bed_code"] or r["reason"] for r in v["arrivals"]))
    bid = v["batch"]["id"]
    v = svc.save_batch(bid)
    ok("Сохранено", v["batch"]["status"] == "saved")
    with db.tx() as s:
        room = svc.room_detail(s, "П1-201", D("2026-12-12"))
        occ = {b["code"]: (b["occupant"] or {}).get("ext_id") for b in room["beds"]}
        ok("П1-201 на 12.12: в П1-201-2 живёт 1003 (K05, K08)", occ.get("П1-201-2") == "1003", str(occ))
        n_after = s.query(Stay).filter(Stay.status == "active").count()
        p1003 = s.query(Person).filter(Person.ext_id == "1003").one()
        card = svc.person_card(s, "1003")
    ok("Карточка: способ «Закреплённая» (K12)", any(st["method_label"] == "Закреплённая" and st["bed_code"] ==
                                                   "П1-201-2" for st in card["stays"]))
    # K06: повторное сохранение той же загрузки и повторная загрузка того же файла
    svc.save_batch(bid)
    v2 = load_book(book_path("2026-12-12"))
    svc.save_batch(v2["batch"]["id"])
    with db.tx() as s:
        n2 = s.query(Stay).filter(Stay.status == "active").count()
        st = active_stays(s, "1003")
        st2019 = active_stays(s, "2019")
        sh = s.query(Shortage).filter(Shortage.status == "open").count()
    ok("K06: повторное сохранение не создаёт дублей", n2 == n_after, f"{n_after} -> {n2}")
    ok("K06: у № 1003 одно проживание на вахту", len([x for x in st if x.date_from == D("2026-12-12")]) == 1)
    ok("K06: у № 2019 одно проживание", len(st2019) == 1, str(len(st2019)))
    # K11 «Моя койка»
    with db.tx() as s:
        mb = svc.my_bed(s, p1003.id, D("2026-12-13"))
        e = expect_error(svc.my_bed, s, p1003.id, D("2027-03-01"))
    ok("K11: «Моя койка» 13.12 — П1-201-2", mb["bed_code"] == "П1-201-2" and mb["room_code"] == "П1-201", str(mb))
    ok("K11: вне проживания — 404", e is not None and e.status == 404)
    # K14, A06: CSV совпадает с экраном
    with db.tx() as s:
        text = svc.export_csv(s, bid)
        view = svc.get_import(s, bid)
    ok("CSV в UTF-8 с BOM", text.startswith("﻿"))
    lines = [ln.split(";") for ln in text.lstrip("﻿").strip().split("\r\n")]
    screen = [(r["ext_id"], r["bed_code"] or "", r["status_label"]) for r in view["arrivals"] + view["guests"]]
    csvrows = [(x[0], x[5], x[6]) for x in lines[1:]]
    ok("A06: табельные, койки и статусы CSV = экран", screen == csvrows, f"{len(screen)} vs {len(csvrows)}")
    return bid


def t_x18():
    print("X18: выезд новичка № 2019 находится по табельному номеру")
    v = load_book(book_path("2026-12-27"))
    r = row_of(v, "2019", "departures")
    v = svc.allocate_batch(v["batch"]["id"])
    r = row_of(v, "2019", "departures")
    ok("В книге 27.12 найдено проживание № 2019", r is not None and r["bed_code"] is not None,
       f"{r and r['reason']}")
    if r:
        print(f"      № 2019: {r['reason']}")


def t_all_books():
    print("A01/A02: 16 книг по порядку дат, сохранение и аудит после каждой")
    reset()
    files = excel_files()
    ok("В data/excel 16 книг", len(files) == 16, str(len(files)))
    summary, reasons = [], Counter()
    for p in files:
        v = load_book(p)
        bid = v["batch"]["id"]
        try:
            v = svc.save_batch(bid)
            saved = True
        except svc.ApiError as e:
            saved = False
            print(f"      {p.name}: {e.detail}")
            for ch in e.extra.get("audit", {}).get("checks", []):
                for x in ch["violations"][:3]:
                    print(f"        правило {x['rule']}: {x['who']} {x['bed']} {x['date']} {x['message']}")
            with db.tx() as s:
                v = svc.get_import(s, bid)
        c = v["batch"]["counts"]
        no_outcome = [r["ext_id"] for r in v["arrivals"] if r["status"] not in ("assigned", "shortage", "clarify",
                                                                               "error")]
        audit = v["audit"] or {}
        summary.append((p.name, c, saved, audit.get("ok"), len(no_outcome)))
        for r in v["arrivals"] + v["guests"]:
            if r["status"] in ("shortage", "clarify"):
                reasons[f"{r['status_label']}: {r['reason']}"] += 1
        ok(f"{p.name}: сохранено, аудит без нарушений, у всех строк есть исход",
           saved and audit.get("ok") and not no_outcome, f"saved={saved} audit={audit.get('ok')} {no_outcome[:5]}")
    print()
    print(f"      {'Книга':26} {'Заезд':>5} {'Выезд':>5} {'Назн.':>5} {'Нехв.':>5} {'Уточн.':>6} {'Ошиб.':>5} "
          f"{'Гости':>9} {'Аудит':>6}")
    tot = Counter()
    for name, c, saved, aok, _ in summary:
        print(f"      {name:26} {c['arrivals']:5} {c['departures']:5} {c['assigned']:5} {c['shortage']:5} "
              f"{c['clarify']:6} {c['errors']:5} {c['guests_assigned']:4}/{c['guests']:<4} "
              f"{'ок' if aok else 'НАРУШ'}")
        tot.update({k: c[k] for k in ("arrivals", "departures", "assigned", "shortage", "clarify", "errors",
                                      "guests", "guests_assigned")})
    print(f"      {'Итого':26} {tot['arrivals']:5} {tot['departures']:5} {tot['assigned']:5} {tot['shortage']:5} "
          f"{tot['clarify']:6} {tot['errors']:5} {tot['guests_assigned']:4}/{tot['guests']:<4}")
    if reasons:
        print("      Причины нехватки / уточнения:")
        for k, n in reasons.most_common():
            print(f"        {n} × {k}")
    with db.tx() as s:
        left = s.query(GuestBooking).filter(GuestBooking.status == "new").count()
        print(f"      Броней гостей без исхода после 16 книг: {left}")
        pl = Planner.load(s)
    from app.housing.audit import run_audit
    a = run_audit(pl)
    ok("Итоговый аудит всей базы без нарушений", a["ok"], str([(c["rule"], c["count"]) for c in a["checks"]]))


def t_excel_checks():
    print("Проверки книги X04–X17, X19 на синтетических строках")
    reset()
    # X05: нет листа
    v = svc.create_import(make_book([emp("1003", "Чотонов Данияр", "М", "Энергетика и ГЭС", "Инженер-энергетик",
                                         "Дневная", PIO, "12.12.2026", "27.12.2026")], None), "нет_выезда.xlsx")
    ok("X05: указано имя отсутствующего листа", any("«Выезд»" in e["message"] for e in v["batch"]["sheet_errors"]),
       str(v["batch"]["sheet_errors"]))
    arr = [
        emp(1003, "Чотонов Данияр", "М", "Энергетика и ГЭС", "Инженер-энергетик", "Дневная", PIO,
            datetime(2026, 12, 12), date(2026, 12, 27)),                                        # число и даты Excel
        emp(None, "Без номера", "М", "ЗИФ", "Аппаратчик", "Дневная", PIO, "12.12.2026", "27.12.2026"),     # X06
        emp("1007", "Петров Андрей", "М", "ИТ и АСУ", "Инженер связи", "Дневная", PIO, "27.12.2026", "12.12.2026"),  # X07
        emp("1009", "Мырзаканов Суйунбек", "М", "Охрана труда", "Инженер ОТиПБ", "Дневная", "Лагерь 3000",
            "12.12.2026", "27.12.2026"),                                                         # X11
        emp("1013", "Волков Николай", "М", "Ремонтная служба", "Начальник ремонтной службы", "Вечерняя", PIO,
            "12.12.2026", "27.12.2026"),                                                         # X12
        emp("1017", "Тест Пол", "X", "ЗИФ", "Аппаратчик", "Дневная", PIO, "12.12.2026", "27.12.2026"),     # X13
        emp("1019", "Тест Дата", "М", "ЗИФ", "Аппаратчик", "Дневная", PIO, "31.02.2026", ""),            # X14
        emp("3001", "Иванов Иван", "М", "ЗИФ", "Аппаратчик", "Дневная", PIO, "12.12.2026", "27.12.2026"),  # X10
        emp("3002", "Иванов Иван", "М", "ЗИФ", "Аппаратчик", "Дневная", PIO, "12.12.2026", "27.12.2026"),  # X10
        emp("3003", "Дубль Первый", "М", "ЗИФ", "Аппаратчик", "Дневная", PIO, "12.12.2026", "27.12.2026"),  # X15
        emp("3003", "Дубль Первый", "М", "ЗИФ", "Аппаратчик", "Дневная", PIO, "12.12.2026", "27.12.2026"),  # X15
        emp("1004", "Үсөнов Медер", "М", "Энергетика и ГЭС", "Инженер-энергетик", "Дневная", PIO,
            "12.12.2026", "27.12.2026"),                                                         # X16 без пересечения
        emp("1001", "Бакиев Кубан", "М", "Ремонтная служба", "Начальник ремонтной службы", "Дневная", PIO,
            "14.12.2026", "29.12.2026"),                                                         # X17
    ]
    dep = [
        emp("1004", "Үсөнов Медер", "М", "Энергетика и ГЭС", "Инженер-энергетик", "Дневная", PIO,
            "27.11.2026", "12.12.2026"),
        emp("1001", "Бакиев Кубан", "М", "Ремонтная служба", "Начальник ремонтной службы", "Дневная", PIO,
            "29.11.2026", "15.12.2026"),
    ]
    v = svc.create_import(make_book(arr, dep, service_rows=5), "Вахта_2026-12-12.xlsx")
    hdr_row = 6
    by_row = {r["row_no"]: r for r in v["arrivals"]}
    ok("X04: заголовок на 6-й строке, первая запись — строка 7", min(by_row) == hdr_row + 1, str(min(by_row)))
    r0 = by_row[7]
    ok("Таб. № числом и даты Excel разобраны", r0["ext_id"] == "1003" and r0["date_from"] == "2026-12-12"
       and not r0["errors"], str(r0["errors"]))

    def has(row_no, field, text=None):
        r = by_row[row_no]
        return any(e["field"] == field and e["blocking"] and (text is None or text in e["message"])
                   for e in r["errors"])
    ok("X06: ошибка поля «Таб. №», лист и строка", has(8, "Таб. №") and any(
        e["sheet"] == "Заезд" and e["row_no"] == 8 and e["field"] == "Таб. №" for e in v["errors"]))
    ok("X07: «Проверьте даты заезда и выезда»", has(9, "Дата выезда", "Проверьте даты заезда и выезда"))
    ok("X11: «Неизвестный лагерь»", has(10, "Лагерь", "Неизвестный лагерь"))
    ok("X12: «Неизвестная смена»", has(11, "Смена", "Неизвестная смена"))
    ok("X13: ошибка поля «Пол»", has(12, "Пол"))
    ok("X14: ошибка с именем поля даты", has(13, "Дата заезда") and has(13, "Дата выезда"))
    ok("X10: два разных сотрудника с одинаковым ФИО", not by_row[14]["errors"] and not by_row[15]["errors"])
    ok("X15: дубли с номерами строк", has(16, "Таб. №", "16, 17") and has(17, "Таб. №", "16, 17"))
    ok("X16: предупреждение со ссылкой на обе строки",
       any(w["rows"] == [18, 7] for w in by_row[18]["warnings"]) and not by_row[18]["errors"],
       str(by_row[18]["warnings"]))
    dep_by = {r["row_no"]: r for r in v["departures"]}
    ok("X17: пересечение периодов блокирует обе строки", has(19, "Дата заезда")
       and any(e["blocking"] for e in dep_by[8]["errors"]))
    v = svc.allocate_batch(v["batch"]["id"])
    by_row = {r["row_no"]: r for r in v["arrivals"]}
    ok("X08: строкам с ошибкой койка не назначена",
       all(by_row[n]["bed_code"] is None and by_row[n]["status"] == "error" for n in (8, 9, 10, 11, 12, 13, 16, 17, 19)))
    ok("X09: новички 3001/3002 получили исход", all(by_row[n]["status"] in ("assigned", "shortage", "clarify")
                                                   for n in (14, 15)))
    dep_by = {r["row_no"]: r for r in v["departures"]}
    ok("X19: строка «Выезда» с ошибкой не освобождает койку", dep_by[8]["status"] == "error"
       and dep_by[8]["bed_code"] is None)
    ok("R07: выезд 1004 освобождает П1-201-2 с 12.12", dep_by[7]["bed_code"] == "П1-201-2", dep_by[7]["reason"])

    # X19 + R07 на занятой койке: 1002 живёт в П1-201-1 до 20.12; ранний выезд 14.12 освобождает её для 1001
    reset()
    a = [emp("1001", "Бакиев Кубан", "М", "Ремонтная служба", "Начальник ремонтной службы", "Дневная", PIO,
             "14.12.2026", "29.12.2026")]
    good = [emp("1002", "Орозбеков Жаныбек", "М", "Ремонтная служба", "Начальник ремонтной службы", "Дневная", PIO,
                "05.12.2026", "14.12.2026")]
    bad = [dict(good[0], **{"Лагерь": "Неизвестный"})]
    v = svc.allocate_batch(svc.create_import(make_book(a, good), "Вахта_2026-12-14.xlsx")["batch"]["id"])
    ok("R07/R08: ранний выезд сменщика — 1001 получает закреплённую П1-201-1",
       row_of(v, "1001")["bed_code"] == "П1-201-1", str(row_of(v, "1001")))
    v = svc.allocate_batch(svc.create_import(make_book(a, bad), "Вахта_2026-12-14.xlsx")["batch"]["id"])
    r = row_of(v, "1001")
    ok("X19: выезд с ошибкой не освобождает П1-201-1", r["bed_code"] != "П1-201-1", str(r))
    print(f"      1001 при ошибочном выезде сменщика: {r['status_label']} {r['bed_code'] or ''} {r['reason']}")


def t_profiles_and_shortage():
    print("B09, B11, K03, N01–N04, A03, K09, K10 на синтетических строках")
    reset()
    arr = [emp("4001", "Сыдыкова Айгуль", "Ж", "Рудник", "Горнорабочий", "Дневная", L27, "12.12.2026", "27.12.2026"),
           emp("4002", "Экологов Тест", "М", "Экология", "Инженер-эколог", "Дневная", PIO, "12.12.2026", "27.12.2026")]
    # 8 новичков ЗИФ (рабочие, дневная) — в П2 всего 4 незакреплённые койки
    for i in range(8):
        arr.append(emp(f"41{i:02d}", f"Новичок ЗИФ {i}", "М", "ЗИФ", "Аппаратчик", "Дневная", PIO,
                       "12.12.2026", "27.12.2026"))
    v = svc.create_import(make_book(arr, []), "Вахта_2026-12-12.xlsx")
    bid = v["batch"]["id"]
    v = svc.allocate_batch(bid)
    r = row_of(v, "4001")
    ok("B09: сотрудница Лагеря 2700 — «В лагере работы нет женского этажа»",
       r["status"] == "shortage" and "В лагере работы нет женского этажа" in r["reason"], str(r["reason"]))
    r = row_of(v, "4002")
    ok("B11: неоднозначный профиль — «Уточнить профиль», койки нет", r["status"] == "clarify" and not r["bed_code"],
       f"{r['status']} {r['reason']}")
    zif = [row_of(v, f"41{i:02d}") for i in range(8)]
    st = Counter(x["status"] for x in zif)
    ok("Новички ЗИФ: часть назначена в П2, остальным не хватило", st["assigned"] >= 1 and st["shortage"] >= 1, str(st))
    ok("Назначенные — в П2 (B02)", all(x["building"] == "П2" for x in zif if x["status"] == "assigned"))
    sh_rows = [x for x in zif if x["status"] == "shortage"]
    ok("K03/A03: причина нехватки вычислена по П2", all(x["reason"].startswith("В П2 ") for x in sh_rows),
       sh_rows[0]["reason"] if sh_rows else "")
    if sh_rows:
        print(f"      Пример причины: {sh_rows[0]['reason']}")
    ok("N03: вне профиля автоматически никто не заселён",
       all(not x["out_of_profile"] for x in v["arrivals"] if x["status"] == "assigned"))
    v = svc.save_batch(bid)
    with db.tx() as s:
        shs = svc.list_shortages(s)
    ok("K02: нехватка в списке с ФИО, номером и причиной",
       all(x["full_name"] and x["ext_id"] and x["reason"] for x in shs) and len(shs) >= 3, str(len(shs)))
    target = next(x for x in shs if x["ext_id"].startswith("41"))
    with db.tx() as s:
        opts = svc.shortage_options(s, target["id"])
    oop = [o for o in opts if o["out_of_profile"]]
    ok("N01: варианты вне профиля с пометкой «Вне профиля»", bool(oop) and oop[0]["out_of_profile_label"] == "Вне профиля",
       str(opts[:3]))
    ok("N02: варианты только в своём лагере и не на женском этаже",
       all(o["building"].startswith("П") for o in opts) and all(not o["room_code"].startswith("П3-2") for o in opts))
    e = expect_error(svc.assign_shortage, target["id"], "П3-201-1")
    ok("N04: недопустимая койка отклонена с причиной", e is not None and e.status == 409, e and e.detail)
    if oop:
        res = svc.assign_shortage(target["id"], oop[0]["bed_code"])
        with db.tx() as s:
            sts = active_stays(s, target["ext_id"])
            shx = s.get(Shortage, target["id"])
            log = s.query(AuditLog).filter(AuditLog.action == "assign").count()
        ok("N04: назначено вручную, вне профиля, нехватка закрыта",
           len(sts) == 1 and sts[0].method == "manual" and sts[0].out_of_profile and shx.status == "resolved"
           and log == 1, str(res))
    # B11: уточнение профиля
    card = svc.set_profile("4002", "П1")
    ok("B11: после уточнения профиля П1 койка назначена", card["profile"]["building"] == "П1"
       and card["profile"]["source"] == "override" and bool(card["resolved"]), str(card["resolved"]))
    # K09 / K10
    with db.tx() as s:
        st = active_stays(s, "4002")[0]
        opts = svc.stay_options(s, st.id)
    target_bed = next(o["bed_code"] for o in opts)
    e = expect_error(svc.move_stay, st.id, "П3-201-1")
    ok("K10: перенос мужчины на женский этаж отклонён", e is not None and e.status == 409
       and "женщин" in e.detail.lower(), e and e.detail)
    e = expect_error(svc.move_stay, st.id, "Л1-101-1")
    ok("K10: перенос в другой лагерь отклонён", e is not None and "лагер" in e.detail, e and e.detail)
    e = expect_error(svc.move_stay, st.id, "П1-201-2")
    ok("K10: перенос на чужую закреплённую койку отклонён", e is not None and e.status == 409, e and e.detail)
    res = svc.move_stay(st.id, target_bed)
    with db.tx() as s:
        sts = active_stays(s, "4002")
        lg = s.query(AuditLog).filter(AuditLog.action == "move").all()
        card = svc.person_card(s, "4002")
    ok("K09: одно проживание — на новой койке", len(sts) == 1 and sts[0].bed_code == target_bed
       and sts[0].method == "manual", str([(x.bed_code, x.date_from, x.date_to) for x in sts]))
    ok("F13: в журнале автор, прежняя и новая койки", len(lg) == 1 and lg[0].old_bed and lg[0].new_bed == target_bed
       and lg[0].actor)
    ok("K12: способ в истории проживаний", any(x["method_label"] == "Назначена вручную" and x["status"] == "active"
                                               for x in card["stays"]))


def t_j03_women_priority():
    print("J03/R10/B05: на женском этаже одна койка — сотрудница раньше гостьи")
    reset()
    with db.tx() as s:
        pl = Planner.load(s)
    d1, d2 = D("2026-12-20"), D("2027-01-04")
    fem = [b for b in pl.beds.values() if b.female_floor and not pl.pins_by_bed.get(b.code)
           and not pl.bed_occupants(b.code, d1, d2)]
    filler = Req(ext_id="Г-X", d1=d1, d2=d2, kind="guest", full_name="Заглушка", gender="Ж",
                 camp_id=fem[0].camp_id)
    for b in fem[1:]:
        pl.add_stay(filler, b.code)
    guest = Req(ext_id="Г-Y", d1=d1, d2=d2, kind="guest", full_name="Гостья", gender="Ж", camp_id=fem[0].camp_id,
                order=0)
    worker = Req(ext_id="5001", d1=d1, d2=d2, kind="employee", full_name="Сотрудница", gender="Ж",
                 camp_id=fem[0].camp_id, shift="Дневная", department="Хозслужба", position="Горничная", order=1)
    res = pl.allocate([guest, worker])
    ok("Койку получает сотрудница", res[1].status == "assigned" and res[1].bed == fem[0].code, str(res[1]))
    ok("Гостья — «Не хватило мест»", res[0].status == "shortage", res[0].reason)
    print(f"      Гостья: {res[0].reason}")
    with db.tx() as s:
        pl = Planner.load(s)
    for b in fem[2:]:
        pl.add_stay(filler, b.code)
    res = pl.allocate([guest, worker])
    ok("При двух койках обе на женском этаже", all(r.status == "assigned" and pl.beds[r.bed].female_floor
                                                   for r in res), str([(r.status, r.bed) for r in res]))


def t_r13():
    print("R13: комната своей смены раньше пустой комнаты, далее по коду")
    reset()
    with db.tx() as s:
        pl = Planner.load(s)
    d1, d2 = D("2026-12-12"), D("2026-12-27")
    req = Req(ext_id="6001", d1=d1, d2=d2, kind="employee", full_name="Т", gender="М",
              camp_id=pl.buildings["Л2"]["camp_id"], shift="Ночная", department="Рудник", position="Взрывник")
    c = pl.candidates(req)
    ok("Есть кандидаты в Л2", bool(c) and all(x["building"] == "Л2" for x in c))
    first_empty = [i for i, x in enumerate(c) if x["room_shift"] is None]
    first_same = [i for i, x in enumerate(c) if x["room_shift"] == "Ночная"]
    ok("Койки в комнатах своей смены идут раньше пустых",
       not first_empty or not first_same or max(first_same) < min(first_empty),
       str([(x["bed_code"], x["room_shift"]) for x in c[:6]]))


def t_audit_blocks():
    print("A02: нарушение в плане блокирует сохранение")
    reset()
    with db.tx() as s:
        pl = Planner.load(s)
        bad_bed = next(b.code for b in sorted(pl.beds.values(), key=lambda b: b.code)
                       if b.female_floor and not pl.pins_by_bed.get(b.code))
        p = s.query(Person).filter(Person.ext_id == "1003").one()
        s.add(Stay(person_id=p.id, bed_code=bad_bed, date_from=D("2027-03-01"), date_to=D("2027-03-05"),
                   method="manual", status="active"))
    with db.tx() as s:
        n0 = s.query(Stay).count()
    v = load_book(book_path("2026-12-12"))
    e = expect_error(svc.save_batch, v["batch"]["id"])
    checks = {c["rule"]: c for c in (e.extra.get("audit", {}).get("checks", []) if e else [])}
    ok("409 с отчётом аудита", e is not None and e.status == 409 and len(checks) == 7, e and e.detail)
    ok("Правило 4 — нарушение с человеком, койкой и датой", bool(checks) and checks[4]["count"] == 1
       and checks[4]["violations"][0]["bed"] == bad_bed and checks[4]["violations"][0]["date"] == "2027-03-01")
    ok("Остальные правила — без нарушений", bool(checks) and all(c["ok"] for r, c in checks.items() if r != 4),
       str([(r, c["count"]) for r, c in checks.items()]))
    with db.tx() as s:
        ok("Ничего не сохранено", s.query(Stay).count() == n0)
        view = svc.get_import(s, v["batch"]["id"])
        lst = svc.list_imports(s)
    ok("Загрузка осталась в предпросмотре, отчёт аудита виден", view["batch"]["status"] == "preview"
       and view["audit"] and not view["audit"]["ok"])
    ok("GET /imports — список загрузок", len(lst) == 1 and lst[0]["counts"]["arrivals"] == 137)


def t_http():
    print("HTTP через TestClient (вход, импорт, 409 с аудитом не требуется)")
    from fastapi.testclient import TestClient
    from app.main import app
    reset()
    with TestClient(app) as cl:
        r = cl.get("/api/housing/free")
        ok("Без входа — 401", r.status_code == 401)
        tok = cl.post("/api/login", json={"role": "commandant"}).json()["token"]
        h = {"Authorization": f"Bearer {tok}"}
        p = book_path("2026-12-12")
        r = cl.post("/api/housing/imports", files={"file": (p.name, p.read_bytes(),
                                                            "application/vnd.openxmlformats-officedocument."
                                                            "spreadsheetml.sheet")}, headers=h)
        ok("POST /imports", r.status_code == 200 and r.json()["batch"]["counts"]["arrivals"] == 137, r.text[:200])
        bid = r.json()["batch"]["id"]
        r = cl.post(f"/api/housing/imports/{bid}/allocate", headers=h)
        ok("POST /imports/{id}/allocate", r.status_code == 200)
        r = cl.post(f"/api/housing/imports/{bid}/save", headers=h)
        ok("POST /imports/{id}/save", r.status_code == 200 and r.json()["batch"]["status"] == "saved")
        r = cl.get(f"/api/housing/imports/{bid}/export.csv", headers=h)
        ok("GET export.csv — text/csv UTF-8", r.status_code == 200 and "text/csv" in r.headers["content-type"])
        r = cl.get("/api/housing/free", params={"date": "2026-12-10"}, headers=h)
        ok("GET /free", r.status_code == 200 and r.json()["camps"][0]["free"] in (64, 21))
        r = cl.get("/api/housing/rooms/П1-201", params={"date": "2026-12-13"}, headers=h)
        ok("GET /rooms/П1-201", r.status_code == 200 and r.json()["beds"][1]["occupant"]["ext_id"] == "1003")
        r = cl.get("/api/housing/people", params={"q": "чотонов"}, headers=h)
        ok("GET /people?q= (без учёта регистра)", r.status_code == 200 and len(r.json()) >= 1)
        r = cl.get("/api/housing/people/1003", headers=h)
        ok("GET /people/1003", r.status_code == 200 and r.json()["pin"]["bed_code"] == "П1-201-2")
        r = cl.get("/api/housing/shortages", headers=h)
        ok("GET /shortages", r.status_code == 200)
        r = cl.get("/api/housing/log", headers=h)
        ok("GET /log", r.status_code == 200 and r.json()[0]["action"] == "import_save")
        r = cl.post("/api/housing/stays/999999/move", json={"bed_code": "П1-101-1"}, headers=h)
        ok("Ошибка — {detail} по-русски", r.status_code == 404 and r.json()["detail"] == "Проживание не найдено")
        wt = cl.post("/api/login", json={"role": "worker", "login": "1003"}).json()["token"]
        r = cl.get("/api/housing/my-bed", params={"date": "2026-12-13"}, headers={"Authorization": f"Bearer {wt}"})
        ok("GET /my-bed (вахтовик)", r.status_code == 200 and r.json()["bed_code"] == "П1-201-2", r.text)
        r = cl.get("/api/housing/free", headers={"Authorization": f"Bearer {wt}"})
        ok("Вахтовику экран коменданта закрыт — 403", r.status_code == 403)


def main():
    print(f"База: {db.engine.url}; сегодня: {config.today()}")
    t_control_numbers()
    t_book_1212()
    t_x18()
    t_excel_checks()
    t_profiles_and_shortage()
    t_j03_women_priority()
    t_r13()
    t_audit_blocks()
    t_http()
    t_all_books()   # последним: база остаётся в состоянии после 16 книг
    print()
    if FAILS:
        print(f"НЕ ПРОЙДЕНО: {len(FAILS)}")
        for f in FAILS:
            print("  - " + f)
        sys.exit(1)
    print("Все проверки пройдены")


if __name__ == "__main__":
    main()
