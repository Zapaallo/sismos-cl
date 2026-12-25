"""Relevancia de una alerta oficial para los puntos de interés.

``afectados_de_alerta(alerta, puntos, cfg)`` devuelve los puntos a los que
la alerta les importa, con el mismo formato base que los ``afectados`` de un
aviso de sismo (``punto_id``, ``nombre``, ``distancia_km``, ``motivos``).
Es una función pura: no lee la base ni la red.

Se decide por cada área de la alerta (``Area``):

- **Con geometría** (círculos y/o polígonos): el punto está afectado si su
  distancia al área es ``<= margen``. Para un círculo, la distancia al área
  es ``max(0, distancia_al_centro - radio)``; para un polígono, 0 si el punto
  está dentro y, si no, la distancia al borde más cercano (proyección plana
  local, sin dependencias; error despreciable para márgenes de decenas de km).
  ``distancia_km`` es esa distancia al área (0 = dentro).
- **Solo nombres** (regiones/comunas, p. ej. SENAPRED o su canal de
  Telegram), con los límites comunales de ``sismos_cl.division`` (BCN):

  - cada **comuna** reconocida se trata como un polígono (su límite), con el
    margen del tipo: motivo ``comuna`` y ``distancia_km`` real (0 = dentro).
    Si el punto trae la etiqueta ``comuna``/``comunas`` con ese nombre
    también coincide, aunque sus coordenadas queden fuera (con la distancia
    real al límite). Las regiones de un área que trae comunas reconocidas
    solo sirven para desambiguar el nombre (no extienden el área a toda la
    región);
  - un área **solo con regiones** (o cuyas comunas no se reconocen) coincide
    por nombre: motivo ``region``/``comuna``, ``distancia_km`` ``null``.

  Las etiquetas ``region``/``regiones`` y ``comuna``/``comunas`` del punto se
  comparan sin tildes ni mayúsculas ("Región de Valparaíso" = "valparaiso",
  "Llay-Llay" = "Llaillay"); si el punto no las trae, se deducen de su
  lat/lng (``division.comuna_de``, cacheado por coordenadas). Sin los datos
  de comunas (``division.disponible()`` falso) todo se decide por etiquetas,
  como antes.
- **Tsunami**: solo con geometría (el nombre de una costa, "CHILE", no dice
  qué tan lejos del mar está un punto); sin geometría, ninguno. Un punto con
  la etiqueta de costa (``costero``) explícitamente en falso nunca queda
  afectado por un tsunami.

El margen depende del tipo de alerta (``ConfigRelevancia``; ver valores en
``Config``). Los afectados se ordenan por distancia (los de solo nombre al
final) y se limitan a ``max_afectados``.
"""

from __future__ import annotations

import dataclasses
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sismos_cl import division, focos
from sismos_cl.fuentes.senapred import REGIONES
from sismos_cl.geo import RADIO_TIERRA_KM, distancia_km, distancia_segmento_km, en_poligono
from sismos_cl.modelos import Alerta
from sismos_cl.reglas import PuntoInteres
from sismos_cl.texto import plano

_KM_POR_GRADO = math.pi * RADIO_TIERRA_KM / 180


@dataclass(frozen=True)
class ConfigRelevancia:
    """Márgenes (km) alrededor del área de la alerta, por tipo."""

    margen_incendio_km: float = 15.0        # incendio forestal (CONAF): el perímetro avanza
    margen_foco_km: float = 5.0             # foco satelital sin confirmar (FIRMS): píxel de 375 m-1 km
    margen_tsunami_km: float = 0.0          # solo si la alerta trae geometría
    margen_otras_km: float = 0.0            # meteorológica, emergencia, evacuación, otra: el área oficial
    max_afectados: int = 20
    etiqueta_costero: str = "costero"

    def margen(self, tipo: str, confirmada: bool) -> float:
        if tipo == "incendio":
            return self.margen_incendio_km if confirmada else self.margen_foco_km
        if tipo == "tsunami":
            return self.margen_tsunami_km
        return self.margen_otras_km


# --- Normalización de nombres -------------------------------------------------

_PREFIJO_REGION = re.compile(r"^(?:region\s+)?(?:de\s+la\s+|de\s+los\s+|del\s+|de\s+)?")


def _clave_region(nombre: str) -> str:
    """Nombre canónico (sin tildes, minúsculas) de una región chilena; si no
    se reconoce, el texto plano sin "Región de"."""
    t = plano(nombre)
    sin_prefijo = _PREFIJO_REGION.sub("", t, count=1) if t.startswith("region") else t
    for canonico, variantes in REGIONES.items():
        if sin_prefijo == plano(canonico) or sin_prefijo in variantes or t in variantes:
            return plano(canonico)
    for canonico, variantes in REGIONES.items():
        for v in variantes:
            if v not in ("santiago", "arica") and re.search(rf"\b{re.escape(v)}\b", sin_prefijo):
                return plano(canonico)
    return sin_prefijo


