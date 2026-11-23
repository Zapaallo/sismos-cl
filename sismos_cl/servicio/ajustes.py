"""Ajustes propios del servicio HTTP (aparte de ``Config``, que es de la librería).

Se leen de variables de entorno; ninguna es obligatoria:

===================================  ====================================================================
``SISMOS_TOKEN``                     token *bearer* estático. Sin él: lectura abierta, POST deshabilitado.
``SISMOS_PUNTOS``                    archivo JSON o CSV con los puntos de interés.
``SISMOS_WEBHOOKS``                  URLs separadas por coma que reciben avisos y alertas (POST).
``SISMOS_WEBHOOK_SECRETO``           secreto HMAC-SHA256 para firmar los webhooks (obligatorio si hay URLs).
``SISMOS_WEBHOOK_REDES_PERMITIDAS``  CIDR no públicos a los que sí se puede enviar (p. ej. ``10.0.0.0/8``).
``SISMOS_SSE_KEEPALIVE_S``           segundos entre comentarios *keepalive* del stream (20).
``SISMOS_SSE_COLA_MAX``              eventos pendientes por cliente antes de desconectarlo (256).
``SISMOS_SSE_DURACION_MAX_S``        cierra cada conexión SSE tras estos segundos (0 = nunca).
``SISMOS_SSE_TOKEN_EN_URL``          acepta ``?token=`` en ``/stream`` (para ``EventSource``) (0).
``SISMOS_SALUD_CADA_S``              cada cuánto se revisa la salud y se reconcilia el registro (30).
``SISMOS_CORS_ORIGENES``             orígenes permitidos por CORS, separados por coma (ninguno).
===================================  ====================================================================

Este módulo no depende de FastAPI.
"""

from __future__ import annotations

import ipaddress
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, fields
from urllib.parse import urlsplit

_VERDADERO = {"1", "true", "si", "sí", "yes", "on"}
_FALSO = {"0", "false", "no", "off"}


@dataclass(frozen=True)
class AjustesServicio:
    token: str | None = None
    ruta_puntos: str | None = None
    webhooks: tuple[str, ...] = ()
    webhook_secreto: str | None = None
    webhook_redes_permitidas: tuple[str, ...] = ()
    webhook_timeout_s: float = 10.0
    webhook_max_intentos: int = 15
    webhook_espera_base_s: float = 5.0
    webhook_espera_max_s: float = 3600.0
    sse_keepalive_s: float = 20.0
    sse_cola_max: int = 256
    sse_duracion_max_s: float = 0.0
    sse_token_en_url: bool = False
    sse_lote_ponerse_al_dia: int = 200
    salud_cada_s: float = 30.0
    retencion_registro_dias: float = 30.0
    cors_origenes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.webhooks and not self.webhook_secreto:
            raise ValueError("SISMOS_WEBHOOKS requiere SISMOS_WEBHOOK_SECRETO (los webhooks siempre van firmados)")
        for url in self.webhooks:
            partes = urlsplit(url)
            if partes.scheme not in ("http", "https") or not partes.hostname:
                raise ValueError(f"URL de webhook inválida (se espera http(s)://host/...): {url[:60]!r}")
        for red in self.webhook_redes_permitidas:
            try:
                ipaddress.ip_network(red, strict=False)
            except ValueError as e:
                raise ValueError(f"SISMOS_WEBHOOK_REDES_PERMITIDAS: red inválida {red!r}") from e
        for f in fields(self):
            valor = getattr(self, f.name)
            if isinstance(valor, float) and not math.isfinite(valor):
                raise ValueError(f"{f.name} debe ser un número finito")
        positivos = ("webhook_timeout_s", "webhook_espera_base_s", "sse_keepalive_s", "salud_cada_s",
                     "retencion_registro_dias")
        for nombre in positivos:
            if getattr(self, nombre) <= 0:
                raise ValueError(f"{nombre} debe ser > 0")
        for nombre in ("webhook_max_intentos", "sse_cola_max", "sse_lote_ponerse_al_dia"):
            if getattr(self, nombre) < 1:
                raise ValueError(f"{nombre} debe ser ≥ 1")
        if self.sse_duracion_max_s < 0:
            raise ValueError("sse_duracion_max_s debe ser ≥ 0")
        if self.webhook_espera_max_s < self.webhook_espera_base_s:
            raise ValueError("webhook_espera_max_s debe ser ≥ webhook_espera_base_s")

    @classmethod
    def desde_entorno(cls, entorno: Mapping[str, str] | None = None, **sobre) -> AjustesServicio:
        e = os.environ if entorno is None else entorno

        def texto(nombre: str) -> str | None:
            valor = (e.get(nombre) or "").strip()
            return valor or None

        def lista(nombre: str) -> tuple[str, ...]:
            return tuple(v.strip() for v in (texto(nombre) or "").split(",") if v.strip())

        def numero(nombre: str, defecto: float) -> float:
            valor = texto(nombre)
            try:
                n = float(valor) if valor is not None else defecto
            except ValueError as error:
                raise ValueError(f"{nombre} inválido ({valor!r})") from error
            if not math.isfinite(n):
                raise ValueError(f"{nombre} debe ser un número finito")
            return n

        def entero(nombre: str, defecto: int) -> int:
            n = numero(nombre, defecto)
            if n != int(n):
                raise ValueError(f"{nombre} debe ser entero")
            return int(n)

        def booleano(nombre: str, defecto: bool) -> bool:
            valor = texto(nombre)
            if valor is None:
                return defecto
            if valor.lower() in _VERDADERO:
                return True
            if valor.lower() in _FALSO:
                return False
            raise ValueError(f"{nombre} inválido ({valor!r})")

        valores = {
            "token": texto("SISMOS_TOKEN"),
            "ruta_puntos": texto("SISMOS_PUNTOS"),
            "webhooks": lista("SISMOS_WEBHOOKS"),
            "webhook_secreto": texto("SISMOS_WEBHOOK_SECRETO"),
            "webhook_redes_permitidas": lista("SISMOS_WEBHOOK_REDES_PERMITIDAS"),
            "sse_keepalive_s": numero("SISMOS_SSE_KEEPALIVE_S", cls.sse_keepalive_s),
            "sse_cola_max": entero("SISMOS_SSE_COLA_MAX", cls.sse_cola_max),
            "sse_duracion_max_s": numero("SISMOS_SSE_DURACION_MAX_S", cls.sse_duracion_max_s),
            "sse_token_en_url": booleano("SISMOS_SSE_TOKEN_EN_URL", cls.sse_token_en_url),
            "salud_cada_s": numero("SISMOS_SALUD_CADA_S", cls.salud_cada_s),
            "cors_origenes": lista("SISMOS_CORS_ORIGENES"),
        }
        return cls(**{**valores, **sobre})

    def __repr__(self) -> str:   # nunca mostrar secretos en logs
        return (f"AjustesServicio(token={'***' if self.token else None}, webhooks={len(self.webhooks)}, "
                f"ruta_puntos={self.ruta_puntos!r})")
