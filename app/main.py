"""CatalogWeb: каталог образцов и съёмок масс-спектров.

Читает `Main_db/index/catalog.sqlite` (или его копию) и отдаёт:
  * HTML-страницы: проекты, образцы, съёмки, поиск, заявки на новые пробы;
  * JSON API для msweb и скриптов.
"""
from __future__ import annotations

import base64
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote, unquote

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from . import auth, config
from .db import SessionLocal, engine, get_db, init_db
from .migrate import ensure_schema
from .models import Alias, FileLocation, FileObject, Project, Run, Sample, SampleRequest
from .requests_web import router as requests_router
from .templating import page_root, render, route_path


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    ensure_schema(engine)
    with SessionLocal() as db:
        auth.purge_expired(db)
        auth.seed_default_admin(db)
    yield


app = FastAPI(
    title=config.TITLE,
    version="1.1",
    lifespan=lifespan,
    root_path=config.ROOT_PATH,
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    redoc_url=None,
)

app.include_router(requests_router)


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    # Страховка: если процесс запущен без `uvicorn --root-path` (например,
    # вручную), префикс всё равно берём из конфигурации.
    if config.ROOT_PATH and not request.scope.get("root_path"):
        request.scope["root_path"] = config.ROOT_PATH
    path = route_path(request)
    if path.startswith("/static") or path in ("/api/health", "/login"):
        return await call_next(request)

    request.state.user = None
    request.state.session_token = None
    request.state.csrf = ""
    request.state.api_key = False

    # ключ API действует только на JSON API, но не открывает HTML-интерфейс
    if (path.startswith("/api/") and config.API_KEY
            and request.headers.get("x-api-key") == config.API_KEY):
        request.state.api_key = True
        request.state.nav_pending = 0
        return await call_next(request)

    nav_pending = 0
    user = None
    users_exist = False
    with SessionLocal() as db:
        token = request.cookies.get(auth.SESSION_COOKIE)
        if token:
            rec = auth.session_by_token(db, token)
            if rec is not None:
                user = auth.get_user(db, rec.login)
                if user is not None and user.active:
                    request.state.session_token = rec.token
                    request.state.csrf = rec.csrf
                else:
                    user = None
        users_exist = auth.user_count(db) > 0
        if user is not None and user.role in ("operator", "admin"):
            nav_pending = int(db.scalar(
                select(func.count()).select_from(SampleRequest)
                .where(SampleRequest.state == "submitted")) or 0)

    if user is not None:
        request.state.user = user
        request.state.nav_pending = nav_pending
        return await call_next(request)

    # аварийный вход админа по Basic (скрипты, восстановление доступа)
    if config.WEB_PASSWORD:
        header = request.headers.get("authorization", "")
        if header.startswith("Basic "):
            try:
                login, pwd = base64.b64decode(header[6:]).decode().split(":", 1)
                if login == config.WEB_USER and pwd == config.WEB_PASSWORD:
                    request.state.user = auth.VirtualUser(config.WEB_USER, "Администратор (Basic)", "admin")
                    request.state.nav_pending = nav_pending
                    return await call_next(request)
            except Exception:  # noqa: BLE001
                pass

    # открытый режим — только локальная разработка без пароля и без пользователей
    if not users_exist and not config.WEB_PASSWORD:
        request.state.user = auth.OPEN_USER
        request.state.nav_pending = nav_pending
        return await call_next(request)

    if path.startswith("/api/"):
        return JSONResponse({"detail": "unauthorized"}, status_code=401)
    nxt = path + (("?" + request.url.query) if request.url.query else "")
    return RedirectResponse(f"{page_root(request)}/login?next={quote(nxt, safe='/')}",
                            status_code=303)


app.mount("/static", StaticFiles(directory=str(Path(__file__).resolve().parent / "static")), name="static")


@app.get("/login", response_class=HTMLResponse, include_in_schema=False)
def login_page(request: Request, next: str = ""):
    if getattr(request.state, "user", None) is not None:
        return RedirectResponse(f"{page_root(request)}/requests", status_code=303)
    return render(request, "login.html", {"next": _safe_next(next), "error": ""})


