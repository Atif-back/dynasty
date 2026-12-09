"""Подсказка «Что освободить» (N05–N07). Ничего не пишет в БД.

Вход: открытые записи нехватки (Shortage). Выход: наименьшее найденное число дополнительных занятых коек,
которые надо высвободить, и конкретный проверенный вариант: кому какая койка и кто из жильцов куда переселяется.

Модель поиска (честные границы):
1. Уровень 0 — люди из списка размещаются на свободные койки (в т. ч. вне профиля) с соблюдением обязательных
   правил Planner.check (лагерь, смена в комнате, женский этаж, даты, ремонт, закрепление за парой). Поиск
   с возвратом, порядок «самый ограниченный — первым», равноценные койки одной комнаты не перебираются дважды.
2. Уровень k = 1, 2, … MAX_K — перебираются наборы из k занятых коек, пригодных хотя бы одному человеку из
   списка. Жильцы этих коек (на оставшийся срок: с max(заезд, сегодня)) переселяются на свободные койки или
   на другие освобождаемые койки набора; пары, которые этого не дают, отсекаются оценкой «паросочетание по
   дням» (необходимое условие, без учёта смен). Считаются разные занятые койки.
3. Ограничения: MAX_K, время и число узлов. Если предел достигнут — ответ «не найдено в пределах k», минимум
   не объявляется доказанным. Цепочки через койки, непригодные никому из списка (переселить жильца на
   занятую койку другого лагеря/этажа, освободив её третьим переселением), не рассматриваются.
4. Глобальная проверка невозможности: все жильцы незакреплённых коек лагеря считаются переселяемыми (с правом
   вернуться на свою койку); если даже так по какому-то дню людей больше, чем коек, — плана нет при любом
   числе переселений (N07, доказано).
Итоговый вариант проверяется применением к свежему Planner.load: каждое действие — через check(), затем
аудит (run_audit) не должен дать новых нарушений.
"""
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from itertools import combinations

from sqlalchemy.orm import Session

from .. import config
from ..models import Shortage
from .audit import run_audit
from .engine import Planner, PStay, Req, fmt, natkey, overlaps, plural

MAX_K = 3
TIME_LIMIT = 4.0          # секунд на весь поиск
NODE_LIMIT = 20000        # узлов поиска с возвратом на один набор
OOP_LABEL = "Вне профиля"
MIN_PROVEN, MIN_NOT_PROVEN = "Минимум доказан", "Минимум не доказан"     # N05, стр. 7 ТЗ второго дня
SHIFT_LABEL = {"Дневная": "дневная смена", "Ночная": "ночная смена"}


class Budget(Exception):
    """Исчерпан лимит времени или узлов."""


@dataclass(eq=False)
class Mover:
    kind: str                    # request | resident
    req: Req
    d1: date
    d2: date
    static: list                 # койки, допустимые без учёта занятости и смен (лагерь, этаж, пара, ремонт)
    shortage_id: int | None = None
    stay: PStay | None = None    # исходное проживание переселяемого жильца
    orig_bed: str | None = None


def _iso(d):
    return d.isoformat() if d else None


def beds_phrase(n: int) -> str:
    return f"{n} {plural(n, 'койку', 'койки', 'коек')}"


def _secs(t: float) -> str:
    n = int(t) if float(t).is_integer() else None
    if n is None:
        return f"{str(round(t, 1)).replace('.', ',')} с"
    return f"{n} с"


def places_phrase(n: int) -> str:
    return f"{n} {plural(n, 'места', 'мест', 'мест')}"


# =========================================================================== примитивы над Planner


