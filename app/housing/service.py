"""Сценарии расселения поверх ядра engine.py: импорт книги, подбор, сохранение, ручной перенос,
разбор нехватки, справки. Все записи — одной транзакцией через db.tx()."""
import csv
import io
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from .. import config
from ..db import tx
from ..models import (AuditLog, Bed, BedPin, Building, Camp, GuestBooking, ImportBatch, ImportRow, Person, Room,
                      Shortage, Stay)
from . import excel
from .audit import run_audit
from .engine import METHOD_LABEL, Planner, PStay, Req, fmt, natkey

STATUS_LABEL = {"pending": "Ожидает подбора", "assigned": "Назначена", "shortage": "Не хватило мест",
                "clarify": "Уточнить профиль", "error": "Ошибка в строке", "departure": "Выезд"}
KIND_LABEL = {"shortage": "Не хватило мест", "clarify": "Уточнить профиль"}
ACTION_LABEL = {"import_save": "Сохранение назначений", "move": "Ручной перенос", "assign": "Назначение из нехватки",
                "profile": "Уточнение профиля",
                "repair_apply": "Применение плана ремонта", "repair_move": "Перенос из-за ремонта",
                "repair_shortage": "Нехватка из-за ремонта", "repair_rollback": "Откат плана ремонта"}
GUEST_WINDOW_DAYS = 4          # если следующей книги ещё нет: окно гостевых броней [rota_date, rota_date + 4)
SHEET_ORDER = {excel.SHEET_IN: 0, excel.SHEET_OUT: 1, excel.SHEET_GUEST: 2}


class ApiError(Exception):
    """Ошибка API: status, detail (текст по-русски), extra — доп. поля тела (например, audit)."""

    def __init__(self, status: int, detail: str, **extra):
        super().__init__(detail)
        self.status, self.detail, self.extra = status, detail, extra


def _iso(d) -> str | None:
    return d.isoformat() if d else None


def _d(s) -> date | None:
    return date.fromisoformat(s) if s else None


# =========================================================================== импорт (X01–X17)


def _directory(s: Session) -> dict[str, dict]:
    camps = {c.id: c.name for c in s.query(Camp)}
    return {p.ext_id: {"full_name": p.full_name, "gender": p.gender, "department": p.department,
                       "position": p.position, "shift": p.shift, "camp_id": p.camp_id,
                       "camp": camps.get(p.camp_id, ""), "source": p.source, "kind": p.kind}
            for p in s.query(Person)}


def _guest_window(s: Session, rota: date, exclude_id: int | None = None) -> date:
    q = s.query(ImportBatch).filter(ImportBatch.rota_date > rota, ImportBatch.status != "discarded")
    if exclude_id:
        q = q.filter(ImportBatch.id != exclude_id)
    nxt = min((b.rota_date for b in q), default=None)
    return nxt or rota + timedelta(days=GUEST_WINDOW_DAYS)


def create_import(content: bytes, filename: str) -> dict:
    with tx() as s:
        parsed = excel.parse_workbook(content, filename)
        camps = {c.name: c.id for c in s.query(Camp)}
        excel.validate(parsed["rows"], camps, _directory(s))
        rota = parsed["rota_date"]
        batch = ImportBatch(filename=filename, rota_date=rota, status="preview", sheet_errors=parsed["sheet_errors"])
        s.add(batch)
        s.flush()
        for r in parsed["rows"]:
            data = {k: r.get(k) for k in ("full_name", "gender", "department", "position", "shift", "camp",
                                          "camp_id", "note", "is_new")}
            data.update(date_from=_iso(r["date_from"]), date_to=_iso(r["date_to"]),
                        raw_date_from=r["raw_date_from"], raw_date_to=r["raw_date_to"])
            status = "error" if r["blocking"] else ("departure" if r["sheet"] == excel.SHEET_OUT else "pending")
            s.add(ImportRow(batch_id=batch.id, sheet=r["sheet"], row_no=r["row_no"], ext_id=r["ext_id"], data=data,
                            errors=r["errors"], warnings=r["warnings"], status=status,
                            reason=_error_reason(r) if r["blocking"] else ""))
        if rota:
            _add_guest_rows(s, batch)
        s.flush()
        s.expire(batch, ["rows"])
        return import_view(s, batch)


def _error_reason(r: dict) -> str:
    msgs = [e["message"] for e in r["errors"] if e["blocking"]]
    if r["sheet"] == excel.SHEET_OUT:
        return "Строка с ошибкой не освобождает койку: " + "; ".join(msgs)
    return "; ".join(msgs)


