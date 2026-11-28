"""Modelos Pydantic: saídas do LLM (item 6) e entidades da planilha."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum

from pydantic import BaseModel, Field


class Status(str, Enum):
    nao_iniciada = "Não iniciada"
    em_andamento = "Em andamento"
    bloqueada = "Bloqueada"
    concluida = "Concluída"
    cancelada = "Cancelada"


STATUS_FECHADOS = {Status.concluida.value, Status.cancelada.value}


class Intencao(str, Enum):
    atualizar = "atualizar"
    nova_acao = "nova_acao"
    listar = "listar"
    outro = "outro"


class Classificacao(BaseModel):
    intencao: Intencao
    action_id: int | None = Field(None, description="ID citado ou inferido com alta confiança")


class AtualizacaoAcao(BaseModel):
    action_id: int | None
    status: Status | None = None
    percentual: int | None = Field(None, ge=0, le=100)
    novo_prazo: date | None = None
    bloqueio: str | None = None
    observacao: str | None = None
    campos_faltantes: list[str] = Field(default_factory=list)
    pergunta_ao_usuario: str | None = Field(None, description="Uma pergunta curta se algo essencial faltar")

    def tem_conteudo(self) -> bool:
        return any(
            v is not None
            for v in (self.status, self.percentual, self.novo_prazo, self.bloqueio, self.observacao)
        )


class NovaAcao(BaseModel):
    projeto: str | None = None
    o_que: str | None = None
    por_que: str | None = None
    onde: str | None = None
    quando: date | None = None
    quem: str | None = None
    como: str | None = None
    quanto: str | None = None
    campos_faltantes: list[str] = Field(default_factory=list)
    pergunta_ao_usuario: str | None = None


OBRIGATORIOS_NOVA_ACAO = ("o_que", "quem", "quando")


# ---------- Entidades da planilha ----------

@dataclass
class Pessoa:
    nome: str
    telefone: str
    gestor: str = ""
    papel: str = "membro"  # membro | gestor | admin
    ativo: bool = True


@dataclass
class Acao:
    id: int
    projeto: str = ""
    o_que: str = ""
    por_que: str = ""
    onde: str = ""
    quando: date | None = None
    quem: str = ""
    como: str = ""
    quanto: str = ""
    status: str = Status.nao_iniciada.value
    percentual: int | None = None
    bloqueio: str = ""
    ultima_atualizacao: datetime | None = None
    observacoes: str = ""

    @property
    def aberta(self) -> bool:
        return self.status not in STATUS_FECHADOS
