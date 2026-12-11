"""Мягкая миграция старой БД (без stage/request_id) и первичный админ."""
import importlib.util
import sqlite3
import sys
from pathlib import Path

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app import auth, config
from app.db import Base
from app.migrate import ensure_schema

ROOT = Path(__file__).resolve().parents[1]


def test_ensure_schema_adds_columns(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.sqlite'}")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE sample (sample_id VARCHAR(40) PRIMARY KEY, project_id VARCHAR(200),"
            " name VARCHAR(300), kind VARCHAR(20), sample_date VARCHAR(20),"
            " status VARCHAR(30), note TEXT, n_runs INTEGER)"
        ))
        conn.execute(text(
            "INSERT INTO sample VALUES ('S-0001','P','X','sample','','active','',0)"
        ))

    ensure_schema(engine)

    columns = {c["name"] for c in inspect(engine).get_columns("sample")}
    assert {"stage", "request_id"} <= columns
    with engine.connect() as conn:
        assert conn.execute(text("SELECT stage FROM sample")).scalar() == "registered"


def test_seed_script_into_new_schema(tmp_path, monkeypatch):
    """Импорт старого каталога в БД с новой схемой не падает на NOT NULL stage."""
    source = tmp_path / "src.sqlite"
    with sqlite3.connect(source) as con:
        con.executescript(
            "CREATE TABLE project (project_id TEXT PRIMARY KEY, name TEXT);"
            "CREATE TABLE sample (sample_id TEXT PRIMARY KEY, project_id TEXT,"
            " name TEXT, kind TEXT, sample_date TEXT, status TEXT, note TEXT, n_runs INTEGER);"
            "CREATE TABLE run (run_id TEXT PRIMARY KEY, sample_id TEXT, fid_sha256 TEXT,"
            " run_date TEXT, status TEXT, note TEXT);"
            "INSERT INTO project VALUES ('P','Проект');"
            "INSERT INTO sample VALUES ('S-0001','P','X','sample','','active','',0);"
        )

    target = tmp_path / "dst.sqlite"
    engine = create_engine(f"sqlite:///{target}")
    Base.metadata.create_all(engine)
    engine.dispose()

    spec = importlib.util.spec_from_file_location("seed_mod", ROOT / "scripts" / "seed_from_catalog.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(sys, "argv", ["seed", "--source", str(source), "--target", str(target)])
    assert module.main() == 0

    with sqlite3.connect(target) as con:
        assert con.execute("SELECT stage FROM sample").fetchone()[0] == "registered"
        assert con.execute("SELECT COUNT(*) FROM project").fetchone()[0] == 1


def test_seed_default_admin(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'users.sqlite'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)

    monkeypatch.setattr(config, "WEB_PASSWORD", "secret")
    monkeypatch.setattr(config, "WEB_USER", "lab")
    with Session() as db:
        auth.seed_default_admin(db)
        user = auth.authenticate(db, "lab", "secret")
        assert user is not None and user.role == "admin"
        assert auth.authenticate(db, "lab", "wrong") is None

        # второй запуск не создаёт дублей
        auth.seed_default_admin(db)
        assert auth.user_count(db) == 1
