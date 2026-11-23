"""Utilidades de texto compartidas por las fuentes."""

from __future__ import annotations

import unicodedata


def plano(texto: str | None) -> str:
    """Texto en minúsculas, sin tildes y con espacios normalizados, para
    comparar nombres ("Región del Biobío" -> "region del biobio")."""
    if not texto:
        return ""
    t = unicodedata.normalize("NFKD", texto)
    t = "".join(c for c in t if not unicodedata.combining(c))
    return " ".join(t.lower().replace("’", "'").split())
