"""Máquina de estados da conversa (item 5.2 / 5.3).

Estados (sessions.state):
  idle / awaiting_update → classifica intenção (atualizar | nova_acao | listar | outro)
  choosing_action        → pessoa escolhe a ação (#ID ou item da lista)
  creating_action        → completando campos da nova ação
  awaiting_confirm       → [Confirmar] grava | [Corrigir] volta a ouvir | texto livre = correção

Nada é gravado na planilha sem passar por awaiting_confirm + Confirmar.
"""
from __future__ import annotations

import difflib
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .agent import Agent
from .db import DB, Session
from .permissions import can_cancel, can_create_for, can_update, is_manager, visible_actions
from .schemas import (
    OBRIGATORIOS_NOVA_ACAO,
    Acao,
    AtualizacaoAcao,
    Intencao,
    NovaAcao,
    Pessoa,
    Status,
)
from .sheets import Repo
from .utils import digits, fmt_br, fmt_br_full, normalize, same_phone
from .whatsapp import BTN_CONFIRM, BTN_FIX, Messenger

log = logging.getLogger(__name__)

YES = {"sim", "s", "confirmo", "confirmar", "confirma", "ok", "okay", "pode", "pode gravar", "isso", "certo", "beleza", "👍"}
NO = {"nao", "não", "n", "corrigir", "corrige", "errado", "ta errado", "está errado"}
ABORT = {"cancelar", "cancela", "sair", "esquece", "deixa pra la", "deixa pra lá", "parar"}
SKIP = {"pular", "pula", "nao", "não", "nenhum", "nada", "sem", "-", "depois"}

PERGUNTAS_PADRAO = {
    "o_que": "O que precisa ser feito? (ex.: \"Enviar proposta para o cliente X\")",
    "quem": "Quem é o responsável por essa ação?",
    "quando": "Qual o prazo? (pode ser \"dia 10\", \"sexta que vem\"…)",
}

HELP = (
    "Oi! Eu mantenho o plano de ação 5W2H atualizado. Você pode me mandar *áudio ou texto*:\n"
    "• Atualizar: \"a #12 tá 70%, falta o fornecedor mandar o material\"\n"
    "• Concluir: \"terminei o treinamento do CRM\"\n"
    "• Criar: \"nova ação: enviar proposta pro cliente X até sexta\"\n"
    "• Listar: \"quais são minhas ações?\""
)


@dataclass
class Ctx:
    pessoa: Pessoa
    pessoas: list[Pessoa]
    key: str          # telefone canônico (da aba Pessoas) — chave da sessão
    reply_to: str     # wa_id de quem mandou a mensagem
    now: datetime
    text: str
    source: str       # audio | texto
    button_id: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def today(self) -> date:
        return self.now.date()

    @property
    def norm(self) -> str:
        return normalize(self.text).strip(" .!")


def find_person(phone: str, pessoas: list[Pessoa]) -> Pessoa | None:
    return next((p for p in pessoas if p.telefone and same_phone(p.telefone, phone)), None)


def match_person(query: str, pessoas: list[Pessoa]) -> list[Pessoa]:
    """Match aproximado de nome. Retorna 0, 1 ou vários candidatos."""
    q = normalize(query)
    ativos = [p for p in pessoas if p.ativo]
    exact = [p for p in ativos if normalize(p.nome) == q]
    if exact:
        return exact
    partial = [p for p in ativos if all(any(t.startswith(w) for t in normalize(p.nome).split()) for w in q.split())]
    if partial:
        return partial
    names = {normalize(p.nome): p for p in ativos}
    close = difflib.get_close_matches(q, list(names), n=3, cutoff=0.75)
    return [names[c] for c in close]


def linha_curta(a: Acao) -> str:
    pct = f" {a.percentual}%" if a.percentual is not None else ""
    prazo = f"vence {fmt_br(a.quando)}" if a.quando else "sem prazo"
    return f"#{a.id} {a.o_que} — {prazo} — {a.status}{pct}"


