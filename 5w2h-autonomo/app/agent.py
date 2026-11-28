"""LLM: classificar intenção, interpretar atualização, montar nova ação (Structured Outputs)."""
from __future__ import annotations

import json
from datetime import date
from typing import Protocol, TypeVar

from openai import OpenAI
from pydantic import BaseModel

from .prompts import PROMPT_ATUALIZACAO, PROMPT_CLASSIFICACAO, PROMPT_NOVA_ACAO, RASCUNHO_SUFIXO
from .schemas import Acao, AtualizacaoAcao, Classificacao, NovaAcao, Pessoa

T = TypeVar("T", bound=BaseModel)


def linha_acao(a: Acao) -> str:
    pct = f"{a.percentual}%" if a.percentual is not None else "-"
    prazo = a.quando.isoformat() if a.quando else "sem prazo"
    return f"#{a.id} | {a.o_que} | prazo {prazo} | {a.status} | {pct} | {a.quem}"


def lista_acoes(acoes: list[Acao]) -> str:
    return "\n".join(linha_acao(a) for a in acoes) or "(nenhuma ação aberta)"


def _rascunho(draft: dict | None) -> str:
    return RASCUNHO_SUFIXO.format(draft=json.dumps(draft, ensure_ascii=False, default=str)) if draft else ""


class Agent(Protocol):
    def classificar(self, texto: str, pessoa: Pessoa, acoes: list[Acao], hoje: date) -> Classificacao: ...
    def interpretar_atualizacao(self, texto: str, pessoa: Pessoa, acoes: list[Acao],
                                contexto: Acao | None, hoje: date, draft: dict | None = None) -> AtualizacaoAcao: ...
    def montar_nova_acao(self, texto: str, pessoa: Pessoa, pessoas: list[Pessoa], projetos: list[str],
                         hoje: date, draft: dict | None = None) -> NovaAcao: ...


class OpenAIAgent:
    def __init__(self, client: OpenAI, model: str):
        self.client = client
        self.model = model

    def _parse(self, system: str, user: str, schema: type[T]) -> T:
        resp = self.client.chat.completions.parse(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format=schema,
            temperature=0,
        )
        parsed = resp.choices[0].message.parsed
        if parsed is None:  # recusa do modelo
            raise RuntimeError(f"LLM não retornou {schema.__name__}: {resp.choices[0].message.refusal}")
        return parsed

    def classificar(self, texto: str, pessoa: Pessoa, acoes: list[Acao], hoje: date) -> Classificacao:
        system = PROMPT_CLASSIFICACAO.format(hoje=hoje.isoformat(), nome=pessoa.nome, lista_acoes=lista_acoes(acoes))
        return self._parse(system, texto, Classificacao)

    def interpretar_atualizacao(self, texto, pessoa, acoes, contexto, hoje, draft=None) -> AtualizacaoAcao:
        system = PROMPT_ATUALIZACAO.format(
            hoje=f"{hoje.isoformat()} ({_DIAS[hoje.weekday()]})",
            nome=pessoa.nome,
            lista_acoes=lista_acoes(acoes),
            acao_contexto=linha_acao(contexto) if contexto else "nenhuma",
            rascunho=_rascunho(draft),
        )
        return self._parse(system, texto, AtualizacaoAcao)

    def montar_nova_acao(self, texto, pessoa, pessoas, projetos, hoje, draft=None) -> NovaAcao:
        system = PROMPT_NOVA_ACAO.format(
            hoje=f"{hoje.isoformat()} ({_DIAS[hoje.weekday()]})",
            nome=pessoa.nome,
            lista_pessoas=", ".join(p.nome for p in pessoas if p.ativo) or "(nenhuma)",
            lista_projetos=", ".join(projetos) or "(nenhum)",
            rascunho=_rascunho(draft),
        )
        return self._parse(system, texto, NovaAcao)


_DIAS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]
