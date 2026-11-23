"""Servicio HTTP opcional: API, SSE y webhooks sobre el motor.

Requiere el extra ``servicio``: ``pip install "sismos-cl[servicio]"``. El
núcleo de la librería no depende de esto.
"""

from __future__ import annotations

from typing import Any

__all__ = ["cerrar_streams", "ciclo_de_vida", "crear_app"]


def crear_app(*args: Any, **kwargs: Any):
    """Ver ``sismos_cl.servicio.app.crear_app`` (se importa aquí de forma diferida)."""
    try:
        from sismos_cl.servicio.app import crear_app as _crear_app
    except ImportError as e:   # pragma: no cover - depende del entorno
        raise ImportError('el servicio requiere el extra "servicio": pip install "sismos-cl[servicio]"') from e
    return _crear_app(*args, **kwargs)


def ciclo_de_vida(app):
    """Ver ``sismos_cl.servicio.app.ciclo_de_vida``."""
    from sismos_cl.servicio.app import ciclo_de_vida as _ciclo
    return _ciclo(app)


def cerrar_streams(app) -> None:
    """Ver ``sismos_cl.servicio.app.cerrar_streams``."""
    from sismos_cl.servicio.app import cerrar_streams as _cerrar
    _cerrar(app)
