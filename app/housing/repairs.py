"""Ремонт комнаты и переселение (M01–M10, J02) поверх ядра engine.py.

Жизненный цикл плана (RepairPlan.status): draft -> applied -> rolled_back.
- create_plan: черновик; подтверждённое состояние (stay, bed_pin, shortage, room_repair) не меняется (M01).
- Строка плана (item) — пара сменщиков с закреплённой койкой в комнате (kind=pair|pin) или отдельное
  проживание (kind=person). В строке — сегменты: проживания, которые закрываются с начала ремонта (M02, M05).
- Пара переносится целиком на одну незакреплённую койку, свободную от чужих проживаний с даты начала ремонта;
  оба закрепления (BedPin) переезжают, включая сменщика, который сейчас дома (M03).
- Автоматически — только профильный корпус; вариант иного профиля — только через choose_bed (M04).
- apply_plan: повторная проверка плана на свежем состоянии + аудит, затем одной транзакцией: период ремонта
  (RoomRepair), перенос закреплений, новые проживания, нехватка (Shortage.plan_id), снимок для отката (M06, M07).
- rollback_plan: сверка снимка (Stay.version/status/даты, BedPin, Shortage, RoomRepair) и восстановление
  одной транзакцией; при любом изменении после применения — отказ целиком со списком конфликтов (M09, M10).

Все функции открывают свою транзакцию через db.tx(). Ошибки — service.ApiError (status, detail, extra).
"""
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from .. import config
from ..db import tx
from ..models import AuditLog, BedPin, GuestBooking, Person, RepairPlan, Room, RoomRepair, Shortage, Stay
from .audit import run_audit
from .engine import METHOD_LABEL, Planner, fmt, natkey, overlaps
from .service import ApiError

STATUS_LABEL = {"draft": "Черновик", "applied": "Применён", "rolled_back": "Откачен"}
ITEM_STATUS_LABEL = {"move": "Перенос", "shortage": "Не хватило мест"}
KIND_LABEL = {"pair": "Пара сменщиков", "pin": "Закреплённая койка", "person": "Проживание"}
ACTION_LABEL = {"repair_apply": "Применение плана ремонта", "repair_move": "Перенос из-за ремонта",
                "repair_shortage": "Нехватка из-за ремонта", "repair_rollback": "Откат плана ремонта"}


class RepairFailure(Exception):
    """Искусственный сбой в середине применения (fail_after, J02)."""


def _iso(d) -> str | None:
    return d.isoformat() if d else None


def _d(s) -> date | None:
    return date.fromisoformat(s) if s else None


def _period(d1: date, d2: date | None) -> str:
    return f"с {fmt(d1)} по {fmt(d2)}" if d2 else f"с {fmt(d1)} без даты окончания"


def _who_list(pl: Planner, ext_ids) -> str:
    return " и ".join(f"{(pl.persons.get(e) or {}).get('full_name', '')} ({e})" for e in ext_ids)


# =========================================================================== анализ комнаты (M02, M03)


def _t0(d1: date) -> date:
    """С какой даты проверяются закрепления и аудит: min(начало ремонта, сегодня)."""
    return min(d1, config.today())


def _room_units(pl: Planner, room_code: str, d1: date, d2: date | None) -> list[dict]:
    """Затронутые ремонтом единицы: пары/закрепления коек комнаты и прочие проживания, пересекающие ремонт.
    Для пары берутся все её проживания на закреплённой койке, которые заканчиваются позже начала ремонта
    (при переносе закрепления они уходят на новую койку целиком). relabel — проживания пары на прежней койке
    со способом «Закреплённая», которые целиком до начала ремонта, но ещё действуют (после переноса закрепления
    способ становится «Свободная», иначе аудит правила 3 сочтёт их нарушением)."""
    room = pl.rooms[room_code]
    t0 = _t0(d1)
    units, covered = [], set()
    for b in room.beds:
        people = sorted(pl.pins_by_bed.get(b) or [])
        if not people:
            continue
        mine = [s for e in people for s in pl.by_person.get(e, ()) if s.bed == b]
        stays = sorted((s for s in mine if s.d2 > d1), key=lambda s: (s.d1, str(s.id)))
        relabel = sorted((s for s in mine if t0 < s.d2 <= d1 and s.method == "pinned"),
                         key=lambda s: (s.d1, str(s.id)))
        covered.update(s.id for s in stays)
        units.append({"kind": "pair" if len(people) > 1 else "pin", "old_bed": b, "people": people,
                      "stays": stays, "relabel": relabel})
    for b in room.beds:
        for s in sorted(pl.by_bed.get(b, ()), key=lambda s: (s.d1, str(s.id))):
            if s.id in covered or not overlaps(s.d1, s.d2, d1, d2):
                continue
            units.append({"kind": "person", "old_bed": b, "people": [s.ext_id], "stays": [s], "relabel": []})
    return units


def _segment(pl: Planner, s, d1: date, d2: date | None) -> dict:
    return {"stay_id": s.id, "person_id": s.person_id, "ext_id": s.ext_id, "full_name": s.full_name,
            "person_kind": s.kind, "shift": s.shift, "bed": s.bed, "date_from": _iso(s.d1), "date_to": _iso(s.d2),
            "version": s.version, "method": s.method, "start": _iso(max(s.d1, d1)),
            "overlaps": overlaps(s.d1, s.d2, d1, d2),
            "kept_before": _iso(s.d1) if s.d1 < d1 else None,
            "relabel": s.method == "pinned" and s.d1 < d1}


