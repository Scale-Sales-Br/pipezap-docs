"""Regras de permissão (item 5.4)."""
from __future__ import annotations

from .schemas import Acao, Pessoa
from .utils import normalize


def _eq(a: str, b: str) -> bool:
    return normalize(a) == normalize(b)


def is_manager(p: Pessoa) -> bool:
    return p.papel in ("gestor", "admin")


def name_refers_to(ref: str, nome: str) -> bool:
    """A coluna Gestor pode ter o nome completo ("Alberto Lima") ou abreviado ("Alberto")."""
    r, n = normalize(ref).split(), normalize(nome).split()
    if not r:
        return False
    return r == n or (len(r) <= len(n) and all(any(t == w for t in n) for w in r) and r[0] == n[0])


def find_manager(p: Pessoa, pessoas: list[Pessoa]) -> Pessoa | None:
    if not p.gestor:
        return None
    exact = [g for g in pessoas if _eq(g.nome, p.gestor)]
    cands = exact or [g for g in pessoas if name_refers_to(p.gestor, g.nome)]
    return cands[0] if len(cands) == 1 else None


def team_of(gestor: Pessoa, pessoas: list[Pessoa]) -> list[Pessoa]:
    """Liderados diretos do gestor (pela coluna Gestor da aba Pessoas)."""
    return [p for p in pessoas if not _eq(p.nome, gestor.nome) and (m := find_manager(p, pessoas)) is not None
            and _eq(m.nome, gestor.nome)]


def can_update(p: Pessoa, acao: Acao, pessoas: list[Pessoa]) -> bool:
    if p.papel == "admin" or _eq(acao.quem, p.nome):
        return True
    if p.papel == "gestor":
        return any(_eq(m.nome, acao.quem) for m in team_of(p, pessoas))
    return False


def can_cancel(p: Pessoa, acao: Acao, pessoas: list[Pessoa]) -> bool:
    return is_manager(p) and can_update(p, acao, pessoas)


def can_create_for(p: Pessoa, quem: str) -> bool:
    return is_manager(p) or _eq(quem, p.nome)


def receives_weekly(p: Pessoa) -> bool:
    return is_manager(p)


def visible_actions(p: Pessoa, acoes: list[Acao], pessoas: list[Pessoa]) -> list[Acao]:
    """Ações que a pessoa pode atualizar (as suas primeiro)."""
    mine = [a for a in acoes if _eq(a.quem, p.nome)]
    others = [a for a in acoes if not _eq(a.quem, p.nome) and can_update(p, a, pessoas)]
    return mine + others
