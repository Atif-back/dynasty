"""Самопроверка модуля «Запись на спорт».

Запуск (PowerShell, из каталога проекта):
    $env:DATABASE_URL='sqlite:///var/sport.db'; python -m app.sport.selfcheck
    python -m app.sport.selfcheck --no-race      # без гонки через HTTP

База из DATABASE_URL сбрасывается к исходному состоянию (утро 10.12.2026). «Сейчас» фиксируется:
JERUY_TODAY=2026-12-10, JERUY_NOW=2026-12-10T09:00. Гонка (A04, J04) идёт на отдельной базе
var/sport_race.db через uvicorn на порту 8102 (см. app/sport/race.py).
При любом нарушении — код выхода 1.
"""
import os
import sys
from datetime import date, datetime

os.environ.setdefault("DATABASE_URL", "sqlite:///var/sport.db")
os.environ["JERUY_TODAY"] = "2026-12-10"
os.environ["JERUY_NOW"] = "2026-12-10T09:00"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import delete, func, select  # noqa: E402

from .. import auth, db as dbm, seed  # noqa: E402
from ..main import app  # noqa: E402
from ..models import Bed, Camp, Person, SportBooking, SportFacility, SportSession, SportSlot, Stay  # noqa: E402
from . import rules, service  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
D = date.fromisoformat
NOW = datetime.fromisoformat("2026-12-10T09:00")


