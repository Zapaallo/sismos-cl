"""Fuentes de datos. Cada una implementa ``Fuente`` (ver base.py)."""

from __future__ import annotations

from collections.abc import Iterable


def atribuciones(fuentes: Iterable[object]) -> list[dict[str, str]]:
    """Atribuciones de las fuentes dadas, sin repetir el texto, en el orden de
    las fuentes: ``[{"fuentes": ["emsc", "emsc_ws"], "atribucion": "..."}]``.
    Para mostrar al pie de una UI. Las fuentes sin atribución se omiten."""
    por_texto: dict[str, list[str]] = {}
    for f in fuentes:
        texto = getattr(f, "atribucion", None)
        if texto:
            por_texto.setdefault(texto, []).append(getattr(f, "nombre", type(f).__name__))
    return [{"fuentes": nombres, "atribucion": texto} for texto, nombres in por_texto.items()]
