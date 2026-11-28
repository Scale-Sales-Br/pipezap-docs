import hashlib
import hmac
import json

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import DB
from app.main import Services, create_app
from app.router import Router
from app.scheduler import Jobs
from app.schemas import Classificacao, Intencao
from app.sheets import row_to_acao, row_to_pessoa
from app.utils import parse_date, phone_variants
from app.whatsapp import extract_messages

from .fakes import NOW, TZ, FakeAgent, FakeRepo, FakeWA, acoes_padrao, pessoas_padrao

SECRET = "segredo"


def client():
    settings = Settings(META_APP_SECRET=SECRET, META_VERIFY_TOKEN="tok", DB_PATH=":memory:", _env_file=None)
    db, repo, wa = DB(":memory:"), FakeRepo(acoes_padrao(), pessoas_padrao()), FakeWA()
    agent = FakeAgent(classificar=lambda t: Classificacao(intencao=Intencao.outro))
    router = Router(db, repo, wa, agent, lambda b, m: "", TZ, clock=lambda: NOW)
    svc = Services(settings, db, router, Jobs(db, repo, wa, TZ))
    return TestClient(create_app(svc, start_jobs=False)), wa


def payload(wamid="wamid.1", text="oi"):
    return {"object": "whatsapp_business_account", "entry": [{"changes": [{"value": {
        "messages": [{"id": wamid, "from": "5511999998888", "type": "text", "text": {"body": text}}],
        "statuses": [{"id": "x", "status": "read"}],
    }}]}]}


def signed(body: dict) -> tuple[bytes, dict]:
    raw = json.dumps(body).encode()
    sig = "sha256=" + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return raw, {"X-Hub-Signature-256": sig, "Content-Type": "application/json"}


def test_verificacao():
    with client()[0] as c:
        ok = c.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "tok", "hub.challenge": "123"})
        assert ok.status_code == 200 and ok.text == "123"
        assert c.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "x",
                                         "hub.challenge": "1"}).status_code == 403


def test_assinatura_invalida():
    with client()[0] as c:
        r = c.post("/webhook", content=json.dumps(payload()), headers={"X-Hub-Signature-256": "sha256=errado"})
        assert r.status_code == 401


def test_processa_e_deduplica():
    c_, wa = client()
    with c_ as c:
        raw, headers = signed(payload())
        assert c.post("/webhook", content=raw, headers=headers).status_code == 200
        assert c.post("/webhook", content=raw, headers=headers).status_code == 200  # reenvio
    assert len(wa.sent) == 1  # só respondeu uma vez


def test_extract_messages():
    p = {"entry": [{"changes": [{"value": {"messages": [
        {"id": "a", "from": "1", "type": "audio", "audio": {"id": "M1"}},
        {"id": "b", "from": "1", "type": "interactive", "interactive": {"type": "button_reply",
                                                                         "button_reply": {"id": "confirm", "title": "Confirmar"}}},
        {"id": "c", "from": "1", "type": "interactive", "interactive": {"type": "list_reply",
                                                                         "list_reply": {"id": "act:12", "title": "#12"}}},
    ]}}]}]}
    msgs = extract_messages(p)
    assert msgs[0]["media_id"] == "M1"
    assert msgs[1]["button_id"] == "confirm"
    assert msgs[2]["button_id"] == "act:12"
    assert extract_messages({"entry": [{"changes": [{"value": {"statuses": [{}]}}]}]}) == []


def test_parsers_da_planilha():
    a = row_to_acao({"ID": "12", "O_que": "Treinar", "Quando": "05/12/2026", "Percentual": "70%",
                     "Status": "Em andamento", "Ultima_atualizacao": "2026-11-28 14:03"})
    assert a.id == 12 and a.percentual == 70 and str(a.quando) == "2026-12-05"
    assert a.ultima_atualizacao.hour == 14
    assert row_to_acao({"ID": ""}) is None
    p = row_to_pessoa({"Nome": "Ana", "Telefone": "5511988887777", "Papel": "Gestor", "Ativo": "FALSE"})
    assert p.papel == "gestor" and p.ativo is False
    assert parse_date("2026-12-05").day == 5 and parse_date("05/12/2026").month == 12
    assert phone_variants("5511999998888") == {"5511999998888", "551199998888"}
