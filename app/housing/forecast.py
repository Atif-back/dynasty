"""Прогноз до загрузки списка (G01–G06). Ничего не пишет в БД.

Спрос: у сотрудника с последним известным заездом a ожидаются вахты a+30, a+60, … по 15 суток (цикл 15/15).
Источник даты цикла, по убыванию надёжности:
  own     — собственный последний известный заезд (проживание или запись нехватки);
  partner — последний заезд сменщика + 15 суток (сменщики делят койку в разные вахты);
  group   — преобладающая дата цикла вахтовой группы.
Нет ни одного — «нет исходной даты цикла» (G04): человек не учитывается в спросе, неполнота показывается.

G02: подтверждённые данные заменяют оценки. Человек с известным проживанием или записью нехватки, пересекающей
ожидаемую вахту, по графику не добавляется; если на дату уже сохранена книга — оценки на эту дату не нужны.

Доступность: Planner.load (известные проживания с датами выездов, ремонты, закрепления), неразмещённые гостевые
брони и открытая нехватка — подтверждённый спрос. Даты заездов обрабатываются по порядку от «сегодня»:
ожидаемые люди размещаются гипотетически тем же Planner.allocate (закреплённая койка, затем свободные койки
профиля; вне профиля автоматически не селим), поэтому к дате прогноза учтены и все ожидаемые раньше заезды.
"""
import time
from collections import Counter, defaultdict
from datetime import date, timedelta

from sqlalchemy.orm import Session

from .. import config
from ..models import GuestBooking, ImportBatch, Person, Shortage
from .engine import Planner, Req, fmt, natkey, plural

ON = timedelta(days=config.ROTA_DAYS_ON)
CYCLE = config.ROTA_DAYS_ON + config.ROTA_DAYS_OFF
SHIFT_LABEL = {"Дневная": "дневная смена", "Ночная": "ночная смена"}
SOURCE_LABEL = {"stay": "заезд подтверждён", "booking": "бронь гостя", "shortage": "в списке нехватки",
                "own": "по графику: свой последний заезд", "partner": "по графику сменщика",
                "group": "по графику вахтовой группы"}
STATUS_LABEL = {"assigned": "койка есть", "shortage": "не хватит места", "clarify": "профиль не определён"}


def _iso(d):
    return d.isoformat() if d else None


def _ddmm(d: date) -> str:
    return d.strftime("%d.%m")


def places(n: int) -> str:
    return f"{n} {plural(n, 'места', 'мест', 'мест')}"


def people(n: int) -> str:
    """Родительный падеж: «для 1 человека», «у 5 человек»."""
    return f"{n} {plural(n, 'человека', 'человек', 'человек')}"


# =========================================================================== модель спроса


def _visits(pl: Planner) -> dict[str, list[list]]:
    """Непрерывные пребывания человека: проживания, стыкующиеся по датам (перенос), сливаются."""
    by = defaultdict(list)
    for ps in pl.stays.values():
        by[ps.ext_id].append(ps)
    out = {}
    for ext, lst in by.items():
        lst.sort(key=lambda s: (s.d1, s.d2))
        vs = []
        for s in lst:
            if vs and s.d1 <= vs[-1][1]:
                vs[-1][1] = max(vs[-1][1], s.d2)
            else:
                vs.append([s.d1, s.d2, s])
        out[ext] = vs
    return out