def _add_guest_rows(s: Session, batch: ImportBatch):
    """Гостевые брони, чей заезд приходится на вахту книги (B04, B05). Ещё не размещённые."""
    end = _guest_window(s, batch.rota_date, batch.id)
    camps = {c.id: c.name for c in s.query(Camp)}
    q = (s.query(GuestBooking).filter(GuestBooking.status == "new", GuestBooking.date_from < end,
                                      GuestBooking.date_to > batch.rota_date)
         .order_by(GuestBooking.date_from, GuestBooking.id))
    for b in q:
        p = b.person
        s.add(ImportRow(batch_id=batch.id, sheet=excel.SHEET_GUEST, row_no=b.id, ext_id=p.ext_id, status="pending",
                        data={"full_name": p.full_name, "gender": p.gender, "department": p.organization,
                              "position": p.purpose, "shift": None, "camp": camps.get(p.camp_id, ""),
                              "camp_id": p.camp_id, "note": "Гостевая бронь", "is_new": False,
                              "date_from": _iso(b.date_from), "date_to": _iso(b.date_to), "booking_id": b.id}))


# =========================================================================== подбор (R, B)


def _rows(batch: ImportBatch) -> list[ImportRow]:
    return sorted(batch.rows, key=lambda r: (SHEET_ORDER.get(r.sheet, 9), r.row_no, r.id))


def _blocking(r: ImportRow) -> bool:
    return any(e.get("blocking") for e in (r.errors or []))


def _plan(s: Session, batch: ImportBatch):
    """Рассчитать план книги в памяти. Обновляет поля строк (предпросмотр), Stay не трогает.
    -> (planner, results: [(ImportRow, Result)])"""
    pl = Planner.load(s)
    rows = _rows(batch)
    for r in rows:  # выезды первыми (R07, X18, X19)
        if r.sheet != excel.SHEET_OUT:
            continue
        data = dict(r.data or {})
        if _blocking(r):
            r.status, r.bed_code, r.method = "error", None, None
            r.reason = _error_reason({"sheet": r.sheet, "errors": r.errors})
        else:
            dep, arr = _d(data.get("date_to")), _d(data.get("date_from"))
            ps = pl.apply_departure(r.ext_id, dep, arr)
            r.status, r.method = "departure", None
            if ps:
                r.bed_code = ps.bed
                r.reason = f"Койка {ps.bed} свободна с {fmt(dep)}"
                data["stay_id"] = ps.id if not ps.virtual else None
            else:
                r.bed_code = None
                r.reason = "Проживание по табельному номеру не найдено: койка не освобождается"
        r.data = data
    reqs, req_rows = [], []
    for r in rows:
        data = r.data or {}
        if r.sheet == excel.SHEET_IN:
            if _blocking(r):
                r.status, r.bed_code, r.method = "error", None, None
                r.reason = _error_reason({"sheet": r.sheet, "errors": r.errors})
                continue
            p = pl.person(r.ext_id) or {}
            reqs.append(Req(ext_id=r.ext_id, d1=_d(data["date_from"]), d2=_d(data["date_to"]), kind="employee",
                            full_name=data.get("full_name") or p.get("full_name", ""), gender=data.get("gender"),
                            camp_id=data.get("camp_id"), shift=data.get("shift"),
                            department=data.get("department") or "", position=data.get("position") or "",
                            category=p.get("category"), person_id=p.get("id"), key=r.id, order=r.row_no))
            req_rows.append(r)
        elif r.sheet == excel.SHEET_GUEST:
            p = pl.person(r.ext_id)
            if p is None:
                continue
            reqs.append(pl.req_for(r.ext_id, _d(data["date_from"]), _d(data["date_to"]), key=r.id,
                                   order=_d(data["date_from"]).toordinal() * 1000 + r.row_no))
            req_rows.append(r)
    results = pl.allocate(reqs, batch_id=batch.id)
    out = []
    for r, res in zip(req_rows, results):
        data = dict(r.data or {})
        r.status, r.bed_code, r.method, r.reason = res.status, res.bed, res.method, res.reason or ""
        bed = pl.beds.get(res.bed) if res.bed else None
        data.update(out_of_profile=res.out_of_profile, room_code=bed.room if bed else None,
                    building=bed.building if bed else None, reused=res.reused,
                    profile=res.profile.as_dict() if res.profile else None,
                    stay_id=res.stay.id if res.stay is not None and not res.stay.virtual else None)
        r.data = data
        out.append((r, res))
    return pl, out


def _audit_rows(results) -> list[dict]:
    return [{"ext_id": r.ext_id, "full_name": (r.data or {}).get("full_name"), "status": r.status,
             "bed_code": r.bed_code, "reason": r.reason, "method": r.method,
             "out_of_profile": res.out_of_profile} for r, res in results]


