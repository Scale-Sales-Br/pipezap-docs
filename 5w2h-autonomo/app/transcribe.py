"""Áudio → texto (OpenAI)."""
from __future__ import annotations

import io

from openai import OpenAI

EXT_BY_MIME = {
    "audio/ogg": "ogg",
    "audio/opus": "ogg",
    "audio/mpeg": "mp3",
    "audio/mp4": "m4a",
    "audio/aac": "m4a",
    "audio/amr": "amr",
    "audio/wav": "wav",
    "audio/webm": "webm",
}


def transcribe(client: OpenAI, model: str, audio: bytes, mime: str) -> str:
    ext = EXT_BY_MIME.get(mime.split(";")[0].strip().lower(), "ogg")
    buf = io.BytesIO(audio)
    buf.name = f"audio.{ext}"  # o SDK usa o nome para inferir o formato
    resp = client.audio.transcriptions.create(model=model, file=buf, language="pt")
    return (resp.text or "").strip()
