"""Допуск к записи на спорт — чистые функции без БД (S12, S13, S14, V01–V09).

Все времена — местное время лагеря (наивные datetime). Занятие — интервал [start, end];
касание границ (конец одного = начало другого) пересечением не считается.

Присутствие (V01–V06)
- Проживания — полуинтервалы дат [date_from, date_to); смежные и пересекающиеся склеиваются
  (перенос на другую койку не прерывает вахту). Человек в лагере с date_from + время приезда
  до date_to + время отъезда (V07, V08).
- Горизонт H — самая поздняя дата заезда среди сохранённых проживаний сотрудников: книги до H загружены.
- Последнее проживание до даты занятия [a, b): ожидаемый следующий заезд a + 30 суток.
  * дата в проживании                       → V01 (по сохранённым данным);
  * дата в [b, a+30)                        → V05, дни дома: «Вы на вахте с …»;
  * дата ≥ a+30 и a+30 ≤ H                  → V02, известное отсутствие, график не применяется;
  * дата ≥ a+30 и a+30 > H                  → V03, цикл 15/15 от a, пометка «по графику»;
  * нет ни проживания, ни прошлого заезда   → V04 (или V05, если известен только будущий заезд).
- V06: пока сотрудник дома (в момент now он не в лагере), запись на любую дату закрыта.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from .. import config

DAYS_ON = config.ROTA_DAYS_ON
CYCLE = config.ROTA_DAYS_ON + config.ROTA_DAYS_OFF

# Тексты причин (дословно из ТЗ, где они заданы).
R_FULL = "Мест нет"                                          # S07
R_ALREADY = "Вы уже записаны на это занятие"                 # S06
R_OVERLAP = "В это время у вас другое занятие"               # S13
R_OTHER_CAMP = "Занятие другого лагеря"                      # S12
R_PAST = "Занятие уже началось"
R_ENDED = "Занятие уже прошло"
R_NO_DATA = "Нет данных о вахте"                             # V04
R_ABSENT = "Нет подтверждённого заселения на эту дату"       # V02
R_OUTSIDE = "Занятие вне времени пребывания"                 # V08
R_SHIFT = "В это время у вас рабочая смена"                  # V09
MARK = "по графику"


def r_home(next_day: date, by_schedule: bool) -> str:
    """V05, V06: «Вы на вахте с 19.01. Запись откроется с началом вахты»."""
    d = next_day.strftime("%d.%m")
    if by_schedule:
        d += f" ({MARK})"
    return f"Вы на вахте с {d}. Запись откроется с началом вахты"


def hm(s: str) -> time:
    h, m = s.strip().split(":")
    return time(int(h), int(m))


def at(d: date, s: str) -> datetime:
    return datetime.combine(d, hm(s))


def overlaps(a0: datetime, a1: datetime, b0: datetime, b1: datetime) -> bool:
    """Пересечение интервалов; касание границы допустимо (S14, V08, V09)."""
    return a0 < b1 and b0 < a1


@dataclass
class Presence:
    """Итог по присутствию на дату.
    kind: present | home | absent | nodata
    present: period = (первый день, день выезда) — окно [первый день + приезд, день выезда + отъезд]."""
    kind: str
    by_schedule: bool = False
    period: tuple[date, date] | None = None
    next_arrival: date | None = None
    code: str = ""


def merge_stays(stays: list[tuple[date, date]]) -> list[tuple[date, date]]:
    out: list[list[date]] = []
    for f, t in sorted(stays):
        if out and f <= out[-1][1]:
            out[-1][1] = max(out[-1][1], t)
        else:
            out.append([f, t])
    return [(f, t) for f, t in out]


def presence(stays: list[tuple[date, date]], d: date, horizon: date | None) -> Presence:
    """Где сотрудник в день d: по сохранённым проживаниям, а за горизонтом данных — по графику 15/15."""
    merged = merge_stays(stays)
    for f, t in merged:
        if f <= d <= t:  # день выезда входит: окно до времени отъезда
            return Presence("present", False, (f, t), code="V01")
    before = [s for s in merged if s[0] <= d]
    after = [s for s in merged if s[0] > d]
    if not before:
        if after:
            return Presence("home", False, next_arrival=after[0][0], code="V05")
        return Presence("nodata", code="V04")
    a, _b = before[-1]
    expected = a + timedelta(days=CYCLE)
    if d < expected:
        if after:
            return Presence("home", False, next_arrival=after[0][0], code="V05")
        return Presence("home", True, next_arrival=expected, code="V05")
    if horizon is not None and expected <= horizon:
        return Presence("absent", code="V02")
    # V03: данных на этот период ещё нет — повторяем цикл от последнего заезда.
    k = (d - a).days // CYCLE
    p = a + timedelta(days=CYCLE * k)
    if d <= p + timedelta(days=DAYS_ON):
        return Presence("present", True, (p, p + timedelta(days=DAYS_ON)), code="V03")
    return Presence("home", True, next_arrival=p + timedelta(days=CYCLE), code="V05")


def window(pr: Presence, arrival: str, departure: str) -> tuple[datetime, datetime]:
    f, t = pr.period
    return at(f, arrival), at(t, departure)


def in_camp_at(stays, moment: datetime, horizon, arrival: str, departure: str) -> tuple[bool, Presence]:
    """Находится ли сотрудник в лагере в момент moment (для V06)."""
    pr = presence(stays, moment.date(), horizon)
    if pr.kind != "present":
        return False, pr
    w0, w1 = window(pr, arrival, departure)
    return w0 <= moment <= w1, pr


def shift_intervals(shift: str | None, d: date) -> list[tuple[datetime, datetime]]:
    """Интервалы рабочей смены, которые могут задеть занятия дня d (V09)."""
    hours = config.SHIFT_HOURS.get(shift or "")
    if not hours:
        return []
    out = []
    for delta in (-1, 0, 1):
        day = d + timedelta(days=delta)
        s0, s1 = at(day, hours[0]), at(day, hours[1])
        if s1 <= s0:  # ночная: до 08:00 следующего дня
            s1 += timedelta(days=1)
        out.append((s0, s1))
    return out


@dataclass
class Decision:
    ok: bool
    code: str = "ok"
    reason: str = ""
    by_schedule: bool = False


@dataclass
class Ctx:
    """Всё, что нужно для решения по одному занятию одного сотрудника."""
    person_camp_id: int | None
    shift: str | None
    stays: list[tuple[date, date]]
    horizon: date | None
    arrival_time: str
    departure_time: str
    slot_camp_id: int
    day: date
    start: str
    end: str
    other_bookings: list[tuple[str, str]] = field(default_factory=list)  # (start, end) своих записей в этот день
    already_booked: bool = False
    remaining: int | None = None    # None — не проверять места
    now: datetime | None = None     # None — не проверять «уже началось» и V06


def evaluate(c: Ctx) -> Decision:
    """Можно ли записаться. Порядок проверок: лагерь, повтор, время, присутствие, смена, другие записи, места."""
    if c.person_camp_id != c.slot_camp_id:
        return Decision(False, "camp", R_OTHER_CAMP)
    if c.already_booked:
        return Decision(False, "already", R_ALREADY)
    s0, s1 = at(c.day, c.start), at(c.day, c.end)
    if c.now is not None and s0 <= c.now:
        return Decision(False, "past", R_ENDED if s1 <= c.now else R_PAST)

    pr = presence(c.stays, c.day, c.horizon)
    if pr.kind == "nodata":
        return Decision(False, "V04", R_NO_DATA)
    if pr.kind == "absent":
        return Decision(False, "V02", R_ABSENT)
    if pr.kind == "home":
        return Decision(False, "V05", r_home(pr.next_arrival, pr.by_schedule), pr.by_schedule)

    # V06: сотрудник сейчас дома — запись на следующую вахту откроется с её началом.
    if c.now is not None:
        here, _ = in_camp_at(c.stays, c.now, c.horizon, c.arrival_time, c.departure_time)
        if not here:
            return Decision(False, "V06", r_home(pr.period[0], pr.by_schedule), pr.by_schedule)

    w0, w1 = window(pr, c.arrival_time, c.departure_time)
    if s0 < w0 or s1 > w1:
        return Decision(False, "V08", R_OUTSIDE, pr.by_schedule)
    for z0, z1 in shift_intervals(c.shift, c.day):
        if overlaps(s0, s1, z0, z1):
            return Decision(False, "V09", R_SHIFT, pr.by_schedule)
    for b0, b1 in c.other_bookings:
        if overlaps(s0, s1, at(c.day, b0), at(c.day, b1)):
            return Decision(False, "S13", R_OVERLAP, pr.by_schedule)
    if c.remaining is not None and c.remaining <= 0:
        return Decision(False, "S07", R_FULL, pr.by_schedule)
    return Decision(True, pr.code, "", pr.by_schedule)