def _relabel_json(s) -> dict:
    return {"stay_id": s.id, "ext_id": s.ext_id, "full_name": s.full_name, "bed": s.bed, "date_from": _iso(s.d1),
            "date_to": _iso(s.d2), "version": s.version}


def _seg_req(pl: Planner, sg: dict):
    return pl.req_for(sg["ext_id"], _d(sg["start"]), _d(sg["date_to"]))


def _truncate(pl: Planner, sg: dict, d1: date):
    ps = pl.stays.get(sg["stay_id"])
    if ps is not None:
        pl.truncate_stay(ps, max(ps.d1, d1))


def _move_pins(pl: Planner, people: list[str], old: str, new: str):
    for e in people:
        pl.pin_of[e] = new
    pl.pins_by_bed[old] = [e for e in pl.pins_by_bed.get(old, []) if e not in people]
    pl.pins_by_bed[new] = sorted(set(pl.pins_by_bed.get(new) or []) | set(people))


# =========================================================================== варианты коек (M03, M04)


def _pair_fit(pl: Planner, people: list[str], segs: list[dict], code: str, room_code: str, d1: date,
              d2: date | None) -> str | None:
    """Можно ли перенести закрепление пары на койку code. -> причина отказа или None."""
    bed = pl.beds.get(code)
    if bed is None:
        return f"Койка {code} не найдена"
    if bed.room == room_code:
        return f"Койка {code} в ремонтируемой комнате"
    pins = set(pl.pins_by_bed.get(code) or [])
    if pins - set(people):
        return f"Койка {code} закреплена за парой сменщиков {', '.join(sorted(pins))}"
    rep = pl.on_repair(bed.room, d1, d2)
    if rep:
        return f"Комната {bed.room} на ремонте" + (f" до {fmt(rep[1])}" if rep[1] else "")
    t0 = _t0(d1)
    others = sorted((s for s in pl.by_bed.get(code, ()) if s.d2 > t0 and s.ext_id not in people),
                    key=lambda s: s.d1)
    if others:
        o = others[0]
        return (f"Койка {code} занята: {o.full_name} ({o.ext_id}) с {fmt(o.d1)} по {fmt(o.d2)}; "
                f"для закрепления пары нужна койка без других проживаний с {fmt(t0)}")
    with_segs = {sg["ext_id"] for sg in segs}
    for e in people:
        if e not in with_segs and e in pl.persons:
            why = pl.check(pl.req_for(e, d1, d1 + timedelta(days=1)), code)
            if why:
                return why
    for sg in segs:
        why = pl.check(_seg_req(pl, sg), code)
        if why:
            return why
    for i, a in enumerate(segs):
        for b in segs[i + 1:]:
            if a["ext_id"] != b["ext_id"] and overlaps(_d(a["start"]), _d(a["date_to"]), _d(b["start"]),
                                                       _d(b["date_to"])):
                return "Периоды проживания сменщиков пересекаются: одновременное проживание пары на одной койке запрещено"
    return None


def _pair_in_profile(pl: Planner, people: list[str], code: str, d1: date) -> bool:
    bed = pl.beds[code]
    for e in people:
        if e not in pl.persons:
            return False
        if not pl.in_profile(pl.profile_of(pl.req_for(e, d1, d1 + timedelta(days=1))), bed):
            return False
    return True


def _option(pl: Planner, code: str, oop: bool, d1: date, d2: date, shift: str | None) -> dict:
    bed = pl.beds[code]
    return {"bed_code": code, "room_code": bed.room, "building": bed.building, "out_of_profile": oop,
            "out_of_profile_label": "Вне профиля" if oop else "",
            "room_shift": pl.room_shift(bed.room, d1, d2), "free_in_room": pl.free_in_room(bed.room, d1, d2),
            "_same": 0 if shift and pl.room_shift(bed.room, d1, d2) == shift else 1}


def _pair_options(pl: Planner, unit: dict, room_code: str, d1: date, d2: date | None) -> list[dict]:
    people, segs = unit["people"], unit["segments"]
    camp = (pl.persons.get(people[0]) or {}).get("camp_id")
    shift = (pl.persons.get(people[0]) or {}).get("shift")
    end = max([_d(sg["date_to"]) for sg in segs] + [d1 + timedelta(days=1)])
    out = []
    for code, bed in pl.beds.items():
        if camp is not None and bed.camp_id != camp:
            continue
        if _pair_fit(pl, people, segs, code, room_code, d1, d2) is not None:
            continue
        out.append(_option(pl, code, not _pair_in_profile(pl, people, code, d1), d1, end, shift))
    out.sort(key=lambda o: (o["out_of_profile"], o["_same"], natkey(o["bed_code"])))
    for o in out:
        o.pop("_same")
    return out


def _person_options(pl: Planner, unit: dict) -> list[dict]:
    sg = unit["segments"][0]
    req = _seg_req(pl, sg)
    return [{"bed_code": c["bed_code"], "room_code": c["room_code"], "building": c["building"],
             "out_of_profile": c["out_of_profile"], "out_of_profile_label": "Вне профиля" if c["out_of_profile"] else "",
             "room_shift": c["room_shift"], "free_in_room": c["free_in_room"]}
            for c in pl.candidates(req, include_out_of_profile=True)]