class Model:
    """Состояние для прогноза: Planner + даты цикла + подтверждённый спрос."""

    def __init__(self, s: Session, today: date, camp_id: int | None = None, exclude_batch: int | None = None):
        self.today, self.camp_id = today, camp_id
        pl = self.pl = Planner.load(s)
        if exclude_batch is not None:     # G06: состояние без этой книги
            for ps in [x for x in pl.stays.values() if x.batch_id == exclude_batch]:
                pl.remove_stay(ps)
        self.rota_group = {e: g for e, g in s.query(Person.ext_id, Person.rota_group)}
        self.book_dates = {b.rota_date for b in s.query(ImportBatch).filter(ImportBatch.status == "saved")
                           if b.rota_date and b.id != exclude_batch}
        self.visits = _visits(pl)
        # открытая нехватка и неразмещённые брони — подтверждённый спрос без койки
        self.pending = []   # (ext_id, d1, d2, source)
        seen = set()
        for sh in s.query(Shortage).filter(Shortage.status == "open"):
            if sh.batch_id is not None and sh.batch_id == exclude_batch:
                continue
            key = (sh.person.ext_id, sh.date_from, sh.date_to)
            if key not in seen:
                seen.add(key)
                self.pending.append((*key, "shortage"))
        for b in s.query(GuestBooking).filter(GuestBooking.status.in_(("new", "shortage"))):
            key = (b.person.ext_id, b.date_from, b.date_to)
            if key not in seen:
                seen.add(key)
                self.pending.append((*key, "booking"))
        # известные интервалы (для замены оценок, G02)
        self.known = defaultdict(list)
        for ext, vs in self.visits.items():
            self.known[ext].extend((v[0], v[1]) for v in vs)
        for ext, d1, d2, _ in self.pending:
            self.known[ext].append((d1, d2))
        self._anchors()

    def in_scope(self, p: dict) -> bool:
        return self.camp_id is None or p.get("camp_id") == self.camp_id

    def _anchors(self):
        pl = self.pl
        own = {}
        for ext, vs in self.visits.items():
            p = pl.persons.get(ext)
            if p and p["kind"] == "employee":
                own[ext] = max(v[0] for v in vs)
        for ext, d1, _, src in self.pending:
            p = pl.persons.get(ext)
            if p and p["kind"] == "employee":
                own[ext] = max(own.get(ext, d1), d1)
        grp = defaultdict(Counter)
        for ext, a in own.items():
            g = self.rota_group.get(ext)
            if g:
                grp[g][a.toordinal() % CYCLE] += 1
        grp_res = {}
        for g, cnt in grp.items():
            top = cnt.most_common(2)
            if len(top) == 1 or top[0][1] > top[1][1]:
                grp_res[g] = top[0][0]
        self.anchor = {}        # ext -> (residue, lower_bound_date, source, detail)
        self.no_anchor = []     # [(person dict, reason)]
        for ext, p in pl.persons.items():
            if p["kind"] != "employee" or not self.in_scope(p):
                continue
            if ext in own:
                a = own[ext]
                self.anchor[ext] = (a.toordinal() % CYCLE, a + timedelta(days=1), "own", fmt(a))
                continue
            partner = p.get("partner_ext_id")
            if partner and partner in own:
                a = own[partner] + ON
                self.anchor[ext] = (a.toordinal() % CYCLE, None, "partner", f"сменщик {partner}: {fmt(own[partner])}")
                continue
            g = self.rota_group.get(ext)
            if g and g in grp_res:
                self.anchor[ext] = (grp_res[g], None, "group", f"группа {g}")
                continue
            self.no_anchor.append((p, "нет исходной даты цикла: нет известных заездов ни у сотрудника, "
                                      "ни у сменщика, ни у вахтовой группы"))

    def expected_on(self, t: date) -> tuple[list[tuple], int]:
        """Ожидаемые по графику на дату t: [(ext, source, detail)], число замен подтверждёнными данными."""
        out, replaced = [], 0
        for ext, (res, lb, src, detail) in self.anchor.items():
            if t.toordinal() % CYCLE != res:
                continue
            if lb and t < lb:
                if t == lb - timedelta(days=1):   # этот заезд и есть подтверждённый (G02)
                    replaced += 1
                continue
            if any(d1 < t + ON and t < d2 for d1, d2 in self.known.get(ext, ())):
                replaced += 1
                continue
            if t in self.book_dates:
                replaced += 1
                continue
            out.append((ext, src, detail))
        return out, replaced

    def confirmed_on(self, t: date) -> list:
        """Подтверждённые заезды на t, уже с койкой: начало непрерывного пребывания = t."""
        out = []
        for ext, vs in self.visits.items():
            p = self.pl.persons.get(ext) or {}
            if not self.in_scope(p if p else {"camp_id": None}):
                continue
            for v in vs:
                if v[0] == t:
                    out.append((ext, v[2]))
        return out

    def arrival_dates(self, start: date, end: date) -> list[date]:
        ds = set()
        residues = {a[0] for a in self.anchor.values()}
        d = start
        while d <= end:
            if d.toordinal() % CYCLE in residues:
                ds.add(d)
            d += timedelta(days=1)
        for ext, d1, d2, _ in self.pending:
            if d2 > start and d1 <= end:
                ds.add(max(d1, start))
        for ext, vs in self.visits.items():
            for v in vs:
                if start <= v[0] <= end:
                    ds.add(v[0])
        return sorted(ds)