def _clave_comuna(nombre: str) -> str:
    """Clave compacta de una comuna, con los alias de ``division``
    ("Comuna de Llay-Llay" = "Llaillay", "Santiago Centro" = "Santiago")."""
    k = division.clave_comuna(nombre)
    k = division.ALIAS.get(k, k).replace(" ", "")
    return _ALIAS_COMPACTOS.get(k, k)


_ALIAS_COMPACTOS = {a.replace(" ", ""): v.replace(" ", "") for a, v in division.ALIAS.items()}


def _nombres(valor: Any) -> list[str]:
    if valor is None or isinstance(valor, bool):
        return []
    if isinstance(valor, str):
        return [p for p in (x.strip() for x in valor.split("|")) if p]
    if isinstance(valor, Iterable):
        return [str(x).strip() for x in valor if x is not None and str(x).strip()]
    return [str(valor)]


def _etiquetas_lugar(punto: PuntoInteres, singular: str, plural: str) -> list[str]:
    return _nombres(punto.etiqueta(singular)) + _nombres(punto.etiqueta(plural))


def _lugar_del_punto(punto: PuntoInteres) -> tuple[set[str], set[str]]:
    """(claves de región, claves de comuna) del punto: sus etiquetas o, si
    faltan, las deducidas de lat/lng."""
    regiones = {_clave_region(r) for r in _etiquetas_lugar(punto, "region", "regiones")}
    comunas = {_clave_comuna(c) for c in _etiquetas_lugar(punto, "comuna", "comunas")}
    if not (regiones and comunas):
        lugar = division.comuna_de(punto.lat, punto.lng)
        if lugar:
            comunas = comunas or {_clave_comuna(lugar[0])}
            regiones = regiones or {_clave_region(lugar[1])}
    regiones.discard("")
    comunas.discard("")
    return regiones, comunas


def _resolver_comuna(nombre: str, regiones: Sequence[str]) -> division.Comuna | None:
    """Geometría de la comuna; con las regiones del área para desambiguar."""
    for r in regiones:
        c = division.geometria_comuna(nombre, r)
        if c is not None and _clave_region(c.region) == _clave_region(r):
            return c
    return division.geometria_comuna(nombre)


# --- Geometría ------------------------------------------------------------------

@dataclass(frozen=True)
class _Poligono:
    vertices: tuple[tuple[float, float], ...]       # (lat, lng)
    bbox: tuple[float, float, float, float]         # lat_min, lat_max, lng_min, lng_max

    @classmethod
    def desde(cls, crudo: Sequence[Sequence[float]]) -> _Poligono | None:
        vertices = tuple((float(p[1]), float(p[0])) for p in crudo if len(p) >= 2)   # (lng, lat) -> (lat, lng)
        if len(vertices) < 3:
            return None
        lats = [v[0] for v in vertices]
        lngs = [v[1] for v in vertices]
        return cls(vertices, (min(lats), max(lats), min(lngs), max(lngs)))

    def distancia_km(self, lat: float, lng: float, margen: float) -> float | None:
        """0 si está dentro; distancia al borde si es <= margen; None si no."""
        dlat = margen / _KM_POR_GRADO
        dlng = dlat / max(math.cos(math.radians(lat)), 0.01)
        lat_min, lat_max, lng_min, lng_max = self.bbox
        if not (lat_min - dlat <= lat <= lat_max + dlat and lng_min - dlng <= lng <= lng_max + dlng):
            return None
        if en_poligono(lat, lng, self.vertices):
            return 0.0
        if margen <= 0:
            return None
        n = len(self.vertices)
        d = min(distancia_segmento_km(lat, lng, self.vertices[i], self.vertices[(i + 1) % n]) for i in range(n))
        return d if d <= margen else None


# --- Alerta como dict -------------------------------------------------------------

def _como_dict(alerta: Alerta | Mapping[str, Any]) -> Mapping[str, Any]:
    if isinstance(alerta, Alerta):
        return {"fuente": alerta.fuente, "tipo": alerta.tipo.value, "extra": alerta.extra,
                "areas": [dataclasses.asdict(a) for a in alerta.areas]}
    return alerta


def es_confirmada(alerta: Alerta | Mapping[str, Any]) -> bool:
    """False si la fuente la marca no confirmada (``extra["confirmado"] is
    False``, p. ej. focos FIRMS); True en el resto."""
    extra = _como_dict(alerta).get("extra") or {}
    return not (isinstance(extra, Mapping) and extra.get("confirmado") is False)


def _tipo(d: Mapping[str, Any]) -> str:
    t = d.get("tipo")
    return str(getattr(t, "value", t) or "otra")


