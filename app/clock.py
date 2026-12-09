"""Единый источник «сегодня» и «сейчас» приложения (местное время лагеря, наивные datetime).

Порядок источников:
1. Переменные окружения: JERUY_NOW=ГГГГ-ММ-ДДTЧЧ:ММ фиксирует момент, JERUY_TODAY=ГГГГ-ММ-ДД — дату
   (при одной JERUY_TODAY «сейчас» = эта дата + часы сервера). Тесты и самопроверки опираются на них.
2. «Время показа», сохранённое комендантом: файл var/clock.json (путь — JERUY_CLOCK_FILE).
   Время показа фиксированное: часы не идут, пока его не изменят или не сбросят.
3. Реальное время сервера, но не раньше даты исходных данных (config.SEED_DATE).

API: GET /api/clock (без входа), PUT /api/clock {"now": "2026-12-10T09:00"} и DELETE /api/clock — комендант.
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from . import config

_cache: dict = {"key": None, "value": None}


def clock_file() -> Path:
    return Path(os.environ.get("JERUY_CLOCK_FILE") or (config.ROOT / "var" / "clock.json"))


def _seed_date() -> date:
    return date.fromisoformat(config.SEED_DATE)


def parse_moment(value: str) -> datetime:
    """«2026-12-10T09:00», «2026-12-10 09:00» или «10.12.2026 09:00» → datetime с точностью до минуты."""
    s = (value or "").strip()
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y, %H:%M"):
        try:
            return datetime.strptime(s, fmt).replace(second=0, microsecond=0)
        except ValueError:
            pass
    raise ValueError(s)


def show_time() -> datetime | None:
    """Сохранённое время показа или None. Файл перечитывается только при изменении."""
    p = clock_file()
    try:
        st = p.stat()
    except OSError:
        _cache.update(key=None, value=None)
        return None
    key = (str(p), st.st_mtime_ns, st.st_size)
    if _cache["key"] == key:
        return _cache["value"]
    try:
        value = parse_moment(json.loads(p.read_text(encoding="utf-8"))["now"])
    except Exception:
        value = None
    _cache.update(key=key, value=value)
    return value


def set_show_time(moment: datetime) -> None:
    p = clock_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps({"now": moment.isoformat(timespec="minutes")}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)
    _cache.update(key=None, value=None)


def clear_show_time() -> None:
    try:
        clock_file().unlink()
    except FileNotFoundError:
        pass
    _cache.update(key=None, value=None)


def source() -> str:
    """env — переменные окружения, show — время показа, real — часы сервера."""
    if os.environ.get("JERUY_NOW") or os.environ.get("JERUY_TODAY"):
        return "env"
    return "show" if show_time() is not None else "real"


def today() -> date:
    forced = os.environ.get("JERUY_TODAY")
    if forced:
        return date.fromisoformat(forced)
    forced_now = os.environ.get("JERUY_NOW")
    if forced_now:
        return datetime.fromisoformat(forced_now).date()
    st = show_time()
    if st is not None:
        return st.date()
    return max(date.today(), _seed_date())


def now() -> datetime:
    forced = os.environ.get("JERUY_NOW")
    if forced:
        return datetime.fromisoformat(forced)
    real = datetime.now().replace(microsecond=0)
    if os.environ.get("JERUY_TODAY"):
        return datetime.combine(today(), real.time())
    st = show_time()
    if st is not None:
        return st
    return datetime.combine(max(real.date(), _seed_date()), real.time())


def state() -> dict:
    n = now()
    st = show_time()
    return {"now": n.isoformat(timespec="minutes"), "today": today().isoformat(), "source": source(),
            "show": st.isoformat(timespec="minutes") if st else None,
            "fixed": source() != "real", "min": config.SEED_DATE + "T00:00"}


# ---------------------------------------------------------------- API

router = APIRouter(prefix="/api", tags=["clock"])


class ClockIn(BaseModel):
    now: str


def _commandant():
    from . import auth
    return auth.require("commandant")


@router.get("/clock")
def get_clock():
    """Текущее «сейчас» приложения — без входа (экран входа)."""
    return state()


@router.put("/clock")
def put_clock(body: ClockIn, _: dict = Depends(_commandant())):
    try:
        moment = parse_moment(body.now)
    except ValueError:
        raise HTTPException(422, "Время показа укажите в формате ГГГГ-ММ-ДДTЧЧ:ММ, например 2026-12-10T09:00")
    if moment.date() < _seed_date():
        raise HTTPException(422, "Время показа не может быть раньше 10.12.2026 — даты исходных данных")
    set_show_time(moment)
    return state()


@router.delete("/clock")
def delete_clock(_: dict = Depends(_commandant())):
    clear_show_time()
    return state()
