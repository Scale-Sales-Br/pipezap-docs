"""SheetsRepo contra uma worksheet falsa (sem rede)."""
import threading
from datetime import date, datetime

from gspread.utils import a1_to_rowcol

from app.schemas import Acao
from app.sheets import SheetsRepo

HEADER = ["ID", "Projeto", "O_que", "Por_que", "Onde", "Quando", "Quem", "Como", "Quanto",
          "Status", "Percentual", "Bloqueio", "Ultima_atualizacao", "Observacoes"]


class FakeWS:
    def __init__(self, rows):
        self.rows = rows

    def get_all_values(self):
        return [list(r) for r in self.rows]

    def row_values(self, i):
        return list(self.rows[i - 1])

    def col_values(self, c):
        return [r[c - 1] if len(r) >= c else "" for r in self.rows]

    def batch_update(self, data, value_input_option=None):
        for d in data:
            r, c = a1_to_rowcol(d["range"])
            self.rows[r - 1][c - 1] = str(d["values"][0][0])

    def append_row(self, values, value_input_option=None, table_range=None):
        self.rows.append([str(v) for v in values])

    def append_rows(self, values, value_input_option=None, table_range=None):
        for v in values:
            self.append_row(v)


class FakeBook:
    def __init__(self, tabs):
        self.tabs = tabs

    def worksheet(self, name):
        if name not in self.tabs:
            raise KeyError(name)
        return self.tabs[name]


def repo_with(rows) -> tuple[SheetsRepo, FakeWS]:
    ws = FakeWS(rows)
    r = SheetsRepo.__new__(SheetsRepo)
    r._book = FakeBook({"Acoes": ws, "Pessoas": FakeWS([["Nome", "Telefone"]])})
    r._tab_acoes, r._tab_pessoas, r._tab_log = "Acoes", "Pessoas", "Log"
    r._ttl, r._cache, r._cache_lock, r.write_lock = 60, {}, threading.Lock(), threading.Lock()
    return r, ws


def test_update_localiza_pelo_id_e_nao_pela_linha():
    rows = [HEADER,
            ["7", "P", "Outra", "", "", "2026-12-01", "Ana", "", "", "Em andamento", "10", "", "", ""],
            ["12", "P", "Treinar", "", "", "05/12/2026", "João", "", "", "Em andamento", "40", "", "", ""]]
    repo, ws = repo_with(rows)
    assert repo.get_acao(12).quando == date(2026, 12, 5)
    repo.update_acao(12, {"percentual": 70, "quando": date(2026, 12, 9),
                          "ultima_atualizacao": datetime(2026, 12, 2, 10, 5)})
    assert ws.rows[2][10] == "70" and ws.rows[2][5] == "2026-12-09" and ws.rows[2][12] == "2026-12-02 10:05"
    assert ws.rows[1][10] == "10"  # outra linha intocada
    assert repo.get_acao(12).percentual == 70  # cache invalidado


def test_create_gera_max_id_mais_um():
    rows = [HEADER, ["3"] + [""] * 13, ["9"] + [""] * 13]
    repo, ws = repo_with(rows)
    new_id = repo.create_acao(Acao(0, o_que="Nova", quem="Ana", quando=date(2026, 12, 9)))
    assert new_id == 10 and ws.rows[-1][0] == "10" and ws.rows[-1][2] == "Nova"


def test_log_opcional_nao_quebra():
    repo, _ = repo_with([HEADER])
    repo.append_log([["x"]])  # aba Log inexistente → ignora