def static_beds(pl: Planner, req: Req, d1: date, d2: date, exclude: str | None = None) -> list[str]:
    """Койки, которые человек может занять при пустой комнате: лагерь, женский этаж, закрепление, ремонт.
    Порядок: своя закреплённая, профильные, по коду."""
    out = []
    female = req.gender == "Ж"
    for code, b in pl.beds.items():
        if code == exclude:
            continue
        if req.camp_id is not None and b.camp_id != req.camp_id:
            continue
        if female != b.female_floor:
            continue
        pins = pl.pins_by_bed.get(code)
        if pins and req.ext_id not in pins:
            continue
        if pl.on_repair(b.room, d1, d2):
            continue
        out.append(code)
    prof = pl.profile_of(req)
    own = pl.pin_of.get(req.ext_id)
    out.sort(key=lambda c: (c != own, not pl.in_profile(prof, pl.beds[c]), natkey(c)))
    return out


def _detach(pl: Planner, ps: PStay):
    pl.stays.pop(ps.id, None)
    pl.by_bed[ps.bed] = [s for s in pl.by_bed[ps.bed] if s is not ps]
    pl.by_person[ps.ext_id] = [s for s in pl.by_person[ps.ext_id] if s is not ps]


def _attach(pl: Planner, ps: PStay):
    pl.stays[ps.id] = ps
    pl.by_bed[ps.bed].append(ps)
    pl.by_person[ps.ext_id].append(ps)


def displace(pl: Planner, stays: list[PStay], today: date) -> list:
    """Освободить койки: проживание жильца закрывается с max(заезд, сегодня). -> undo."""
    undo = []
    for ps in stays:
        start = max(ps.d1, today)
        undo.append((ps, ps.d2, start <= ps.d1))
        if start <= ps.d1:
            _detach(pl, ps)
        else:
            ps.d2 = start
    return undo


def restore(pl: Planner, undo: list):
    for ps, d2, detached in reversed(undo):
        if detached:
            _attach(pl, ps)
        else:
            ps.d2 = d2


def resident_req(pl: Planner, ps: PStay, start: date) -> Req:
    if ps.ext_id in pl.persons:
        return pl.req_for(ps.ext_id, start, ps.d2)
    return Req(ext_id=ps.ext_id, d1=start, d2=ps.d2, kind=ps.kind, full_name=ps.full_name, gender=ps.gender,
               camp_id=ps.camp_id, shift=ps.shift, person_id=ps.person_id)


def _matching(adj: list[list[str]]) -> int:
    """Максимальное паросочетание (Кун): adj[i] — допустимые койки i-го."""
    owner: dict[str, int] = {}

    def try_(i, seen):
        for b in adj[i]:
            if b in seen:
                continue
            seen.add(b)
            if b not in owner or try_(owner[b], seen):
                owner[b] = i
                return True
        return False
    return sum(1 for i in range(len(adj)) if try_(i, set()))


def relaxed_gap(pl: Planner, movers: list[Mover], extra_ok: dict | None = None) -> int:
    """Необходимое условие: в каждый день заезда кого-то из movers всем присутствующим хватает разных коек
    (без учёта смен в комнате). -> наибольшая нехватка по дням (0 — условие выполнено).
    extra_ok: mover -> койка, которую он может занять несмотря на занятость (своя, в глобальной проверке)."""
    worst = 0
    for d in sorted({m.d1 for m in movers}):
        present = [m for m in movers if m.d1 <= d < m.d2]
        adj = []
        for m in present:
            own = (extra_ok or {}).get(m)
            adj.append([b for b in m.static if b == own or pl.occupant_on(b, d) is None])
        worst = max(worst, len(present) - _matching(adj))
    return worst


