"""Профиль корпуса (раздел «Профиль корпуса» в docs/CONTRACT.md, B01–B11).

Таблица выводится из справочника, а не зашивается в код:
1. категория новичка — по паре (подразделение, должность) справочника;
2. корпус — по (лагерь, подразделение, категория): корпус, где закреплены койки большинства таких мужчин;
3. лагерь, где корпуса разделены по сменам (Лагерь 2700: дневная -> Л1, ночная -> Л2), — корпус по смене;
4. женщины — женский этаж своего лагеря; если его нет — «В лагере работы нет женского этажа» (B09);
5. гости: мужчины -> П4, женщины -> женский этаж;
6. пара неизвестна или корпус неоднозначен -> «Уточнить профиль» (B11), пока не задан Person.profile_override.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass

from .. import config

SOURCE_LABEL = {
    "override": "Уточнён комендантом",
    "guest": "Гость или подрядчик",
    "female": "Женский этаж",
    "shift": "По смене лагеря",
    "directory": "По подразделению и категории",
    "pin": "По закреплённой койке",
    "none": "Не определён",
}


@dataclass
class Profile:
    building: str | None          # код корпуса (для женщин — корпус с женским этажом)
    female: bool = False          # подбирать только на женском этаже
    status: str = "ok"            # ok | clarify | no_female_floor
    source: str = "none"
    ambiguous: bool = False
    reason: str = ""              # почему «Уточнить профиль»
    category: str | None = None   # категория (выведенная для новичка)

    def label(self) -> str:
        if self.female:
            return f"женский этаж {self.building}"
        return self.building or "—"

    def as_dict(self) -> dict:
        return {"building": self.building, "source": self.source, "source_label": SOURCE_LABEL.get(self.source, ""),
                "ambiguous": self.ambiguous, "status": self.status, "female_floor": self.female,
                "category": self.category, "reason": self.reason}


class ProfileTable:
    """persons: итерируемое объектов/словарей с ext_id, kind, gender, department, position, category, camp_id, shift.
    pin_building: ext_id -> корпус закреплённой койки. female_building: camp_id -> корпус с женским этажом.
    building_camp: код корпуса -> camp_id."""

    def __init__(self, persons, pin_building: dict[str, str], female_building: dict[int, str],
                 building_camp: dict[str, int], guest_building: str = config.GUEST_BUILDING):
        self.pin_building = pin_building
        self.female_building = female_building
        self.building_camp = building_camp
        self.guest_building = guest_building
        self.cat_by_pair: dict[tuple, Counter] = defaultdict(Counter)
        self.bld_by_key: dict[tuple, Counter] = defaultdict(Counter)
        shift_bld: dict[int, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
        for p in persons:
            g = _get(p, "kind")
            if g != "employee" or _get(p, "source") == "excel":
                continue
            dept, pos, cat = _get(p, "department") or "", _get(p, "position") or "", _get(p, "category")
            if cat:
                self.cat_by_pair[(dept, pos)][cat] += 1
            b = pin_building.get(_get(p, "ext_id"))
            if b and _get(p, "gender") == "М":
                self.bld_by_key[(_get(p, "camp_id"), dept, cat)][b] += 1
                if _get(p, "shift"):
                    shift_bld[_get(p, "camp_id")][_get(p, "shift")][b] += 1
        # лагерь разделён по сменам, если каждая смена (≥95 %) живёт в своём отдельном корпусе
        self.camp_shift: dict[int, dict[str, str]] = {}
        for camp_id, by_shift in shift_bld.items():
            m = {}
            for shift, cnt in by_shift.items():
                b, n = cnt.most_common(1)[0]
                if n >= 0.95 * sum(cnt.values()):
                    m[shift] = b
            if len(m) == len(by_shift) >= 2 and len(set(m.values())) == len(m):
                self.camp_shift[camp_id] = m

    def category_for(self, department: str, position: str) -> tuple[str | None, str]:
        cnt = self.cat_by_pair.get((department or "", position or ""))
        if not cnt:
            return None, f"пара «{department or '—'} / {position or '—'}» не найдена в справочнике"
        top = cnt.most_common()
        if len(top) > 1 and top[0][1] == top[1][1]:
            return None, f"для пары «{department} / {position}» в справочнике разные категории"
        return top[0][0], ""

    def resolve(self, *, ext_id: str = "", kind: str = "employee", gender: str = "М", camp_id: int | None = None,
                shift: str | None = None, department: str = "", position: str = "", category: str | None = None,
                override: str | None = None) -> Profile:
        if override:
            fem = gender == "Ж" and self.female_building.get(self.building_camp.get(override)) == override
            return Profile(override, female=fem, source="override", category=category)
        if kind == "guest":
            if gender == "Ж":
                guest_camp = self.building_camp.get(self.guest_building)
                b = self.female_building.get(guest_camp)
                if not b:
                    return Profile(None, female=True, status="no_female_floor", source="female",
                                   reason="В лагере работы нет женского этажа")
                return Profile(b, female=True, source="guest")
            return Profile(self.guest_building, source="guest")
        if gender == "Ж":
            b = self.female_building.get(camp_id)
            if not b:
                return Profile(None, female=True, status="no_female_floor", source="female",
                               reason="В лагере работы нет женского этажа", category=category)
            return Profile(b, female=True, source="female", category=category)
        cat, why = (category, "") if category else self.category_for(department, position)
        split = self.camp_shift.get(camp_id)
        if split and shift in split:
            return Profile(split[shift], source="shift", category=cat)
        if cat:
            cnt = self.bld_by_key.get((camp_id, department or "", cat))
            if cnt:
                top = cnt.most_common()
                if len(top) == 1 or top[0][1] > top[1][1]:
                    return Profile(top[0][0], source="directory", category=cat)
                pinned = self.pin_building.get(ext_id)
                if pinned:
                    return Profile(pinned, source="pin", category=cat)
                variants = ", ".join(f"{b} — {n}" for b, n in top)
                return Profile(None, status="clarify", ambiguous=True, category=cat,
                               reason=f"Уточнить профиль: корпус неоднозначен ({variants})")
            why = f"в справочнике нет сотрудников «{department or '—'}» категории «{cat}» в этом лагере"
        pinned = self.pin_building.get(ext_id)
        if pinned:
            return Profile(pinned, source="pin", category=cat)
        return Profile(None, status="clarify", category=cat, reason=f"Уточнить профиль: {why}")


def _get(p, key):
    return p.get(key) if isinstance(p, dict) else getattr(p, key, None)