@app.post("/login", include_in_schema=False)
def login_submit(request: Request, login: str = Form(""), password: str = Form(""),
                 next: str = Form(""), db: Session = Depends(get_db)):
    user = auth.authenticate(db, login, password)
    if user is None:
        return render(request, "login.html", {
            "next": _safe_next(next), "error": "Неверный логин или пароль",
            "login": login,
        }, status_code=401)
    rec = auth.create_session(db, user.login)
    root = page_root(request)
    target = _safe_next(next)
    if not target:
        target = root + "/requests"
    elif not (target == root or target.startswith(root + "/")):
        target = root + target
    response = RedirectResponse(target, status_code=303)
    response.set_cookie(auth.SESSION_COOKIE, rec.token, httponly=True, samesite="lax",
                        max_age=config.SESSION_DAYS * 86400,
                        secure=request.url.scheme == "https")
    return response


@app.post("/logout", include_in_schema=False)
def logout(request: Request, csrf: str = Form(""), db: Session = Depends(get_db)):
    token = request.cookies.get(auth.SESSION_COOKIE)
    if token:
        rec = auth.session_by_token(db, token)
        if rec is not None and getattr(request.state, "csrf", "") and csrf != request.state.csrf:
            raise HTTPException(403, "форма устарела — обновите страницу")
        auth.drop_session(db, token)
    response = RedirectResponse(f"{page_root(request)}/login", status_code=303)
    response.delete_cookie(auth.SESSION_COOKIE)
    return response


def _safe_next(value: str) -> str:
    value = unquote(value or "").strip()
    if value.startswith("/") and not value.startswith("//"):
        return value
    return ""


# ---------------------------------------------------------------- helpers

def project_counts(db: Session) -> List[Dict[str, Any]]:
    rows = db.execute(
        select(Project.project_id, Project.name,
               func.count(Sample.sample_id).label("n_samples"))
        .outerjoin(Sample, Sample.project_id == Project.project_id)
        .group_by(Project.project_id, Project.name)
        .order_by(func.count(Sample.sample_id).desc(), Project.name)
    ).all()
    runs = dict(db.execute(
        select(Sample.project_id, func.count(Run.run_id))
        .join(Run, Run.sample_id == Sample.sample_id)
        .group_by(Sample.project_id)
    ).all())
    return [{"project_id": r[0], "name": r[1], "n_samples": r[2],
             "n_runs": runs.get(r[0], 0)} for r in rows]


def stats(db: Session) -> Dict[str, Any]:
    def count(model, *where):
        stmt = select(func.count()).select_from(model)
        if where:
            stmt = stmt.where(*where)
        return int(db.scalar(stmt) or 0)

    by_status = dict(db.execute(
        select(Sample.status, func.count()).group_by(Sample.status)).all())
    by_project = project_counts(db)
    return {
        "samples": count(Sample, Sample.kind == "sample"),
        "blanks": count(Sample, Sample.kind == "blank"),
        "runs": count(Run),
        "files": count(FileObject),
        "locations": count(FileLocation),
        "aliases": count(Alias),
        "needs_review": count(Sample, Sample.status == "needs_review"),
        "awaiting_run": count(Sample, Sample.stage == "awaiting_run"),
        "measured": count(Sample, Sample.stage == "measured"),
        "requests_submitted": count(SampleRequest, SampleRequest.state == "submitted"),
        "requests_approved": count(SampleRequest, SampleRequest.state == "approved"),
        "by_status": by_status,
        "projects": by_project,
    }


def sample_filters(q: Optional[str], project: Optional[str], kind: Optional[str],
                   status: Optional[str], stage: Optional[str] = None):
    conds = []
    if q:
        like = f"%{q.strip()}%"
        conds.append(or_(Sample.name.ilike(like), Sample.sample_id.ilike(like),
                         Sample.project_id.ilike(like)))
    if project:
        conds.append(Sample.project_id == project)
    if kind:
        conds.append(Sample.kind == kind)
    if status:
        conds.append(Sample.status == status)
    if stage:
        conds.append(Sample.stage == stage)
    return conds