class Search:
    def __init__(self, pl: Planner, deadline: float, node_limit: int = NODE_LIMIT):
        self.pl, self.deadline, self.node_limit = pl, deadline, node_limit
        self.nodes = 0

    def cands(self, m: Mover, w1: date, w2: date) -> list[str]:
        pl, out, seen = self.pl, [], set()
        for bed in m.static:
            if pl.check(m.req, bed, m.d1, m.d2) is not None:
                continue
            occ = tuple(sorted((s.d1, s.d2, s.shift or "") for s in pl.bed_occupants(bed, w1, w2)))
            sig = (pl.beds[bed].room, occ, tuple(sorted(pl.pins_by_bed.get(bed, ()))))
            if sig in seen:      # равноценная койка той же комнаты уже в списке
                continue
            seen.add(sig)
            out.append(bed)
        return out

    def solve(self, movers: list[Mover]) -> dict | None:
        """Поиск с возвратом. -> {mover: bed} или None. Budget — если лимит исчерпан."""
        self.nodes = 0
        w1, w2 = min(m.d1 for m in movers), max(m.d2 for m in movers)
        assign: dict[Mover, tuple] = {}

        def rec() -> bool:
            self.nodes += 1
            if self.nodes > self.node_limit or time.monotonic() > self.deadline:
                raise Budget()
            rest = [m for m in movers if m not in assign]
            if not rest:
                return True
            best = None
            for m in rest:
                c = self.cands(m, w1, w2)
                if not c:
                    return False
                if best is None or len(c) < len(best[1]):
                    best = (m, c)
                    if len(c) == 1:
                        break
            m, c = best
            for bed in c:
                ps = self.pl.add_stay(m.req, bed, m.d1, m.d2, method="manual")
                assign[m] = (bed, ps)
                if rec():
                    return True
                self.pl.remove_stay(ps)
                del assign[m]
            return False
        try:
            found = rec()
            return {m: bed for m, (bed, _) in assign.items()} if found else None
        finally:
            for _, ps in assign.values():
                self.pl.remove_stay(ps)

    def greedy(self, movers: list[Mover]) -> list[Mover]:
        """Жадное размещение без переселений: кого не удалось разместить (для дефицита N07)."""
        w1, w2 = min(m.d1 for m in movers), max(m.d2 for m in movers)
        placed, left, rest = [], [], list(movers)
        try:
            while rest:
                best = None
                for m in rest:
                    c = self.cands(m, w1, w2)
                    if best is None or len(c) < len(best[1]):
                        best = (m, c)
                m, c = best
                rest.remove(m)
                if c:
                    placed.append(self.pl.add_stay(m.req, c[0], m.d1, m.d2, method="manual"))
                else:
                    left.append(m)
        finally:
            for ps in placed:
                self.pl.remove_stay(ps)
        return left


# =========================================================================== решение по одному лагерю


