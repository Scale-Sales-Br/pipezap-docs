from datetime import date, datetime, timedelta

from app.db import DB
from app.scheduler import Jobs, classify_action, lista_template, plan_reminders
from app.schemas import Acao

from .fakes import NOW, TZ, FakeRepo, FakeWA, acoes_padrao, pessoas_padrao

HOJE = NOW.date()  # quarta 2026-12-02


def acao(**kw) -> Acao:
    base = dict(id=1, o_que="X", quem="João Silva", status="Em andamento",
                ultima_atualizacao=datetime(2026, 12, 1, 9, 0))
    base.update(kw)
    return Acao(**base)


def test_classify_action():
    assert classify_action(acao(quando=HOJE), HOJE, None, 7) == "due_today"
    assert classify_action(acao(quando=HOJE + timedelta(days=3)), HOJE, None, 7) == "due_soon"
    assert classify_action(acao(quando=HOJE + timedelta(days=2)), HOJE, HOJE - timedelta(days=1), 7) is None
    assert classify_action(acao(quando=HOJE - timedelta(days=1)), HOJE, None, 7) == "overdue"
    # atrasada cobrada ontem (1 dia útil) → não repete; cobrada segunda (2 dias úteis) → repete
    assert classify_action(acao(quando=HOJE - timedelta(days=5)), HOJE, HOJE - timedelta(days=1), 7) is None
    assert classify_action(acao(quando=HOJE - timedelta(days=5)), HOJE, HOJE - timedelta(days=2), 7) == "overdue"
    # parada há 10 dias, prazo longe
    velha = acao(quando=HOJE + timedelta(days=30), ultima_atualizacao=datetime(2026, 11, 20, 9))
    assert classify_action(velha, HOJE, None, 7) == "stale"
    assert classify_action(velha, HOJE, HOJE - timedelta(days=3), 7) is None
    assert classify_action(acao(quando=HOJE, status="Concluída"), HOJE, None, 7) is None
    # atualizada hoje → não cobra
    assert classify_action(acao(quando=HOJE, ultima_atualizacao=datetime(2026, 12, 2, 8)), HOJE, None, 7) is None


def test_plan_agrupa_por_pessoa():
    acoes = [
        acao(id=1, quando=HOJE + timedelta(days=3)),
        acao(id=2, quando=HOJE - timedelta(days=4)),
        acao(id=3, quem="Maria Souza", quando=HOJE),
        acao(id=4, quem="Inativo", quando=HOJE),
        acao(id=5, quem="Fulano Inexistente", quando=HOJE),
    ]
    plano = plan_reminders(acoes, pessoas_padrao(), HOJE, {}, set(), 7)
    por_nome = {c.pessoa.nome: c for c in plano}
    assert set(por_nome) == {"João Silva", "Maria Souza"}
    assert [i.acao.id for i in por_nome["João Silva"].itens] == [2, 1]  # atrasada primeiro
    assert por_nome["João Silva"].kind == "overdue"
    # já cobrado hoje → fica de fora
    plano2 = plan_reminders(acoes, pessoas_padrao(), HOJE, {}, {"5511999998888"}, 7)
    assert {c.pessoa.nome for c in plano2} == {"Maria Souza"}


def test_lista_template_sem_quebra_de_linha():
    txt = lista_template([f"• #{i} ação" for i in range(12)])
    assert "\n" not in txt and "(+4 outras)" in txt


def make_jobs(acoes=None, clock=lambda: NOW):
    db, repo, wa = DB(":memory:"), FakeRepo(acoes or acoes_padrao(), pessoas_padrao()), FakeWA()
    return Jobs(db, repo, wa, TZ, 7, 48, clock=clock), db, repo, wa


def test_job_diario_envia_uma_vez_por_dia():
    acoes = [acao(id=1, quando=HOJE), acao(id=2, quando=HOJE + timedelta(days=1))]
    jobs, db, repo, wa = make_jobs(acoes)
    assert jobs.daily_reminders() == 1
    tipo, to, (name, params) = wa.last()
    assert name == "cobranca_5w2h" and params[0] == "João" and "#1" in params[1] and "#2" in params[1]
    assert db.get_session("5511999998888").state == "awaiting_update"
    assert jobs.daily_reminders() == 0  # segunda execução no mesmo dia não reenvia


def test_escalonamento_apos_48h_sem_resposta():
    acoes = [acao(id=1, quando=HOJE - timedelta(days=1), ultima_atualizacao=datetime(2026, 11, 20, 9))]
    t0 = NOW - timedelta(hours=50)
    jobs, db, repo, wa = make_jobs(acoes)
    db.add_reminder("5511999998888", [1], "overdue", t0)
    assert jobs.escalations() == 1
    tipo, to, (name, params) = wa.last()
    assert to == "5511955554444" and name == "escalonamento_gestor" and params[1] == "João Silva"
    assert jobs.escalations() == 0  # não escala duas vezes


def test_escalonamento_nao_ocorre_se_acao_foi_atualizada():
    acoes = [acao(id=1, quando=HOJE - timedelta(days=1), ultima_atualizacao=datetime(2026, 12, 1, 9))]
    jobs, db, repo, wa = make_jobs(acoes)
    db.add_reminder("5511999998888", [1], "overdue", NOW - timedelta(hours=50))
    assert jobs.escalations() == 0


def test_escalonamento_nao_ocorre_se_respondeu():
    acoes = [acao(id=1, quando=HOJE - timedelta(days=1))]
    jobs, db, repo, wa = make_jobs(acoes)
    db.add_reminder("5511999998888", [1], "overdue", NOW - timedelta(hours=50))
    db.mark_answered("5511999998888", NOW - timedelta(hours=40))
    assert jobs.escalations() == 0


def test_resumo_semanal_para_gestor():
    acoes = acoes_padrao() + [
        acao(id=20, quem="Maria Souza", status="Concluída", ultima_atualizacao=datetime(2026, 11, 30, 10)),
        acao(id=21, quem="João Silva", quando=date(2026, 11, 25)),
        acao(id=22, quem="João Silva", status="Bloqueada", quando=date(2026, 12, 25)),
    ]
    jobs, db, repo, wa = make_jobs(acoes)
    assert jobs.weekly_summary() == 1
    tipo, to, (name, params) = wa.last()
    assert to == "5511955554444" and name == "resumo_semanal"
    assert params[1].startswith("1 —") and "#21" in params[2] and "#22" in params[3]
