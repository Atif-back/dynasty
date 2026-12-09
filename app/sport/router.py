"""API записи на спорт — префикс /api/sport. Сводка — docs/SPORT_API.md."""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .. import auth, clock
from ..db import get_db
from . import service

router = APIRouter(prefix="/api/sport", tags=["sport"])

worker = auth.require("worker")
instructor = auth.require("instructor")
commandant = auth.require("commandant")


def parse_day(value: str | None) -> date:
    if not value:
        return service.now_local().date()
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(422, "Дата указывается в формате ГГГГ-ММ-ДД")


def person_id(user: dict) -> int:
    if not user.get("person_id"):
        raise HTTPException(403, "Действие недоступно для вашей роли")
    return user["person_id"]


class BookIn(BaseModel):
    slot_id: int
    date: str


class AttendedIn(BaseModel):
    attended: bool = True


class CampTimesIn(BaseModel):
    arrival_time: str | None = None
    departure_time: str | None = None


@router.get("/now")
def get_now(_: dict = Depends(auth.current_user)):
    """«Сегодня» и текущее местное время лагеря (для экранов)."""
    n = service.now_local()
    return {"today": n.date().isoformat(), "now": n.isoformat(timespec="minutes"), "source": clock.source()}


# ---------------------------------------------------------------- вахтовик

@router.get("/schedule")
def get_schedule(date: str | None = Query(None), user: dict = Depends(worker), db: Session = Depends(get_db)):
    return service.schedule(db, person_id(user), parse_day(date))


@router.post("/bookings", status_code=201)
def post_booking(body: BookIn, user: dict = Depends(worker), db: Session = Depends(get_db)):
    return service.book(db, person_id(user), body.slot_id, parse_day(body.date))


@router.get("/bookings/my")
def get_my_bookings(include_past: bool = False, user: dict = Depends(worker), db: Session = Depends(get_db)):
    return service.my_bookings(db, person_id(user), include_past)


@router.delete("/bookings/{booking_id}")
def delete_booking(booking_id: int, user: dict = Depends(worker), db: Session = Depends(get_db)):
    return service.cancel(db, person_id(user), booking_id)


# ---------------------------------------------------------------- инструктор

@router.get("/instructor/slots")
def get_instructor_slots(user: dict = Depends(instructor), db: Session = Depends(get_db)):
    return service.instructor_slots(db, user["name"])


@router.get("/instructor/session")
def get_participants(slot_id: int, date: str | None = Query(None), user: dict = Depends(instructor),
                     db: Session = Depends(get_db)):
    return service.participants(db, user["name"], slot_id, parse_day(date))


@router.post("/instructor/bookings/{booking_id}/attended")
def post_attended(booking_id: int, body: AttendedIn, user: dict = Depends(instructor), db: Session = Depends(get_db)):
    return service.set_attended(db, user["name"], booking_id, body.attended)


@router.get("/instructor/stats")
def get_instructor_stats(camp_id: int | None = None, date: str | None = Query(None), hour: int | None = None,
                         _: dict = Depends(auth.require("instructor", "commandant")), db: Session = Depends(get_db)):
    """F11: статистика по лагерю и часу — лимит, записано, пришло по занятиям."""
    return service.instructor_stats(db, camp_id, parse_day(date), hour)


# ---------------------------------------------------------------- настройки лагеря (V07)

@router.get("/camps")
def get_camps(_: dict = Depends(auth.current_user), db: Session = Depends(get_db)):
    return service.camps(db)


@router.put("/camps/{camp_id}")
def put_camp(camp_id: int, body: CampTimesIn, _: dict = Depends(commandant), db: Session = Depends(get_db)):
    return service.set_camp_times(db, camp_id, body.arrival_time, body.departure_time)