def solve_camp(pl: Planner, reqs: list[Mover], today: date, deadline: float, max_k: int) -> dict:
    """-> {status: ok|infeasible|not_found, k, assign, displaced:{bed: [PStay]}, residents:[Mover],
           minimum_proven, levels, lower_bound}"""
    search = Search(pl, deadline)
    levels = []
    req_ext = {m.req.ext_id for m in reqs}

    # уровень 0
    lvl = {"k": 0, "sets_total": 1, "sets_checked": 1, "exhaustive": True}
    levels.append(lvl)
    sol = None
    if relaxed_gap(pl, reqs) == 0:
        try:
            sol = search.solve(reqs)
        except Budget:
            lvl["exhaustive"] = False
    if sol is not None:
        return {"status": "ok", "k": 0, "assign": sol, "displaced": {}, "residents": [], "minimum_proven": True,
                "levels": levels, "lower_bound": 0}

    # койки, которые имеет смысл освобождать
    F = []
    for code in pl.beds:
        users = [m for m in reqs if code in m.static_set]
        if not users:
            continue
        w1, w2 = min(m.d1 for m in users), max(m.d2 for m in users)
        disp = [s for s in pl.by_bed.get(code, ()) if not s.virtual and s.d2 > today and overlaps(w1, w2, s.d1, s.d2)]
        if not disp or any(s.ext_id in req_ext for s in disp):
            continue
        F.append((code, disp, len(users)))
    F.sort(key=lambda x: (-x[2], len(x[1]), natkey(x[0])))

    # переселяемые жильцы: кэш по id проживания
    res_cache: dict[object, Mover] = {}

    def resident(ps: PStay) -> Mover:
        if ps.id not in res_cache:
            start = max(ps.d1, today)
            rq = resident_req(pl, ps, start)
            m = Mover("resident", rq, start, ps.d2, static_beds(pl, rq, start, ps.d2, exclude=ps.bed),
                      stay=ps, orig_bed=ps.bed)
            m.static_set = set(m.static)
            res_cache[ps.id] = m
        return res_cache[ps.id]

    # глобальная проверка: все жильцы незакреплённых коек лагеря переселяемы (и могут вернуться на свою)
    camp_ids = {m.req.camp_id for m in reqs}
    w1, w2 = min(m.d1 for m in reqs), max(m.d2 for m in reqs)
    all_stays = [s for code, b in pl.beds.items() if (None in camp_ids or b.camp_id in camp_ids)
                 and not pl.pins_by_bed.get(code)
                 for s in pl.by_bed.get(code, ()) if not s.virtual and s.d2 > today and overlaps(w1, w2, s.d1, s.d2)
                 and s.ext_id not in req_ext]
    undo = displace(pl, all_stays, today)
    try:
        gmovers, own = list(reqs), {}
        for s in all_stays:
            m = resident(s)
            gm = Mover("resident", m.req, m.d1, m.d2, m.static + [s.bed], stay=s, orig_bed=s.bed)
            own[gm] = s.bed
            gmovers.append(gm)
        lower = relaxed_gap(pl, gmovers, own)
    finally:
        restore(pl, undo)
    if lower > 0:
        levels.append({"k": "любое", "sets_total": 0, "sets_checked": 0, "exhaustive": True,
                       "note": f"даже при переселении всех жильцов незакреплённых коек не хватает "
                               f"{places_phrase(lower)} в один из дней"})
        return {"status": "infeasible", "k": None, "assign": None, "displaced": {}, "residents": [],
                "minimum_proven": True, "levels": levels, "lower_bound": lower}

    all_exhaustive = lvl["exhaustive"]
    for k in range(1, max_k + 1):
        if k > len(F):
            break
        lvl = {"k": k, "sets_total": _comb(len(F), k), "sets_checked": 0, "exhaustive": True}
        levels.append(lvl)
        for subset in combinations(F, k):
            if time.monotonic() > deadline:
                lvl["exhaustive"] = False
                break
            lvl["sets_checked"] += 1
            stays = [s for _, disp, _ in subset for s in disp]
            undo = displace(pl, stays, today)
            try:
                movers = list(reqs) + [resident(s) for s in stays]
                if relaxed_gap(pl, movers):
                    continue
                try:
                    sol = search.solve(movers)
                except Budget:
                    lvl["exhaustive"] = False
                    sol = None
            finally:
                restore(pl, undo)
            if sol is not None:
                return {"status": "ok", "k": k, "assign": sol,
                        "displaced": {code: disp for code, disp, _ in subset},
                        "residents": [resident(s) for s in stays],
                        "minimum_proven": all_exhaustive, "levels": levels, "lower_bound": 0}
        all_exhaustive = all_exhaustive and lvl["exhaustive"]
    proven = all_exhaustive and len(F) <= max_k
    return {"status": "infeasible" if proven else "not_found", "k": None, "assign": None, "displaced": {},
            "residents": [], "minimum_proven": proven, "levels": levels, "lower_bound": 0, "freeable": len(F)}


def _comb(n: int, k: int) -> int:
    from math import comb
    return comb(n, k)


# =========================================================================== проверка гипотетическим применением


def _audit_keys(a: dict) -> set:
    return {(v["rule"], v["who"], v["bed"], v["date"]) for c in a["checks"] for v in c["violations"]}


