"""Puntos de interés desde un archivo JSON o CSV.

JSON: una lista de objetos (o ``{"puntos": [...]}``)::

    [{"id": "stgo", "nombre": "Santiago", "lat": -33.45, "lng": -70.66},
     {"id": "valpo", "nombre": "Valparaíso", "lat": -33.05, "lng": -71.62,
      "radio_km": 150, "magnitud_min": 4.0, "etiquetas": {"costero": true}}]

CSV (con encabezado; separador coma o punto y coma): columnas ``id, nombre,
lat, lng`` obligatorias, ``magnitud_min`` y ``radio_km`` opcionales; cualquier
otra columna pasa a ``etiquetas`` (``1/0, si/no, true/false`` se leen como
booleanos, así ``costero`` funciona para la regla de tsunami).

``proveedor_archivo(ruta)`` devuelve una función que el motor relee cada
``recarga_puntos_s``: editar el archivo no requiere reiniciar.
"""

from __future__ import annotations

import csv
import io
import json
import os
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from sismos_cl.reglas import PuntoInteres

_OBLIGATORIAS = ("id", "nombre", "lat", "lng")
_NUMERICAS = ("magnitud_min", "radio_km")
_SI = {"1", "true", "si", "sí", "yes"}
_NO = {"0", "false", "no"}
_BOM = chr(0xFEFF)   # Excel guarda CSV UTF-8 con BOM


def _opcional(valor: Any) -> float | None:
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return None
    return float(valor)


def _punto(d: dict[str, Any], origen: str) -> PuntoInteres:
    faltan = [c for c in _OBLIGATORIAS if d.get(c) in (None, "")]
    if faltan:
        raise ValueError(f"{origen}: faltan columnas {faltan}")
    etiquetas = dict(d.get("etiquetas") or {})
    for k, v in d.items():
        if k in (*_OBLIGATORIAS, *_NUMERICAS, "etiquetas") or k is None:
            continue
        if isinstance(v, str):
            bajo = v.strip().lower()
            v = True if bajo in _SI else False if bajo in _NO else v.strip()
        etiquetas[k] = v
    lat, lng = float(d["lat"]), float(d["lng"])
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise ValueError(f"{origen}: coordenadas fuera de rango ({lat}, {lng})")
    return PuntoInteres(id=str(d["id"]).strip(), nombre=str(d["nombre"]).strip(), lat=lat, lng=lng,
                        magnitud_min=_opcional(d.get("magnitud_min")), radio_km=_opcional(d.get("radio_km")),
                        etiquetas=etiquetas)


def leer_puntos(texto: str, formato: str) -> list[PuntoInteres]:
    """``formato``: ``"json"`` o ``"csv"``."""
    if formato == "json":
        datos = json.loads(texto)
        if isinstance(datos, dict):
            if "puntos" not in datos:
                raise ValueError('se esperaba una lista de puntos o {"puntos": [...]}')
            datos = datos["puntos"]
        if not isinstance(datos, list):
            raise ValueError("se esperaba una lista de puntos")
        filas: Iterable[dict] = datos
    elif formato == "csv":
        texto = texto.removeprefix(_BOM)
        muestra = texto.splitlines()[0] if texto else ""
        delimitador = ";" if muestra.count(";") > muestra.count(",") else ","
        filas = csv.DictReader(io.StringIO(texto), delimiter=delimitador)
    else:
        raise ValueError(f"formato desconocido: {formato!r}")
    puntos = [_punto(dict(f), f"punto {i + 1}") for i, f in enumerate(filas)]
    ids = [p.id for p in puntos]
    if len(set(ids)) != len(ids):
        raise ValueError("ids de punto repetidos")
    return puntos


def cargar_puntos(ruta: str | os.PathLike[str]) -> list[PuntoInteres]:
    ruta = Path(ruta)
    formato = "csv" if ruta.suffix.lower() == ".csv" else "json"
    return leer_puntos(ruta.read_text(encoding="utf-8"), formato)


def proveedor_archivo(ruta: str | os.PathLike[str]) -> Callable[[], list[PuntoInteres]]:
    def proveedor() -> list[PuntoInteres]:
        return cargar_puntos(ruta)
    return proveedor
