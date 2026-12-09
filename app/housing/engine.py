"""Ядро подбора коек — переиспользуемое (подбор по книге, ручной перенос, нехватка; во второй очереди —
план ремонта, «Что освободить», прогноз).

Planner.load(db) один раз читает состояние из БД в память; дальше все функции чистые и ничего не пишут:
- check(person, bed, d1, d2)            -> причина отказа или None (обязательные правила);
- candidates(person, d1, d2, include_out_of_profile)
- allocate(запросы, departures)          -> исходы; назначения добавляются в план «виртуально»;
- add_stay / remove_stay / truncate_stay — гипотетические изменения плана;
- diff()                                 -> что записать в БД (см. service.apply_plan).

Период — полуинтервал [d1, d2). Ремонт с d2=None — открытый.
"""
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from itertools import count

from sqlalchemy.orm import Session

from ..models import Bed, BedPin, Building, Camp, Person, Room, RoomRepair, Stay
from .profile import Profile, ProfileTable

FAR = date(9999, 12, 31)
METHOD_LABEL = {"pinned": "Закреплённая", "free": "Свободная", "manual": "Назначена вручную"}
SHIFT_GEN = {"Дневная": "дневная", "Ночная": "ночная"}


def overlaps(a1: date, a2: date | None, b1: date, b2: date | None) -> bool:
    return a1 < (b2 or FAR) and b1 < (a2 or FAR)


def natkey(code: str):
    return tuple(int(p) if p.isdigit() else p for p in re.split(r"(\d+)", code or ""))


def fmt(d: date | None) -> str:
    return d.strftime("%d.%m.%Y") if d else "—"


def plural(n: int, one: str, few: str, many: str) -> str:
    n100, n10 = n % 100, n % 10
    if 11 <= n100 <= 14:
        return many
    return one if n10 == 1 else few if 2 <= n10 <= 4 else many


def free_phrase(n: int) -> str:
    return f"{plural(n, 'свободна', 'свободны', 'свободно')} {n} {plural(n, 'койка', 'койки', 'коек')}"


def oop_phrase(n: int) -> str:
    """Оценка числа вариантов вне профиля на момент подбора (K03, R12): хранится в причине нехватки."""
    return (f"Вне профиля допустимо {n} {plural(n, 'вариант', 'варианта', 'вариантов')} — "
            f"только по решению коменданта")


@dataclass
class BedInfo:
    code: str
    room: str
    building: str
    camp_id: int
    female_floor: bool


@dataclass
class RoomInfo:
    code: str
    building: str
    camp_id: int
    floor: int
    capacity: int
    female_floor: bool
    beds: list = field(default_factory=list)
    repairs: list = field(default_factory=list)   # [(d1, d2|None)]


@dataclass
class PStay:
    """Проживание в плане. id — int для записей БД, «v1», «v2»… — для виртуальных."""
    id: object
    ext_id: str
    person_id: int | None
    kind: str
    full_name: str
    gender: str
    shift: str | None
    camp_id: int | None
    bed: str
    d1: date
    d2: date
    method: str = "free"
    out_of_profile: bool = False
    batch_id: int | None = None
    version: int = 1

    @property
    def virtual(self) -> bool:
        return not isinstance(self.id, int)


@dataclass
class Req:
    """Запрос на койку: человек и период. key — любая метка вызывающего (id строки, id брони)."""
    ext_id: str
    d1: date
    d2: date
    kind: str = "employee"
    full_name: str = ""
    gender: str = "М"
    camp_id: int | None = None
    shift: str | None = None
    department: str = ""
    position: str = ""
    category: str | None = None
    person_id: int | None = None
    key: object = None
    order: int = 0

    @property
    def priority(self) -> int:  # J03, R10: сотрудники (и сотрудницы) раньше гостей
        return 0 if self.kind == "employee" else 1