def _audit(pl: Planner, batch: ImportBatch, results) -> dict:
    rows = _audit_rows(results)
    for r in batch.rows:  # строки «Заезда» с ошибкой тоже должны иметь исход
        if r.sheet == excel.SHEET_IN and r.status == "error":
            rows.append({"ext_id": r.ext_id, "full_name": (r.data or {}).get("full_name"), "status": "error",
                         "bed_code": None, "reason": r.reason})
    return run_audit(pl, rows, since=batch.rota_date)


def _get_batch(s: Session, batch_id: int) -> ImportBatch:
    b = s.get(ImportBatch, batch_id)
    if b is None:
        raise ApiError(404, "Загрузка не найдена")
    return b


def allocate_batch(batch_id: int) -> dict:
    """«Подобрать койки»: предпросмотр. Проживания не меняются (K04)."""
    with tx() as s:
        batch = _get_batch(s, batch_id)
        if batch.rota_date is None and not batch.rows:
            raise ApiError(409, "В книге нет строк для подбора")
        pl, results = _plan(s, batch)
        batch.audit = _audit(pl, batch, results)
        s.flush()
        return import_view(s, batch)


def _ensure_person(s: Session, req: Req, pl: Planner | None = None) -> int:
    if req.person_id:
        return req.person_id
    p = s.query(Person).filter(Person.ext_id == req.ext_id).first()
    if p is None:
        cat = None
        if pl is not None:
            cat = pl.profile_of(req).category
        p = Person(kind=req.kind, ext_id=req.ext_id, full_name=req.full_name, gender=req.gender,
                   department=req.department, position=req.position, category=cat, camp_id=req.camp_id,
                   shift=req.shift, source="excel")
        s.add(p)
        s.flush()
    req.person_id = p.id
    return p.id


def apply_plan(s: Session, pl: Planner) -> dict:
    """Записать изменения плана в БД (в текущей транзакции). -> {virtual_id: Stay}."""
    diff = pl.diff()
    for sid in diff["cancelled"]:
        st = s.get(Stay, sid)
        if st and st.status == "active":
            st.status = "cancelled"
            st.version = (st.version or 1) + 1
    for sid, d2 in diff["changed"]:
        st = s.get(Stay, sid)
        if st:
            st.date_to = d2
            st.version = (st.version or 1) + 1
    created = {}
    for ps in diff["created"]:
        if not ps.person_id:
            ps.person_id = _ensure_person(s, Req(ext_id=ps.ext_id, d1=ps.d1, d2=ps.d2, kind=ps.kind,
                                                 full_name=ps.full_name, gender=ps.gender, camp_id=ps.camp_id,
                                                 shift=ps.shift), pl)
        st = Stay(person_id=ps.person_id, bed_code=ps.bed, date_from=ps.d1, date_to=ps.d2, method=ps.method,
                  status="active", batch_id=ps.batch_id, out_of_profile=ps.out_of_profile)
        s.add(st)
        created[ps.id] = st
    s.flush()
    return created


def save_batch(batch_id: int, actor: str = "Комендант") -> dict:
    """Аудит + «Сохранить назначения» одной транзакцией (K05, K06, A02)."""
    try:
        with tx() as s:
            batch = _get_batch(s, batch_id)
            if batch.status == "discarded":
                raise ApiError(409, "Загрузка отменена")
            if batch.sheet_errors and not any(r.sheet == excel.SHEET_IN for r in batch.rows):
                raise ApiError(409, "Книга не разобрана: " + "; ".join(e["message"] for e in batch.sheet_errors))
            pl, results = _plan(s, batch)
            audit = _audit(pl, batch, results)
            if not audit["ok"]:
                raise ApiError(409, "Аудит плана нашёл нарушения: сохранение заблокировано", audit=audit)
            # новые сотрудники — в справочник (X18: их проживание потом найдётся по табельному номеру)
            for r, res in results:
                if r.sheet == excel.SHEET_IN:
                    pid = _ensure_person(s, res.req, pl)
                    if res.stay is not None:
                        res.stay.person_id = pid
            created = apply_plan(s, pl)
            for r, res in results:
                pid = res.req.person_id
                data = dict(r.data or {})
                stay = None
                if res.stay is not None:
                    stay = created.get(res.stay.id) or s.get(Stay, res.stay.id)
                    data["stay_id"] = stay.id if stay else None
                r.data = data
                _sync_shortage(s, pid, res, batch.id)
                if r.sheet == excel.SHEET_GUEST:
                    bk = s.get(GuestBooking, data.get("booking_id"))
                    if bk:
                        if stay is not None:
                            bk.status, bk.stay_id = "placed", stay.id
                        else:
                            bk.status = "shortage"
            batch.status, batch.saved_at, batch.audit = "saved", datetime.now(), audit
            cnt = _counts(batch)
            s.add(AuditLog(actor=actor, action="import_save",
                           details=f"Книга {batch.filename}: назначено {cnt['assigned']}, нехватка {cnt['shortage']}, "
                                   f"уточнить профиль {cnt['clarify']}, ошибок {cnt['errors']}; гостей размещено "
                                   f"{cnt['guests_assigned']} из {cnt['guests']}"))
            s.flush()
            return import_view(s, batch)
    except ApiError as e:
        if "audit" in e.extra:
            with tx() as s:
                b = s.get(ImportBatch, batch_id)
                if b:
                    b.audit = e.extra["audit"]
        raise


