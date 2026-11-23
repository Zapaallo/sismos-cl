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
anteriores). Si entre dos consultas se salta un boletín de un evento ya
visto, se reconstruye su URL (patrón estable de tsunami.gov) y se pide. No
se rellenan los boletines de un evento que se ve por primera vez, ni el último
de una serie si nunca llega uno posterior.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone

from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.fuentes.cap import (
    DocumentoCap,
    Enlace,
    EntradaFeed,
    area_a_modelo,
    cap_a_alerta,
    leer_cap,
    leer_feed,
)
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

_RE_RUTA = re.compile(
    r"/events/(?P<centro>P[A-Z]{3})/(?P<fecha>\d{4}/\d{2}/\d{2})/(?P<evento>[^/]+)/(?P<n>\d+)/(?P<producto>W[A-Z]{3}\d{2})/",
    re.I,
)
_RE_PRODUCTO = re.compile(r"/(W[A-Z]{3}\d{2})/", re.I)
_RE_CATEGORIA = re.compile(r"Category:\s*([A-Za-z][A-Za-z \-]*?)\s*(?:Bulletin|$)", re.I)
# Frases negadas: "no tsunami threat", "no warning, watch or advisory is in effect".
_RE_NEGACION = re.compile(
    r"\b(?:no|not|without)\s+(?:a\s+)?(?:tsunami\s+)?(?:warning|watch|advisory|threat)s?"
    r"(?:\s*,?\s*(?:or|and)?\s*(?:warning|watch|advisory|threat)s?)*",
    re.I,
)


def producto_de_url(url: str | None) -> str | None:
    """Código WMO del producto (``WEPA40``...) a partir de la ruta del evento."""
    if not url:
        return None
    m = _RE_PRODUCTO.search(url)
    return m.group(1).upper() if m else None


def ruta_evento(url: str | None) -> dict[str, str] | None:
    """``.../events/PHEB/2026/07/17/26198000/3/WEPA40/...`` -> sus partes."""
    if not url:
        return None
    m = _RE_RUTA.search(url)
    if not m:
        return None
    d = m.groupdict()
    d["producto"] = d["producto"].upper()
    d["base"] = url[: m.start()] + "/events/"
    return d


def id_canonico(url: str | None) -> str | None:
    """Identificador CAP que PTWC usa para ese boletín (``PHEB-3-26198000``),
    derivado de la ruta. Sirve cuando el CAP no se pudo leer, para no romper
    la cadena de ``references``."""
    r = ruta_evento(url)
    return f"{r['centro'].upper()}-{r['n']}-{r['evento']}" if r else None


def url_boletin(ruta: dict[str, str], n: int, archivo: str) -> str:
    return (f"{ruta['base']}{ruta['centro']}/{ruta['fecha']}/{ruta['evento']}/{n}/"
            f"{ruta['producto']}/{archivo}")


