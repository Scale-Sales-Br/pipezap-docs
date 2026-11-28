"""Configuração lida do ambiente / .env (pydantic-settings)."""
from __future__ import annotations

import json
import os
from functools import lru_cache
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Meta / WhatsApp
    META_TOKEN: str = ""
    META_PHONE_NUMBER_ID: str = ""
    META_WABA_ID: str = ""
    META_APP_SECRET: str = ""
    META_VERIFY_TOKEN: str = ""
    GRAPH_VERSION: str = "v23.0"
    TEMPLATE_LANG: str = "pt_BR"

    # Google
    GOOGLE_SHEET_ID: str = ""
    GOOGLE_SERVICE_ACCOUNT_JSON: str = ""  # conteúdo JSON (uma linha) ou caminho do arquivo
    SHEET_ACOES: str = "Acoes"
    SHEET_PESSOAS: str = "Pessoas"
    SHEET_LOG: str = "Log"  # vazio = não espelha o log na planilha
    SHEETS_CACHE_SECONDS: int = 60

    # OpenAI
    OPENAI_API_KEY: str = ""
    OPENAI_MODEL: str = "gpt-4o-mini"
    OPENAI_TRANSCRIBE_MODEL: str = "gpt-4o-mini-transcribe"

    # App
    TZ: str = "America/Sao_Paulo"
    DB_PATH: str = "/app/data/app.db"
    REMINDER_HOUR: int = 9
    WEEKLY_SUMMARY_DOW: str = "mon"
    WEEKLY_SUMMARY_HOUR: int = 8
    ESCALATION_HOURS: int = 48
    STALE_DAYS: int = 7
    SESSION_TTL_HOURS: int = 12  # rascunho pendente expira (evita "sim" confirmar algo antigo)
    SCHEDULER_ENABLED: bool = True
    DRY_RUN: bool = False

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.TZ)

    def service_account_info(self) -> dict:
        raw = self.GOOGLE_SERVICE_ACCOUNT_JSON.strip()
        if not raw:
            raise RuntimeError("GOOGLE_SERVICE_ACCOUNT_JSON não configurado")
        if raw.startswith("{"):
            return json.loads(raw)
        if os.path.exists(raw):
            with open(raw, encoding="utf-8") as f:
                return json.load(f)
        raise RuntimeError("GOOGLE_SERVICE_ACCOUNT_JSON não é JSON válido nem caminho existente")


@lru_cache
def get_settings() -> Settings:
    return Settings()