def _sync_shortage(s: Session, person_id: int, res, batch_id: int | None):
    """Нехватка — одна открытая запись на человека и период (K06)."""
    r = res.req
    q = s.query(Shortage).filter(Shortage.person_id == person_id, Shortage.status == "open",
                                 Shortage.date_from == r.d1, Shortage.date_to == r.d2)
    existing = q.first()
    if res.status in ("shortage", "clarify"):
        if existing:
            existing.kind, existing.reason, existing.batch_id = res.status, res.reason, batch_id
        else:
            s.add(Shortage(person_id=person_id, date_from=r.d1, date_to=r.d2, kind=res.status, reason=res.reason,
                           status="open", batch_id=batch_id))
    elif existing:
        for sh in q:
            sh.status = "resolved"


# =========================================================================== представление


def _row_json(r: ImportRow) -> dict:
    d = r.data or {}
    errs = r.errors or []
    return {
        "id": r.id, "sheet": r.sheet, "row_no": r.row_no, "ext_id": r.ext_id,
        "full_name": d.get("full_name", ""), "gender": d.get("gender", ""), "department": d.get("department", ""),
        "position": d.get("position", ""), "shift": d.get("shift"), "camp": d.get("camp", ""),
        "date_from": d.get("date_from"), "date_to": d.get("date_to"), "note": d.get("note", ""),
        "is_new": bool(d.get("is_new")),
        "errors": [{"field": e.get("field"), "message": e.get("message"), "blocking": bool(e.get("blocking"))}
                   for e in errs],
        "warnings": [{"message": w.get("message"), "rows": w.get("rows", [])} for w in (r.warnings or [])],
        "status": r.status, "status_label": STATUS_LABEL.get(r.status, r.status),
        "bed_code": r.bed_code, "room_code": d.get("room_code") if r.bed_code else None,
        "building": d.get("building") if r.bed_code else None,
        "method": r.method, "method_label": METHOD_LABEL.get(r.method or "", ""),
        "reason": r.reason or "", "out_of_profile": bool(d.get("out_of_profile")),
        "booking_id": d.get("booking_id"), "stay_id": d.get("stay_id"),
    }


def _counts(batch: ImportBatch) -> dict:
    arr = [r for r in batch.rows if r.sheet == excel.SHEET_IN]
    dep = [r for r in batch.rows if r.sheet == excel.SHEET_OUT]
    gst = [r for r in batch.rows if r.sheet == excel.SHEET_GUEST]
    return {"arrivals": len(arr), "departures": len(dep),
            "errors": sum(1 for r in arr + dep if _blocking(r)),
            "assigned": sum(1 for r in arr if r.status == "assigned"),
            "shortage": sum(1 for r in arr if r.status == "shortage"),
            "clarify": sum(1 for r in arr if r.status == "clarify"),
            "new": sum(1 for r in arr if (r.data or {}).get("is_new")),
            "guests": len(gst), "guests_assigned": sum(1 for r in gst if r.status == "assigned"),
            "guests_shortage": sum(1 for r in gst if r.status == "shortage")}


def import_view(s: Session, batch: ImportBatch) -> dict:
    rows = _rows(batch)
    errors = []
    for r in rows:
        for e in r.errors or []:
            errors.append({"sheet": r.sheet, "row_no": r.row_no, "field": e.get("field"), "message": e.get("message"),
                           "blocking": bool(e.get("blocking"))})
    return {
        "batch": {"id": batch.id, "filename": batch.filename, "rota_date": _iso(batch.rota_date),
                  "status": batch.status, "sheet_errors": batch.sheet_errors or [], "counts": _counts(batch),
                  "created_at": batch.created_at.isoformat(timespec="seconds") if batch.created_at else None,
                  "saved_at": batch.saved_at.isoformat(timespec="seconds") if batch.saved_at else None},
        "arrivals": [_row_json(r) for r in rows if r.sheet == excel.SHEET_IN],
        "departures": [_row_json(r) for r in rows if r.sheet == excel.SHEET_OUT],
        "guests": [_row_json(r) for r in rows if r.sheet == excel.SHEET_GUEST],
        "errors": errors,
        "audit": batch.audit,
    }


