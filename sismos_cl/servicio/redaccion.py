"""Quitar secretos de textos que se muestran o registran (errores de fuentes,
de webhooks, logs de acceso).

Se redacta:

- credenciales en la URL (``https://usuario:clave@host`` → ``https://***@host``);
- *query strings* completas (``?map_key=...`` → ``?…``);
- pares ``clave=valor`` con nombres típicos de secretos (``token=``, ``key=``...);
- segmentos de ruta con pinta de clave (≥ 16 caracteres alfanuméricos con
  letras y dígitos, o ≥ 24 de cualquier tipo; p. ej. la MAP_KEY de FIRMS o
  el token de un webhook de Slack/Discord);
- los valores exactos de las variables de entorno secretas conocidas
  (``SISMOS_TOKEN``, ``SISMOS_WEBHOOK_SECRETO``, ``SISMOS_FIRMS_MAP_KEY``...).

Sin dependencias de terceros.
"""

from __future__ import annotations

import os
import re
from urllib.parse import urlsplit

VARIABLES_SECRETAS = ("SISMOS_TOKEN", "SISMOS_WEBHOOK_SECRETO", "SISMOS_FIRMS_MAP_KEY")

_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)[^/\s@'\"<>]+@")
_QUERY = re.compile(r"\?[^\s'\"<>]*")
_CLAVES = re.compile(r"(?i)\b(key|token|secret|secreto|password|passwd|map_key|apikey|api_key|access_token|sig)"
                     r"=[^\s&'\"<>]+")
_SEGMENTO = re.compile(r"(?<=/)(?:(?=[A-Za-z0-9_\-]*[0-9])(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{16,}"
                       r"|[A-Za-z0-9_\-]{24,})")
_MINIMO_SECRETO = 6


def redactar(texto: str | None, largo_max: int | None = 300, entorno=None) -> str | None:
    if not texto:
        return texto
    entorno = os.environ if entorno is None else entorno
    for nombre in VARIABLES_SECRETAS:
        valor = (entorno.get(nombre) or "").strip()
        if len(valor) >= _MINIMO_SECRETO:
            texto = texto.replace(valor, "***")
    texto = _USERINFO.sub(r"\1***@", texto)
    texto = _QUERY.sub("?…", texto)
    texto = _CLAVES.sub(r"\1=***", texto)
    texto = _SEGMENTO.sub("***", texto)
    if largo_max is not None and len(texto) > largo_max:
        texto = texto[:largo_max] + "…"
    return texto


def solo_host(url: str) -> str:
    """``https://hooks.example/T000/B000/XXXX`` → ``https://hooks.example`` (para logs)."""
    partes = urlsplit(url)
    try:
        puerto = f":{partes.port}" if partes.port else ""
    except ValueError:
        puerto = ""
    return f"{partes.scheme}://{partes.hostname or ''}{puerto}"
