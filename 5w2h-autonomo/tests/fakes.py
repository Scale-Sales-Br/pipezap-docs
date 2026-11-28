"""Fakes em memória para testar router/scheduler sem Meta, Google ou OpenAI."""
from __future__ import annotations

import copy
from datetime import date, datetime
from typing import Any, Callable
from zoneinfo import ZoneInfo

from app.schemas import Acao, AtualizacaoAcao, Classificacao, NovaAcao, Pessoa

TZ = ZoneInfo("America/Sao_Paulo")
NOW = datetime(2026, 12, 2, 10, 0, tzinfo=TZ)  # quarta-feira


class FakeRepo:
    def __init__(self, acoes: list[Acao], pessoas: list[Pessoa]):
        self._acoes = {a.id: a for a in acoes}
        self._pessoas = pessoas
        self.log_rows: list[list[Any]] = []
        self.updates: list[tuple[int, dict]] = []

    def acoes(self) -> list[Acao]:
        return [copy.deepcopy(a) for a in self._acoes.values()]

    def pessoas(self) -> list[Pessoa]:
        return list(self._pessoas)

    def get_acao(self, action_id: int) -> Acao | None:
        a = self._acoes.get(action_id)
        return copy.deepcopy(a) if a else None

    def update_acao(self, action_id: int, changes: dict[str, Any]) -> None:
        a = self._acoes[action_id]
        for k, v in changes.items():
            setattr(a, k, v)
        self.updates.append((action_id, changes))

    def create_acao(self, acao: Acao) -> int:
        acao.id = max(self._acoes, default=0) + 1
        self._acoes[acao.id] = copy.deepcopy(acao)
        return acao.id

    def append_log(self, rows: list[list[Any]]) -> None:
        self.log_rows.extend(rows)


class FakeWA:
    def __init__(self):
        self.sent: list[tuple[str, str, Any]] = []  # (tipo, to, conteúdo)

    def send_text(self, to, body):
        self.sent.append(("text", to, body))

    def send_buttons(self, to, body, buttons):
        self.sent.append(("buttons", to, body))

    def send_list(self, to, body, button, rows):
        self.sent.append(("list", to, [r[0] for r in rows]))

    def send_template(self, to, name, params):
        self.sent.append(("template", to, (name, params)))

    def download_media(self, media_id):
        return b"fake-ogg", "audio/ogg"

    def last(self):
        return self.sent[-1]

    def bodies(self) -> str:
        return "\n".join(str(c) for _, _, c in self.sent)


class FakeAgent:
    """Respostas definidas por função; cada chamada é registrada."""

    def __init__(self,
                 classificar: Callable[[str], Classificacao] | None = None,
                 atualizar: Callable[[str, dict | None], AtualizacaoAcao] | None = None,
                 nova: Callable[[str, dict | None], NovaAcao] | None = None):
        self._c, self._u, self._n = classificar, atualizar, nova
        self.calls: list[tuple[str, str]] = []

    def classificar(self, texto, pessoa, acoes, hoje):
        self.calls.append(("classificar", texto))
        return self._c(texto)

    def interpretar_atualizacao(self, texto, pessoa, acoes, contexto, hoje, draft=None):
        self.calls.append(("atualizar", texto))
        return self._u(texto, draft)

    def montar_nova_acao(self, texto, pessoa, pessoas, projetos, hoje, draft=None):
        self.calls.append(("nova", texto))
        return self._n(texto, draft)


def pessoas_padrao() -> list[Pessoa]:
    return [
        Pessoa("João Silva", "5511999998888", "Alberto", "membro"),
        Pessoa("Maria Souza", "5511977776666", "Alberto", "membro"),
        Pessoa("Alberto Lima", "5511955554444", "", "gestor"),
        Pessoa("Inativo", "5511900000000", "Alberto", "membro", ativo=False),
    ]


def acoes_padrao() -> list[Acao]:
    return [
        Acao(12, "Comercial Q1", "Treinar equipe no CRM", quando=date(2026, 12, 5), quem="João Silva",
             status="Em andamento", percentual=40, ultima_atualizacao=datetime(2026, 11, 30, 9, 0)),
        Acao(13, "Comercial Q1", "Revisar funil", quando=date(2026, 12, 20), quem="João Silva",
             status="Não iniciada", percentual=0, ultima_atualizacao=datetime(2026, 11, 30, 9, 0)),
        Acao(14, "Marketing", "Lançar campanha", quando=date(2026, 12, 10), quem="Maria Souza",
             status="Em andamento", percentual=10, ultima_atualizacao=datetime(2026, 11, 30, 9, 0)),
    ]