def get_import(s: Session, batch_id: int) -> dict:
    return import_view(s, _get_batch(s, batch_id))


def list_imports(s: Session) -> list[dict]:
    return [{"id": b.id, "filename": b.filename, "rota_date": _iso(b.rota_date), "status": b.status,
             "created_at": b.created_at.isoformat(timespec="seconds") if b.created_at else None,
             "counts": _counts(b)}
            for b in s.query(ImportBatch).order_by(ImportBatch.id.desc())]


def export_csv(s: Session, batch_id: int) -> str:
    """K14: UTF-8 (с BOM для Excel), разделитель «;». Без назначения поля места пусты."""
    batch = _get_batch(s, batch_id)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    w.writerow(["Таб. № / ID", "ФИО", "Лагерь", "Корпус", "Комната", "Койка", "Статус", "Причина"])
    for r in _rows(batch):
        if r.sheet == excel.SHEET_OUT:
            continue
        j = _row_json(r)
        w.writerow([j["ext_id"], j["full_name"], j["camp"], j["building"] or "", j["room_code"] or "",
                    j["bed_code"] or "", j["status_label"], j["reason"]])
    return "﻿" + buf.getvalue()


# =========================================================================== свободные места, комната


def free_places(s: Session, day: date, camp_id: int | None = None, building: str | None = None) -> dict:
    pl = Planner.load(s)
    fo = pl.free_on(day)
    camps = []
    for cid in sorted(pl.camps):
        if camp_id and cid != camp_id:
            continue
        blds = []
        cf = ct = 0
        for code in sorted((c for c, b in pl.buildings.items() if b["camp_id"] == cid), key=natkey):
            rooms = sorted((r for r in pl.rooms.values() if r.building == code), key=lambda r: natkey(r.code))
            rl = [{"code": r.code, "floor": r.floor, "capacity": r.capacity, "free": fo[r.code]["free"],
                   "female_floor": r.female_floor, "on_repair": fo[r.code]["on_repair"]} for r in rooms]
            bf, bt = sum(x["free"] for x in rl), sum(fo[r.code]["total"] for r in rooms)
            cf, ct = cf + bf, ct + bt
            if building and code != building:
                continue
            blds.append({"code": code, "purpose": pl.buildings[code]["purpose"], "free": bf, "total": bt, "rooms": rl})
        if building and not blds:
            continue
        camps.append({"id": cid, "name": pl.camps[cid], "free": cf, "total": ct, "buildings": blds})
    return {"date": day.isoformat(), "camps": camps}


def _stay_json(pl: Planner, ps: PStay) -> dict:
    return {"stay_id": ps.id, "kind": ps.kind, "ext_id": ps.ext_id, "full_name": ps.full_name, "shift": ps.shift,
            "date_from": _iso(ps.d1), "date_to": _iso(ps.d2), "method": ps.method,
            "method_label": METHOD_LABEL.get(ps.method, ""), "out_of_profile": ps.out_of_profile}


def room_detail(s: Session, code: str, day: date) -> dict:
    pl = Planner.load(s)
    room = pl.rooms.get(code)
    if room is None:
        raise ApiError(404, "Комната не найдена")
    rep = pl.on_repair(code, day, day + timedelta(days=1))
    beds = []
    for b in room.beds:
        occ = pl.occupant_on(b, day)
        pins = [{"ext_id": e, "full_name": (pl.persons.get(e) or {}).get("full_name", "")}
                for e in sorted(pl.pins_by_bed.get(b, []))]
        beds.append({"code": b, "occupant": _stay_json(pl, occ) if occ else None, "pins": pins})
    return {"date": day.isoformat(),
            "room": {"code": code, "building": room.building, "camp": pl.camps.get(room.camp_id),
                     "camp_id": room.camp_id, "floor": room.floor, "capacity": room.capacity,
                     "female_floor": room.female_floor, "on_repair": rep is not None,
                     "repair_from": _iso(rep[0]) if rep else None, "repair_to": _iso(rep[1]) if rep else None},
            "beds": beds}


# =========================================================================== люди, карточка (K12), профиль (B11)


def search_people(s: Session, q: str, limit: int = 50) -> list[dict]:
    camps = {c.id: c.name for c in s.query(Camp)}
    q = (q or "").strip().casefold()
    out = []
    for p in s.query(Person).order_by(Person.ext_id):
        if q and q not in p.full_name.casefold() and q not in p.ext_id.casefold():
            continue
        out.append({"ext_id": p.ext_id, "full_name": p.full_name, "kind": p.kind, "camp": camps.get(p.camp_id),
                    "shift": p.shift, "department": p.department or p.organization, "position": p.position or p.purpose})
        if len(out) >= limit:
            break
    return out


