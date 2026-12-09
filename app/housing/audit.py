"""Аудит версии плана (A02, «Аудит после каждой загрузки»): шесть правил Приложения 2 + пересечения
проживаний на одной койке. Работает по состоянию Planner (план в памяти), ничего не пишет.
При ok=False сохранение плана блокируется."""
from collections import defaultdict
from datetime import date

from .engine import Planner, PStay, fmt, overlaps

TITLES = {
    1: "Человек живёт в лагере, где работает",
    2: "Дневная и ночная смены живут в разных комнатах",
    3: "Сменщики делят одну койку в разные вахты",
    4: "Женщины живут на женском этаже П3",
    5: "Комнаты на ремонте не заняты",
    6: "При нехватке мест — список без места, а не заселение наугад",
    7: "Нет пересечений проживаний на одной койке",
}
MAX_LIST = 50


def _who(s: PStay) -> str:
    return f"{s.full_name} ({s.ext_id})"


def run_audit(pl: Planner, rows: list[dict] | None = None, since: date | None = None) -> dict:
    """rows — исходы строк плана: [{ext_id, full_name, status, bed_code, reason, out_of_profile, method, sheet}].
    since — проверять проживания, которые заканчиваются позже этой даты (None — все)."""
    v: dict[int, list] = defaultdict(list)

    def add(rule, who, bed, day, message):
        v[rule].append({"rule": rule, "who": who, "bed": bed, "date": day.isoformat() if day else None,
                        "message": message})

    stays = [s for s in pl.stays.values() if since is None or s.d2 > since]
    by_room = defaultdict(list)
    by_bed = defaultdict(list)
    by_person = defaultdict(list)
    for s in stays:
        bed = pl.beds.get(s.bed)
        if bed is None:
            add(7, _who(s), s.bed, s.d1, f"Койка {s.bed} не существует")
            continue
        by_room[bed.room].append(s)
        by_bed[s.bed].append(s)
        by_person[s.ext_id].append(s)
        # 1. лагерь работы
        if s.camp_id is not None and bed.camp_id != s.camp_id:
            add(1, _who(s), s.bed, s.d1, f"Койка в лагере «{pl.camps.get(bed.camp_id)}», "
                                         f"работает в «{pl.camps.get(s.camp_id)}»")
        # 4. женский этаж
        if s.gender == "Ж" and not bed.female_floor:
            add(4, _who(s), s.bed, s.d1, "Женщина поселена не на женском этаже П3")
        if s.gender != "Ж" and bed.female_floor:
            add(4, _who(s), s.bed, s.d1, "Мужчина поселён на женском этаже П3")
        # 5. ремонт
        rep = pl.on_repair(bed.room, s.d1, s.d2)
        if rep:
            add(5, _who(s), s.bed, max(s.d1, rep[0]), f"Комната {bed.room} на ремонте с {fmt(rep[0])}")
        # 3. чужой на закреплённой койке / «закреплённая» не по закреплению
        pins = pl.pins_by_bed.get(s.bed)
        if s.method == "pinned" and (not pins or s.ext_id not in pins):
            add(3, _who(s), s.bed, s.d1, "Способ «Закреплённая», но койка за человеком не закреплена")
        if pins and s.ext_id not in pins:
            add(3, _who(s), s.bed, s.d1, f"Койка закреплена за парой {', '.join(sorted(pins))}")
        # 6. автоматическое заселение вне профиля
        if s.out_of_profile and s.method != "manual":
            add(6, _who(s), s.bed, s.d1, "Назначение вне профиля корпуса без решения коменданта")

    # 2. смены по комнатам
    for room, lst in by_room.items():
        lst = [s for s in lst if s.shift]
        lst.sort(key=lambda s: s.d1)
        for i, a in enumerate(lst):
            for b in lst[i + 1:]:
                if b.d1 >= a.d2:
                    break
                if a.shift != b.shift and overlaps(a.d1, a.d2, b.d1, b.d2):
                    add(2, f"{_who(a)} — {a.shift.lower()}, {_who(b)} — {b.shift.lower()}", b.bed,
                        max(a.d1, b.d1), f"В комнате {room} одновременно живут дневная и ночная смены")
    # 7. пересечения на одной койке; 3. сменщики одновременно
    for bed, lst in by_bed.items():
        lst.sort(key=lambda s: s.d1)
        pins = set(pl.pins_by_bed.get(bed, ()))
        for i, a in enumerate(lst):
            for b in lst[i + 1:]:
                if b.d1 >= a.d2:
                    break
                day = max(a.d1, b.d1)
                if a.ext_id in pins and b.ext_id in pins and a.ext_id != b.ext_id:
                    add(3, f"{_who(a)} и {_who(b)}", bed, day, "Сменщики одновременно занимают общую койку")
                add(7, f"{_who(a)} и {_who(b)}", bed, day, f"Два проживания на койке {bed} пересекаются")
    # 7. один человек на двух койках одновременно
    for ext_id, lst in by_person.items():
        lst.sort(key=lambda s: s.d1)
        for i, a in enumerate(lst):
            for b in lst[i + 1:]:
                if b.d1 >= a.d2:
                    break
                add(7, _who(a), f"{a.bed}, {b.bed}", max(a.d1, b.d1), "У человека два проживания на одни даты")
    # 3. согласованность закрепления пары
    for ext_id, bed in pl.pin_of.items():
        p = pl.persons.get(ext_id) or {}
        partner = p.get("partner_ext_id")
        if partner and partner in pl.pin_of and pl.pin_of[partner] != bed:
            add(3, f"{p.get('full_name')} ({ext_id}) и сменщик {partner}", bed, None,
                f"Сменщики закреплены за разными койками: {bed} и {pl.pin_of[partner]}")
    # 6. у каждой строки есть исход; назначение — только допустимое
    for r in rows or ():
        st = r.get("status")
        who = f"{r.get('full_name') or ''} ({r.get('ext_id') or '—'})"
        if st not in ("assigned", "shortage", "clarify", "error"):
            add(6, who, r.get("bed_code"), None, "У строки заезда нет результата подбора")
        elif st == "assigned" and not r.get("bed_code"):
            add(6, who, None, None, "Назначение без койки")
        elif st in ("shortage", "clarify") and not r.get("reason"):
            add(6, who, None, None, "Нехватка без причины")
        if st == "assigned" and r.get("out_of_profile") and r.get("method") != "manual":
            add(6, who, r.get("bed_code"), None, "Автоматическое назначение вне профиля корпуса")

    checks = []
    for rule in range(1, 8):
        lst = v.get(rule, [])
        checks.append({"rule": rule, "title": TITLES[rule], "ok": not lst, "count": len(lst),
                       "violations": lst[:MAX_LIST]})
    return {"ok": all(c["ok"] for c in checks), "checks": checks,
            "total": sum(c["count"] for c in checks)}