def resumo_atualizacao(acao: Acao, upd: AtualizacaoAcao) -> str:
    linhas = [f"Entendi para a *#{acao.id} {acao.o_que}*:"]
    if upd.status or upd.percentual is not None:
        partes = [p for p in (upd.status.value if upd.status else None,
                              f"{upd.percentual}%" if upd.percentual is not None else None) if p]
        linhas.append(f"• Status: {' — '.join(partes)}")
    if upd.novo_prazo:
        linhas.append(f"• Novo prazo: {fmt_br_full(upd.novo_prazo)}")
    if upd.bloqueio:
        linhas.append(f"• Bloqueio: {upd.bloqueio}")
    if upd.observacao:
        linhas.append(f"• Obs.: {upd.observacao}")
    linhas.append("Confirma?")
    return "\n".join(linhas)


def resumo_nova(n: NovaAcao) -> str:
    campos = [
        ("O quê", n.o_que), ("Quem", n.quem), ("Quando", fmt_br_full(n.quando) if n.quando else None),
        ("Por quê", n.por_que), ("Como", n.como), ("Onde", n.onde), ("Quanto", n.quanto), ("Projeto", n.projeto),
    ]
    linhas = ["Vou criar esta ação:"] + [f"• {k}: {v}" for k, v in campos if v]
    linhas.append("Confirma?")
    return "\n".join(linhas)


