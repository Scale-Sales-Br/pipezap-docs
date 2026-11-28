"""Google Sheets: leitura/escrita das abas Acoes, Pessoas e Log (gspread + cache).

A planilha é a fonte da verdade. Linhas são sempre localizadas pelo ID (coluna A),
nunca pelo número da linha em cache. As colunas são mapeadas pelo cabeçalho (linha 1),
então a ordem pode mudar sem quebrar o sistema.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime
from typing import Any, Protocol

from .schemas import Acao, Pessoa, Status
from .utils import parse_date, parse_datetime, parse_int, truthy

log = logging.getLogger(__name__)

# atributo do dataclass Acao -> cabeçalho da coluna
COLS_ACOES: dict[str, str] = {
    "id": "ID",
    "projeto": "Projeto",
    "o_que": "O_que",
    "por_que": "Por_que",
    "onde": "Onde",
    "quando": "Quando",
    "quem": "Quem",
    "como": "Como",
    "quanto": "Quanto",
    "status": "Status",
    "percentual": "Percentual",
    "bloqueio": "Bloqueio",
    "ultima_atualizacao": "Ultima_atualizacao",
    "observacoes": "Observacoes",
}
COLS_PESSOAS = {"nome": "Nome", "telefone": "Telefone", "gestor": "Gestor", "papel": "Papel", "ativo": "Ativo"}
LOG_HEADER = ["Timestamp", "ID_Acao", "Pessoa", "Campo", "Valor_anterior", "Valor_novo", "Origem"]


class Repo(Protocol):
    """Interface usada pelo router/scheduler (implementada por SheetsRepo e por fakes nos testes)."""

    def acoes(self) -> list[Acao]: ...
    def pessoas(self) -> list[Pessoa]: ...
    def get_acao(self, action_id: int) -> Acao | None: ...
    def update_acao(self, action_id: int, changes: dict[str, Any]) -> None: ...
    def create_acao(self, acao: Acao) -> int: ...
    def append_log(self, rows: list[list[Any]]) -> None: ...


def to_cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, Status):
        return value.value
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.isoformat()
    return value


def row_to_acao(rec: dict[str, str]) -> Acao | None:
    aid = parse_int(rec.get("ID"))
    if aid is None:
        return None
    g = lambda k: str(rec.get(COLS_ACOES[k], "") or "").strip()  # noqa: E731
    return Acao(
        id=aid,
        projeto=g("projeto"),
        o_que=g("o_que"),
        por_que=g("por_que"),
        onde=g("onde"),
        quando=parse_date(g("quando")),
        quem=g("quem"),
        como=g("como"),
        quanto=g("quanto"),
        status=g("status") or Status.nao_iniciada.value,
        percentual=parse_int(g("percentual")),
        bloqueio=g("bloqueio"),
        ultima_atualizacao=parse_datetime(g("ultima_atualizacao")),
        observacoes=g("observacoes"),
    )


def row_to_pessoa(rec: dict[str, str]) -> Pessoa | None:
    nome = str(rec.get("Nome", "")).strip()
    if not nome:
        return None
    ativo_raw = str(rec.get("Ativo", "TRUE")).strip()
    return Pessoa(
        nome=nome,
        telefone=str(rec.get("Telefone", "")).strip(),
        gestor=str(rec.get("Gestor", "")).strip(),
        papel=(str(rec.get("Papel", "")).strip().lower() or "membro"),
        ativo=truthy(ativo_raw) if ativo_raw else True,
    )


def _records(values: list[list[str]]) -> list[dict[str, str]]:
    if not values:
        return []
    header = [h.strip() for h in values[0]]
    return [dict(zip(header, row + [""] * (len(header) - len(row)))) for row in values[1:]]


class SheetsRepo:
    def __init__(self, sheet_id: str, service_account_info: dict, cache_seconds: int = 60,
                 tab_acoes: str = "Acoes", tab_pessoas: str = "Pessoas", tab_log: str = "Log"):
        import gspread  # import tardio: testes não precisam de credenciais

        self._gc = gspread.service_account_from_dict(service_account_info)
        self._book = self._gc.open_by_key(sheet_id)
        self._tab_acoes, self._tab_pessoas, self._tab_log = tab_acoes, tab_pessoas, tab_log
        self._ttl = cache_seconds
        self._cache: dict[str, tuple[float, list[list[str]]]] = {}
        self._cache_lock = threading.Lock()
        self.write_lock = threading.Lock()  # serializa escritas (evita ID duplicado)

    # ---------- leitura com cache ----------

    def _ws(self, name: str):
        return self._book.worksheet(name)

    def _values(self, tab: str) -> list[list[str]]:
        with self._cache_lock:
            hit = self._cache.get(tab)
            if hit and time.monotonic() - hit[0] < self._ttl:
                return hit[1]
        values = self._ws(tab).get_all_values()
        with self._cache_lock:
            self._cache[tab] = (time.monotonic(), values)
        return values

    def invalidate(self, tab: str | None = None) -> None:
        with self._cache_lock:
            if tab:
                self._cache.pop(tab, None)
            else:
                self._cache.clear()

    def acoes(self) -> list[Acao]:
        return [a for a in (row_to_acao(r) for r in _records(self._values(self._tab_acoes))) if a]

    def pessoas(self) -> list[Pessoa]:
        return [p for p in (row_to_pessoa(r) for r in _records(self._values(self._tab_pessoas))) if p]

    def get_acao(self, action_id: int) -> Acao | None:
        return next((a for a in self.acoes() if a.id == action_id), None)

    # ---------- escrita ----------

    def _header(self, ws) -> list[str]:
        return [h.strip() for h in ws.row_values(1)]

    def update_acao(self, action_id: int, changes: dict[str, Any]) -> None:
        """changes: {atributo_do_dataclass: valor}. Uma chamada batch_update por ação."""
        from gspread.utils import rowcol_to_a1

        with self.write_lock:
            ws = self._ws(self._tab_acoes)
            header = self._header(ws)
            ids = ws.col_values(header.index("ID") + 1)  # leitura fresca: não confia no cache
            try:
                row = next(i for i, v in enumerate(ids, start=1) if i > 1 and parse_int(v) == action_id)
            except StopIteration:
                raise KeyError(f"Ação #{action_id} não encontrada na planilha")
            data = []
            for attr, value in changes.items():
                col_name = COLS_ACOES[attr]
                if col_name not in header:
                    log.warning("Coluna %s ausente na aba %s", col_name, self._tab_acoes)
                    continue
                data.append({"range": rowcol_to_a1(row, header.index(col_name) + 1), "values": [[to_cell(value)]]})
            if data:
                ws.batch_update(data, value_input_option="RAW")
            self.invalidate(self._tab_acoes)

    def create_acao(self, acao: Acao) -> int:
        """Gera ID = max(ID)+1 sob lock e adiciona a linha. Retorna o ID."""
        with self.write_lock:
            ws = self._ws(self._tab_acoes)
            header = self._header(ws)
            ids = [parse_int(v) for v in ws.col_values(header.index("ID") + 1)[1:]]
            acao.id = max([i for i in ids if i is not None], default=0) + 1
            by_header = {COLS_ACOES[k]: to_cell(getattr(acao, k)) for k in COLS_ACOES}
            ws.append_row([by_header.get(h, "") for h in header], value_input_option="RAW",
                          table_range="A1")
            self.invalidate(self._tab_acoes)
            return acao.id

    def append_log(self, rows: list[list[Any]]) -> None:
        if not self._tab_log or not rows:
            return
        try:
            ws = self._ws(self._tab_log)
        except Exception:  # aba Log é opcional
            log.info("Aba %s não existe; log fica só no SQLite", self._tab_log)
            return
        ws.append_rows([[to_cell(c) for c in r] for r in rows], value_input_option="RAW", table_range="A1")
