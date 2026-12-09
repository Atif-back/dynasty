"""API подсказки «Что освободить» (N05–N07) и прогноза (G01–G06). Префикс /api/housing, роль commandant.
Ничего не пишет в БД. Описание ответов — docs/INSIGHT_API.md."""
from datetime import date

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .. import auth, config
from ..db import get_db
from . import advice as adv
from . import forecast as fc
from .service import ApiError

router = APIRouter(prefix="/api/housing", tags=["housing-insight"])
commandant = auth.require("commandant")


class AdviceIn(BaseModel):
    shortage_ids: list[int] | None = None
    max_k: int = adv.MAX_K
    time_limit: float = adv.TIME_LIMIT


def _run(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except ApiError as e:
        return JSONResponse(status_code=e.status, content={"detail": e.detail, **e.extra})


def _ids(ids: list[int], csv: str) -> list[int] | None:
    out = list(ids or [])
    for part in (csv or "").replace(";", ",").split(","):
        part = part.strip()
        if part:
            if not part.isdigit():
                raise ApiError(400, f"Неверный номер записи нехватки: {part}")
            out.append(int(part))
    return sorted(set(out)) or None


def _advice(db: Session, ids, max_k: int, time_limit: float):
    max_k = max(1, min(int(max_k), 4))
    time_limit = max(0.5, min(float(time_limit), 10.0))
    return adv.advise(db, ids, max_k=max_k, time_limit=time_limit)


@router.get("/advice")
def advice_get(shortage_ids: list[int] = Query(default=[]), ids: str = "", max_k: int = adv.MAX_K,
               time_limit: float = adv.TIME_LIMIT, db: Session = Depends(get_db), user: dict = Depends(commandant)):
    try:
        sel = _ids(shortage_ids, ids)
    except ApiError as e:
        return JSONResponse(status_code=e.status, content={"detail": e.detail})
    return _run(_advice, db, sel, max_k, time_limit)


@router.post("/advice")
def advice_post(body: AdviceIn, db: Session = Depends(get_db), user: dict = Depends(commandant)):
    return _run(_advice, db, sorted(set(body.shortage_ids or [])) or None, body.max_k, body.time_limit)


@router.get("/forecast")
def forecast(date: date | None = None, camp_id: int | None = None, db: Session = Depends(get_db),
             user: dict = Depends(commandant)):
    return _run(fc.forecast, db, date or config.today(), camp_id)


@router.get("/forecast/overview")
def forecast_overview(days: int = 30, camp_id: int | None = None, db: Session = Depends(get_db),
                      user: dict = Depends(commandant)):
    days = max(1, min(days, 90))
    return _run(fc.overview, db, days, camp_id)


@router.get("/forecast/compare/{batch_id}")
def forecast_compare(batch_id: int, db: Session = Depends(get_db), user: dict = Depends(commandant)):
    return _run(fc.compare, db, batch_id)