class Router:
    def __init__(self, db: DB, repo: Repo, wa: Messenger, agent: Agent,
                 transcriber: Callable[[bytes, str], str], tz: ZoneInfo,
                 session_ttl_hours: int = 12, clock: Callable[[], datetime] | None = None):
        self.db, self.repo, self.wa, self.agent = db, repo, wa, agent
        self.transcriber = transcriber
        self.tz = tz
        self.ttl = timedelta(hours=session_ttl_hours)
        self.clock = clock or (lambda: datetime.now(self.tz))
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def _lock_for(self, key: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(key, threading.Lock())

    # ================= entrada =================

    def handle(self, phone: str, msg_type: str, text: str | None = None,
               button_id: str | None = None, media_id: str | None = None) -> None:
        now = self.clock()
        pessoas = self.repo.pessoas()
        pessoa = find_person(phone, pessoas)
        if not pessoa or not pessoa.ativo:
            self.wa.send_text(phone, "Olá! Seu número não está cadastrado no plano de ação. "
                                     "Peça ao responsável para incluir você na aba Pessoas.")
            return
        key = digits(pessoa.telefone)
        with self._lock_for(key):
            self.db.mark_answered(key, now)
            source = "texto"
            if media_id:
                source = "audio"
                try:
                    audio, mime = self.wa.download_media(media_id)
                    text = self.transcriber(audio, mime)
                except Exception:
                    log.exception("Falha ao baixar/transcrever áudio")
                    self.wa.send_text(phone, "Não consegui ouvir seu áudio 😕 Pode mandar de novo ou escrever?")
                    return
                if not text:
                    self.wa.send_text(phone, "Seu áudio ficou sem fala que eu conseguisse entender. Pode repetir?")
                    return
            elif msg_type not in ("text", "interactive", "button") or not (text or button_id):
                self.wa.send_text(phone, "Por enquanto eu entendo só *texto* e *áudio* 🙂")
                return

            ctx = Ctx(pessoa=pessoa, pessoas=pessoas, key=key, reply_to=phone, now=now,
                      text=text or "", source=source, button_id=button_id)
            session = self.db.get_session(key)
            if session.state != "idle" and session.updated_at and now - session.updated_at > self.ttl:
                session = Session(phone=key)  # rascunho antigo expirou
                self.db.reset_session(key, now)
            try:
                self._dispatch(ctx, session)
            except Exception:
                log.exception("Erro processando mensagem de %s", key)
                self.wa.send_text(phone, "Tive um problema para processar sua mensagem. Pode tentar de novo?")

    def _dispatch(self, ctx: Ctx, s: Session) -> None:
        if s.state != "idle" and ctx.norm in ABORT and not ctx.button_id:
            self.db.reset_session(ctx.key, ctx.now)
            self._send(ctx, "Ok, deixei pra lá. Nada foi alterado.")
            return
        if s.state == "awaiting_confirm":
            self._on_confirm(ctx, s)
        elif s.state == "choosing_action":
            self._on_choosing(ctx, s)
        elif s.state == "creating_action":
            self._continue_create(ctx, s.draft)
        elif s.state == "awaiting_update" and s.draft and s.draft.get("kind") == "update":
            self._do_update(ctx, hint_id=s.action_id, prev=s.draft)  # modo correção
        else:
            self._classify(ctx, s)

    # ================= helpers =================

    def _send(self, ctx: Ctx, body: str) -> None:
        self.wa.send_text(ctx.reply_to, body)

    def _ask_confirm(self, ctx: Ctx, body: str) -> None:
        self.wa.send_buttons(ctx.reply_to, body, [(BTN_CONFIRM, "Confirmar"), (BTN_FIX, "Corrigir")])

    def _open_visible(self, ctx: Ctx) -> list[Acao]:
        abertas = [a for a in self.repo.acoes() if a.aberta]
        return visible_actions(ctx.pessoa, abertas, ctx.pessoas)

    def _send_choose(self, ctx: Ctx, acoes: list[Acao], body: str) -> None:
        if len(acoes) <= 10:
            rows = [(f"act:{a.id}", f"#{a.id} {a.o_que}"[:24], f"{a.o_que} — vence {fmt_br(a.quando)}")
                    for a in acoes]
            self.wa.send_list(ctx.reply_to, body, "Escolher ação", rows)
        else:
            self._send(ctx, body + "\n" + "\n".join(f"• {linha_curta(a)}" for a in acoes[:30])
                       + "\nResponda com o número, ex.: #12")

    # ================= idle / awaiting_update =================

    def _classify(self, ctx: Ctx, s: Session) -> None:
        visiveis = self._open_visible(ctx)
        cls = self.agent.classificar(ctx.text, ctx.pessoa, visiveis, ctx.today)
        if cls.intencao == Intencao.listar:
            self._send_list_text(ctx, visiveis)
        elif cls.intencao == Intencao.nova_acao:
            self._continue_create(ctx, None)
        elif cls.intencao == Intencao.atualizar:
            self._do_update(ctx, hint_id=cls.action_id or s.action_id)
        else:
            self._send(ctx, HELP)

    def _send_list_text(self, ctx: Ctx, visiveis: list[Acao]) -> None:
        minhas = [a for a in visiveis if normalize(a.quem) == normalize(ctx.pessoa.nome)]
        equipe = [a for a in visiveis if a not in minhas]
        if not visiveis:
            self._send(ctx, "Você não tem ações abertas 🎉 Para criar uma, diga \"nova ação: …\"")
            return
        partes = []
        if minhas:
            partes.append("*Suas ações abertas:*\n" + "\n".join(f"• {linha_curta(a)}" for a in minhas))
        if equipe and is_manager(ctx.pessoa):
            partes.append("*Da equipe:*\n" + "\n".join(f"• {linha_curta(a)} ({a.quem})" for a in equipe[:30]))
        self._send(ctx, "\n\n".join(partes))

    # ================= atualização =================

    def _do_update(self, ctx: Ctx, hint_id: int | None, prev: dict | None = None) -> None:
        visiveis = self._open_visible(ctx)
        contexto = self.repo.get_acao(hint_id) if hint_id else None
        upd = self.agent.interpretar_atualizacao(
            ctx.text, ctx.pessoa, visiveis, contexto, ctx.today, draft=(prev or {}).get("update"))
        if prev:  # correção: mantém o que já tinha e sobrepõe o que mudou
            base = AtualizacaoAcao.model_validate(prev["update"])
            merged = base.model_dump()
            merged.update({k: v for k, v in upd.model_dump().items()
                           if v is not None and k not in ("campos_faltantes", "pergunta_ao_usuario")})
            merged["pergunta_ao_usuario"] = upd.pergunta_ao_usuario
            upd = AtualizacaoAcao.model_validate(merged)
            upd.action_id = hint_id or upd.action_id
        else:
            upd.action_id = upd.action_id or hint_id

        if upd.action_id is None:
            if len(visiveis) == 1:
                upd.action_id = visiveis[0].id
            elif not visiveis:
                self.db.reset_session(ctx.key, ctx.now)
                self._send(ctx, "Você não tem ações abertas. Para criar uma, diga \"nova ação: …\"")
                return
            else:
                self.db.save_session(ctx.key, "choosing_action", ctx.now,
                                     draft=self._draft_update(ctx, upd))
                self._send_choose(ctx, visiveis, upd.pergunta_ao_usuario or "Sobre qual ação você está falando?")
                return
        self._proceed_update(ctx, upd)

    def _draft_update(self, ctx: Ctx, upd: AtualizacaoAcao) -> dict:
        return {"kind": "update", "update": upd.model_dump(mode="json"), "raw": ctx.text, "source": ctx.source}

    def _proceed_update(self, ctx: Ctx, upd: AtualizacaoAcao) -> None:
        acao = self.repo.get_acao(upd.action_id) if upd.action_id else None
        if acao is None:
            self.db.reset_session(ctx.key, ctx.now)
            self._send(ctx, f"Não encontrei a ação #{upd.action_id}. Diga \"minhas ações\" para ver a lista.")
            return
        if not can_update(ctx.pessoa, acao, ctx.pessoas):
            self.db.reset_session(ctx.key, ctx.now)
            self._send(ctx, f"Você não tem permissão para atualizar a #{acao.id} (responsável: {acao.quem}).")
            return
        if upd.status == Status.cancelada and not can_cancel(ctx.pessoa, acao, ctx.pessoas):
            upd.status = None
            self._send(ctx, "Só gestores podem cancelar ações — vou ignorar o cancelamento.")
        if upd.status == Status.concluida:
            upd.percentual = 100
        if upd.bloqueio and upd.status is None:
            upd.status = Status.bloqueada

        if not upd.tem_conteudo():
            self.db.save_session(ctx.key, "awaiting_update", ctx.now, action_id=acao.id)
            self._send(ctx, upd.pergunta_ao_usuario or
                       f"O que mudou na *#{acao.id} {acao.o_que}*? Status, %, prazo ou algum bloqueio?")
            return

        self.db.save_session(ctx.key, "awaiting_confirm", ctx.now, action_id=acao.id,
                             draft=self._draft_update(ctx, upd))
        self._ask_confirm(ctx, resumo_atualizacao(acao, upd))
        if upd.pergunta_ao_usuario:
            self._send(ctx, f"💬 {upd.pergunta_ao_usuario}")

    # ================= escolha de ação =================

    def _on_choosing(self, ctx: Ctx, s: Session) -> None:
        visiveis = self._open_visible(ctx)
        chosen: int | None = None
        if ctx.button_id and ctx.button_id.startswith("act:"):
            chosen = int(ctx.button_id[4:])
        elif m := re.search(r"#?\s*(\d{1,6})\b", ctx.text):
            chosen = int(m.group(1))
        draft = s.draft or {}
        upd = AtualizacaoAcao.model_validate(draft.get("update") or {"action_id": None})
        if chosen is None:
            # resposta descritiva ("a do CRM"): reinterpreta junto com a fala original
            combined = f"{draft.get('raw', '')}\n(Sobre qual ação:) {ctx.text}"
            again = self.agent.interpretar_atualizacao(combined, ctx.pessoa, visiveis, None, ctx.today)
            chosen = again.action_id
            if chosen is not None and not upd.tem_conteudo():
                upd = again
        if chosen is None or chosen not in {a.id for a in visiveis}:
            self._send_choose(ctx, visiveis, "Não identifiquei a ação. Qual delas? (ou diga \"cancelar\")")
            return
        upd.action_id = chosen
        upd.pergunta_ao_usuario = None
        ctx.text = draft.get("raw", ctx.text)
        ctx.source = draft.get("source", ctx.source)
        self._proceed_update(ctx, upd)

    # ================= confirmação =================

    def _on_confirm(self, ctx: Ctx, s: Session) -> None:
        draft = s.draft or {}
        kind = draft.get("kind")
        yes = ctx.button_id == BTN_CONFIRM or (not ctx.button_id and ctx.norm in YES)
        no = ctx.button_id == BTN_FIX or (not ctx.button_id and ctx.norm in NO)
        if yes:
            if kind == "update":
                self._apply_update(ctx, s)
            elif kind == "create":
                self._apply_create(ctx, s)
            else:
                self.db.reset_session(ctx.key, ctx.now)
            return
        if no:
            if kind == "update":
                self.db.save_session(ctx.key, "awaiting_update", ctx.now, action_id=s.action_id, draft=draft)
            else:
                self.db.save_session(ctx.key, "creating_action", ctx.now, draft=draft)
            self._send(ctx, "Beleza! Me diga (áudio ou texto) o que devo corrigir.")
            return
        if ctx.button_id:  # botão antigo / desconhecido
            self._send(ctx, "Use os botões *Confirmar* ou *Corrigir* da última mensagem 🙂")
            return
        # texto livre = correção direta
        if kind == "update":
            self._do_update(ctx, hint_id=s.action_id, prev=draft)
        else:
            self._continue_create(ctx, draft)

    def _apply_update(self, ctx: Ctx, s: Session) -> None:
        draft = s.draft or {}
        upd = AtualizacaoAcao.model_validate(draft["update"])
        acao = self.repo.get_acao(upd.action_id or s.action_id or -1)
        if acao is None:
            self.db.reset_session(ctx.key, ctx.now)
            self._send(ctx, "Essa ação não existe mais na planilha. Nada foi alterado.")
            return
        changes: dict[str, Any] = {}
        if upd.status and upd.status.value != acao.status:
            changes["status"] = upd.status.value
            if acao.status == Status.bloqueada.value and upd.status != Status.bloqueada and not upd.bloqueio:
                changes["bloqueio"] = ""
        if upd.percentual is not None and upd.percentual != acao.percentual:
            changes["percentual"] = upd.percentual
        if upd.novo_prazo and upd.novo_prazo != acao.quando:
            changes["quando"] = upd.novo_prazo
        if upd.bloqueio and upd.bloqueio != acao.bloqueio:
            changes["bloqueio"] = upd.bloqueio
        if upd.observacao:
            changes["observacoes"] = upd.observacao
        stamp = ctx.now.replace(tzinfo=None, second=0, microsecond=0)
        changes["ultima_atualizacao"] = stamp
        try:
            self.repo.update_acao(acao.id, changes)
        except Exception:
            log.exception("Falha ao gravar #%s", acao.id)
            self._send(ctx, "Não consegui gravar na planilha agora 😕 Toque em *Confirmar* de novo em instantes.")
            return
        self._log(ctx, acao, changes, draft)
        self.db.reset_session(ctx.key, ctx.now)
        emoji = "🎉" if changes.get("status") == Status.concluida.value else "✅"
        self._send(ctx, f"{emoji} Atualizado! #{acao.id} {acao.o_que}")

    def _log(self, ctx: Ctx, acao: Acao, changes: dict[str, Any], draft: dict) -> None:
        rows = []
        source = draft.get("source", ctx.source)
        for attr, new in changes.items():
            if attr == "ultima_atualizacao":
                continue
            old = getattr(acao, attr, None)
            self.db.log_change(ctx.now, acao.id, ctx.key, attr, old, new, source, draft.get("raw"))
            rows.append([ctx.now.strftime("%Y-%m-%d %H:%M"), acao.id, ctx.pessoa.nome, attr,
                         "" if old is None else str(old), str(new), source])
        try:
            self.repo.append_log(rows)
        except Exception:
            log.exception("Falha ao espelhar log na planilha (não crítico)")

    # ================= nova ação =================

    def _continue_create(self, ctx: Ctx, draft: dict | None) -> None:
        draft = dict(draft or {"kind": "create", "nova": None, "raw": "", "source": ctx.source})
        prev = NovaAcao.model_validate(draft["nova"]) if draft.get("nova") else None
        draft["raw"] = (draft.get("raw", "") + "\n" + ctx.text).strip()

        if prev and draft.get("asked_optional") and ctx.norm in SKIP:
            nova = prev
        else:
            projetos = sorted({a.projeto for a in self.repo.acoes() if a.projeto})
            nova = self.agent.montar_nova_acao(ctx.text, ctx.pessoa, ctx.pessoas, projetos, ctx.today,
                                               draft=prev.model_dump(mode="json") if prev else None)
            if prev:
                for k, v in prev.model_dump().items():
                    if k not in ("campos_faltantes", "pergunta_ao_usuario") and getattr(nova, k) is None:
                        setattr(nova, k, v)

        aviso: str | None = None
        if not nova.quem and not is_manager(ctx.pessoa):
            nova.quem = ctx.pessoa.nome
        if nova.quem:
            if normalize(nova.quem) in ("eu", "mim", "eu mesmo", "eu mesma"):
                nova.quem = ctx.pessoa.nome
            cands = match_person(nova.quem, ctx.pessoas)
            if len(cands) == 1:
                nova.quem = cands[0].nome
            elif len(cands) > 1:
                opcoes = " ou ".join(c.nome for c in cands[:4])
                nova.quem = None
                self._save_create(ctx, draft, nova)
                self._send(ctx, f"Quem exatamente: {opcoes}?")
                return
            else:
                nome = nova.quem
                nova.quem = None
                self._save_create(ctx, draft, nova)
                self._send(ctx, f"Não achei \"{nome}\" na lista de pessoas. Quem é o responsável?")
                return
            if not can_create_for(ctx.pessoa, nova.quem):
                aviso = "Como membro, você só pode criar ações para você — deixei você como responsável."
                nova.quem = ctx.pessoa.nome

        if nova.quando and nova.quando < ctx.today:
            data = fmt_br_full(nova.quando)
            nova.quando = None
            self._save_create(ctx, draft, nova)
            self._send(ctx, f"O prazo {data} já passou. Qual é a data certa?")
            return

        faltando = [f for f in OBRIGATORIOS_NOVA_ACAO if not getattr(nova, f)]
        if faltando:
            self._save_create(ctx, draft, nova)
            pergunta = nova.pergunta_ao_usuario if nova.pergunta_ao_usuario else PERGUNTAS_PADRAO[faltando[0]]
            self._send(ctx, ((aviso + "\n") if aviso else "") + pergunta)
            return

        if not draft.get("asked_optional") and (not nova.por_que or not nova.como):
            draft["asked_optional"] = True
            self._save_create(ctx, draft, nova)
            falta = " e ".join(x for x, v in (("*por que* ela é importante", nova.por_que),
                                              ("*como* vai ser feita", nova.como)) if not v)
            self._send(ctx, ((aviso + "\n") if aviso else "") +
                       f"Quer me contar {falta}? Se não, responda \"pular\".")
            return

        draft["nova"] = nova.model_dump(mode="json")
        self.db.save_session(ctx.key, "awaiting_confirm", ctx.now, draft=draft)
        if aviso:
            self._send(ctx, aviso)
        self._ask_confirm(ctx, resumo_nova(nova))

    def _save_create(self, ctx: Ctx, draft: dict, nova: NovaAcao) -> None:
        draft["nova"] = nova.model_dump(mode="json")
        self.db.save_session(ctx.key, "creating_action", ctx.now, draft=draft)

    def _apply_create(self, ctx: Ctx, s: Session) -> None:
        draft = s.draft or {}
        nova = NovaAcao.model_validate(draft["nova"])
        acao = Acao(
            id=0, projeto=nova.projeto or "", o_que=nova.o_que or "", por_que=nova.por_que or "",
            onde=nova.onde or "", quando=nova.quando, quem=nova.quem or ctx.pessoa.nome,
            como=nova.como or "", quanto=nova.quanto or "", status=Status.nao_iniciada.value, percentual=0,
            ultima_atualizacao=ctx.now.replace(tzinfo=None, second=0, microsecond=0),
            observacoes=f"Criada por {ctx.pessoa.nome} via WhatsApp",
        )
        try:
            new_id = self.repo.create_acao(acao)
        except Exception:
            log.exception("Falha ao criar ação")
            self._send(ctx, "Não consegui gravar na planilha agora 😕 Toque em *Confirmar* de novo em instantes.")
            return
        acao.id = new_id
        self.db.log_change(ctx.now, new_id, ctx.key, "criacao", None, acao.o_que,
                           draft.get("source", ctx.source), draft.get("raw"))
        try:
            self.repo.append_log([[ctx.now.strftime("%Y-%m-%d %H:%M"), new_id, ctx.pessoa.nome, "criacao", "",
                                   acao.o_que, draft.get("source", ctx.source)]])
        except Exception:
            log.exception("Falha ao espelhar log na planilha (não crítico)")
        self.db.reset_session(ctx.key, ctx.now)
        self._send(ctx, f"✅ Ação *#{new_id} {acao.o_que}* criada — prazo {fmt_br_full(acao.quando)}.")

        if normalize(acao.quem) != normalize(ctx.pessoa.nome):
            dono = next((p for p in ctx.pessoas if normalize(p.nome) == normalize(acao.quem)), None)
            if dono and dono.telefone and dono.ativo:
                try:
                    self.wa.send_template(digits(dono.telefone), "nova_acao_atribuida",
                                          [dono.nome.split()[0], f"#{new_id} {acao.o_que}",
                                           fmt_br_full(acao.quando), ctx.pessoa.nome])
                except Exception:
                    log.exception("Falha ao avisar %s da nova ação", dono.nome)
