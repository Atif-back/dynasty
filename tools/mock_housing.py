"""Мок-сервер API расселения для самопроверки интерфейса коменданта (не часть приложения).

Запуск из корня проекта:  python tools/mock_housing.py   → http://127.0.0.1:8103/
Раздаёт app/static и отвечает по docs/CONTRACT.md правдоподобными данными из data/seed
(в памяти, без БД). Подбор упрощённый: закреплённая койка, иначе первая свободная в лагере.

Особые режимы для проверки ошибок:
  * имя загружаемого файла содержит «конфликт» → «Сохранить назначения» отвечает 409 с аудитом;
  * MOCK_FAIL=/api/housing/log → этот путь отвечает 500 (можно перечислить через запятую);
  * MOCK_MISSING=/api/housing/free → этот путь отвечает 404.
"""
import base64
import csv
import io
import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import uvicorn
from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "data" / "seed"
STATIC = ROOT / "app" / "static"
TODAY = date(2026, 12, 10)
PURPOSE = {
    "П1": "Инженеры и руководители", "П2": "Фабрика, энергетика, ремонт",
    "П3": "Транспорт, хозслужба; 2-й этаж женский", "П4": "Гости и подрядчики",
    "Л1": "Рудник, дневная смена", "Л2": "Рудник, ночная смена",
}


