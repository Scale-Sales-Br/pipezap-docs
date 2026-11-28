"""FastAPI: /webhook (GET/POST), /health e startup do scheduler.

Rodar com 1 worker (o APScheduler roda in-process).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from .config import Settings, get_settings
from .db import DB
from .router import Router
from .scheduler import Jobs, start_scheduler
from .whatsapp import extract_messages

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")


@dataclass
class Services:
    settings: Settings
    db: DB
    router: Router
    jobs: Jobs


def build_services(settings: Settings) -> Services:
    from openai import OpenAI

    from .agent import OpenAIAgent
    from .sheets import SheetsRepo
    from .transcribe import transcribe
    from .whatsapp import WhatsAppClient

    db = DB(settings.DB_PATH)
    repo = SheetsRepo(settings.GOOGLE_SHEET_ID, settings.service_account_info(), settings.SHEETS_CACHE_SECONDS,
                      settings.SHEET_ACOES, settings.SHEET_PESSOAS, settings.SHEET_LOG)
    wa = WhatsAppClient(settings.META_TOKEN, settings.META_PHONE_NUMBER_ID, settings.GRAPH_VERSION,
                        settings.TEMPLATE_LANG, dry_run=settings.DRY_RUN)
    oai = OpenAI(api_key=settings.OPENAI_API_KEY)
    agent = OpenAIAgent(oai, settings.OPENAI_MODEL)
    router = Router(db, repo, wa, agent, lambda audio, mime: transcribe(oai, settings.OPENAI_TRANSCRIBE_MODEL, audio, mime),
                    settings.tz, settings.SESSION_TTL_HOURS)
    jobs = Jobs(db, repo, wa, settings.tz, settings.STALE_DAYS, settings.ESCALATION_HOURS)
    return Services(settings, db, router, jobs)


def valid_signature(secret: str, raw: bytes, header: str | None) -> bool:
    expected = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header or "")


def create_app(services: Services | None = None, start_jobs: bool | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        svc = services or build_services(get_settings())
        app.state.svc = svc
        sched = None
        run_jobs = svc.settings.SCHEDULER_ENABLED if start_jobs is None else start_jobs
        if run_jobs:
            s = svc.settings
            sched = start_scheduler(svc.jobs, s.tz, s.REMINDER_HOUR, s.WEEKLY_SUMMARY_DOW, s.WEEKLY_SUMMARY_HOUR)
            log.info("Scheduler iniciado (cobrança %02dh, resumo %s %02dh)", s.REMINDER_HOUR,
                     s.WEEKLY_SUMMARY_DOW, s.WEEKLY_SUMMARY_HOUR)
        if svc.settings.DRY_RUN:
            log.warning("DRY_RUN ativo: nenhuma mensagem de WhatsApp será enviada de verdade")
        yield
        if sched:
            sched.shutdown(wait=False)

    app = FastAPI(title="5W2H Autônomo", lifespan=lifespan)

    def svc(request: Request) -> Services:
        return request.app.state.svc

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/webhook")
    def verify(request: Request,
               hub_mode: str = Query("", alias="hub.mode"),
               hub_token: str = Query("", alias="hub.verify_token"),
               hub_challenge: str = Query("", alias="hub.challenge")):
        s = svc(request).settings
        if hub_mode == "subscribe" and s.META_VERIFY_TOKEN and hmac.compare_digest(hub_token, s.META_VERIFY_TOKEN):
            return PlainTextResponse(hub_challenge)
        raise HTTPException(403)

    @app.post("/webhook")
    async def receive(request: Request, background: BackgroundTasks):
        services_ = svc(request)
        s = services_.settings
        raw = await request.body()
        if s.META_APP_SECRET:
            if not valid_signature(s.META_APP_SECRET, raw, request.headers.get("X-Hub-Signature-256")):
                raise HTTPException(401, "assinatura inválida")
        elif not s.DRY_RUN:
            raise HTTPException(500, "META_APP_SECRET não configurado")
        try:
            payload = await request.json()
        except Exception:
            raise HTTPException(400, "JSON inválido")
        now = datetime.now(s.tz)
        for m in extract_messages(payload):
            if not m["wamid"] or not m["from"]:
                continue
            if not services_.db.mark_processed(m["wamid"], now):
                continue  # reenvio da Meta
            background.add_task(services_.router.handle, m["from"], m["type"], m["text"], m["button_id"], m["media_id"])
        return {"ok": True}  # 200 rápido; processamento em background

    # -------- utilidades de desenvolvimento (só com DRY_RUN=true) --------

    class SimIn(BaseModel):
        phone: str
        text: str | None = None
        button_id: str | None = None

    @app.post("/dev/simulate")
    def simulate(body: SimIn, request: Request):
        services_ = svc(request)
        if not services_.settings.DRY_RUN:
            raise HTTPException(404)
        services_.router.handle(body.phone, "interactive" if body.button_id else "text", body.text, body.button_id)
        return {"ok": True, "session": services_.db.get_session(body.phone).__dict__}

    @app.post("/dev/run/{job}")
    def run_job(job: str, request: Request):
        services_ = svc(request)
        if not services_.settings.DRY_RUN:
            raise HTTPException(404)
        fn = {"cobranca": services_.jobs.daily_reminders, "escalonamento": services_.jobs.escalations,
              "resumo": services_.jobs.weekly_summary}.get(job)
        if not fn:
            raise HTTPException(404, "jobs: cobranca | escalonamento | resumo")
        return {"enviados": fn()}

    return app


app = create_app()
