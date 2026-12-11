"""Настройки CatalogWeb из переменных окружения."""
import os
from pathlib import Path


def normalize_root_path(value: str) -> str:
    """Приводит префикс к виду ``/catalog`` (без хвостового слэша)."""
    value = (value or "").strip()
    if value in ("", "/"):
        return ""
    if not value.startswith("/"):
        value = "/" + value
    return value.rstrip("/")


DATA_PATH = Path(os.getenv("DATA_PATH", Path(__file__).resolve().parents[1] / "data"))
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DATA_PATH / 'catalog.sqlite'}")

WEB_USER = os.getenv("WEB_USER", "lab")
WEB_PASSWORD = os.getenv("WEB_PASSWORD", "")
API_KEY = os.getenv("API_KEY", "")

# Префикс, под которым сервис опубликован за reverse-proxy.
# "" — корень домена или отдельный поддомен, "/catalog" — путь на общем домене.
ROOT_PATH = normalize_root_path(os.getenv("ROOT_PATH", ""))

# Сессии пользователей и файлы протоколов
SESSION_DAYS = int(os.getenv("SESSION_DAYS", "14"))
PROTOCOL_MAX_MB = int(os.getenv("PROTOCOL_MAX_MB", "20"))

TITLE = os.getenv("TITLE", "Каталог масс-спектров")
