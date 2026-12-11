"""Заявки на новые пробы: полный цикл, проверки, роли и CSRF."""
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import auth, config
from app.db import SessionLocal
from app.main import app
from app.models import Comment, RequestItem, Sample, SampleRequest, SessionRec, User


@pytest.fixture()
def client():
    return TestClient(app)


def _pdf() -> bytes:
    return b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


def _code(resp) -> str:
    location = resp.headers["location"]
    return location.split("?")[0].rstrip("/").split("/")[-1]


def _submit(client, ciphers, project="KNP-2026", date="2026-12-01",
            file_name="protocol.pdf", content=_pdf(), csrf=""):
    data = {"title": "Тестовая заявка", "project_id": project, "note": "",
            "action": "submit", "csrf": csrf,
            "cipher": list(ciphers), "kind": ["sample"] * len(ciphers),
            "sample_date": [date] * len(ciphers), "description": [""] * len(ciphers)}
    files = {"protocol": (file_name, content, "application/octet-stream")} if content is not None else None
    return client.post("/requests", data=data, files=files, follow_redirects=False)


def _csrf(html: str) -> str:
    match = re.search(r'name="csrf" value="([^"]*)"', html)
    assert match, "в форме нет csrf-токена"
    return match.group(1)


def test_lifecycle_submit_approve_measure(client):
    r = _submit(client, ["NEW-LC-1", "NEW-LC-2"])
    assert r.status_code == 303, r.text
    code = _code(r)

    with SessionLocal() as db:
        req = db.get(SampleRequest, code)
        assert req.state == "submitted"
        assert req.protocol_name == "protocol.pdf"
        path = config.DATA_PATH / req.protocol_path
        assert path.is_file() and path.read_bytes().startswith(b"%PDF")

    page = client.get(f"/requests/{code}")
    assert page.status_code == 200
    assert "NEW-LC-1" in page.text
    assert "На проверке" in page.text

    # протокол скачивается
    proto = client.get(f"/requests/{code}/protocol")
    assert proto.status_code == 200
    assert proto.content.startswith(b"%PDF")
    assert "attachment" in proto.headers["content-disposition"]

    r = client.post(f"/requests/{code}/approve", data={"csrf": ""}, follow_redirects=False)
    assert r.status_code == 303
    with SessionLocal() as db:
        req = db.get(SampleRequest, code)
        assert req.state == "approved"
        items = db.scalars(select(RequestItem).where(RequestItem.request_code == code)).all()
        sids = [i.sample_id for i in items]
        assert len(set(sids)) == 2
        for sid in sids:
            sample = db.get(Sample, sid)
            assert sample.stage == "awaiting_run"
            assert sample.request_id == code
            assert sample.name.startswith("NEW-LC-")

    exported = client.get("/api/exports/pending.csv")
    assert exported.status_code == 200
    assert sids[0] in exported.text
    assert "sample_id" in exported.text

    r = client.post(f"/requests/{code}/measured", data={"csrf": ""}, follow_redirects=False)
    assert r.status_code == 303
    with SessionLocal() as db:
        assert db.get(SampleRequest, code).state == "done"
        for item in db.scalars(select(RequestItem).where(RequestItem.request_code == code)):
            assert db.get(Sample, item.sample_id).stage == "measured"


def test_validation(client):
    # без протокола отправлять нельзя
    r = _submit(client, ["VAL-1"], content=None)
    assert r.status_code == 400
    assert "протокол" in r.text.lower()

    # недопустимый тип файла
    r = _submit(client, ["VAL-2"], file_name="virus.exe", content=b"MZ\x90\x00")
    assert r.status_code == 400
    assert "PDF" in r.text or "Допустимы" in r.text

    # битый PDF
    r = _submit(client, ["VAL-3"], content=b"not a pdf")
    assert r.status_code == 400

    # пустой список проб
    data = {"title": "Пустая", "project_id": "KNP-2026", "action": "submit",
            "csrf": "", "cipher": [], "kind": [], "sample_date": [], "description": []}
    r = client.post("/requests", data=data,
                    files={"protocol": ("p.pdf", _pdf(), "application/pdf")},
                    follow_redirects=False)
    assert r.status_code == 400
    assert "хотя бы одну" in r.text

    # дубль внутри заявки
    r = _submit(client, ["DUP-1", "DUP-1"])
    assert r.status_code == 400
    assert "повторяется" in r.text

    # дубль с существующей пробой каталога (S-0001: BC-1-2_000001, 2026-09-25)
    r = _submit(client, ["BC-1-2_000001"], date="2026-09-25")
    assert r.status_code == 400
    assert "уже есть в каталоге" in r.text