def verify(pl: Planner, today: date, moves: list[dict], placements: list[dict]) -> dict:
    """Применить вариант к свежему плану (в памяти): переселения по порядку, затем назначения.
    Каждое действие — через check(); затем аудит не должен дать новых нарушений."""
    before = _audit_keys(run_audit(pl, since=today))
    problems, checks, failed = [], 0, 0
    for mv in moves:
        ps = pl.stays.get(mv["stay_id"])
        if ps is None:
            problems.append(f"Проживание {mv['stay_id']} не найдено")
            continue
        start = max(ps.d1, today)
        rq = resident_req(pl, ps, start)
        why = pl.check(rq, mv["to_bed"], start, ps.d2)
        checks += 1
        if why:
            failed += 1
            problems.append(f"{mv['full_name']}: {why}")
            continue
        d2 = ps.d2
        pl.truncate_stay(ps, start)
        pl.add_stay(rq, mv["to_bed"], start, d2, method="manual")
    for p in placements:
        rq = pl.req_for(p["ext_id"], date.fromisoformat(p["date_from"]), date.fromisoformat(p["date_to"]))
        why = pl.check(rq, p["bed_code"])
        checks += 1
        if why:
            failed += 1
            problems.append(f"{p['full_name']}: {why}")
            continue
        pl._supersede_own(rq)
        pl.add_stay(rq, p["bed_code"], method="manual")
    # пересечения на койках (правило 7) — явно, помимо аудита
    for bed, lst in pl.by_bed.items():
        lst = sorted((s for s in lst if s.d2 > today), key=lambda s: s.d1)
        for a, b in zip(lst, lst[1:]):
            if overlaps(a.d1, a.d2, b.d1, b.d2):
                problems.append(f"Пересечение на койке {bed}: {a.full_name} и {b.full_name}")
    after = run_audit(pl, since=today)
    new = [v for c in after["checks"] for v in c["violations"]
           if (v["rule"], v["who"], v["bed"], v["date"]) not in before]
    problems += [f"Правило {v['rule']}: {v['who']} {v['bed']} {v['date']} — {v['message']}" for v in new]
    return {"ok": not problems, "checks_passed": checks - failed,
            "actions": len(moves) + len(placements), "problems": problems,
            "audit_ok_after": after["ok"], "new_violations": len(new)}


def _order_moves(moves: list[dict]) -> list[dict] | None:
    """Порядок переселений: на освобождаемую койку — только после того, как её жилец уехал."""
    pending, done, out = list(moves), set(), []
    from_beds = defaultdict(int)
    for m in moves:
        from_beds[m["from_bed"]] += 1
    while pending:
        nxt = next((m for m in pending if from_beds[m["to_bed"]] == 0), None)
        if nxt is None:
            return None
        pending.remove(nxt)
        from_beds[nxt["from_bed"]] -= 1
        out.append(nxt)
    return out


# =========================================================================== сценарий


def _who(pl: Planner, req: Req) -> str:
    if req.kind == "guest":
        return "гости" + (" (женщины)" if req.gender == "Ж" else "")
    s = SHIFT_LABEL.get(req.shift or "", "смена не указана")
    return s + (" (женщины)" if req.gender == "Ж" else "")


