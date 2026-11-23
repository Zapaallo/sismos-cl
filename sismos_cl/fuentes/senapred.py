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
4. **Canal oficial de Telegram** (``t.me/s/SenapredChile``, vista web
   pública, verificado el 23-nov-2026): sí trae las alertas operativas
   (evacuaciones, Alerta Roja/Amarilla, precauciones), en texto libre. Se
   implementa aparte, como fuente ``senapred_telegram``
   (``sismos_cl/fuentes/senapred_telegram.py``), que reutiliza ``REGIONES``,
   ``comunas_en`` y ``nivel_senapred`` de este módulo.

Por eso esta fuente (CAP) hoy devuelve 0 alertas en condiciones normales.
Si se consigue otro canal (p. ej. un feed CAP propio), basta con pasar
``url_feed``.
"""

from __future__ import annotations

import re

from sismos_cl.fuentes.cap import (
    DocumentoCap,
    EntradaFeed,
    FuenteFeedCap,
    area_a_modelo,
    cap_a_alerta,
)
from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta
from sismos_cl.texto import plano

# Apóstrofos que aparecen en "O'Higgins": ´ (U+00B4) se descompone con NFKD en
# espacio + tilde combinante, así que se reemplaza antes de normalizar.
_APOSTROFOS = str.maketrans({"´": "'", "‘": "'", "ʼ": "'", "`": "'", "’": "'"})


def _plano(texto: str | None) -> str:
    return plano(texto.translate(_APOSTROFOS) if texto else texto)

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

# "verde" es nivel volcánico de SERNAGEOMIN, a veces citado.
_RE_NIVEL = re.compile(r"alerta\s+(temprana\s+preventiva|roja|amarilla|verde)")
# Verbo que establece un nivel nuevo: "se declara Alerta Amarilla", "pasa a Alerta Roja".
_RE_DECLARA = re.compile(
    r"(?:declar|establec|mantien|manten|modific|cambi|pasa|eleva|rebaj|actualiz)\w*\s+"
    r"(?:\w+\s+){0,3}?alerta\s+(temprana\s+preventiva|roja|amarilla|verde)"
)
# Topónimos que contienen el nombre de una región sin serlo.
_FALSOS_REGION = re.compile(
    r"san\s+pedro\s+de\s+atacama|salar\s+de\s+atacama|desierto\s+de\s+atacama|"
    r"(?:villa|lago|parque|campo\s+de\s+hielo|avenida|calle)\s+o'?\s?higgins|"
    r"(?:rio|lago|puerto)\s+aysen|estrecho\s+de\s+magallanes|"
    r"(?:rio|valle|lago)\s+(?:del?\s+)?maule|rio\s+biobio|rio\s+nuble"
)
# La lista termina en fin de oración o de línea, en la región/provincia o en
# la cláusula siguiente ("comuna de Ovalle, se solicita evacuar").
_RE_COMUNAS = re.compile(
    r"comunas?\s+de\s+(.+?)(?:[.;:\n]|,\s*(?:regi[oó]n|provincia)\b|"
    r",?\s+(?:se|donde|con|para|por|ante|debido|en\s+la\s+regi[oó]n|regi[oó]n|provincia)\b|$)",
    re.I,
)


def _nivel_norm(texto: str) -> str:
    return "temprana_preventiva" if texto.startswith("temprana") else texto


def nivel_senapred(*textos: str | None) -> str | None:
    """``roja``, ``amarilla``, ``temprana_preventiva`` (o ``verde``).

    Si el texto declara un nivel nuevo ("Se cancela Alerta Roja y se declara
    Alerta Amarilla") gana el declarado; si no, el primero mencionado.
    """
    t = _plano(" ".join(x for x in textos if x))
    m = _RE_DECLARA.search(t) or _RE_NIVEL.search(t)
    return _nivel_norm(" ".join(m.group(1).split())) if m else None


def tipo_senapred(*textos: str | None) -> TipoAlerta:
    t = _plano(" ".join(x for x in textos if x))
    if "tsunami" in t or "maremoto" in t:
        return TipoAlerta.TSUNAMI
    if "evacua" in t:
        return TipoAlerta.EVACUACION
    return TipoAlerta.EMERGENCIA


# "cancela", "cancelan", "canceló", "cancelada(s)", "cancelación"...; no "se cancele" (futuro).
_RE_CANCELA = re.compile(r"\bcancel(?:a\w*|o)\b|\bdej(?:a|an|o|aron|ad[oa]s?)\s+sin\s+efecto\b")


def es_cancelacion(*textos: str | None) -> bool:
    """El texto cancela sin declarar a la vez otro nivel (una rebaja de Roja
    a Amarilla es una actualización, no una cancelación)."""
    t = _plano(" ".join(x for x in textos if x))
    if not _RE_CANCELA.search(t):
        return False
    return not _RE_DECLARA.search(t)


def es_rebaja(*textos: str | None) -> bool:
    """Cancela un nivel y declara otro a la vez ("Se cancela Alerta Roja y se
    declara Alerta Amarilla"): es una actualización de la alerta anterior."""
    t = _plano(" ".join(x for x in textos if x))
    return bool(_RE_CANCELA.search(t) and _RE_DECLARA.search(t))


def regiones_en(texto: str | None) -> tuple[str, ...]:
    t = _FALSOS_REGION.sub(" ", _plano(texto))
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
        for c in re.split(r",|\s+y\s+|\s+e\s+", m.group(1), flags=re.I):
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
    titular = info.titular if info else None
    estado = None
    if doc.tipo_mensaje.lower() != "cancel" and es_cancelacion(titular, info.evento if info else None):
        estado = EstadoAlerta.CANCELADA
    elif doc.tipo_mensaje.lower() == "alert" and _RE_CANCELA.search(_plano(titular)) \
            and _RE_DECLARA.search(_plano(titular)):
        # "Se cancela Alerta Roja y se declara Alerta Amarilla" llegando como Alert.
        estado = EstadoAlerta.ACTUALIZACION
    areas = []
    for a in doc.areas():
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
    atribucion = ATRIBUCION
    intervalo_s = 120.0
    url_feed = URL_ALERT_HUB
    remitentes = ("senapred", "onemi", "servicio nacional de prevencion", "servicio nacional de prevención")

    def convertir(self, doc: DocumentoCap, entrada: EntradaFeed) -> Alerta | None:
        return convertir_cap(doc, entrada)
