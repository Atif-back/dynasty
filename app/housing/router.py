"""API расселения — префикс /api/housing (docs/CONTRACT.md). Роль commandant, кроме my-bed."""
from datetime import date

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .. import auth, config
from ..db import get_db
from . import service as svc

router = APIRouter(prefix="/api/housing", tags=["housing"])
commandant = auth.require("commandant")


class BedIn(BaseModel):
    bed_code: str
    date_from: date | None = None


class ProfileIn(BaseModel):
    building: str | None = None


def _run(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except svc.ApiError as e:
        return JSONResponse(status_code=e.status, content={"detail": e.detail, **e.extra})


def _day(d: date | None) -> date:
    return d or config.today()


MAX_UPLOAD = 20 * 1024 * 1024


@router.post("/imports")
async def create_import(file: UploadFile = File(...), user: dict = Depends(commandant)):
    name = file.filename or "книга.xlsx"
    if not name.lower().endswith((".xlsx", ".xlsm")):
        return JSONResponse(status_code=400, content={"detail": "Нужен файл Excel в формате .xlsx"})
    content = await file.read(MAX_UPLOAD + 1)
    if len(content) > MAX_UPLOAD:
        return JSONResponse(status_code=400, content={"detail": "Файл больше 20 МБ"})
    if not content:
        return JSONResponse(status_code=400, content={"detail": "Файл пустой"})
    return _run(svc.create_import, content, name)


@router.get("/imports")
def list_imports(db: Session = Depends(get_db), user: dict = Depends(commandant)):
    return svc.list_imports(db)


@router.get("/imports/{batch_id}")
def get_import(batch_id: int, db: Session = Depends(get_db), user: dict = Depends(commandant)):
    return _run(svc.get_import, db, batch_id)


@router.post("/imports/{batch_id}/allocate")
def allocate(batch_id: int, user: dict = Depends(commandant)):
    return _run(svc.allocate_batch, batch_id)


@router.post("/imports/{batch_id}/save")
def save(batch_id: int, user: dict = Depends(commandant)):
    return _run(svc.save_batch, batch_id, user.get("name") or "Комендант")


@router.get("/imports/{batch_id}/export.csv")
def export_csv(batch_id: int, db: Session = Depends(get_db), user: dict = Depends(commandant)):
    try:
        text = svc.export_csv(db, batch_id)
    except svc.ApiError as e:
        return JSONResponse(status_code=e.status, content={"detail": e.detail})
    return Response(content=text.encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="zaezd_{batch_id}.csv"'})


@router.get("/free")
def free(date: date | None = None, camp_id: int | None = None, building: str | None = None,
         db: Session = Depends(get_db), user: dict = Depends(commandant)):
    return svc.free_places(db, _day(date), camp_id, building or None)


@router.get("/rooms/{code}")
def room(code: str, date: date | None = None, db: Session = Depends(get_db), user: dict = Depends(commandant)):
    return _run(svc.room_detail, db, code, _day(date))


@router.get("/people")
def people(q: str = "", db: Session = Depends(get_db), user: dict = Depends(commandant)):
    return svc.search_people(db, q)


@router.get("/people/{ext_id}")
def person(ext_id: str, db: Session = Depends(get_db), user: dict = Depends(commandant)):
    return _run(svc.person_card, db, ext_id)


@router.post("/people/{ext_id}/profile")
def set_profile(ext_id: str, body: ProfileIn, user: dict = Depends(commandant)):
    return _run(svc.set_profile, ext_id, body.building, user.get("name") or "Комендант")


@router.get("/stays/{stay_id}/options")
def stay_options(stay_id: int, db: Session = Depends(get_db), user: dict = Depends(commandant)):
    return _run(svc.stay_options, db, stay_id)


@router.post("/stays/{stay_id}/move")
def move(stay_id: int, body: BedIn, user: dict = Depends(commandant)):
    return _run(svc.move_stay, stay_id, body.bed_code.strip(), user.get("name") or "Комендант", body.date_from)


@router.get("/shortages")
def shortages(status: str = "open", db: Session = Depends(get_db), user: dict = Depends(commandant)):
    return svc.list_shortages(db, status)


@router.get("/shortages/{sid}/options")
def shortage_options(sid: int, db: Session = Depends(get_db), user: dict = Depends(commandant)):
    return _run(svc.shortage_options, db, sid)


@router.post("/shortages/{sid}/assign")
def shortage_assign(sid: int, body: BedIn, user: dict = Depends(commandant)):
    return _run(svc.assign_shortage, sid, body.bed_code.strip(), user.get("name") or "Комендант")


@router.get("/log")
def log(db: Session = Depends(get_db), user: dict = Depends(commandant)):
    return svc.audit_log(db)


@router.get("/my-bed")
def my_bed(date: date | None = None, db: Session = Depends(get_db), user: dict = Depends(auth.require("worker"))):
    return _run(svc.my_bed, db, user.get("person_id"), _day(date))