def read(prefix):
    import unicodedata
    for p in SEED.iterdir():
        if unicodedata.normalize("NFC", p.name).startswith(prefix):
            with open(p, encoding="utf-8-sig", newline="") as f:
                return [{k.strip(): (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f, delimiter=";")]
    return []


def d(s):
    return datetime.strptime(s, "%d.%m.%Y").date()


def iso(x):
    return x.isoformat() if x else None


# ------------------------------------------------------------------ данные
CAMPS, ROOMS, BEDS, PEOPLE, PINS, STAYS = {}, {}, {}, {}, {}, []
for r in read("комнаты"):
    CAMPS.setdefault(r["Лагерь"], len(CAMPS) + 1)
    ROOMS[r["Комната"]] = dict(code=r["Комната"], building=r["Корпус"], camp=r["Лагерь"], floor=int(r["Этаж"]),
                               capacity=int(r["Мест"]), female_floor=r["Женский этаж"] == "да",
                               on_repair=r["Статус"] != "работает")
for r in read("сотрудники"):
    PEOPLE[r["Таб. №"]] = dict(ext_id=r["Таб. №"], full_name=r["ФИО"], kind="employee", gender=r["Пол"],
                               department=r["Подразделение"], position=r["Должность"], category=r["Категория"],
                               camp=r["Лагерь"], shift=r["Смена"], rota_group=r["Вахтовая группа"],
                               partner_ext_id=r["Сменщик (таб. №)"] or None, source="directory", override=None)
for r in read("койко_места"):
    BEDS[r["Койко-место"]] = dict(code=r["Койко-место"], room=r["Комната"], building=r["Корпус"], camp=r["Лагерь"])
    for col in ("Закреплено за (таб. №)", "Сменщик (таб. №)"):
        if r[col]:
            PINS[r[col]] = r["Койко-место"]
for r in read("гости"):
    PEOPLE.setdefault(r["ID"], dict(ext_id=r["ID"], full_name=r["ФИО"], kind="guest", gender=r["Пол"],
                                    organization=r["Организация"], purpose=r["Цель"], camp="Пионерский лагерь",
                                    department="", position="", shift=None, source="booking", override=None))
for r in read("заселение"):
    ext = r["Таб. № / ID"]
    if ext not in PEOPLE:
        PEOPLE[ext] = dict(ext_id=ext, full_name=r["ФИО"], kind="guest" if r["Кто"] == "Гость" else "employee",
                           gender="М", camp=r["Лагерь"], department="", position="", shift=None, source="directory", override=None)
    STAYS.append(dict(id=len(STAYS) + 1, ext_id=ext, bed=r["Койко-место"], date_from=d(r["Заехал"]),
                      date_to=d(r["Плановый выезд"]), method="pinned" if PINS.get(ext) == r["Койко-место"] else "free",
                      status="active", out_of_profile=False))

SHORTAGES = [
    dict(id=1, ext_id="1505", date_from=date(2026, 12, 12), date_to=date(2026, 12, 27),
         reason="В П2 свободна 1 койка, но в комнате живёт ночная смена"),
    dict(id=2, ext_id="Г-073", date_from=date(2026, 12, 14), date_to=date(2026, 12, 20),
         reason="В П4 нет свободных коек на весь период 14.12.2026 – 20.12.2026"),
]
LOG = [dict(id=1, at="2026-12-09T18:20:00", actor="Комендант", action="move", ext_id="1002",
            full_name=PEOPLE.get("1002", {}).get("full_name", ""), old_bed="П1-201-1", new_bed="П1-201-1",
            details="Пример записи журнала")]
IMPORTS = {}


def method_label(m):
    return {"pinned": "Закреплённая", "free": "Свободная", "manual": "Назначена вручную"}.get(m)


def occupied(bed, d1, d2, skip_stay=None):
    for s in STAYS:
        if s["status"] == "active" and s["bed"] == bed and s["id"] != skip_stay and s["date_from"] < d2 and d1 < s["date_to"]:
            return s
    return None


def profile_of(p):
    if p.get("override"):
        return dict(building=p["override"], source="override", ambiguous=False)
    if p["kind"] == "guest":
        return dict(building="П3" if p["gender"] == "Ж" else "П4", source="guest", ambiguous=False)
    if p["ext_id"] in PINS:
        return dict(building=BEDS[PINS[p["ext_id"]]]["building"], source="pin", ambiguous=False)
    if p.get("camp") == "Лагерь 2700":
        return dict(building="Л1" if p.get("shift") == "Дневная" else "Л2", source="camp", ambiguous=False)
    return dict(building=None, source="rule", ambiguous=True)


def check(path):
    if path in [x for x in os.environ.get("MOCK_FAIL", "").split(",") if x]:
        raise HTTPException(500, "Internal Server Error")
    if path in [x for x in os.environ.get("MOCK_MISSING", "").split(",") if x]:
        raise HTTPException(404, "Not Found")


# ------------------------------------------------------------------ приложение
app = FastAPI(title="mock housing")


@app.middleware("http")
async def failures(request: Request, call_next):
    try:
        check(request.url.path)
    except HTTPException as e:
        return JSONResponse({"detail": e.detail}, status_code=e.status_code)
    return await call_next(request)


class LoginIn(BaseModel):
    role: str
    login: str = ""


@app.post("/api/login")
def login(body: LoginIn, response: Response):
    if body.role == "commandant":
        user = {"role": "commandant", "name": "Комендант"}
    elif body.role == "worker":
        p = PEOPLE.get(body.login.strip())
        if not p or p["kind"] != "employee":
            raise HTTPException(404, "Сотрудник с таким табельным номером не найден")
        user = {"role": "worker", "name": p["full_name"], "ext_id": p["ext_id"]}
    elif body.role == "instructor":
        names = {r["Инструктор"] for r in read("спорт_объекты")}
        if body.login.strip() not in names:
            raise HTTPException(404, "Инструктор не найден")
        user = {"role": "instructor", "name": body.login.strip()}
    else:
        raise HTTPException(400, "Неизвестная роль")
    response.set_cookie("session", base64.urlsafe_b64encode(json.dumps(user).encode()).decode(), httponly=True, samesite="lax")
    return {"user": user, "token": "mock"}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie("session")
    return {"ok": True}


def user_of(request: Request, role="commandant"):
    try:
        u = json.loads(base64.urlsafe_b64decode((request.cookies.get("session") or "").encode()))
    except Exception:
        raise HTTPException(401, "Войдите в систему")
    if role and u.get("role") != role:
        raise HTTPException(403, "Действие недоступно для вашей роли")
    return u


@app.get("/api/me")
def me(request: Request):
    return user_of(request, role=None)


@app.get("/api/login-options")
def login_options():
    return {"instructors": sorted({r["Инструктор"] for r in read("спорт_объекты")}),
            "camps": [{"id": i, "name": n} for n, i in CAMPS.items()]}


# ---------------------------------------------- свободные места
@app.get("/api/housing/free")
def free(request: Request, date: str | None = None, camp_id: int | None = None, building: str | None = None):
    user_of(request)
    day = datetime.strptime(date, "%Y-%m-%d").date() if date else TODAY
    out = []
    for cname, cid in CAMPS.items():
        if camp_id and cid != camp_id:
            continue
        blds = []
        for code in sorted({r["building"] for r in ROOMS.values() if r["camp"] == cname}):
            if building and code != building:
                continue
            rooms = []
            for r in sorted((r for r in ROOMS.values() if r["building"] == code), key=lambda r: r["code"]):
                beds = [b for b in BEDS.values() if b["room"] == r["code"]]
                fr = 0 if r["on_repair"] else sum(1 for b in beds if not occupied(b["code"], day, day + timedelta(days=1)))
                rooms.append(dict(code=r["code"], floor=r["floor"], capacity=r["capacity"], free=fr,
                                  female_floor=r["female_floor"], on_repair=r["on_repair"]))
            blds.append(dict(code=code, purpose=PURPOSE.get(code, ""), free=sum(x["free"] for x in rooms),
                             total=sum(x["capacity"] for x in rooms if not x["on_repair"]), rooms=rooms))
        out.append(dict(id=cid, name=cname, free=sum(b["free"] for b in blds), total=sum(b["total"] for b in blds),
                        buildings=blds))
    return {"date": iso(day), "camps": out}


@app.get("/api/housing/rooms/{code}")
def room(code: str, request: Request, date: str | None = None):
    user_of(request)
    r = ROOMS.get(code)
    if not r:
        raise HTTPException(404, "Комната не найдена")
    day = datetime.strptime(date, "%Y-%m-%d").date() if date else TODAY
    beds = []
    for b in sorted((b for b in BEDS.values() if b["room"] == code), key=lambda b: b["code"]):
        s = occupied(b["code"], day, day + timedelta(days=1))
        occ = None
        if s:
            p = PEOPLE[s["ext_id"]]
            occ = dict(stay_id=s["id"], kind=p["kind"], ext_id=p["ext_id"], full_name=p["full_name"], shift=p.get("shift"),
                       date_from=iso(s["date_from"]), date_to=iso(s["date_to"]), method_label=method_label(s["method"]))
        pins = [dict(ext_id=e, full_name=PEOPLE[e]["full_name"]) for e, bc in PINS.items() if bc == b["code"] and e in PEOPLE]
        beds.append(dict(code=b["code"], occupant=occ, pins=pins))
    return {"room": dict(code=code, building=r["building"], camp=r["camp"], floor=r["floor"], capacity=r["capacity"],
                         female_floor=r["female_floor"], on_repair=r["on_repair"]), "beds": beds}


# ---------------------------------------------- люди
def stay_out(s):
    b = BEDS[s["bed"]]
    return dict(id=s["id"], bed_code=s["bed"], room_code=b["room"], building=b["building"], camp=b["camp"],
                date_from=iso(s["date_from"]), date_to=iso(s["date_to"]), method=s["method"],
                method_label=method_label(s["method"]), status=s["status"], out_of_profile=s["out_of_profile"])


@app.get("/api/housing/people")
def people(request: Request, q: str = ""):
    user_of(request)
    q = q.strip().lower()
    res = [p for p in PEOPLE.values() if q and (q in p["full_name"].lower() or p["ext_id"].lower().startswith(q))]
    return [dict(ext_id=p["ext_id"], full_name=p["full_name"], kind=p["kind"], camp=p.get("camp"), shift=p.get("shift"),
                 department=p.get("department"), position=p.get("position")) for p in res[:50]]


@app.get("/api/housing/people/{ext_id}")
def person(ext_id: str, request: Request):
    user_of(request)
    p = PEOPLE.get(ext_id)
    if not p:
        raise HTTPException(404, "Сотрудник или гость не найден")
    stays = sorted((s for s in STAYS if s["ext_id"] == ext_id), key=lambda s: s["date_from"])
    cur = next((s for s in stays if s["status"] == "active" and s["date_from"] <= TODAY < s["date_to"]), None)
    if cur is None:
        cur = next((s for s in stays if s["status"] == "active" and s["date_from"] > TODAY), None)
    pin = None
    if ext_id in PINS:
        partner = p.get("partner_ext_id")
        pin = dict(bed_code=PINS[ext_id], partner=dict(ext_id=partner, full_name=PEOPLE[partner]["full_name"]) if partner in PEOPLE else None)
    pd = {k: v for k, v in p.items() if k != "override"}
    return {"person": pd, "profile": profile_of(p), "pin": pin, "current_stay": stay_out(cur) if cur else None,
            "stays": [stay_out(s) for s in stays]}


class ProfileIn(BaseModel):
    building: str


@app.post("/api/housing/people/{ext_id}/profile")
def set_profile(ext_id: str, body: ProfileIn, request: Request):
    user_of(request)
    p = PEOPLE.get(ext_id)
    if not p:
        raise HTTPException(404, "Сотрудник не найден")
    if body.building not in PURPOSE:
        raise HTTPException(400, "Неизвестный корпус")
    p["override"] = body.building
    LOG.append(dict(id=len(LOG) + 1, at=datetime.now().isoformat(timespec="seconds"), actor="Комендант", action="profile",
                    ext_id=ext_id, full_name=p["full_name"], old_bed=None, new_bed=None, details=f"Корпус профиля {body.building}"))
    return {"ok": True, "profile": profile_of(p)}


def options_for(p, d1, d2, skip_stay=None):
    prof = profile_of(p)["building"]
    out = []
    for b in sorted(BEDS.values(), key=lambda b: (b["building"] != prof, b["code"])):
        r = ROOMS[b["room"]]
        if r["on_repair"] or b["camp"] != p.get("camp", b["camp"]):
            continue
        if (p["gender"] == "Ж") != r["female_floor"]:
            continue
        if occupied(b["code"], d1, d2, skip_stay):
            continue
        mates = [occupied(x["code"], d1, d2) for x in BEDS.values() if x["room"] == b["room"]]
        shifts = {PEOPLE[m["ext_id"]].get("shift") for m in mates if m}
        shifts.discard(None)
        if p.get("shift") and shifts and shifts != {p["shift"]}:
            continue
        out.append(dict(bed_code=b["code"], room_code=b["room"], building=b["building"], out_of_profile=b["building"] != prof,
                        room_shift=next(iter(shifts), None), free_in_room=sum(1 for m in mates if not m)))
        if len(out) >= 12:
            break
    return out


@app.get("/api/housing/stays/{stay_id}/options")
def stay_options(stay_id: int, request: Request):
    user_of(request)
    s = next((s for s in STAYS if s["id"] == stay_id), None)
    if not s:
        raise HTTPException(404, "Проживание не найдено")
    return options_for(PEOPLE[s["ext_id"]], max(s["date_from"], TODAY), s["date_to"], skip_stay=stay_id)


class BedIn(BaseModel):
    bed_code: str


@app.post("/api/housing/stays/{stay_id}/move")
def move(stay_id: int, body: BedIn, request: Request):
    user_of(request)
    s = next((s for s in STAYS if s["id"] == stay_id), None)
    if not s:
        raise HTTPException(404, "Проживание не найдено")
    b = BEDS.get(body.bed_code)
    if not b:
        raise HTTPException(404, "Койка не найдена")
    if ROOMS[b["room"]]["on_repair"]:
        raise HTTPException(409, f"Комната {b['room']} на ремонте")
    if occupied(b["code"], max(s["date_from"], TODAY), s["date_to"], skip_stay=stay_id):
        raise HTTPException(409, f"Койка {b['code']} занята на часть периода")
    old = s["bed"]
    s.update(bed=b["code"], method="manual")
    p = PEOPLE[s["ext_id"]]
    LOG.append(dict(id=len(LOG) + 1, at=datetime.now().isoformat(timespec="seconds"), actor="Комендант", action="move",
                    ext_id=p["ext_id"], full_name=p["full_name"], old_bed=old, new_bed=b["code"], details=""))
    return stay_out(s)


# ---------------------------------------------- нехватка
@app.get("/api/housing/shortages")
def shortages(request: Request, status: str = "open"):
    user_of(request)
    out = []
    for s in SHORTAGES:
        p = PEOPLE.get(s["ext_id"]) or {}
        out.append(dict(id=s["id"], kind=p.get("kind", "employee"), ext_id=s["ext_id"], full_name=p.get("full_name", ""),
                        camp=p.get("camp"), shift=p.get("shift"), date_from=iso(s["date_from"]), date_to=iso(s["date_to"]),
                        reason=s["reason"]))
    return out


@app.get("/api/housing/shortages/{sid}/options")
def shortage_options(sid: int, request: Request):
    user_of(request)
    s = next((s for s in SHORTAGES if s["id"] == sid), None)
    if not s:
        raise HTTPException(404, "Запись не найдена")
    return options_for(PEOPLE[s["ext_id"]], s["date_from"], s["date_to"])


@app.post("/api/housing/shortages/{sid}/assign")
def shortage_assign(sid: int, body: BedIn, request: Request):
    user_of(request)
    s = next((s for s in SHORTAGES if s["id"] == sid), None)
    if not s:
        raise HTTPException(404, "Запись не найдена")
    if body.bed_code not in BEDS:
        raise HTTPException(404, "Койка не найдена")
    if occupied(body.bed_code, s["date_from"], s["date_to"]):
        raise HTTPException(409, f"Койка {body.bed_code} уже занята на эти даты")
    prof = profile_of(PEOPLE[s["ext_id"]])["building"]
    st = dict(id=len(STAYS) + 1, ext_id=s["ext_id"], bed=body.bed_code, date_from=s["date_from"], date_to=s["date_to"],
              method="manual", status="active", out_of_profile=BEDS[body.bed_code]["building"] != prof)
    STAYS.append(st)
    SHORTAGES.remove(s)
    p = PEOPLE[s["ext_id"]]
    LOG.append(dict(id=len(LOG) + 1, at=datetime.now().isoformat(timespec="seconds"), actor="Комендант", action="assign",
                    ext_id=p["ext_id"], full_name=p["full_name"], old_bed=None, new_bed=body.bed_code, details=""))
    return stay_out(st)


@app.get("/api/housing/log")
def log(request: Request):
    user_of(request)
    return list(reversed(LOG))


# ---------------------------------------------- загрузки Excel
def parse_book(content: bytes):
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    sheets, sheet_errors = {}, []
    for name in ("Заезд", "Выезд"):
        if name not in wb.sheetnames:
            sheet_errors.append(dict(sheet=name, message="Лист отсутствует в книге"))
            continue
        rows = list(wb[name].iter_rows(values_only=True))
        hdr = next((i for i, r in enumerate(rows) if r and "Таб. №" in [str(c or "").strip() for c in r]), None)
        if hdr is None:
            sheet_errors.append(dict(sheet=name, message="Не найдена строка заголовков с полем «Таб. №»"))
            continue
        cols = [str(c or "").strip() for c in rows[hdr]]
        sheets[name] = [(hdr + 2 + i, dict(zip(cols, r))) for i, r in enumerate(rows[hdr + 1:]) if any(r)]
    return sheets, sheet_errors


def to_date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v or "").strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def make_row(rid, sheet, row_no, data):
    ext = str(data.get("Таб. №") or "").strip()
    d1, d2 = to_date(data.get("Дата заезда")), to_date(data.get("Дата выезда"))
    errors = []
    if not ext:
        errors.append(dict(field="Таб. №", message="Не заполнено", blocking=True))
    if not d1:
        errors.append(dict(field="Дата заезда", message="Дату нельзя прочитать", blocking=True))
    if not d2:
        errors.append(dict(field="Дата выезда", message="Дату нельзя прочитать", blocking=True))
    if d1 and d2 and d2 < d1:
        errors.append(dict(field="Дата выезда", message="Проверьте даты заезда и выезда", blocking=True))
    camp = str(data.get("Лагерь") or "").strip()
    if camp and camp not in CAMPS:
        errors.append(dict(field="Лагерь", message="Неизвестный лагерь", blocking=True))
    shift = str(data.get("Смена") or "").strip()
    if shift and shift not in ("Дневная", "Ночная"):
        errors.append(dict(field="Смена", message="Неизвестная смена", blocking=True))
    is_new = sheet == "Заезд" and ext and ext not in PEOPLE
    if is_new:
        PEOPLE[ext] = dict(ext_id=ext, full_name=str(data.get("ФИО") or ""), kind="employee", gender=str(data.get("Пол") or ""),
                           department=str(data.get("Подразделение") or ""), position=str(data.get("Должность") or ""),
                           category=None, camp=camp, shift=shift, source="excel", override=None)
    bed = None
    if sheet == "Выезд":
        s = next((s for s in STAYS if s["ext_id"] == ext and s["status"] == "active"), None)
        bed = s["bed"] if s else None
    return dict(id=rid, sheet=sheet, row_no=row_no, ext_id=ext, full_name=str(data.get("ФИО") or ""),
                gender=str(data.get("Пол") or ""), department=str(data.get("Подразделение") or ""),
                position=str(data.get("Должность") or ""), shift=shift, camp=camp, date_from=iso(d1), date_to=iso(d2),
                note=str(data.get("Примечание") or "") or None, is_new=bool(is_new), errors=errors, warnings=[],
                status="error" if errors else ("departure" if sheet == "Выезд" else "pending"),
                status_label=None, bed_code=bed, room_code=BEDS[bed]["room"] if bed else None,
                building=BEDS[bed]["building"] if bed else None, method=None, method_label=None, reason="", out_of_profile=False)


