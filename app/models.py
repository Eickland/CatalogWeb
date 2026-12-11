"""Схема каталога.

Совпадает с `Main_db/index/catalog.sqlite`, поэтому существующий каталог
импортируется один-в-один, без конвертации. Плюс таблицы заявок на новые
пробы и пользователей (см. docs/requests.md).
"""
from sqlalchemy import Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class Project(Base):
    __tablename__ = "project"
    project_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    name: Mapped[str] = mapped_column(String(300), index=True)


class Sample(Base):
    __tablename__ = "sample"
    sample_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(200), index=True, default="")
    name: Mapped[str] = mapped_column(String(300), index=True)
    kind: Mapped[str] = mapped_column(String(20), index=True, default="sample")
    sample_date: Mapped[str] = mapped_column(String(20), default="")
    status: Mapped[str] = mapped_column(String(30), index=True, default="active")
    note: Mapped[str] = mapped_column(Text, default="")
    n_runs: Mapped[int] = mapped_column(Integer, default=0)
    # этап жизненного цикла: awaiting_run -> measured -> registered;
    # у импортированных из Main_db исторических проб сразу registered
    stage: Mapped[str] = mapped_column(String(30), index=True, default="registered")
    # заявка, из которой создана проба (None у исторических)
    request_id: Mapped[str | None] = mapped_column(String(20), index=True, nullable=True)


class Run(Base):
    __tablename__ = "run"
    run_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    sample_id: Mapped[str] = mapped_column(String(40), index=True)
    fid_sha256: Mapped[str] = mapped_column(String(64), index=True, default="")
    run_date: Mapped[str] = mapped_column(String(20), index=True, default="")
    status: Mapped[str] = mapped_column(String(30), index=True, default="primary")
    note: Mapped[str] = mapped_column(Text, default="")


class FileObject(Base):
    __tablename__ = "file_object"
    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    n_members: Mapped[int] = mapped_column(Integer, default=1)
    kind: Mapped[str] = mapped_column(String(30), index=True, default="bundle")
    run_id: Mapped[str | None] = mapped_column(String(40), index=True, nullable=True)
    status: Mapped[str] = mapped_column(String(30), index=True, default="active")
    note: Mapped[str] = mapped_column(Text, default="")


class FileLocation(Base):
    __tablename__ = "file_location"
    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    node: Mapped[str] = mapped_column(String(100), default="")
    drive: Mapped[str] = mapped_column(String(10), default="")
    path: Mapped[str] = mapped_column(String(1000), primary_key=True)
    project: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(30), index=True, default="active")


class Alias(Base):
    __tablename__ = "alias"
    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    canonical_sha256: Mapped[str] = mapped_column(String(64), index=True)
    reason: Mapped[str] = mapped_column(Text, default="")


# ---------------------------------------------------------------- заявки


class User(Base):
    __tablename__ = "user"
    login: Mapped[str] = mapped_column(String(50), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    role: Mapped[str] = mapped_column(String(20), index=True, default="requester")
    password_hash: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(200), default="")
    active: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[str] = mapped_column(String(30), default="")


class SessionRec(Base):
    __tablename__ = "session"
    token: Mapped[str] = mapped_column(String(80), primary_key=True)
    login: Mapped[str] = mapped_column(String(50), index=True)
    csrf: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[str] = mapped_column(String(30), default="")
    expires_at: Mapped[str] = mapped_column(String(30), index=True, default="")


class SampleRequest(Base):
    __tablename__ = "sample_request"
    code: Mapped[str] = mapped_column(String(20), primary_key=True)
    title: Mapped[str] = mapped_column(String(300))
    project_id: Mapped[str] = mapped_column(String(200), index=True, default="")
    author_login: Mapped[str] = mapped_column(String(50), index=True, default="")
    state: Mapped[str] = mapped_column(String(20), index=True, default="draft")
    note: Mapped[str] = mapped_column(Text, default="")
    # протокол приготовления — один файл на заявку
    protocol_name: Mapped[str] = mapped_column(String(300), default="")
    protocol_path: Mapped[str] = mapped_column(String(500), default="")
    protocol_sha256: Mapped[str] = mapped_column(String(64), default="")
    protocol_size: Mapped[int] = mapped_column(Integer, default=0)
    protocol_mime: Mapped[str] = mapped_column(String(100), default="")
    created_at: Mapped[str] = mapped_column(String(30), default="")
    updated_at: Mapped[str] = mapped_column(String(30), index=True, default="")
    submitted_at: Mapped[str] = mapped_column(String(30), default="")
    decided_at: Mapped[str] = mapped_column(String(30), default="")
    decided_by: Mapped[str] = mapped_column(String(50), default="")


class RequestItem(Base):
    __tablename__ = "request_item"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_code: Mapped[str] = mapped_column(String(20), index=True)
    cipher: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20), default="sample")
    sample_date: Mapped[str] = mapped_column(String(20), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    sample_id: Mapped[str | None] = mapped_column(String(40), index=True, nullable=True)


class Comment(Base):
    __tablename__ = "comment"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_code: Mapped[str] = mapped_column(String(20), index=True)
    author_login: Mapped[str] = mapped_column(String(50), default="")
    text: Mapped[str] = mapped_column(Text, default="")
    kind: Mapped[str] = mapped_column(String(20), default="comment")
    created_at: Mapped[str] = mapped_column(String(30), default="")


class RequestEvent(Base):
    __tablename__ = "request_event"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_code: Mapped[str] = mapped_column(String(20), index=True)
    actor_login: Mapped[str] = mapped_column(String(50), default="")
    action: Mapped[str] = mapped_column(String(40), default="")
    details: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[str] = mapped_column(String(30), default="")

