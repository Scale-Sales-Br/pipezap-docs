"""WhatsApp Cloud API: envio de texto, botões, lista, template e download de mídia."""
from __future__ import annotations

import logging
from typing import Any, Protocol

import httpx

from .utils import one_line

log = logging.getLogger(__name__)

BTN_CONFIRM = "confirm"
BTN_FIX = "fix"


class Messenger(Protocol):
    def send_text(self, to: str, body: str) -> None: ...
    def send_buttons(self, to: str, body: str, buttons: list[tuple[str, str]]) -> None: ...
    def send_list(self, to: str, body: str, button: str, rows: list[tuple[str, str, str]]) -> None: ...
    def send_template(self, to: str, name: str, params: list[str]) -> None: ...
    def download_media(self, media_id: str) -> tuple[bytes, str]: ...


class WhatsAppClient:
    def __init__(self, token: str, phone_number_id: str, graph_version: str = "v23.0",
                 lang: str = "pt_BR", dry_run: bool = False, timeout: float = 20.0):
        self.base = f"https://graph.facebook.com/{graph_version}"
        self.phone_number_id = phone_number_id
        self.lang = lang
        self.dry_run = dry_run
        self._http = httpx.Client(timeout=timeout, headers={"Authorization": f"Bearer {token}"})

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        payload = {"messaging_product": "whatsapp", "recipient_type": "individual", **payload}
        if self.dry_run:
            log.info("[DRY_RUN] WhatsApp → %s", payload)
            return {"dry_run": True}
        r = self._http.post(f"{self.base}/{self.phone_number_id}/messages", json=payload)
        if r.status_code >= 400:
            log.error("Erro WhatsApp %s: %s", r.status_code, r.text)
            r.raise_for_status()
        return r.json()

    def send_text(self, to: str, body: str) -> None:
        self._post({"to": to, "type": "text", "text": {"body": body[:4096], "preview_url": False}})

    def send_buttons(self, to: str, body: str, buttons: list[tuple[str, str]]) -> None:
        """buttons: [(id, título≤20)], no máximo 3."""
        self._post({
            "to": to,
            "type": "interactive",
            "interactive": {
                "type": "button",
                "body": {"text": body[:1024]},
                "action": {"buttons": [
                    {"type": "reply", "reply": {"id": bid, "title": title[:20]}} for bid, title in buttons[:3]
                ]},
            },
        })

    def send_list(self, to: str, body: str, button: str, rows: list[tuple[str, str, str]]) -> None:
        """rows: [(id, título≤24, descrição≤72)], no máximo 10."""
        self._post({
            "to": to,
            "type": "interactive",
            "interactive": {
                "type": "list",
                "body": {"text": body[:1024]},
                "action": {
                    "button": button[:20],
                    "sections": [{"title": "Ações", "rows": [
                        {"id": rid, "title": title[:24], "description": desc[:72]} for rid, title, desc in rows[:10]
                    ]}],
                },
            },
        })

    def send_template(self, to: str, name: str, params: list[str]) -> None:
        self._post({
            "to": to,
            "type": "template",
            "template": {
                "name": name,
                "language": {"code": self.lang},
                "components": [{
                    "type": "body",
                    "parameters": [{"type": "text", "text": one_line(p) or "-"} for p in params],
                }],
            },
        })

    def download_media(self, media_id: str) -> tuple[bytes, str]:
        """Retorna (bytes, mime_type). 1) pega a URL  2) baixa com o mesmo Bearer token."""
        meta = self._http.get(f"{self.base}/{media_id}")
        meta.raise_for_status()
        info = meta.json()
        data = self._http.get(info["url"])
        data.raise_for_status()
        return data.content, info.get("mime_type", "audio/ogg")


# ---------- parsing do webhook ----------

def extract_messages(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Achata o payload da Meta em mensagens simples. Ignora `statuses` (entregue/lido)."""
    out = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            for msg in value.get("messages", []) or []:
                item: dict[str, Any] = {
                    "wamid": msg.get("id"),
                    "from": msg.get("from"),
                    "type": msg.get("type"),
                    "text": None,
                    "button_id": None,
                    "media_id": None,
                }
                t = msg.get("type")
                if t == "text":
                    item["text"] = msg.get("text", {}).get("body", "")
                elif t in ("audio", "voice"):
                    item["media_id"] = (msg.get("audio") or msg.get("voice") or {}).get("id")
                elif t == "interactive":
                    inter = msg.get("interactive", {})
                    reply = inter.get("button_reply") or inter.get("list_reply") or {}
                    item["button_id"] = reply.get("id")
                    item["text"] = reply.get("title")
                elif t == "button":  # resposta a botão de template
                    item["button_id"] = msg.get("button", {}).get("payload")
                    item["text"] = msg.get("button", {}).get("text")
                out.append(item)
    return out
