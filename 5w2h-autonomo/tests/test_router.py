from datetime import date

import pytest

from app.db import DB
from app.router import Router, match_person
from app.schemas import AtualizacaoAcao, Classificacao, Intencao, NovaAcao, Status

from .fakes import NOW, TZ, FakeAgent, FakeRepo, FakeWA, acoes_padrao, pessoas_padrao

JOAO = "5511999998888"
JOAO_SEM_9 = "551199998888"
MARIA = "5511977776666"
ALBERTO = "5511955554444"


def make(agent: FakeAgent, transcript: str = "áudio transcrito"):
    db = DB(":memory:")
    repo = FakeRepo(acoes_padrao(), pessoas_padrao())
    wa = FakeWA()
    router = Router(db, repo, wa, agent, lambda b, m: transcript, TZ, clock=lambda: NOW)
    return router, db, repo, wa


def cls(intencao, action_id=None):
    return lambda texto: Classificacao(intencao=intencao, action_id=action_id)


def test_numero_nao_cadastrado():
    router, db, repo, wa = make(FakeAgent())
    router.handle("5599911112222", "text", "oi")
    assert "não está cadastrado" in wa.last()[2]


def test_pessoa_inativa_nao_e_atendida():
    router, db, repo, wa = make(FakeAgent())
    router.handle("5511900000000", "text", "oi")
    assert "não está cadastrado" in wa.last()[2]


def test_atualizacao_completa_com_confirmacao():
    agent = FakeAgent(
        classificar=cls(Intencao.atualizar, 12),
        atualizar=lambda t, d: AtualizacaoAcao(action_id=12, status=Status.bloqueada, percentual=70,
                                               novo_prazo=date(2026, 12, 12), bloqueio="fornecedor não enviou"),
    )
    router, db, repo, wa = make(agent)
    router.handle(JOAO, "text", "a 12 tá 70%, travada no fornecedor, empurra pro dia 12")
    tipo, _, body = wa.last()
    assert tipo == "buttons"
    assert "#12 Treinar equipe no CRM" in body and "70%" in body and "12/12/2026" in body
    assert repo.updates == []  # nada gravado sem confirmação
    assert db.get_session(JOAO).state == "awaiting_confirm"

    router.handle(JOAO, "interactive", "Confirmar", button_id="confirm")
    a = repo.get_acao(12)
    assert a.status == "Bloqueada" and a.percentual == 70 and a.quando == date(2026, 12, 12)
    assert a.bloqueio == "fornecedor não enviou"
    assert "Atualizado" in wa.last()[2]
    assert db.get_session(JOAO).state == "idle"
    fields = {r["field"] for r in db.changes_for(12)}
    assert fields == {"status", "percentual", "quando", "bloqueio"}
    assert repo.log_rows and repo.log_rows[0][2] == "João Silva"


def test_telefone_sem_nono_digito_e_reconhecido():
    agent = FakeAgent(classificar=cls(Intencao.outro))
    router, db, repo, wa = make(agent)
    router.handle(JOAO_SEM_9, "text", "oi")
    assert "5W2H" in wa.last()[2]
    assert wa.last()[1] == JOAO_SEM_9  # responde no wa_id que mandou


def test_concluida_forca_100_e_limpa_bloqueio():
    repo_acoes = acoes_padrao()
    agent = FakeAgent(classificar=cls(Intencao.atualizar, 12),
                      atualizar=lambda t, d: AtualizacaoAcao(action_id=12, status=Status.concluida))
    router, db, repo, wa = make(agent)
    repo._acoes[12].status = "Bloqueada"
    repo._acoes[12].bloqueio = "algo"
    router.handle(JOAO, "text", "terminei o treinamento")
    router.handle(JOAO, "text", "sim")
    a = repo.get_acao(12)
    assert a.status == "Concluída" and a.percentual == 100 and a.bloqueio == ""
    assert "🎉" in wa.last()[2]


def test_corrigir_mantem_rascunho_e_sobrepoe():
    def atualizar(t, d):
        if d is None:
            return AtualizacaoAcao(action_id=12, percentual=70, novo_prazo=date(2026, 12, 5))
        return AtualizacaoAcao(action_id=None, percentual=80)

    agent = FakeAgent(classificar=cls(Intencao.atualizar, 12), atualizar=atualizar)
    router, db, repo, wa = make(agent)
    router.handle(JOAO, "text", "70%")
    router.handle(JOAO, "interactive", "Corrigir", button_id="fix")
    assert db.get_session(JOAO).state == "awaiting_update"
    router.handle(JOAO, "text", "na verdade 80%")
    tipo, _, body = wa.last()
    assert tipo == "buttons" and "80%" in body and "05/12/2026" in body
    router.handle(JOAO, "interactive", "Confirmar", button_id="confirm")
    assert repo.get_acao(12).percentual == 80


