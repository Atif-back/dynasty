"""Запись на спорт: работа с БД. Решения о допуске — в rules.py.

Место занимается атомарно (S08, A04, J04): строка-счётчик SportSession создаётся при отсутствии,
затем UPDATE sport_session SET booked = booked + 1 WHERE slot_id=… AND day=… AND booked < capacity;
rowcount = 0 → «Мест нет». Запись и счётчик меняются в одной транзакции (отмена уменьшает счётчик там же).
Диалектного SQL нет — одинаково на SQLite и PostgreSQL.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import case, delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import clock, config
from ..models import Camp, ImportBatch, Person, SportBooking, SportFacility, SportSession, SportSlot, Stay
from . import rules

WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
WEEKDAYS_FULL = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def now_local() -> datetime:
    """Текущее местное время лагеря — единый источник app.clock.now():
    JERUY_NOW / JERUY_TODAY → время показа (PUT /api/clock) → часы сервера (не раньше даты исходных данных)."""
    return clock.now()


def fail(status: int, detail: str):
    raise HTTPException(status, detail)


# ---------------------------------------------------------------- данные о присутствии

def horizon(db: Session) -> date | None:
    """Горизонт загруженных данных: самая поздняя дата заезда сохранённых проживаний сотрудников
    (или дата сохранённой книги, если она позже)."""
    h1 = db.scalar(select(func.max(Stay.date_from)).join(Person, Person.id == Stay.person_id)
                   .where(Stay.status == "active", Person.kind == "employee"))
    h2 = db.scalar(select(func.max(ImportBatch.rota_date)).where(ImportBatch.status == "saved"))
    vals = [h for h in (h1, h2) if h is not None]
    return max(vals) if vals else None


def person_stays(db: Session, person_id: int) -> list[tuple[date, date]]:
    rows = db.execute(select(Stay.date_from, Stay.date_to)
                      .where(Stay.person_id == person_id, Stay.status == "active")).all()
    return [(r[0], r[1]) for r in rows]


class PersonCtx:
    """Данные сотрудника, общие для всех занятий одного запроса."""

    def __init__(self, db: Session, person_id: int):
        self.person = db.get(Person, person_id)
        if self.person is None:
            fail(404, "Сотрудник не найден")
        self.stays = person_stays(db, person_id)
        self.horizon = horizon(db)
        self.camp = db.get(Camp, self.person.camp_id) if self.person.camp_id else None
        self.arrival = self.camp.arrival_time if self.camp else config.DEFAULT_ARRIVAL_TIME
        self.departure = self.camp.departure_time if self.camp else config.DEFAULT_DEPARTURE_TIME

    def presence(self, day: date) -> dict:
        pr = rules.presence(self.stays, day, self.horizon)
        out = {"code": pr.code, "kind": pr.kind, "by_schedule": pr.by_schedule, "from": None, "to": None,
               "message": ""}
        if pr.kind == "present":
            w0, w1 = rules.window(pr, self.arrival, self.departure)
            out["from"], out["to"] = w0.isoformat(timespec="minutes"), w1.isoformat(timespec="minutes")
        elif pr.kind == "home":
            out["message"] = rules.r_home(pr.next_arrival, pr.by_schedule)
            out["next_arrival"] = pr.next_arrival.isoformat()
        elif pr.kind == "absent":
            out["message"] = rules.R_ABSENT
        else:
            out["message"] = rules.R_NO_DATA
        return out

    def decide(self, slot: SportSlot, fac: SportFacility, day: date, mine: list[tuple[int, str, str]],
               remaining: int | None, now: datetime | None) -> rules.Decision:
        return rules.evaluate(rules.Ctx(
            person_camp_id=self.person.camp_id, shift=self.person.shift, stays=self.stays,
            horizon=self.horizon, arrival_time=self.arrival, departure_time=self.departure,
            slot_camp_id=fac.camp_id, day=day, start=slot.start, end=slot.end,
            other_bookings=[(s, e) for sid, s, e in mine if sid != slot.id],
            already_booked=any(sid == slot.id for sid, _, _ in mine),
            remaining=remaining, now=now))


def my_bookings_on(db: Session, person_id: int, day: date) -> list[tuple[int, str, str]]:
    rows = db.execute(select(SportSlot.id, SportSlot.start, SportSlot.end)
                      .join(SportBooking, SportBooking.slot_id == SportSlot.id)
                      .where(SportBooking.person_id == person_id, SportBooking.day == day)).all()
    return [(r[0], r[1], r[2]) for r in rows]


def count_booked(db: Session, slot_id: int, day: date) -> int:
    return db.scalar(select(func.count(SportBooking.id))
                     .where(SportBooking.slot_id == slot_id, SportBooking.day == day)) or 0


def slot_json(slot: SportSlot, fac: SportFacility, day: date | None = None) -> dict:
    out = {"slot_id": slot.id, "facility_id": fac.id, "facility": fac.name, "kind": slot.kind,
           "camp_id": fac.camp_id, "instructor": fac.instructor_name, "weekday": slot.weekday,
           "weekday_label": WEEKDAYS[slot.weekday], "start": slot.start, "end": slot.end, "capacity": fac.capacity}
    if day is not None:
        out["date"] = day.isoformat()
    return out


# ---------------------------------------------------------------- вахтовик

def schedule(db: Session, person_id: int, day: date) -> dict:
    """S01–S04, S11: занятия лагеря сотрудника на дату с остатком мест и решением по записи."""
    pc = PersonCtx(db, person_id)
    now = now_local()
    rows = db.execute(select(SportSlot, SportFacility).join(SportFacility, SportFacility.id == SportSlot.facility_id)
                      .where(SportFacility.camp_id == pc.person.camp_id, SportSlot.weekday == day.weekday())
                      .order_by(SportSlot.start, SportFacility.name)).all()
    counts = dict(db.execute(select(SportBooking.slot_id, func.count(SportBooking.id))
                             .where(SportBooking.day == day).group_by(SportBooking.slot_id)).all())
    mine_rows = db.execute(select(SportBooking.id, SportBooking.slot_id, SportBooking.by_schedule)
                           .where(SportBooking.person_id == person_id, SportBooking.day == day)).all()
    my_ids = {r[1]: r[0] for r in mine_rows}
    my_sched = {r[1]: r[2] for r in mine_rows}
    mine = my_bookings_on(db, person_id, day)
    items = []
    for slot, fac in rows:
        booked = counts.get(slot.id, 0)
        remaining = max(fac.capacity - booked, 0)
        dec = pc.decide(slot, fac, day, mine, remaining, now)
        start_dt = rules.at(day, slot.start)
        item = slot_json(slot, fac, day)
        item.update({"booked": booked, "remaining": remaining, "my_booking_id": my_ids.get(slot.id),
                     "can_book": dec.ok, "code": dec.code, "reason": dec.reason,
                     "by_schedule": my_sched[slot.id] if slot.id in my_ids else dec.by_schedule,
                     "can_cancel": slot.id in my_ids and start_dt > now})
        items.append(item)
    return {"date": day.isoformat(), "weekday": WEEKDAYS_FULL[day.weekday()], "now": now.isoformat(timespec="minutes"),
            "camp": {"id": pc.camp.id, "name": pc.camp.name, "arrival_time": pc.arrival,
                     "departure_time": pc.departure} if pc.camp else None,
            "person": {"ext_id": pc.person.ext_id, "full_name": pc.person.full_name, "shift": pc.person.shift},
            "presence": pc.presence(day), "items": items}


def ensure_session(db: Session, slot_id: int, day: date, capacity: int) -> None:
    """Создать строку-счётчик, если её нет. Гонка двух вставок не страшна: проигравшая откатывается
    до точки сохранения, строка уже есть."""
    if db.get(SportSession, (slot_id, day)) is not None:
        return
    try:
        with db.begin_nested():
            db.add(SportSession(slot_id=slot_id, day=day, capacity=capacity,
                                booked=count_booked(db, slot_id, day)))
    except IntegrityError:
        pass


def book(db: Session, person_id: int, slot_id: int, day: date, now: datetime | None = None) -> dict:
    """S05–S08, S12–S14, V01–V09: все проверки на сервере, место — атомарно через счётчик."""
    try:
        slot = db.get(SportSlot, slot_id)
        if slot is None:
            fail(404, "Занятие не найдено")
        if slot.weekday != day.weekday():
            fail(400, "В этот день занятие не проводится")
        fac = db.get(SportFacility, slot.facility_id)
        pc = PersonCtx(db, person_id)
        mine = my_bookings_on(db, person_id, day)
        dec = pc.decide(slot, fac, day, mine, fac.capacity - count_booked(db, slot_id, day), now or now_local())
        if not dec.ok:
            fail(403 if dec.code == "camp" else 409, dec.reason)

        ensure_session(db, slot_id, day, fac.capacity)
        res = db.execute(update(SportSession)
                         .where(SportSession.slot_id == slot_id, SportSession.day == day,
                                SportSession.booked < SportSession.capacity)
                         .values(booked=SportSession.booked + 1)
                         .execution_options(synchronize_session=False))
        if res.rowcount != 1:
            fail(409, rules.R_FULL)
        b = SportBooking(slot_id=slot_id, day=day, person_id=person_id, by_schedule=dec.by_schedule)
        db.add(b)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            fail(409, rules.R_ALREADY)  # S06: вторая строка не создаётся, счётчик откатывается
        db.commit()
    except Exception:
        db.rollback()
        raise
    out = slot_json(slot, fac, day)
    out.update({"booking_id": b.id, "by_schedule": b.by_schedule, "attended": False})
    return out


def cancel(db: Session, person_id: int, booking_id: int, now: datetime | None = None) -> dict:
    """S10: отмена до начала занятия; счётчик уменьшается в той же транзакции."""
    now = now or now_local()
    try:
        b = db.get(SportBooking, booking_id)
        if b is None or b.person_id != person_id:
            fail(404, "Запись не найдена")
        slot = db.get(SportSlot, b.slot_id)
        if rules.at(b.day, slot.start) <= now:
            fail(409, "Отменить запись можно только до начала занятия")
        slot_id, day = b.slot_id, b.day
        res = db.execute(delete(SportBooking).where(SportBooking.id == booking_id)
                         .execution_options(synchronize_session=False))
        if res.rowcount != 1:
            fail(404, "Запись не найдена")
        db.execute(update(SportSession)
                   .where(SportSession.slot_id == slot_id, SportSession.day == day, SportSession.booked > 0)
                   .values(booked=SportSession.booked - 1)
                   .execution_options(synchronize_session=False))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"ok": True, "booking_id": booking_id}


def my_bookings(db: Session, person_id: int, include_past: bool = False) -> list[dict]:
    """S09: мои записи (по умолчанию — с сегодняшнего дня)."""
    now = now_local()
    q = (select(SportBooking, SportSlot, SportFacility)
         .join(SportSlot, SportSlot.id == SportBooking.slot_id)
         .join(SportFacility, SportFacility.id == SportSlot.facility_id)
         .where(SportBooking.person_id == person_id))
    if not include_past:
        q = q.where(SportBooking.day >= now.date())
    out = []
    for b, slot, fac in db.execute(q).all():
        item = slot_json(slot, fac, b.day)
        start_dt = rules.at(b.day, slot.start)
        item.update({"booking_id": b.id, "attended": b.attended, "by_schedule": b.by_schedule,
                     "can_cancel": start_dt > now, "past": rules.at(b.day, slot.end) <= now})
        out.append(item)
    out.sort(key=lambda x: (x["date"], x["start"]))
    return out


# ---------------------------------------------------------------- инструктор

def next_dates(weekday: int, today: date, n: int = 4) -> list[str]:
    d = today + timedelta(days=(weekday - today.weekday()) % 7)
    prev = d - timedelta(days=7)
    return [prev.isoformat()] + [(d + timedelta(days=7 * i)).isoformat() for i in range(n)]


def instructor_slots(db: Session, instructor: str) -> dict:
    """T01: занятия объектов, где он указан инструктором."""
    today = now_local().date()
    facs = db.scalars(select(SportFacility).where(SportFacility.instructor_name == instructor)
                      .order_by(SportFacility.camp_id, SportFacility.name)).all()
    out = []
    for f in facs:
        camp = db.get(Camp, f.camp_id)
        slots = db.scalars(select(SportSlot).where(SportSlot.facility_id == f.id)
                           .order_by(SportSlot.weekday, SportSlot.start)).all()
        out.append({"id": f.id, "name": f.name, "camp": camp.name if camp else "", "capacity": f.capacity,
                    "slots": [dict(slot_json(s, f), next_dates=next_dates(s.weekday, today)) for s in slots]})
    return {"instructor": instructor, "today": today.isoformat(), "facilities": out}


def _instructor_slot(db: Session, instructor: str, slot_id: int) -> tuple[SportSlot, SportFacility]:
    slot = db.get(SportSlot, slot_id)
    fac = db.get(SportFacility, slot.facility_id) if slot else None
    if slot is None or fac.instructor_name != instructor:
        fail(404, "Занятие не найдено среди ваших занятий")
    return slot, fac


def participants(db: Session, instructor: str, slot_id: int, day: date) -> dict:
    """T02, T04: список записанных на занятие и дату."""
    slot, fac = _instructor_slot(db, instructor, slot_id)
    if slot.weekday != day.weekday():
        fail(400, "В этот день занятие не проводится")
    rows = db.execute(select(SportBooking, Person).join(Person, Person.id == SportBooking.person_id)
                      .where(SportBooking.slot_id == slot_id, SportBooking.day == day)
                      .order_by(Person.full_name)).all()
    booked = len(rows)
    out = slot_json(slot, fac, day)
    out.update({"booked": booked, "remaining": max(fac.capacity - booked, 0),
                "attended_count": sum(1 for b, _ in rows if b.attended),
                "participants": [{"booking_id": b.id, "ext_id": p.ext_id, "full_name": p.full_name,
                                  "attended": b.attended, "by_schedule": b.by_schedule} for b, p in rows]})
    return out


def set_attended(db: Session, instructor: str, booking_id: int, attended: bool) -> dict:
    """T03, T05: отметка «Пришёл» не меняет число мест."""
    try:
        b = db.get(SportBooking, booking_id)
        if b is None:
            fail(404, "Запись не найдена")
        _instructor_slot(db, instructor, b.slot_id)
        b.attended = bool(attended)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"booking_id": b.id, "attended": b.attended}


def instructor_stats(db: Session, camp_id: int | None, day: date, hour: int | None) -> dict:
    """F11: занятия лагеря на дату (и час) — лимит, записано, пришло; пустые и полностью занятые."""
    camps_all = db.scalars(select(Camp).order_by(Camp.id)).all()
    if camp_id is None and camps_all:
        camp_id = camps_all[0].id
    camp = db.get(Camp, camp_id) if camp_id is not None else None
    if camp is None:
        fail(404, "Лагерь не найден")
    if hour is not None and not 0 <= hour <= 23:
        fail(422, "Час указывается числом от 0 до 23")
    rows = db.execute(select(SportSlot, SportFacility).join(SportFacility, SportFacility.id == SportSlot.facility_id)
                      .where(SportFacility.camp_id == camp.id, SportSlot.weekday == day.weekday())
                      .order_by(SportSlot.start, SportFacility.name)).all()
    agg = {r[0]: (r[1], r[2] or 0) for r in db.execute(
        select(SportBooking.slot_id, func.count(SportBooking.id),
               func.sum(case((SportBooking.attended.is_(True), 1), else_=0)))
        .where(SportBooking.day == day).group_by(SportBooking.slot_id)).all()}
    hours: set[int] = set()
    items = []
    for slot, fac in rows:
        s0, s1 = rules.at(day, slot.start), rules.at(day, slot.end)
        if s1 <= s0:
            s1 += timedelta(days=1)
        covered = list(range(s0.hour, 24 if s1.date() > day else (s1.hour + (1 if s1.minute else 0))))
        hours.update(covered)
        if hour is not None and hour not in covered:
            continue
        booked, attended = agg.get(slot.id, (0, 0))
        item = slot_json(slot, fac, day)
        item.update({"booked": booked, "attended": int(attended), "remaining": max(fac.capacity - booked, 0),
                     "status": "full" if booked >= fac.capacity else ("empty" if booked == 0 else "")})
        items.append(item)
    return {"camp": {"id": camp.id, "name": camp.name}, "camps": [{"id": c.id, "name": c.name} for c in camps_all],
            "date": day.isoformat(), "weekday": WEEKDAYS_FULL[day.weekday()], "hour": hour,
            "hours": sorted(hours), "items": items,
            "totals": {"capacity": sum(i["capacity"] for i in items), "booked": sum(i["booked"] for i in items),
                       "attended": sum(i["attended"] for i in items),
                       "empty": sum(1 for i in items if i["status"] == "empty"),
                       "full": sum(1 for i in items if i["status"] == "full")}}


# ---------------------------------------------------------------- настройки лагеря (V07)

def camp_json(c: Camp) -> dict:
    return {"id": c.id, "name": c.name, "arrival_time": c.arrival_time, "departure_time": c.departure_time}


def camps(db: Session) -> list[dict]:
    return [camp_json(c) for c in db.scalars(select(Camp).order_by(Camp.id))]


def set_camp_times(db: Session, camp_id: int, arrival: str | None, departure: str | None) -> dict:
    try:
        c = db.get(Camp, camp_id)
        if c is None:
            fail(404, "Лагерь не найден")
        for name, v in (("приезда", arrival), ("отъезда", departure)):
            if v is not None and not TIME_RE.match(v.strip()):
                fail(422, f"Время {name} укажите в формате ЧЧ:ММ")
        if arrival is not None:
            c.arrival_time = arrival.strip()
        if departure is not None:
            c.departure_time = departure.strip()
        db.commit()
    except Exception:
        db.rollback()
        raise
    return camp_json(c)