def _options(pl: Planner, unit: dict, room_code: str, d1: date, d2: date | None) -> list[dict]:
    if unit["kind"] == "person":
        return _person_options(pl, unit)
    return _pair_options(pl, unit, room_code, d1, d2)


# =========================================================================== применение строки к плану в памяти


def _apply_unit(pl: Planner, it: dict, d1: date):
    """Перенести строку на её новую койку в памяти (сегменты уже закрыты с начала ремонта)."""
    if it["status"] != "move":
        return
    if it["kind"] != "person":
        for sg in it["segments"]:
            _truncate(pl, sg, d1)
            ps = pl.stays.get(sg["stay_id"])
            if ps is not None and sg.get("relabel"):
                ps.method = "free"
        for r in it.get("relabel") or []:
            ps = pl.stays.get(r["stay_id"])
            if ps is not None:
                ps.method = "free"
        _move_pins(pl, it["people_ext"], it["old_bed"], it["new_bed"])
    for sg in it["segments"]:
        ps = pl.add_stay(_seg_req(pl, sg), it["new_bed"], method=it["method"], out_of_profile=it["out_of_profile"])
        ps.person_id = sg["person_id"]


def _repair_reason(room_code: str, d1: date, d2: date | None) -> str:
    return f"Комната {room_code} на ремонте {_period(d1, d2)}"


def _move_reason(it: dict, room_code: str, d1: date, d2: date | None, bld: str) -> str:
    head = _repair_reason(room_code, d1, d2)
    if it["choice"] == "manual":
        tail = "койка выбрана комендантом" + (", вне профиля корпуса" if it["out_of_profile"] else "")
    elif it["kind"] != "person":
        tail = f"закрепление пары переносится на свободную койку профильного корпуса {bld}"
    else:
        tail = f"перенос на свободную койку профильного корпуса {bld}"
    return f"{head}; {tail}"


def _shortage_reason(pl: Planner, unit: dict, room_code: str, d1: date, d2: date | None, n_oop: int) -> str:
    head = f"Не хватило мест. {_repair_reason(room_code, d1, d2)}"
    if unit["kind"] == "person":
        sg = unit["segments"][0]
        req = _seg_req(pl, sg)
        prof = pl.profile_of(req)
        if prof.status != "ok":
            why = prof.reason
        else:
            why = pl.shortage_reason(req, prof)
    else:
        e = unit["people"][0]
        prof = pl.profile_of(pl.req_for(e, d1, d1 + timedelta(days=1))) if e in pl.persons else None
        where = (f"на женском этаже {prof.building}" if prof and prof.female else f"в {prof.building}") \
            if prof and prof.building else "в профильном корпусе"
        why = f"{where} нет незакреплённой койки, свободной для пары с {fmt(d1)}"
    tail = f". Вне профиля допустимо {n_oop} — только по решению коменданта" if n_oop else ""
    return f"{head}. {why[:1].upper() + why[1:]}{tail}"


# =========================================================================== построение плана


def _unit_item(pl: Planner, unit: dict, idx: int, d1: date, d2: date | None, today: date) -> dict:
    people = unit["people"]
    segs = unit["segments"]
    ppl = []
    for e in people:
        p = pl.persons.get(e) or {}
        ppl.append({"ext_id": e, "full_name": p.get("full_name", ""), "person_kind": p.get("kind"),
                    "shift": p.get("shift"), "at_home": unit["home"].get(e, False)})
    if segs:
        df = min(_d(sg["start"]) for sg in segs)
        dt = max(_d(sg["date_to"]) for sg in segs)
    else:
        df, dt = d1, d2
    return {"id": idx, "kind": unit["kind"], "kind_label": KIND_LABEL[unit["kind"]], "people": ppl,
            "people_ext": people, "who": _who_list(pl, people), "date_from": _iso(df), "date_to": _iso(dt),
            "old_bed": unit["old_bed"], "old_room": pl.beds[unit["old_bed"]].room,
            "new_bed": None, "new_room": None, "new_building": None, "out_of_profile": False,
            "choice": "auto", "method": None, "method_label": "", "status": "shortage",
            "status_label": ITEM_STATUS_LABEL["shortage"], "reason": "", "pins_move": False,
            "options_in_profile": 0, "options_out_of_profile": 0,
            "pins": list(people) if unit["kind"] != "person" else [], "segments": segs,
            "relabel": [_relabel_json(s) for s in unit.get("relabel") or []]}


def _set_move(pl: Planner, it: dict, code: str, oop: bool, choice: str, room_code: str, d1: date,
              d2: date | None):
    bed = pl.beds[code]
    it.update(new_bed=code, new_room=bed.room, new_building=bed.building, out_of_profile=oop, choice=choice,
              status="move", status_label=ITEM_STATUS_LABEL["move"], pins_move=it["kind"] != "person")
    if choice == "manual":
        it["method"] = "manual"
    elif it["kind"] != "person" or pl.pin_of.get(it["people_ext"][0]) == code:
        it["method"] = "pinned"
    else:
        it["method"] = "free"
    it["method_label"] = METHOD_LABEL[it["method"]]
    it["reason"] = _move_reason(it, room_code, d1, d2, bed.building)


