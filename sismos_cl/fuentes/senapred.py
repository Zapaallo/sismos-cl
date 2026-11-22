"""Fuente SENAPRED (Servicio Nacional de Prevención y Respuesta ante Desastres).

Estado de los canales (revisado en vivo, 22-nov-2026; detalle en
docs/FUENTES_ALERTAS.md):

1. **CAP vía WMO Alert Hub** (``cl-senapred-es``):
   ``https://cap-sources.s3.amazonaws.com/cl-senapred-es/rss.xml``.
   El feed existe y responde, pero hoy solo contiene mensajes de ejemplo
   ajenos a Chile (inundación en Ruanda, Monte St. Helens...) con fecha de
   2011-2015 y ``lastBuildDate`` de 2018. La autoridad tampoco figura en el
   índice ``alert-hub-sources.s3.amazonaws.com/json``. Es el canal correcto
   si SENAPRED empieza a publicar, así que se implementa; para no tomar el
   contenido de ejemplo como real, se exige que el CAP venga de SENAPRED
   (``remitentes``) y se ignoran entradas antiguas.
2. **senapred.cl/alertas**: aplicación React sin contenido en el HTML; los
   datos vienen de una API GraphQL privada (AWS AppSync, autenticación
   IAM/Cognito). No es un canal público documentado: no se usa sin
   autorización expresa de SENAPRED.
3. **WordPress de senapred.cl**: ``/wp-json/`` y ``/feed/`` están
   desactivados (devuelven la portada); no hay alertas en el HTML.

Por eso esta fuente hoy devuelve 0 alertas en condiciones normales. Si se
consigue otro canal (p. ej. un feed CAP propio), basta con pasar
``url_feed``.
"""

from __future__ import annotations

import re
import unicodedata

from sismos_cl.fuentes.cap import (
    DocumentoCap,
    EntradaFeed,
    FuenteFeedCap,
    area_a_modelo,
    cap_a_alerta,
)
from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta

FUENTE = "senapred"
ATRIBUCION = "SENAPRED - Servicio Nacional de Prevención y Respuesta ante Desastres"
URL_ALERT_HUB = "https://cap-sources.s3.amazonaws.com/cl-senapred-es/rss.xml"

# Nombre canónico de cada región y variantes con que aparece en los textos
# (ya sin tildes y en minúsculas).
REGIONES: dict[str, tuple[str, ...]] = {
    "Arica y Parinacota": ("arica y parinacota", "arica"),
    "Tarapacá": ("tarapaca",),
    "Antofagasta": ("antofagasta",),
    "Atacama": ("atacama",),
    "Coquimbo": ("coquimbo",),
    "Valparaíso": ("valparaiso",),
    "Metropolitana": ("metropolitana", "region metropolitana", "santiago"),
    "O'Higgins": ("o'higgins", "ohiggins", "libertador general bernardo"),
    "Maule": ("maule",),
    "Ñuble": ("nuble",),
    "Biobío": ("biobio", "bio bio", "bio-bio"),
    "La Araucanía": ("araucania",),
    "Los Ríos": ("los rios",),
    "Los Lagos": ("los lagos",),
    "Aysén": ("aysen", "aisen"),
    "Magallanes": ("magallanes",),
}

_NIVELES = (
    ("temprana_preventiva", re.compile(r"alerta\s+temprana\s+preventiva")),
    ("roja", re.compile(r"alerta\s+roja")),
    ("amarilla", re.compile(r"alerta\s+amarilla")),
    ("verde", re.compile(r"alerta\s+verde")),   # nivel volcánico de SERNAGEOMIN, a veces citado
)
_RE_COMUNAS = re.compile(
    r"comunas?\s+de\s+(.+?)(?:[.;:]|\s+(?:por|ante|debido|en\s+la\s+region|region|provincia)\b|$)",
    re.I,
)


def _plano(texto: str | None) -> str:
    if not texto:
        return ""
    t = unicodedata.normalize("NFKD", texto)
    t = "".join(c for c in t if not unicodedata.combining(c))
    return " ".join(t.lower().replace("’", "'").split())