# =========================================================================== симуляция по датам


def simulate(m: Model, start: date, end: date) -> dict[date, dict]:
    """По порядку дат заезда [start, end] гипотетически размещает ожидаемых и подтверждённых.
    -> {дата: {"entries": [...], "replaced": n}}"""
    pl = m.pl
    out = {}
    for t in m.arrival_dates(start, end):
        entries = []
        for ext, ps in m.confirmed_on(t):
            p = pl.persons.get(ext) or {}
            if not m.in_scope(p):
                continue
            bed = pl.beds.get(ps.bed)
            entries.append(_entry(pl, p, ext, ps.full_name, ps.kind, ps.gender, ps.shift, ps.camp_id, "stay", "",
                                  "assigned", ps.bed, bed.building if bed else None, ps.method,
                                  "Проживание уже назначено", None, ps.d1, ps.d2))
        reqs, meta = [], []
        for ext, d1, d2, src in m.pending:
            p = pl.persons.get(ext) or {}
            if not m.in_scope(p) or max(d1, start) != t or d2 <= start:
                continue
            reqs.append(pl.req_for(ext, t, d2, order=0))
            meta.append((src, ""))
        exp, replaced = m.expected_on(t)
        for ext, src, detail in sorted(exp, key=lambda x: natkey(x[0])):
            reqs.append(pl.req_for(ext, t, t + ON, order=1))
            meta.append((src, detail))
        if reqs:
            for r, (src, detail), res in zip(reqs, meta, pl.allocate(reqs)):
                p = pl.persons.get(r.ext_id) or {}
                bed = pl.beds.get(res.bed) if res.bed else None
                prof = res.profile
                entries.append(_entry(pl, p, r.ext_id, r.full_name, r.kind, r.gender, r.shift, r.camp_id, src,
                                      detail, res.status, res.bed, bed.building if bed else (prof.building if prof else None),
                                      res.method, res.reason, prof, r.d1, r.d2))
        if entries:
            out[t] = {"entries": entries, "replaced": replaced}
    return out


def _entry(pl, p, ext, name, kind, gender, shift, camp_id, src, detail, status, bed, building, method, reason,
           prof, d1, d2) -> dict:
    female = gender == "Ж" and (prof.female if prof else bool(bed and pl.beds[bed].female_floor))
    return {"ext_id": ext, "full_name": name, "kind": kind, "gender": gender, "shift": shift, "camp_id": camp_id,
            "source": src, "source_label": SOURCE_LABEL.get(src, src), "source_detail": detail,
            "estimated": src in ("own", "partner", "group"), "status": status,
            "status_label": STATUS_LABEL.get(status, status), "bed_code": bed, "building": building,
            "female_floor": female, "method": method, "reason": reason,
            "profile_status": prof.status if prof else "ok", "date_from": _iso(d1), "date_to": _iso(d2)}


def _group_key(e: dict):
    shift = "guest" if e["kind"] == "guest" else (e["shift"] or "")
    return (e["camp_id"] or 0, e["building"] or "", e["female_floor"], shift)


def groups_for(pl: Planner, t: date, entries: list[dict], with_people: bool = True) -> list[dict]:
    g = defaultdict(list)
    for e in entries:
        g[_group_key(e)].append(e)
    out = []
    for (cid, bld, fem, shift), es in sorted(g.items(), key=lambda x: (x[0][0], natkey(x[0][1]), x[0][3])):
        short = sum(1 for e in es if e["status"] == "shortage")
        clar = sum(1 for e in es if e["status"] == "clarify")
        est = sum(1 for e in es if e["estimated"])
        bl = (bld + (" (женский этаж)" if fem else "")) if bld else (
            "без женского этажа" if fem or any(e["gender"] == "Ж" for e in es) else "профиль не определён")
        sl = "гости" if shift == "guest" else SHIFT_LABEL.get(shift, "смена не указана")
        if short:
            tail = f"ожидается нехватка {places(short)}"
        elif clar:
            tail = f"профиль не определён у {people(clar)}: потребность по корпусу не оценена"
        else:
            tail = "мест хватает"
        item = {"camp_id": cid or None, "camp": pl.camps.get(cid), "building": bld or None, "female_floor": fem,
                "shift": None if shift == "guest" else shift, "shift_label": sl, "expected": len(es),
                "confirmed": len(es) - est, "estimated": est,
                "assigned_pinned": sum(1 for e in es if e["status"] == "assigned" and e["method"] == "pinned"),
                "assigned_free": sum(1 for e in es if e["status"] == "assigned" and e["method"] != "pinned"),
                "shortage": short, "clarify": clar, "by_schedule": est > 0,
                "label": "по графику" if est else "",
                "text": f"{_ddmm(t)} · {bl} · {sl} · {tail}"}
        if with_people:
            item["people"] = [{k: e[k] for k in ("ext_id", "full_name", "source", "source_label", "source_detail",
                                                  "status", "status_label", "bed_code", "reason")}
                              for e in sorted(es, key=lambda e: (e["status"] == "assigned", natkey(e["ext_id"])))]
        out.append(item)
    return out


