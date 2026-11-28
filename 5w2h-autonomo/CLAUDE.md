# CLAUDE.md — 5W2H Autônomo

A especificação completa (fonte única de contexto) está em [`SPEC.md`](SPEC.md). Leia antes de mudar algo.

## Decisões fixas (não rediscutir)
Python + FastAPI; WhatsApp Cloud API oficial com número dedicado; Google Sheets = fonte da verdade;
SQLite só para estado técnico; EasyPanel, 1 container, **1 worker**; áudio ou texto; nada é gravado sem
Confirmar; no máximo 1 template de cobrança por pessoa por dia.

## Comandos
- Testes offline: `pytest` (fakes em `tests/fakes.py`; nenhum teste toca rede).
- Testes com o modelo real: `OPENAI_API_KEY=... pytest tests/test_agent.py -v`.
- Rodar: `uvicorn app.main:app --reload --workers 1` (com `DRY_RUN=true` em desenvolvimento).

## Convenções
- Textos para o usuário e nomes de campos da planilha em português; type hints em tudo; funções pequenas.
- Router, scheduler e jobs recebem dependências por interface (`Repo`, `Messenger`, `Agent`) — teste com fakes.
- Linhas da planilha são sempre localizadas pelo `ID`; escritas passam pelo `write_lock` do `SheetsRepo`.

## Decisões de implementação além da SPEC
- `reminders.escalated_at` (coluna extra, migrada automaticamente) evita escalar a mesma cobrança duas vezes.
- Escalonamento roda de hora em hora (10h–18h, dias úteis) em vez de 1x/dia, para respeitar as 48h com precisão.
- Rascunho não confirmado expira após `SESSION_TTL_HOURS` (um "sim" dias depois não grava nada).
- "cancelar"/"sair" no meio de um fluxo descarta o rascunho.
- Membro que pede ação para outra pessoa: o bot cria para o próprio membro e avisa (pode Corrigir).
- Variáveis de template não aceitam `\n` (regra da Meta): listas vão numa linha, máx. 8 itens.
- Telefones BR casam com ou sem o 9º dígito (a Meta às vezes entrega o `wa_id` sem ele).
- Feriados não são considerados no cálculo de dias úteis.