def person_card(s: Session, ext_id: str) -> dict:
    pl = Planner.load(s)
    p = pl.person(ext_id)
    if p is None:
        raise ApiError(404, "Человек не найден")
    person = s.get(Person, p["id"])
    today = config.today()
    req = pl.req_for(ext_id, today, today + timedelta(days=1))
    prof = pl.profile_of(req)
    pin_bed = pl.pin_of.get(ext_id)
    pin = None
    if pin_bed:
        partners = [e for e in pl.pins_by_bed.get(pin_bed, []) if e != ext_id]
        pin = {"bed_code": pin_bed,
               "partner": {"ext_id": partners[0], "full_name": (pl.persons.get(partners[0]) or {}).get("full_name")}
               if partners else None}
    stays = []
    current = upcoming = None
    for st in s.query(Stay).filter(Stay.person_id == p["id"]).order_by(Stay.date_from, Stay.id):
        bed = pl.beds.get(st.bed_code)
        j = {"id": st.id, "bed_code": st.bed_code, "room_code": bed.room if bed else None,
             "building": bed.building if bed else None, "camp": pl.camps.get(bed.camp_id) if bed else None,
             "date_from": _iso(st.date_from), "date_to": _iso(st.date_to), "method": st.method,
             "method_label": METHOD_LABEL.get(st.method, ""), "status": st.status,
             "out_of_profile": st.out_of_profile, "batch_id": st.batch_id}
        stays.append(j)
        if st.status == "active":
            if st.date_from <= today < st.date_to:
                current = j
            elif st.date_from > today and upcoming is None:
                upcoming = j
    shortages = [_shortage_json(pl, sh) for sh in
                 s.query(Shortage).filter(Shortage.person_id == p["id"], Shortage.status == "open")]
    return {"person": {"id": p["id"], "ext_id": ext_id, "full_name": p["full_name"], "kind": p["kind"],
                       "gender": p["gender"], "department": p["department"], "position": p["position"],
                       "category": p["category"], "camp_id": p["camp_id"], "camp": pl.camps.get(p["camp_id"]),
                       "shift": p["shift"], "rota_group": person.rota_group, "partner_ext_id": p["partner_ext_id"],
                       "organization": person.organization, "purpose": person.purpose, "source": p["source"],
                       "is_new": p["source"] == "excel", "profile_override": p["profile_override"]},
            "profile": prof.as_dict(), "pin": pin, "current_stay": current, "next_stay": upcoming,
            "stays": stays, "shortages": shortages}


def set_profile(ext_id: str, building: str | None, actor: str = "Комендант") -> dict:
    """B11: комендант уточняет профиль; открытые «Уточнить профиль» этого человека сразу проходят подбор."""
    building = (building or "").strip() or None
    resolved = []
    with tx() as s:
        p = s.query(Person).filter(Person.ext_id == ext_id).first()
        if p is None:
            raise ApiError(404, "Человек не найден")
        if building:
            b = s.get(Building, building)
            if b is None:
                raise ApiError(409, f"Корпус {building} не найден")
            if p.camp_id and b.camp_id != p.camp_id:
                raise ApiError(409, f"Корпус {building} в другом лагере: человек живёт в лагере, где работает")
        old = p.profile_override
        p.profile_override = building
        s.add(AuditLog(actor=actor, action="profile", person_id=p.id,
                       details=f"Профиль корпуса: {old or 'по справочнику'} → {building or 'по справочнику'}"))
        s.flush()
        pl = Planner.load(s)
        todo = []
        for sh in s.query(Shortage).filter(Shortage.person_id == p.id, Shortage.status == "open"):
            req = pl.req_for(ext_id, sh.date_from, sh.date_to)
            prof = pl.profile_of(req)
            if prof.status != "ok":
                continue
            cands = [c for c in pl.candidates(req) if not c["out_of_profile"]]
            if cands:
                ps = pl.add_stay(req, cands[0]["bed_code"], method="free", batch_id=sh.batch_id)
                todo.append((sh, ps))
            else:
                sh.kind, sh.reason = "shortage", pl.shortage_reason(req, prof)
        created = apply_plan(s, pl)
        for sh, ps in todo:
            st = created[ps.id]
            sh.status = "resolved"
            _after_assign(s, sh, st, "free")
            resolved.append({"shortage_id": sh.id, "bed_code": st.bed_code, "date_from": _iso(st.date_from),
                             "date_to": _iso(st.date_to)})
        s.flush()
    with tx() as s:
        card = person_card(s, ext_id)
    card["resolved"] = resolved
    return card


# =========================================================================== перенос (K09, K10), нехватка (N01–N04)