def run_payload(db: Session, run: Run) -> Dict[str, Any]:
    obj = db.scalar(select(FileObject).where(FileObject.run_id == run.run_id))
    locs = []
    if obj is not None:
        locs = db.scalars(select(FileLocation)
                          .where(FileLocation.sha256 == obj.sha256)
                          .order_by(FileLocation.drive)).all()
    return {
        "run_id": run.run_id,
        "sample_id": run.sample_id,
        "fid_sha256": run.fid_sha256,
        "run_date": run.run_date,
        "status": run.status,
        "note": run.note,
        "sha256": obj.sha256 if obj else None,
        "size_bytes": obj.size_bytes if obj else None,
        "locations": [{"node": l.node, "drive": l.drive, "path": l.path,
                       "status": l.status} for l in locs],
    }


# ---------------------------------------------------------------- HTML

@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def index(request: Request, db: Session = Depends(get_db)):
    s = stats(db)
    latest = db.execute(
        select(Run, Sample.name, Sample.kind)
        .join(Sample, Sample.sample_id == Run.sample_id)
        .order_by(Run.run_date.desc(), Run.run_id.desc()).limit(10)
    ).all()
    return render(request, "index.html", {
        "s": s, "latest": latest,
    })


@app.get("/samples", response_class=HTMLResponse, include_in_schema=False)
def samples_page(request: Request, q: str = "", project: str = "", kind: str = "",
                 status: str = "", stage: str = "", page: int = 1, db: Session = Depends(get_db)):
    limit, offset = 50, (max(page, 1) - 1) * 50
    conds = sample_filters(q, project, kind, status, stage)
    total = int(db.scalar(select(func.count()).select_from(Sample).where(*conds)) or 0)
    rows = db.execute(
        select(Sample, Project.name)
        .outerjoin(Project, Project.project_id == Sample.project_id)
        .where(*conds).order_by(Sample.sample_id).limit(limit).offset(offset)
    ).all()
    projects = [p["project_id"] for p in project_counts(db)]
    return render(request, "samples.html", {
        "rows": rows, "total": total, "page": page, "pages": max((total + 49) // 50, 1),
        "q": q, "project": project, "kind": kind, "status": status, "stage": stage,
        "projects": projects,
    })


@app.get("/samples/{sample_id}", response_class=HTMLResponse, include_in_schema=False)
def sample_page(request: Request, sample_id: str, db: Session = Depends(get_db)):
    sample = db.get(Sample, sample_id)
    if sample is None:
        raise HTTPException(404, "образец не найден")
    runs = db.scalars(select(Run).where(Run.sample_id == sample_id)
                      .order_by(Run.run_date.desc(), Run.run_id.desc())).all()
    payloads = [run_payload(db, r) for r in runs]
    project = db.get(Project, sample.project_id)
    req = db.get(SampleRequest, sample.request_id) if sample.request_id else None
    return render(request, "sample.html", {
        "sample": sample, "runs": payloads, "project": project, "request_ref": req,
    })


@app.get("/projects", response_class=HTMLResponse, include_in_schema=False)
def projects_page(request: Request, db: Session = Depends(get_db)):
    return render(request, "projects.html", {
        "projects": project_counts(db),
    })


@app.get("/projects/{project_id}", response_class=HTMLResponse, include_in_schema=False)
def project_page(request: Request, project_id: str, db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "проект не найден")
    samples = db.scalars(select(Sample).where(Sample.project_id == project_id)
                         .order_by(Sample.name).limit(1000)).all()
    total = int(db.scalar(select(func.count()).select_from(Sample)
                          .where(Sample.project_id == project_id)) or 0)
    return render(request, "project.html", {
        "project": project, "samples": samples, "total": total,
    })


@app.get("/search", response_class=HTMLResponse, include_in_schema=False)
def search_page(request: Request, q: str = "", db: Session = Depends(get_db)):
    samples, runs = search(db, q) if q else ([], [])
    return render(request, "search.html", {
        "q": q, "samples": samples, "runs": runs,
    })


def search(db: Session, q: str):
    q = q.strip()
    like = f"%{q}%"
    norm = q.replace("-", "").replace("_", "").replace(" ", "")
    name_like = f"%{norm}%"
    samples = db.scalars(
        select(Sample).where(or_(
            Sample.name.ilike(like), Sample.sample_id.ilike(like),
            Sample.project_id.ilike(like),
            func.replace(Sample.name, "-", "").ilike(name_like),
            func.replace(Sample.sample_id, "-", "").ilike(name_like),
        )).limit(50)).all()
    run_conds = [Run.run_id.ilike(like)]
    if len(q) >= 8 and all(c in "0123456789abcdefABCDEF" for c in q):
        run_conds.append(Run.fid_sha256.ilike(f"{q.lower()}%"))
    runs = db.scalars(select(Run).where(or_(*run_conds)).limit(50)).all()
    return samples, runs


# ---------------------------------------------------------------- API

@app.get("/api/health", tags=["service"])
def api_health(db: Session = Depends(get_db)):
    return {"status": "ok", "samples": int(db.scalar(select(func.count()).select_from(Sample)) or 0),
            "runs": int(db.scalar(select(func.count()).select_from(Run)) or 0)}


@app.get("/api/stats", tags=["catalog"])
def api_stats(db: Session = Depends(get_db)):
    return stats(db)


@app.get("/api/projects", tags=["catalog"])
def api_projects(db: Session = Depends(get_db)):
    return project_counts(db)


@app.get("/api/samples", tags=["catalog"])
def api_samples(q: str = "", project: str = "", kind: str = "", status: str = "",
                limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
                db: Session = Depends(get_db)):
    conds = sample_filters(q, project, kind, status)
    total = int(db.scalar(select(func.count()).select_from(Sample).where(*conds)) or 0)
    rows = db.scalars(select(Sample).where(*conds).order_by(Sample.sample_id)
                      .limit(limit).offset(offset)).all()
    return {"total": total, "items": [
        {"sample_id": s.sample_id, "project": s.project_id, "name": s.name,
         "kind": s.kind, "date": s.sample_date, "status": s.status,
         "stage": s.stage, "request": s.request_id, "n_runs": s.n_runs,
         "note": s.note} for s in rows]}


@app.get("/api/samples/{sample_id}", tags=["catalog"])
def api_sample(sample_id: str, db: Session = Depends(get_db)):
    sample = db.get(Sample, sample_id)
    if sample is None:
        raise HTTPException(404, "образец не найден")
    runs = db.scalars(select(Run).where(Run.sample_id == sample_id)
                      .order_by(Run.run_date.desc(), Run.run_id.desc())).all()
    return {
        "sample_id": sample.sample_id, "project": sample.project_id,
        "name": sample.name, "kind": sample.kind, "date": sample.sample_date,
        "status": sample.status, "stage": sample.stage, "request": sample.request_id,
        "note": sample.note, "runs": [run_payload(db, r) for r in runs],
    }


@app.get("/api/runs/{run_id}", tags=["catalog"])
def api_run(run_id: str, db: Session = Depends(get_db)):
    run = db.get(Run, run_id)
    if run is None:
        raise HTTPException(404, "съёмка не найдена")
    return run_payload(db, run)


@app.get("/api/runs/{run_id}/path", tags=["catalog"])
def api_run_path(run_id: str, db: Session = Depends(get_db)):
    run = db.get(Run, run_id)
    if run is None:
        raise HTTPException(404, "съёмка не найдена")
    payload = run_payload(db, run)
    if not payload["locations"]:
        raise HTTPException(404, "нет локаций")
    return {"run_id": run_id, "sha256": payload["sha256"],
            **payload["locations"][0]}


@app.get("/api/search", tags=["catalog"])
def api_search(q: str = "", db: Session = Depends(get_db)):
    if not q.strip():
        return {"samples": [], "runs": []}
    samples, runs = search(db, q)
    return {"samples": [s.sample_id for s in samples],
            "runs": [{"run_id": r.run_id, "sample_id": r.sample_id,
                      "fid_sha256": r.fid_sha256, "run_date": r.run_date} for r in runs]}


@app.exception_handler(404)
async def not_found(request: Request, exc: HTTPException):
    if route_path(request).startswith("/api/"):
        return JSONResponse({"detail": exc.detail}, status_code=404)
    return HTMLResponse(f"<h1>404</h1><p>{exc.detail}</p>", status_code=404)


@app.exception_handler(403)
async def forbidden(request: Request, exc: HTTPException):
    if route_path(request).startswith("/api/"):
        return JSONResponse({"detail": exc.detail}, status_code=403)
    return render(request, "error.html", {
        "code": 403, "message": exc.detail or "Недостаточно прав",
    }, status_code=403)