def _incomplete(m: Model, entries: list[dict]) -> dict:
    items = []
    na = Counter((p.get("camp_id"), p.get("shift")) for p, _ in m.no_anchor)
    for (cid, shift), n in sorted(na.items(), key=lambda x: (x[0][0] or 0, x[0][1] or "")):
        items.append({"code": "no_cycle_date", "camp": m.pl.camps.get(cid), "camp_id": cid, "shift": shift,
                      "count": n, "reason": "нет исходной даты цикла (нет известных заездов ни у сотрудника, ни у "
                                            "сменщика, ни у вахтовой группы): приезд на эту дату неизвестен, в спросе "
                                            "не учтены",
                      "people": [p["ext_id"] for p, _ in m.no_anchor
                                 if (p.get("camp_id"), p.get("shift")) == (cid, shift)][:50]})
    np_ = defaultdict(list)
    for e in entries:
        if e["status"] == "clarify":
            np_[(e["camp_id"], e["shift"])].append(e)
    for (cid, shift), es in sorted(np_.items(), key=lambda x: (x[0][0] or 0, x[0][1] or "")):
        items.append({"code": "no_profile", "camp": m.pl.camps.get(cid), "camp_id": cid, "shift": shift,
                      "count": len(es), "reason": "нет данных о профиле корпуса: ожидаются, но корпус не определён — "
                                                  "нехватка по корпусам может быть больше",
                      "people": [e["ext_id"] for e in es],
                      "details": sorted({e["reason"] for e in es})})
    n_anchor = sum(i["count"] for i in items if i["code"] == "no_cycle_date")
    n_prof = sum(i["count"] for i in items if i["code"] == "no_profile")
    note = ""
    if items:
        parts = []
        if n_anchor:
            parts.append(f"для {people(n_anchor)} нет исходной даты цикла")
        if n_prof:
            parts.append(f"для {people(n_prof)} не определён профиль корпуса")
        note = ("Данные неполные: " + "; ".join(parts) +
                ". Прогноз посчитан по известной части; неизвестный спрос не считается нулевым — нехватка может быть больше")
    return {"complete": not items, "count": n_anchor + n_prof, "no_cycle_date": n_anchor, "no_profile": n_prof,
            "items": items, "note": note}


def _summary(t: date, entries: list[dict], inc: dict) -> dict:
    short = sum(1 for e in entries if e["status"] == "shortage")
    est = sum(1 for e in entries if e["estimated"])
    clar = sum(1 for e in entries if e["status"] == "clarify")
    if short:
        text = f"{_ddmm(t)}: ожидается нехватка {places(short)}" + ("" if inc["complete"] else " (не менее)")
    elif entries:
        text = f"{_ddmm(t)}: по известным данным мест хватает" + ("" if inc["complete"] else
                                                                 ", но данные неполные")
    else:
        text = f"{_ddmm(t)}: заездов не ожидается"
    return {"expected": len(entries), "confirmed": len(entries) - est, "estimated": est,
            "assigned": sum(1 for e in entries if e["status"] == "assigned"), "shortage": short, "clarify": clar,
            "by_schedule": est > 0, "label": "по графику" if est else "",
            "shortage_is_lower_bound": not inc["complete"], "text": text,
            "unique_people": len({e["ext_id"] for e in entries}) == len(entries)}