def _req_period(pl: Planner, ps: PStay, start: date) -> Req:
    if ps.ext_id in pl.persons:
        return pl.req_for(ps.ext_id, start, ps.d2)
    return Req(ext_id=ps.ext_id, d1=start, d2=ps.d2, kind=ps.kind, full_name=ps.full_name, gender=ps.gender,
               camp_id=ps.camp_id, shift=ps.shift, person_id=ps.person_id)


def _option_json(c: dict) -> dict:
    return {"bed_code": c["bed_code"], "room_code": c["room_code"], "building": c["building"],
            "out_of_profile": c["out_of_profile"], "out_of_profile_label": "Вне профиля" if c["out_of_profile"] else "",
            "room_shift": c["room_shift"], "free_in_room": c["free_in_room"], "pinned": c.get("pinned", False)}


def stay_options(s: Session, stay_id: int) -> list[dict]:
    pl = Planner.load(s)
    ps = pl.stays.get(stay_id)
    if ps is None:
        raise ApiError(404, "Проживание не найдено")
    start = max(ps.d1, config.today())
    if start >= ps.d2:
        return []
    req = _req_period(pl, ps, start)
    return [_option_json(c) for c in pl.candidates(req, include_out_of_profile=True) if c["bed_code"] != ps.bed]


def move_stay(stay_id: int, bed_code: str, actor: str = "Комендант", date_from: date | None = None) -> dict:
    with tx() as s:
        pl = Planner.load(s)
        ps = pl.stays.get(stay_id)
        if ps is None:
            raise ApiError(404, "Проживание не найдено")
        start = max(ps.d1, date_from or config.today())
        if start >= ps.d2:
            raise ApiError(409, "Проживание уже завершено: переносить нечего")
        if bed_code == ps.bed:
            raise ApiError(409, "Человек уже живёт на этой койке")
        req = _req_period(pl, ps, start)
        why = pl.check(req, bed_code)
        if why:
            raise ApiError(409, why)
        prof = pl.profile_of(req)
        oop = not (pl.in_profile(prof, pl.beds[bed_code]) or pl.pin_of.get(ps.ext_id) == bed_code)
        old_bed, old_id, d2 = ps.bed, ps.id, ps.d2
        pl.truncate_stay(ps, start)
        new = pl.add_stay(req, bed_code, method="manual", out_of_profile=oop, batch_id=ps.batch_id)
        created = apply_plan(s, pl)
        st = created[new.id]
        for bk in s.query(GuestBooking).filter(GuestBooking.stay_id == old_id):
            bk.stay_id = st.id
        for r in s.query(ImportRow).filter(ImportRow.bed_code == old_bed, ImportRow.ext_id == ps.ext_id):
            if (r.data or {}).get("stay_id") == old_id:
                r.bed_code, r.method = bed_code, "manual"
                r.data = {**r.data, "stay_id": st.id, "room_code": pl.beds[bed_code].room,
                          "building": pl.beds[bed_code].building, "out_of_profile": oop}
        s.add(AuditLog(actor=actor, action="move", person_id=req.person_id, old_bed=old_bed, new_bed=bed_code,
                       details=f"{req.full_name} ({req.ext_id}), с {fmt(start)} по {fmt(d2)}"
                               + (", вне профиля корпуса" if oop else "")))
        s.flush()
        return {"ok": True, "stay_id": st.id, "old_bed": old_bed, "new_bed": bed_code, "date_from": _iso(start),
                "date_to": _iso(d2), "out_of_profile": oop, "method_label": METHOD_LABEL["manual"]}


def _shortage_json(pl: Planner, sh: Shortage) -> dict:
    p = sh.person
    return {"id": sh.id, "kind": sh.kind, "kind_label": KIND_LABEL.get(sh.kind, sh.kind), "ext_id": p.ext_id,
            "full_name": p.full_name, "person_kind": p.kind, "camp": pl.camps.get(p.camp_id) if pl else None,
            "shift": p.shift, "date_from": _iso(sh.date_from), "date_to": _iso(sh.date_to), "reason": sh.reason,
            "status": sh.status, "batch_id": sh.batch_id}


def list_shortages(s: Session, status: str = "open") -> list[dict]:
    pl = Planner.load(s)
    q = s.query(Shortage)
    if status and status != "all":
        q = q.filter(Shortage.status == status)
    return [_shortage_json(pl, sh) for sh in q.order_by(Shortage.date_from, Shortage.id)]


def _get_shortage(s: Session, sid: int) -> Shortage:
    sh = s.get(Shortage, sid)
    if sh is None:
        raise ApiError(404, "Запись о нехватке не найдена")
    return sh


