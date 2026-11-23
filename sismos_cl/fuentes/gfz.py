"""Fuente GFZ: servicio GEOFON del GFZ Helmholtz Centre for Geosciences (Potsdam).

Datos bajo CC BY 4.0 (https://geofon.gfz.de/eqinfo/faq/); hay que citar
``ATRIBUCION`` en todo lo que se muestre.

GEOFON calcula sus propias soluciones con una red mundial, independiente del
CSN: sirve de respaldo para sismos M4+ cuando el CSN se atrasa o cae. Se lee la
lista en GeoJSON (``/eqinfo/list.php?fmt=geojson``) con el rectángulo de la
región.

Estado de cada solución (``properties.status``):

- ``A``: automática, sin revisar. Puede estar mal ubicada → ``revisado=False``.
- ``C``: automática revisada y confirmada por un sismólogo → ``revisado=True``.
- ``M``: revisada manualmente → ``revisado=True``.

GEOFON pide no consultar más de una vez por minuto (bloquea IPs que lo hacen):
``intervalo_s`` es 60 y no conviene bajarlo. La lista no entrega ETag ni
Last-Modified, ni hora de actualización.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from urllib.parse import urlencode

from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.geo import REGION_CHILE, Region
from sismos_cl.modelos import Reporte
from sismos_cl.transporte import CacheCondicional, Cliente, ClienteHttp

logger = logging.getLogger(__name__)

FUENTE = "gfz"
ATRIBUCION = "GEOFON, GFZ Helmholtz Centre for Geosciences (CC BY 4.0)"
LICENCIA = "CC-BY-4.0"
URL_LISTA = "https://geofon.gfz.de/eqinfo/list.php"
INTERVALO_MIN_S = 60.0

# Estados de GEOFON que cuentan como revisados.
_REVISADOS = {"C", "M"}


def _hora(texto: str) -> datetime:
    hora = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    return hora if hora.tzinfo else hora.replace(tzinfo=timezone.utc)


def estado(texto: str | None) -> str | None:
    """'A:automatic. Disclaimer...' -> 'A'."""
    if not texto:
        return None
    return texto.split(":", 1)[0].strip().upper() or None


def parsear(datos: dict, region: Region | None = REGION_CHILE, magnitud_min: float | None = None) -> list[Reporte]:
    """Convierte la lista GeoJSON de GEOFON en reportes. Un registro malo se salta."""
    reportes = []
    for f in datos.get("features") or []:
        try:
            p = f["properties"]
            if p.get("mag") is None:
                continue
            lng, lat, *resto = f["geometry"]["coordinates"]
            lat, lng, magnitud = float(lat), float(lng), float(p["mag"])
            if region is not None and not region.contiene(lat, lng):
                continue
            if magnitud_min is not None and magnitud < magnitud_min:
                continue
            id_fuente = str(f["id"])
            reportes.append(Reporte(
                fuente=FUENTE,
                id_fuente=id_fuente,
                hora=_hora(p["time"]),
                lat=lat,
                lng=lng,
                magnitud=round(magnitud, 1),
                profundidad_km=float(resto[0]) if resto and resto[0] is not None else None,
                tipo_magnitud=str(p["magType"]) if p.get("magType") else None,
                lugar=str(p["place"]) if p.get("place") else None,
                url=str(p["url"]) if p.get("url") else None,
                revisado=estado(p.get("status")) in _REVISADOS,
                autoridad="GFZ",
            ))
        except (KeyError, TypeError, ValueError) as e:
            ident = f.get("id") if isinstance(f, dict) else f
            logger.warning("GFZ: registro ignorado (%s): %r", e, ident)
    return reportes


class FuenteGFZ(Fuente):
    nombre = FUENTE
    intervalo_s = INTERVALO_MIN_S
    atribucion = ATRIBUCION

    def __init__(self, cliente: Cliente | None = None, region: Region = REGION_CHILE,
                 magnitud_min: float = 4.0, maximo: int = 60):
        if region.bbox is None:
            raise ValueError("FuenteGFZ necesita una región con bbox")
        self.cliente = cliente or ClienteHttp()
        self.region = region
        self.magnitud_min = magnitud_min
        self.magnitud_minima_feed = magnitud_min
        self.maximo = maximo
        self._cache = CacheCondicional()

    def url(self) -> str:
        lat_min, lat_max, lng_min, lng_max = self.region.bbox
        return f"{URL_LISTA}?" + urlencode({
            "fmt": "geojson",
            "latmin": lat_min, "latmax": lat_max, "lonmin": lng_min, "lonmax": lng_max,
            "magmin": self.magnitud_min,
            "nmax": self.maximo,
        })

    def consultar(self, desde=None) -> Resultado:
        # ``desde`` no se usa: con M4+ en Chile, ``maximo`` eventos cubren meses.
        # No se declara ``ventana_desde``: la lista se corta por cantidad, no por
        # fecha, así que un evento puede salir de ella sin haber sido borrado.
        url = self.url()
        respuesta = self.cliente.get(url, self._cache.cabeceras(url))
        if respuesta.estado == 304 and self._cache.tiene(url):
            return Resultado(reportes=list(self._cache.valor(url)), sin_cambios=True)
        if respuesta.estado != 200:
            raise FuenteNoDisponible(f"GFZ respondió {respuesta.estado} para {url}")
        try:
            datos = json.loads(respuesta.cuerpo)
        except ValueError as e:
            raise FuenteNoDisponible(f"GFZ: JSON ilegible: {e}") from e
        if not isinstance(datos, dict) or "features" not in datos:
            raise FuenteNoDisponible("GFZ: el JSON no es un FeatureCollection")
        reportes = parsear(datos, self.region, self.magnitud_min)
        self._cache.guardar(url, respuesta, reportes)
        return Resultado(reportes=reportes)