def nivel_senapred(*textos: str | None) -> str | None:
    """``roja``, ``amarilla``, ``temprana_preventiva`` (o ``verde``)."""
    t = _plano(" ".join(x for x in textos if x))
    for nombre, patron in _NIVELES:
        if patron.search(t):
            return nombre
    return None


def tipo_senapred(*textos: str | None) -> TipoAlerta:
    t = _plano(" ".join(x for x in textos if x))
    if "tsunami" in t or "maremoto" in t:
        return TipoAlerta.TSUNAMI
    if "evacua" in t:
        return TipoAlerta.EVACUACION
    return TipoAlerta.EMERGENCIA


def es_cancelacion(*textos: str | None) -> bool:
    t = _plano(" ".join(x for x in textos if x))
    return bool(re.search(r"\bcancela(cion|da|do|r)?\b|\bse\s+cancela\b|\bdeja\s+sin\s+efecto\b", t))


def regiones_en(texto: str | None) -> tuple[str, ...]:
    t = _plano(texto)
    encontradas = []
    for nombre, variantes in REGIONES.items():
        for v in variantes:
            # "santiago" y "arica" solo cuentan como región si van precedidos de "region".
            if v in ("santiago", "arica"):
                if re.search(rf"region\s+(de\s+|del\s+)?{v}\b", t):
                    encontradas.append(nombre)
                    break
                continue
            if re.search(rf"\b{re.escape(v)}\b", t):
                encontradas.append(nombre)
                break
    return tuple(encontradas)


def comunas_en(texto: str | None) -> tuple[str, ...]:
    """Lista tras "comuna(s) de ...": "comunas de Ercilla, Collipulli y Angol"."""
    if not texto:
        return ()
    comunas: list[str] = []
    for m in _RE_COMUNAS.finditer(texto):
        for c in re.split(r",|\s+y\s+|\s+e\s+", m.group(1)):
            c = c.strip(" .")
            if c and len(c) <= 40 and c not in comunas:
                comunas.append(c)
    return tuple(comunas)


def _geocodigos(area, claves: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(v for (n, v) in area.geocodigos if v and any(k in _plano(n) for k in claves))


def convertir_cap(doc: DocumentoCap, entrada: EntradaFeed | None = None) -> Alerta:
    """CAP de SENAPRED -> ``Alerta``. Público para poder probarlo aislado."""
    info = doc.info()
    textos = [entrada.titulo if entrada else None]
    if info:
        textos += [info.evento, info.titular, info.descripcion]
    nivel = nivel_senapred(*textos)
    tipo = tipo_senapred(*textos)
    estado = None
    if doc.tipo_mensaje.lower() != "cancel" and es_cancelacion(info.titular if info else None,
                                                               info.evento if info else None):
        estado = EstadoAlerta.CANCELADA
    areas = []
    for a in info.areas if info else ():
        regiones = _geocodigos(a, ("region",)) or regiones_en(a.descripcion)
        comunas = _geocodigos(a, ("comuna",)) or comunas_en(a.descripcion)
        areas.append(area_a_modelo(a, regiones=regiones, comunas=comunas))
    if not areas and info:
        # Sin <area> útil: se intenta con el texto.
        texto = " ".join(t for t in (info.titular, info.descripcion) if t)
        regiones, comunas = regiones_en(texto), comunas_en(texto)
        if regiones or comunas:
            areas.append(Area(descripcion=None, regiones=regiones, comunas=comunas))
    return cap_a_alerta(
        doc, FUENTE, tipo, nivel=nivel, areas=tuple(areas), estado=estado,
        url=(info.web if info and info.web else None) or (entrada.enlace_cap if entrada else None),
        extra={"categoria_feed": entrada.categoria if entrada else None},
    )


class FuenteSenapred(FuenteFeedCap):
    nombre = FUENTE
    intervalo_s = 120.0
    url_feed = URL_ALERT_HUB
    remitentes = ("senapred", "onemi", "servicio nacional de prevencion", "servicio nacional de prevención")

    def convertir(self, doc: DocumentoCap, entrada: EntradaFeed) -> Alerta | None:
        return convertir_cap(doc, entrada)
