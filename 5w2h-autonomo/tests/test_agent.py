"""Frases reais → saída esperada, contra o modelo de verdade.

Só roda com OPENAI_API_KEY no ambiente (custa centavos):
    OPENAI_API_KEY=sk-... pytest tests/test_agent.py -v
"""
import os
from datetime import date

import pytest

from app.schemas import Acao, Intencao, Pessoa, Status

pytestmark = pytest.mark.skipif(not os.getenv("OPENAI_API_KEY"), reason="sem OPENAI_API_KEY")

HOJE = date(2026, 12, 2)  # quarta
JOAO = Pessoa("João Silva", "5511999998888", "Alberto", "membro")
PESSOAS = [JOAO, Pessoa("Maria Souza", "5511977776666", "Alberto", "membro")]
ACOES = [
    Acao(12, "Comercial Q1", "Treinar equipe no CRM", quando=date(2026, 12, 5), quem="João Silva",
         status="Em andamento", percentual=40),
    Acao(13, "Comercial Q1", "Revisar funil de vendas", quando=date(2026, 12, 20), quem="João Silva",
         status="Não iniciada", percentual=0),
]


@pytest.fixture(scope="module")
def agent():
    from openai import OpenAI

    from app.agent import OpenAIAgent

    return OpenAIAgent(OpenAI(), os.getenv("OPENAI_MODEL", "gpt-4o-mini"))


@pytest.mark.parametrize("frase,intencao", [
    ("terminei o treinamento do CRM", Intencao.atualizar),
    ("nova ação: mandar proposta pro cliente Acme até sexta", Intencao.nova_acao),
    ("quais são minhas pendências?", Intencao.listar),
    ("bom dia!", Intencao.outro),
])
def test_classificacao(agent, frase, intencao):
    assert agent.classificar(frase, JOAO, ACOES, HOJE).intencao == intencao


def test_concluiu(agent):
    u = agent.interpretar_atualizacao("terminei o treinamento do CRM", JOAO, ACOES, None, HOJE)
    assert u.action_id == 12 and u.status == Status.concluida and u.percentual == 100


def test_bloqueio_e_prazo_relativo(agent):
    u = agent.interpretar_atualizacao(
        "o treinamento tá uns 70%, mas o fornecedor ainda não mandou o material, joga o prazo pra sexta que vem",
        JOAO, ACOES, None, HOJE)
    assert u.action_id == 12 and u.percentual == 70 and u.status == Status.bloqueada
    assert u.bloqueio and u.novo_prazo == date(2026, 12, 11)


def test_ambiguo(agent):
    u = agent.interpretar_atualizacao("tá andando, uns 30%", JOAO, ACOES, None, HOJE)
    assert u.action_id is None and u.pergunta_ao_usuario


def test_nova_acao(agent):
    n = agent.montar_nova_acao("nova ação: eu vou enviar a proposta pro cliente Acme até sexta",
                               JOAO, PESSOAS, ["Comercial Q1"], HOJE)
    assert n.quem == "João Silva" and n.quando == date(2026, 12, 4)
    assert n.o_que and n.o_que.split()[0].lower().endswith("r")  # verbo no infinitivo
    assert n.por_que is None
