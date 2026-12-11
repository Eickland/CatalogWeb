"""Пользователи, пароли и сессии.

Без внешних зависимостей: scrypt из stdlib, случайные токены в БД.
Роли: requester (сотрудник), operator (оператор), admin.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import config
from .models import SessionRec, User

ROLE_LABELS = {"requester": "Сотрудник", "operator": "Оператор", "admin": "Администратор"}
ROLES = tuple(ROLE_LABELS)

SESSION_COOKIE = "catalog_session"
_SCRYPT = dict(n=2 ** 14, r=8, p=1, dklen=32)


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt_hex, digest_hex = stored.split("$", 2)
        if algo != "scrypt":
            return False
        digest = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt_hex), **_SCRYPT)
        return hmac.compare_digest(digest.hex(), digest_hex)
    except Exception:  # noqa: BLE001
        return False


def user_count(db: Session) -> int:
    return int(db.scalar(select(func.count()).select_from(User)) or 0)


def get_user(db: Session, login: str) -> Optional[User]:
    return db.get(User, login)


def authenticate(db: Session, login: str, password: str) -> Optional[User]:
    user = get_user(db, (login or "").strip())
    if user is None or not user.active:
        return None
    return user if verify_password(password, user.password_hash) else None


def create_session(db: Session, login: str) -> SessionRec:
    rec = SessionRec(
        token=secrets.token_urlsafe(32),
        login=login,
        csrf=secrets.token_urlsafe(24),
        created_at=now(),
        expires_at=(datetime.now() + timedelta(days=config.SESSION_DAYS)).strftime("%Y-%m-%d %H:%M"),
    )
    db.add(rec)
    db.commit()
    return rec


def session_by_token(db: Session, token: str) -> Optional[SessionRec]:
    if not token:
        return None
    rec = db.get(SessionRec, token)
    if rec is None:
        return None
    if rec.expires_at < now():
        db.delete(rec)
        db.commit()
        return None
    return rec


def drop_session(db: Session, token: str) -> None:
    rec = db.get(SessionRec, token) if token else None
    if rec is not None:
        db.delete(rec)
        db.commit()


def purge_expired(db: Session) -> None:
    for rec in db.scalars(select(SessionRec).where(SessionRec.expires_at < now())).all():
        db.delete(rec)
    db.commit()


def seed_default_admin(db: Session) -> None:
    """Первый запуск на сервере: админ из WEB_USER/WEB_PASSWORD.

    Если пароль не задан — каталог работает в открытом режиме (локальная
    разработка), пользователи не создаются.
    """
    if user_count(db) > 0 or not config.WEB_PASSWORD:
        return
    db.add(User(
        login=config.WEB_USER or "admin",
        name="Администратор",
        role="admin",
        password_hash=hash_password(config.WEB_PASSWORD),
        email="",
        active=1,
        created_at=now(),
    ))
    db.commit()


class VirtualUser:
    """Пользователь без записи в БД: Basic-админ или открытый режим."""

    def __init__(self, login: str, name: str, role: str):
        self.login = login
        self.name = name
        self.role = role
        self.active = 1


OPEN_USER = VirtualUser("admin", "Открытый доступ", "admin")
