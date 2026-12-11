"""Общий Jinja-окружение и отрисовка страниц."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from . import config
from .auth import ROLE_LABELS

BASE = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE / "templates"))

STATE_LABELS = {
    "draft": "Черновик",
    "submitted": "На проверке",
    "approved": "Одобрена",
    "rejected": "Отклонена",
    "withdrawn": "Отозвана",
    "done": "Завершена",
}
STAGE_LABELS = {
    "awaiting_run": "Ожидает съёмки",
    "measured": "Снята",
    "registered": "Зарегистрирована",
}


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


def render(request: Request, name: str, context: Dict[str, Any], status_code: int = 200) -> HTMLResponse:
    user = getattr(request.state, "user", None)
    context.setdefault("title", config.TITLE)
    context["root"] = page_root(request)
    context["user"] = user
    context["role_label"] = ROLE_LABELS.get(getattr(user, "role", ""), "")
    context["session_active"] = bool(getattr(request.state, "session_token", None))
    context.setdefault("max_mb", config.PROTOCOL_MAX_MB)
    context["csrf"] = getattr(request.state, "csrf", "")
    context.setdefault("nav_pending", getattr(request.state, "nav_pending", 0))
    context.setdefault("path", route_path(request))
    context.setdefault("state_labels", STATE_LABELS)
    context.setdefault("stage_labels", STAGE_LABELS)
    context.setdefault("role_labels", ROLE_LABELS)
    response = templates.TemplateResponse(request, name, context, status_code=status_code)
    return response
