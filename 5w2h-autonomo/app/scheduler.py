"""Jobs agendados (item 5.1): cobrança diária, escalonamento ao gestor e resumo semanal.

A lógica de "quem cobrar e por quê" fica em `plan_reminders`, função pura e testável.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from .db import DB
from .permissions import find_manager, receives_weekly, team_of
from .schemas import Acao, Pessoa, Status
from .sheets import Repo
from .utils import business_days_between, digits, fmt_br, normalize
from .whatsapp import Messenger

log = logging.getLogger(__name__)

PRIORIDADE = {"overdue": 0, "due_today": 1, "due_soon": 2, "stale": 3}
MAX_ITENS_TEMPLATE = 8


@dataclass
class ItemCobranca:
    acao: Acao
    kind: str


@dataclass
class Cobranca:
    pessoa: Pessoa
    itens: list[ItemCobranca]

    @property
    def kind(self) -> str:
        return min((i.kind for i in self.itens), key=PRIORIDADE.__getitem__)


def classify_action(a: Acao, today: date, last_reminded: date | None, stale_days: int) -> str | None:
    """Decide se a ação deve ser cobrada hoje e por qual motivo."""
    if not a.aberta:
        return None
    updated_today = a.ultima_atualizacao is not None and a.ultima_atualizacao.date() >= today
    if a.quando:
        dias = (a.quando - today).days
        if dias == 0:
            return None if updated_today else "due_today"
        if 1 <= dias <= 3:
            recent = last_reminded is not None and (today - last_reminded).days < 3
            return None if (recent or updated_today) else "due_soon"
        if dias < 0:
            if updated_today:
                return None
            if last_reminded is None or business_days_between(last_reminded, today) >= 2:
                return "overdue"
            return None
    ref = a.ultima_atualizacao.date() if a.ultima_atualizacao else None
    if ref is None or (today - ref).days >= stale_days:
        if last_reminded is None or (today - last_reminded).days >= stale_days:
            return "stale"
    return None


def plan_reminders(acoes: list[Acao], pessoas: list[Pessoa], today: date,
                   last_reminded: dict[int, date], already_today: set[str], stale_days: int) -> list[Cobranca]:
    """Agrupa por pessoa: no máximo 1 cobrança (template) por pessoa por dia."""
    by_name = {normalize(p.nome): p for p in pessoas if p.ativo and p.telefone}
    grupos: dict[str, Cobranca] = {}
    for a in acoes:
        p = by_name.get(normalize(a.quem))
        if not p or digits(p.telefone) in already_today:
            continue
        kind = classify_action(a, today, last_reminded.get(a.id), stale_days)
        if kind:
            grupos.setdefault(p.nome, Cobranca(p, [])).itens.append(ItemCobranca(a, kind))
    for c in grupos.values():
        c.itens.sort(key=lambda i: (PRIORIDADE[i.kind], i.acao.quando or date.max))
    return list(grupos.values())


def item_label(i: ItemCobranca, today: date) -> str:
    a = i.acao
    if i.kind == "overdue":
        sufixo = f"atrasada desde {fmt_br(a.quando)}"
    elif i.kind == "due_today":
        sufixo = "vence hoje"
    elif i.kind == "due_soon":
        sufixo = f"vence {fmt_br(a.quando)}"
    else:
        sufixo = "sem atualização há dias"
    return f"• #{a.id} {a.o_que} — {sufixo}"


def lista_template(labels: list[str]) -> str:
    """Parâmetro de template não aceita quebra de linha: junta numa linha e limita o tamanho."""
    shown = labels[:MAX_ITENS_TEMPLATE]
    extra = len(labels) - len(shown)
    txt = "   ".join(shown)
    if extra > 0:
        txt += f"   (+{extra} outras)"
    return txt[:900]


# ================= jobs =================

class Jobs:
    def __init__(self, db: DB, repo: Repo, wa: Messenger, tz: ZoneInfo,
                 stale_days: int = 7, escalation_hours: int = 48, clock=None):
        self.db, self.repo, self.wa, self.tz = db, repo, wa, tz
        self.stale_days = stale_days
        self.escalation_hours = escalation_hours
        self.clock = clock or (lambda: datetime.now(tz))

    def daily_reminders(self) -> int:
        now = self.clock()
        today = now.date()
        acoes, pessoas = self.repo.acoes(), self.repo.pessoas()
        plano = plan_reminders(acoes, pessoas, today, self.db.last_reminded(),
                               self.db.phones_reminded_on(today), self.stale_days)
        enviados = 0
        for c in plano:
            phone = digits(c.pessoa.telefone)
            labels = [item_label(i, today) for i in c.itens]
            try:
                self.wa.send_template(phone, "cobranca_5w2h", [c.pessoa.nome.split()[0], lista_template(labels)])
            except Exception:
                log.exception("Falha ao cobrar %s", c.pessoa.nome)
                continue
            ids = [i.acao.id for i in c.itens]
            self.db.add_reminder(phone, ids, c.kind, now)
            self.db.save_session(phone, "awaiting_update", now, action_id=ids[0] if len(ids) == 1 else None)
            enviados += 1
        log.info("Cobrança diária: %d pessoa(s)", enviados)
        return enviados

    def escalations(self) -> int:
        now = self.clock()
        limite = now - timedelta(hours=self.escalation_hours)
        pendentes = self.db.pending_escalations(limite)
        if not pendentes:
            return 0
        pessoas = self.repo.pessoas()
        acoes = {a.id: a for a in self.repo.acoes()}
        enviados = 0
        for r in pendentes:
            pessoa = next((p for p in pessoas if digits(p.telefone) == r.phone), None)
            gestor = find_manager(pessoa, pessoas) if pessoa else None
            abertas = [acoes[i] for i in r.action_ids if i in acoes and acoes[i].aberta]
            # ação atualizada depois da cobrança conta como resposta
            abertas = [a for a in abertas if not (a.ultima_atualizacao and
                                                  a.ultima_atualizacao >= r.sent_at.replace(tzinfo=None))]
            if not pessoa or not gestor or not gestor.telefone or not gestor.ativo or not abertas:
                self.db.mark_escalated(r.id, now)  # nada a escalar; não tenta de novo
                continue
            labels = [f"• #{a.id} {a.o_que} — prazo {fmt_br(a.quando)}" for a in abertas]
            try:
                self.wa.send_template(digits(gestor.telefone), "escalonamento_gestor",
                                      [gestor.nome.split()[0], pessoa.nome, lista_template(labels)])
            except Exception:
                log.exception("Falha ao escalar para %s", gestor.nome)
                continue
            self.db.mark_escalated(r.id, now)
            self.db.add_reminder(digits(gestor.telefone), [a.id for a in abertas], "escalation", now)
            enviados += 1
        return enviados

    def weekly_summary(self) -> int:
        now = self.clock()
        today = now.date()
        semana = datetime.combine(today - timedelta(days=7), datetime.min.time())
        acoes, pessoas = self.repo.acoes(), self.repo.pessoas()
        enviados = 0
        for g in pessoas:
            if not (g.ativo and g.telefone and receives_weekly(g)):
                continue
            if g.papel == "admin":
                escopo = acoes
            else:
                nomes = {normalize(m.nome) for m in team_of(g, pessoas)} | {normalize(g.nome)}
                escopo = [a for a in acoes if normalize(a.quem) in nomes]
            concluidas = [a for a in escopo if a.status == Status.concluida.value
                          and a.ultima_atualizacao and a.ultima_atualizacao >= semana]
            atrasadas = [a for a in escopo if a.aberta and a.quando and a.quando < today]
            bloqueadas = [a for a in escopo if a.status == Status.bloqueada.value]
            fmt = lambda xs: (f"{len(xs)} — " + ", ".join(f"#{a.id} {a.o_que[:30]}" for a in xs[:5])  # noqa: E731
                              + (" …" if len(xs) > 5 else "")) if xs else "0"
            try:
                self.wa.send_template(digits(g.telefone), "resumo_semanal",
                                      [f"semana de {fmt_br(today - timedelta(days=7))} a {fmt_br(today)}",
                                       fmt(concluidas), fmt(atrasadas), fmt(bloqueadas)])
            except Exception:
                log.exception("Falha no resumo semanal para %s", g.nome)
                continue
            self.db.add_reminder(digits(g.telefone), [a.id for a in atrasadas], "weekly", now)
            enviados += 1
        return enviados

    def cleanup(self) -> None:
        self.db.cleanup_processed(self.clock() - timedelta(days=7))


def start_scheduler(jobs: Jobs, tz: ZoneInfo, reminder_hour: int, weekly_dow: str, weekly_hour: int) -> BackgroundScheduler:
    sched = BackgroundScheduler(timezone=tz)
    opts = {"misfire_grace_time": 3600, "coalesce": True, "max_instances": 1}
    sched.add_job(jobs.daily_reminders, CronTrigger(day_of_week="mon-fri", hour=reminder_hour, minute=0, timezone=tz),
                  id="daily_reminders", **opts)
    sched.add_job(jobs.escalations, CronTrigger(day_of_week="mon-fri", hour="10-18", minute=30, timezone=tz),
                  id="escalations", **opts)
    sched.add_job(jobs.weekly_summary, CronTrigger(day_of_week=weekly_dow, hour=weekly_hour, minute=0, timezone=tz),
                  id="weekly_summary", **opts)
    sched.add_job(jobs.cleanup, CronTrigger(hour=3, minute=0, timezone=tz), id="cleanup", **opts)
    sched.start()
    return sched
