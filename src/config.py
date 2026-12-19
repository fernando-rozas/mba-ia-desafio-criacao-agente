"""Configurações globais do assistente virtual do Residencial Aurora."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

DADOS_DIR = BASE_DIR / "dados"
STORAGE_DIR = Path(os.getenv("AURORA_STORAGE_DIR", str(BASE_DIR / "storage")))
CONDOMINIO_DB_PATH = STORAGE_DIR / "condominio.db"
SESSOES_DB_PATH = STORAGE_DIR / "sessoes.db"

APP_NAME = "residencial_aurora"
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
