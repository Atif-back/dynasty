"""Гонка за последнее место (S08, A04, J04) через настоящий HTTP-сервер.

Использование (в т. ч. из общего tests.py):
    from app.sport.race import run_race
    r = run_race()            # поднимет uvicorn на :8102 с отдельной базой var/sport_race.db
    assert r["ok"], r

Сценарий: база сбрасывается к исходному состоянию, на занятие «Волейбол» (Пионерский, лимит 14)
13 допущенных сотрудников записываются заранее, затем 50 других допущенных сотрудников (на вахте,
вне рабочих часов) одновременно отправляют POST /api/sport/bookings. Ожидание: ровно 1 успех (201),
49 ответов 409 «Мест нет», в базе 14 уникальных записей и счётчик 14.
"""
from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import threading
import time
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _wait_up(host: str, port: int, timeout: float = 40.0) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            c = http.client.HTTPConnection(host, port, timeout=2)
            c.request("GET", "/api/health")
            if c.getresponse().status == 200:
                return True
        except OSError:
            pass
        time.sleep(0.3)
    return False


def eligible_people(db, slot, day: date, now: datetime, limit: int) -> list:
    """Сотрудники лагеря занятия, которым запись на него разрешена правилами (места не учитываются)."""
    from sqlalchemy import select
    from ..models import Person, SportFacility
    from .service import PersonCtx
    fac = db.get(SportFacility, slot.facility_id)
    out = []
    for pid in db.scalars(select(Person.id).where(Person.kind == "employee", Person.camp_id == fac.camp_id)
                          .order_by(Person.ext_id)):
        pc = PersonCtx(db, pid)
        if pc.decide(slot, fac, day, [], None, now).ok:
            out.append(pc.person)
            if len(out) >= limit:
                break
    return out


