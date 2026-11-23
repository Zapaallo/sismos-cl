"""Ajustes propios del servicio HTTP (aparte de ``Config``, que es de la librería).

Se leen de variables de entorno; ninguna es obligatoria:

=============================  ==========================================================
``SISMOS_TOKEN``               token *bearer* estático. Sin él: lectura abierta, POST deshabilitado.
``SISMOS_PUNTOS``              archivo JSON o CSV con los puntos de interés.
``SISMOS_WEBHOOKS``            URLs separadas por coma que reciben avisos y alertas (POST).
``SISMOS_WEBHOOK_SECRETO``     secreto HMAC-SHA256 para firmar los webhooks (obligatorio si hay URLs).
``SISMOS_SSE_KEEPALIVE_S``     segundos entre comentarios *keepalive* del stream (20).
``SISMOS_SSE_COLA_MAX``        eventos pendientes por cliente antes de desconectarlo (256).
``SISMOS_SSE_DURACION_MAX_S``  cierra cada conexión SSE tras estos segundos (0 = nunca).
``SISMOS_SSE_TOKEN_EN_URL``    acepta ``?token=`` en ``/stream`` (para ``EventSource``) (1).
``SISMOS_SALUD_CADA_S``        cada cuánto se revisa la salud para emitir ``salud`` (30).
=============================  ==========================================================

Este módulo no depende de FastAPI.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

_VERDADERO = {"1", "true", "si", "sí", "yes", "on"}


@dataclass(frozen=True)
class AjustesServicio:
    token: str | None = None
    ruta_puntos: str | None = None
    webhooks: tuple[str, ...] = ()
    webhook_secreto: str | None = None
    webhook_timeout_s: float = 10.0
    webhook_max_intentos: int = 15
    webhook_espera_base_s: float = 5.0
    webhook_espera_max_s: float = 3600.0
    sse_keepalive_s: float = 20.0
    sse_cola_max: int = 256
    sse_duracion_max_s: float = 0.0
    sse_token_en_url: bool = True
    sse_lote_ponerse_al_dia: int = 200
    salud_cada_s: float = 30.0
    retencion_registro_dias: float = 30.0

    def __post_init__(self) -> None:
        if self.webhooks and not self.webhook_secreto:
            raise ValueError("SISMOS_WEBHOOKS requiere SISMOS_WEBHOOK_SECRETO (los webhooks siempre van firmados)")
        for url in self.webhooks:
            if not url.startswith(("http://", "https://")):
                raise ValueError(f"URL de webhook inválida: {url!r}")
        if self.sse_cola_max < 1:
            raise ValueError("sse_cola_max debe ser ≥ 1")

    @classmethod
    def desde_entorno(cls, entorno: Mapping[str, str] | None = None, **sobre) -> AjustesServicio:
        e = os.environ if entorno is None else entorno

        def texto(nombre: str) -> str | None:
            valor = (e.get(nombre) or "").strip()
            return valor or None

        def numero(nombre: str, defecto: float) -> float:
            valor = texto(nombre)
            try:
                return float(valor) if valor is not None else defecto
            except ValueError as error:
                raise ValueError(f"{nombre} inválido ({valor!r})") from error

        valores = {
            "token": texto("SISMOS_TOKEN"),
            "ruta_puntos": texto("SISMOS_PUNTOS"),
            "webhooks": tuple(u.strip() for u in (texto("SISMOS_WEBHOOKS") or "").split(",") if u.strip()),
            "webhook_secreto": texto("SISMOS_WEBHOOK_SECRETO"),
            "sse_keepalive_s": numero("SISMOS_SSE_KEEPALIVE_S", cls.sse_keepalive_s),
            "sse_cola_max": int(numero("SISMOS_SSE_COLA_MAX", cls.sse_cola_max)),
            "sse_duracion_max_s": numero("SISMOS_SSE_DURACION_MAX_S", cls.sse_duracion_max_s),
            "sse_token_en_url": (texto("SISMOS_SSE_TOKEN_EN_URL") or "1").lower() in _VERDADERO,
            "salud_cada_s": numero("SISMOS_SALUD_CADA_S", cls.salud_cada_s),
        }
        return cls(**{**valores, **sobre})

    def __repr__(self) -> str:   # nunca mostrar secretos en logs
        return (f"AjustesServicio(token={'***' if self.token else None}, webhooks={len(self.webhooks)}, "
                f"ruta_puntos={self.ruta_puntos!r})")
