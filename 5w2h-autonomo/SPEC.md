# 5W2H Autônomo — Especificação completa (técnica, fluxos e telas)

> ⚠️ **Documento incompleto:** o texto recebido terminou no meio do item 11 (Deploy no EasyPanel).
> Os itens 11 (restante), 12 (Plano do MVP) e 16 (Telas) precisam ser completados aqui.

> Sistema que mantém uma planilha 5W2H atualizada sem que ninguém precise abri-la.
> O sistema cobra os responsáveis pelo WhatsApp (API oficial), recebe respostas em **áudio ou texto**, interpreta com IA e grava no Google Sheets.

---

## 0. Como usar este documento no Claude Code

Este arquivo é a **fonte única de contexto** do projeto. Peça ao Claude Code para seguir a ordem do **item 12 (Plano do MVP)**.

**Decisões já tomadas (não rediscutir):**
- Linguagem **Python** (sem n8n).
- **WhatsApp Cloud API oficial**, com **um único número novo e dedicado** — sem coexistência, sem Evolution/Z-API, sem BSP.
- **Google Sheets** como fonte da verdade do 5W2H; **SQLite** só para estado técnico.
- Deploy em **VPS própria com EasyPanel** (Docker), 1 container, 1 worker.
- Entrada principal por **áudio** (texto também aceito); **nada é gravado sem confirmação** por botões.
- Cobrança **agrupada**: no máximo 1 template por pessoa por dia.

**Telas de referência (canvas de design):** https://claude.ai/artifact/TC8cTb1cQv2GsJQKXKLjt7 — detalhadas no **item 16**.

**Convenções de código:** português nos textos para o usuário e nos nomes de campos da planilha; inglês ou português nos identificadores Python (manter consistência por módulo); type hints em tudo; funções pequenas e testáveis; `DRY_RUN=true` em desenvolvimento.

---

## 1. Visão geral

**Problema:** as pessoas não atualizam a planilha 5W2H manualmente.

**Solução:** inverter a lógica — a planilha vira banco de dados; o sistema vai até a pessoa.

```
            ┌──────────────┐   cobrança (template)   ┌────────────┐
            │  Scheduler   │ ──────────────────────▶ │ Responsável│
            │ (APScheduler)│                         │ (WhatsApp) │
            └──────┬───────┘                         └─────┬──────┘
                   │                                       │ áudio / texto
                   │                                       ▼
┌─────────────┐    │     ┌────────────────────────────────────────┐
│ Google      │◀───┴─────│ FastAPI (webhook Meta Cloud API)       │
│ Sheets 5W2H │  gspread │  ├─ baixa mídia → transcreve (OpenAI)  │
└─────────────┘          │  ├─ LLM extrai campos (Pydantic)       │
                         │  ├─ pede confirmação (botões)          │
                         │  └─ grava no Sheets + log no SQLite    │
                         └───────────────┬────────────────────────┘
                                         │
                                  ┌──────▼──────┐
                                  │   SQLite    │ sessões, dedupe, log
                                  └─────────────┘
```

**Princípios**
- Um único número dedicado na **WhatsApp Cloud API** (sem coexistência, sem BSP).
- **Google Sheets = fonte da verdade** dos dados do 5W2H.
- **SQLite = estado técnico** (contexto de conversa, dedupe de webhook, log de alterações, controle de cobranças).
- Tudo roda em **um container** numa VPS com **EasyPanel**.
- Nada é gravado sem **confirmação** da pessoa.

---

## 2. Stack

| Camada | Tecnologia |
|---|---|
| Linguagem | Python 3.12 |
| API / webhook | FastAPI + Uvicorn |
| HTTP client | httpx |
| WhatsApp | Meta WhatsApp Cloud API (Graph API) |
| Planilha | Google Sheets + `gspread` (service account) |
| Transcrição | OpenAI `gpt-4o-mini-transcribe` (configurável via env) |
| Extração | OpenAI modelo "mini" com Structured Outputs + Pydantic (configurável via env) |
| Agendamento | APScheduler (dentro do mesmo processo) |
| Estado / log | SQLite (arquivo em volume persistente) |
| Deploy | Docker + EasyPanel (HTTPS automático) |