def recount(v):
    rows = v["arrivals"] + v["guests"]
    v["batch"]["counts"] = dict(arrivals=len(v["arrivals"]), departures=len(v["departures"]), errors=len(v["errors"]),
                                assigned=sum(r["status"] == "assigned" for r in rows),
                                shortage=sum(r["status"] == "shortage" for r in rows),
                                clarify=sum(r["status"] == "clarify" for r in rows))
    return v


@app.post("/api/housing/imports")
async def upload(request: Request, file: UploadFile = File(...)):
    user_of(request)
    content = await file.read()
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise HTTPException(400, "Нужен файл Excel в формате .xlsx")
    try:
        sheets, sheet_errors = parse_book(content)
    except Exception:
        raise HTTPException(400, "Файл не читается как книга Excel")
    bid = len(IMPORTS) + 1
    rows, rid = {"Заезд": [], "Выезд": []}, bid * 10000
    for name, items in sheets.items():
        for row_no, data in items:
            rid += 1
            rows[name].append(make_row(rid, name, row_no, data))
    arr, dep = rows["Заезд"], rows["Выезд"]
    # X16: номер на обоих листах — предупреждение
    dep_by = {r["ext_id"]: r for r in dep}
    for r in arr:
        if r["ext_id"] in dep_by:
            msg = f"Табельный номер есть на листах «Заезд» и «Выезд»"
            r["warnings"].append(dict(message=msg, rows=[r["row_no"], dep_by[r["ext_id"]]["row_no"]]))
    rota = None
    try:
        rota = datetime.strptime(Path(file.filename).stem.split("_")[-1], "%Y-%m-%d").date()
    except Exception:
        pass
    guests = []
    if rota:
        for g in read("гости"):
            g1 = d(g["Дата заезда"])
            if rota <= g1 < rota + timedelta(days=4):
                rid += 1
                guests.append(dict(id=rid, sheet="Гость (бронь)", row_no=0, ext_id=g["ID"], full_name=g["ФИО"], gender=g["Пол"],
                                   department=g["Организация"], position=g["Цель"], shift=None, camp="Пионерский лагерь",
                                   date_from=iso(g1), date_to=iso(d(g["Дата выезда"])), note=None, is_new=False, errors=[],
                                   warnings=[], status="pending", status_label=None, bed_code=None, room_code=None,
                                   building=None, method=None, method_label=None, reason="", out_of_profile=False))
    errors = [dict(sheet=r["sheet"], row_no=r["row_no"], field=e["field"], message=e["message"], blocking=e["blocking"])
              for r in arr + dep for e in r["errors"]]
    v = dict(batch=dict(id=bid, filename=file.filename, rota_date=iso(rota), status="preview", sheet_errors=sheet_errors,
                        created_at=datetime.now().isoformat(timespec="seconds"), counts={}),
             arrivals=arr, departures=dep, guests=guests, errors=errors, audit=None)
    IMPORTS[bid] = recount(v)
    return v


