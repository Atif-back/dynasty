"""Точка входа: uvicorn app.main:app --host 0.0.0.0 --port 8000"""
import mimetypes
from contextlib import asynccontextmanager

# На чистой Windows тип .js берётся из реестра и может оказаться text/plain — тогда ES-модули не загрузятся.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("application/manifest+json", ".webmanifest")

from fastapi import Depends, FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from . import auth, clock, config, db, seed
from .db import Base
from .housing.router import router as housing_router
from .sport.router import router as sport_router


def init_db() -> None:
    from . import models  # noqa: F401  (регистрация таблиц)
    Base.metadata.create_all(db.engine)
    with Session(db.engine) as s:
        if seed.is_empty(s):
            seed.load(s)
            s.commit()


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="Джеруй: расселение и спорт", lifespan=lifespan)
app.include_router(auth.router)
app.include_router(clock.router)   # время показа: GET/PUT/DELETE /api/clock
app.include_router(housing_router)
app.include_router(sport_router)

# Вторая очередь: модули подключаются по мере готовности.
for _name in ("repairs_router", "insight_router"):
    try:
        _mod = __import__(f"app.housing.{_name}", fromlist=["router"])
    except ModuleNotFoundError as e:
        if e.name != f"app.housing.{_name}":
            raise
    else:
        app.include_router(_mod.router)


@app.get("/api/health")
def health():
    return {"ok": True, "db": db.engine.dialect.name}


@app.post("/api/admin/reset")
def admin_reset(_: dict = Depends(auth.require("commandant"))):
    """Вернуть исходное состояние на утро 10.12.2026 (для приёмки A01)."""
    seed.reset(db.engine)
    return {"ok": True}


@app.get("/")
def index():
    return FileResponse(config.STATIC_DIR / "index.html")


app.mount("/", StaticFiles(directory=config.STATIC_DIR, html=True), name="static")