def _build(s: Session, room_code: str, d1: date, d2: date | None, keep: dict | None = None) -> list[dict]:
    """Рассчитать строки плана по текущему состоянию. keep: frozenset(people) -> bed_code (ручной выбор)."""
    pl = Planner.load(s)
    units = _room_units(pl, room_code, d1, d2)
    pl.rooms[room_code].repairs.append((d1, d2))
    today = config.today()
    for u in units:
        u["segments"] = [_segment(pl, st, d1, d2) for st in u["stays"]]
        u["home"] = {e: not any(st.d1 <= today < st.d2 for st in pl.by_person.get(e, ())) for e in u["people"]}
    # закрыть с начала ремонта всё, что пересекает ремонт
    for u in units:
        for sg in u["segments"]:
            if sg["overlaps"]:
                _truncate(pl, sg, d1)
    order = sorted(range(len(units)), key=lambda i: (
        0 if units[i]["kind"] != "person" else 1,
        min([sg["start"] for sg in units[i]["segments"]] or [""]),
        0 if all((pl.persons.get(e) or {}).get("kind") == "employee" for e in units[i]["people"]) else 1, i))
    items = []
    for n, i in enumerate(order, 1):
        u = units[i]
        it = _unit_item(pl, u, n, d1, d2, today)
        opts = _options(pl, u, room_code, d1, d2)
        inp = [o for o in opts if not o["out_of_profile"]]
        it["options_in_profile"] = len(inp)
        it["options_out_of_profile"] = len(opts) - len(inp)
        chosen = (keep or {}).get(frozenset(u["people"]))
        pick = next((o for o in opts if o["bed_code"] == chosen), None) if chosen else None
        if pick is not None:
            _set_move(pl, it, pick["bed_code"], pick["out_of_profile"], "manual", room_code, d1, d2)
        elif inp:
            _set_move(pl, it, inp[0]["bed_code"], False, "auto", room_code, d1, d2)
        else:
            it["reason"] = _shortage_reason(pl, u, room_code, d1, d2, len(opts))
            it["shortage_kind"] = "shortage"
            if u["kind"] == "person":
                prof = pl.profile_of(_seg_req(pl, u["segments"][0]))
                if prof.status == "clarify":
                    it["shortage_kind"] = "clarify"
        _apply_unit(pl, it, d1)
        items.append(it)
    return items


# =========================================================================== повторная проверка (M07)


def _replay(pl: Planner, plan: RepairPlan, skip: int | None = None) -> list[str]:
    """Наложить план на свежее состояние в памяти. -> список причин, почему план устарел (пусто — можно)."""
    room_code, d1, d2 = plan.room_code, plan.date_from, plan.date_to
    errors = []
    rep = pl.on_repair(room_code, d1, d2)
    if rep:
        errors.append(f"Комната {room_code} уже на ремонте {_period(rep[0], rep[1])}")
    fresh = _room_units(pl, room_code, d1, d2)
    fresh_ids = {st.id for u in fresh for st in u["stays"]}
    plan_ids = {sg["stay_id"] for it in plan.items for sg in it["segments"]}
    for u in fresh:
        for st in u["stays"]:
            if st.id not in plan_ids:
                errors.append(f"С момента расчёта плана в комнате появилось проживание: {st.full_name} ({st.ext_id}) "
                              f"на койке {st.bed} с {fmt(st.d1)} по {fmt(st.d2)}")
    fresh_pins = {(u["old_bed"], tuple(u["people"])) for u in fresh if u["kind"] != "person"}
    plan_pins = {(it["old_bed"], tuple(it["people_ext"])) for it in plan.items if it["kind"] != "person"}
    if fresh_pins != plan_pins:
        errors.append(f"Закрепления коек комнаты {room_code} изменились с момента расчёта плана")
    for it in plan.items:
        for sg in it["segments"]:
            ps = pl.stays.get(sg["stay_id"])
            if ps is None or ps.bed != sg["bed"] or ps.d1 != _d(sg["date_from"]) or ps.d2 != _d(sg["date_to"]) \
                    or ps.version != sg["version"]:
                errors.append(f"Проживание {sg['full_name']} ({sg['ext_id']}) на койке {sg['bed']} изменилось "
                              f"с момента расчёта плана")
            elif sg["stay_id"] not in fresh_ids:
                errors.append(f"Проживание {sg['full_name']} ({sg['ext_id']}) больше не пересекает ремонт")
        for r in it.get("relabel") or []:
            ps = pl.stays.get(r["stay_id"])
            if ps is None or ps.version != r["version"] or ps.bed != r["bed"] or ps.d2 != _d(r["date_to"]):
                errors.append(f"Проживание {r['full_name']} ({r['ext_id']}) на койке {r['bed']} изменилось "
                              f"с момента расчёта плана")
    plan_rel = {r["stay_id"] for it in plan.items for r in it.get("relabel") or []}
    for u in fresh:
        for st in u.get("relabel") or []:
            if st.id not in plan_rel:
                errors.append(f"С момента расчёта плана на закреплённой койке {st.bed} появилось проживание: "
                              f"{st.full_name} ({st.ext_id}) с {fmt(st.d1)} по {fmt(st.d2)}")
    if errors:
        return errors
    pl.rooms[room_code].repairs.append((d1, d2))
    for it in plan.items:
        for sg in it["segments"]:
            if sg["overlaps"]:
                _truncate(pl, sg, d1)
    for it in sorted(plan.items, key=lambda x: 0 if x["kind"] != "person" else 1):
        if it["id"] == skip or it["status"] != "move":
            continue
        code = it["new_bed"]
        if it["kind"] != "person":
            why = _pair_fit(pl, it["people_ext"], it["segments"], code, room_code, d1, d2)
        else:
            why = pl.check(_seg_req(pl, it["segments"][0]), code)
        if why:
            errors.append(f"Предложенная койка {code} для {it['who']} больше недоступна: {why}")
            continue
        _apply_unit(pl, it, d1)
    return errors


