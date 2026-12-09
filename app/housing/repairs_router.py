"""API ремонта комнаты и переселения (M01–M10) — префикс /api/housing/repairs, роль commandant.
Описание эндпоинтов и форм ответов — docs/REPAIRS_API.md. Подключение: app.include_router(repairs_router.router)."""
from datetime import date

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .. import auth
from . import repairs as rp
from .service import ApiError

router = APIRouter(prefix="/api/housing/repairs", tags=["repairs"])
commandant = auth.require("commandant")


class PlanIn(BaseModel):
    room_code: str
    date_from: date
    date_to: date | None = None


class ChooseIn(BaseModel):
    bed_code: str


def _run(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except ApiError as e:
        return JSONResponse(status_code=e.status, content={"detail": e.detail, **e.extra})


def _actor(user: dict) -> str:
    return user.get("name") or "Комендант"


@router.get("")
def list_plans(status: str | None = None, room_code: str | None = None, user: dict = Depends(commandant)):
    return _run(rp.list_plans, status or None, room_code or None)


@router.post("")
def create_plan(body: PlanIn, user: dict = Depends(commandant)):
    return _run(rp.create_plan, body.room_code, body.date_from, body.date_to)


@router.get("/{plan_id}")
def get_plan(plan_id: int, user: dict = Depends(commandant)):
    return _run(rp.get_plan, plan_id)


@router.get("/{plan_id}/items/{item_id}/options")
def item_options(plan_id: int, item_id: int, user: dict = Depends(commandant)):
    return _run(rp.item_options, plan_id, item_id)


@router.post("/{plan_id}/items/{item_id}/choose")
def choose(plan_id: int, item_id: int, body: ChooseIn, user: dict = Depends(commandant)):
    return _run(rp.choose_bed, plan_id, item_id, body.bed_code)


@router.post("/{plan_id}/recalc")
def recalc(plan_id: int, user: dict = Depends(commandant)):
    return _run(rp.recalc_plan, plan_id)


@router.post("/{plan_id}/apply")
def apply(plan_id: int, user: dict = Depends(commandant)):
    return _run(rp.apply_plan, plan_id, _actor(user))


@router.post("/{plan_id}/rollback")
def rollback(plan_id: int, user: dict = Depends(commandant)):
    return _run(rp.rollback_plan, plan_id, _actor(user))