def advise(s: Session, shortage_ids: list[int] | None = None, max_k: int = MAX_K,
           time_limit: float = TIME_LIMIT, today: date | None = None) -> dict:
    t0 = time.monotonic()
    today = today or config.today()
    q = s.query(Shortage)
    if shortage_ids:
        rows = q.filter(Shortage.id.in_(shortage_ids)).all()
        missing = set(shortage_ids) - {r.id for r in rows}
        if missing:
            from .service import ApiError
            raise ApiError(404, f"Запись о нехватке не найдена: {', '.join(map(str, sorted(missing)))}")
        closed = [r.id for r in rows if r.status != "open"]
        if closed:
            from .service import ApiError
            raise ApiError(409, "Запись о нехватке уже закрыта: " + ", ".join(map(str, closed)))
    else:
        rows = q.filter(Shortage.status == "open").all()
    rows.sort(key=lambda r: (r.date_from, r.id))

    pl = Planner.load(s)
    reqs, seen = [], set()
    for sh in rows:
        key = (sh.person_id, sh.date_from, sh.date_to)
        if key in seen:
            continue
        seen.add(key)
        ext = sh.person.ext_id
        rq = pl.req_for(ext, sh.date_from, sh.date_to)
        m = Mover("request", rq, sh.date_from, sh.date_to, static_beds(pl, rq, sh.date_from, sh.date_to),
                  shortage_id=sh.id)
        m.static_set = set(m.static)
        reqs.append(m)

    req_json = [{"shortage_id": m.shortage_id, "ext_id": m.req.ext_id, "full_name": m.req.full_name,
                 "kind": m.req.kind, "camp": pl.camps.get(m.req.camp_id), "shift": m.req.shift,
                 "date_from": _iso(m.d1), "date_to": _iso(m.d2)} for m in reqs]
    base = {"today": _iso(today), "requests": req_json, "placements": [], "moves": [], "freed_beds": [],
            "deficit": [], "max_k": max_k}
    if not reqs:
        return {**base, "status": "ok", "beds_to_free": 0, "minimum_proven": True, "minimum_label": MIN_PROVEN,
                "time_limit": time_limit,
                "message": "Список нехватки пуст: освобождать ничего не нужно", "verified": True,
                "verification": None, "camps": [], "elapsed_ms": int((time.monotonic() - t0) * 1000)}

    deadline = t0 + time_limit
    by_camp = defaultdict(list)
    for m in reqs:
        by_camp[m.req.camp_id].append(m)

    camps_out, placements, moves, freed, deficit = [], [], [], [], []
    total_k, statuses, proven_all = 0, [], True
    for camp_id in sorted(by_camp, key=lambda c: (c is None, c)):
        cr = by_camp[camp_id]
        res = solve_camp(pl, cr, today, deadline, max_k)
        statuses.append(res["status"])
        cj = {"camp": pl.camps.get(camp_id), "camp_id": camp_id, "requests": len(cr), "status": res["status"],
              "beds_to_free": res["k"], "minimum_proven": res["minimum_proven"], "levels": res["levels"]}
        camps_out.append(cj)
        if res["status"] == "ok":
            total_k += res["k"]
            proven_all = proven_all and res["minimum_proven"]
            freed_set = set(res["displaced"])
            for m, bed in res["assign"].items():
                b = pl.beds[bed]
                prof = pl.profile_of(m.req)
                oop = not (pl.in_profile(prof, b) or pl.pin_of.get(m.req.ext_id) == bed)
                item = {"ext_id": m.req.ext_id, "full_name": m.req.full_name, "bed_code": bed, "room_code": b.room,
                        "building": b.building, "camp": pl.camps.get(b.camp_id), "date_from": _iso(m.d1),
                        "date_to": _iso(m.d2), "out_of_profile": oop, "out_of_profile_label": OOP_LABEL if oop else "",
                        "profile_unknown": prof.status != "ok", "freed_bed": bed in freed_set}
                if m.kind == "request":
                    placements.append({"shortage_id": m.shortage_id, **item})
                else:
                    moves.append({"stay_id": m.stay.id, **item, "from_bed": m.orig_bed,
                                  "from_room": pl.beds[m.orig_bed].room, "to_bed": bed})
            for code, disp in res["displaced"].items():
                b = pl.beds[code]
                freed.append({"bed_code": code, "room_code": b.room, "building": b.building,
                              "camp": pl.camps.get(b.camp_id),
                              "residents": [{"stay_id": x.id, "ext_id": x.ext_id, "full_name": x.full_name,
                                             "date_from": _iso(max(x.d1, today)), "date_to": _iso(x.d2)}
                                            for x in disp]})
        else:
            proven_all = proven_all and res["minimum_proven"]
            left = Search(pl, time.monotonic() + 1.0).greedy(cr)
            groups = defaultdict(list)
            for m in left:
                groups[(m.req.camp_id, _who(pl, m.req))].append(m)
            for (cid, who), ms in sorted(groups.items(), key=lambda x: (str(x[0][0]), x[0][1])):
                d1, d2 = min(m.d1 for m in ms), max(m.d2 for m in ms)
                n = len(ms)
                deficit.append({"camp": pl.camps.get(cid), "camp_id": cid, "group": who, "date_from": _iso(d1),
                                "date_to": _iso(d2), "count": n,
                                "people": [{"shortage_id": m.shortage_id, "ext_id": m.req.ext_id,
                                            "full_name": m.req.full_name} for m in ms],
                                "text": f"{pl.camps.get(cid) or 'Лагерь не указан'} · {who} · {fmt(d1)}–{fmt(d2)} · "
                                        f"не хватает {places_phrase(n)}"})
            cj["deficit_without_moves"] = len(left)
            cj["deficit_lower_bound"] = res["lower_bound"]

    moves.sort(key=lambda x: natkey(x["from_bed"]))
    ordered = _order_moves(moves)
    verification = None
    all_ok = all(st == "ok" for st in statuses)
    if ordered is None:
        verification = {"ok": False, "problems": ["Переселения образуют цикл: нет порядка выполнения"]}
    else:
        moves = ordered
        verification = verify(Planner.load(s), today, moves, placements)
    verified = bool(verification and verification["ok"])

    if all_ok:
        status = "ok"
        if total_k == 0:
            msg = "Освобождать ничего не нужно: все размещаются на свободные койки"
            if any(p["out_of_profile"] for p in placements):
                msg += " (часть — вне профиля, по решению коменданта)"
        else:
            msg = f"Освободить {beds_phrase(total_k)}"
            if not proven_all:
                msg += " (найденный вариант; меньшего не найдено, но перебор прерван по времени)"
    elif "not_found" in statuses and "infeasible" not in statuses:
        status = "not_found"   # N08
        msg = (f"В пределах перебора план не найден (до {max_k} "
               f"{plural(max_k, 'освобождаемой койки', 'освобождаемых коек', 'освобождаемых коек')} на лагерь, "
               f"бюджет {_secs(time_limit)}). Это не доказывает, что плана нет: можно ли разместить всех, "
               f"не установлено")
    else:
        status = "infeasible"
        msg = "Текущими переселениями разместить всех нельзя"
    if status != "ok":
        placements, moves, freed = [], [], []
        verified, verification = False, None
    minimum_proven = proven_all if status == "ok" else (status == "infeasible" and proven_all)
    # N05: «Минимум доказан» — только если все меньшие варианты в модели поиска проверены полностью
    if status == "ok":
        minimum_label = MIN_PROVEN if minimum_proven else MIN_NOT_PROVEN
    elif status == "infeasible":
        minimum_label = "Невозможность доказана" if minimum_proven else "Невозможность не доказана"
    else:
        minimum_label = MIN_NOT_PROVEN
    return {**base, "status": status, "beds_to_free": total_k if status == "ok" else None,
            "minimum_proven": minimum_proven, "minimum_label": minimum_label, "time_limit": time_limit,
            "message": msg, "placements": placements, "moves": moves, "freed_beds": freed, "deficit": deficit,
            "verified": verified, "verification": verification, "camps": camps_out,
            "how_to_apply": ("Сначала выполнить переселения (POST /api/housing/stays/{stay_id}/move "
                             "{bed_code: to_bed, date_from}), затем назначения "
                             "(POST /api/housing/shortages/{shortage_id}/assign {bed_code}) — в указанном порядке")
            if status == "ok" else None,
            "elapsed_ms": int((time.monotonic() - t0) * 1000)}
