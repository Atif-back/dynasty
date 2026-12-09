"""Приёмочные сценарии расселения по docs/TZ_day2.txt на книгах организаторов. Каждая проверка печатает
фактические числа. База своя и пересоздаётся (app.seed.reset); при любом провале код возврата 1.

Запуск из каталога проекта (PowerShell):
    $env:DATABASE_URL='sqlite:///var/acceptance.db'; $env:JERUY_TODAY='2026-12-10'; python -m app.housing.acceptance_check
Ключ --no-browser — без проверки интерфейса в headless-браузере (Playwright, uvicorn на порту 8121).
"""
import os
import sys

os.environ.setdefault("DATABASE_URL", "sqlite:///var/acceptance.db")
os.environ.setdefault("JERUY_TODAY", "2026-12-10")

import re  # noqa: E402
import socket  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402
from datetime import date  # noqa: E402
from pathlib import Path  # noqa: E402

import openpyxl  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import config, db, seed  # noqa: E402
from app.housing import advice as adv  # noqa: E402
from app.housing import service as svc  # noqa: E402
from app.main import app  # noqa: E402
from app.models import BedPin, Person, RoomRepair, Shortage, Stay  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

FAILS: list[str] = []
D = date.fromisoformat
ROOT = Path(__file__).resolve().parents[2]
PORT = 8121
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def ok(name: str, cond: bool, detail: str = ""):
    print(f"  [{'OK ' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILS.append(f"{name}: {detail}")


def info(text: str):
    print(f"      {text}")


def reset():
    seed.reset(db.engine)


def books() -> list[Path]:
    return sorted(config.EXCEL_DIR.glob("*.xlsx"))


def book(name: str) -> Path:
    return next(p for p in books() if name in p.name)


class Api:
    """HTTP через TestClient под ролью «Комендант»."""

    def __init__(self, cl: TestClient):
        self.cl = cl
        r = cl.post("/api/login", json={"role": "commandant"})
        assert r.status_code == 200, r.text
        self.h = {"Authorization": f"Bearer {r.json()['token']}"}

    def get(self, path, **params):
        return self.cl.get("/api/housing" + path, params=params, headers=self.h)

    def post(self, path, json=None):
        return self.cl.post("/api/housing" + path, json=json, headers=self.h)

    def upload(self, name: str, content: bytes):
        r = self.cl.post("/api/housing/imports", files={"file": (name, content, XLSX)}, headers=self.h)
        assert r.status_code == 200, r.text[:300]
        return r.json()

    def load_save(self, p: Path) -> dict:
        v = self.upload(p.name, p.read_bytes())
        r = self.post(f"/imports/{v['batch']['id']}/save")
        assert r.status_code == 200, f"{p.name}: {r.text[:500]}"
        return r.json()


def row(view, ext_id, sheet="arrivals"):
    return next((r for r in view[sheet] if r["ext_id"] == ext_id), None)


# =========================================================================== 1. контрольный заезд


def c1_control_arrival(api: Api):
    print("1. Контрольный заезд (стр. 13, 16): книга 12.12, № 1003 → П1-201-2 «Закреплённая», после сохранения "
          "видна в комнате П1-201")
    reset()
    with db.tx() as s:
        n_initial = s.query(Stay).filter(Stay.status == "active").count()
    v = api.upload(book("2026-12-12").name, book("2026-12-12").read_bytes())
    bid = v["batch"]["id"]
    v = api.post(f"/imports/{bid}/allocate").json()
    r = row(v, "1003")
    info(f"подбор: № 1003 → {r['bed_code']}, способ «{r['method_label']}», статус «{r['status_label']}»")
    ok("№ 1003 → П1-201-2", r["bed_code"] == "П1-201-2", str(r["bed_code"]))
    ok("Способ «Закреплённая»", r["method_label"] == "Закреплённая", r["method_label"])
    with db.tx() as s:
        n_before = s.query(Stay).filter(Stay.status == "active").count()
    ok("До сохранения проживания не меняются (K04)", n_before == n_initial, f"{n_initial} → {n_before}")
    v = api.post(f"/imports/{bid}/save").json()
    ok("Сохранено, аудит прошёл", v["batch"]["status"] == "saved" and v["audit"]["ok"], v["batch"]["status"])
    rm = api.get("/rooms/П1-201", date="2026-12-12").json()
    occ = {b["code"]: (b["occupant"] or {}) for b in rm["beds"]}
    o = occ.get("П1-201-2") or {}
    info(f"GET /rooms/П1-201?date=2026-12-12: П1-201-2 — {o.get('full_name')} ({o.get('ext_id')}), "
         f"«{o.get('method_label')}», {o.get('date_from')}–{o.get('date_to')}")
    ok("В комнате П1-201 на 12.12 на П1-201-2 живёт № 1003 (K05, K08)", o.get("ext_id") == "1003", str(o))
    card = api.get("/people/1003").json()
    cur = [x for x in card["stays"] if x["status"] == "active" and x["date_from"] == "2026-12-12"]
    ok("Карточка: способ «Закреплённая» (K12)", len(cur) == 1 and cur[0]["method_label"] == "Закреплённая",
       str(cur))
    with db.tx() as s:
        info(f"активных проживаний до/после сохранения: {n_before} → "
             f"{s.query(Stay).filter(Stay.status == 'active').count()}")


# =========================================================================== 2. ручной выбор при нехватке


def c2_manual_shortage(api: Api) -> dict:
    print("2. Ручной выбор при нехватке (стр. 16): книги до 19.01.2027 включительно, № 2039, 47 → 46 вариантов, "
          "П3-115-1")
    reset()
    last = None
    for p in books():
        if p.name > "Вахта_2027-01-19.xlsx":
            break
        if "2027-01-19" in p.name:
            v = api.upload(p.name, p.read_bytes())
            bid = v["batch"]["id"]
            pv = api.post(f"/imports/{bid}/allocate").json()
            c = pv["batch"]["counts"]
            r = row(pv, "2039")
            info(f"предпросмотр 19.01: заездов {c['arrivals']}, назначено {c['assigned']}, нехватка {c['shortage']}")
            info(f"№ 2039 в предпросмотре: «{r['status_label']}» — {r['reason']}")
            last = api.post(f"/imports/{bid}/save").json()
        else:
            last = api.load_save(p)
    c = last["batch"]["counts"]
    info(f"сохранено 19.01: заездов {c['arrivals']}, назначено {c['assigned']}, нехватка {c['shortage']}, "
         f"уточнить {c['clarify']}, ошибок {c['errors']}")
    ok("В последней книге 127 заездов", c["arrivals"] == 127, str(c["arrivals"]))
    ok("126 автоматических назначений", c["assigned"] == 126, str(c["assigned"]))
    short_rows = [r["ext_id"] for r in last["arrivals"] if r["status"] == "shortage"]
    ok("В «Не хватило мест» — № 2039", short_rows == ["2039"], str(short_rows))
    lst = api.get("/shortages").json()
    sh = next((x for x in lst if x["ext_id"] == "2039"), None)
    ok("№ 2039 в открытом списке нехватки (K02: имя, номер, причина)", sh is not None and sh["full_name"]
       and sh["reason"], str(lst))
    info(f"открытых записей: {len(lst)}; № 2039: {sh['full_name']}, {sh['shift']} смена, "
         f"{sh['date_from']}–{sh['date_to']}")
    info(f"хранимая причина: {sh['reason']}")
    m = re.search(r"Вне профиля допустимо (\d+)", sh["reason"])
    stored = int(m.group(1)) if m else None
    ok("K03: причина говорит, что свободная койка в П2 — в комнате ночной смены",
       sh["reason"].startswith("В П2 свободна 1 койка") and "ночная смена" in sh["reason"], sh["reason"])
    ok("Строка хранит первоначальную оценку «47 вариантов вне профиля»",
       stored == 47 and "47 вариантов" in sh["reason"], str(stored))
    opts = api.get(f"/shortages/{sh['id']}/options").json()
    oop = [o for o in opts if o["out_of_profile"]]
    info(f"GET /shortages/{sh['id']}/options: вариантов {len(opts)}, вне профиля {len(oop)}, "
         f"в профиле {len(opts) - len(oop)}; первые: {', '.join(o['bed_code'] for o in opts[:6])}")
    ok("N01: «Подобрать» возвращает 46 актуальных вариантов", len(opts) == 46, str(len(opts)))
    ok("N01: у вариантов вне профиля пометка «Вне профиля»",
       all(o["out_of_profile_label"] == "Вне профиля" for o in oop) and len(oop) == len(opts))
    ok("Причина в строке не пересчитана (хранится оценка подбора)",
       api.get("/shortages").json()[0]["reason"] == sh["reason"])
    ok("П3-115-1 среди вариантов", any(o["bed_code"] == "П3-115-1" for o in opts))
    ok("N02: все варианты — в лагере работы, не на женском этаже",
       all(o["building"].startswith("П") and not o["room_code"].startswith("П3-2") for o in opts))

    # N09: другая операция заняла выбранную койку до подтверждения
    n09_bed, n09_stay = _occupy_option(api, sh, [o["bed_code"] for o in opts if o["bed_code"] != "П3-115-1"])
    if n09_bed:
        r = api.post(f"/shortages/{sh['id']}/assign", json={"bed_code": n09_bed})
        info(f"N09: койку {n09_bed} занял перенос проживания {n09_stay}; назначение № 2039 → "
             f"HTTP {r.status_code}: {r.json().get('detail')}")
        ok("N09: сервер отклоняет назначение на занятую койку с причиной",
           r.status_code == 409 and "занята" in r.json().get("detail", ""), r.text[:200])
    else:
        ok("N09: найдена операция, занимающая вариант", False, "не нашлось проживания для переноса")

    r = api.post(f"/shortages/{sh['id']}/assign", json={"bed_code": "П3-115-1"})
    res = r.json()
    info(f"подтверждение П3-115-1: HTTP {r.status_code}, {res}")
    ok("N04: назначение П3-115-1 принято", r.status_code == 200 and res.get("bed_code") == "П3-115-1", r.text[:200])
    ok("N04: проживание на весь срок заявки", res.get("date_from") == sh["date_from"]
       and res.get("date_to") == sh["date_to"], f"{res.get('date_from')}–{res.get('date_to')}")
    with db.tx() as s:
        p = s.query(Person).filter(Person.ext_id == "2039").one()
        sts = s.query(Stay).filter(Stay.person_id == p.id, Stay.status == "active").all()
        info("активные проживания № 2039: " + "; ".join(f"{x.bed_code} {x.date_from}–{x.date_to} {x.method}"
                                                        f"{' вне профиля' if x.out_of_profile else ''}" for x in sts))
        open_2039 = s.query(Shortage).filter(Shortage.person_id == p.id, Shortage.status == "open").count()
    ok("Одно проживание на П3-115-1, «Назначена вручную», вне профиля",
       len(sts) == 1 and sts[0].bed_code == "П3-115-1" and sts[0].method == "manual" and sts[0].out_of_profile)
    lst2 = api.get("/shortages").json()
    info(f"открытый список после назначения: {len(lst2)} записей; открытых заявок № 2039 в БД: {open_2039}")
    ok("N10: № 2039 исчез из открытого списка", all(x["ext_id"] != "2039" for x in lst2) and open_2039 == 0)
    card = api.get("/people/2039").json()
    ok("K12: в карточке «Назначена вручную»", any(x["method_label"] == "Назначена вручную" and x["status"] ==
                                                  "active" for x in card["stays"]))
    rm = api.get("/rooms/П3-115", date=sh["date_from"]).json()
    occ = {b["code"]: (b["occupant"] or {}).get("ext_id") for b in rm["beds"]}
    ok("K05: № 2039 виден в комнате П3-115 на дату заезда", occ.get("П3-115-1") == "2039", str(occ))
    return sh


def _occupy_option(api: Api, sh: dict, beds: list[str]):
    """Найти проживание того же лагеря на период нехватки, которое можно перенести на одну из коек-вариантов."""
    d1, d2 = D(sh["date_from"]), D(sh["date_to"])
    with db.tx() as s:
        cands = [x.id for x in s.query(Stay).filter(Stay.status == "active", Stay.date_from <= d1,
                                                     Stay.date_to >= d2, Stay.bed_code.like("П%"))
                 .order_by(Stay.id).limit(60)]
    want = set(beds)
    for sid in cands:
        opts = api.get(f"/stays/{sid}/options").json()
        hit = next((o["bed_code"] for o in opts if o["bed_code"] in want), None) if isinstance(opts, list) else None
        if hit:
            r = api.post(f"/stays/{sid}/move", json={"bed_code": hit, "date_from": sh["date_from"]})
            if r.status_code == 200:
                return hit, sid
    return None, None


# =========================================================================== 3. ремонт занятой комнаты


def _snapshot() -> dict:
    with db.tx() as s:
        return {
            "stay": {x.id: (x.person_id, x.bed_code, x.date_from, x.date_to, x.method, x.status, x.out_of_profile,
                            x.batch_id) for x in s.query(Stay)},
            "stay_version": {x.id: x.version for x in s.query(Stay)},
            "bed_pin": sorted((x.bed_code, x.person_id) for x in s.query(BedPin)),
            "bed_pin_ids": sorted((x.id, x.bed_code, x.person_id) for x in s.query(BedPin)),
            "shortage": sorted((x.person_id, x.date_from, x.date_to, x.kind, x.status, x.reason)
                               for x in s.query(Shortage)),
            "shortage_open": sorted((x.person_id, x.date_from, x.date_to, x.kind, x.reason)
                                    for x in s.query(Shortage).filter(Shortage.status == "open")),
            "room_repair_active": sorted((x.room_code, x.date_from, x.date_to)
                                         for x in s.query(RoomRepair).filter(RoomRepair.active.is_(True))),
            "room_repair": sorted((x.id, x.room_code, x.date_from, x.date_to, x.active) for x in s.query(RoomRepair)),
        }


def c3_repair(api: Api):
    print("3. Ремонт занятой комнаты (стр. 16, M01–M09): книга 12.12, ремонт Л2-219 с 10.12.2026, применить и "
          "откатить")
    reset()
    api.load_save(book("2026-12-12"))
    snap0 = _snapshot()
    r = api.cl.post("/api/housing/repairs", json={"room_code": "Л2-219", "date_from": "2026-12-10"}, headers=api.h)
    ok("План создан (M01)", r.status_code == 200, r.text[:300])
    plan = r.json()
    pid = plan["plan"]["id"]
    ok("M01: подтверждённое состояние до применения не меняется", _snapshot() == snap0)
    for it in plan["items"]:
        info(f"строка {it['id']}: {it['kind_label']} — {it['who']}, {it['date_from']}–{it['date_to']}, "
             f"{it['old_bed']} → {it['new_bed'] or '—'} ({it['status_label']}"
             f"{', ' + it['method_label'] if it['method_label'] else ''}); {it['reason']}")
    by_people = {frozenset(p["ext_id"] for p in it["people"]): it for it in plan["items"]}
    pair = next((it for k, it in by_people.items() if {"2017", "2018"} <= k), None)
    ok("Сменщикам № 2017 и № 2018 предложена Л2-220-1 (M03)", pair is not None and pair["new_bed"] == "Л2-220-1",
       str(pair and pair["new_bed"]))
    fut = next((it for k, it in by_people.items() if "2020" in k), None)
    ok("Будущему жильцу № 2020 предложена Л2-220-2", fut is not None and fut["new_bed"] == "Л2-220-2",
       str(fut and fut["new_bed"]))
    r = api.cl.post(f"/api/housing/repairs/{pid}/apply", headers=api.h)
    ok("Применено (M06)", r.status_code == 200, r.text[:300])
    snap1 = _snapshot()
    info(f"после применения: активных ремонтов {len(snap1['room_repair_active'])}, "
         f"активных проживаний {sum(1 for v in snap1['stay'].values() if v[5] == 'active')}, "
         f"закреплений {len(snap1['bed_pin'])}, открытой нехватки {len(snap1['shortage_open'])}")
    rm = api.get("/rooms/Л2-219", date="2026-12-12").json()
    ok("Комната Л2-219 на ремонте после применения", rm["room"]["on_repair"])
    r = api.cl.post(f"/api/housing/repairs/{pid}/rollback", headers=api.h)
    ok("Откат выполнен (M09)", r.status_code == 200, r.text[:300])
    snap2 = _snapshot()
    st0, st2 = snap0["stay"], snap2["stay"]
    same_old = all(st2.get(k) == v for k, v in st0.items())
    extra = {k: v for k, v in st2.items() if k not in st0}
    info(f"stay: до {len(st0)}, после {len(st2)}; прежние записи совпадают: {same_old}; новые записи "
         f"плана: {len(extra)} со статусами {sorted({v[5] for v in extra.values()})}")
    ok("M09: прежние проживания восстановлены (койка, даты, способ, статус)", same_old,
       str([(k, v, st2.get(k)) for k, v in st0.items() if st2.get(k) != v][:3]))
    ok("M09: проживания, созданные планом, не активны", all(v[5] != "active" for v in extra.values()))
    ver = sum(1 for k in st0 if snap2["stay_version"].get(k) != snap0["stay_version"].get(k))
    info(f"у {ver} прежних проживаний изменилась служебная версия (оптимистическая блокировка)")
    ok("M09: закрепления пар восстановлены (bed_pin)", snap2["bed_pin"] == snap0["bed_pin"],
       f"{snap0['bed_pin'][:3]} vs {snap2['bed_pin'][:3]}")
    info(f"bed_pin: {len(snap0['bed_pin'])} → {len(snap2['bed_pin'])}; совпадают с id: "
         f"{snap2['bed_pin_ids'] == snap0['bed_pin_ids']}")
    ok("M09: состав открытого списка нехватки восстановлен", snap2["shortage_open"] == snap0["shortage_open"],
       f"{len(snap0['shortage_open'])} vs {len(snap2['shortage_open'])}")
    ok("M09: прежний статус комнаты (активные ремонты)", snap2["room_repair_active"] == snap0["room_repair_active"],
       str(snap2["room_repair_active"]))
    info(f"room_repair: до {snap0['room_repair']}, после {snap2['room_repair']}")
    rm = api.get("/rooms/Л2-219", date="2026-12-12").json()
    ok("Комната Л2-219 снова не на ремонте", not rm["room"]["on_repair"])


# =========================================================================== 4. A05 новая книга


def c4_new_book(api: Api):
    print("4. A05 «Новая книга» (стр. 14, 17): копия 12.12, № 2019 → № 990001 «Контрольный Сотрудник»")
    reset()
    wb = openpyxl.load_workbook(book("2026-12-12"))
    ws = wb["Заезд"]
    hdr = None
    for row_cells in ws.iter_rows():
        vals = [str(c.value).strip() if c.value is not None else "" for c in row_cells]
        if "Таб. №" in vals:
            hdr = (row_cells[0].row, vals.index("Таб. №") + 1, vals.index("ФИО") + 1)
            break
    changed = 0
    for rr in range(hdr[0] + 1, ws.max_row + 1):
        if str(ws.cell(rr, hdr[1]).value).strip() == "2019":
            ws.cell(rr, hdr[1]).value = "990001" if isinstance(ws.cell(rr, hdr[1]).value, str) else 990001
            ws.cell(rr, hdr[2]).value = "Контрольный Сотрудник"
            changed += 1
    ok("В копии заменена одна строка № 2019", changed == 1, str(changed))
    tmp = ROOT / "var" / "acceptance_new_book.xlsx"
    tmp.parent.mkdir(exist_ok=True)
    wb.save(tmp)
    info(f"временный файл: {tmp}")
    v = api.upload("Вахта_2026-12-12_новая.xlsx", tmp.read_bytes())
    r = row(v, "990001")
    ok("Строка нового сотрудника в списке «Приезжают» (X09)", r is not None and r["is_new"], str(r))
    bid = v["batch"]["id"]
    v = api.post(f"/imports/{bid}/allocate").json()
    r = row(v, "990001")
    info(f"предпросмотр: № 990001 {r['full_name']} — «{r['status_label']}» {r['bed_code'] or ''} "
         f"«{r['method_label']}» {r['reason']}")
    ok("A05: в предпросмотре строка нового сотрудника с назначением или причиной",
       r["bed_code"] or r["reason"])
    v = api.post(f"/imports/{bid}/save").json()
    r = row(v, "990001")
    a = v["audit"] or {}
    info(f"сохранено: № 990001 → {r['bed_code']}; аудит: "
         + ", ".join(f"{c['rule']}:{c['count']}" for c in a.get("checks", [])))
    ok("Назначение П2-309-1", r["bed_code"] == "П2-309-1", str(r["bed_code"]))
    ok("Аудит прошёл", a.get("ok") is True)
    tmp.unlink(missing_ok=True)


# =========================================================================== 5. F13 журнал


def c5_log(api: Api):
    print("5. F13: журнал после ручного переселения — время, автор «Комендант», сотрудник, прежняя и новая койки")
    reset()
    api.load_save(book("2026-12-12"))
    card = api.get("/people/1003").json()
    st = next(x for x in card["stays"] if x["status"] == "active" and x["date_from"] == "2026-12-12")
    opts = api.get(f"/stays/{st['id']}/options").json()
    target = next(o["bed_code"] for o in opts if not o["out_of_profile"]) if any(
        not o["out_of_profile"] for o in opts) else opts[0]["bed_code"]
    r = api.post(f"/stays/{st['id']}/move", json={"bed_code": target})
    ok("Перенос выполнен", r.status_code == 200, r.text[:200])
    lg = api.get("/log").json()
    e = lg[0]
    info(f"GET /log[0]: время {e['at']}, автор «{e['actor']}», действие «{e['action_label']}», "
         f"сотрудник {e['full_name']} ({e['ext_id']}), {e['old_bed']} → {e['new_bed']}; {e['details']}")
    ok("Есть время", bool(e["at"]))
    ok("Автор — роль «Комендант»", e["actor"] == "Комендант", e["actor"])
    ok("Сотрудник № 1003", e["ext_id"] == "1003" and bool(e["full_name"]))
    ok("Прежняя П1-201-2 и новая койка", e["old_bed"] == "П1-201-2" and e["new_bed"] == target,
       f"{e['old_bed']} → {e['new_bed']}")
    js = (ROOT / "app/static/commandant/sections/log.js").read_text(encoding="utf-8")
    ok("Экран «Журнал» выводит время, автора, сотрудника, прежнюю и новую койки",
       all(t in js for t in ("'Время'", "'Автор'", "'Сотрудник'", "'Прежняя койка'", "'Новая койка'")))


# =========================================================================== 6. «Что освободить»


def c6_advice(api: Api):
    print("6. N05–N11 «Что освободить»: тексты статуса, N07, N08, N09, пример минимума, параметры по умолчанию")
    from app.housing import insight_selfcheck as ins
    ok("По умолчанию до 3 освобождаемых коек на лагерь и 4 с", adv.MAX_K == 3 and adv.TIME_LIMIT == 4.0,
       f"{adv.MAX_K}, {adv.TIME_LIMIT}")
    # пример минимума со стр. 7
    reset()
    with db.tx() as s:
        cid = ins.camp_id(s, ins.L27)
        ins.fill_2700(s, keep_free={"Л1-222-1", "Л1-223-2", "Л2-220-1"},
                      special={"Л1-223-1": ("R001", "Ночной Жилец", "Ночная")})
        x1 = ins.add_person(s, "X001", "Ожидающий Первый", "М", cid, "Дневная")
        x2 = ins.add_person(s, "X002", "Ожидающий Второй", "М", cid, "Дневная")
        ids = [ins.add_shortage(s, x1, ins.P1, ins.P2).id, ins.add_shortage(s, x2, ins.P1, ins.P2).id]
    r = api.post("/advice", {"shortage_ids": ids}).json()
    info(f"пример стр. 7: «{r['message']}», статус «{r['minimum_label']}», max_k={r['max_k']}, "
         f"бюджет {r['time_limit']} с, {r['elapsed_ms']} мс")
    for m in r["moves"]:
        info(f"  переселить {m['full_name']}: {m['from_bed']} → {m['to_bed']}")
    for p in r["placements"]:
        info(f"  {p['full_name']} → {p['bed_code']}")
    ok("Ответ — одна освобождаемая койка", r["status"] == "ok" and r["beds_to_free"] == 1, r["message"])
    ok("N05: статус ровно «Минимум доказан»", r["minimum_label"] == "Минимум доказан", r["minimum_label"])
    ok("N05: конкретные койки и число освобождений", len(r["freed_beds"]) == 1 and len(r["placements"]) == 2)
    ok("N06: одна койка не посчитана дважды", len({p["bed_code"] for p in r["placements"]}) == 2)
    ok("Параметры по умолчанию в ответе API: 3 и 4 с", r["max_k"] == 3 and r["time_limit"] == 4.0)
    adv_min = (ids, r)

    # N08: лимит исчерпан
    reset()
    with db.tx() as s:
        cid = ins.camp_id(s, ins.L27)
        ins.fill_2700(s, keep_free={"Л1-222-1", "Л1-223-2", "Л1-224-2", "Л2-220-1", "Л2-221-1"},
                      special={"Л1-223-1": ("R001", "Ночной Первый", "Ночная"),
                               "Л1-224-1": ("R002", "Ночной Второй", "Ночная")})
        ids8 = [ins.add_shortage(s, ins.add_person(s, f"X3{i}", f"Ожидающий {i}", "М", cid, "Дневная"),
                                 ins.P1, ins.P2).id for i in range(4)]
    r = api.post("/advice", {"shortage_ids": ids8}).json()
    info(f"4 ожидающих, по умолчанию: «{r['message']}», «{r['minimum_label']}»")
    ok("При пределе 3 найден план с 2 койками, «Минимум доказан»", r["beds_to_free"] == 2
       and r["minimum_label"] == "Минимум доказан")
    r = api.post("/advice", {"shortage_ids": ids8, "max_k": 1}).json()
    info(f"тот же список, max_k=1: «{r['message']}», «{r['minimum_label']}»")
    ok("N08: «в пределах перебора план не найден»", r["status"] == "not_found"
       and "в пределах перебора план не найден" in r["message"].lower(), r["message"])
    ok("N08: «Минимум не доказан»", r["minimum_label"] == "Минимум не доказан", r["minimum_label"])

    # N07
    reset()
    with db.tx() as s:
        cid = ins.camp_id(s, ins.L27)
        ins.fill_2700(s, keep_free={"Л1-222-1"})
        ids7 = [ins.add_shortage(s, ins.add_person(s, f"X10{i}", f"Без места {i}", "М", cid, "Дневная"),
                                 ins.P1, ins.P2).id for i in range(3)]
    r = api.post("/advice", {"shortage_ids": ids7}).json()
    info(f"N07: «{r['message']}», «{r['minimum_label']}»; дефицит: " + "; ".join(d["text"] for d in r["deficit"]))
    d = r["deficit"][0] if r["deficit"] else {}
    ok("N07: дефицит с лагерем, группой и периодом", r["status"] == "infeasible" and d.get("camp") == "Лагерь 2700"
       and d.get("group") == "дневная смена" and d.get("date_from") == "2027-03-01" and d.get("date_to") == "2027-03-16",
       str(d))

    # N09 на примере стр. 7: чужая операция заняла койку из подсказки
    reset()
    with db.tx() as s:
        cid = ins.camp_id(s, ins.L27)
        ins.fill_2700(s, keep_free={"Л1-222-1", "Л1-223-2", "Л2-220-1"},
                      special={"Л1-223-1": ("R001", "Ночной Жилец", "Ночная")})
        x1 = ins.add_person(s, "X001", "Ожидающий Первый", "М", cid, "Дневная")
        x2 = ins.add_person(s, "X002", "Ожидающий Второй", "М", cid, "Дневная")
        ids = [ins.add_shortage(s, x1, ins.P1, ins.P2).id, ins.add_shortage(s, x2, ins.P1, ins.P2).id]
    r = api.post("/advice", {"shortage_ids": ids}).json()
    p_last = next(p for p in r["placements"] if not p["freed_bed"])   # свободная койка, не освобождаемая
    _foreign_stay(p_last["bed_code"], ins.P1, ins.P2, cid)
    rr = api.post(f"/shortages/{p_last['shortage_id']}/assign", json={"bed_code": p_last["bed_code"]})
    info(f"N09: {p_last['bed_code']} занята другой операцией → HTTP {rr.status_code}: {rr.json().get('detail')}")
    ok("N09: отказ с причиной", rr.status_code == 409 and "занята" in rr.json().get("detail", ""))
    return adv_min


def _foreign_stay(bed: str, d1: date, d2: date, camp_id: int, ext: str = "Z900"):
    """«Другая операция»: на койку заселён посторонний человек той же смены."""
    with db.tx() as s:
        p = s.query(Person).filter(Person.ext_id == ext).first()
        if p is None:
            p = Person(kind="employee", ext_id=ext, full_name="Другая Операция", gender="М", department="Рудник",
                       position="Горнорабочий", camp_id=camp_id, shift="Дневная", source="excel")
            s.add(p)
            s.flush()
        s.add(Stay(person_id=p.id, bed_code=bed, date_from=d1, date_to=d2, method="manual", status="active"))


# =========================================================================== 6б, 7. интерфейс в браузере


def _port_free(port: int) -> bool:
    with socket.socket() as so:
        return so.connect_ex(("127.0.0.1", port)) != 0


def c7_browser():
    print("6б/7. Интерфейс в headless-браузере: P01 (вход «Комендант» → «Загрузка Excel»), N11 (остановка "
          "пошагового применения), N05 (текст статуса)")
    idx = (ROOT / "app/static/commandant/sections/index.js").read_text(encoding="utf-8")
    login = (ROOT / "app/static/js/login.js").read_text(encoding="utf-8")
    ok("P01 (код): DEFAULT_SECTION = 'import', раздел «Загрузка Excel»",
       "DEFAULT_SECTION = 'import'" in idx and "{ id: 'import', title: 'Загрузка Excel'" in idx)
    ok("P01 (код): после входа комендант уходит на /commandant/", "commandant: '/commandant/'" in login)
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:  # noqa: BLE001
        print(f"      Playwright недоступен ({e}) — браузерная часть пропущена")
        return
    if not _port_free(PORT):
        ok(f"Порт {PORT} свободен", False, "занят")
        return
    # сценарий N11: пример стр. 7, затем «другая операция» займёт койку последнего шага
    from app.housing import insight_selfcheck as ins
    reset()
    with db.tx() as s:
        cid = ins.camp_id(s, ins.L27)
        ins.fill_2700(s, keep_free={"Л1-222-1", "Л1-223-2", "Л2-220-1"},
                      special={"Л1-223-1": ("R001", "Ночной Жилец", "Ночная")})
        x1 = ins.add_person(s, "X001", "Ожидающий Первый", "М", cid, "Дневная")
        x2 = ins.add_person(s, "X002", "Ожидающий Второй", "М", cid, "Дневная")
        ids = [ins.add_shortage(s, x1, ins.P1, ins.P2).id, ins.add_shortage(s, x2, ins.P1, ins.P2).id]
        plan = adv.advise(s, ids)
    steps = len(plan["moves"]) + len(plan["placements"])
    block_bed = next(p for p in plan["placements"] if not p["freed_bed"])["bed_code"]
    info(f"N11: шаги — " + "; ".join([f"переселить {m['full_name']} {m['from_bed']}→{m['to_bed']}" for m in plan["moves"]]
                                     + [f"назначить {p['full_name']} {p['bed_code']}" for p in plan["placements"]])
         + f"; другая операция займёт {block_bed}")
    env = dict(os.environ)
    log = open(ROOT / "var" / "acceptance_uvicorn.log", "w", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port",
                             str(PORT)], cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        for _ in range(100):
            if not _port_free(PORT):
                break
            time.sleep(0.1)
        base = f"http://127.0.0.1:{PORT}"
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            page = br.new_page()
            page.goto(base + "/")
            page.click("[data-role=commandant]")
            page.click("#login-submit")
            page.wait_for_url("**/commandant/**")
            page.wait_for_selector("h1.page-title")
            title = page.inner_text("h1.page-title")
            hsh = page.evaluate("location.hash")
            info(f"P01: после входа — {page.url}, заголовок «{title}»")
            ok("P01: после входа под ролью «Комендант» открыт экран «Загрузка Excel»",
               hsh == "#/import" and "Загрузка Excel" in page.title())

            page.goto(base + "/commandant/#/shortages")
            page.wait_for_selector("text=Что освободить")
            page.click("button:has-text('Что освободить')")
            page.wait_for_selector(".adv-answer")
            ans = page.inner_text(".adv-answer")
            badge = page.inner_text("[data-minimum]")
            info(f"N05 в интерфейсе: «{ans.splitlines()[1] if len(ans.splitlines()) > 1 else ans}», "
                 f"бейдж «{badge}»")
            ok("N05: интерфейс показывает «Минимум доказан»", badge == "Минимум доказан", badge)
            page.click("button:has-text('Применить вариант')")
            # пока комендант читает предупреждение, другая операция занимает койку последнего шага
            _foreign_stay(block_bed, ins.P1, ins.P2, cid)
            page.click("button:has-text('Подтвердить и применить')")
            page.wait_for_selector("text=Применение остановлено")
            n_ok = page.locator(".adv-steps li.is-ok").count()
            n_bad = page.locator(".adv-steps li.is-bad").count()
            n_skip = page.locator(".adv-steps li.is-skip").count()
            alert = page.inner_text(".adv-steps + div")
            info(f"N11: шагов {steps}; выполнено {n_ok}, отказ {n_bad}, пропущено {n_skip}")
            info("N11: " + " | ".join(x for x in alert.splitlines() if x.strip()))
            ok("N11: выполнение остановлено на отказе, видны сохранённые шаги и причина",
               n_bad == 1 and n_ok >= 1 and n_ok + n_bad + n_skip == steps and "Причина:" in alert and "занята" in alert
               and f"Уже применено: {n_ok}" in alert, alert)
            br.close()
        with db.tx() as s:
            left = sorted(x.person.ext_id for x in s.query(Shortage).filter(Shortage.status == "open"))
            r001 = s.query(Person).filter(Person.ext_id == "R001").one()
            beds = [(x.bed_code, x.date_from, x.date_to) for x in
                    s.query(Stay).filter(Stay.person_id == r001.id, Stay.status == "active")]
        info(f"N11: после остановки — проживания R001: {beds}; открытая нехватка: {left}")
        mv = plan["moves"][0]
        ok("N11: выполненный шаг (переселение) сохранён, заявки неприменённых шагов открыты",
           any(b == mv["to_bed"] for b, _, _ in beds) and left == ["X001", "X002"], f"{beds} {left}")
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


def main():
    print(f"База: {db.engine.url}; сегодня: {config.today()}")
    with TestClient(app) as cl:
        api = Api(cl)
        c1_control_arrival(api)
        c2_manual_shortage(api)
        c3_repair(api)
        c4_new_book(api)
        c5_log(api)
        c6_advice(api)
    if "--no-browser" not in sys.argv:
        c7_browser()
    print()
    if FAILS:
        print(f"НЕ ПРОЙДЕНО: {len(FAILS)}")
        for f in FAILS:
            print("  - " + f)
        sys.exit(1)
    print("Все проверки пройдены")


if __name__ == "__main__":
    main()
