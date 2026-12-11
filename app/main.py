"""CatalogWeb: каталог образцов и съёмок масс-спектров.

Читает `Main_db/index/catalog.sqlite` (или его копию) и отдаёт:
  * HTML-страницы: проекты, образцы, съёмки, поиск;
  * JSON API для msweb и скриптов.
"""
from __future__ import annotations

import base64
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from . import config
from .db import get_db, init_db
from .models import Alias, FileLocation, FileObject, Project, Run, Sample

BASE = __import__("pathlib").Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE / "templates"))

# Коды статусов остаются как есть в БД и в API; в интерфейсе показываем
# человеческую подпись, а код держим в подсказке.
STATUS_LABELS = {
    "active": "активен",
    "needs_review": "на проверке",
    "qc_fail": "брак QC",
    "primary": "основная",
    "replicate": "повтор",
}


def status_label(value: str | None) -> str:
    code = (value or "").strip()
    if not code:
        return "—"
    return STATUS_LABELS.get(code, code)


templates.env.filters["status_label"] = status_label


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title=config.TITLE,
    version="1.0",
    lifespan=lifespan,
    root_path=config.ROOT_PATH,
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    redoc_url=None,
)


def route_path(request: Request) -> str:
    """Путь запроса без учёта префикса прокси (``/catalog``)."""
    path = request.scope.get("path") or "/"
    root = (request.scope.get("root_path") or "").rstrip("/")
    if root and (path == root or path.startswith(root + "/")):
        path = path[len(root):] or "/"
    return path


def page_root(request: Request) -> str:
    """Префикс для ссылок и статики в шаблонах."""
    return (request.scope.get("root_path") or "").rstrip("/")


def render(request: Request, name: str, context: Dict[str, Any]) -> HTMLResponse:
    context.setdefault("title", config.TITLE)
    context["root"] = page_root(request)
    context["here"] = route_path(request)
    return templates.TemplateResponse(request, name, context)


@app.middleware("http")
async def auth(request: Request, call_next):
    # Страховка: если процесс запущен без `uvicorn --root-path` (например,
    # вручную), префикс всё равно берём из конфигурации.
    if config.ROOT_PATH and not request.scope.get("root_path"):
        request.scope["root_path"] = config.ROOT_PATH
    path = route_path(request)
    if not config.WEB_PASSWORD or path == "/api/health" or path.startswith("/static"):
        return await call_next(request)
    # ключ API действует только на JSON API, но не открывает HTML-интерфейс
    if (config.API_KEY and path.startswith("/api/")
            and request.headers.get("x-api-key") == config.API_KEY):
        return await call_next(request)
    header = request.headers.get("authorization", "")
    if header.startswith("Basic "):
        try:
            user, pwd = base64.b64decode(header[6:]).decode().split(":", 1)
            if user == config.WEB_USER and pwd == config.WEB_PASSWORD:
                return await call_next(request)
        except Exception:  # noqa: BLE001
            pass
    return Response("Unauthorized", status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="CatalogWeb"'})


app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")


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
        "by_status": by_status,
        "projects": by_project,
    }


def sample_filters(q: Optional[str], project: Optional[str], kind: Optional[str],
                   status: Optional[str]):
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
                 status: str = "", page: int = 1, db: Session = Depends(get_db)):
    limit, offset = 50, (max(page, 1) - 1) * 50
    conds = sample_filters(q, project, kind, status)
    total = int(db.scalar(select(func.count()).select_from(Sample).where(*conds)) or 0)
    rows = db.execute(
        select(Sample, Project.name)
        .outerjoin(Project, Project.project_id == Sample.project_id)
        .where(*conds).order_by(Sample.sample_id).limit(limit).offset(offset)
    ).all()
    projects = [p["project_id"] for p in project_counts(db)]
    return render(request, "samples.html", {
        "rows": rows, "total": total, "page": page, "pages": max((total + 49) // 50, 1),
        "q": q, "project": project, "kind": kind, "status": status,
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
    return render(request, "sample.html", {
        "sample": sample, "runs": payloads, "project": project,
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
         "n_runs": s.n_runs, "note": s.note} for s in rows]}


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
        "status": sample.status, "note": sample.note,
        "runs": [run_payload(db, r) for r in runs],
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
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": exc.detail}, status_code=404)
    context = {"title": config.TITLE, "root": page_root(request),
               "here": route_path(request), "detail": exc.detail}
    return templates.TemplateResponse(request, "404.html", context, status_code=404)
