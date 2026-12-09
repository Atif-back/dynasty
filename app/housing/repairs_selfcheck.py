"""Самопроверка ремонта комнаты и переселения (M01–M10, J02) на своей базе.

Запуск из каталога проекта (PowerShell):
    $env:DATABASE_URL='sqlite:///var/repairs.db'; $env:JERUY_TODAY='2026-12-10'; python -m app.housing.repairs_selfcheck
База пересоздаётся (app.seed.reset). При любом нарушении — код возврата 1.

Переиспользуемый сценарий J02 для общего tests.py:
    from app.housing.repairs_selfcheck import run_j02
    passed = run_j02(check)      # check(name, cond, detail="") — необязательный; по умолчанию печать
"""
import os
import sys

os.environ.setdefault("DATABASE_URL", "sqlite:///var/repairs.db")
os.environ.setdefault("JERUY_TODAY", "2026-12-10")

from datetime import date  # noqa: E402

from app import config, db, seed  # noqa: E402
from app.housing import repairs as rp  # noqa: E402
from app.housing import service as svc  # noqa: E402
from app.housing.audit import run_audit  # noqa: E402
from app.housing.engine import Planner  # noqa: E402
from app.models import (AuditLog, Bed, BedPin, GuestBooking, Person, RepairPlan, RoomRepair, Shortage,  # noqa: E402
                        Stay)

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

D = date.fromisoformat
FAILS: list[str] = []
J02_ROOM = "Л2-219"      # жилец 2018 (сейчас), пара 2017/2018 (2017 дома, заезд 12.12), новичок 2020 (заезд 12.12)
SNAP_MODELS = (Stay, BedPin, Shortage, RoomRepair, GuestBooking)