# =========================================================================== сценарии API


def forecast(s: Session, day: date, camp_id: int | None = None, today: date | None = None,
             exclude_batch: int | None = None, start: date | None = None) -> dict:
    t0 = time.monotonic()
    today = today or config.today()
    start = start or today
    if day < start:
        from .service import ApiError as SvcError
        raise SvcError(400, "Прогноз строится на сегодняшнюю или будущую дату")
    m = Model(s, today, camp_id, exclude_batch)
    sim = simulate(m, start, day)
    cur = sim.get(day, {"entries": [], "replaced": 0})
    entries = cur["entries"]
    inc = _incomplete(m, entries)
    out = {"date": _iso(day), "today": _iso(today), "camp_id": camp_id, "camp": m.pl.camps.get(camp_id),
           "arrival_date": bool(entries), "summary": _summary(day, entries, inc),
           "groups": groups_for(m.pl, day, entries), "incomplete": inc,
           "replaced_by_confirmed": cur["replaced"],
           "method": ("Спрос — по последним известным заездам и циклу 15/15 (свой заезд, затем сменщик + 15 суток, "
                      "затем вахтовая группа). Подтверждённые проживания, брони и записи нехватки заменяют оценки. "
                      "Ожидаемые заезды с сегодняшнего дня до даты прогноза размещаются гипотетически: закреплённая "
                      "койка, затем свободные койки профиля. База не меняется")}
    if not entries:
        nxt = [d for d in m.arrival_dates(day, day + timedelta(days=CYCLE))][:4]
        out["nearest_arrival_dates"] = [_iso(d) for d in nxt]
        out["summary"]["text"] = f"{_ddmm(day)}: заездов по графику и подтверждённых не ожидается"
    out["elapsed_ms"] = int((time.monotonic() - t0) * 1000)
    return out


def overview(s: Session, days: int = 30, camp_id: int | None = None, today: date | None = None,
             start: date | None = None) -> dict:
    t0 = time.monotonic()
    today = today or config.today()
    start = start or today
    end = start + timedelta(days=days)
    m = Model(s, today, camp_id)
    sim = simulate(m, start, end)
    dates = []
    for t in sorted(sim):
        es = sim[t]["entries"]
        inc = _incomplete(m, es)
        gs = groups_for(m.pl, t, es, with_people=False)
        sm = _summary(t, es, inc)
        dates.append({"date": _iso(t), **sm, "replaced_by_confirmed": sim[t]["replaced"],
                      "shortage_groups": [g for g in gs if g["shortage"] or g["clarify"]],
                      "lines": [g["text"] + (" · по графику" if g["by_schedule"] else "")
                                for g in gs if g["shortage"] or g["clarify"]]})
    inc = _incomplete(m, [])
    return {"date_from": _iso(start), "date_to": _iso(end), "today": _iso(today), "camp_id": camp_id,
            "dates": dates, "total_shortage": sum(d["shortage"] for d in dates),
            "dates_with_shortage": [d["date"] for d in dates if d["shortage"]],
            "incomplete": inc, "elapsed_ms": int((time.monotonic() - t0) * 1000)}


