# 5W2H Autônomo

Mantém uma planilha 5W2H (Google Sheets) atualizada sem que ninguém precise abri-la:
o sistema cobra os responsáveis pelo **WhatsApp Cloud API**, recebe respostas em **áudio ou texto**,
interpreta com IA (OpenAI), pede **confirmação por botões** e só então grava na planilha.

Especificação completa: [`SPEC.md`](SPEC.md). Notas para o Claude Code: [`CLAUDE.md`](CLAUDE.md).

## Como funciona

| Módulo | Papel |
|---|---|
| `app/main.py` | FastAPI: `GET/POST /webhook`, `/health`, startup do scheduler, endpoints `/dev/*` (só com `DRY_RUN`) |
| `app/router.py` | Máquina de estados da conversa (atualizar, escolher ação, criar ação, confirmar) |
| `app/agent.py` + `prompts.py` | Classificação de intenção e extração com Structured Outputs (Pydantic) |
| `app/sheets.py` | Leitura/escrita das abas `Acoes`, `Pessoas`, `Log` (cache 60s, lock de escrita, linha sempre pelo ID) |
| `app/whatsapp.py` | Texto, botões, lista, template, download de mídia, parsing do webhook |
| `app/transcribe.py` | Áudio → texto |
| `app/scheduler.py` | Cobrança diária agrupada, escalonamento ao gestor, resumo semanal |
| `app/permissions.py` | Regras membro / gestor / admin |
| `app/db.py` | SQLite: sessões, dedupe de `wamid`, `change_log`, `reminders` |

## Rodando localmente

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # preencha; use DRY_RUN=true e DB_PATH=./data/app.db no 1º teste
pytest                      # testes offline (fakes de Meta/Google/OpenAI)
OPENAI_API_KEY=sk-... pytest tests/test_agent.py -v   # frases reais contra o modelo (opcional)
uvicorn app.main:app --reload --workers 1
```

Com `DRY_RUN=true` nada é enviado ao WhatsApp (as mensagens aparecem no log) e ficam disponíveis:

```bash
# simula uma mensagem recebida
curl -X POST localhost:8000/dev/simulate -H 'content-type: application/json' \
  -d '{"phone":"5511999998888","text":"a #12 tá 70%, falta o fornecedor"}'
# simula o clique no botão
curl -X POST localhost:8000/dev/simulate -H 'content-type: application/json' \
  -d '{"phone":"5511999998888","button_id":"confirm"}'
# dispara um job na hora: cobranca | escalonamento | resumo
curl -X POST localhost:8000/dev/run/cobranca
```

> Em `DRY_RUN` a planilha **é** gravada de verdade — use uma cópia da planilha para testar.

## Planilha

Crie as abas com os cabeçalhos exatamente assim na linha 1 (a ordem das colunas pode variar):

- **Acoes:** `ID | Projeto | O_que | Por_que | Onde | Quando | Quem | Como | Quanto | Status | Percentual | Bloqueio | Ultima_atualizacao | Observacoes`
- **Pessoas:** `Nome | Telefone | Gestor | Papel | Ativo`
- **Log** (opcional): `Timestamp | ID_Acao | Pessoa | Campo | Valor_anterior | Valor_novo | Origem`

Compartilhe a planilha com o e-mail da service account como **Editor**.
`Telefone` em E.164 sem `+` (`5511999998888`); números BR são reconhecidos com ou sem o 9º dígito.
`Gestor` pode ter o nome completo ou só o primeiro nome, desde que não seja ambíguo.

## Templates na Meta (categoria Utility, idioma pt_BR)

`cobranca_5w2h` (2 variáveis), `escalonamento_gestor` (3), `resumo_semanal` (4), `nova_acao_atribuida` (4) —
textos no item 8.2 da especificação.

> ⚠️ A Meta **não aceita quebra de linha** dentro de variáveis de template. As listas de ações são enviadas
> numa linha só (`• #12 Treinar equipe — vence 05/12   • #13 …`), com no máximo 8 itens.

## Deploy no EasyPanel

1. EasyPanel → **Create Project** `5w2h` → **+ Service → App**.
2. **Source:** GitHub → este repositório, branch `main`. **Build:** Dockerfile, com *Build path* `5w2h-autonomo/`
   (o código está nessa subpasta).
3. **Environment:** cole as variáveis do `.env` (com `DRY_RUN=false` em produção).
   `GOOGLE_SERVICE_ACCOUNT_JSON` pode ser o JSON inteiro numa linha.
4. **Mounts:** volume persistente em `/app/data` (onde fica o `app.db`).
5. **Domains:** aponte um domínio para a porta **8000** (HTTPS automático).
6. **Deploy** e confira `https://<dominio>/health`.
7. Na Meta, configure o webhook `https://<dominio>/webhook` com o `META_VERIFY_TOKEN` e assine o campo **messages**.
8. Mantenha **1 réplica** e **1 worker** (o scheduler roda dentro do processo).

## Agenda dos jobs (America/Sao_Paulo)

| Job | Quando |
|---|---|
| Cobrança | seg–sex às `REMINDER_HOUR`:00 |
| Escalonamento | seg–sex, de hora em hora às :30 entre 10h e 18h (pega cobranças sem resposta há `ESCALATION_HOURS`) |
| Resumo semanal | `WEEKLY_SUMMARY_DOW` às `WEEKLY_SUMMARY_HOUR`:00 |
| Limpeza do dedupe | diário às 03:00 |