def ok(name: str, cond: bool, detail: str = ""):
    print(f"  [{'OK ' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILS.append(f"{name}: {detail}")
    return cond


# =========================================================================== помощники


def snapshot_tables() -> dict:
    """Полный слепок таблиц stay, bed_pin, shortage, room_repair, guest_booking (все столбцы, по id)."""
    out = {}
    with db.tx() as s:
        for m in SNAP_MODELS:
            cols = [c.name for c in m.__table__.columns]
            out[m.__tablename__] = sorted(tuple(getattr(r, c) for c in cols) for r in s.query(m))
    return out


def snap_diff(a: dict, b: dict) -> str:
    parts = []
    for t in a:
        sa, sb = set(a[t]), set(b[t])
        if sa != sb:
            parts.append(f"{t}: -{len(sa - sb)} +{len(sb - sa)} {sorted(sb - sa, key=str)[:2]}")
    return "; ".join(parts)


def prepare():
    """Исходная база + сохранённая книга 12.12 (будущие заезды)."""
    seed.reset(db.engine)
    p = next(x for x in sorted(config.EXCEL_DIR.glob("*.xlsx")) if "2026-12-12" in x.name)
    v = svc.create_import(p.read_bytes(), p.name)
    svc.save_batch(v["batch"]["id"])


def expect_error(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except svc.ApiError as e:
        return e
    return None


def person_id(s, ext_id: str) -> int:
    return s.query(Person).filter(Person.ext_id == ext_id).one().id


def active(s, ext_id: str) -> list[Stay]:
    return (s.query(Stay).filter(Stay.person_id == person_id(s, ext_id), Stay.status == "active")
            .order_by(Stay.date_from).all())


def room_beds(s, room: str) -> list[str]:
    return [b.code for b in s.query(Bed).filter(Bed.room_code == room)]


def whole_audit(since=None) -> dict:
    with db.tx() as s:
        return run_audit(Planner.load(s), since=since)


def audit_brief(a: dict) -> str:
    return str([(c["rule"], c["count"]) for c in a["checks"] if c["count"]])


# =========================================================================== J02 (переиспользуемый)


def run_j02(check=None) -> bool:
    """J02: на ремонт закрывается комната с жильцом, будущим заездом и закреплённой парой; для пары есть замена.
    План охватывает все пересечения, пара остаётся на одной койке, откат возвращает исходное состояние;
    искусственный сбой в середине применения оставляет состояние исходным. -> True, если всё прошло."""
    fails = []

    def chk(name, cond, detail=""):
        if check is not None:
            check(name, cond, detail)
        else:
            print(f"  [{'OK ' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))
        if not cond:
            fails.append(name)
        return cond

    prepare()
    today = config.today()
    room = J02_ROOM
    # завершённое до начала ремонта проживание в комнате — должно быть исключено из плана (M02)
    with db.tx() as s:
        hist = Stay(person_id=person_id(s, "2018"), bed_code=f"{room}-2", date_from=D("2026-11-01"),
                    date_to=D("2026-11-15"), method="free", status="active")
        s.add(hist)
        s.flush()
        hist_id = hist.id
        beds = room_beds(s, room)
        expected = {st.id for st in s.query(Stay).filter(Stay.bed_code.in_(beds), Stay.status == "active",
                                                         Stay.date_to > today)}
        pins_before = {person_id(s, e): s.query(BedPin).filter(BedPin.person_id == person_id(s, e)).one().bed_code
                       for e in ("2017", "2018")}
    base = snapshot_tables()

    # M01
    v = rp.create_plan(room, today, None)
    pid = v["plan"]["id"]
    chk("M01: план создан черновиком с открытым окончанием", v["plan"]["status"] == "draft"
        and v["plan"]["date_to"] is None and v["plan"]["open_ended"])
    chk("M01: подтверждённое состояние не изменилось", snapshot_tables() == base, snap_diff(base, snapshot_tables()))
    # M02
    got = {sg["stay_id"] for it in v["items"] for sg in it["segments"]}
    chk("M02: план охватывает все проживания, пересекающие ремонт", got == expected, f"{got} != {expected}")
    chk("M02: завершённое до начала ремонта проживание исключено", hist_id not in got)
    exts = {sg["ext_id"] for it in v["items"] for sg in it["segments"]}
    chk("M02: текущий жилец (2018) и будущие заезды (2017, 2020) в плане", {"2017", "2018", "2020"} <= exts,
        str(exts))
    # M03
    pair = next((it for it in v["items"] if it["kind"] == "pair"), None)
    chk("M03: пара 2017/2018 — одна строка", pair is not None and set(pair["people_ext"] if "people_ext" in pair
                                                                       else [p["ext_id"] for p in pair["people"]])
        == {"2017", "2018"})
    if pair is None:
        return False
    home = {p["ext_id"]: p["at_home"] for p in pair["people"]}
    chk("M03: сменщик 2017 сейчас дома и тоже в строке пары", home.get("2017") is True and home.get("2018") is False,
        str(home))
    chk("M03: пара переносится на одну новую койку, закрепление обоих", pair["status"] == "move"
        and pair["pins_move"] and sorted(pair["pins"]) == ["2017", "2018"] and pair["new_bed"]
        and not pair["new_bed"].startswith(room))
    segs = sorted(pair["segments"], key=lambda x: x["start"])
    chk("M03: периоды сменщиков на новой койке не пересекаются",
        all(a["date_to"] <= b["start"] for a, b in zip(segs, segs[1:])), str(segs))
    # M04, M05
    chk("M04: замены в профильном корпусе (Л2), не вне профиля",
        all(it["status"] == "move" and it["new_building"] == "Л2" and not it["out_of_profile"] for it in v["items"]),
        str([(it["new_bed"], it["out_of_profile"]) for it in v["items"]]))
    chk("M05: в каждой строке человек/пара, даты, прежняя и новая койка, причина",
        all(it["who"] and it["date_from"] and it["old_bed"] and (it["new_bed"] or it["status_label"] ==
                                                                 "Не хватило мест") and it["reason"]
            for it in v["items"]))
    for it in v["items"]:
        print(f"      строка {it['id']}: {it['who']}; {it['date_from']}–{it['date_to'] or '…'}; "
              f"{it['old_bed']} → {it['new_bed'] or '—'}; {it['status_label']}; {it['reason']}")

    # J02: искусственный сбой в середине применения
    total = 1 + sum(len(it["pins"]) + len(it["relabel"]) + 2 * len(it["segments"]) for it in v["items"])
    for n in sorted({1, total // 2, total - 1}):
        e = expect_error(rp.apply_plan, pid, fail_after=n)
        chk(f"J02: сбой после {n} из {total} изменений — 409 «Сохранение прервалось»", e is not None
            and e.status == 409 and "Сохранение прервалось" in e.detail, e and e.detail)
        chk(f"J02: после сбоя ({n}) состояние совпадает с исходным", snapshot_tables() == base,
            snap_diff(base, snapshot_tables()))
    with db.tx() as s:
        chk("J02: план после сбоя остаётся черновиком", s.get(RepairPlan, pid).status == "draft")

    # M06
    v = rp.apply_plan(pid, "Комендант Тест")
    chk("M06: план применён", v["plan"]["status"] == "applied")
    new_bed = pair["new_bed"]
    with db.tx() as s:
        rr = s.query(RoomRepair).filter(RoomRepair.plan_id == pid).all()
        chk("M06: период ремонта комнаты (RoomRepair) с открытым концом", len(rr) == 1 and rr[0].active
            and rr[0].date_from == today and rr[0].date_to is None)
        pins = {pid_: s.query(BedPin).filter(BedPin.person_id == pid_).one().bed_code for pid_ in pins_before}
        chk("M06/M03: оба закрепления пары на одной новой койке", set(pins.values()) == {new_bed}, str(pins))
        st18 = active(s, "2018")
        chk("M06: история 2018 до начала ремонта сохранена, с начала ремонта — новая койка",
            any(x.bed_code == f"{room}-1" and x.date_to == today and x.date_from == D("2026-11-27") for x in st18)
            and any(x.bed_code == new_bed and x.date_from == today and x.method == "pinned" for x in st18),
            str([(x.bed_code, x.date_from, x.date_to) for x in st18]))
        st17 = active(s, "2017")
        chk("M06: будущий заезд 2017 — на новой закреплённой койке", len(st17) == 1 and st17[0].bed_code == new_bed
            and st17[0].date_from == D("2026-12-12"), str([(x.bed_code, x.date_from) for x in st17]))
        st20 = active(s, "2020")
        chk("M06: будущий заезд 2020 перенесён из комнаты", len(st20) == 1 and not st20[0].bed_code.startswith(room)
            and st20[0].date_from == D("2026-12-12"))
        n_room = s.query(Stay).filter(Stay.bed_code.in_(room_beds(s, room)), Stay.status == "active",
                                      Stay.date_to > today).count()
        chk("M06: в комнате нет действующих проживаний с начала ремонта", n_room == 0, str(n_room))
        chk("Журнал: применение записано", s.query(AuditLog).filter(AuditLog.action == "repair_apply").count() == 1)
    a = whole_audit(since=today)
    chk("Аудит всей базы (с сегодняшней даты) после применения — без нарушений", a["ok"], audit_brief(a))
    a = whole_audit(since=None)
    chk("Аудит всей базы (без ограничения по датам) после применения — без нарушений", a["ok"], audit_brief(a))

    # M08
    with db.tx() as s:
        pl = Planner.load(s)
    why = pl.check(pl.req_for("2020", D("2026-12-20"), D("2027-01-04")), f"{room}-2")
    chk("M08: Planner не даёт койку в комнате на ремонте", why is not None and "на ремонте" in why, str(why))
    p16 = next(x for x in sorted(config.EXCEL_DIR.glob("*.xlsx")) if "2026-12-16" in x.name)
    bv = svc.allocate_batch(svc.create_import(p16.read_bytes(), p16.name)["batch"]["id"])
    in_room = [r["ext_id"] for r in bv["arrivals"] + bv["guests"] if (r["bed_code"] or "").startswith(room + "-")]
    chk("M08: новые заезды книги 16.12 не получают койку в комнате на ремонте", not in_room, str(in_room))

    # M09
    v = rp.rollback_plan(pid, "Комендант Тест")
    chk("M09: откат выполнен", v["plan"]["status"] == "rolled_back")
    after = snapshot_tables()
    chk("M09/J02: после отката stay, bed_pin, shortage, room_repair, guest_booking совпадают с исходными",
        after == base, snap_diff(base, after))
    with db.tx() as s:
        chk("Журнал: откат записан", s.query(AuditLog).filter(AuditLog.action == "repair_rollback").count() == 1)
    e = expect_error(rp.rollback_plan, pid)
    chk("Повторный откат отклонён", e is not None and e.status == 409, e and e.detail)
    return not fails


# =========================================================================== M01 проверки ввода


def t_m01_validation():
    print("M01: проверки ввода")
    prepare()
    today = config.today()
    e = expect_error(rp.create_plan, "Нет-такой", today)
    ok("Неизвестная комната — 404", e is not None and e.status == 404, e and e.detail)
    e = expect_error(rp.create_plan, J02_ROOM, today, today)
    ok("Окончание не позже начала — 400", e is not None and e.status == 400, e and e.detail)
    e = expect_error(rp.create_plan, J02_ROOM, D("2026-12-01"))
    ok("Начало в прошлом — 400", e is not None and e.status == 400, e and e.detail)
    with db.tx() as s:
        rep_room = s.query(RoomRepair).filter(RoomRepair.active.is_(True)).first().room_code
    e = expect_error(rp.create_plan, rep_room, today)
    ok(f"Комната уже на ремонте ({rep_room}) — 409", e is not None and e.status == 409, e and e.detail)
    # закрытый период ремонта: пара переносится целиком, включая заезды после окончания ремонта
    v = rp.create_plan(J02_ROOM, D("2026-12-11"), D("2026-12-14"))
    pair = next(it for it in v["items"] if it["kind"] == "pair")
    st = {sg["ext_id"]: (sg["start"], sg["date_to"]) for sg in pair["segments"]}
    ok("Ремонт 11.12–14.12: у жильца 2018 история до 11.12 сохраняется, перенос с 11.12",
       st.get("2018") == ("2026-12-11", "2026-12-12"), str(st))
    ok("Ремонт 11.12–14.12: пересекающийся заезд 2020 (12.12) в плане",
       any(sg["ext_id"] == "2020" for it in v["items"] for sg in it["segments"]))


def t_future_start():
    print("Ремонт с будущей даты (15.12): аудит и сохранение следующей книги не блокируются")
    prepare()
    v = rp.create_plan(J02_ROOM, D("2026-12-15"))
    pid = v["plan"]["id"]
    pair = next(it for it in v["items"] if it["kind"] == "pair")
    ok("Жилец 2018 (выезд 12.12) не переносится: его проживание целиком до ремонта",
       all(sg["ext_id"] != "2018" for sg in pair["segments"]) and any(r["ext_id"] == "2018" for r in pair["relabel"]))
    rp.apply_plan(pid)
    with db.tx() as s:
        st18 = active(s, "2018")
        st17 = active(s, "2017")
    ok("2018 живёт на прежней койке до 12.12, способ «Свободная» (закрепление перенесено)",
       len(st18) == 1 and st18[0].bed_code == f"{J02_ROOM}-1" and st18[0].method == "free")
    ok("2017: 12.12–15.12 на прежней койке, с 15.12 — на новой закреплённой",
       sorted((x.bed_code, x.date_from.isoformat(), x.date_to.isoformat(), x.method) for x in st17) ==
       sorted([(f"{J02_ROOM}-1", "2026-12-12", "2026-12-15", "free"),
               (pair["new_bed"], "2026-12-15", "2026-12-27", "pinned")]), str([(x.bed_code, x.date_from, x.date_to)
                                                                              for x in st17]))
    for since in (config.today(), None):
        a = whole_audit(since=since)
        ok(f"Аудит всей базы (since={since}) — без нарушений", a["ok"], audit_brief(a))
    p16 = next(x for x in sorted(config.EXCEL_DIR.glob("*.xlsx")) if "2026-12-16" in x.name)
    e = expect_error(svc.save_batch, svc.create_import(p16.read_bytes(), p16.name)["batch"]["id"])
    ok("Книга 16.12 сохраняется после применения плана", e is None, e and e.detail)
    e = expect_error(rp.rollback_plan, pid)
    if e is None:
        a = whole_audit(since=config.today())
        print("      Откат после книги 16.12 выполнен: затронутые планом записи книгой не менялись")
        ok("Откат после книги 16.12 — аудит без нарушений", a["ok"], audit_brief(a))
    else:
        ok("Откат после книги 16.12 отклонён только с указанием конфликта", e.status == 409
           and bool(e.extra.get("conflicts")), e.detail)
        print(f"      {e.detail}")


# =========================================================================== M04, M05: вне профиля, нехватка


def _block_unpinned(building: str, d_from: date, d_to: date) -> list[str]:
    """Занять все незакреплённые свободные койки корпуса тестовыми гостями (вручную, вне профиля)."""
    with db.tx() as s:
        pl = Planner.load(s)
        codes = [b.code for b in pl.beds.values() if b.building == building and not pl.pins_by_bed.get(b.code)
                 and not pl.on_repair(b.room, d_from, d_to) and not pl.bed_occupants(b.code, d_from, d_to)]
        camp = pl.buildings[building]["camp_id"]
        for i, code in enumerate(codes):
            p = Person(kind="guest", ext_id=f"Г-Т{i:02d}", full_name=f"Тестовый гость {i}", gender="М", camp_id=camp,
                       source="booking")
            s.add(p)
            s.flush()
            s.add(Stay(person_id=p.id, bed_code=code, date_from=d_from, date_to=d_to, method="manual",
                       status="active", out_of_profile=True))
    return codes


def t_m04_m05_shortage():
    print("M04, M05: нет замены в профиле — «Не хватило мест», вариант иного профиля только по выбору коменданта")
    prepare()
    today = config.today()
    blocked = _block_unpinned("П1", today, D("2027-06-01"))
    ok("Незакреплённые койки П1 заняты (тестовая подготовка)", len(blocked) >= 1, str(blocked))
    base = snapshot_tables()
    v = rp.create_plan("П1-201", today)
    pid = v["plan"]["id"]
    rows = v["items"]
    ok("Обе пары П1-201 — «Не хватило мест», койка не назначена",
       len(rows) == 2 and all(it["status"] == "shortage" and it["status_label"] == "Не хватило мест"
                              and not it["new_bed"] for it in rows), str([(it["status"], it["new_bed"]) for it in rows]))
    ok("M04: автоматически вне профиля никто не переселён", all(not it["out_of_profile"] for it in rows))
    ok("M05: причина нехватки указана, варианты вне профиля посчитаны",
       all(it["reason"].startswith("Не хватило мест") and it["options_out_of_profile"] > 0 for it in rows),
       rows[0]["reason"])
    print(f"      Причина: {rows[0]['reason']}")
    opts = rp.item_options(pid, rows[0]["id"])
    oop = [o for o in opts if o["out_of_profile"]]
    ok("M04: варианты иного профиля с пометкой «Вне профиля»", bool(oop) and len(oop) == len(opts)
       and oop[0]["out_of_profile_label"] == "Вне профиля", str(opts[:2]))
    e = expect_error(rp.choose_bed, pid, rows[0]["id"], "П1-202-1")
    ok("Выбор чужой закреплённой койки отклонён с причиной", e is not None and e.status == 409, e and e.detail)
    v = rp.choose_bed(pid, rows[0]["id"], oop[0]["bed_code"])
    r1 = next(it for it in v["items"] if it["id"] == rows[0]["id"])
    ok("M04: после явного выбора — перенос вне профиля, способ «Назначена вручную»",
       r1["status"] == "move" and r1["out_of_profile"] and r1["choice"] == "manual" and r1["method"] == "manual",
       str(r1))
    ok("Черновик с выбором не меняет подтверждённое состояние", snapshot_tables() == base)
    v = rp.recalc_plan(pid)
    r1 = next(it for it in v["items"] if it["id"] == 1)
    ok("Пересчёт сохраняет допустимый ручной выбор", r1["new_bed"] == oop[0]["bed_code"] and r1["choice"] == "manual")
    rp.apply_plan(pid)
    with db.tx() as s:
        shs = s.query(Shortage).filter(Shortage.plan_id == pid).all()
        sts = active(s, "1001") + active(s, "1002")
        moved = [x for x in sts if x.bed_code == oop[0]["bed_code"]]
    ok("M06: записи о нехватке с plan_id созданы для второй пары", len(shs) >= 1
       and all(x.status == "open" and x.reason.startswith("Не хватило мест") for x in shs), str(len(shs)))
    ok("M04: перенос вне профиля сохранён с пометкой и способом «вручную»",
       bool(moved) and all(x.out_of_profile and x.method == "manual" for x in moved))
    a = whole_audit(since=config.today())
    ok("Аудит после применения — без нарушений", a["ok"], audit_brief(a))
    with db.tx() as s:
        lst = svc.list_shortages(s)
    ok("Нехватка видна в общем списке нехватки", sum(1 for x in lst if x["ext_id"] in ("1003", "1004")) >= 1)
    rp.rollback_plan(pid)
    ok("M09: откат восстановил состав списка нехватки и назначения", snapshot_tables() == base,
       snap_diff(base, snapshot_tables()))


# =========================================================================== M07


def t_m07():
    print("M07: предложенную койку заняли после просмотра — ничего не применяется, пересчёт")
    prepare()
    today = config.today()
    v = rp.create_plan(J02_ROOM, today)
    pid = v["plan"]["id"]
    pair = next(it for it in v["items"] if it["kind"] == "pair")
    target = pair["new_bed"]
    # другой пользователь переносит ночного жильца Л2 на предложенную паре койку
    with db.tx() as s:
        pl = Planner.load(s)
    mover = next(ps for ps in sorted(pl.stays.values(), key=lambda x: str(x.id))
                 if not ps.virtual and ps.bed.startswith("Л2-") and not ps.bed.startswith(J02_ROOM)
                 and ps.d1 <= today < ps.d2 and ps.shift == "Ночная"
                 and pl.check(pl.req_for(ps.ext_id, today, ps.d2), target) is None)
    svc.move_stay(mover.id, target)
    base = snapshot_tables()
    e = expect_error(rp.apply_plan, pid)
    ok("Применение отклонено (409) с причиной про койку", e is not None and e.status == 409 and target in e.detail,
       e and e.detail)
    if e:
        print(f"      Причина: {e.detail}")
    ok("Ни одно изменение не применено", snapshot_tables() == base, snap_diff(base, snapshot_tables()))
    with db.tx() as s:
        ok("План остался черновиком", s.get(RepairPlan, pid).status == "draft")
    v = rp.recalc_plan(pid)
    pair2 = next(it for it in v["items"] if it["kind"] == "pair")
    ok("Пересчёт предлагает другую койку", pair2["new_bed"] and pair2["new_bed"] != target, str(pair2["new_bed"]))
    v = rp.apply_plan(pid)
    ok("После пересчёта план применён", v["plan"]["status"] == "applied")
    # новое проживание в комнате после расчёта — тоже устаревание
    prepare()
    v = rp.create_plan(J02_ROOM, D("2026-12-20"))
    pid = v["plan"]["id"]
    with db.tx() as s:
        g = Person(kind="employee", ext_id="9901", full_name="Поздний Заезд", gender="М", camp_id=pl.rooms[J02_ROOM].camp_id,
                   shift="Ночная", department="Рудник", position="Взрывник", source="excel")
        s.add(g)
        s.flush()
        s.add(Stay(person_id=g.id, bed_code=f"{J02_ROOM}-2", date_from=D("2026-12-28"), date_to=D("2027-01-10"),
                   method="free", status="active"))
    base = snapshot_tables()
    e = expect_error(rp.apply_plan, pid)
    ok("Новое проживание в комнате после расчёта — применение отклонено", e is not None and e.status == 409
       and "появилось проживание" in e.detail, e and e.detail)
    ok("Ни одно изменение не применено", snapshot_tables() == base)


# =========================================================================== M10


def t_m10():
    print("M10: затронутое назначение изменено после применения — откат отклонён целиком")
    prepare()
    today = config.today()
    v = rp.create_plan(J02_ROOM, today)
    pid = v["plan"]["id"]
    rp.apply_plan(pid)
    with db.tx() as s:
        st20 = active(s, "2020")[0]
        pl = Planner.load(s)
    with db.tx() as s:
        opts = svc.stay_options(s, st20.id)
    to = next(o["bed_code"] for o in opts if not o["out_of_profile"])
    svc.move_stay(st20.id, to)
    base = snapshot_tables()
    e = expect_error(rp.rollback_plan, pid)
    ok("Откат отклонён (409) с указанием конфликта", e is not None and e.status == 409 and "2020" in e.detail
       and e.extra.get("conflicts"), e and e.detail)
    if e:
        print(f"      Причина: {e.detail}")
    ok("Ничего не изменилось, более позднее заселение сохранено", snapshot_tables() == base)
    with db.tx() as s:
        st = active(s, "2020")
        ok("2020 живёт на койке, выбранной позже", len(st) == 1 and st[0].bed_code == to and st[0].method == "manual")
        ok("План остался применённым", s.get(RepairPlan, pid).status == "applied")
    # изменение закрепления пары — тоже конфликт
    prepare()
    v = rp.create_plan(J02_ROOM, today)
    pid = v["plan"]["id"]
    rp.apply_plan(pid)
    with db.tx() as s:
        sh_n = s.query(Shortage).count()
        st17 = active(s, "2017")[0]
        st17.date_to = D("2026-12-25")
        st17.version += 1
    e = expect_error(rp.rollback_plan, pid)
    ok("Изменённые даты назначения пары — откат отклонён", e is not None and e.status == 409, e and e.detail)
    with db.tx() as s:
        ok("Изменение другого пользователя сохранено", active(s, "2017")[0].date_to == D("2026-12-25")
           and s.query(Shortage).count() == sh_n)


# =========================================================================== HTTP


def t_http():
    print("HTTP через TestClient (локальное приложение: auth.router + repairs_router.router)")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app import auth
    from app.housing import repairs_router
    app = FastAPI()
    app.include_router(auth.router)
    app.include_router(repairs_router.router)
    prepare()
    base = "/api/housing/repairs"
    with TestClient(app) as cl:
        r = cl.get(base)
        ok("Без входа — 401", r.status_code == 401)
        wt = cl.post("/api/login", json={"role": "worker", "login": "1003"}).json()["token"]
        r = cl.get(base, headers={"Authorization": f"Bearer {wt}"})
        ok("Вахтовику — 403", r.status_code == 403)
        tok = cl.post("/api/login", json={"role": "commandant"}).json()["token"]
        h = {"Authorization": f"Bearer {tok}"}
        r = cl.post(base, json={"room_code": J02_ROOM, "date_from": "2026-12-10", "date_to": "2026-12-09"}, headers=h)
        ok("POST — неверные даты: 400 с detail по-русски", r.status_code == 400 and "Дата окончания" in r.json()["detail"])
        r = cl.post(base, json={"room_code": J02_ROOM, "date_from": "2026-12-10"}, headers=h)
        ok("POST /repairs — черновик", r.status_code == 200 and r.json()["plan"]["status"] == "draft", r.text[:200])
        pid = r.json()["plan"]["id"]
        item = next(it for it in r.json()["items"] if it["kind"] == "person")
        r = cl.get(base, headers=h)
        ok("GET /repairs — список", r.status_code == 200 and r.json()[0]["id"] == pid and r.json()[0]["counts"]["rows"] == 2)
        r = cl.get(f"{base}/{pid}", headers=h)
        ok("GET /repairs/{id}", r.status_code == 200 and len(r.json()["items"]) == 2)
        r = cl.get(f"{base}/999", headers=h)
        ok("GET несуществующего плана — 404", r.status_code == 404 and r.json()["detail"] == "План ремонта не найден")
        r = cl.get(f"{base}/{pid}/items/{item['id']}/options", headers=h)
        opts = r.json()
        ok("GET options — профильные и вне профиля с пометкой", r.status_code == 200
           and any(o["out_of_profile"] for o in opts) and not opts[0]["out_of_profile"], r.text[:200])
        oop = next(o for o in opts if o["out_of_profile"])
        r = cl.post(f"{base}/{pid}/items/{item['id']}/choose", json={"bed_code": oop["bed_code"]}, headers=h)
        ch = next(it for it in r.json()["items"] if it["id"] == item["id"]) if r.status_code == 200 else {}
        ok("POST choose — вне профиля по выбору коменданта", r.status_code == 200 and ch.get("out_of_profile")
           and ch.get("choice") == "manual", r.text[:200])
        r = cl.post(f"{base}/{pid}/items/{item['id']}/choose", json={"bed_code": "П1-201-1"}, headers=h)
        ok("POST choose — недопустимая койка: 409 с причиной", r.status_code == 409 and r.json()["detail"], r.text)
        r = cl.post(f"{base}/{pid}/recalc", headers=h)
        ok("POST recalc", r.status_code == 200)
        r = cl.post(f"{base}/{pid}/rollback", headers=h)
        ok("POST rollback черновика — 409", r.status_code == 409 and r.json()["detail"] == "План ещё не применён")
        r = cl.post(f"{base}/{pid}/apply", headers=h)
        ok("POST apply", r.status_code == 200 and r.json()["plan"]["status"] == "applied", r.text[:300])
        r = cl.post(f"{base}/{pid}/apply", headers=h)
        ok("Повторное применение — 409", r.status_code == 409 and r.json()["detail"] == "План уже применён")
        r = cl.post(f"{base}/{pid}/rollback", headers=h)
        ok("POST rollback", r.status_code == 200 and r.json()["plan"]["status"] == "rolled_back", r.text[:300])
        r = cl.get(base, params={"status": "rolled_back"}, headers=h)
        ok("GET /repairs?status=rolled_back", r.status_code == 200 and len(r.json()) == 1)
    with db.tx() as s:
        lg = s.query(AuditLog).filter(AuditLog.action.in_(("repair_apply", "repair_rollback"))).all()
        ok("Журнал: автор из входа", len(lg) == 2 and all(x.actor == "Комендант" for x in lg))


# =========================================================================== запуск


def main():
    print(f"База: {db.engine.url}; сегодня: {config.today()}")
    print("J02: ремонт комнаты с жильцом, будущим заездом и закреплённой парой (M01–M06, M08, M09)")
    ok("J02 целиком", run_j02(ok))
    t_m01_validation()
    t_future_start()
    t_m04_m05_shortage()
    t_m07()
    t_m10()
    t_http()
    print()
    if FAILS:
        print(f"НЕ ПРОЙДЕНО: {len(FAILS)}")
        for f in FAILS:
            print("  - " + f)
        sys.exit(1)
    print("Все проверки пройдены")


if __name__ == "__main__":
    main()