def compare(s: Session, batch_id: int, today: date | None = None) -> dict:
    """G06: оценка на дату книги по состоянию без неё — рядом с фактом из строк книги.
    Для книги в предпросмотре факт пересчитывается подбором (svc._plan) в этой сессии и откатывается."""
    from . import excel
    from . import service as svc
    t0 = time.monotonic()
    today = today or config.today()
    batch = s.get(ImportBatch, batch_id)
    if batch is None:
        raise svc.ApiError(404, "Загрузка не найдена")
    if batch.rota_date is None:
        raise svc.ApiError(409, "В книге не определена дата вахты: сравнивать не с чем")
    day = batch.rota_date
    est = forecast(s, day, today=today, exclude_batch=batch_id, start=min(today, day))
    # факт
    try:
        if batch.status == "saved":
            rows = [r for r in batch.rows]
            source = "сохранённые назначения книги"
        else:
            svc._plan(s, batch)
            rows = [r for r in batch.rows]
            source = "предпросмотр подбора по книге (ничего не сохранено)"
        pl = Planner.load(s)
        fact_entries, errors = [], 0
        for r in rows:
            if r.sheet != excel.SHEET_IN:
                continue
            d = r.data or {}
            if r.status == "error":
                errors += 1
                continue
            prof = d.get("profile") or {}
            bed = pl.beds.get(r.bed_code) if r.bed_code else None
            fem = d.get("gender") == "Ж"
            fact_entries.append({"ext_id": r.ext_id, "full_name": d.get("full_name", ""), "kind": "employee",
                                 "gender": d.get("gender"), "shift": d.get("shift"), "camp_id": d.get("camp_id"),
                                 "source": "book", "source_label": "по книге", "source_detail": "",
                                 "estimated": False, "status": r.status,
                                 "status_label": STATUS_LABEL.get(r.status, r.status), "bed_code": r.bed_code,
                                 "building": bed.building if bed else prof.get("building"),
                                 "female_floor": fem and (bool(bed and bed.female_floor) or bool(prof.get("female_floor"))),
                                 "method": r.method, "reason": r.reason or "", "profile_status": prof.get("status", "ok"),
                                 "is_new": bool(d.get("is_new"))})
        new_ids = [e["ext_id"] for e in fact_entries if e["is_new"]]
    finally:
        s.rollback()     # предпросмотр не сохраняется
    pl_names = pl.camps
    fact_groups = groups_for(pl, day, fact_entries, with_people=False)
    est_emp = [g for g in est["groups"] if g["shift"]]  # сотрудники (без гостей)
    keys = {}
    for g in est_emp:
        keys.setdefault((g["camp_id"], g["building"], g["female_floor"], g["shift"]), {})["est"] = g
    for g in fact_groups:
        keys.setdefault((g["camp_id"], g["building"], g["female_floor"], g["shift"]), {})["fact"] = g
    rows_cmp = []
    for k, v in sorted(keys.items(), key=lambda x: (x[0][0] or 0, natkey(x[0][1] or ""), x[0][3] or "")):
        e, f = v.get("est") or {}, v.get("fact") or {}
        rows_cmp.append({"camp": pl_names.get(k[0]), "building": k[1], "female_floor": k[2],
                         "shift_label": (e or f).get("shift_label"),
                         "estimate_expected": e.get("expected", 0), "estimate_shortage": e.get("shortage", 0),
                         "estimate_by_schedule": e.get("by_schedule", False),
                         "fact_expected": f.get("expected", 0), "fact_shortage": f.get("shortage", 0),
                         "fact_clarify": f.get("clarify", 0)})
    est_people = {p["ext_id"] for g in est["groups"] if g["shift"] for p in g.get("people", [])}
    fact_people = {e["ext_id"] for e in fact_entries}
    est_emp_count = sum(g["expected"] for g in est_emp)
    return {"batch": {"id": batch.id, "filename": batch.filename, "rota_date": _iso(day), "status": batch.status},
            "date": _iso(day), "fact_source": source,
            "estimate": {"expected": est_emp_count,
                         "estimated": sum(g["estimated"] for g in est_emp),
                         "shortage": sum(g["shortage"] for g in est_emp),
                         "clarify": sum(g["clarify"] for g in est_emp),
                         "incomplete": est["incomplete"], "groups": est_emp},
            "fact": {"arrivals": len(fact_entries) + errors, "errors": errors, "new": len(new_ids),
                     "new_people": new_ids,
                     "assigned": sum(1 for e in fact_entries if e["status"] == "assigned"),
                     "shortage": sum(1 for e in fact_entries if e["status"] == "shortage"),
                     "clarify": sum(1 for e in fact_entries if e["status"] == "clarify"), "groups": fact_groups},
            "comparison": rows_cmp,
            "people": {"matched": len(est_people & fact_people),
                       "estimated_not_in_book": sorted(est_people - fact_people, key=natkey),
                       "in_book_not_estimated": sorted(fact_people - est_people, key=natkey)},
            "notes": ["Оценка построена по состоянию без этой книги: её проживания исключены; досрочные выезды из "
                      "листа «Выезд» сохранённой книги в оценке не откатываются",
                      "Новых сотрудников прогноз знать не может: их нет в справочнике до получения списка",
                      "Сравниваются сотрудники (лист «Заезд»); гостевые брони в оценке — отдельной группой «гости»"],
            "elapsed_ms": int((time.monotonic() - t0) * 1000)}