# =========================================================================== представление


def _counts(items: list[dict]) -> dict:
    return {"rows": len(items), "people": sum(len(it["people"]) for it in items),
            "moves": sum(1 for it in items if it["status"] == "move"),
            "shortages": sum(1 for it in items if it["status"] == "shortage"),
            "pairs": sum(1 for it in items if it["kind"] == "pair"),
            "out_of_profile": sum(1 for it in items if it["status"] == "move" and it["out_of_profile"]),
            "segments": sum(len(it["segments"]) for it in items)}


def _item_json(it: dict) -> dict:
    out = {k: v for k, v in it.items() if k != "people_ext"}
    out["segments"] = [{k: sg[k] for k in ("stay_id", "ext_id", "full_name", "person_kind", "shift", "bed",
                                           "date_from", "date_to", "start", "kept_before", "overlaps")}
                       for sg in it["segments"]]
    return out


def plan_view(s: Session, plan: RepairPlan) -> dict:
    room = s.get(Room, plan.room_code)
    items = plan.items or []
    snap = plan.snapshot or {}
    return {"plan": {"id": plan.id, "room_code": plan.room_code, "building": room.building_code if room else None,
                     "camp_id": room.camp_id if room else None, "date_from": _iso(plan.date_from),
                     "date_to": _iso(plan.date_to), "open_ended": plan.date_to is None,
                     "status": plan.status, "status_label": STATUS_LABEL.get(plan.status, plan.status),
                     "created_at": plan.created_at.isoformat(timespec="seconds") if plan.created_at else None,
                     "applied_at": plan.applied_at.isoformat(timespec="seconds") if plan.applied_at else None,
                     "rolled_back_at": snap.get("rolled_back_at")},
            "counts": _counts(items), "items": [_item_json(it) for it in items], "audit": snap.get("audit")}


def _get_plan(s: Session, plan_id: int) -> RepairPlan:
    plan = s.get(RepairPlan, plan_id)
    if plan is None:
        raise ApiError(404, "План ремонта не найден")
    return plan


def _need_draft(plan: RepairPlan):
    if plan.status == "applied":
        raise ApiError(409, "План уже применён")
    if plan.status == "rolled_back":
        raise ApiError(409, "План откачен; создайте новый план")


def _item(plan: RepairPlan, item_id: int) -> dict:
    it = next((x for x in plan.items or [] if x["id"] == item_id), None)
    if it is None:
        raise ApiError(404, "Строка плана не найдена")
    return it


# =========================================================================== API-функции


def create_plan(room_code: str, date_from: date, date_to: date | None = None) -> dict:
    """M01: черновик плана. Подтверждённое состояние не меняется."""
    room_code = (room_code or "").strip()
    if date_to is not None and date_to <= date_from:
        raise ApiError(400, "Дата окончания ремонта должна быть позже даты начала")
    if date_from < config.today():
        raise ApiError(400, "Дата начала ремонта не может быть раньше сегодняшней")
    with tx() as s:
        room = s.get(Room, room_code)
        if room is None:
            raise ApiError(404, "Комната не найдена")
        for rr in s.query(RoomRepair).filter(RoomRepair.room_code == room_code, RoomRepair.active.is_(True)):
            if overlaps(rr.date_from, rr.date_to, date_from, date_to):
                raise ApiError(409, f"Комната {room_code} уже на ремонте {_period(rr.date_from, rr.date_to)}")
        items = _build(s, room_code, date_from, date_to)
        plan = RepairPlan(room_code=room_code, date_from=date_from, date_to=date_to, status="draft", items=items)
        s.add(plan)
        s.flush()
        return plan_view(s, plan)


def get_plan(plan_id: int) -> dict:
    with tx() as s:
        return plan_view(s, _get_plan(s, plan_id))


def list_plans(status: str | None = None, room_code: str | None = None) -> list[dict]:
    with tx() as s:
        q = s.query(RepairPlan)
        if status:
            q = q.filter(RepairPlan.status == status)
        if room_code:
            q = q.filter(RepairPlan.room_code == room_code)
        return [{"id": p.id, "room_code": p.room_code, "date_from": _iso(p.date_from), "date_to": _iso(p.date_to),
                 "status": p.status, "status_label": STATUS_LABEL.get(p.status, p.status),
                 "created_at": p.created_at.isoformat(timespec="seconds") if p.created_at else None,
                 "applied_at": p.applied_at.isoformat(timespec="seconds") if p.applied_at else None,
                 "counts": _counts(p.items or [])}
                for p in q.order_by(RepairPlan.id.desc())]