> ⚠️ Rodar **1 worker** do Uvicorn (o APScheduler roda in-process; com vários workers os jobs disparam em duplicidade).

---

## 3. Estrutura da planilha (Google Sheets)

### Aba `Acoes`

| Coluna | Campo | Tipo / exemplo | Quem preenche |
|---|---|---|---|
| A | `ID` | `12` (inteiro, único, nunca reutilizar) | sistema |
| B | `Projeto` | `Comercial Q1` | humano / bot |
| C | `O_que` (What) | `Treinar equipe no CRM` | humano / bot |
| D | `Por_que` (Why) | `Reduzir perda de leads` | humano / bot |
| E | `Onde` (Where) | `Sala 2 / online` | humano / bot |
| F | `Quando` (When — prazo) | `2026-12-05` (ISO) | humano / bot |
| G | `Quem` (Who) | `João Silva` (= nome da aba Pessoas) | humano / bot |
| H | `Como` (How) | `3 sessões de 1h` | humano / bot |
| I | `Quanto` (How much) | `R$ 0` | humano / bot |
| J | `Status` | `Não iniciada` / `Em andamento` / `Bloqueada` / `Concluída` / `Cancelada` | bot |
| K | `Percentual` | `70` | bot |
| L | `Bloqueio` | `Aguardando fornecedor` | bot |
| M | `Ultima_atualizacao` | `2026-11-28 14:03` | sistema |
| N | `Observacoes` | texto livre (última nota) | bot |

### Aba `Pessoas`

| Coluna | Exemplo |
|---|---|
| `Nome` | `João Silva` |
| `Telefone` | `5511999998888` (E.164 sem `+`) |
| `Gestor` | `Alberto` (nome na mesma aba) |
| `Papel` | `membro` / `gestor` / `admin` |
| `Ativo` | `TRUE` |

### Aba `Log` (opcional — espelho do SQLite para leitura humana)
`Timestamp | ID_Acao | Pessoa | Campo | Valor_anterior | Valor_novo | Origem (audio/texto/manual)`

**Regras**
- Linhas são localizadas **sempre pelo `ID`**, nunca pelo número da linha.
- Datas em ISO (`AAAA-MM-DD`) para evitar ambiguidade.
- Compartilhar a planilha com o e-mail da service account como **Editor**.

---

## 4. Banco SQLite (estado técnico)

```sql
CREATE TABLE sessions (
  phone            TEXT PRIMARY KEY,
  state            TEXT NOT NULL DEFAULT 'idle',  -- idle | awaiting_update | awaiting_confirm | creating_action | choosing_action
  action_id        INTEGER,
  draft_json       TEXT,
  updated_at       TEXT NOT NULL
);

CREATE TABLE processed_messages (
  wamid       TEXT PRIMARY KEY,
  received_at TEXT NOT NULL
);

CREATE TABLE change_log (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  ts          TEXT NOT NULL,
  action_id   INTEGER NOT NULL,
  phone       TEXT NOT NULL,
  field       TEXT NOT NULL,
  old_value   TEXT,
  new_value   TEXT,
  source      TEXT,          -- audio | text
  raw_input   TEXT
);

CREATE TABLE reminders (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  phone       TEXT NOT NULL,
  action_ids  TEXT NOT NULL,   -- JSON list
  kind        TEXT NOT NULL,   -- due_soon | due_today | overdue | stale | escalation | weekly
  sent_at     TEXT NOT NULL,
  answered_at TEXT
);
```

Arquivo em `/app/data/app.db` → **montar volume persistente no EasyPanel**.

---

## 5. Fluxos