def shortage_options(s: Session, sid: int) -> list[dict]:
    sh = _get_shortage(s, sid)
    pl = Planner.load(s)
    req = pl.req_for(sh.person.ext_id, sh.date_from, sh.date_to)
    return [_option_json(c) for c in pl.candidates(req, include_out_of_profile=True)]


def _after_assign(s: Session, sh: Shortage, st: Stay, method: str):
    """Синхронизировать бронь гостя и строку книги после назначения из нехватки."""
    for bk in s.query(GuestBooking).filter(GuestBooking.person_id == sh.person_id,
                                           GuestBooking.date_from == sh.date_from,
                                           GuestBooking.date_to == sh.date_to):
        bk.status, bk.stay_id = "placed", st.id
    if sh.batch_id:
        bed = s.get(Bed, st.bed_code)
        for r in s.query(ImportRow).filter(ImportRow.batch_id == sh.batch_id, ImportRow.ext_id == sh.person.ext_id,
                                           ImportRow.status.in_(("shortage", "clarify"))):
            r.status, r.bed_code, r.method = "assigned", st.bed_code, method
            r.reason = "Назначена комендантом из списка нехватки" if method == "manual" else "Назначена после уточнения профиля"
            r.data = {**(r.data or {}), "stay_id": st.id, "room_code": bed.room_code, "building": bed.building_code,
                      "out_of_profile": st.out_of_profile}


def assign_shortage(sid: int, bed_code: str, actor: str = "Комендант") -> dict:
    """N04: повторная проверка и назначение выбранной койки."""
    with tx() as s:
        sh = _get_shortage(s, sid)
        if sh.status != "open":
            raise ApiError(409, "Запись о нехватке уже закрыта")
        pl = Planner.load(s)
        req = pl.req_for(sh.person.ext_id, sh.date_from, sh.date_to)
        why = pl.check(req, bed_code)
        if why:
            raise ApiError(409, why)
        prof = pl.profile_of(req)
        oop = not (pl.in_profile(prof, pl.beds[bed_code]) or pl.pin_of.get(req.ext_id) == bed_code)
        pl._supersede_own(req)
        ps = pl.add_stay(req, bed_code, method="manual", out_of_profile=oop, batch_id=sh.batch_id)
        created = apply_plan(s, pl)
        st = created[ps.id]
        sh.status = "resolved"
        # N10: у человека не остаётся открытой заявки на этот период (дубли того же периода тоже закрываются)
        for other in s.query(Shortage).filter(Shortage.person_id == sh.person_id, Shortage.status == "open",
                                              Shortage.id != sh.id, Shortage.date_from >= sh.date_from,
                                              Shortage.date_to <= sh.date_to):
            other.status = "resolved"
        _after_assign(s, sh, st, "manual")
        s.add(AuditLog(actor=actor, action="assign", person_id=sh.person_id, old_bed=None, new_bed=bed_code,
                       details=f"{req.full_name} ({req.ext_id}), {fmt(sh.date_from)}–{fmt(sh.date_to)}"
                               + (", вне профиля корпуса" if oop else "")))
        s.flush()
        return {"ok": True, "stay_id": st.id, "bed_code": bed_code, "date_from": _iso(sh.date_from),
                "date_to": _iso(sh.date_to), "out_of_profile": oop, "method_label": METHOD_LABEL["manual"]}


# =========================================================================== журнал, «Моя койка»


def audit_log(s: Session, limit: int = 500) -> list[dict]:
    people = {p.id: p for p in s.query(Person)}
    out = []
    for a in s.query(AuditLog).order_by(AuditLog.id.desc()).limit(limit):
        p = people.get(a.person_id)
        out.append({"id": a.id, "at": a.at.isoformat(timespec="seconds") if a.at else None, "actor": a.actor,
                    "action": a.action, "action_label": ACTION_LABEL.get(a.action, a.action),
                    "ext_id": p.ext_id if p else None, "full_name": p.full_name if p else None,
                    "old_bed": a.old_bed, "new_bed": a.new_bed, "details": a.details})
    return out


def my_bed(s: Session, person_id: int | None, day: date) -> dict:
    if not person_id:
        raise ApiError(404, "На эту дату койка не назначена")
    st = (s.query(Stay).filter(Stay.person_id == person_id, Stay.status == "active", Stay.date_from <= day,
                               Stay.date_to > day).order_by(Stay.date_from.desc()).first())
    if st is None:
        raise ApiError(404, "На эту дату койка не назначена")
    bed = s.get(Bed, st.bed_code)
    camp = s.get(Camp, bed.camp_id)
    return {"camp": camp.name, "building": bed.building_code, "room_code": bed.room_code, "bed_code": bed.code,
            "date_from": _iso(st.date_from), "date_to": _iso(st.date_to),
            "method_label": METHOD_LABEL.get(st.method, "")}