def item_options(plan_id: int, item_id: int) -> list[dict]:
    """Варианты коек для строки (M04): сначала профильные, затем вне профиля с пометкой."""
    with tx() as s:
        plan = _get_plan(s, plan_id)
        _need_draft(plan)
        it = _item(plan, item_id)
        pl = Planner.load(s)
        errors = _replay(pl, plan, skip=item_id)
        if errors:
            raise ApiError(409, "План устарел: " + errors[0] + ". Пересчитайте план", conflicts=errors)
        unit = {"kind": it["kind"], "people": it["people_ext"], "segments": it["segments"]}
        return _options(pl, unit, plan.room_code, plan.date_from, plan.date_to)


def choose_bed(plan_id: int, item_id: int, bed_code: str) -> dict:
    """M04: явный выбор коменданта (в т. ч. вне профиля) для строки плана."""
    bed_code = (bed_code or "").strip()
    with tx() as s:
        plan = _get_plan(s, plan_id)
        _need_draft(plan)
        it = _item(plan, item_id)
        pl = Planner.load(s)
        errors = _replay(pl, plan, skip=item_id)
        if errors:
            raise ApiError(409, "План устарел: " + errors[0] + ". Пересчитайте план", conflicts=errors)
        unit = {"kind": it["kind"], "people": it["people_ext"], "segments": it["segments"]}
        opts = _options(pl, unit, plan.room_code, plan.date_from, plan.date_to)
        pick = next((o for o in opts if o["bed_code"] == bed_code), None)
        if pick is None:
            if it["kind"] != "person":
                why = _pair_fit(pl, it["people_ext"], it["segments"], bed_code, plan.room_code, plan.date_from,
                                plan.date_to)
            else:
                why = pl.check(_seg_req(pl, it["segments"][0]), bed_code) if bed_code in pl.beds else \
                    f"Койка {bed_code} не найдена"
            raise ApiError(409, why or f"Койка {bed_code} недоступна")
        items = [dict(x) for x in plan.items]
        new = next(x for x in items if x["id"] == item_id)
        _set_move(pl, new, bed_code, pick["out_of_profile"], "manual", plan.room_code, plan.date_from, plan.date_to)
        new.pop("shortage_kind", None)
        plan.items = items
        s.flush()
        return plan_view(s, plan)


def recalc_plan(plan_id: int) -> dict:
    """M07: пересчитать черновик по текущему состоянию; ручной выбор сохраняется, если койка ещё допустима."""
    with tx() as s:
        plan = _get_plan(s, plan_id)
        _need_draft(plan)
        for rr in s.query(RoomRepair).filter(RoomRepair.room_code == plan.room_code, RoomRepair.active.is_(True)):
            if overlaps(rr.date_from, rr.date_to, plan.date_from, plan.date_to):
                raise ApiError(409, f"Комната {plan.room_code} уже на ремонте {_period(rr.date_from, rr.date_to)}")
        keep = {frozenset(it["people_ext"]): it["new_bed"] for it in plan.items or []
                if it.get("choice") == "manual" and it.get("new_bed")}
        plan.items = _build(s, plan.room_code, plan.date_from, plan.date_to, keep)
        s.flush()
        return plan_view(s, plan)


# --------------------------------------------------------------------------- применение (M06, M07)


def _viol_keys(audit: dict) -> set:
    return {(v["rule"], v["who"], v["bed"], v["date"], v["message"]) for c in audit["checks"] for v in c["violations"]}


def _new_violations(before: dict, after: dict) -> dict | None:
    """Аудит после изменения; None — новых нарушений нет."""
    if after["ok"]:
        return None
    fresh = _viol_keys(after) - _viol_keys(before)
    return after if fresh or after["total"] > before["total"] else None


def _stay_state(st: Stay) -> dict:
    return {"bed_code": st.bed_code, "date_from": _iso(st.date_from), "date_to": _iso(st.date_to),
            "status": st.status, "version": st.version, "method": st.method,
            "updated_at": st.updated_at.isoformat() if st.updated_at else None}


class _Writer:
    """Счётчик изменений для искусственного сбоя (fail_after) — каждое изменение сразу пишется в БД (flush)."""

    def __init__(self, s: Session, fail_after: int | None):
        self.s, self.fail_after, self.n = s, fail_after, 0

    def step(self):
        self.s.flush()
        self.n += 1
        if self.fail_after is not None and self.n >= self.fail_after:
            raise RepairFailure(f"искусственный сбой после {self.n} изменений")


def _close_stay(w: _Writer, st: Stay, start: date, snap: dict, relabel: bool = False):
    """Закрыть проживание с начала ремонта (история до этой даты остаётся). relabel — прежняя закреплённая
    койка перестаёт быть закреплённой: способ оставшейся части «Свободная»."""
    before = _stay_state(st)
    if start <= st.date_from:
        st.status = "cancelled"
    else:
        st.date_to = start
        if relabel and st.method == "pinned":
            st.method = "free"
    st.version = (st.version or 1) + 1
    w.step()
    snap["stays_changed"].append({"id": st.id, "before": before, "after": _stay_state(st)})


