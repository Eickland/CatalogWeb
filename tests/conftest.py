"""Общая подготовка тестов: временная БД, тестовые данные."""
import os
import tempfile
from pathlib import Path

TMP_DIR = Path(tempfile.mkdtemp(prefix="catalogweb-test-"))
os.environ["DATA_PATH"] = str(TMP_DIR)
os.environ["WEB_PASSWORD"] = ""
os.environ["API_KEY"] = ""
os.environ["ROOT_PATH"] = ""

import pytest  # noqa: E402

from app.db import SessionLocal, init_db  # noqa: E402
from app.models import FileLocation, FileObject, Project, Run, Sample  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def database():
    init_db()
    with SessionLocal() as db:
        db.add_all([
            Project(project_id="KNP-2026", name="КНП-2026"),
            Project(project_id="BAIKAL", name="Байкал"),
            Sample(sample_id="S-0001", project_id="KNP-2026", name="BC-1-2_000001",
                   kind="sample", sample_date="2026-09-25", status="active", n_runs=1),
            Sample(sample_id="S-0002", project_id="KNP-2026", name="BC-1-3_000001",
                   kind="sample", sample_date="2026-09-25", status="needs_review",
                   n_runs=0, note="проверить"),
            Sample(sample_id="S-0003", project_id="BAIKAL", name="BLANK_2026_09_25",
                   kind="blank", sample_date="2026-09-25", status="active", n_runs=0),
            Run(run_id="R-00001", sample_id="S-0001",
                fid_sha256="87e8a909" + "0" * 56, run_date="2026-09-25", status="primary"),
            FileObject(sha256="87e8a909" + "0" * 56, size_bytes=1024 * 1024 * 300,
                       run_id="R-00001", kind="bundle"),
            FileLocation(sha256="87e8a909" + "0" * 56, node="home-pc", drive="D",
                         path=r"D:\lab\Main_db\raw\2026_09_25\BC-1-2_000001.d",
                         project="KNP-2026"),
        ])
        db.commit()
    yield
