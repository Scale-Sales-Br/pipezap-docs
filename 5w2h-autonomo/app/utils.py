"""Helpers puros: telefones, datas, formatação."""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from dateutil import parser as dateparser


# ---------- Telefone ----------

def digits(phone: str) -> str:
    return re.sub(r"\D", "", phone or "")


def phone_variants(phone: str) -> set[str]:
    """Variantes de um número BR com/sem o 9º dígito.

    A Meta às vezes entrega o wa_id de celulares brasileiros sem o 9 (ex.: 551199998888),
    enquanto a planilha costuma ter 5511999998888. Comparamos pelas duas formas.
    """
    d = digits(phone)
    out = {d}
    if d.startswith("55"):
        if len(d) == 13 and d[4] == "9":
            out.add(d[:4] + d[5:])
        elif len(d) == 12:
            out.add(d[:4] + "9" + d[4:])
    return out


def same_phone(a: str, b: str) -> bool:
    return bool(phone_variants(a) & phone_variants(b))


# ---------- Texto ----------

def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text).strip().lower()


def truthy(value: object) -> bool:
    return normalize(str(value)) in {"true", "verdadeiro", "sim", "1", "x", "yes", "s"}


# ---------- Datas ----------

def now(tz: ZoneInfo) -> datetime:
    return datetime.now(tz)


def parse_date(value: object) -> date | None:
    """Aceita ISO (2026-12-05) e formato BR (05/12/2026)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip()
    if not s:
        return None
    try:
        if re.match(r"^\d{4}-\d{2}-\d{2}", s):
            return date.fromisoformat(s[:10])
        return dateparser.parse(s, dayfirst=True).date()
    except (ValueError, OverflowError, TypeError):
        return None


def parse_datetime(value: object) -> datetime | None:
    if value is None or str(value).strip() == "":
        return None
    s = str(value).strip()
    try:
        if re.match(r"^\d{4}-\d{2}-\d{2}", s):
            return dateparser.isoparse(s) if "T" in s else dateparser.parse(s, dayfirst=False)
        return dateparser.parse(s, dayfirst=True)
    except (ValueError, OverflowError, TypeError):
        return None


def parse_int(value: object) -> int | None:
    m = re.search(r"-?\d+", str(value or ""))
    return int(m.group()) if m else None


def fmt_br(d: date | None) -> str:
    return d.strftime("%d/%m") if d else "sem prazo"


def fmt_br_full(d: date | None) -> str:
    return d.strftime("%d/%m/%Y") if d else "sem prazo"


def business_days_between(start: date, end: date) -> int:
    """Dias úteis (seg–sex) em (start, end]. Feriados não são considerados."""
    if end <= start:
        return 0
    n, d = 0, start
    while d < end:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def one_line(text: str) -> str:
    """Parâmetros de template da Meta não aceitam quebra de linha/tab nem >4 espaços seguidos."""
    text = re.sub(r"[\r\n\t]+", " · ", text or "")
    return re.sub(r" {4,}", "   ", text).strip()