def nivel_ptwc(*textos: str | None) -> str | None:
    """Nivel a partir del evento CAP, la categoría del Atom o el titular.

    PTWC usa en el CAP ``Tsunami Warning/Advisory/Watch/Information``,
    ``Tsunami Potential Threat`` y, ya con pronóstico, ``Tsunami 0.3-1
    meters``, ``Tsunami 1-3 meters``, ``Tsunami Greater Than 3 meters``.
    Se ignoran el nombre del organismo ("Warning Center") y las negaciones
    ("no tsunami threat", "no warning, watch or advisory").
    """
    t = " ".join(x for x in textos if x).lower()
    if not t.strip():
        return None
    t = re.sub(r"warning\s+cent(?:er|re)", " ", t)
    negado = bool(_RE_NEGACION.search(t))
    t = _RE_NEGACION.sub(" ", t)
    if "cancel" in t:
        return "cancelacion"
    if re.search(r"\bwarning\b", t):
        return "warning"
    if "threat" in t or "meters" in t or "metros" in t:
        return "threat"
    if re.search(r"\badvisory\b", t):
        return "advisory"
    if re.search(r"\bwatch\b", t):
        return "watch"
    if negado or "information" in t or "statement" in t:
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
    o en el texto (incluido el boletín), o el epicentro cae en el Pacífico
    sudeste."""
    textos = [alerta.titulo, alerta.descripcion or ""]
    for a in alerta.areas:
        textos.append(a.descripcion or "")
        textos.extend(a.regiones)
    textos.append(alerta.extra.get("boletin_texto") or "")
    textos.append(alerta.extra.get("resumen_atom") or "")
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
    if not entrada:
        return None
    if entrada.categoria:
        return entrada.categoria
    if not entrada.resumen:
        return None
    m = _RE_CATEGORIA.search(entrada.resumen)
    return m.group(1).strip() if m else None


def construir_alerta(
    entrada: EntradaFeed,
    doc: DocumentoCap | None,
    zonas: list[tuple[str, str]] | None = None,
    titular_extra: str | None = None,
    boletin: str | None = None,
) -> Alerta:
    """Combina la entrada Atom, el CAP (si se pudo leer), las zonas del JSON
    y, si hizo falta, el texto del boletín."""
    url_b = entrada.enlace("Bulletin")
    ruta = ruta_evento(entrada.enlace_cap) or ruta_evento(url_b)
    producto = ruta["producto"] if ruta else (producto_de_url(entrada.enlace_cap) or producto_de_url(url_b))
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
    if doc:
        areas.extend(area_a_modelo(a) for a in doc.areas() if (a.descripcion or "").strip(" .,and") or a.circulos)
    for zona, cat in zonas or []:
        areas.append(Area(descripcion=f"{zona}: {cat}" if cat else zona, regiones=(zona,)))

    incidente = (ruta["evento"] if ruta else None) or (doc.incidentes[0] if doc and doc.incidentes else None)
    extra = {
        "producto": producto,
        "categoria_atom": categoria,
        "final": final,
        "epicentro": epicentro(doc) or entrada.punto,
        "zonas": [list(z) for z in zonas or []],
        "boletin_url": url_b,
        "atom_id": entrada.id,
        "incidente": incidente,
        "numero": int(ruta["n"]) if ruta else None,
        "resumen_atom": entrada.resumen,
    }
    if info:
        extra["magnitud"] = info.parametros.get("EventPreliminaryMagnitude")
        extra["lugar"] = info.parametros.get("EventLocationName")
        extra["hora_sismo"] = info.parametros.get("EventOriginTime")
    if boletin:
        extra["boletin_resumen"] = cabecera_boletin
        extra["boletin_texto"] = boletin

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
            titulo=titulo, url=url_b or (info.web if info else None), extra=extra,
        )
    # Sin CAP: alerta mínima desde el Atom, con el mismo identificador que
    # tendría el CAP y las referencias que PTWC habría puesto (1..n-1).
    if entrada.publicada is None:
        raise FuenteNoDisponible("entrada Atom de PTWC sin fecha y sin CAP")
    identificador = id_canonico(entrada.enlace_cap) or id_canonico(url_b) or entrada.id
    referencias: tuple[str, ...] = ()
    if ruta and int(ruta["n"]) > 1:
        referencias = tuple(f"{ruta['centro'].upper()}-{k}-{ruta['evento']}" for k in range(1, int(ruta["n"])))
    if estado is None:
        estado = EstadoAlerta.ACTUALIZACION if referencias else EstadoAlerta.VIGENTE
    extra["sin_cap"] = True
    return Alerta(
        fuente=FUENTE,
        identificador=identificador,
        tipo=TipoAlerta.TSUNAMI,
        estado=estado,
        titulo=titulo,
        emitida=entrada.publicada,
        nivel=nivel,
        descripcion=entrada.resumen,
        areas=tuple(areas),
        referencias=referencias,
        url=url_b,
        extra=extra,
    )


class FuentePtwc(Fuente):
    """Lee el Atom de PTWC y, por cada boletín nuevo, su CAP (y el JSON de
    zonas para productos del Pacífico). Los boletines procesados por completo
    se recuerdan por URL para no volver a pedirlos.

    - Si falta un boletín intermedio de un evento ya visto (el Atom solo trae
      el último y otro producto pudo taparlo), se reconstruye su URL y se
      pide (hasta ``max_recuperar``).
    - Con ``solo_chile=True``, una vez que un evento afectó a Chile, todas sus
      actualizaciones y cancelaciones pasan el filtro.
    """

    nombre = FUENTE
    atribucion = ATRIBUCION
    intervalo_s = 60.0

    def __init__(
        self,
        cliente: Cliente | None = None,
        feeds: tuple[str, ...] = (URL_FEED,),
        productos: tuple[str, ...] | None = ("WEPA",),
        solo_chile: bool = False,
        leer_zonas: bool = True,
        max_recuperar: int = 3,
    ):
        self.cliente = cliente or ClienteHttp()
        self.feeds = feeds
        self.productos = productos
        self.solo_chile = solo_chile
        self.leer_zonas = leer_zonas
        self.max_recuperar = max_recuperar
        self._cache = CacheCondicional()
        self._procesadas: dict[str, Alerta] = {}
        self._vistos: dict[tuple[str, str], set[int]] = {}   # (incidente, producto) -> números vistos
        self._incidentes_chile: set[str] = set()
        self._ids_chile: set[str] = set()

    def _get(self, url: str) -> bytes | None:
        try:
            r = self.cliente.get(url)
        except FuenteNoDisponible as e:
            logger.warning("PTWC: sin conexión con %s: %s", url, e)
            return None
        if r.estado != 200:
            logger.warning("PTWC: %s respondió %s", url, r.estado)
            return None
        return r.cuerpo

    def _procesar(self, entrada: EntradaFeed) -> tuple[Alerta, bool]:
        """Devuelve (alerta, nueva)."""
        clave = entrada.enlace_cap or entrada.id
        if clave in self._procesadas:
            return self._procesadas[clave], False
        completo = True
        doc = None
        if entrada.enlace_cap:
            cuerpo = self._get(entrada.enlace_cap)
            if cuerpo:
                try:
                    doc = leer_cap(cuerpo, zona=timezone.utc)
                except FuenteNoDisponible as e:
                    logger.warning("PTWC: CAP ilegible %s: %s", entrada.enlace_cap, e)
        if doc is None:
            completo = False
        info = doc.info() if doc else None
        zonas: list[tuple[str, str]] = []
        titular = None
        producto = producto_de_url(entrada.enlace_cap) or ""
        if info and self.leer_zonas and producto.startswith("WEPA"):
            url_json = next((u for _d, u in info.recursos if u.endswith(".json")), None)
            if url_json:
                cuerpo = self._get(url_json.replace("http://", "https://", 1))
                if cuerpo:
                    zonas = zonas_desde_json(cuerpo)
                    titular = titular_json(cuerpo)
                else:
                    completo = False
        boletin = None
        if info is None:
            # CAP sin <info> (pasa en mensajes finales) o sin CAP: el texto
            # del boletín dice si es FINAL.
            url_b = entrada.enlace("Bulletin")
            if url_b:
                cuerpo = self._get(url_b)
                if cuerpo:
                    boletin = cuerpo.decode("utf-8", "replace")[:8000]
                else:
                    completo = False
        alerta = construir_alerta(entrada, doc, zonas, titular, boletin)
        if completo:   # si faltó algo, se reintenta en la próxima consulta
            self._procesadas[clave] = alerta
        return alerta, True

    def _recuperar_previos(self, entrada: EntradaFeed) -> list[EntradaFeed]:
        """Entradas sintéticas para los boletines intermedios que faltan de un
        evento ya visto en este proceso."""
        ruta = ruta_evento(entrada.enlace_cap)
        if not ruta or self.max_recuperar <= 0:
            return []
        n = int(ruta["n"])
        vistos = self._vistos.setdefault((ruta["evento"], ruta["producto"]), set())
        if not vistos:          # primer boletín que vemos del evento: no se rellena hacia atrás
            vistos.add(n)
            return []
        faltan = [k for k in range(max(vistos) + 1, n) if k not in vistos][-self.max_recuperar:]
        vistos.add(n)
        previas = []
        for k in faltan:
            cap = url_boletin(ruta, k, f"{ruta['centro']}CAP.xml")
            txt = url_boletin(ruta, k, f"{ruta['producto']}.txt")
            previas.append(EntradaFeed(
                id=f"{entrada.id}#recuperado-{k}", titulo=entrada.titulo, enlace_cap=cap,
                enlaces=(Enlace("related", "CapXML document", "application/cap+xml", cap),
                         Enlace("alternate", "Bulletin", "application/xml", txt)),
                publicada=None, categoria=None, resumen=None, punto=entrada.punto,
            ))
            vistos.add(k)
        return previas

    def _filtrar(self, alerta: Alerta) -> bool:
        producto = alerta.extra.get("producto") or ""
        if self.productos and not any(producto.startswith(p) for p in self.productos):
            return False
        incidente = alerta.extra.get("incidente")
        previo = (incidente in self._incidentes_chile) or bool(set(alerta.referencias) & self._ids_chile)
        afecta = previo or afecta_chile(alerta)
        alerta.extra["afecta_chile"] = afecta
        if afecta:
            if incidente:
                self._incidentes_chile.add(incidente)
            self._ids_chile.add(alerta.identificador)
        return not self.solo_chile or afecta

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
                    entradas = leer_feed(r.cuerpo, zona=timezone.utc)
                    self._cache.guardar(url, r, entradas)
                    sin_cambios = False
                else:
                    raise FuenteNoDisponible(f"{url} respondió {r.estado}")
            except FuenteNoDisponible as e:
                errores.append(str(e))
                continue
            for e in entradas:
                pendientes = [*self._recuperar_previos(e), e] if self._es_nueva(e) else [e]
                for p in pendientes:
                    try:
                        a, nueva = self._procesar(p)
                    except FuenteNoDisponible as ex:
                        logger.warning("PTWC: entrada %s descartada: %s", p.id, ex)
                        continue
                    if self._filtrar(a):
                        alertas.append(a)
                        if nueva:
                            sin_cambios = False
        if errores and len(errores) == len(self.feeds):
            raise FuenteNoDisponible("; ".join(errores))
        for e in errores:
            logger.warning("PTWC: %s", e)
        # Ante 304 se devuelven igual las alertas vigentes del feed (el motor
        # deduplica); ``sin_cambios`` solo avisa que no hubo contenido nuevo.
        return Resultado(alertas=alertas, sin_cambios=sin_cambios)

    def _es_nueva(self, e: EntradaFeed) -> bool:
        return (e.enlace_cap or e.id) not in self._procesadas
