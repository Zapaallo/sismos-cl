"""Fuente PTWC: boletines de tsunami del Pacific Tsunami Warning Center (NOAA).

Canal (verificado en vivo, nov. 2026):

- Atom ``https://www.tsunami.gov/events/xml/PHEBAtom.xml``. Trae **solo el
  último boletín** emitido por PTWC (cualquier producto: Pacífico, Hawái,
  Caribe). Cada entrada enlaza:
  - el CAP 1.2 del boletín (``.../PHEBCAP.xml``, ``rel="related"``,
    ``type="application/cap+xml"``),
  - el texto del boletín (``.../WEPA40.txt``),
  - y el CAP, a su vez, un JSON del evento (``.../PHEB.json``) con la lista
    de países/zonas y su categoría de amenaza.

El producto se reconoce por el código WMO en la ruta: ``WEPA40`` (mensaje de
amenaza para el Pacífico, el que concierne a Chile), ``WEPA42`` (información
para el Pacífico), ``WEHW4x`` (Hawái), ``WECA4x``/``WEGM4x`` (Caribe/Golfo).
Por omisión solo se conservan los ``WEPA``.

**Importante:** PTWC emite para las autoridades nacionales; en Chile la
autoridad es el SHOA (amenaza) y SENAPRED (evacuación). Un mensaje PTWC no
equivale a una alerta chilena: es un antecedente temprano.

Como el feed solo trae el último boletín, ``desde`` no permite ponerse al día;
el ciclo de vida queda en ``referencias`` (cada actualización cita a las
anteriores).
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime

from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.fuentes.cap import DocumentoCap, EntradaFeed, area_a_modelo, cap_a_alerta, leer_cap, leer_feed
from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta
from sismos_cl.transporte import CacheCondicional, Cliente, ClienteHttp

logger = logging.getLogger(__name__)

FUENTE = "ptwc"
ATRIBUCION = "NOAA/NWS Pacific Tsunami Warning Center (tsunami.gov)"
URL_FEED = "https://www.tsunami.gov/events/xml/PHEBAtom.xml"
# Centro de Alaska (NTWC). Cubre costa oeste de EE. UU./Canadá; no Chile.
URL_FEED_NTWC = "https://www.tsunami.gov/events/xml/PAAQAtom.xml"

# Niveles normalizados (de mayor a menor gravedad).
NIVELES = ("warning", "threat", "advisory", "watch", "information", "cancelacion")

# Caja amplia del Pacífico sudeste frente a Chile, incluye Rapa Nui y
# Juan Fernández. Solo para marcar "epicentro cercano a Chile".
CAJA_CHILE = (-60.0, -17.0, -115.0, -65.0)   # lat_min, lat_max, lng_min, lng_max

_RE_PRODUCTO = re.compile(r"/(W[A-Z]{3}\d{2})/", re.I)
_RE_CATEGORIA = re.compile(r"Category:\s*([A-Za-z][A-Za-z \-]*?)\s*(?:Bulletin|$)", re.I)


def producto_de_url(url: str | None) -> str | None:
    """Código WMO del producto (``WEPA40``...) a partir de la ruta del evento."""
    if not url:
        return None
    m = _RE_PRODUCTO.search(url)
    return m.group(1).upper() if m else None


def nivel_ptwc(*textos: str | None) -> str | None:
    """Nivel a partir del evento CAP, la categoría del Atom o el titular.

    PTWC usa en el CAP ``Tsunami Warning/Advisory/Watch/Information``,
    ``Tsunami Potential Threat`` y, ya con pronóstico, ``Tsunami 0.3-1
    meters``, ``Tsunami 1-3 meters``, ``Tsunami Greater Than 3 meters``.
    """
    t = " ".join(x for x in textos if x).lower()
    if not t:
        return None
    if "cancel" in t:
        return "cancelacion"
    if "warning" in t:
        return "warning"
    if "threat" in t or "meters" in t or "metros" in t:
        if "no tsunami threat" in t and "potential" not in t:
            return "information"
        return "threat"
    if "advisory" in t:
        return "advisory"
    if "watch" in t:
        return "watch"
    if "information" in t or "statement" in t:
        return "information"
    return None


def es_final(*textos: str | None) -> bool:
    """``...PTWC FINAL TSUNAMI THREAT MESSAGE...`` o cancelaciones explícitas."""
    t = " ".join(x for x in textos if x).upper()
    return bool(re.search(r"\bFINAL\b", t)) or "CANCELLATION" in t or "CANCELED" in t or "CANCELLED" in t


def zonas_desde_json(datos: bytes | str) -> list[tuple[str, str]]:
    """``PHEB.json`` -> [(zona, categoría)], p. ej. ``("Chile", "Threat 1-3m")``.

    El JSON de PTWC no tiene esquema publicado; se lee de forma defensiva y
    cualquier forma inesperada devuelve lista vacía.
    """
    try:
        d = json.loads(datos)
    except (ValueError, TypeError):
        return []
    zonas: list[tuple[str, str]] = []
    try:
        listas = (d.get("alerts") or {}).get("areaList") or []
    except AttributeError:
        return []
    for grupo in listas:
        for z in grupo if isinstance(grupo, list) else [grupo]:
            if isinstance(z, dict) and z.get("zone"):
                zonas.append((str(z["zone"]).strip(), str(z.get("category") or "").strip()))
    return zonas


def titular_json(datos: bytes | str) -> str | None:
    try:
        d = json.loads(datos)
        for s in d.get("segments") or []:
            h = s.get("headline")
            if h:
                return re.sub(r"&lt;!\[CDATA\[|\]\]&gt;", "", h).strip() or None
    except (ValueError, TypeError, AttributeError):
        pass
    return None


def epicentro(doc: DocumentoCap | None) -> tuple[float, float] | None:
    info = doc.info() if doc else None
    if not info:
        return None
    valor = info.parametros.get("EventLatLon", "")
    try:
        lat, lng = valor.split()[0].split(",")[:2]
        return float(lat), float(lng)
    except (ValueError, IndexError):
        return None


def afecta_chile(alerta: Alerta) -> bool:
    """Heurística: Chile (o Rapa Nui / Juan Fernández) aparece entre las zonas
    o en el texto, o el epicentro cae en el Pacífico sudeste."""
    textos = [alerta.titulo, alerta.descripcion or ""]
    for a in alerta.areas:
        textos.append(a.descripcion or "")
        textos.extend(a.regiones)
    textos.append(alerta.extra.get("boletin_resumen") or "")
    t = " ".join(textos).upper()
    if "CHILE" in t or "EASTER ISLAND" in t or "JUAN FERNANDEZ" in t or "RAPA NUI" in t:
        return True
    epi = alerta.extra.get("epicentro")
    if epi:
        lat, lng = epi
        la0, la1, lo0, lo1 = CAJA_CHILE
        return la0 <= lat <= la1 and lo0 <= lng <= lo1
    return False


def _categoria_atom(entrada: EntradaFeed | None) -> str | None:
    if not entrada or not entrada.resumen:
        return None
    m = _RE_CATEGORIA.search(entrada.resumen)
    return m.group(1).strip() if m else None


def _enlace(entrada: EntradaFeed, rel_o_titulo: str) -> str | None:
    for r, _t, h in entrada.enlaces:
        if r.lower() == rel_o_titulo.lower() and h:
            return h
    return None


def construir_alerta(
    entrada: EntradaFeed,
    doc: DocumentoCap | None,
    zonas: list[tuple[str, str]] | None = None,
    titular_extra: str | None = None,
    boletin: str | None = None,
) -> Alerta:
    """Combina la entrada Atom, el CAP (si se pudo leer), las zonas del JSON
    y, si hizo falta, el texto del boletín."""
    producto = producto_de_url(entrada.enlace_cap) or producto_de_url(_enlace(entrada, "Bulletin"))
    categoria = _categoria_atom(entrada)
    info = doc.info() if doc else None
    cabecera_boletin = None
    if boletin:
        m = re.search(r"\.\.\.(.+?)\.\.\.", boletin)
        cabecera_boletin = m.group(1).strip() if m else None

    nivel = nivel_ptwc(info.evento if info else None, categoria) or nivel_ptwc(
        titular_extra, cabecera_boletin, entrada.titulo
    )
    final = es_final(titular_extra, cabecera_boletin, info.titular if info else None, entrada.titulo)

    areas: list[Area] = []
    if info:
        areas.extend(area_a_modelo(a) for a in info.areas if (a.descripcion or "").strip(" .,and") or a.circulos)
    for zona, cat in zonas or []:
        areas.append(Area(descripcion=f"{zona}: {cat}" if cat else zona, regiones=(zona,)))

    extra = {
        "producto": producto,
        "categoria_atom": categoria,
        "final": final,
        "epicentro": epicentro(doc),
        "zonas": [list(z) for z in zonas or []],
        "boletin_url": _enlace(entrada, "Bulletin"),
        "atom_id": entrada.id,
    }
    if info:
        extra["magnitud"] = info.parametros.get("EventPreliminaryMagnitude")
        extra["lugar"] = info.parametros.get("EventLocationName")
        extra["hora_sismo"] = info.parametros.get("EventOriginTime")
    if boletin:
        extra["boletin_resumen"] = cabecera_boletin

    estado = None
    if final:
        estado = EstadoAlerta.CANCELADA
        extra["nivel_previo"] = nivel
        nivel = "cancelacion"

    titulo_base = (info.titular if info and info.titular else None) or cabecera_boletin or entrada.titulo
    lugar = (info.parametros.get("EventLocationName") if info else None) or entrada.titulo
    titulo = titulo_base if not lugar or lugar in titulo_base else f"{titulo_base} - {lugar}"
    if final and "FINAL" not in titulo.upper():
        titulo = f"FINAL {titulo}"

    if doc is not None:
        return cap_a_alerta(
            doc, FUENTE, TipoAlerta.TSUNAMI, nivel=nivel, areas=tuple(areas), estado=estado,
            titulo=titulo, url=_enlace(entrada, "Bulletin") or (info.web if info else None), extra=extra,
        )
    # Sin CAP: alerta mínima desde el Atom.
    if entrada.publicada is None:
        raise FuenteNoDisponible("entrada Atom de PTWC sin fecha y sin CAP")
    return Alerta(
        fuente=FUENTE,
        identificador=entrada.id,
        tipo=TipoAlerta.TSUNAMI,
        estado=estado or EstadoAlerta.VIGENTE,
        titulo=titulo,
        emitida=entrada.publicada,
        nivel=nivel,
        descripcion=entrada.resumen,
        areas=tuple(areas),
        url=_enlace(entrada, "Bulletin"),
        extra=extra,
    )


class FuentePtwc(Fuente):
    """Lee el Atom de PTWC y, por cada boletín nuevo, su CAP (y el JSON de
    zonas para productos del Pacífico). Los boletines ya procesados se
    recuerdan por URL para no volver a pedirlos."""

    nombre = FUENTE
    intervalo_s = 60.0

    def __init__(
        self,
        cliente: Cliente | None = None,
        feeds: tuple[str, ...] = (URL_FEED,),
        productos: tuple[str, ...] | None = ("WEPA",),
        solo_chile: bool = False,
        leer_zonas: bool = True,
    ):
        self.cliente = cliente or ClienteHttp()
        self.feeds = feeds
        self.productos = productos
        self.solo_chile = solo_chile
        self.leer_zonas = leer_zonas
        self._cache = CacheCondicional()
        self._procesadas: dict[str, Alerta] = {}

    def _get(self, url: str) -> bytes | None:
        r = self.cliente.get(url)
        if r.estado != 200:
            logger.warning("PTWC: %s respondió %s", url, r.estado)
            return None
        return r.cuerpo

    def _procesar(self, entrada: EntradaFeed) -> Alerta:
        clave = entrada.enlace_cap or entrada.id
        if clave in self._procesadas:
            return self._procesadas[clave]
        doc = None
        if entrada.enlace_cap:
            cuerpo = self._get(entrada.enlace_cap)
            if cuerpo:
                try:
                    doc = leer_cap(cuerpo)
                except FuenteNoDisponible as e:
                    logger.warning("PTWC: CAP ilegible %s: %s", entrada.enlace_cap, e)
        info = doc.info() if doc else None
        zonas: list[tuple[str, str]] = []
        titular = None
        producto = producto_de_url(entrada.enlace_cap) or ""
        if info and self.leer_zonas and producto.startswith("WEPA"):
            url_json = next((u for d, u in info.recursos if u.endswith(".json")), None)
            if url_json:
                cuerpo = self._get(url_json.replace("http://", "https://", 1))
                if cuerpo:
                    zonas = zonas_desde_json(cuerpo)
                    titular = titular_json(cuerpo)
        boletin = None
        if info is None:
            # CAP sin <info> (pasa en mensajes finales) o sin CAP: el texto
            # del boletín dice si es FINAL.
            url_b = _enlace(entrada, "Bulletin")
            if url_b:
                cuerpo = self._get(url_b)
                boletin = cuerpo.decode("utf-8", "replace")[:4000] if cuerpo else None
        alerta = construir_alerta(entrada, doc, zonas, titular, boletin)
        if doc is not None:   # solo se memoriza si se leyó el CAP
            self._procesadas[clave] = alerta
        return alerta

    def _filtrar(self, alerta: Alerta) -> bool:
        producto = alerta.extra.get("producto") or ""
        if self.productos and not any(producto.startswith(p) for p in self.productos):
            return False
        alerta.extra["afecta_chile"] = afecta_chile(alerta)
        return not self.solo_chile or alerta.extra["afecta_chile"]

    def consultar(self, desde: datetime | None = None) -> Resultado:
        alertas: list[Alerta] = []
        errores: list[str] = []
        sin_cambios = True
        for url in self.feeds:
            try:
                r = self.cliente.get(url, self._cache.cabeceras(url))
                if r.estado == 304 and self._cache.tiene(url):
                    entradas = self._cache.valor(url)
                elif r.estado == 200:
                    entradas = leer_feed(r.cuerpo)
                    self._cache.guardar(url, r, entradas)
                    sin_cambios = False
                else:
                    raise FuenteNoDisponible(f"{url} respondió {r.estado}")
                for e in entradas:
                    try:
                        a = self._procesar(e)
                    except FuenteNoDisponible as ex:
                        logger.warning("PTWC: entrada %s descartada: %s", e.id, ex)
                        continue
                    if self._filtrar(a):
                        alertas.append(a)
            except FuenteNoDisponible as e:
                errores.append(str(e))
        if errores and len(errores) == len(self.feeds):
            raise FuenteNoDisponible("; ".join(errores))
        for e in errores:
            logger.warning("PTWC: %s", e)
        # Ante 304 se devuelven igual las alertas vigentes del feed (el motor
        # deduplica); ``sin_cambios`` solo avisa que no hubo contenido nuevo.
        return Resultado(alertas=alertas, sin_cambios=sin_cambios)
