"""Contrato de una fuente.

Una fuente consulta un origen público y devuelve reportes de sismos y/o
alertas normalizados (UTC). No guarda estado de negocio: el motor decide qué
es nuevo. Sí puede guardar estado de transporte (ETag, Last-Modified).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime

from sismos_cl.modelos import Alerta, Reporte


class FuenteNoDisponible(Exception):
    """La fuente no respondió o respondió algo que no se pudo leer."""


@dataclass
class Resultado:
    reportes: list[Reporte] = field(default_factory=list)
    alertas: list[Alerta] = field(default_factory=list)
    sin_cambios: bool = False   # respuesta 304 / mismo contenido
    # Si la fuente lo sabe: la lista de reportes está COMPLETA para sismos con
    # hora >= ventana_desde. El motor lo usa para detectar reportes que la
    # fuente retiró (falsos positivos). None = no se puede saber.
    ventana_desde: datetime | None = None
    # Identificadores de alertas que la fuente borró sin cancelarlas.
    alertas_retiradas: list[str] = field(default_factory=list)


class Fuente(ABC):
    nombre: str = "fuente"
    # Texto a citar en todo lo que se muestre con datos de la fuente.
    atribucion: str | None = None
    # Intervalo sugerido entre consultas, en segundos.
    intervalo_s: float = 60.0
    # Magnitud mínima que publica el origen (p. ej. 2.5 en el feed USGS). Un
    # reporte revisado por debajo desaparece del feed sin haber sido borrado,
    # así que el motor solo lo retira por ausencia si su última magnitud es
    # >= piso + 0.5. None = el origen publica todo (sin piso).
    magnitud_minima_feed: float | None = None

    @abstractmethod
    def consultar(self, desde: datetime | None = None) -> Resultado:
        """Consulta el origen. ``desde`` (UTC) pide cubrir al menos desde esa
        hora si la fuente lo permite (para ponerse al día tras un corte).
        Lanza ``FuenteNoDisponible`` si falla."""