def get_import(bid):
    v = IMPORTS.get(bid)
    if not v:
        raise HTTPException(404, "Загрузка не найдена")
    return v


@app.get("/api/housing/imports")
def imports(request: Request):
    user_of(request)
    return [dict(id=v["batch"]["id"], filename=v["batch"]["filename"], rota_date=v["batch"]["rota_date"],
                 status=v["batch"]["status"], created_at=v["batch"]["created_at"], counts=v["batch"]["counts"])
            for v in sorted(IMPORTS.values(), key=lambda v: -v["batch"]["id"])]


@app.get("/api/housing/imports/{bid}")
def import_view(bid: int, request: Request):
    user_of(request)
    return get_import(bid)


@app.post("/api/housing/imports/{bid}/allocate")
def allocate(bid: int, request: Request):
    user_of(request)
    v = get_import(bid)
    leaving = {r["bed_code"]: to_date(r["date_to"]) for r in v["departures"] if r["bed_code"] and not r["errors"]}
    taken = {}
    for r in v["arrivals"] + v["guests"]:
        if r["errors"]:
            r.update(status="error", reason="Строка с ошибкой не участвует в подборе")
            continue
        p = PEOPLE.get(r["ext_id"]) or {}
        d1, d2 = to_date(r["date_from"]), to_date(r["date_to"])
        r.update(bed_code=None, room_code=None, building=None, method=None, method_label=None, reason="", out_of_profile=False)

        def free_bed(code):
            s = occupied(code, d1, d2)
            if s and not (code in leaving and leaving[code] <= d1):
                return False
            return all(not (a < d2 and d1 < b) for a, b in taken.get(code, []))

        pin = PINS.get(r["ext_id"])
        prof = profile_of(p) if p else dict(building=None, ambiguous=True)
        if pin and free_bed(pin) and not ROOMS[BEDS[pin]["room"]]["on_repair"]:
            bed, method = pin, "pinned"
        elif prof["ambiguous"]:
            r.update(status="clarify", reason="Профиль корпуса по подразделению и должности неоднозначен")
            continue
        else:
            bed = next((b["code"] for b in sorted(BEDS.values(), key=lambda b: b["code"])
                        if b["building"] == prof["building"] and b["code"] not in PINS.values() and free_bed(b["code"])
                        and not ROOMS[b["room"]]["on_repair"]
                        and (r["gender"] == "Ж") == ROOMS[b["room"]]["female_floor"]), None)
            method = "free"
        if not bed:
            r.update(status="shortage", reason=f"В {prof['building']} нет допустимых коек на весь период {r['date_from']} – {r['date_to']}")
            continue
        taken.setdefault(bed, []).append((d1, d2))
        b = BEDS[bed]
        r.update(status="assigned", bed_code=bed, room_code=b["room"], building=b["building"], method=method,
                 method_label=method_label(method))
    v["audit"] = None
    return recount(v)