def apply_plan(plan_id: int, actor: str = "Комендант", fail_after: int | None = None) -> dict:
    """M06: применить план одной транзакцией. M07: при устаревшем плане или сбое — ни одного изменения.
    fail_after=N (только для проверок, не API) — исключение после N изменений внутри транзакции."""
    try:
        with tx() as s:
            plan = _get_plan(s, plan_id)
            _need_draft(plan)
            d1, d2 = plan.date_from, plan.date_to
            pl = Planner.load(s)
            before = run_audit(pl, since=_t0(d1))
            errors = _replay(pl, plan)
            if errors:
                raise ApiError(409, "План устарел, изменения не применены: " + errors[0] + ". Пересчитайте план",
                               conflicts=errors)
            after = run_audit(pl, since=_t0(d1))
            bad = _new_violations(before, after)
            if bad:
                raise ApiError(409, "Аудит плана нашёл нарушения: применение заблокировано", audit=bad)
            w = _Writer(s, fail_after)
            snap = {"stays_changed": [], "stays_created": [], "pins": [], "shortages_created": [],
                    "bookings": [], "room_repair_id": None}
            rr = RoomRepair(room_code=plan.room_code, date_from=d1, date_to=d2, plan_id=plan.id, active=True)
            s.add(rr)
            w.step()
            snap["room_repair_id"] = rr.id
            logs = []
            for it in sorted(plan.items, key=lambda x: x["id"]):
                if it["status"] == "move":
                    for e in it["pins"]:
                        p = s.query(Person).filter(Person.ext_id == e).one()
                        bp = s.query(BedPin).filter(BedPin.person_id == p.id).one()
                        snap["pins"].append({"id": bp.id, "person_id": p.id, "before": bp.bed_code,
                                             "after": it["new_bed"]})
                        bp.bed_code = it["new_bed"]
                        w.step()
                    for r in it.get("relabel") or []:
                        st = s.get(Stay, r["stay_id"])
                        if st.method == "pinned":
                            before_state = _stay_state(st)
                            st.method = "free"
                            st.version = (st.version or 1) + 1
                            w.step()
                            snap["stays_changed"].append({"id": st.id, "before": before_state,
                                                          "after": _stay_state(st)})
                    for sg in it["segments"]:
                        st = s.get(Stay, sg["stay_id"])
                        start = _d(sg["start"])
                        _close_stay(w, st, start, snap, relabel=it["kind"] != "person")
                        new = Stay(person_id=st.person_id, bed_code=it["new_bed"], date_from=start,
                                   date_to=_d(sg["date_to"]), method=it["method"], status="active",
                                   batch_id=st.batch_id, out_of_profile=bool(it["out_of_profile"]))
                        s.add(new)
                        w.step()
                        snap["stays_created"].append({"id": new.id, "version": new.version, "bed_code": new.bed_code,
                                                      "date_from": _iso(new.date_from), "date_to": _iso(new.date_to)})
                        for bk in s.query(GuestBooking).filter(GuestBooking.stay_id == st.id):
                            snap["bookings"].append({"id": bk.id, "before": st.id, "after": new.id})
                            bk.stay_id = new.id
                            w.step()
                        logs.append(AuditLog(actor=actor, action="repair_move", person_id=st.person_id,
                                             old_bed=sg["bed"], new_bed=it["new_bed"],
                                             details=f"План ремонта № {plan.id}: {sg['full_name']} ({sg['ext_id']}), "
                                                     f"с {fmt(start)} по {fmt(_d(sg['date_to']))}"
                                                     + (", вне профиля корпуса" if it["out_of_profile"] else "")
                                                     + (", закрепление пары перенесено" if it["pins"] else "")))
                    if it["pins"] and not it["segments"]:
                        logs.append(AuditLog(actor=actor, action="repair_move", old_bed=it["old_bed"],
                                             new_bed=it["new_bed"],
                                             details=f"План ремонта № {plan.id}: закрепление {it['who']} перенесено"))
                else:
                    for sg in it["segments"]:
                        if not sg["overlaps"]:
                            continue
                        st = s.get(Stay, sg["stay_id"])
                        start = _d(sg["start"])
                        _close_stay(w, st, start, snap)
                        sh = Shortage(person_id=st.person_id, date_from=start, date_to=_d(sg["date_to"]),
                                      kind=it.get("shortage_kind") or "shortage", reason=it["reason"], status="open",
                                      plan_id=plan.id)
                        s.add(sh)
                        w.step()
                        snap["shortages_created"].append(sh.id)
                        logs.append(AuditLog(actor=actor, action="repair_shortage", person_id=st.person_id,
                                             old_bed=sg["bed"],
                                             details=f"План ремонта № {plan.id}: {sg['full_name']} ({sg['ext_id']}) — "
                                                     f"«Не хватило мест» с {fmt(start)} по {fmt(_d(sg['date_to']))}"))
            c = _counts(plan.items)
            logs.append(AuditLog(actor=actor, action="repair_apply",
                                 details=f"План ремонта № {plan.id}, комната {plan.room_code} {_period(d1, d2)}: "
                                         f"строк {c['rows']}, переносов {c['moves']} (пар {c['pairs']}), "
                                         f"нехватка {c['shortages']}, вне профиля {c['out_of_profile']}"))
            s.add_all(logs)
            snap["audit"] = after
            snap["applied_by"] = actor
            plan.snapshot = snap
            plan.status = "applied"
            plan.applied_at = datetime.now()
            s.flush()
            return plan_view(s, plan)
    except ApiError:
        raise
    except Exception as e:  # сбой посреди записи: транзакция уже откатилась (db.tx)
        raise ApiError(409, f"Сохранение прервалось: ни одно изменение плана не применено ({e}). "
                            "Пересчитайте план и повторите", conflicts=[str(e)])


