#!/usr/bin/env python3
"""Переносит существующий каталог Main_db в CatalogWeb.

Источник — `Main_db/index/catalog.sqlite` (или любой каталог той же схемы).
Цель — `data/catalog.sqlite` сервиса. Операция идемпотентна: строки
перезаписываются по первичным ключам.

Пример:
    python scripts/seed_from_catalog.py \
        --source D:/lab/Main_db/index/catalog.sqlite \
        --target data/catalog.sqlite
"""
from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

DDL = """
CREATE TABLE IF NOT EXISTS project (
    project_id TEXT PRIMARY KEY,
    name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sample (
    sample_id TEXT PRIMARY KEY,
    project_id TEXT,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'sample',
    sample_date TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    note TEXT DEFAULT '',
    n_runs INTEGER NOT NULL DEFAULT 0,
    stage TEXT NOT NULL DEFAULT 'registered',
    request_id TEXT
);
CREATE TABLE IF NOT EXISTS run (
    run_id TEXT PRIMARY KEY,
    sample_id TEXT NOT NULL,
    fid_sha256 TEXT DEFAULT '',
    run_date TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'primary',
    note TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS file_object (
    sha256 TEXT PRIMARY KEY,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    n_members INTEGER NOT NULL DEFAULT 1,
    kind TEXT NOT NULL DEFAULT 'bundle',
    run_id TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    note TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS file_location (
    sha256 TEXT NOT NULL,
    node TEXT DEFAULT '',
    drive TEXT DEFAULT '',
    path TEXT NOT NULL,
    project TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    PRIMARY KEY (sha256, path)
);
CREATE TABLE IF NOT EXISTS alias (
    sha256 TEXT PRIMARY KEY,
    canonical_sha256 TEXT NOT NULL,
    reason TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_sample_project ON sample(project_id);
CREATE INDEX IF NOT EXISTS ix_sample_name ON sample(name);
CREATE INDEX IF NOT EXISTS ix_run_sample ON run(sample_id);
CREATE INDEX IF NOT EXISTS ix_run_fid ON run(fid_sha256);
CREATE INDEX IF NOT EXISTS ix_obj_run ON file_object(run_id);
CREATE INDEX IF NOT EXISTS ix_loc_sha ON file_location(sha256);
"""

TABLES = {
    "project": ["project_id", "name"],
    "sample": ["sample_id", "project_id", "name", "kind", "sample_date", "status",
               "note", "n_runs"],
    "run": ["run_id", "sample_id", "fid_sha256", "run_date", "status", "note"],
    "file_object": ["sha256", "size_bytes", "n_members", "kind", "run_id", "status",
                    "note"],
    "file_location": ["sha256", "node", "drive", "path", "project", "status"],
    "alias": ["sha256", "canonical_sha256", "reason"],
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True, help="catalog.sqlite из Main_db")
    ap.add_argument("--target", default="data/catalog.sqlite")
    ap.add_argument("--reset", action="store_true", help="Очистить целевые таблицы")
    args = ap.parse_args()

    src_path, dst_path = Path(args.source), Path(args.target)
    if not src_path.exists():
        raise SystemExit(f"нет источника: {src_path}")
    dst_path.parent.mkdir(parents=True, exist_ok=True)

    src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
    dst = sqlite3.connect(dst_path)
    dst.executescript(DDL)

    if args.reset:
        for table in TABLES:
            dst.execute(f"DELETE FROM {table}")
        dst.commit()

    for table, cols in TABLES.items():
        have = {r[1] for r in src.execute(f"PRAGMA table_info({table})")}
        if not have:
            print(f"  {table}: нет в источнике, пропуск")
            continue
        use = [c for c in cols if c in have]
        values_sql = ",".join("?" for _ in use)
        # в источнике нет stage — исторические пробы считаются зарегистрированными
        if table == "sample" and "stage" not in use:
            use_with_stage = use + ["stage"]
            values_sql += ",'registered'"
        else:
            use_with_stage = use
        rows = src.execute(f"SELECT {','.join(use)} FROM {table}").fetchall()
        if not rows:
            print(f"  {table}: 0")
            continue
        dst.executemany(
            f"INSERT OR REPLACE INTO {table} ({','.join(use_with_stage)}) "
            f"VALUES ({values_sql})",
            rows,
        )
        dst.commit()
        print(f"  {table}: {len(rows)}")

    dst.execute("UPDATE sample SET stage = 'registered' "
                "WHERE stage IS NULL OR stage = ''")

    counts = {t: dst.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}
    # чистим проекты без образцов и пересчитываем число съёмок
    dst.execute("DELETE FROM project WHERE project_id NOT IN "
                "(SELECT DISTINCT project_id FROM sample)")
    dst.execute("UPDATE sample SET n_runs = "
                "(SELECT COUNT(*) FROM run WHERE run.sample_id = sample.sample_id)")
    dst.commit()
    counts = {t: dst.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}
    print("итого:", counts)
    src.close()
    dst.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
