"""Схема каталога.

Совпадает с `Main_db/index/catalog.sqlite`, поэтому существующий каталог
импортируется один-в-один, без конвертации.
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
