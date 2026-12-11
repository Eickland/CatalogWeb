"""Мягкая миграция схемы: добавляет колонки, которых нет в старой БД.

SQLAlchemy create_all создаёт только отсутствующие таблицы, но не меняет
существующие. Поэтому поля, добавленные позже, досоздаются здесь.
"""
from __future__ import annotations

import logging

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

log = logging.getLogger("catalog.migrate")

_NEW_COLUMNS = {
    "sample": [
        ("stage", "VARCHAR(30) DEFAULT 'registered'"),
        ("request_id", "VARCHAR(20)"),
    ],
}


def ensure_schema(engine: Engine) -> None:
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    for table, columns in _NEW_COLUMNS.items():
        if table not in tables:
            continue
        existing = {c["name"] for c in inspector.get_columns(table)}
        for name, ddl in columns:
            if name in existing:
                continue
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
            log.info("Добавлена колонка %s.%s", table, name)

    # индексы для новых колонок (create_all индексы старых таблиц не трогает)
    with engine.begin() as conn:
        if "sample" in tables:
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_sample_stage ON sample (stage)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_sample_request ON sample (request_id)"))