def fire(host: str, port: int, payloads: list[tuple[str, dict]]) -> list[tuple[int, str]]:
    """Отправить POST /api/sport/bookings одновременно от каждого (token, body). Возвращает [(status, detail)]."""
    n = len(payloads)
    barrier = threading.Barrier(n)
    results: list = [None] * n

    def worker(i: int, token: str, body: dict):
        try:
            c = http.client.HTTPConnection(host, port, timeout=120)
            c.connect()
            data = json.dumps(body).encode()
            barrier.wait()
            c.request("POST", "/api/sport/bookings", body=data,
                      headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
            r = c.getresponse()
            raw = r.read().decode("utf-8", "replace")
            try:
                detail = json.loads(raw).get("detail", "")
            except Exception:
                detail = raw
            results[i] = (r.status, detail)
        except Exception as e:  # noqa: BLE001
            results[i] = (0, repr(e))

    threads = [threading.Thread(target=worker, args=(i, t, b)) for i, (t, b) in enumerate(payloads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def run_race(port: int = 8102, db_url: str | None = None, n: int = 50, prefilled: int = 13,
             facility: str = "Волейбол", camp: str = "Пионерский лагерь", day: str = "2026-12-11",
             today: str = "2026-12-10", now: str = "2026-12-10T09:00", host: str = "127.0.0.1",
             verbose: bool = True) -> dict:
    """Провести гонку и вернуть итог {ok, success, full, other, rows, unique, counter, capacity, ...}."""
    from sqlalchemy import func, select
    from sqlalchemy.orm import Session

    from .. import auth, seed
    from .. import models  # noqa: F401
    from ..db import make_engine
    from ..models import Camp, SportBooking, SportFacility, SportSession, SportSlot
    from . import service

    db_url = db_url or f"sqlite:///{(ROOT / 'var' / 'sport_race.db').as_posix()}"
    d = date.fromisoformat(day)
    now_dt = datetime.fromisoformat(now)
    log = print if verbose else (lambda *a, **k: None)

    engine = make_engine(db_url)
    seed.reset(engine)
    with Session(engine) as db:
        slot = db.execute(select(SportSlot).join(SportFacility, SportFacility.id == SportSlot.facility_id)
                          .join(Camp, Camp.id == SportFacility.camp_id)
                          .where(SportFacility.name == facility, Camp.name == camp,
                                 SportSlot.weekday == d.weekday())).scalars().first()
        if slot is None:
            raise RuntimeError(f"Нет занятия «{facility}» в {camp} на {day}")
        fac = db.get(SportFacility, slot.facility_id)
        capacity = fac.capacity
        if prefilled != capacity - 1:
            log(f"  предупреждение: prefilled={prefilled}, лимит {capacity}")
        people = eligible_people(db, slot, d, now_dt, prefilled + n)
        if len(people) < prefilled + n:
            raise RuntimeError(f"Допущенных сотрудников {len(people)}, нужно {prefilled + n}")
        users = [{"role": "worker", "name": p.full_name, "person_id": p.id, "ext_id": p.ext_id,
                  "camp_id": p.camp_id} for p in people]
        for p in people[:prefilled]:
            service.book(db, p.id, slot.id, d, now=now_dt)
        slot_id = slot.id
        before = db.scalar(select(func.count(SportBooking.id)).where(SportBooking.slot_id == slot_id,
                                                                    SportBooking.day == d))
    engine.dispose()
    log(f"  занятие: {facility}, {camp}, {d.strftime('%d.%m.%Y')} {slot.start}–{slot.end}, лимит {capacity}, "
        f"записано заранее {before}")

    env = dict(os.environ, DATABASE_URL=db_url, JERUY_TODAY=today, JERUY_NOW=now)
    logf = open(ROOT / "var" / "sport_race_server.log", "w", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", host, "--port", str(port),
                             "--log-level", "warning"], cwd=str(ROOT), env=env, stdout=logf, stderr=subprocess.STDOUT)
    try:
        if not _wait_up(host, port):
            raise RuntimeError(f"Сервер не поднялся на {host}:{port} (см. var/sport_race_server.log)")
        payloads = [(auth.make_token(u), {"slot_id": slot_id, "date": day}) for u in users[prefilled:prefilled + n]]
        t0 = time.time()
        results = fire(host, port, payloads)
        elapsed = time.time() - t0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        logf.close()

    success = sum(1 for s, _ in results if s == 201)
    full = sum(1 for s, dt in results if s == 409 and dt == "Мест нет")
    other = [r for r in results if not (r[0] == 201 or (r[0] == 409 and r[1] == "Мест нет"))]

    # После остановки сервера Windows может ещё несколько мгновений держать файлы SQLite — повторяем чтение.
    last_err = None
    for _ in range(40):
        engine = make_engine(db_url)
        try:
            with Session(engine) as db:
                rows = db.scalar(select(func.count(SportBooking.id)).where(SportBooking.slot_id == slot_id,
                                                                          SportBooking.day == d))
                unique = db.scalar(select(func.count(func.distinct(SportBooking.person_id)))
                                   .where(SportBooking.slot_id == slot_id, SportBooking.day == d))
                sess = db.get(SportSession, (slot_id, d))
                counter = sess.booked if sess else None
            break
        except Exception as e:  # noqa: BLE001
            last_err = e
            time.sleep(0.5)
        finally:
            engine.dispose()
    else:
        raise RuntimeError(f"Не удалось прочитать базу после гонки: {last_err}")

    ok = (success == 1 and full == n - 1 and not other and rows == capacity and unique == capacity
          and counter == capacity)
    res = {"ok": ok, "requests": n, "success": success, "full": full, "other": other[:5], "rows": rows,
           "unique": unique, "counter": counter, "capacity": capacity, "remaining": capacity - rows,
           "seconds": round(elapsed, 2)}
    log(f"  {n} одновременных запросов за {res['seconds']} с: успех {success}, «Мест нет» {full}, "
        f"прочее {len(other)}; в базе записей {rows} (уникальных {unique}), счётчик {counter}, "
        f"свободно {capacity - rows}")
    return res


if __name__ == "__main__":
    r = run_race()
    print("ГОНКА:", "OK" if r["ok"] else "ОШИБКА", r)
    sys.exit(0 if r["ok"] else 1)
