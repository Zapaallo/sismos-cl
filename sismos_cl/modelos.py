"""Modelos compartidos por fuentes, motor y servicio.

Todas las horas son ``datetime`` con zona UTC. Las fuentes convierten en el
borde de ingesta; la hora local solo se calcula al mostrar.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


@dataclass(frozen=True)
class Reporte:
    """Un sismo tal como lo publica una fuente (una versión del reporte)."""

    fuente: str                 # "csn", "usgs", ...
    id_fuente: str              # id del evento en esa fuente
    hora: datetime              # hora de origen, UTC
    lat: float
    lng: float
    magnitud: float
    profundidad_km: float | None = None
    tipo_magnitud: str | None = None
    lugar: str | None = None
    url: str | None = None
    ids_alternos: tuple[str, ...] = ()   # otros ids del mismo evento en la fuente (USGS "ids")
    tsunami: bool = False                # la fuente marca posible tsunami
    revisado: bool = False               # False = preliminar
    actualizado: datetime | None = None  # última modificación según la fuente, UTC
    eliminado: bool = False              # la fuente lo marca borrado (USGS status "deleted")
    autoridad: str | None = None         # quién calculó la solución en un agregador (p. ej. EMSC con auth=CSN)


class TipoAlerta(str, Enum):
    TSUNAMI = "tsunami"
    EVACUACION = "evacuacion"
    EMERGENCIA = "emergencia"
    INCENDIO = "incendio"
    METEOROLOGICA = "meteorologica"
    OTRA = "otra"


class EstadoAlerta(str, Enum):
    VIGENTE = "vigente"          # alerta nueva
    ACTUALIZACION = "actualizacion"
    CANCELADA = "cancelada"


@dataclass(frozen=True)
class Area:
    """Zona afectada. Se usa lo que la fuente entregue: polígonos (lng, lat),
    círculos, o solo nombres de región/comuna."""

    descripcion: str | None = None
    poligonos: tuple[tuple[tuple[float, float], ...], ...] = ()   # cada uno: ((lng, lat), ...)
    circulos: tuple[tuple[float, float, float], ...] = ()         # (lat, lng, radio_km)
    regiones: tuple[str, ...] = ()
    comunas: tuple[str, ...] = ()


@dataclass(frozen=True)
class Alerta:
    """Alerta oficial (SENAPRED, SHOA, PTWC...), con ciclo de vida estilo CAP."""

    fuente: str
    identificador: str                    # único en la fuente (CAP identifier o equivalente)
    tipo: TipoAlerta
    estado: EstadoAlerta
    titulo: str
    emitida: datetime                     # UTC
    nivel: str | None = None              # p. ej. "roja", "amarilla", "precaucion", "alarma"
    descripcion: str | None = None
    areas: tuple[Area, ...] = ()
    vigente_hasta: datetime | None = None
    referencias: tuple[str, ...] = ()     # identificadores de alertas que actualiza o cancela
    url: str | None = None
    extra: dict = field(default_factory=dict, compare=False, hash=False)