### 5.1 Cobrança (scheduler)

Job diário (ex.: **09:00 America/Sao_Paulo**, dias úteis):

1. Lê aba `Acoes` (1 leitura, cache em memória).
2. Seleciona ações abertas (`Status` ≠ Concluída/Cancelada) que se enquadram em:
   - `due_soon`: prazo em 3 dias
   - `due_today`: prazo hoje
   - `overdue`: atrasada (repete a cada 2 dias úteis)
   - `stale`: sem atualização há ≥ 7 dias
3. **Agrupa por pessoa** → no máximo **1 template por pessoa por dia**.
4. Envia template `cobranca_5w2h` listando as ações (`#12 Treinar equipe — vence 05/12`).
5. Registra em `reminders`; seta `sessions.state = awaiting_update`.

Job de escalonamento (diário): cobrança sem resposta há **48h** → template `escalonamento_gestor` para o gestor da pessoa.

Job semanal (segunda 08:00): template `resumo_semanal` para gestores — atrasadas, concluídas na semana, bloqueios.

### 5.2 Resposta (webhook)

```
POST /webhook
  ├─ valida assinatura X-Hub-Signature-256
  ├─ ignora se wamid já processado (dedupe)
  ├─ identifica pessoa pelo telefone (aba Pessoas) → se não cadastrada: responde e para
  ├─ se áudio: baixa mídia (Graph API) → transcreve
  ├─ roteia pelo sessions.state:
  │    ├─ awaiting_confirm  → botão "Confirmar" grava | "Corrigir" volta a ouvir
  │    ├─ creating_action   → completa campos faltantes da nova ação
  │    ├─ choosing_action   → pessoa escolhe qual ação (#ID)
  │    └─ idle/awaiting_update → classifica intenção:
  │          ├─ atualizar ação  → LLM extrai AtualizacaoAcao
  │          ├─ nova ação       → LLM extrai NovaAcao
  │          ├─ listar ações    → responde lista das ações abertas da pessoa
  │          └─ outro           → resposta curta de ajuda
  ├─ se faltar info essencial → pergunta (máx. 1 pergunta por vez)
  └─ mostra resumo interpretado + botões [Confirmar] [Corrigir]
```

**Mensagem de confirmação (exemplo):**
> Entendi para a **#12 Treinar equipe no CRM**:
> • Status: Em andamento — 70%
> • Novo prazo: 05/12
> • Bloqueio: fornecedor ainda não enviou o material
> Confirma?  **[Confirmar] [Corrigir]**

Após confirmar: `batch_update` na linha do ID, grava `change_log`, responde "✅ Atualizado".

### 5.3 Nova ação

Gatilho: "nova ação…", "preciso incluir…", ou intenção detectada pelo LLM.
- LLM extrai o que conseguir do 5W2H.
- Campos obrigatórios: `O_que`, `Quem`, `Quando`. Os demais podem ficar vazios, mas o bot pergunta **uma vez** por `Por_que` e `Como`.
- `Quem` precisa existir na aba `Pessoas` (match aproximado; se ambíguo, pergunta).
- Permissão: `membro` cria ações só para si; `gestor`/`admin` cria para qualquer um.
- Gera `ID = max(ID) + 1`, confirma e grava.

### 5.4 Permissões

| Ação | membro | gestor | admin |
|---|---|---|---|
| Atualizar ação em que é o `Quem` | ✅ | ✅ | ✅ |
| Atualizar ação de outro | ❌ | ✅ (da sua equipe) | ✅ |
| Criar ação para si | ✅ | ✅ | ✅ |
| Criar ação para outro | ❌ | ✅ | ✅ |
| Cancelar ação | ❌ | ✅ | ✅ |
| Receber resumo semanal | ❌ | ✅ | ✅ |

---

## 6. Schemas (Pydantic)