def test_texto_livre_na_confirmacao_vira_correcao():
    def atualizar(t, d):
        return AtualizacaoAcao(action_id=12, percentual=50 if d is None else 60)

    agent = FakeAgent(classificar=cls(Intencao.atualizar, 12), atualizar=atualizar)
    router, db, repo, wa = make(agent)
    router.handle(JOAO, "text", "50%")
    router.handle(JOAO, "text", "não, é 60%")
    # "não, é 60%" não é exatamente "não": é tratado como correção
    assert "60%" in wa.last()[2]


def test_ambiguo_pede_escolha_e_aceita_lista():
    agent = FakeAgent(classificar=cls(Intencao.atualizar),
                      atualizar=lambda t, d: AtualizacaoAcao(action_id=None, percentual=30,
                                                             pergunta_ao_usuario="É a #12 ou a #13?"))
    router, db, repo, wa = make(agent)
    router.handle(JOAO, "text", "tá 30%")
    tipo, _, rows = wa.last()
    assert tipo == "list" and rows == ["act:12", "act:13"]
    assert db.get_session(JOAO).state == "choosing_action"
    router.handle(JOAO, "interactive", "#13 Revisar funil", button_id="act:13")
    tipo, _, body = wa.last()
    assert tipo == "buttons" and "#13 Revisar funil" in body and "30%" in body


def test_escolha_por_numero_digitado():
    agent = FakeAgent(classificar=cls(Intencao.atualizar),
                      atualizar=lambda t, d: AtualizacaoAcao(action_id=None, percentual=30))
    router, db, repo, wa = make(agent)
    router.handle(JOAO, "text", "tá 30%")
    router.handle(JOAO, "text", "#12")
    assert wa.last()[0] == "buttons" and "#12" in wa.last()[2]


def test_membro_nao_atualiza_acao_de_outro():
    agent = FakeAgent(classificar=cls(Intencao.atualizar, 14),
                      atualizar=lambda t, d: AtualizacaoAcao(action_id=14, percentual=90))
    router, db, repo, wa = make(agent)
    router.handle(JOAO, "text", "a 14 tá 90%")
    assert "permissão" in wa.last()[2]
    assert repo.updates == []


def test_gestor_atualiza_acao_da_equipe_e_pode_cancelar():
    agent = FakeAgent(classificar=cls(Intencao.atualizar, 14),
                      atualizar=lambda t, d: AtualizacaoAcao(action_id=14, status=Status.cancelada))
    router, db, repo, wa = make(agent)
    router.handle(ALBERTO, "text", "cancela a 14")
    router.handle(ALBERTO, "interactive", "Confirmar", button_id="confirm")
    assert repo.get_acao(14).status == "Cancelada"


def test_membro_nao_pode_cancelar():
    agent = FakeAgent(classificar=cls(Intencao.atualizar, 12),
                      atualizar=lambda t, d: AtualizacaoAcao(action_id=12, status=Status.cancelada))
    router, db, repo, wa = make(agent)
    router.handle(JOAO, "text", "cancela a 12")
    assert any("Só gestores" in str(c) for _, _, c in wa.sent)
    assert db.get_session(JOAO).state == "awaiting_update"  # sem conteúdo → pergunta o que mudou


def test_audio_e_transcrito():
    agent = FakeAgent(classificar=cls(Intencao.atualizar, 12),
                      atualizar=lambda t, d: AtualizacaoAcao(action_id=12, percentual=55))
    router, db, repo, wa = make(agent, transcript="tá cinquenta e cinco por cento")
    router.handle(JOAO, "audio", media_id="MEDIA1")
    assert ("classificar", "tá cinquenta e cinco por cento") in agent.calls
    router.handle(JOAO, "interactive", button_id="confirm", text="Confirmar")
    assert db.changes_for(12)[0]["source"] == "audio"


def test_tipo_nao_suportado():
    router, db, repo, wa = make(FakeAgent())
    router.handle(JOAO, "image")
    assert "texto" in wa.last()[2] and "áudio" in wa.last()[2]


def test_listar():
    router, db, repo, wa = make(FakeAgent(classificar=cls(Intencao.listar)))
    router.handle(JOAO, "text", "minhas ações")
    body = wa.last()[2]
    assert "#12" in body and "#13" in body and "#14" not in body