def test_reject_and_resubmit(client):
    r = _submit(client, ["REJ-1"])
    code = _code(r)

    # отклонение без комментария не проходит
    r = client.post(f"/requests/{code}/reject", data={"csrf": "", "text": ""},
                    follow_redirects=False)
    assert r.status_code == 303
    assert "err=" in r.headers["location"]
    with SessionLocal() as db:
        assert db.get(SampleRequest, code).state == "submitted"

    r = client.post(f"/requests/{code}/reject",
                    data={"csrf": "", "text": "Приложите протокол приготовления"},
                    follow_redirects=False)
    assert r.status_code == 303
    with SessionLocal() as db:
        req = db.get(SampleRequest, code)
        assert req.state == "rejected"
        kinds = [c.kind for c in db.scalars(select(Comment).where(Comment.request_code == code))]
        assert "reject" in kinds

    # автор может открыть правку и отправить заново
    assert client.get(f"/requests/{code}/edit").status_code == 200
    r = client.post(f"/requests/{code}/submit", data={"csrf": ""}, follow_redirects=False)
    assert r.status_code == 303
    with SessionLocal() as db:
        assert db.get(SampleRequest, code).state == "submitted"


def test_withdraw(client):
    data = {"title": "Черновик", "project_id": "KNP-2026", "action": "draft",
            "csrf": "", "cipher": ["WD-1"], "kind": ["sample"],
            "sample_date": ["2026-12-02"], "description": [""]}
    r = client.post("/requests", data=data,
                    files={"protocol": ("p.pdf", _pdf(), "application/pdf")},
                    follow_redirects=False)
    assert r.status_code == 303
    code = _code(r)
    r = client.post(f"/requests/{code}/withdraw", data={"csrf": ""}, follow_redirects=False)
    assert r.status_code == 303
    with SessionLocal() as db:
        assert db.get(SampleRequest, code).state == "withdrawn"
    # отправлять отозванную нельзя
    r = client.post(f"/requests/{code}/submit", data={"csrf": ""}, follow_redirects=False)
    assert r.status_code == 403


def test_login_roles_and_csrf(client):
    with SessionLocal() as db:
        db.add(User(login="boss", name="Оператор", role="operator",
                    password_hash=auth.hash_password("secret1"), active=1, created_at=""))
        db.add(User(login="emp", name="Сотрудник", role="requester",
                    password_hash=auth.hash_password("secret1"), active=1, created_at=""))
        db.commit()
    try:
        # без входа — на логин
        r = client.get("/requests", follow_redirects=False)
        assert r.status_code == 303 and "/login" in r.headers["location"]

        r = client.post("/login", data={"login": "emp", "password": "secret1", "next": "/requests"},
                        follow_redirects=False)
        assert r.status_code == 303

        token = _csrf(client.get("/requests/new").text)
        r = _submit(client, ["ROLE-1"], csrf=token)
        assert r.status_code == 303
        code = _code(r)

        # без csrf действие отклоняется
        r = client.post(f"/requests/{code}/comment", data={"text": "привет"},
                        follow_redirects=False)
        assert r.status_code == 403

        # сотрудник не может одобрять
        r = client.post(f"/requests/{code}/approve", data={"csrf": _csrf(client.get(f"/requests/{code}").text)},
                        follow_redirects=False)
        assert r.status_code == 403

        # выход
        r = client.post("/logout", data={"csrf": token}, follow_redirects=False)
        assert r.status_code == 303

        # оператор входит и одобряет
        r = client.post("/login", data={"login": "boss", "password": "secret1", "next": "/requests"},
                        follow_redirects=False)
        assert r.status_code == 303
        page = client.get(f"/requests/{code}")
        assert "Одобрить" in page.text
        r = client.post(f"/requests/{code}/approve", data={"csrf": _csrf(page.text)},
                        follow_redirects=False)
        assert r.status_code == 303
        with SessionLocal() as db:
            assert db.get(SampleRequest, code).state == "approved"
    finally:
        with SessionLocal() as db:
            for rec in db.scalars(select(SessionRec)).all():
                db.delete(rec)
            for login in ("boss", "emp"):
                user = db.get(User, login)
                if user is not None:
                    db.delete(user)
            db.commit()


def test_export_requires_key_or_role(client, monkeypatch):
    monkeypatch.setattr(config, "API_KEY", "k-1")
    # без ключа и без пользователя в открытом режиме роль admin — доступ есть;
    # проверим, что с ключом тоже отдаётся CSV
    r = client.get("/api/exports/pending.csv", headers={"X-API-Key": "k-1"})
    assert r.status_code == 200
    assert "sample_id" in r.text
