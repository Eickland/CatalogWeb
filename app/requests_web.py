"""Заявки на новые пробы: создание, проверка, одобрение, учёт съёмок.

Поток: сотрудник создаёт заявку с образцами и протоколом приготовления →
оператор одобряет или отклоняет с комментарием → при одобрении в каталоге
создаются пробы (`stage=awaiting_run`) → после съёмки оператор отмечает их
снятыми. Каталог — источник истины по новым `sample_id`.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import secrets
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from . import auth, config
from .db import get_db
from .models import (Comment, Project, RequestEvent, RequestItem, Sample, SampleRequest,
                     SessionRec, User)
from .templating import page_root, render

router = APIRouter()

ALLOWED_EXT = {".pdf", ".docx", ".xlsx", ".csv", ".txt"}
MIME = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".csv": "text/csv",
    ".txt": "text/plain",
}
STATE_ORDER = ("draft", "submitted", "approved", "rejected", "withdrawn", "done")
ACTIVE_STATES = ("submitted", "approved")


class UploadError(Exception):
    pass


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------- helpers


def _user(request: Request, *roles: str):
    user = getattr(request.state, "user", None)
    if user is None:
        raise HTTPException(401, "нужен вход")
    if roles and user.role not in roles:
        raise HTTPException(403, "недостаточно прав")
    return user


def _csrf(request: Request, token: str) -> None:
    if getattr(request.state, "session_token", None) and token != request.state.csrf:
        raise HTTPException(403, "форма устарела — обновите страницу и повторите")


def _redirect(request: Request, path: str, **params):
    url = page_root(request) + path
    clean = {k: v for k, v in params.items() if v}
    if clean:
        url += "?" + urlencode(clean)
    return RedirectResponse(url, status_code=303)


def _get_request(db: Session, code: str) -> SampleRequest:
    req = db.get(SampleRequest, code)
    if req is None:
        raise HTTPException(404, "заявка не найдена")
    return req


def _items(db: Session, code: str) -> List[RequestItem]:
    return list(db.scalars(select(RequestItem).where(RequestItem.request_code == code)
                           .order_by(RequestItem.id)).all())


def _event(db: Session, code: str, actor: str, action: str, details: str = "") -> None:
    db.add(RequestEvent(request_code=code, actor_login=actor, action=action,
                        details=details, created_at=now()))


def _user_names(db: Session) -> Dict[str, str]:
    return {u.login: (u.name or u.login) for u in db.scalars(select(User)).all()}


def _next_request_code(db: Session) -> str:
    top = 0
    for code in db.scalars(select(SampleRequest.code)).all():
        if code.startswith("RQ-"):
            try:
                top = max(top, int(code[3:]))
            except ValueError:
                pass
    return f"RQ-{top + 1:04d}"


def _next_sample_number(db: Session) -> int:
    top = 0
    for sid in db.scalars(select(Sample.sample_id).where(Sample.sample_id.like("S-%"))).all():
        try:
            top = max(top, int(sid[2:]))
        except (ValueError, TypeError):
            pass
    return top + 1


def _collect_form(title: str, project_id: str, note: str, ciphers: List[str],
                  kinds: List[str], dates: List[str], descs: List[str]):
    rows = max(len(ciphers), len(kinds), len(dates), len(descs))
    items = []
    for i in range(rows):
        cipher = (ciphers[i] if i < len(ciphers) else "").strip()
        if not cipher:
            continue
        items.append({
            "cipher": cipher,
            "kind": (kinds[i] if i < len(kinds) else "sample").strip() or "sample",
            "sample_date": (dates[i] if i < len(dates) else "").strip(),
            "description": (descs[i] if i < len(descs) else "").strip(),
        })
    values = {"title": title.strip(), "project_id": project_id.strip(),
              "note": note.strip(), "items": items or [{}]}
    return values, items


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _validate(db: Session, values: Dict[str, Any], items: List[Dict[str, str]],
              exclude_code: Optional[str] = None) -> List[str]:
    errors: List[str] = []
    if not values["title"]:
        errors.append("Укажите название заявки.")
    project = values["project_id"]
    if not project:
        errors.append("Выберите проект.")
    elif db.get(Project, project) is None:
        errors.append("Проект не найден.")
    if not items:
        errors.append("Добавьте хотя бы одну пробу.")
    seen = set()
    for it in items:
        cipher = it["cipher"]
        if len(cipher) > 200:
            errors.append(f"Слишком длинный шифр: {cipher[:40]}…")
        if it["kind"] not in ("sample", "blank"):
            errors.append(f"Неизвестный тип пробы у «{cipher}».")
        if it["sample_date"] and not _DATE_RE.match(it["sample_date"]):
            errors.append(f"Дата у «{cipher}» должна быть в формате ГГГГ-ММ-ДД.")
        key = (cipher.lower(), it["kind"], it["sample_date"])
        if key in seen:
            errors.append(f"Проба «{cipher}» повторяется в заявке.")
        seen.add(key)

    if errors or not project or db.get(Project, project) is None:
        return errors

    # дубли среди уже существующих проб каталога
    for it in items:
        cond = [Sample.project_id == project, func.lower(Sample.name) == it["cipher"].lower()]
        if it["sample_date"]:
            cond.append(Sample.sample_date == it["sample_date"])
        if db.scalar(select(func.count()).select_from(Sample).where(*cond)):
            errors.append(f"Проба «{it['cipher']}» уже есть в каталоге "
                          f"(проект {project}, дата {it['sample_date'] or '—'}).")

    # дубли в других активных заявках
    for it in items:
        stmt = (select(SampleRequest.code)
                .join(RequestItem, RequestItem.request_code == SampleRequest.code)
                .where(SampleRequest.project_id == project,
                       SampleRequest.state.in_(ACTIVE_STATES),
                       func.lower(RequestItem.cipher) == it["cipher"].lower()))
        if exclude_code:
            stmt = stmt.where(SampleRequest.code != exclude_code)
        codes = list(db.scalars(stmt).all())
        if codes:
            errors.append(f"«{it['cipher']}» уже заявлена в {codes[0]}.")
    return errors


def _sample_duplicates(db: Session, project: str, items: List[Dict[str, str]]) -> List[str]:
    out = []
    for it in items:
        cond = [Sample.project_id == project, func.lower(Sample.name) == it["cipher"].lower()]
        if it["sample_date"]:
            cond.append(Sample.sample_date == it["sample_date"])
        if db.scalar(select(func.count()).select_from(Sample).where(*cond)):
            out.append(it["cipher"])
    return out


# ---------------------------------------------------------------- протокол


def _safe_name(name: str) -> str:
    name = Path(name or "").name.strip()
    name = re.sub(r"[\x00-\x1f\x7f]", "", name)
    return name[:200] or "protocol"


def _check_content(path: Path, ext: str) -> None:
    if ext == ".pdf":
        with path.open("rb") as fh:
            if fh.read(5) != b"%PDF-":
                raise UploadError("Файл не похож на PDF.")
    elif ext in (".docx", ".xlsx"):
        if not zipfile.is_zipfile(path):
            raise UploadError("Файл не похож на документ Office (ожидается zip).")
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
        marker = "word/document.xml" if ext == ".docx" else "xl/workbook.xml"
        if marker not in names:
            raise UploadError(f"Внутри {ext} нет {marker} — это не Word/Excel документ.")
    else:  # csv/txt
        data = path.read_bytes()[:2_000_000]
        if b"\x00" in data:
            raise UploadError("Текстовый файл содержит двоичные данные.")
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                data.decode("cp1251")
            except UnicodeDecodeError as exc:
                raise UploadError("Не удалось прочитать файл как UTF-8 или CP1251.") from exc


async def _save_protocol(code: str, upload: UploadFile) -> Dict[str, Any]:
    name = _safe_name(upload.filename or "")
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED_EXT:
        raise UploadError("Допустимы только PDF, DOCX, XLSX, CSV, TXT.")
    limit = config.PROTOCOL_MAX_MB * 1024 * 1024
    folder = config.DATA_PATH / "requests" / code
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".{secrets.token_hex(8)}.part"
    size = 0
    try:
        with tmp.open("wb") as fh:
            while True:
                chunk = await upload.read(65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    raise UploadError(f"Файл больше {config.PROTOCOL_MAX_MB} МБ.")
                fh.write(chunk)
        if not size:
            raise UploadError("Пустой файл.")
        _check_content(tmp, ext)
        sha = hashlib.sha256(tmp.read_bytes()).hexdigest()
        dest = folder / f"{sha}{ext}"
        tmp.replace(dest)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise
    return {
        "name": name,
        "path": str(dest.relative_to(config.DATA_PATH)),
        "sha256": sha,
        "size": size,
        "mime": MIME.get(ext, "application/octet-stream"),
    }


# ---------------------------------------------------------------- страницы


@router.get("/requests")
def requests_page(request: Request, state: str = "", project: str = "", mine: str = "",
                  db: Session = Depends(get_db)):
    user = _user(request)
    stmt = select(SampleRequest).order_by(desc(SampleRequest.updated_at), desc(SampleRequest.code))
    if state in STATE_ORDER:
        stmt = stmt.where(SampleRequest.state == state)
    if project:
        stmt = stmt.where(SampleRequest.project_id == project)
    if mine:
        stmt = stmt.where(SampleRequest.author_login == user.login)
    rows = list(db.scalars(stmt.limit(500)).all())
    item_counts = dict(db.execute(select(RequestItem.request_code, func.count())
                                  .group_by(RequestItem.request_code)).all())
    counts = dict(db.execute(select(SampleRequest.state, func.count())
                             .group_by(SampleRequest.state)).all())
    projects = db.scalars(select(Project).order_by(Project.name)).all()
    names = _user_names(db)
    return render(request, "requests.html", {
        "rows": rows, "item_counts": item_counts, "counts": counts,
        "projects": projects, "names": names,
        "f_state": state, "f_project": project, "f_mine": mine,
        "is_operator": user.role in ("operator", "admin"),
    })


@router.get("/requests/new")
def new_request_page(request: Request, db: Session = Depends(get_db)):
    _user(request)
    projects = db.scalars(select(Project).order_by(Project.name)).all()
    values = {"title": "", "project_id": "", "note": "", "items": [{}]}
    return render(request, "request_form.html", {
        "values": values, "errors": [], "mode": "new", "code": "",
        "projects": projects, "has_protocol": False, "protocol_name": "",
    })


@router.post("/requests")
async def create_request(
    request: Request,
    title: str = Form(""),
    project_id: str = Form(""),
    note: str = Form(""),
    cipher: List[str] = Form([]),
    kind: List[str] = Form([]),
    sample_date: List[str] = Form([]),
    description: List[str] = Form([]),
    protocol: Optional[UploadFile] = File(None),
    action: str = Form("draft"),
    csrf: str = Form(""),
    db: Session = Depends(get_db),
):
    user = _user(request)
    _csrf(request, csrf)
    values, items = _collect_form(title, project_id, note, cipher, kind, sample_date, description)
    errors = _validate(db, values, items)
    want_submit = action == "submit"
    has_file = protocol is not None and bool(protocol.filename)
    if want_submit and not has_file:
        errors.append("Для отправки на проверку приложите протокол приготовления.")

    projects = db.scalars(select(Project).order_by(Project.name)).all()
    if errors:
        return render(request, "request_form.html", {
            "values": values, "errors": errors, "mode": "new", "code": "",
            "projects": projects, "has_protocol": False, "protocol_name": "",
        }, status_code=400)

    code = _next_request_code(db)
    file_meta = None
    if protocol is not None and protocol.filename:
        try:
            file_meta = await _save_protocol(code, protocol)
        except UploadError as exc:
            return render(request, "request_form.html", {
                "values": values, "errors": [str(exc)], "mode": "new", "code": "",
                "projects": projects, "has_protocol": False, "protocol_name": "",
            }, status_code=400)

    stamp = now()
    req = SampleRequest(
        code=code, title=values["title"], project_id=values["project_id"],
        author_login=user.login, state="submitted" if want_submit else "draft",
        note=values["note"], created_at=stamp, updated_at=stamp,
        submitted_at=stamp if want_submit else "",
    )
    if file_meta:
        req.protocol_name = file_meta["name"]
        req.protocol_path = file_meta["path"]
        req.protocol_sha256 = file_meta["sha256"]
        req.protocol_size = file_meta["size"]
        req.protocol_mime = file_meta["mime"]
    db.add(req)
    for it in items:
        db.add(RequestItem(request_code=code, cipher=it["cipher"], kind=it["kind"],
                           sample_date=it["sample_date"], description=it["description"]))
    _event(db, code, user.login, "created", "черновик")
    if want_submit:
        _event(db, code, user.login, "submitted", f"образцов: {len(items)}")
    db.commit()
    return _redirect(request, f"/requests/{code}", msg="Заявка создана")


@router.get("/requests/{code}/edit")
def edit_request_page(request: Request, code: str, db: Session = Depends(get_db)):
    user = _user(request)
    req = _get_request(db, code)
    if user.login != req.author_login or req.state not in ("draft", "rejected"):
        raise HTTPException(403, "редактировать можно только свою черновик/отклонённую заявку")
    projects = db.scalars(select(Project).order_by(Project.name)).all()
    values = {"title": req.title, "project_id": req.project_id, "note": req.note,
              "items": [{"cipher": i.cipher, "kind": i.kind, "sample_date": i.sample_date,
                         "description": i.description} for i in _items(db, code)] or [{}]}
    return render(request, "request_form.html", {
        "values": values, "errors": [], "mode": "edit", "code": code,
        "projects": projects, "has_protocol": bool(req.protocol_path),
        "protocol_name": req.protocol_name,
    })


@router.post("/requests/{code}")
async def update_request(
    request: Request,
    code: str,
    title: str = Form(""),
    project_id: str = Form(""),
    note: str = Form(""),
    cipher: List[str] = Form([]),
    kind: List[str] = Form([]),
    sample_date: List[str] = Form([]),
    description: List[str] = Form([]),
    protocol: Optional[UploadFile] = File(None),
    action: str = Form("draft"),
    csrf: str = Form(""),
    db: Session = Depends(get_db),
):
    user = _user(request)
    _csrf(request, csrf)
    req = _get_request(db, code)
    if user.login != req.author_login or req.state not in ("draft", "rejected"):
        raise HTTPException(403, "редактировать можно только свою черновик/отклонённую заявку")

    values, items = _collect_form(title, project_id, note, cipher, kind, sample_date, description)
    errors = _validate(db, values, items, exclude_code=code)
    want_submit = action == "submit"
    has_file = protocol is not None and bool(protocol.filename)
    if want_submit and not req.protocol_path and not has_file:
        errors.append("Для отправки на проверку приложите протокол приготовления.")

    projects = db.scalars(select(Project).order_by(Project.name)).all()
    if errors:
        return render(request, "request_form.html", {
            "values": values, "errors": errors, "mode": "edit", "code": code,
            "projects": projects, "has_protocol": bool(req.protocol_path),
            "protocol_name": req.protocol_name,
        }, status_code=400)

    if protocol is not None and protocol.filename:
        try:
            meta = await _save_protocol(code, protocol)
        except UploadError as exc:
            return render(request, "request_form.html", {
                "values": values, "errors": [str(exc)], "mode": "edit", "code": code,
                "projects": projects, "has_protocol": bool(req.protocol_path),
                "protocol_name": req.protocol_name,
            }, status_code=400)
        req.protocol_name, req.protocol_path = meta["name"], meta["path"]
        req.protocol_sha256, req.protocol_size = meta["sha256"], meta["size"]
        req.protocol_mime = meta["mime"]

    req.title, req.project_id, req.note = values["title"], values["project_id"], values["note"]
    req.updated_at = now()
    db.execute(RequestItem.__table__.delete().where(RequestItem.request_code == code))
    for it in items:
        db.add(RequestItem(request_code=code, cipher=it["cipher"], kind=it["kind"],
                           sample_date=it["sample_date"], description=it["description"]))
    req.state = "submitted" if want_submit else "draft"
    if want_submit:
        req.submitted_at = now()
        _event(db, code, user.login, "submitted", f"образцов: {len(items)}")
    else:
        _event(db, code, user.login, "updated", "")
    db.commit()
    return _redirect(request, f"/requests/{code}", msg="Заявка обновлена")


@router.get("/requests/{code}/protocol")
def download_protocol(request: Request, code: str, db: Session = Depends(get_db)):
    _user(request)
    req = _get_request(db, code)
    if not req.protocol_path:
        raise HTTPException(404, "протокол не приложен")
    base = config.DATA_PATH.resolve()
    path = (config.DATA_PATH / req.protocol_path).resolve()
    if not path.is_relative_to(base) or not path.is_file():
        raise HTTPException(404, "файл недоступен")
    return FileResponse(path, media_type=req.protocol_mime or "application/octet-stream",
                        filename=req.protocol_name or path.name,
                        headers={"X-Content-Type-Options": "nosniff"})


@router.get("/requests/{code}")
def request_page(request: Request, code: str, msg: str = "", err: str = "",
                 db: Session = Depends(get_db)):
    user = _user(request)
    req = _get_request(db, code)
    rows = db.execute(
        select(RequestItem, Sample.stage)
        .outerjoin(Sample, Sample.sample_id == RequestItem.sample_id)
        .where(RequestItem.request_code == code).order_by(RequestItem.id)
    ).all()
    comments = db.scalars(select(Comment).where(Comment.request_code == code)
                          .order_by(Comment.id)).all()
    events = db.scalars(select(RequestEvent).where(RequestEvent.request_code == code)
                        .order_by(desc(RequestEvent.id)).limit(100)).all()
    names = _user_names(db)
    author = user.login == req.author_login
    perms = {
        "edit": author and req.state in ("draft", "rejected"),
        "submit": author and req.state in ("draft", "rejected"),
        "withdraw": author and req.state in ("draft", "submitted"),
        "decide": user.role in ("operator", "admin") and req.state == "submitted",
        "measure": user.role in ("operator", "admin") and req.state == "approved",
    }
    return render(request, "request.html", {
        "req": req, "rows": rows, "comments": comments, "events": events,
        "names": names, "perms": perms, "msg": msg, "err": err,
    })


# ---------------------------------------------------------------- действия


@router.post("/requests/{code}/submit")
def submit_request(request: Request, code: str, csrf: str = Form(""),
                   db: Session = Depends(get_db)):
    user = _user(request)
    _csrf(request, csrf)
    req = _get_request(db, code)
    if user.login != req.author_login or req.state not in ("draft", "rejected"):
        raise HTTPException(403, "нельзя отправить эту заявку")
    if not _items(db, code):
        return _redirect(request, f"/requests/{code}", err="В заявке нет проб.")
    if not req.protocol_path:
        return _redirect(request, f"/requests/{code}", err="Приложите протокол приготовления.")
    req.state = "submitted"
    req.submitted_at = now()
    req.updated_at = now()
    _event(db, code, user.login, "submitted", "")
    db.commit()
    return _redirect(request, f"/requests/{code}", msg="Заявка отправлена на проверку")


@router.post("/requests/{code}/withdraw")
def withdraw_request(request: Request, code: str, csrf: str = Form(""),
                     db: Session = Depends(get_db)):
    user = _user(request)
    _csrf(request, csrf)
    req = _get_request(db, code)
    if user.login != req.author_login or req.state not in ("draft", "submitted"):
        raise HTTPException(403, "нельзя отозвать эту заявку")
    req.state = "withdrawn"
    req.updated_at = now()
    _event(db, code, user.login, "withdrawn", "")
    db.commit()
    return _redirect(request, f"/requests/{code}", msg="Заявка отозвана")


@router.post("/requests/{code}/approve")
def approve_request(request: Request, code: str, csrf: str = Form(""),
                    db: Session = Depends(get_db)):
    user = _user(request, "operator", "admin")
    _csrf(request, csrf)
    req = _get_request(db, code)
    if req.state != "submitted":
        return _redirect(request, f"/requests/{code}", err="Одобрить можно только заявку на проверке.")
    items = _items(db, code)
    if not items:
        return _redirect(request, f"/requests/{code}", err="В заявке нет проб.")
    data = [{"cipher": i.cipher, "sample_date": i.sample_date} for i in items]
    dup = _sample_duplicates(db, req.project_id, data)
    if dup:
        return _redirect(request, f"/requests/{code}",
                         err="Уже есть в каталоге: " + ", ".join(dup))

    start = _next_sample_number(db)
    for offset, item in enumerate(items):
        sid = f"S-{start + offset:04d}"
        db.add(Sample(sample_id=sid, project_id=req.project_id, name=item.cipher,
                      kind=item.kind, sample_date=item.sample_date, status="active",
                      note=item.description, n_runs=0, stage="awaiting_run",
                      request_id=req.code))
        item.sample_id = sid
    req.state = "approved"
    req.decided_at = now()
    req.decided_by = user.login
    req.updated_at = now()
    _event(db, code, user.login, "approved", f"создано проб: {len(items)}")
    db.commit()
    return _redirect(request, f"/requests/{code}", msg=f"Заявка одобрена, создано проб: {len(items)}")


@router.post("/requests/{code}/reject")
def reject_request(request: Request, code: str, text: str = Form(""), csrf: str = Form(""),
                   db: Session = Depends(get_db)):
    user = _user(request, "operator", "admin")
    _csrf(request, csrf)
    req = _get_request(db, code)
    if req.state != "submitted":
        return _redirect(request, f"/requests/{code}", err="Отклонить можно только заявку на проверке.")
    text = text.strip()
    if not text:
        return _redirect(request, f"/requests/{code}", err="Опишите, что нужно исправить.")
    db.add(Comment(request_code=code, author_login=user.login, text=text,
                   kind="reject", created_at=now()))
    req.state = "rejected"
    req.decided_at = now()
    req.decided_by = user.login
    req.updated_at = now()
    _event(db, code, user.login, "rejected", text)
    db.commit()
    return _redirect(request, f"/requests/{code}", msg="Заявка отклонена, комментарий добавлен")


@router.post("/requests/{code}/comment")
def add_comment(request: Request, code: str, text: str = Form(""), csrf: str = Form(""),
                db: Session = Depends(get_db)):
    user = _user(request)
    _csrf(request, csrf)
    req = _get_request(db, code)
    text = text.strip()
    if not text:
        return _redirect(request, f"/requests/{code}", err="Пустой комментарий.")
    db.add(Comment(request_code=code, author_login=user.login, text=text,
                   kind="comment", created_at=now()))
    _event(db, code, user.login, "comment", "")
    db.commit()
    return _redirect(request, f"/requests/{code}", msg="Комментарий добавлен")


@router.post("/requests/{code}/measured")
def mark_measured(request: Request, code: str, item_id: List[str] = Form([]),
                  csrf: str = Form(""), db: Session = Depends(get_db)):
    user = _user(request, "operator", "admin")
    _csrf(request, csrf)
    req = _get_request(db, code)
    if req.state not in ("approved",):
        return _redirect(request, f"/requests/{code}", err="Отметить съёмку можно только у одобренной заявки.")
    items = _items(db, code)
    target = {int(x) for x in item_id if x.isdigit()} if item_id else {i.id for i in items}
    changed = 0
    for item in items:
        if item.id not in target or not item.sample_id:
            continue
        sample = db.get(Sample, item.sample_id)
        if sample is not None and sample.stage == "awaiting_run":
            sample.stage = "measured"
            changed += 1
    if not changed:
        return _redirect(request, f"/requests/{code}", err="Нет проб в статусе «ожидает съёмки».")

    remaining = 0
    for item in items:
        sample = db.get(Sample, item.sample_id) if item.sample_id else None
        if sample is None or sample.stage not in ("measured", "registered"):
            remaining += 1
    if remaining == 0:
        req.state = "done"
    req.updated_at = now()
    _event(db, code, user.login, "measured", f"отмечено проб: {changed}")
    db.commit()
    msg = f"Отмечено снятыми: {changed}"
    if remaining == 0:
        msg += "; заявка завершена"
    return _redirect(request, f"/requests/{code}", msg=msg)


# ---------------------------------------------------------------- выгрузка


@router.get("/api/exports/pending.csv")
def export_pending(request: Request, db: Session = Depends(get_db)):
    user = getattr(request.state, "user", None)
    api_key_ok = getattr(request.state, "api_key", False)
    if not api_key_ok and (user is None or user.role not in ("operator", "admin")):
        raise HTTPException(401, "нужен ключ API или вход оператора")
    rows = db.execute(
        select(Sample, SampleRequest)
        .join(SampleRequest, SampleRequest.code == Sample.request_id)
        .where(Sample.stage == "awaiting_run")
        .order_by(Sample.sample_id)
    ).all()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["sample_id", "cipher", "project_id", "kind", "date", "request", "stage"])
    for sample, req in rows:
        writer.writerow([sample.sample_id, sample.name, sample.project_id, sample.kind,
                         sample.sample_date, req.code, sample.stage])
    return Response(buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="pending_samples.csv"',
                             "X-Content-Type-Options": "nosniff"})


# ---------------------------------------------------------------- пользователи


def _admin_count(db: Session) -> int:
    return int(db.scalar(select(func.count()).select_from(User)
                         .where(User.role == "admin", User.active == 1)) or 0)


@router.get("/users")
def users_page(request: Request, msg: str = "", err: str = "", db: Session = Depends(get_db)):
    _user(request, "admin")
    users = db.scalars(select(User).order_by(User.role, User.login)).all()
    return render(request, "users.html", {
        "users": users, "msg": msg, "err": err,
        "bootstrap": auth.user_count(db) == 0,
    })


@router.post("/users")
def create_user(request: Request, login: str = Form(""), name: str = Form(""),
                role: str = Form("requester"), password: str = Form(""),
                csrf: str = Form(""), db: Session = Depends(get_db)):
    admin = _user(request, "admin")
    _csrf(request, csrf)
    login = login.strip().lower()
    bootstrap = auth.user_count(db) == 0
    if bootstrap:
        role = "admin"
    if not re.fullmatch(r"[a-z0-9._-]{3,50}", login):
        return _redirect(request, "/users", err="Логин: 3–50 символов, латиница, цифры, . _ -")
    if role not in auth.ROLES:
        return _redirect(request, "/users", err="Неизвестная роль.")
    if len(password) < 6:
        return _redirect(request, "/users", err="Пароль не короче 6 символов.")
    if db.get(User, login) is not None:
        return _redirect(request, "/users", err="Такой логин уже занят.")
    db.add(User(login=login, name=name.strip() or login, role=role,
                password_hash=auth.hash_password(password), active=1, created_at=now()))
    db.commit()
    if bootstrap:
        # после создания первого пользователя открытый режим заканчивается —
        # сразу входим под ним, чтобы не потерять доступ
        rec = auth.create_session(db, login)
        response = _redirect(request, "/requests", msg="Администратор создан, вы вошли")
        response.set_cookie(auth.SESSION_COOKIE, rec.token, httponly=True, samesite="lax",
                            max_age=config.SESSION_DAYS * 86400,
                            secure=request.url.scheme == "https")
        return response
    return _redirect(request, "/users", msg=f"Пользователь {login} создан")


@router.post("/users/{login}/password")
def reset_password(request: Request, login: str, password: str = Form(""),
                   csrf: str = Form(""), db: Session = Depends(get_db)):
    _user(request, "admin")
    _csrf(request, csrf)
    user = db.get(User, login)
    if user is None:
        return _redirect(request, "/users", err="Пользователь не найден.")
    if len(password) < 6:
        return _redirect(request, "/users", err="Пароль не короче 6 символов.")
    user.password_hash = auth.hash_password(password)
    for rec in db.scalars(select(SessionRec).where(SessionRec.login == login)).all():
        db.delete(rec)
    db.commit()
    return _redirect(request, "/users", msg=f"Пароль {login} изменён")


@router.post("/users/{login}/toggle")
def toggle_user(request: Request, login: str, csrf: str = Form(""),
                db: Session = Depends(get_db)):
    admin = _user(request, "admin")
    _csrf(request, csrf)
    user = db.get(User, login)
    if user is None:
        return _redirect(request, "/users", err="Пользователь не найден.")
    if user.login == admin.login:
        return _redirect(request, "/users", err="Нельзя отключить себя.")
    if user.active and user.role == "admin" and _admin_count(db) <= 1:
        return _redirect(request, "/users", err="Нельзя отключить последнего администратора.")
    user.active = 0 if user.active else 1
    if not user.active:
        for rec in db.scalars(select(SessionRec).where(SessionRec.login == login)).all():
            db.delete(rec)
    db.commit()
    return _redirect(request, "/users", msg=f"{login}: {'включён' if user.active else 'отключён'}")