# --------------------------------------------------------------------------- откат (M09, M10)


def _conflicts(s: Session, snap: dict) -> list[str]:
    people = {}

    def who(pid):
        if pid not in people:
            p = s.get(Person, pid)
            people[pid] = f"{p.full_name} ({p.ext_id})" if p else f"№ {pid}"
        return people[pid]

    out = []
    for ch in snap.get("stays_changed", []):
        st = s.get(Stay, ch["id"])
        a = ch["after"]
        if st is None:
            out.append(f"Проживание № {ch['id']} удалено после применения плана")
        elif (st.version, st.status, _iso(st.date_to), st.bed_code, st.method) !=                 (a["version"], a["status"], a["date_to"], a["bed_code"], a.get("method", st.method)):
            out.append(f"Проживание {who(st.person_id)} на койке {st.bed_code} изменено после применения плана")
    for cr in snap.get("stays_created", []):
        st = s.get(Stay, cr["id"])
        if st is None:
            out.append(f"Назначение № {cr['id']} удалено после применения плана")
        elif (st.version, st.status, st.bed_code, _iso(st.date_from), _iso(st.date_to)) != \
                (cr["version"], "active", cr["bed_code"], cr["date_from"], cr["date_to"]):
            out.append(f"Назначение {who(st.person_id)} на койку {cr['bed_code']} изменено после применения плана")
    for pn in snap.get("pins", []):
        bp = s.get(BedPin, pn["id"])
        if bp is None or bp.bed_code != pn["after"] or bp.person_id != pn["person_id"]:
            out.append(f"Закрепление {who(pn['person_id'])} за койкой {pn['after']} изменено после применения плана")
    for sid in snap.get("shortages_created", []):
        sh = s.get(Shortage, sid)
        if sh is None or sh.status != "open":
            out.append(f"Запись о нехватке {who(sh.person_id) if sh else '№ ' + str(sid)} уже разобрана")
    for bk in snap.get("bookings", []):
        b = s.get(GuestBooking, bk["id"])
        if b is None or b.stay_id != bk["after"]:
            out.append(f"Бронь гостя № {bk['id']} изменена после применения плана")
    rr = s.get(RoomRepair, snap.get("room_repair_id")) if snap.get("room_repair_id") else None
    if rr is None or not rr.active:
        out.append("Период ремонта комнаты изменён после применения плана")
    return out


def rollback_plan(plan_id: int, actor: str = "Комендант") -> dict:
    """M09: восстановить состояние до применения одной транзакцией. M10: при изменениях — отказ целиком."""
    with tx() as s:
        plan = _get_plan(s, plan_id)
        if plan.status == "draft":
            raise ApiError(409, "План ещё не применён")
        if plan.status == "rolled_back":
            raise ApiError(409, "План уже откачен")
        snap = dict(plan.snapshot or {})
        conflicts = _conflicts(s, snap)
        if conflicts:
            more = f" (и ещё {len(conflicts) - 1})" if len(conflicts) > 1 else ""
            raise ApiError(409, f"Откат отклонён: {conflicts[0]}{more}. Более поздние изменения сохранены",
                           conflicts=conflicts)
        before = run_audit(Planner.load(s), since=_t0(plan.date_from))
        for bk in snap.get("bookings", []):
            s.get(GuestBooking, bk["id"]).stay_id = bk["before"]
        s.flush()
        for sid in snap.get("shortages_created", []):
            s.delete(s.get(Shortage, sid))
        for cr in snap.get("stays_created", []):
            s.delete(s.get(Stay, cr["id"]))
        s.flush()
        for ch in snap.get("stays_changed", []):
            st = s.get(Stay, ch["id"])
            b = ch["before"]
            st.bed_code, st.date_from, st.date_to = b["bed_code"], _d(b["date_from"]), _d(b["date_to"])
            st.status, st.version, st.method = b["status"], b["version"], b.get("method", st.method)
            st.updated_at = datetime.fromisoformat(b["updated_at"]) if b["updated_at"] else None
        for pn in snap.get("pins", []):
            s.get(BedPin, pn["id"]).bed_code = pn["before"]
        s.delete(s.get(RoomRepair, snap["room_repair_id"]))
        s.flush()
        after = run_audit(Planner.load(s), since=_t0(plan.date_from))
        bad = _new_violations(before, after)
        if bad:
            raise ApiError(409, "Откат отклонён: восстановленное состояние нарушает правила расселения",
                           audit=bad)
        snap["rolled_back_at"] = datetime.now().isoformat(timespec="seconds")
        snap["rolled_back_by"] = actor
        plan.snapshot = snap
        plan.status = "rolled_back"
        s.add(AuditLog(actor=actor, action="repair_rollback",
                       details=f"План ремонта № {plan.id}, комната {plan.room_code}: восстановлено проживаний "
                               f"{len(snap.get('stays_changed', []))}, снято назначений "
                               f"{len(snap.get('stays_created', []))}, закреплений {len(snap.get('pins', []))}, "
                               f"записей о нехватке {len(snap.get('shortages_created', []))}"))
        s.flush()
        return plan_view(s, plan)
