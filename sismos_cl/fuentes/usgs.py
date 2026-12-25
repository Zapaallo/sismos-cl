"""Fuente USGS: feeds GeoJSON públicos de sismos del U.S. Geological Survey.

Se usan los feeds resumidos y no la API de consultas: USGS los recomienda para
consultas frecuentes y se regeneran cada minuto. El feed del día trae 24 h,
así que un corte de hasta un día no pierde sismos; si ``desde`` pide más
atrás, se lee el feed de la semana (o del mes).

De cada sismo se leen también:

- ``ids``: todos los ids con que USGS conoce el evento (",us7000abcd,at00xyz,").
  Cuando USGS cambia el id preferido, el id viejo queda ahí; el motor lo usa
  para reconocer que es el mismo reporte (``Reporte.ids_alternos``).
- ``tsunami``: 1 si el evento es grande y oceánico. **No es una alerta de
  tsunami**: solo indica que hay que revisar los boletines oficiales.
- ``status`` ("reviewed"; "deleted" marca ``Reporte.eliminado``) y ``updated``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.modelos import Reporte
from sismos_cl.transporte import CacheCondicional, Cliente, ClienteHttp

logger = logging.getLogger(__name__)

FUENTE = "usgs"
ATRIBUCION = "U.S. Geological Survey"
BASE = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary"

# Feed según cuánto hay que mirar hacia atrás (con margen para no quedar justo).
FEEDS = (
    (timedelta(hours=23), "day"),
    (timedelta(days=6, hours=23), "week"),
    (timedelta(days=30), "month"),
)
# Período que cubre cada feed (para ``Resultado.ventana_desde``).
COBERTURA = {"day": timedelta(days=1), "week": timedelta(days=7), "month": timedelta(days=30)}


def url_feed(periodo: str = "day", nivel: str = "2.5") -> str:
    return f"{BASE}/{nivel}_{periodo}.geojson"


def _ms_a_utc(ms) -> datetime:
    return datetime.fromtimestamp(float(ms) / 1000, tz=timezone.utc)


def _ids(texto, preferido: str) -> tuple[str, ...]:
    if not isinstance(texto, str):
        return ()
    return tuple(i for i in (p.strip() for p in texto.split(",")) if i and i != preferido)


def parsear(datos: dict) -> list[Reporte]:
    """Convierte un GeoJSON del feed en reportes. Un registro malo se salta."""
    reportes = []
    for f in datos.get("features") or []:
        try:
            p = f["properties"]
            if p.get("type") != "earthquake" or p.get("mag") is None:
                continue
            lng, lat, *resto = f["geometry"]["coordinates"]
            id_fuente = str(f["id"])
            reportes.append(Reporte(
                fuente=FUENTE,
                id_fuente=id_fuente,
                hora=_ms_a_utc(p["time"]),
                lat=float(lat),
                lng=float(lng),
                magnitud=round(float(p["mag"]), 1),
                profundidad_km=float(resto[0]) if resto and resto[0] is not None else None,
                tipo_magnitud=str(p["magType"]) if p.get("magType") else None,
                lugar=str(p["place"]) if p.get("place") else None,
                url=str(p["url"]) if p.get("url") else None,
                ids_alternos=_ids(p.get("ids"), id_fuente),
                tsunami=bool(p.get("tsunami")),
                revisado=p.get("status") == "reviewed",
                eliminado=p.get("status") == "deleted",
                actualizado=_ms_a_utc(p["updated"]) if p.get("updated") is not None else None,
            ))
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError) as e:
            ident = f.get("id") if isinstance(f, dict) else f
            logger.warning("USGS: registro ignorado (%s): %r", e, ident)
    return reportes


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


class FuenteUSGS(Fuente):
    nombre = FUENTE
    intervalo_s = 60.0
    atribucion = ATRIBUCION

    def __init__(self, cliente: Cliente | None = None, nivel: str = "2.5",
                 reloj: Callable[[], datetime] = _ahora):
        self.cliente = cliente or ClienteHttp()
        self.nivel = nivel   # "significant", "4.5", "2.5", "1.0", "all"
        try:
            self.magnitud_minima_feed = float(nivel)
        except ValueError:
            # "all": sin piso. "significant": no es un piso de magnitud (entra
            # y sale según su puntaje), así que nunca se retira por ausencia.
            self.magnitud_minima_feed = None if nivel == "all" else float("inf")
        self.reloj = reloj
        self._cache = CacheCondicional()

    def periodo_para(self, desde: datetime | None) -> str:
        atras = self.reloj() - desde if desde is not None else timedelta(0)
        for limite, periodo in FEEDS:
            if atras <= limite:
                return periodo
        return FEEDS[-1][1]

    def url_para(self, desde: datetime | None) -> str:
        return url_feed(self.periodo_para(desde), self.nivel)

    def consultar(self, desde: datetime | None = None) -> Resultado:
        periodo = self.periodo_para(desde)
        url = url_feed(periodo, self.nivel)
        # El feed trae todo lo de su período; se deja un margen de 10 min en el borde.
        ventana = self.reloj() - COBERTURA[periodo] + timedelta(minutes=10)
        respuesta = self.cliente.get(url, self._cache.cabeceras(url))
        if respuesta.estado == 304 and self._cache.tiene(url):
            return Resultado(reportes=list(self._cache.valor(url)), sin_cambios=True, ventana_desde=ventana)
        if respuesta.estado != 200:
            raise FuenteNoDisponible(f"USGS respondió {respuesta.estado} para {url}")
        try:
            datos = json.loads(respuesta.cuerpo)
        except ValueError as e:
            raise FuenteNoDisponible(f"USGS: JSON ilegible: {e}") from e
        if not isinstance(datos, dict) or "features" not in datos:
            raise FuenteNoDisponible("USGS: el JSON no es un FeatureCollection")
        reportes = parsear(datos)
        self._cache.guardar(url, respuesta, reportes)
        self._cache.conservar_solo({url, url_feed("day", self.nivel)})
        return Resultado(reportes=reportes, ventana_desde=ventana)