@dataclass
class Result:
    req: Req
    status: str                    # assigned | shortage | clarify
    bed: str | None = None
    method: str | None = None      # pinned | free | manual
    reason: str = ""
    out_of_profile: bool = False
    stay: PStay | None = None
    reused: bool = False           # проживание уже было учтено (K06, R14)
    profile: Profile | None = None


class Planner:
    def __init__(self):
        self.camps: dict[int, str] = {}
        self.buildings: dict[str, dict] = {}
        self.rooms: dict[str, RoomInfo] = {}
        self.beds: dict[str, BedInfo] = {}
        self.pins_by_bed: dict[str, list[str]] = defaultdict(list)
        self.pin_of: dict[str, str] = {}
        self.persons: dict[str, dict] = {}
        self.stays: dict[object, PStay] = {}
        self.by_bed: dict[str, list[PStay]] = defaultdict(list)
        self.by_person: dict[str, list[PStay]] = defaultdict(list)
        self.orig: dict[int, tuple] = {}           # id -> (bed, d1, d2) из БД
        self.removed: set[int] = set()
        self._vid = count(1)
        self.profiles: ProfileTable | None = None

    # ------------------------------------------------------------------ загрузка

    @classmethod
    def load(cls, db: Session) -> "Planner":
        p = cls()
        p.camps = {c.id: c.name for c in db.query(Camp)}
        p.buildings = {b.code: {"camp_id": b.camp_id, "purpose": b.purpose} for b in db.query(Building)}
        for r in db.query(Room):
            p.rooms[r.code] = RoomInfo(r.code, r.building_code, r.camp_id, r.floor, r.capacity, r.female_floor)
        for rr in db.query(RoomRepair).filter(RoomRepair.active.is_(True)):
            if rr.room_code in p.rooms:
                p.rooms[rr.room_code].repairs.append((rr.date_from, rr.date_to))
        for b in db.query(Bed):
            room = p.rooms[b.room_code]
            p.beds[b.code] = BedInfo(b.code, b.room_code, b.building_code, b.camp_id, room.female_floor)
            room.beds.append(b.code)
        for room in p.rooms.values():
            room.beds.sort(key=natkey)
        by_id = {}
        for x in db.query(Person):
            d = {"id": x.id, "ext_id": x.ext_id, "kind": x.kind, "full_name": x.full_name, "gender": x.gender,
                 "department": x.department, "position": x.position, "category": x.category, "camp_id": x.camp_id,
                 "shift": x.shift, "partner_ext_id": x.partner_ext_id, "profile_override": x.profile_override,
                 "source": x.source}
            p.persons[x.ext_id] = d
            by_id[x.id] = d
        for pin in db.query(BedPin):
            per = by_id.get(pin.person_id)
            if per:
                p.pins_by_bed[pin.bed_code].append(per["ext_id"])
                p.pin_of[per["ext_id"]] = pin.bed_code
        for s in db.query(Stay).filter(Stay.status == "active"):
            per = by_id.get(s.person_id) or {}
            ps = PStay(s.id, per.get("ext_id", ""), s.person_id, per.get("kind", "employee"), per.get("full_name", ""),
                       per.get("gender", "М"), per.get("shift"), per.get("camp_id"), s.bed_code, s.date_from,
                       s.date_to, s.method, bool(s.out_of_profile), s.batch_id, s.version or 1)
            p.orig[s.id] = (s.bed_code, s.date_from, s.date_to)
            p._index(ps)
        p._build_profiles()
        return p

    def _build_profiles(self):
        female_building = {}
        for room in self.rooms.values():
            if room.female_floor:
                female_building.setdefault(room.camp_id, room.building)
        pin_building = {e: self.beds[b].building for e, b in self.pin_of.items() if b in self.beds}
        self.profiles = ProfileTable(self.persons.values(), pin_building, female_building,
                                     {c: b["camp_id"] for c, b in self.buildings.items()})

    def _index(self, ps: PStay):
        self.stays[ps.id] = ps
        self.by_bed[ps.bed].append(ps)
        self.by_person[ps.ext_id].append(ps)

    # ------------------------------------------------------------------ гипотетические изменения

    def add_stay(self, req: Req, bed: str, d1: date | None = None, d2: date | None = None, method: str = "free",
                 out_of_profile: bool = False, batch_id: int | None = None) -> PStay:
        ps = PStay(f"v{next(self._vid)}", req.ext_id, req.person_id, req.kind, req.full_name, req.gender, req.shift,
                   req.camp_id, bed, d1 or req.d1, d2 or req.d2, method, out_of_profile, batch_id)
        self._index(ps)
        return ps

    def remove_stay(self, ps: PStay):
        self.stays.pop(ps.id, None)
        self.by_bed[ps.bed] = [s for s in self.by_bed[ps.bed] if s is not ps]
        self.by_person[ps.ext_id] = [s for s in self.by_person[ps.ext_id] if s is not ps]
        if not ps.virtual:
            self.removed.add(ps.id)

    def truncate_stay(self, ps: PStay, new_d2: date):
        """Закрыть проживание с даты new_d2 (койка свободна с этого дня). Пустой остаток — снять."""
        if new_d2 <= ps.d1:
            self.remove_stay(ps)
        elif new_d2 < ps.d2:
            ps.d2 = new_d2

    def diff(self) -> dict:
        """Изменения плана относительно БД: {created:[PStay], cancelled:[id], changed:[(id, new_d2)]}."""
        created = [s for s in self.stays.values() if s.virtual]
        changed = [(sid, self.stays[sid].d2) for sid, (_, _, d2) in self.orig.items()
                   if sid in self.stays and self.stays[sid].d2 != d2]
        return {"created": created, "cancelled": sorted(self.removed), "changed": changed}

    # ------------------------------------------------------------------ состояние

    def person(self, ext_id: str) -> dict | None:
        return self.persons.get(ext_id)

    def req_for(self, ext_id: str, d1: date, d2: date, **over) -> Req:
        """Запрос по человеку из справочника (для переноса и нехватки)."""
        p = self.persons[ext_id]
        r = Req(ext_id=ext_id, d1=d1, d2=d2, kind=p["kind"], full_name=p["full_name"], gender=p["gender"],
                camp_id=p["camp_id"], shift=p["shift"] if p["kind"] == "employee" else None,
                department=p["department"] or "", position=p["position"] or "", category=p["category"],
                person_id=p["id"])
        for k, v in over.items():
            setattr(r, k, v)
        return r

    def on_repair(self, room_code: str, d1: date, d2: date | None) -> tuple | None:
        for rd1, rd2 in self.rooms[room_code].repairs:
            if overlaps(d1, d2, rd1, rd2):
                return rd1, rd2
        return None

    def bed_occupants(self, bed: str, d1: date, d2: date | None, ignore=()) -> list[PStay]:
        return [s for s in self.by_bed.get(bed, ()) if s.id not in ignore and overlaps(d1, d2, s.d1, s.d2)]

    def room_occupants(self, room_code: str, d1: date, d2: date | None, ignore=()) -> list[PStay]:
        out = []
        for b in self.rooms[room_code].beds:
            out.extend(self.bed_occupants(b, d1, d2, ignore))
        return out

    def occupant_on(self, bed: str, day: date) -> PStay | None:
        for s in self.by_bed.get(bed, ()):
            if s.d1 <= day < s.d2:
                return s
        return None

    def room_shift(self, room_code: str, d1: date, d2: date, ignore=()) -> str | None:
        shifts = {s.shift for s in self.room_occupants(room_code, d1, d2, ignore) if s.shift}
        if not shifts:
            return None
        return shifts.pop() if len(shifts) == 1 else "смешанная"

    def free_in_room(self, room_code: str, d1: date, d2: date, ignore=()) -> int:
        if self.on_repair(room_code, d1, d2):
            return 0
        return sum(1 for b in self.rooms[room_code].beds if not self.bed_occupants(b, d1, d2, ignore))

    def own_ignore(self, req: Req, d1: date, d2: date) -> set:
        """Собственные проживания человека на этот период не мешают (они будут заменены)."""
        return {s.id for s in self.by_person.get(req.ext_id, ()) if overlaps(d1, d2, s.d1, s.d2)}

    def profile_of(self, req: Req) -> Profile:
        p = self.persons.get(req.ext_id) or {}
        return self.profiles.resolve(ext_id=req.ext_id, kind=req.kind, gender=req.gender, camp_id=req.camp_id,
                                     shift=req.shift, department=req.department, position=req.position,
                                     category=req.category or p.get("category"),
                                     override=p.get("profile_override"))

    def in_profile(self, prof: Profile | None, bed: BedInfo) -> bool:
        if prof is None or not prof.building:
            return False
        if prof.female:
            return bed.female_floor and bed.building == prof.building
        return bed.building == prof.building

    # ------------------------------------------------------------------ проверка одного назначения

    def check(self, person: Req, bed_code: str, d1: date | None = None, d2: date | None = None,
              ignore=None) -> str | None:
        """Обязательные правила (Приложение 2 + R06, R09). Профиль корпуса здесь НЕ проверяется (K10).
        -> текст причины отказа или None."""
        d1, d2 = d1 or person.d1, d2 or person.d2
        bed = self.beds.get(bed_code)
        if bed is None:
            return f"Койка {bed_code} не найдена"
        ign = set(ignore or ()) | self.own_ignore(person, d1, d2)
        if person.camp_id is not None and bed.camp_id != person.camp_id:
            who = "гость размещается" if person.kind == "guest" else "сотрудник работает"
            return (f"Койка {bed_code} в лагере «{self.camps.get(bed.camp_id, '')}», а {who} "
                    f"в лагере «{self.camps.get(person.camp_id, '')}»")
        rep = self.on_repair(bed.room, d1, d2)
        if rep:
            until = f" до {fmt(rep[1])}" if rep[1] else ""
            return f"Комната {bed.room} на ремонте{until}"
        if person.gender == "Ж" and not bed.female_floor:
            return "Женщин селят только на женский этаж П3"
        if person.gender != "Ж" and bed.female_floor:
            return "Женский этаж П3 — только для женщин"
        pins = self.pins_by_bed.get(bed_code)
        if pins and person.ext_id not in pins:
            return f"Койка {bed_code} закреплена за парой сменщиков {', '.join(sorted(pins))}"
        occ = self.bed_occupants(bed_code, d1, d2, ign)
        if occ:
            o = occ[0]
            return f"Койка {bed_code} занята: {o.full_name} ({o.ext_id}) с {fmt(o.d1)} по {fmt(o.d2)}"
        if person.shift:
            other = [s for s in self.room_occupants(bed.room, d1, d2, ign) if s.shift and s.shift != person.shift]
            if other:
                return f"В комнате {bed.room} живёт {SHIFT_GEN.get(other[0].shift, other[0].shift)} смена"
        return None

    # ------------------------------------------------------------------ варианты

    def candidates(self, person: Req, d1: date | None = None, d2: date | None = None,
                   include_out_of_profile: bool = False, ignore=None, limit: int | None = None) -> list[dict]:
        """Допустимые койки на весь период. Сначала профильные (R11), затем — если разрешено — вне профиля (N01).
        Внутри: своя закреплённая, комнаты с той же сменой (R13), затем по коду койки."""
        d1, d2 = d1 or person.d1, d2 or person.d2
        prof = self.profile_of(person)
        ign = set(ignore or ()) | self.own_ignore(person, d1, d2)
        own_pin = self.pin_of.get(person.ext_id)
        out = []
        for code, bed in self.beds.items():
            if person.camp_id is not None and bed.camp_id != person.camp_id:
                continue
            inp = self.in_profile(prof, bed) or code == own_pin
            if not inp and not include_out_of_profile:
                continue
            if self.check(person, code, d1, d2, ign) is not None:
                continue
            occ = self.room_occupants(bed.room, d1, d2, ign)
            same = person.shift and any(s.shift == person.shift for s in occ)
            out.append({"bed_code": code, "room_code": bed.room, "building": bed.building,
                        "out_of_profile": not inp, "pinned": code == own_pin,
                        "room_shift": self.room_shift(bed.room, d1, d2, ign),
                        "free_in_room": self.free_in_room(bed.room, d1, d2, ign),
                        "_key": (not inp, code != own_pin, 0 if (same or (not person.shift and occ)) else 1,
                                 natkey(code))})
        out.sort(key=lambda x: x["_key"])
        for x in out:
            x.pop("_key")
        return out[:limit] if limit else out

    # ------------------------------------------------------------------ причина нехватки (K03)

    def shortage_reason(self, person: Req, prof: Profile, d1: date | None = None, d2: date | None = None,
                        ignore=None) -> str:
        d1, d2 = d1 or person.d1, d2 or person.d2
        ign = set(ignore or ()) | self.own_ignore(person, d1, d2)
        where = f"На женском этаже {prof.building}" if prof.female else f"В {prof.building}"
        scope = [b for b in self.beds.values() if self.in_profile(prof, b)
                 and (person.camp_id is None or b.camp_id == person.camp_id)]
        if not scope:
            return f"{where} нет коек в лагере работы"
        free = [b for b in scope if not self.on_repair(b.room, d1, d2) and not self.bed_occupants(b.code, d1, d2, ign)]
        period = f"{fmt(d1)}–{fmt(d2)}"
        if not free:
            part = sum(1 for b in scope if not self.on_repair(b.room, d1, _next(d1))
                       and not self.bed_occupants(b.code, d1, _next(d1), ign))
            tail = f" (в день заезда свободно: {part})" if part else ""
            return f"{where} нет коек, свободных на весь срок {period}{tail}"
        kinds = Counter()
        for b in free:
            r = self.check(person, b.code, d1, d2, ign) or ""
            if r.startswith("В комнате"):
                kinds["shift:" + r.split(" живёт ")[1]] += 1
            elif "закреплена за парой" in r:
                kinds["pin"] += 1
            else:
                kinds["other:" + r] += 1
        n = len(free)
        head = f"{where} {free_phrase(n)}"

        def phrase(k: str, m: int) -> str:
            if k.startswith("shift:"):
                return f"в комнате живёт {k[6:]}" if m == 1 else f"в комнатах живёт {k[6:]}"
            if k == "pin":
                return "она закреплена за другой парой сменщиков" if m == 1 else \
                    "они закреплены за другими парами сменщиков"
            return k[6:]
        if len(kinds) == 1:
            k = next(iter(kinds))
            return f"{head}, но {phrase(k, n)}"
        parts = [f"{m} — {phrase(k, m).replace('она ', '').replace('они ', '')}" for k, m in kinds.most_common()]
        return f"{head}, но: " + "; ".join(parts)

    # ------------------------------------------------------------------ выезды (R07)

    def find_stay(self, ext_id: str, dep_date: date, arr_date: date | None = None) -> PStay | None:
        """Проживание, которое заканчивается датой выезда (X18): d1 < dep_date <= d2."""
        cands = [s for s in self.by_person.get(ext_id, ()) if s.d1 < dep_date <= s.d2]
        if not cands:
            return None
        if arr_date:
            exact = [s for s in cands if s.d1 == arr_date]
            if exact:
                return exact[0]
        return max(cands, key=lambda s: s.d1)

    def apply_departure(self, ext_id: str, dep_date: date, arr_date: date | None = None) -> PStay | None:
        """С даты выезда прежняя койка свободна от этого проживания (R07)."""
        s = self.find_stay(ext_id, dep_date, arr_date)
        if s:
            self.truncate_stay(s, dep_date)
        return s

    # ------------------------------------------------------------------ подбор (R08 → R11/R13 → R12)

    def _supersede_own(self, req: Req, keep: PStay | None = None):
        for s in list(self.by_person.get(req.ext_id, ())):
            if s is keep or not overlaps(req.d1, req.d2, s.d1, s.d2):
                continue
            if s.d1 < req.d1:
                self.truncate_stay(s, req.d1)
            else:
                self.remove_stay(s)

    def _assign(self, req: Req, bed: str, method: str, out_of_profile: bool, batch_id) -> PStay:
        self._supersede_own(req)
        return self.add_stay(req, bed, method=method, out_of_profile=out_of_profile, batch_id=batch_id)

    def allocate(self, reqs: list[Req], departures: list[tuple] = (), batch_id: int | None = None) -> list[Result]:
        """departures: [(ext_id, dep_date, arr_date|None)] — применяются первыми (R07).
        Порядок: уже учтённое проживание (K06, R14) и закреплённая койка (R08) для всех; затем свободные
        незакреплённые койки профильного корпуса (R11, R13): сотрудники раньше гостей (J03, R10).
        Вне профиля автоматически не селим (R12, N03)."""
        for ext_id, dep, arr in departures:
            self.apply_departure(ext_id, dep, arr)
        order = sorted(range(len(reqs)), key=lambda i: (reqs[i].priority, reqs[i].order, i))
        res: dict[int, Result] = {}
        pin_note: dict[int, str] = {}
        for i in order:  # фаза 1
            r = reqs[i]
            prof = self.profile_of(r)
            own = [s for s in self.by_person.get(r.ext_id, ()) if s.d1 == r.d1 and s.d2 == r.d2]
            if own and self.check(r, own[0].bed) is None:
                s = own[0]
                self._supersede_own(r, keep=s)
                res[i] = Result(r, "assigned", s.bed, s.method, "Проживание на этот период уже учтено",
                                s.out_of_profile, s, True, prof)
                continue
            pin = self.pin_of.get(r.ext_id)
            if pin:
                why = self.check(r, pin)
                if why is None:
                    s = self._assign(r, pin, "pinned", False, batch_id)
                    res[i] = Result(r, "assigned", pin, "pinned", "", False, s, False, prof)
                else:
                    pin_note[i] = f"Закреплённая койка {pin} недоступна: {why}"
        for i in order:  # фаза 2
            if i in res:
                continue
            r = reqs[i]
            prof = self.profile_of(r)
            note = pin_note.get(i, "")
            if prof.status == "no_female_floor":
                res[i] = Result(r, "shortage", reason=_join(note, "В лагере работы нет женского этажа"), profile=prof)
                continue
            if prof.status == "clarify":
                res[i] = Result(r, "clarify", reason=_join(note, prof.reason), profile=prof)
                continue
            cands = [c for c in self.candidates(r) if not c["out_of_profile"]]
            if cands:
                c = cands[0]
                s = self._assign(r, c["bed_code"], "free", False, batch_id)
                res[i] = Result(r, "assigned", c["bed_code"], "free", note, False, s, False, prof)
                continue
            reason = self.shortage_reason(r, prof)
            alt = len(self.candidates(r, include_out_of_profile=True))
            if alt:
                reason += f". {oop_phrase(alt)}"
            res[i] = Result(r, "shortage", reason=_join(note, reason), profile=prof)
        return [res[i] for i in range(len(reqs))]

    # ------------------------------------------------------------------ свободные места (K07, K13)

    def free_on(self, day: date) -> dict[str, dict]:
        """room_code -> {free, total, on_repair} на дату."""
        out = {}
        for code, room in self.rooms.items():
            rep = self.on_repair(code, day, _next(day)) is not None
            total = 0 if rep else len(room.beds)
            free = 0 if rep else sum(1 for b in room.beds if self.occupant_on(b, day) is None)
            out[code] = {"free": free, "total": total, "on_repair": rep}
        return out


def _next(d: date) -> date:
    from datetime import timedelta
    return d + timedelta(days=1)


def _join(a: str, b: str) -> str:
    return f"{a}. {b}" if a and b else (a or b)