Implementados em `app/schemas.py` (`Status`, `Intencao`, `Classificacao`, `AtualizacaoAcao`, `NovaAcao`),
chamados com Structured Outputs (`client.chat.completions.parse(..., response_format=Modelo)`).

---

## 7. Prompts

Implementados em `app/prompts.py` (7.1 Interpretar atualização, 7.2 Criar ação, mais um prompt de classificação de intenção).

---

## 8. WhatsApp Cloud API

### 8.1 Setup na Meta (fazer antes do deploy)

1. **Business Manager** verificado (aumenta limite de mensagens).
2. Criar **App** em developers.facebook.com → produto **WhatsApp**.
3. Adicionar o **número novo** (nunca usado no app WhatsApp) e verificar por SMS/ligação.
4. Gerar **token permanente**: Business Settings → System Users → criar usuário de sistema (admin) → atribuir o app e a conta WhatsApp → gerar token com `whatsapp_business_messaging` e `whatsapp_business_management`.
5. Anotar: `PHONE_NUMBER_ID`, `WABA_ID`, `APP_SECRET`, token.
6. Configurar **Webhook**: URL `https://<dominio>/webhook`, verify token = `META_VERIFY_TOKEN`, assinar o campo **messages**.
7. Criar e enviar para aprovação os **templates** (categoria **Utility**).

### 8.2 Templates (categoria Utility)

**`cobranca_5w2h`**
```
Olá {{1}}! Atualização do plano de ação:
{{2}}
Como estão? Pode responder por áudio ou texto.
```

**`escalonamento_gestor`**
```
Olá {{1}}, {{2}} ainda não atualizou as ações abaixo:
{{3}}
```

**`resumo_semanal`**
```
Resumo semanal do 5W2H ({{1}}):
✅ Concluídas: {{2}}
⚠️ Atrasadas: {{3}}
⛔ Bloqueadas: {{4}}
```

**`nova_acao_atribuida`**
```
Olá {{1}}! Uma nova ação foi atribuída a você:
{{2}} — prazo {{3}}
Criada por {{4}}. Responda aqui para atualizar.
```

> Respostas dentro da janela de 24h (confirmações, perguntas) são mensagens livres/interativas — não precisam de template.
> Variáveis de template não podem conter quebra de linha: listas vão numa linha só.

### 8.3 / 8.4 Endpoints, verificação e assinatura

Implementados em `app/whatsapp.py` e `app/main.py`: envio de texto/botões/lista/template, download de mídia
(`GET /{media_id}` → URL → download com o mesmo Bearer), verificação `GET /webhook`, validação
`X-Hub-Signature-256`, resposta 200 imediata com processamento em `BackgroundTasks`, `statuses` ignorados,
dedupe pelo `wamid`.

---

## 9. Google Sheets — boas práticas

- Service account: Google Cloud Console → criar projeto → ativar **Google Sheets API** e **Google Drive API** → criar service account → gerar chave JSON.
- Compartilhar a planilha com `xxx@yyy.iam.gserviceaccount.com` como **Editor**.
- Limite da API: ~60 leituras/min por usuário → **cache** da aba `Acoes` por 60s e invalidar após escrita.
- Escrever com `worksheet.batch_update([...])` em uma chamada por ação.
- Localizar linha por `ID`.
- Lock global para escritas (evita duas atualizações simultâneas gerarem o mesmo ID).

---

## 10. Estrutura do projeto

Ver `README.md`.

---

## 11. Deploy no EasyPanel

1. Subir o código num repositório GitHub (privado).
2. EasyPanel → **Create Project** `5w2h` → **+ Service → App**.
3. **Source:** GitHub → repositório → branch `main`. **Build:** Dockerfile.
4. **Environment:** colar as variáveis d… *(texto original interrompido aqui — passos seguintes completados no README)*

## 12. Plano do MVP

*(não recebido)*

## 16. Telas

*(não recebido — ver canvas https://claude.ai/artifact/TC8cTb1cQv2GsJQKXKLjt7)*