def check(name: str, cond: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(cond), detail))
    print(f"  [{'OK' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    return bool(cond)


# ---------------------------------------------------------------- чистые правила

def ctx(**kw) -> rules.Ctx:
    base = dict(person_camp_id=1, shift="Дневная", stays=[(D("2026-12-05"), D("2026-12-20"))],
                horizon=D("2026-12-08"), arrival_time="12:00", departure_time="12:00", slot_camp_id=1,
                day=D("2026-12-11"), start="06:00", end="07:30")
    base.update(kw)
    return rules.Ctx(**base)


def ev(**kw) -> rules.Decision:
    return rules.evaluate(ctx(**kw))


def pure_rules():
    print("Правила допуска (app/sport/rules.py)")
    # V09 — пример из ТЗ «Полный день в лагере»
    day = [ev(start=s, end=e).code for s, e in (("06:00", "07:30"), ("17:00", "19:00"), ("20:30", "22:30"))]
    check("V09 дневная смена: 06:00–07:30 и 20:30–22:30 доступны, 17:00–19:00 закрыто", day == ["V01", "V09", "V01"], str(day))
    night = [ev(shift="Ночная", start=s, end=e).code for s, e in (("06:00", "07:30"), ("17:00", "19:00"), ("20:30", "22:30"))]
    check("V09 ночная смена: наоборот", night == ["V09", "V01", "V09"], str(night))
    check("V09 причина «В это время у вас рабочая смена»", ev(start="17:00", end="19:00").reason == "В это время у вас рабочая смена")
    touch = [ev(start="20:00", end="21:00").ok, ev(start="07:00", end="08:00").ok, ev(start="07:00", end="08:01").ok,
             ev(shift="Ночная", start="19:00", end="20:00").ok, ev(shift="Ночная", start="08:00", end="09:00").ok]
    check("V09 касание границы смены допустимо, пересечение на минуту — нет", touch == [True, True, False, True, True], str(touch))
    # V08 — день заезда / выезда
    arr = [ev(day=D("2026-12-05"), start=s, end=e).code for s, e in (("06:00", "07:30"), ("20:30", "22:30"))]
    check("V08 приезд 12:00: утренний слот дня заезда закрыт даже для дневной смены, вечерний открыт", arr == ["V08", "V01"], str(arr))
    check("V08 причина «Занятие вне времени пребывания»", ev(day=D("2026-12-05")).reason == "Занятие вне времени пребывания")
    dep = [ev(day=D("2026-12-20"), start=s, end=e).code for s, e in (("06:00", "07:30"), ("20:30", "22:30"))]
    check("V08 день выезда 12:00: утро доступно, вечер закрыт", dep == ["V01", "V08"], str(dep))
    b = [ev(day=D("2026-12-05"), arrival_time="06:00").ok, ev(day=D("2026-12-20"), departure_time="07:30").ok,
         ev(day=D("2026-12-20"), departure_time="07:29").ok]
    check("V08/V07 начало ровно в момент приезда и конец ровно в момент отъезда допустимы", b == [True, True, False], str(b))
    # V03 / V05 / V02 / V04
    st = [(D("2026-11-27"), D("2026-12-12"))]
    r = ev(stays=st, day=D("2026-12-20"), start="20:30", end="22:30")
    check("V05 дни дома, следующий заезд расчётный",
          r.code == "V05" and r.by_schedule and r.reason == "Вы на вахте с 27.12 (по графику). Запись откроется с началом вахты", r.reason)
    r = ev(stays=st + [(D("2026-12-27"), D("2027-01-11"))], horizon=D("2026-12-27"), day=D("2026-12-20"), start="20:30", end="22:30")
    check("V05 дни дома, следующий заезд фактический (без пометки)",
          r.code == "V05" and not r.by_schedule and r.reason == "Вы на вахте с 27.12. Запись откроется с началом вахты", r.reason)
    r = ev(stays=st, day=D("2026-12-28"), start="20:30", end="22:30")
    check("V03 данных на период нет — цикл 15/15, пометка «по графику»", r.ok and r.code == "V03" and r.by_schedule, f"{r}")
    r1 = ev(stays=st, day=D("2027-01-11"), start="06:00", end="07:30")
    r2 = ev(stays=st, day=D("2027-01-11"), start="20:30", end="22:30")
    r3 = ev(stays=st, day=D("2027-01-15"), start="20:30", end="22:30")
    r4 = ev(stays=st, day=D("2027-01-27"), start="20:30", end="22:30")
    check("V03 расчётный выезд 11.01 12:00 и следующий цикл 26.01",
          r1.ok and r2.code == "V08" and r3.code == "V05" and "26.01 (по графику)" in r3.reason and r4.ok and r4.by_schedule,
          f"{r1.code},{r2.code},{r3.reason},{r4.code}")
    r = ev(stays=st, horizon=D("2026-12-27"), day=D("2026-12-28"), start="20:30", end="22:30")
    check("V02 книга на заезд 27.12 загружена, заселения нет — запись закрыта, график не подменяет",
          r.code == "V02" and not r.ok and not r.by_schedule, r.reason)
    r = ev(stays=[], day=D("2026-12-11"), start="20:30", end="22:30")
    check("V04 нет ни проживания, ни заезда — «Нет данных о вахте»", r.code == "V04" and r.reason == "Нет данных о вахте", r.reason)
    # V06
    fut = [(D("2026-12-12"), D("2026-12-27"))]
    r = ev(stays=fut, horizon=D("2026-12-12"), day=D("2026-12-14"), start="20:30", end="22:30", now=NOW)
    check("V06 сотрудник дома — запись на следующую вахту закрыта",
          r.code == "V06" and r.reason == "Вы на вахте с 12.12. Запись откроется с началом вахты", r.reason)
    r = ev(stays=fut, horizon=D("2026-12-12"), day=D("2026-12-14"), start="20:30", end="22:30",
           now=datetime.fromisoformat("2026-12-12T13:00"))
    check("V06 после приезда запись открыта", r.ok, r.code)
    r = ev(stays=[(D("2026-11-20"), D("2026-12-05"))], day=D("2026-12-21"), start="20:30", end="22:30", now=NOW)
    check("V06 по графику: дома сейчас, вахта с 20.12 расчётная",
          r.code == "V06" and r.by_schedule and "20.12 (по графику)" in r.reason, r.reason)
    # S12, S13, S14, S06, S07
    check("S12 занятие другого лагеря", ev(slot_camp_id=2).code == "camp")
    r = ev(start="21:00", end="22:30", other_bookings=[("20:30", "22:30")])
    check("S13 пересечение со своей записью", r.code == "S13" and r.reason == "В это время у вас другое занятие", r.reason)
    check("S14 конец одного = начало другого — можно", ev(start="22:30", end="23:30", other_bookings=[("20:30", "22:30")]).ok)
    check("S06 повторная запись", ev(already_booked=True).code == "already")
    check("S07 мест нет", ev(remaining=0).reason == "Мест нет")
    check("Занятие уже началось — запись закрыта",
          ev(now=datetime.fromisoformat("2026-12-11T06:30")).code == "past")


# ---------------------------------------------------------------- API

def run_api():
    print("API /api/sport (TestClient, база " + dbm.engine.url.render_as_string() + ")")
    seed.reset(dbm.engine)
    c = TestClient(app)
    # Своя сессия проверки — без BEGIN IMMEDIATE, чтобы чтение не держало блокировку записи SQLite,
    # пока запросы к API идут через приложение.
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    url = dbm.engine.url.render_as_string(hide_password=False)
    check_engine = create_engine(url, connect_args={"timeout": 30}) if url.startswith("sqlite") else dbm.engine
    db = Session(check_engine, expire_on_commit=False, autoflush=False)

    def hdr(p: Person) -> dict:
        return {"Authorization": "Bearer " + auth.make_token(auth.user_for(db, "worker", p.ext_id))}

    def hdr_role(role: str, login: str = "") -> dict:
        return {"Authorization": "Bearer " + auth.make_token(auth.user_for(db, role, login))}

    def slot(fac: str, camp_id: int, d: date, start: str) -> SportSlot:
        return db.execute(select(SportSlot).join(SportFacility, SportFacility.id == SportSlot.facility_id)
                          .where(SportFacility.name == fac, SportFacility.camp_id == camp_id,
                                 SportSlot.weekday == d.weekday(), SportSlot.start == start)).scalars().one()

    def item(sched: dict, slot_id: int) -> dict:
        return next(i for i in sched["items"] if i["slot_id"] == slot_id)

    def sched(p: Person, d: str) -> dict:
        r = c.get(f"/api/sport/schedule?date={d}", headers=hdr(p))
        assert r.status_code == 200, r.text
        return r.json()

    def book(p: Person, s: SportSlot, d: str):
        return c.post("/api/sport/bookings", json={"slot_id": s.id, "date": d}, headers=hdr(p))

    def stays_of(p):
        return sorted((s.date_from, s.date_to) for s in db.scalars(select(Stay).where(Stay.person_id == p.id)))

    def people(where, n=1):
        out = []
        for p in db.scalars(select(Person).where(Person.kind == "employee", *where).order_by(Person.ext_id)):
            out.append(p)
        return out

    camp1 = db.scalar(select(Camp.id).where(Camp.name == "Пионерский лагерь"))
    camp2 = db.scalar(select(Camp.id).where(Camp.name == "Лагерь 2700"))
    FRI, SAT, MON = "2026-12-11", "2026-12-12", "2026-12-14"
    volley = slot("Волейбол", camp1, D(FRI), "21:00")
    fac_v = db.get(SportFacility, volley.facility_id)
    # допущенные на волейбол в пятницу (на вахте сейчас и в пятницу, вне смены)
    elig = []
    for p in people([Person.camp_id == camp1]):
        if service.PersonCtx(db, p.id).decide(volley, fac_v, D(FRI), [], None, NOW).ok:
            elig.append(p)
        if len(elig) >= 20:
            break
    check("Подобраны допущенные сотрудники на волейбол 11.12", len(elig) >= 20, f"{len(elig)}")

    # S01, S02, S03
    s = sched(elig[0], FRI)
    check("S01 в расписании только занятия своего лагеря", s["items"] and all(i["camp_id"] == camp1 for i in s["items"]),
          f"{len(s['items'])} занятий")
    check("S02 занятия по дню недели (пятница)", all(i["weekday"] == 4 for i in s["items"]) and
          {i["facility"] for i in s["items"]} == {"Фитнес-зал", "Волейбол"})
    it = item(s, volley.id)
    check("S03 в карточке вид спорта, дата и время начала", it["facility"] == "Волейбол" and it["date"] == FRI and it["start"] == "21:00")
    check("S04 исходно остаток = лимит 14", it["remaining"] == 14 and it["capacity"] == 14, f"{it['remaining']}")

    # Пример из ТЗ: 13 записаны → 1 место → запись → 0 → отмена → 1
    codes = [book(p, volley, FRI).status_code for p in elig[:13]]
    check("13 записей на волейбол 11.12", codes == [201] * 13, str(codes))
    it = item(sched(elig[13], FRI), volley.id)
    check("S04 при 13 записанных виден остаток 1 и кнопка «Записаться»", it["remaining"] == 1 and it["can_book"], f"{it['remaining']}")
    r = book(elig[13], volley, FRI)
    check("S05 запись на последнее место", r.status_code == 201, r.text[:120])
    b14 = r.json()["booking_id"]
    it = item(sched(elig[13], FRI), volley.id)
    check("После записи остаток 0, занятие отмечено как моё", it["remaining"] == 0 and it["my_booking_id"] == b14)
    it = item(sched(elig[14], FRI), volley.id)
    check("S07 другой сотрудник видит «Мест нет»", not it["can_book"] and it["reason"] == "Мест нет", it["reason"])
    r = book(elig[14], volley, FRI)
    check("S07 сервер отвечает «Мест нет»", r.status_code == 409 and r.json()["detail"] == "Мест нет", r.text)
    r = c.delete(f"/api/sport/bookings/{b14}", headers=hdr(elig[13]))
    check("S10 отмена до начала занятия", r.status_code == 200, r.text)
    it = item(sched(elig[14], FRI), volley.id)
    check("После отмены снова доступно 1 место", it["remaining"] == 1 and it["can_book"], f"{it['remaining']}")
    r = c.delete(f"/api/sport/bookings/{b14}", headers=hdr(elig[13]))
    check("Повторная отмена той же записи — 404, счётчик не уходит в минус", r.status_code == 404)
    r = c.delete(f"/api/sport/bookings/{db.scalar(select(SportBooking.id).where(SportBooking.person_id == elig[0].id))}",
                 headers=hdr(elig[1]))
    check("Чужую запись отменить нельзя", r.status_code == 404)

    # S06
    r = book(elig[0], volley, FRI)
    n = db.scalar(select(func.count(SportBooking.id)).where(SportBooking.person_id == elig[0].id,
                                                            SportBooking.slot_id == volley.id, SportBooking.day == D(FRI)))
    check("S06 повторное «Записаться» — одна запись", r.status_code == 409 and n == 1, f"{r.status_code} {r.json()['detail']}, строк {n}")

    # S11
    it = item(sched(elig[0], "2026-12-18"), volley.id)
    check("S11 записи 11.12 не уменьшают остаток 18.12", it["remaining"] == 14, f"{it['remaining']}")

    # S12
    fit2 = slot("Фитнес-зал", camp2, D(FRI), "20:30")
    r = book(elig[0], fit2, FRI)
    n = db.scalar(select(func.count(SportBooking.id)).where(SportBooking.slot_id == fit2.id))
    check("S12 запись в занятие другого лагеря отклонена, имени в списке нет",
          r.status_code == 403 and r.json()["detail"] == "Занятие другого лагеря" and n == 0, r.text)

    # S13 / S14
    fit1_eve = slot("Фитнес-зал", camp1, D(FRI), "20:30")
    r = book(elig[0], fit1_eve, FRI)
    check("S13 пересечение с другой своей записью", r.status_code == 409 and r.json()["detail"] == "В это время у вас другое занятие", r.text)
    tmp = SportSlot(facility_id=fit1_eve.facility_id, weekday=4, start="22:30", end="23:30", kind="Проверка S14")
    db.add(tmp)
    db.commit()
    r = book(elig[0], tmp, FRI)
    check("S14 занятие с началом в минуту окончания другого — запись разрешена", r.status_code == 201, r.text[:120])
    if r.status_code == 201:
        c.delete(f"/api/sport/bookings/{r.json()['booking_id']}", headers=hdr(elig[0]))
    db.execute(delete(SportSession).where(SportSession.slot_id == tmp.id))
    db.delete(tmp)
    db.commit()

    # S09
    r = c.get("/api/sport/bookings/my", headers=hdr(elig[0]))
    my = r.json()
    check("S09 «Мои записи» показывают волейбол 11.12",
          r.status_code == 200 and any(m["slot_id"] == volley.id and m["date"] == FRI for m in my), f"{len(my)} записей")

    # V09 через API
    fit1_mid = slot("Фитнес-зал", camp1, D(FRI), "17:00")
    fit1_am = slot("Фитнес-зал", camp1, D(FRI), "06:00")
    r = book(elig[1], fit1_mid, FRI)
    check("V09 API: дневная смена, 17:00–19:00 — «В это время у вас рабочая смена»",
          r.status_code == 409 and r.json()["detail"] == "В это время у вас рабочая смена", r.text)
    r = book(elig[1], fit1_am, FRI)
    check("V09 API: дневная смена, 06:00–07:30 — запись", r.status_code == 201, r.text[:120])
    night = None
    for p in people([Person.camp_id == camp1, Person.shift == "Ночная"]):
        if any(f <= D("2026-12-10") and t >= D("2026-12-12") for f, t in stays_of(p)):
            night = p
            break
    r1, r2 = book(night, fit1_am, FRI), book(night, fit1_mid, FRI)
    check("V09 API: ночная смена, 06:00 закрыто, 17:00–19:00 — запись",
          r1.status_code == 409 and r1.json()["detail"] == "В это время у вас рабочая смена" and r2.status_code == 201,
          f"{r1.status_code} {r2.status_code}")

    # V08 через API: выезд 12.12 в 12:00
    leavers = [p for p in people([Person.camp_id == camp1, Person.shift == "Дневная"])
               if stays_of(p) == [(D("2026-11-27"), D("2026-12-12"))]]
    lv, lv2 = leavers[0], leavers[1]
    sat_am, sat_eve = slot("Фитнес-зал", camp1, D(SAT), "06:00"), slot("Фитнес-зал", camp1, D(SAT), "20:30")
    r1, r2 = book(lv, sat_am, SAT), book(lv, sat_eve, SAT)
    check("V08 API: день выезда — утро доступно, вечер «Занятие вне времени пребывания»",
          r1.status_code == 201 and r2.status_code == 409 and r2.json()["detail"] == "Занятие вне времени пребывания",
          f"{r1.status_code} {r2.status_code} {r2.json().get('detail')}")

    # V07: настройки лагеря
    r = c.get("/api/sport/camps", headers=hdr_role("commandant"))
    check("V07 начальные значения 12:00 / 12:00",
          r.status_code == 200 and all(x["arrival_time"] == "12:00" and x["departure_time"] == "12:00" for x in r.json()))
    r = c.put(f"/api/sport/camps/{camp1}", json={"departure_time": "22:30"}, headers=hdr(lv))
    check("V07 вахтовик не меняет настройки лагеря", r.status_code == 403)
    r = c.put(f"/api/sport/camps/{camp1}", json={"departure_time": "25:00"}, headers=hdr_role("commandant"))
    check("V07 неверное время отклонено", r.status_code == 422)
    r = c.put(f"/api/sport/camps/{camp1}", json={"departure_time": "22:30"}, headers=hdr_role("commandant"))
    r2 = book(lv, sat_eve, SAT)
    check("V07/V08 отъезд 22:30 — занятие до 22:30 в день выезда разрешено (касание)",
          r.status_code == 200 and r.json()["departure_time"] == "22:30" and r2.status_code == 201, r2.text[:120])
    c.put(f"/api/sport/camps/{camp1}", json={"arrival_time": "12:00", "departure_time": "12:00"}, headers=hdr_role("commandant"))

    # V05 / V03 по графику через API
    it = item(sched(lv2, "2026-12-20"), slot("Фитнес-зал", camp1, D("2026-12-20"), "20:30").id)
    check("V05 API: дни дома — «Вы на вахте с 27.12 (по графику). Запись откроется с началом вахты»",
          not it["can_book"] and it["reason"] == "Вы на вахте с 27.12 (по графику). Запись откроется с началом вахты"
          and it["by_schedule"], it["reason"])
    mon28 = slot("Волейбол", camp1, D("2026-12-28"), "21:00")
    r = book(lv2, mon28, "2026-12-28")
    check("V03 API: за горизонтом данных запись по графику 15/15 с пометкой",
          r.status_code == 201 and r.json()["by_schedule"] is True, r.text[:120])
    s28 = sched(lv2, "2026-12-28")
    check("V03 API: в расписании пометка «по графику»", s28["presence"]["by_schedule"] and item(s28, mon28.id)["by_schedule"])

    # V04
    nodata = [p for p in people([Person.camp_id == camp1, Person.shift == "Дневная"]) if not stays_of(p)]
    nd = nodata[0]
    it = item(sched(nd, FRI), volley.id)
    r = book(nd, fit1_am, FRI)
    check("V04 API: «Нет данных о вахте»", it["reason"] == "Нет данных о вахте" and r.status_code == 409
          and r.json()["detail"] == "Нет данных о вахте", it["reason"])

    # V06 и V05 (фактическая дата): сохраняем «книгу на 12.12» — проживание сотрудника без данных
    bed = db.scalar(select(Bed.code).where(Bed.camp_id == camp1))
    st6 = Stay(person_id=nd.id, bed_code=bed, date_from=D("2026-12-12"), date_to=D("2026-12-27"), method="manual")
    db.add(st6)
    db.commit()
    mon_v = slot("Волейбол", camp1, D(MON), "21:00")
    r = book(nd, mon_v, MON)
    check("V06 API: сотрудник дома — «Вы на вахте с 12.12. Запись откроется с началом вахты»",
          r.status_code == 409 and r.json()["detail"] == "Вы на вахте с 12.12. Запись откроется с началом вахты", r.text)
    it = item(sched(nd, FRI), volley.id)
    check("V05 API: до заезда — фактическая дата без пометки",
          it["reason"] == "Вы на вахте с 12.12. Запись откроется с началом вахты" and not it["by_schedule"], it["reason"])
    os.environ["JERUY_NOW"] = "2026-12-12T13:00"
    r = book(nd, mon_v, MON)
    check("V06 API: после приезда (12.12 13:00) запись открыта", r.status_code == 201, r.text[:120])
    os.environ["JERUY_NOW"] = "2026-12-10T09:00"

    # V02: «книга на 27.12» сохранена (есть заезд 27.12), у lv заселения нет
    other = leavers[2]
    st27 = Stay(person_id=other.id, bed_code=bed, date_from=D("2026-12-27"), date_to=D("2027-01-11"), method="manual")
    db.add(st27)
    db.commit()
    it = item(sched(lv, "2026-12-28"), mon28.id)
    check("V02 API: данные на 27.12 загружены, заселения нет — запись закрыта без графика",
          not it["can_book"] and it["code"] == "V02" and not it["by_schedule"], it["reason"])
    it = item(sched(other, "2026-12-20"), slot("Фитнес-зал", camp1, D("2026-12-20"), "20:30").id)
    check("V05 API: следующий заезд сохранён — «Вы на вахте с 27.12. …» без пометки",
          it["reason"] == "Вы на вахте с 27.12. Запись откроется с началом вахты" and not it["by_schedule"], it["reason"])
    r = book(other, mon28, "2026-12-28")
    check("V01 API: на будущей сохранённой вахте запись по данным (без пометки)",
          r.status_code == 201 and r.json()["by_schedule"] is False, r.text[:120])
    c.delete(f"/api/sport/bookings/{r.json().get('booking_id')}", headers=hdr(other))
    db.execute(delete(Stay).where(Stay.id.in_([st6.id, st27.id])))
    db.commit()

    # T01–T05
    hi = hdr_role("instructor", "Касымов Улан")
    r = c.get("/api/sport/instructor/slots", headers=hi)
    names = {f["name"] for f in r.json()["facilities"]}
    check("T01 «Мои занятия»: объекты, где он инструктор", r.status_code == 200 and names == {"Футбол", "Волейбол"}, str(names))
    r = c.get("/api/sport/instructor/slots", headers=hdr_role("instructor", "Осмонов Медер"))
    check("T01 другой инструктор видит только свои объекты", {f["name"] for f in r.json()["facilities"]} == {"Фитнес-зал"})
    r = c.get(f"/api/sport/instructor/session?slot_id={volley.id}&date={FRI}", headers=hi)
    ses = r.json()
    ids = [p["ext_id"] for p in ses["participants"]]
    check("T02 список записанных на занятие и дату", r.status_code == 200 and len(ids) == 13 and len(set(ids)) == 13
          and set(ids) == {p.ext_id for p in elig[:13]}, f"{len(ids)} участников")
    target = ses["participants"][0]
    r = c.post(f"/api/sport/instructor/bookings/{target['booking_id']}/attended", json={"attended": True}, headers=hi)
    check("T03 отметка «Пришёл»", r.status_code == 200 and r.json()["attended"] is True)
    ses2 = c.get(f"/api/sport/instructor/session?slot_id={volley.id}&date={FRI}", headers=hi).json()
    p2 = next(p for p in ses2["participants"] if p["booking_id"] == target["booking_id"])
    check("T04 после повторного открытия отметка сохраняется", p2["attended"] is True and ses2["attended_count"] == 1)
    check("Отметка не меняет число мест", ses2["remaining"] == ses["remaining"] == 1 and ses2["booked"] == 13)
    r = c.post(f"/api/sport/instructor/bookings/{target['booking_id']}/attended", json={"attended": True},
               headers=hdr_role("instructor", "Осмонов Медер"))
    check("Чужой инструктор не ставит отметку", r.status_code == 404)
    r = c.post(f"/api/sport/instructor/bookings/{target['booking_id']}/attended", json={"attended": False}, headers=hi)
    ses3 = c.get(f"/api/sport/instructor/session?slot_id={volley.id}&date={FRI}", headers=hi).json()
    p3 = next(p for p in ses3["participants"] if p["booking_id"] == target["booking_id"])
    check("T05 снятие ошибочной отметки", r.status_code == 200 and p3["attended"] is False and ses3["remaining"] == 1)
    r = c.get(f"/api/sport/schedule?date={FRI}", headers=hi)
    check("Расписание вахтовика недоступно инструктору", r.status_code == 403)

    # S10: после начала отменить нельзя
    os.environ["JERUY_NOW"] = "2026-12-11T21:05"
    bid = db.scalar(select(SportBooking.id).where(SportBooking.person_id == elig[0].id, SportBooking.slot_id == volley.id))
    r = c.delete(f"/api/sport/bookings/{bid}", headers=hdr(elig[0]))
    check("S10 после начала занятия отмена отклонена", r.status_code == 409, r.json().get("detail", ""))
    r = book(elig[14], volley, FRI)
    check("Запись на начавшееся занятие отклонена", r.status_code == 409 and r.json()["detail"] == "Занятие уже началось", r.text)
    os.environ["JERUY_NOW"] = "2026-12-10T09:00"

    # Счётчики и записи не расходятся
    db.expire_all()
    bad = []
    for ss in db.scalars(select(SportSession)):
        cnt = db.scalar(select(func.count(SportBooking.id)).where(SportBooking.slot_id == ss.slot_id, SportBooking.day == ss.day))
        if cnt != ss.booked or ss.booked > ss.capacity:
            bad.append((ss.slot_id, ss.day.isoformat(), ss.booked, cnt))
    orphans = db.scalar(select(func.count(SportBooking.id)).where(
        ~select(SportSession.slot_id).where(SportSession.slot_id == SportBooking.slot_id,
                                            SportSession.day == SportBooking.day).exists()))
    check("Счётчики SportSession совпадают с числом записей", not bad and orphans == 0,
          f"сеансов {db.scalar(select(func.count()).select_from(SportSession))}, расхождений {len(bad)} {bad[:3]}")

    # F11: статистика по лагерю и часу
    r = c.get(f"/api/sport/instructor/stats?camp_id={camp1}&date={FRI}&hour=21", headers=hi)
    st = r.json() if r.status_code == 200 else {}
    vrow = next((i for i in st.get("items", []) if i["slot_id"] == volley.id), None)
    check("F11 статистика «Пионерский», 11.12, 21:00: волейбол — лимит 14, записано 13, пришло 0",
          vrow is not None and vrow["capacity"] == 14 and vrow["booked"] == 13 and vrow["attended"] == 0
          and all(i["camp_id"] == camp1 for i in st["items"]), str(vrow and {k: vrow[k] for k in ("booked", "attended", "status")}))
    r = c.get(f"/api/sport/instructor/stats?camp_id={camp1}&date={FRI}", headers=hdr(elig[0]))
    check("F11 статистика недоступна вахтовику", r.status_code == 403)

    # Время показа: при JERUY_TODAY/JERUY_NOW они важнее сохранённого времени показа
    from .. import clock
    os.environ["JERUY_CLOCK_FILE"] = str(clock.config.ROOT / "var" / "sport_selfcheck_clock.json")
    hc = hdr_role("commandant")
    r0 = c.get("/api/clock")
    r1 = c.put("/api/clock", json={"now": "2026-12-11T18:30"}, headers=hdr(elig[0]))
    r2 = c.put("/api/clock", json={"now": "2026-12-11T18:30"}, headers=hc)
    r3 = c.get("/api/sport/now", headers=hdr(elig[0]))
    check("Время показа: GET без входа, PUT только комендант, переменные окружения важнее",
          r0.status_code == 200 and r1.status_code == 403 and r2.status_code == 200
          and r2.json()["show"] == "2026-12-11T18:30" and r3.json()["now"] == "2026-12-10T09:00" and r3.json()["source"] == "env",
          f"{r0.status_code} {r1.status_code} {r2.status_code} {r3.json()}")
    saved = {k: os.environ.pop(k) for k in ("JERUY_TODAY", "JERUY_NOW")}
    try:
        n1 = c.get("/api/clock").json()
        s1 = c.get("/api/sport/schedule", headers=hdr(elig[0])).json()
        r4 = c.delete("/api/clock", headers=hc)
        n2 = c.get("/api/clock").json()
    finally:
        os.environ.update(saved)
        clock.clear_show_time()
    check("Время показа без переменных окружения: «сейчас» = 11.12 18:30, расписание на 11.12; DELETE — часы сервера",
          n1["source"] == "show" and n1["now"] == "2026-12-11T18:30" and s1["date"] == FRI and s1["now"] == "2026-12-11T18:30"
          and r4.status_code == 200 and n2["source"] == "real", f"{n1['now']} {s1['date']} {n2['source']}")
    os.environ.pop("JERUY_CLOCK_FILE", None)

    # Экраны
    r0 = c.get("/api/me")
    check("GET /api/me без входа — 401 (экран отправит на /)", r0.status_code == 401)
    pages = {u: c.get(u) for u in ("/m/", "/m/index.html", "/m/m.css", "/m/app.js", "/ds/colors_and_type.css",
                                   "/ds/assets/logo-color-black.svg", "/m/manifest.webmanifest", "/m/sw.js",
                                   "/m/icons/icon-192.png", "/m/icons/icon-512.png")}
    check("Экраны /m/ и статика отдаются сервером", all(r.status_code == 200 for r in pages.values()),
          ", ".join(f"{u}:{r.status_code}" for u, r in pages.items()))
    html = pages["/m/index.html"].text
    check("Страница подключает /css/fonts.css, /ds/colors_and_type.css, m.css и логотип из /ds/assets",
          all(x in html for x in ("/css/fonts.css", "/ds/colors_and_type.css", "/m/m.css", "/ds/assets/logo-")))
    js = (pages["/m/app.js"].text + pages["/m/m.css"].text + html + pages["/m/manifest.webmanifest"].text
          + pages["/m/sw.js"].text)
    check("F12 PWA: manifest (start_url /m/) и service worker подключены",
          '"start_url": "/m/"' in pages["/m/manifest.webmanifest"].text and "/m/manifest.webmanifest" in html
          and "/m/sw.js" in html)
    check("Нет внешних ссылок (CDN) в экранах", "http://" not in js and "https://" not in js)
    db.close()


def main(argv: list[str]) -> int:
    pure_rules()
    run_api()
    if "--no-race" not in argv:
        print("Гонка за последнее место (A04, J04) через HTTP, uvicorn :8102")
        from .race import run_race
        r = run_race(port=8102)
        check("A04/J04 50 запросов на последнее место: 1 успех, 49 «Мест нет», 14 записей, счётчик 14", r["ok"],
              f"успех {r['success']}, «Мест нет» {r['full']}, записей {r['rows']}, счётчик {r['counter']}")
    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"\nИтого: {len(RESULTS) - len(failed)} из {len(RESULTS)} проверок пройдено")
    for n in failed:
        print("  НЕ ПРОЙДЕНО:", n)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
