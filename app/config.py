import os
from pathlib import Path

import yaml

BASE_DIR = Path(__file__).resolve().parent.parent


def _db_url() -> str:
    url = os.getenv("DATABASE_URL", f"sqlite:///{BASE_DIR / 'agencia.db'}")
    # Neon/Render entregan postgres:// o postgresql://; usamos el driver psycopg 3
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


DATABASE_URL = _db_url()
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
MAX_TOKENS = int(os.getenv("MAX_TOKENS", "3000"))
MOCK_LLM = os.getenv("MOCK_LLM", "0") == "1"          # para probar sin API key
RUN_INLINE = os.getenv("RUN_INLINE", "1") == "1"      # ejecutar tareas dentro del web service
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "")
WEB_ACCESS = os.getenv("WEB_ACCESS", "1") == "1"      # búsqueda y lectura web para los agentes


def load_brand() -> dict:
    with open(BASE_DIR / "config" / "marca.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}
