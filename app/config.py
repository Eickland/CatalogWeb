"""Настройки CatalogWeb из переменных окружения."""
import os
from pathlib import Path

DATA_PATH = Path(os.getenv("DATA_PATH", Path(__file__).resolve().parents[1] / "data"))
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DATA_PATH / 'catalog.sqlite'}")

WEB_USER = os.getenv("WEB_USER", "lab")
WEB_PASSWORD = os.getenv("WEB_PASSWORD", "")
API_KEY = os.getenv("API_KEY", "")

TITLE = os.getenv("TITLE", "Каталог масс-спектров")
