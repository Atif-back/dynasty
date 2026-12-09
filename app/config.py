"""Настройки приложения. Всё переопределяется переменными окружения."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Прод: postgresql+psycopg://user:pass@host:5432/jeruy ; тесты и локальный запуск: SQLite.
DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite:///{(ROOT / 'var' / 'jeruy.db').as_posix()}")

SEED_DIR = Path(os.environ.get("SEED_DIR", ROOT / "data" / "seed"))
EXCEL_DIR = Path(os.environ.get("EXCEL_DIR", ROOT / "data" / "excel"))
STATIC_DIR = ROOT / "app" / "static"

SECRET_KEY = os.environ.get("SECRET_KEY", "jeruy-local-secret")

# V07: время приезда и отъезда задаётся в настройках лагеря; это начальные значения.
DEFAULT_ARRIVAL_TIME = "12:00"
DEFAULT_DEPARTURE_TIME = "12:00"

# V09: рабочие смены.
SHIFT_DAY = "Дневная"      # 08:00–20:00
SHIFT_NIGHT = "Ночная"     # 20:00–08:00 следующего дня
SHIFT_HOURS = {SHIFT_DAY: ("08:00", "20:00"), SHIFT_NIGHT: ("20:00", "08:00")}

# V03: цикл вахты.
ROTA_DAYS_ON = 15
ROTA_DAYS_OFF = 15

# Состояние исходных данных — утро 10.12.2026.
SEED_DATE = "2026-12-10"

def today():
    """«Сегодня» приложения — обёртка над app.clock.today() (оставлена для совместимости).
    Порядок: JERUY_TODAY / JERUY_NOW → время показа (var/clock.json, PUT /api/clock) →
    системная дата, но не раньше даты исходных данных."""
    from .clock import today as _today
    return _today()


def now():
    """«Сейчас» приложения (местное время лагеря) — см. app.clock.now()."""
    from .clock import now as _now
    return _now()


# Гости и подрядчики (Приложение 1 кейса).
GUEST_BUILDING = "П4"