AUDIT_TITLES = [
    ("1", "Лагерь работы"), ("2", "Разделение смен по комнатам"), ("3", "Общая койка сменщиков в разные вахты"),
    ("4", "Женский этаж"), ("5", "Исключение ремонтируемых комнат"), ("6", "Нехватка вместо недопустимых назначений"),
]


@app.post("/api/housing/imports/{bid}/save")
def save(bid: int, request: Request):
    user_of(request)
    v = get_import(bid)
    conflict = "конфликт" in (v["batch"]["filename"] or "").lower()
    checks = []
    for rule, title in AUDIT_TITLES:
        viol = []
        if conflict and rule == "2":
            viol = [dict(rule=rule, who="1003 Пример Сотрудник", bed="П2-105-1", date="2026-12-12",
                         message="В комнате П2-105 на 12.12.2026 оказались дневная и ночная смены")]
        checks.append(dict(rule=rule, title=title, ok=not viol, violations=viol))
    audit = dict(ok=not conflict, checks=checks)
    if conflict:
        return JSONResponse({"detail": "Аудит выявил нарушения. План не сохранён.", "audit": audit}, status_code=409)
    for r in v["arrivals"] + v["guests"]:
        if r["status"] == "assigned" and not any(s["ext_id"] == r["ext_id"] and s["date_from"] == to_date(r["date_from"]) for s in STAYS):
            STAYS.append(dict(id=len(STAYS) + 1, ext_id=r["ext_id"], bed=r["bed_code"], date_from=to_date(r["date_from"]),
                              date_to=to_date(r["date_to"]), method=r["method"], status="active", out_of_profile=False))
    v["batch"]["status"] = "saved"
    v["audit"] = audit
    return v


@app.get("/api/housing/imports/{bid}/export.csv")
def export_csv(bid: int, request: Request):
    user_of(request)
    v = get_import(bid)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Таб. №", "Лагерь", "Корпус", "Комната", "Койка", "Статус", "Причина"])
    for r in v["arrivals"]:
        w.writerow([r["ext_id"], r["camp"], r["building"] or "", r["room_code"] or "", r["bed_code"] or "", r["status"], r["reason"]])
    name = (v["batch"]["filename"] or "import").replace(".xlsx", "") + ".csv"
    from urllib.parse import quote
    return Response(("﻿" + buf.getvalue()).encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("MOCK_PORT", "8103")))