def afectados_de_alerta(alerta: Alerta | Mapping[str, Any], puntos: Sequence[PuntoInteres],
                        cfg: ConfigRelevancia | None = None) -> list[dict]:
    """Puntos afectados por la alerta, ordenados por distancia al área.

    Cada uno: ``{"punto_id", "nombre", "distancia_km", "motivos"}``.
    ``distancia_km``: km al área (0 = dentro) o ``None`` si coincide solo por
    nombre. ``motivos``: ``"circulo"``, ``"poligono"``, ``"region"``,
    ``"comuna"``. ``alerta``: un ``Alerta`` o su dict (como lo guarda el
    almacén)."""
    cfg = cfg or ConfigRelevancia()
    if not puntos:
        return []
    d = _como_dict(alerta)
    tipo = _tipo(d)
    # Un foco satelital usa siempre el margen de foco (aunque esté confirmado:
    # su área sigue siendo la del píxel, no la del incendio oficial).
    margen = max(0.0, cfg.margen(tipo, es_confirmada(d) and not focos.es_foco(d)))
    tsunami = tipo == "tsunami"

    circulos: list[tuple[float, float, float]] = []
    poligonos: list[_Poligono] = []
    regiones: set[str] = set()
    comunas: set[str] = set()
    geo_comunas: dict[str, division.Comuna] = {}
    for area in d.get("areas") or ():
        if not isinstance(area, Mapping):
            continue
        circ = [(float(c[0]), float(c[1]), max(0.0, float(c[2] or 0))) for c in area.get("circulos") or ()
                if len(c) >= 3]
        pols = [p for p in (_Poligono.desde(x) for x in area.get("poligonos") or ()) if p]
        if circ or pols:
            circulos += circ
            poligonos += pols
        elif not tsunami:
            nombres_region = _nombres(area.get("regiones"))
            resueltas = 0
            for nombre in _nombres(area.get("comunas")):
                geo_c = _resolver_comuna(nombre, nombres_region)
                if geo_c is not None:
                    geo_comunas.setdefault(geo_c.codigo or geo_c.nombre, geo_c)
                    resueltas += 1
                else:
                    comunas.add(_clave_comuna(nombre))
            if not resueltas:   # solo regiones, o comunas sin datos: por nombre, como siempre
                regiones |= {_clave_region(r) for r in nombres_region}
    regiones.discard("")
    comunas.discard("")
    if not (circulos or poligonos or regiones or comunas or geo_comunas):
        return []

    salida: list[tuple[float, str, dict]] = []
    for p in puntos:
        if tsunami and p.etiqueta(cfg.etiqueta_costero) is False:
            continue
        mejor: float | None = None
        motivos: list[str] = []
        for lat, lng, radio in circulos:
            dist = max(0.0, distancia_km(p.lat, p.lng, lat, lng) - radio)
            if dist <= margen:
                mejor = dist if mejor is None else min(mejor, dist)
                if "circulo" not in motivos:
                    motivos.append("circulo")
        for pol in poligonos:
            dist = pol.distancia_km(p.lat, p.lng, margen)
            if dist is not None:
                mejor = dist if mejor is None else min(mejor, dist)
                if "poligono" not in motivos:
                    motivos.append("poligono")
        lugar_regiones, lugar_comunas = _lugar_del_punto(p) if (regiones or comunas or geo_comunas) else (set(), set())
        if regiones and regiones & lugar_regiones:
            motivos.append("region")
        por_comuna = bool(comunas and comunas & lugar_comunas)
        for geo_c in geo_comunas.values():
            dist = geo_c.distancia_km(p.lat, p.lng, margen)
            if dist is None and _clave_comuna(geo_c.nombre) in lugar_comunas:
                dist = geo_c.distancia_km(p.lat, p.lng)   # la etiqueta del punto la nombra
            if dist is not None:
                mejor = dist if mejor is None else min(mejor, dist)
                por_comuna = True
        if por_comuna:
            motivos.append("comuna")
        if not motivos:
            continue
        salida.append((mejor if mejor is not None else math.inf, p.nombre, {
            "punto_id": p.id,
            "nombre": p.nombre,
            "distancia_km": round(mejor, 1) if mejor is not None else None,
            "motivos": motivos,
        }))
    salida.sort(key=lambda x: (x[0], x[1]))
    return [x[2] for x in salida[:max(0, cfg.max_afectados)]]


def con_relevancia(alerta: Mapping[str, Any], puntos: Sequence[PuntoInteres],
                   cfg: ConfigRelevancia | None = None) -> dict:
    """Copia del dict de la alerta con ``afectados``, ``relevante``,
    ``confirmada`` y ``preliminar`` en el primer nivel (lo que difunden SSE,
    webhooks y la API).

    Un foco satelital (FIRMS) nunca es para notificar: lleva ``afectados``
    (sirve para el mapa) pero ``relevante=False`` y ``confirmada=False``.
    Sin confirmar, ``preliminar=True``; confirmado por un incendio oficial,
    ``preliminar=False`` y ``confirmado_por`` (el incendio oficial, que es el
    que notifica)."""
    afectados = afectados_de_alerta(alerta, puntos, cfg)
    if focos.es_foco(alerta):
        por = focos.confirmado_por(alerta)
        salida = {**alerta, "afectados": afectados, "relevante": False, "confirmada": False,
                  "preliminar": por is None}
        if por is not None:
            salida["confirmado_por"] = por
        return salida
    return {**alerta, "afectados": afectados, "relevante": bool(afectados),
            "confirmada": es_confirmada(alerta), "preliminar": False}
