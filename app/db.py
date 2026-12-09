"""Подключение к БД. Один код для SQLite (тесты, локально) и PostgreSQL (прод)."""
from contextlib import contextmanager

from fastapi import Request
from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from . import config


class Base(DeclarativeBase):
    pass


def make_engine(url: str | None = None):
    url = url or config.DATABASE_URL
    if url.startswith("sqlite"):
        if ":///" in url and ":memory:" not in url:
            from pathlib import Path
            Path(url.split(":///", 1)[1]).parent.mkdir(parents=True, exist_ok=True)
        eng = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})

        @event.listens_for(eng, "connect")
        def _pragmas(dbapi_conn, _):
            # Транзакциями управляем сами: BEGIN IMMEDIATE сериализует писателей.
            dbapi_conn.isolation_level = None
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.close()

        @event.listens_for(eng, "begin")
        def _begin(conn):
            # Читатели в режиме WAL не мешают писателю и не должны стоять в очереди за блокировкой записи.
            readonly = conn.get_execution_options().get("jeruy_readonly", False)
            conn.exec_driver_sql("BEGIN" if readonly else "BEGIN IMMEDIATE")

        return eng
    return create_engine(url, pool_size=20, max_overflow=40, pool_pre_ping=True)


engine = make_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


ReadSession = sessionmaker(bind=engine.execution_options(jeruy_readonly=True),
                           expire_on_commit=False, autoflush=False)


def configure(url: str):
    """Переключить приложение на другую БД (используется в tests.py)."""
    global engine
    engine = make_engine(url)
    SessionLocal.configure(bind=engine)
    ReadSession.configure(bind=engine.execution_options(jeruy_readonly=True))
    return engine


def get_db(request: Request):
    """FastAPI-зависимость: сессия на запрос. Коммит делает вызывающий код.
    Для GET — читающая сессия (на SQLite без блокировки записи)."""
    db = ReadSession() if request.method in ("GET", "HEAD") else SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def tx():
    """Одна операция — одна транзакция: либо всё, либо ничего (M06, M07, J02)."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def is_sqlite() -> bool:
    return engine.dialect.name == "sqlite"
