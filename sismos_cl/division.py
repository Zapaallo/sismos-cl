"""División político-administrativa de Chile: en qué comuna cae un punto.

Datos: ``sismos_cl/datos/comunas.geojson``, límites comunales simplificados
a partir de los mapas vectoriales de la Biblioteca del Congreso Nacional de
Chile (BCN), https://www.bcn.cl/siit/mapas_vectoriales (fuente: BCN; uso
libre citando la fuente; material referencial, sin precisión geodésica). Ver
``sismos_cl/datos/ATRIBUCION.md`` y ``scripts/generar_comunas.py``.

Solo stdlib: el GeoJSON se lee con ``json`` la primera vez que se usa (carga
perezosa, ~0,3 s) y queda en memoria; el punto en polígono es propio (trazado
de rayos, con huecos) con un índice por grilla de bbox. Si el archivo no está
(``disponible()`` es False), ``comuna_de`` y ``geometria_comuna`` devuelven
``None``.

    >>> from sismos_cl.division import comuna_de
    >>> comuna_de(-33.4378, -70.6504)
    ('Santiago', 'Metropolitana')

La simplificación (~400 m) hace que un punto a pocos cientos de metros de un
límite pueda caer en la comuna vecina. Un punto fuera de todo polígono (p. ej.
en la costa, que también está simplificada) se asigna a la comuna más cercana
si está a menos de ``TOLERANCIA_BORDE_KM`` (1 km); si no, ``None``. Los
islotes de menos de 2 km² no están.
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
from array import array
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from sismos_cl.geo import RADIO_TIERRA_KM, distancia_segmento_km
from sismos_cl.texto import plano

log = logging.getLogger(__name__)

RUTA_POR_DEFECTO = Path(__file__).resolve().parent / "datos" / "comunas.geojson"
ATRIBUCION = "Límites comunales: Biblioteca del Congreso Nacional de Chile (BCN), mapas vectoriales"

_CELDA = 0.25                                   # grados por celda del índice
_KM_POR_GRADO = math.pi * RADIO_TIERRA_KM / 180

# Variantes frecuentes (clave normalizada -> clave del dato). Las claves sin
# espacios ("altodelcarmen", "llayllay") se resuelven aparte.
ALIAS: dict[str, str] = {
    "santiago centro": "santiago",
    "llay llay": "llaillay",
    "la calera": "calera",
    "til til": "tiltil",
    "chol chol": "cholchol",
    "coihaique": "coyhaique",
    "aisen": "aysen",
    "puerto aysen": "aysen",
    "puerto natales": "natales",
    "paiguano": "paihuano",
    "trehuaco": "treguaco",
    "rapa nui": "isla de pascua",
    "hanga roa": "isla de pascua",
    "archipielago juan fernandez": "juan fernandez",
    "puerto williams": "cabo de hornos",
    "marchihue": "marchigue",
    "san jose de la mariquina": "mariquina",
    "quinta tilcoco": "quinta de tilcoco",
    "teodoro schmith": "teodoro schmidt",
    "alto bio bio": "alto biobio",
    "p aguirre cerda": "pedro aguirre cerda",
}

_APOSTROFOS = str.maketrans({"´": "'", "‘": "'", "ʼ": "'", "`": "'", "’": "'"})
_PREFIJO = re.compile(r"^(?:comuna\s+(?:de\s+)?|i\.?\s*municipalidad\s+de\s+|municipalidad\s+de\s+)")
_NO_ALFANUM = re.compile(r"[^a-z0-9ñ ]+")


def clave_comuna(nombre: str | None) -> str:
    """Clave de comparación: sin tildes ni mayúsculas, sin "Comuna de",
    guiones ni apóstrofos ("Comuna de Llay-Llay" -> "llay llay")."""
    t = plano((nombre or "").translate(_APOSTROFOS)).replace("'", "")
    t = _PREFIJO.sub("", t, count=1)
    return " ".join(_NO_ALFANUM.sub(" ", t).split())


def _compacta(clave: str) -> str:
    return clave.replace(" ", "")


# --- Modelo ---------------------------------------------------------------------

@dataclass(frozen=True)
class _Parte:
    """Un polígono: anillo exterior y huecos, como (lats, lngs) planos."""

    anillos: tuple[tuple[array, array], ...]
    bbox: tuple[float, float, float, float]          # lat_min, lat_max, lng_min, lng_max

    def contiene(self, lat: float, lng: float) -> bool:
        lat_min, lat_max, lng_min, lng_max = self.bbox
        if not (lat_min <= lat <= lat_max and lng_min <= lng <= lng_max):
            return False
        dentro = False
        for lats, lngs in self.anillos:              # par-impar sobre todos los anillos = huecos
            n = len(lats)
            j = n - 1
            for i in range(n):
                la, lb = lats[i], lats[j]
                if (la > lat) != (lb > lat):
                    corte = lngs[i] + (lat - la) * (lngs[j] - lngs[i]) / (lb - la)
                    if lng < corte:
                        dentro = not dentro
                j = i
        return dentro

    def segmentos(self) -> Iterator[tuple[tuple[float, float], tuple[float, float]]]:
        for lats, lngs in self.anillos:
            for i in range(1, len(lats)):
                yield (lats[i - 1], lngs[i - 1]), (lats[i], lngs[i])


@dataclass(frozen=True)
class Comuna:
    """Una comuna con su geometría (simplificada)."""

    nombre: str
    region: str                                      # nombre canónico, como REGIONES de fuentes.senapred
    codigo: str                                      # código comunal (CUT), p. ej. "13101"
    partes: tuple[_Parte, ...] = field(repr=False)
    bbox: tuple[float, float, float, float] = field(repr=False)

    def contiene(self, lat: float, lng: float) -> bool:
        return any(p.contiene(lat, lng) for p in self.partes)

    def distancia_km(self, lat: float, lng: float, margen_km: float | None = None) -> float | None:
        """0 si el punto está dentro; si no, km al borde más cercano. Con
        ``margen_km``, ``None`` si queda más lejos que eso (y se evita
        recorrer los bordes lejanos)."""
        if self.contiene(lat, lng):
            return 0.0
        if margen_km is not None and margen_km <= 0:
            return None
        mejor = math.inf
        for parte in self.partes:
            if margen_km is not None and not _cerca(parte.bbox, lat, lng, margen_km):
                continue
            for a, b in parte.segmentos():
                d = distancia_segmento_km(lat, lng, a, b)
                if d < mejor:
                    mejor = d
        if margen_km is not None and mejor > margen_km:
            return None
        return mejor if mejor < math.inf else None

    def poligonos(self) -> list[list[list[tuple[float, float]]]]:
        """Geometría como lista de polígonos; cada uno, lista de anillos
        (el primero exterior) de vértices (lat, lng)."""
        return [[list(zip(lats, lngs, strict=True)) for lats, lngs in p.anillos] for p in self.partes]


def _cerca(bbox: tuple[float, float, float, float], lat: float, lng: float, margen_km: float) -> bool:
    dlat = margen_km / _KM_POR_GRADO
    dlng = dlat / max(math.cos(math.radians(lat)), 0.01)
    lat_min, lat_max, lng_min, lng_max = bbox
    return lat_min - dlat <= lat <= lat_max + dlat and lng_min - dlng <= lng <= lng_max + dlng


@dataclass
class _Datos:
    comunas: list[Comuna]
    indice: dict[tuple[int, int], list[tuple[int, int]]]     # celda -> [(comuna, parte)]
    por_clave: dict[str, list[int]]
    por_compacta: dict[str, list[int]]


def _parte(coords: list) -> _Parte | None:
    anillos = []
    for anillo in coords:
        if len(anillo) < 4:
            continue
        anillos.append((array("d", (float(p[1]) for p in anillo)), array("d", (float(p[0]) for p in anillo))))
    if not anillos:
        return None
    lats, lngs = anillos[0]
    return _Parte(tuple(anillos), (min(lats), max(lats), min(lngs), max(lngs)))


def _leer(ruta: Path) -> _Datos:
    doc = json.loads(ruta.read_text(encoding="utf-8"))
    comunas: list[Comuna] = []
    for f in doc.get("features") or ():
        props, geom = f.get("properties") or {}, f.get("geometry") or {}
        if geom.get("type") == "Polygon":
            crudas = [geom.get("coordinates") or []]
        elif geom.get("type") == "MultiPolygon":
            crudas = geom.get("coordinates") or []
        else:
            continue
        partes = tuple(p for p in (_parte(c) for c in crudas) if p)
        if not partes or not props.get("comuna"):
            continue
        bbox = (min(p.bbox[0] for p in partes), max(p.bbox[1] for p in partes),
                min(p.bbox[2] for p in partes), max(p.bbox[3] for p in partes))
        comunas.append(Comuna(str(props["comuna"]), str(props.get("region") or ""), str(props.get("codigo") or ""),
                              partes, bbox))
    indice: dict[tuple[int, int], list[tuple[int, int]]] = {}
    por_clave: dict[str, list[int]] = {}
    por_compacta: dict[str, list[int]] = {}
    for i, c in enumerate(comunas):
        for j, p in enumerate(c.partes):
            lat_min, lat_max, lng_min, lng_max = p.bbox
            for fila in range(math.floor(lat_min / _CELDA), math.floor(lat_max / _CELDA) + 1):
                for col in range(math.floor(lng_min / _CELDA), math.floor(lng_max / _CELDA) + 1):
                    indice.setdefault((fila, col), []).append((i, j))
        k = clave_comuna(c.nombre)
        por_clave.setdefault(k, []).append(i)
        por_compacta.setdefault(_compacta(k), []).append(i)
    return _Datos(comunas, indice, por_clave, por_compacta)


_ruta: Path = RUTA_POR_DEFECTO
_datos: _Datos | None = None
_cargado = False
_cerrojo = threading.Lock()


def _obtener() -> _Datos | None:
    global _datos, _cargado
    if not _cargado:
        with _cerrojo:
            if not _cargado:
                try:
                    _datos = _leer(_ruta)
                except (OSError, ValueError) as e:
                    log.warning("División comunal no disponible (%s): %s", _ruta, e)
                    _datos = None
                _cargado = True
    return _datos


def usar_archivo(ruta: str | Path | None) -> None:
    """Usa otro GeoJSON de comunas (mismas propiedades: ``comuna``,
    ``region``, ``codigo``), p. ej. uno sin simplificar. ``None`` vuelve al
    empaquetado. La carga sigue siendo perezosa."""
    global _ruta, _datos, _cargado
    with _cerrojo:
        _ruta = Path(ruta) if ruta is not None else RUTA_POR_DEFECTO
        _datos, _cargado = None, False
    comuna_de.cache_clear()


def disponible() -> bool:
    """True si los límites comunales se pudieron cargar."""
    return _obtener() is not None


def comunas() -> list[Comuna]:
    """Todas las comunas cargadas (vacío si no hay datos)."""
    d = _obtener()
    return list(d.comunas) if d else []


# --- API ------------------------------------------------------------------------

# Un punto en la costa puede quedar fuera del borde simplificado (~400 m): se
# acepta la comuna más cercana dentro de esta tolerancia.
TOLERANCIA_BORDE_KM = 1.0


def buscar_comuna(lat: float, lng: float, tolerancia_km: float = TOLERANCIA_BORDE_KM) -> Comuna | None:
    """Comuna que contiene el punto; si ninguna, la más cercana a menos de
    ``tolerancia_km`` (costa simplificada); si no, ``None`` (mar, fuera de
    Chile, islote omitido o sin datos)."""
    d = _obtener()
    if d is None or not (math.isfinite(lat) and math.isfinite(lng)):
        return None
    for i, j in d.indice.get((math.floor(lat / _CELDA), math.floor(lng / _CELDA)), ()):
        if d.comunas[i].partes[j].contiene(lat, lng):
            return d.comunas[i]
    if tolerancia_km <= 0:
        return None
    dlat = tolerancia_km / _KM_POR_GRADO
    dlng = dlat / max(math.cos(math.radians(lat)), 0.01)
    vistas: set[int] = set()
    for fila in range(math.floor((lat - dlat) / _CELDA), math.floor((lat + dlat) / _CELDA) + 1):
        for col in range(math.floor((lng - dlng) / _CELDA), math.floor((lng + dlng) / _CELDA) + 1):
            vistas.update(i for i, _ in d.indice.get((fila, col), ()))
    mejor: tuple[float, int] | None = None
    for i in sorted(vistas):
        dist = d.comunas[i].distancia_km(lat, lng, tolerancia_km)
        if dist is not None and (mejor is None or dist < mejor[0]):
            mejor = (dist, i)
    return d.comunas[mejor[1]] if mejor else None


@lru_cache(maxsize=4096)
def comuna_de(lat: float, lng: float) -> tuple[str, str] | None:
    """``(comuna, region)`` del punto, o ``None``. ``region`` es el nombre
    canónico de ``sismos_cl.fuentes.senapred.REGIONES`` ("Metropolitana",
    "Valparaíso"...). Cacheado por coordenadas."""
    c = buscar_comuna(float(lat), float(lng))
    return (c.nombre, c.region) if c else None


def geometria_comuna(nombre: str, region: str | None = None) -> Comuna | None:
    """Comuna por nombre (sin tildes ni mayúsculas, con alias comunes:
    "Santiago Centro", "Llay-Llay", "La Calera", "AltodelCarmen"...). Con
    ``region``, desambigua (se compara sin tildes y sin "Región de"). ``None``
    si no se reconoce o no hay datos."""
    d = _obtener()
    if d is None:
        return None
    k = clave_comuna(nombre)
    if not k:
        return None
    k = ALIAS.get(k, k)
    idx = d.por_clave.get(k) or d.por_compacta.get(_compacta(k))
    if not idx:
        alias = {_compacta(a): v for a, v in ALIAS.items()}.get(_compacta(k))
        idx = d.por_clave.get(alias, []) if alias else []
    if not idx:
        return None
    candidatas = [d.comunas[i] for i in idx]
    if region:
        r = _clave_region(region)
        elegidas = [c for c in candidatas if _clave_region(c.region) == r]
        if elegidas:
            return elegidas[0]
    return candidatas[0]


def _clave_region(nombre: str) -> str:
    from sismos_cl.fuentes.senapred import REGIONES  # perezoso: evita importar fuentes al cargar

    t = plano(nombre.translate(_APOSTROFOS))
    t = re.sub(r"^region\s+(?:de\s+la\s+|de\s+los\s+|del\s+|de\s+)?", "", t)
    for canonico, variantes in REGIONES.items():
        if t == plano(canonico) or t in variantes:
            return plano(canonico)
    return t
