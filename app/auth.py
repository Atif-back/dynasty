"""Вход по роли без пароля (пароли — F14, вне первой версии).

Роли: commandant (комендант), worker (вахтовик, вход по табельному номеру),
instructor (инструктор, вход по ФИО из спорт_объекты.csv).
Токен — подписанный JSON в cookie «session» или в заголовке Authorization: Bearer <token>.
"""
import base64
import hashlib
import hmac
import json

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from . import config
from .db import get_db
from .models import Camp, Person, SportFacility

router = APIRouter(prefix="/api", tags=["auth"])
ROLES = ("commandant", "worker", "instructor")


def _sign(payload: bytes) -> str:
    return hmac.new(config.SECRET_KEY.encode(), payload, hashlib.sha256).hexdigest()


def make_token(user: dict) -> str:
    body = base64.urlsafe_b64encode(json.dumps(user, ensure_ascii=False).encode()).decode()
    return f"{body}.{_sign(body.encode())}"


def read_token(token: str) -> dict | None:
    try:
        body, sig = token.rsplit(".", 1)
        if not hmac.compare_digest(sig, _sign(body.encode())):
            return None
        return json.loads(base64.urlsafe_b64decode(body.encode()))
    except Exception:
        return None


def user_for(db: Session, role: str, login: str = "") -> dict:
    """Собрать описание пользователя. Используется и в tests.py."""
    login = (login or "").strip()
    if role == "commandant":
        return {"role": role, "name": "Комендант", "person_id": None, "ext_id": None, "camp_id": None}
    if role == "worker":
        p = db.query(Person).filter(Person.ext_id == login, Person.kind == "employee").first()
        if not p:
            raise HTTPException(404, "Сотрудник с таким табельным номером не найден")
        return {"role": role, "name": p.full_name, "person_id": p.id, "ext_id": p.ext_id, "camp_id": p.camp_id}
    if role == "instructor":
        f = db.query(SportFacility).filter(SportFacility.instructor_name == login).first()
        if not f:
            raise HTTPException(404, "Инструктор не найден")
        return {"role": role, "name": f.instructor_name, "person_id": None, "ext_id": None, "camp_id": f.camp_id}
    raise HTTPException(400, "Неизвестная роль")


def current_user(request: Request) -> dict:
    token = request.cookies.get("session") or ""
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        token = header[7:]
    user = read_token(token) if token else None
    if not user:
        raise HTTPException(401, "Войдите в систему")
    return user


def require(*roles: str):
    def dep(user: dict = Depends(current_user)) -> dict:
        if user["role"] not in roles:
            raise HTTPException(403, "Действие недоступно для вашей роли")
        return user
    return dep


class LoginIn(BaseModel):
    role: str
    login: str = ""


@router.post("/login")
def login(body: LoginIn, response: Response, db: Session = Depends(get_db)):
    user = user_for(db, body.role, body.login)
    token = make_token(user)
    response.set_cookie("session", token, httponly=True, samesite="lax", max_age=60 * 60 * 24 * 30)
    return {"user": user, "token": token}


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie("session")
    return {"ok": True}


@router.get("/me")
def me(user: dict = Depends(current_user)):
    return user


@router.get("/login-options")
def login_options(db: Session = Depends(get_db)):
    """Подсказки для экрана входа: инструкторы и лагеря."""
    instructors = sorted({f.instructor_name for f in db.query(SportFacility).all()})
    camps = [{"id": c.id, "name": c.name} for c in db.query(Camp).order_by(Camp.id)]
    return {"instructors": instructors, "camps": camps}