def test_cancelar_fluxo_aborta_sem_gravar():
    agent = FakeAgent(classificar=cls(Intencao.atualizar, 12),
                      atualizar=lambda t, d: AtualizacaoAcao(action_id=12, percentual=99))
    router, db, repo, wa = make(agent)
    router.handle(JOAO, "text", "99%")
    router.handle(JOAO, "text", "cancelar")
    assert db.get_session(JOAO).state == "idle" and repo.updates == []


# ---------------- nova ação ----------------

def test_nova_acao_pergunta_faltantes_e_opcionais():
    def nova(t, d):
        if d is None:
            return NovaAcao(o_que="Enviar proposta ao cliente X", quem="eu", campos_faltantes=["quando"],
                            pergunta_ao_usuario="Qual o prazo?")
        if "sexta" in t:
            return NovaAcao(**{**d, "quando": date(2026, 12, 4)})
        return NovaAcao(**{**d, "por_que": "fechar o contrato"})

    agent = FakeAgent(classificar=cls(Intencao.nova_acao), nova=nova)
    router, db, repo, wa = make(agent)
    router.handle(JOAO, "text", "nova ação: enviar proposta pro cliente X")
    assert wa.last()[2] == "Qual o prazo?"
    assert db.get_session(JOAO).state == "creating_action"
    router.handle(JOAO, "text", "sexta")
    assert "por que" in wa.last()[2] and "pular" in wa.last()[2]
    router.handle(JOAO, "text", "pular")
    tipo, _, body = wa.last()
    assert tipo == "buttons" and "Quem: João Silva" in body and "04/12/2026" in body
    router.handle(JOAO, "interactive", button_id="confirm", text="Confirmar")
    nova_acao = repo.get_acao(15)
    assert nova_acao.o_que == "Enviar proposta ao cliente X" and nova_acao.quem == "João Silva"
    assert nova_acao.status == "Não iniciada"
    assert "#15" in wa.last()[2]
    assert not any(t == "template" for t, _, _ in wa.sent)  # criou para si: sem aviso


def test_membro_nao_cria_para_outro():
    agent = FakeAgent(classificar=cls(Intencao.nova_acao),
                      nova=lambda t, d: NovaAcao(o_que="Fazer X", quem="Maria Souza", quando=date(2026, 12, 9),
                                                 por_que="a", como="b"))
    router, db, repo, wa = make(agent)
    router.handle(JOAO, "text", "nova ação pra Maria")
    assert "só pode criar ações para você" in wa.bodies()
    assert "Quem: João Silva" in wa.last()[2]


def test_gestor_cria_para_equipe_e_avisa_responsavel():
    agent = FakeAgent(classificar=cls(Intencao.nova_acao),
                      nova=lambda t, d: NovaAcao(o_que="Fazer X", quem="maria", quando=date(2026, 12, 9),
                                                 por_que="a", como="b"))
    router, db, repo, wa = make(agent)
    router.handle(ALBERTO, "text", "nova ação pra maria")
    assert "Quem: Maria Souza" in wa.last()[2]
    router.handle(ALBERTO, "text", "ok")
    tipo, to, (name, params) = wa.last()
    assert tipo == "template" and to == MARIA and name == "nova_acao_atribuida"
    assert params[0] == "Maria" and params[3] == "Alberto Lima"


def test_prazo_no_passado_e_rejeitado():
    agent = FakeAgent(classificar=cls(Intencao.nova_acao),
                      nova=lambda t, d: NovaAcao(o_que="Fazer X", quem="eu", quando=date(2026, 11, 1)))
    router, db, repo, wa = make(agent)
    router.handle(JOAO, "text", "nova ação fazer x dia 1/11")
    assert "já passou" in wa.last()[2]


def test_match_person():
    ps = pessoas_padrao()
    assert [p.nome for p in match_person("joão", ps)] == ["João Silva"]
    assert [p.nome for p in match_person("Maria Sousa", ps)] == ["Maria Souza"]
    assert match_person("Zé", ps) == []
    assert match_person("Inativo", ps) == []


def test_sessao_expirada_nao_confirma_rascunho_antigo():
    from datetime import timedelta

    agent = FakeAgent(classificar=cls(Intencao.outro),
                      atualizar=lambda t, d: AtualizacaoAcao(action_id=12, percentual=10))
    router, db, repo, wa = make(agent)
    db.save_session(JOAO, "awaiting_confirm", NOW - timedelta(days=2), action_id=12,
                    draft={"kind": "update", "update": {"action_id": 12, "percentual": 10}, "raw": "x"})
    router.handle(JOAO, "text", "sim")
    assert repo.updates == []
