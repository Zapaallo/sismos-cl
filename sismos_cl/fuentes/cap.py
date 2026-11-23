"""Lectura de CAP 1.2 (Common Alerting Protocol) y de los feeds que lo reparten.

Lo usan las fuentes de alertas oficiales (PTWC, SENAPRED, DMC). Solo
biblioteca estándar.

- ``leer_cap``: un documento CAP -> ``DocumentoCap`` (todo lo que trae, crudo
  pero ya tipado y en UTC).
- ``cap_a_alerta``: ``DocumentoCap`` -> ``Alerta`` del modelo común.
- ``leer_feed``: RSS 2.0 o Atom -> lista de ``EntradaFeed`` (enlace al CAP).
- ``a_utc``: fechas ISO 8601 / RFC 822. Si la fecha no trae zona se asume la
  hora oficial de Chile (``America/Santiago`` vía zoneinfo; nunca un desfase
  fijo, porque Chile cambia de horario y las reglas han cambiado por decreto).

El XML se lee con ``xml.etree``. Se rechazan documentos con DOCTYPE (evita
expansión de entidades) y se ignoran los espacios de nombres: CAP 1.1 y 1.2
se leen igual.
"""

from __future__ import annotations

import logging
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from email.utils import parsedate_tz
from xml.parsers import expat
from zoneinfo import ZoneInfo

from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta
from sismos_cl.transporte import CacheCondicional, Cliente, ClienteHttp

logger = logging.getLogger(__name__)

ZONA_CHILE = ZoneInfo("America/Santiago")
MAX_BYTES_XML = 5 * 1024 * 1024

ESTADOS_CAP = {
    "alert": EstadoAlerta.VIGENTE,
    "update": EstadoAlerta.ACTUALIZACION,
    "cancel": EstadoAlerta.CANCELADA,
    # "Error" invalida mensajes anteriores: para quien recibe es una cancelación.
    "error": EstadoAlerta.CANCELADA,
}


# --------------------------------------------------------------------------- fechas

def _rfc822(texto: str) -> datetime | None:
    """RFC 822/2822. ``-0000``, ``UT``, ``UTC``, ``GMT`` y ``Z`` son UTC;
    devuelve naive solo si la fecha no trae zona alguna."""
    t = parsedate_tz(texto)
    if t is None:
        return None
    try:
        dt = datetime(*t[:6])
    except (TypeError, ValueError):
        return None
    # parsedate_tz devuelve desfase 0 también cuando no hay zona o es una
    # abreviatura desconocida ("CLT"): solo se cree en UTC si está escrito.
    if t[9]:
        return dt.replace(tzinfo=timezone(timedelta(seconds=t[9])))
    if re.search(r"(?:^|\s)(?:-0000|\+0000|UTC?|GMT|Z)\s*$", texto, re.I):
        return dt.replace(tzinfo=timezone.utc)
    return dt


def a_utc(texto: str | None, zona_por_omision: tzinfo = ZONA_CHILE) -> datetime | None:
    """ISO 8601 (CAP, Atom) o RFC 822 (RSS) -> ``datetime`` UTC.

    Si la fecha no trae zona se usa ``zona_por_omision`` (hora de Chile salvo
    que la fuente indique otra). Devuelve ``None`` si el texto está vacío, no
    se entiende o no trae hora (solo fecha).
    """
    if not texto:
        return None
    texto = texto.strip()
    if not texto:
        return None
    dt: datetime | None = None
    iso = texto[:-1] + "+00:00" if texto.endswith(("Z", "z")) else texto
    try:
        dt = datetime.fromisoformat(iso)
        if len(iso) <= 10:   # "2026-11-22": sin hora, no sirve como instante
            return None
    except ValueError:
        dt = _rfc822(texto)
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=zona_por_omision)
    return dt.astimezone(timezone.utc)


# --------------------------------------------------------------------------- XML

class _XmlProhibido(Exception):
    pass


def _prohibir(*_args) -> None:
    raise _XmlProhibido


def _sin_dtd(crudo: bytes) -> None:
    """Pasada previa con expat: cualquier DOCTYPE o declaración de entidad,
    en cualquier posición y codificación (UTF-16 incluido), aborta antes de
    que se expanda nada (XXE, "billion laughs")."""
    p = expat.ParserCreate()
    p.StartDoctypeDeclHandler = _prohibir
    p.EntityDeclHandler = _prohibir
    p.UnparsedEntityDeclHandler = _prohibir
    p.ExternalEntityRefHandler = _prohibir
    try:
        p.Parse(crudo, True)
    except _XmlProhibido:
        raise FuenteNoDisponible("XML con DOCTYPE/ENTITY: se rechaza por seguridad") from None
    except expat.ExpatError as e:
        raise FuenteNoDisponible(f"XML ilegible: {e}") from e


def _parsear_xml(datos: bytes | str) -> ET.Element:
    crudo = datos.encode("utf-8") if isinstance(datos, str) else datos
    if len(crudo) > MAX_BYTES_XML:
        raise FuenteNoDisponible(f"XML demasiado grande ({len(crudo)} bytes)")
    _sin_dtd(crudo)
    try:
        return ET.fromstring(crudo)
    except ET.ParseError as e:
        raise FuenteNoDisponible(f"XML ilegible: {e}") from e


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _hijos(nodo: ET.Element, nombre: str) -> list[ET.Element]:
    return [h for h in nodo if _local(h.tag) == nombre]


def _hijo(nodo: ET.Element, nombre: str) -> ET.Element | None:
    for h in nodo:
        if _local(h.tag) == nombre:
            return h
    return None


def _texto(nodo: ET.Element | None, nombre: str | None = None) -> str | None:
    if nodo is not None and nombre is not None:
        nodo = _hijo(nodo, nombre)
    if nodo is None or nodo.text is None:
        return None
    t = " ".join(nodo.text.split())
    return t or None


# --------------------------------------------------------------------------- CAP

@dataclass(frozen=True)
class AreaCap:
    descripcion: str | None
    poligonos: tuple[tuple[tuple[float, float], ...], ...] = ()   # (lng, lat)
    circulos: tuple[tuple[float, float, float], ...] = ()         # (lat, lng, radio_km)
    geocodigos: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class InfoCap:
    idioma: str
    categorias: tuple[str, ...]
    evento: str | None
    urgencia: str | None
    severidad: str | None
    certeza: str | None
    inicio: datetime | None
    efectiva: datetime | None
    expira: datetime | None
    remitente_nombre: str | None
    titular: str | None
    descripcion: str | None
    instruccion: str | None
    web: str | None
    parametros: dict[str, str]
    recursos: tuple[tuple[str, str], ...]     # (descripción, uri)
    areas: tuple[AreaCap, ...]


@dataclass(frozen=True)
class DocumentoCap:
    identificador: str
    remitente: str
    enviado: datetime
    estado: str            # Actual, Exercise, System, Test, Draft
    tipo_mensaje: str      # Alert, Update, Cancel, Ack, Error
    alcance: str | None
    fuente: str | None
    nota: str | None
    referencias: tuple[str, ...]   # solo los identificadores
    incidentes: tuple[str, ...]
    infos: tuple[InfoCap, ...] = field(default=())

    def infos_idioma(self, idiomas: tuple[str, ...] = ("es", "en")) -> tuple[InfoCap, ...]:
        """Todos los bloques ``info`` del idioma preferido (CAP permite varios
        en el mismo idioma, p. ej. uno por nivel o zona). Si ninguno coincide,
        los del idioma del primer bloque."""
        for pref in idiomas:
            elegidos = tuple(i for i in self.infos if _idioma_es(i.idioma, pref))
            if elegidos:
                return elegidos
        if not self.infos:
            return ()
        primero = self.infos[0].idioma.lower()
        return tuple(i for i in self.infos if i.idioma.lower() == primero)

    def info(self, idiomas: tuple[str, ...] = ("es", "en")) -> InfoCap | None:
        """El primer bloque ``info`` del idioma preferido."""
        elegidos = self.infos_idioma(idiomas)
        return elegidos[0] if elegidos else None

    def areas(self, idiomas: tuple[str, ...] = ("es", "en")) -> tuple[AreaCap, ...]:
        """Las áreas de todos los bloques ``info`` del idioma preferido."""
        return tuple(a for i in self.infos_idioma(idiomas) for a in i.areas)


def _idioma_es(codigo: str, pref: str) -> bool:
    c = codigo.lower().replace("_", "-")
    return c == pref or c.startswith(pref + "-")


def _par(texto: str) -> tuple[float, float]:
    lat, lng = texto.split(",")[:2]
    return float(lat), float(lng)


def _poligono(texto: str) -> tuple[tuple[float, float], ...]:
    puntos = []
    for p in texto.split():
        try:
            lat, lng = _par(p)
        except ValueError:
            continue
        puntos.append((lng, lat))
    return tuple(puntos) if len(puntos) >= 3 else ()


def _circulo(texto: str) -> tuple[float, float, float] | None:
    try:
        centro, radio = texto.split()
        lat, lng = _par(centro)
        return lat, lng, float(radio)
    except ValueError:
        return None


def _referencias(texto: str | None) -> tuple[str, ...]:
    # CAP: "sender,identifier,sent" separados por espacio.
    if not texto:
        return ()
    ids = []
    for trozo in texto.split():
        partes = trozo.split(",")
        if len(partes) >= 3:
            ids.append(partes[1])
        else:   # emisores que no siguen la tríada: "ID-1, ID-2"
            ids.extend(p for p in partes if p)
    return tuple(i.strip() for i in ids if i.strip())


def _incidentes(texto: str | None) -> tuple[str, ...]:
    # CAP 1.2: separados por espacio; los que tienen espacios van entre comillas.
    if not texto:
        return ()
    return tuple(a or b for a, b in re.findall(r'"([^"]+)"|(\S+)', texto))


def _leer_area(nodo: ET.Element) -> AreaCap:
    poligonos = tuple(p for p in (_poligono(n.text or "") for n in _hijos(nodo, "polygon")) if p)
    circulos = tuple(c for c in (_circulo(n.text or "") for n in _hijos(nodo, "circle")) if c)
    geo = tuple(
        (_texto(g, "valueName") or "", _texto(g, "value") or "") for g in _hijos(nodo, "geocode")
    )
    return AreaCap(_texto(nodo, "areaDesc"), poligonos, circulos, geo)


def _leer_info(nodo: ET.Element, zona: tzinfo) -> InfoCap:
    parametros: dict[str, str] = {}
    for p in _hijos(nodo, "parameter"):
        nombre = _texto(p, "valueName")
        if nombre:
            parametros[nombre] = _texto(p, "value") or ""
    recursos = tuple(
        (_texto(r, "resourceDesc") or "", (_texto(r, "uri") or "").strip()) for r in _hijos(nodo, "resource")
    )
    return InfoCap(
        idioma=_texto(nodo, "language") or "en-US",   # CAP: por omisión en-US
        categorias=tuple(t for t in (_texto(c) for c in _hijos(nodo, "category")) if t),
        evento=_texto(nodo, "event"),
        urgencia=_texto(nodo, "urgency"),
        severidad=_texto(nodo, "severity"),
        certeza=_texto(nodo, "certainty"),
        inicio=a_utc(_texto(nodo, "onset"), zona),
        efectiva=a_utc(_texto(nodo, "effective"), zona),
        expira=a_utc(_texto(nodo, "expires"), zona),
        remitente_nombre=_texto(nodo, "senderName"),
        titular=_texto(nodo, "headline"),
        descripcion=_texto(nodo, "description"),
        instruccion=_texto(nodo, "instruction"),
        web=_texto(nodo, "web"),
        parametros=parametros,
        recursos=recursos,
        areas=tuple(_leer_area(a) for a in _hijos(nodo, "area")),
    )


def leer_cap(datos: bytes | str, zona: tzinfo = ZONA_CHILE) -> DocumentoCap:
    """Lee un documento CAP. Lanza ``FuenteNoDisponible`` si no es CAP válido.
    ``zona`` se aplica solo a fechas sin zona (CAP las exige con zona)."""
    raiz = _parsear_xml(datos)
    if _local(raiz.tag) != "alert":
        raise FuenteNoDisponible(f"no es un documento CAP (raíz <{_local(raiz.tag)}>)")
    identificador = _texto(raiz, "identifier")
    enviado = a_utc(_texto(raiz, "sent"), zona)
    if not identificador or enviado is None:
        raise FuenteNoDisponible("CAP sin identifier o sent")
    return DocumentoCap(
        identificador=identificador,
        remitente=_texto(raiz, "sender") or "",
        enviado=enviado,
        estado=_texto(raiz, "status") or "Actual",
        tipo_mensaje=_texto(raiz, "msgType") or "Alert",
        alcance=_texto(raiz, "scope"),
        fuente=_texto(raiz, "source"),
        nota=_texto(raiz, "note"),
        referencias=_referencias(_texto(raiz, "references")),
        incidentes=_incidentes(_texto(raiz, "incidents")),
        infos=tuple(_leer_info(i, zona) for i in _hijos(raiz, "info")),
    )


def area_a_modelo(a: AreaCap, regiones: tuple[str, ...] = (), comunas: tuple[str, ...] = ()) -> Area:
    return Area(
        descripcion=a.descripcion,
        poligonos=a.poligonos,
        circulos=a.circulos,
        regiones=regiones,
        comunas=comunas,
    )


def cap_a_alerta(
    doc: DocumentoCap,
    fuente: str,
    tipo: TipoAlerta,
    nivel: str | None = None,
    areas: tuple[Area, ...] | None = None,
    estado: EstadoAlerta | None = None,
    titulo: str | None = None,
    url: str | None = None,
    extra: dict | None = None,
) -> Alerta:
    """Arma la ``Alerta`` común. Lo específico de cada emisor (nivel, áreas
    con región/comuna, detección de cancelaciones en texto) lo decide la fuente
    y llega por parámetro."""
    info = doc.info()
    if estado is None:
        estado = ESTADOS_CAP.get(doc.tipo_mensaje.lower(), EstadoAlerta.VIGENTE)
    if areas is None:
        areas = tuple(area_a_modelo(a) for a in doc.areas())
    if titulo is None:
        titulo = (info and (info.titular or info.evento)) or doc.identificador
    descripcion = None
    if info:
        partes = [p for p in (info.descripcion, info.instruccion) if p and p.upper() != "N/A"]
        descripcion = "\n\n".join(partes) or None
    datos = {
        "cap_estado": doc.estado,
        "cap_tipo_mensaje": doc.tipo_mensaje,
        "remitente": doc.remitente,
        "incidentes": list(doc.incidentes),
    }
    if info:
        datos.update({
            "evento": info.evento,
            "severidad": info.severidad,
            "urgencia": info.urgencia,
            "certeza": info.certeza,
            "categorias": list(info.categorias),
            "remitente_nombre": info.remitente_nombre,
            "parametros": dict(info.parametros),
        })
    datos.update(extra or {})
    return Alerta(
        fuente=fuente,
        identificador=doc.identificador,
        tipo=tipo,
        estado=estado,
        titulo=titulo,
        emitida=doc.enviado,
        nivel=nivel,
        descripcion=descripcion,
        areas=areas,
        vigente_hasta=info.expira if info else None,
        referencias=doc.referencias,
        url=url or (info.web if info else None),
        extra=datos,
    )


# --------------------------------------------------------------------------- feeds

@dataclass(frozen=True)
class Enlace:
    rel: str
    titulo: str
    tipo: str
    href: str


@dataclass(frozen=True)
class EntradaFeed:
    id: str
    titulo: str
    enlace_cap: str | None      # enlace al documento CAP, si se identificó
    enlaces: tuple[Enlace, ...]
    publicada: datetime | None
    categoria: str | None
    resumen: str | None
    punto: tuple[float, float] | None = None   # (lat, lng) de geo:lat/geo:long o georss:point

    def enlace(self, rel_o_titulo: str) -> str | None:
        clave = rel_o_titulo.lower()
        for e in self.enlaces:
            if e.href and clave in (e.rel.lower(), e.titulo.lower()):
                return e.href
        return None


def _es_cap(e: Enlace) -> bool:
    tipo = e.tipo.split(";", 1)[0].strip().lower()
    if tipo == "application/cap+xml" or "capxml" in e.titulo.lower().replace(" ", ""):
        return True
    ruta = urllib.parse.urlsplit(e.href).path.lower()
    return "cap" in ruta.rsplit("/", 1)[-1] and ruta.endswith(".xml")


def _punto(nodo: ET.Element) -> tuple[float, float] | None:
    try:
        lat, lng = _texto(nodo, "lat"), _texto(nodo, "long")
        if lat and lng:
            return float(lat), float(lng)
        p = _texto(nodo, "point")   # georss:point "lat lng"
        if p:
            a, b = p.split()[:2]
            return float(a), float(b)
    except ValueError:
        pass
    return None


def _limpiar(texto: str | None) -> str | None:
    if not texto:
        return None
    t = re.sub(r"<[^>]+>", " ", texto)
    t = " ".join(t.split())
    return t or None


def leer_feed(datos: bytes | str, zona: tzinfo = ZONA_CHILE) -> list[EntradaFeed]:
    """RSS 2.0 o Atom. Cada entrada indica el enlace a su CAP cuando lo hay.

    En RSS, si ningún enlace parece CAP se usa ``<link>`` igual: hay feeds CAP
    (p. ej. el del WMO Alert Hub) cuyos archivos no llevan "cap" en el nombre;
    si resulta no ser CAP, ``leer_cap`` lo rechaza y se registra."""
    raiz = _parsear_xml(datos)
    nombre = _local(raiz.tag)
    entradas: list[EntradaFeed] = []
    if nombre == "rss":
        canal = _hijo(raiz, "channel")
        for item in _hijos(canal, "item") if canal is not None else []:
            enlace = _texto(item, "link")
            enlaces = []
            if enlace:
                enlaces.append(Enlace("link", "", "", enlace))
            for enc in _hijos(item, "enclosure"):
                enlaces.append(Enlace("enclosure", "", enc.get("type", ""), (enc.get("url") or "").strip()))
            cap = next((e.href for e in enlaces if e.href and _es_cap(e)), enlace)
            entradas.append(EntradaFeed(
                id=_texto(item, "guid") or enlace or _texto(item, "title") or "",
                titulo=_texto(item, "title") or "",
                enlace_cap=cap,
                enlaces=tuple(enlaces),
                publicada=a_utc(_texto(item, "pubDate"), zona),
                categoria=_texto(item, "category"),
                resumen=_limpiar(_texto(item, "description")),
                punto=_punto(item),
            ))
    elif nombre == "feed":
        for e in _hijos(raiz, "entry"):
            enlaces = tuple(
                Enlace(n.get("rel") or "alternate", n.get("title") or "", n.get("type") or "",
                       (n.get("href") or "").strip())
                for n in _hijos(e, "link")
            )
            cap = next((x.href for x in enlaces if x.href and _es_cap(x)), None)
            cat = _hijo(e, "category")
            resumen_nodo = _hijo(e, "summary")
            if resumen_nodo is None:
                resumen_nodo = _hijo(e, "content")
            resumen = None
            if resumen_nodo is not None:
                resumen = _limpiar(" ".join(resumen_nodo.itertext()))
            entradas.append(EntradaFeed(
                id=_texto(e, "id") or "",
                titulo=_texto(e, "title") or "",
                enlace_cap=cap,
                enlaces=enlaces,
                publicada=a_utc(_texto(e, "updated") or _texto(e, "published"), zona),
                categoria=(cat.get("label") or cat.get("term")) if cat is not None else None,
                resumen=resumen,
                punto=_punto(e),
            ))
    else:
        raise FuenteNoDisponible(f"no es RSS ni Atom (raíz <{nombre}>)")
    return entradas


# --------------------------------------------------------------------------- fuente genérica

class FuenteFeedCap(Fuente):
    """Fuente genérica para un feed RSS/Atom cuyas entradas enlazan CAP.

    Las subclases implementan ``convertir``. Se piden solo los CAP de
    entradas recientes (``ventana``) y cada CAP se pide una sola vez.
    """

    nombre = "cap"
    intervalo_s = 120.0
    url_feed: str = ""
    # Tras un CAP ilegible, no reintentar esa URL durante este tiempo.
    reintento_s: float = 600.0
    # Si se indica, el ``sender`` o ``senderName`` del CAP debe contener alguno
    # (en minúsculas). Protege contra feeds con contenido ajeno o de prueba.
    remitentes: tuple[str, ...] = ()

    def __init__(
        self,
        cliente: Cliente | None = None,
        url_feed: str | None = None,
        ventana: timedelta = timedelta(days=3),
        incluir_pruebas: bool = False,
        max_cap_por_consulta: int = 30,
    ):
        self.cliente = cliente or ClienteHttp()
        if url_feed:
            self.url_feed = url_feed
        self.ventana = ventana
        self.incluir_pruebas = incluir_pruebas
        self.max_cap = max_cap_por_consulta
        self._cache = CacheCondicional()
        self._caps: dict[str, Alerta | None] = {}
        self._fallos: dict[str, float] = {}   # url -> monotonic del último CAP ilegible
        self._limite = datetime.min.replace(tzinfo=timezone.utc)

    def convertir(self, doc: DocumentoCap, entrada: EntradaFeed) -> Alerta | None:
        raise NotImplementedError

    def remitente_valido(self, doc: DocumentoCap) -> bool:
        if not self.remitentes:
            return True
        info = doc.info()
        texto = f"{doc.remitente} {info.remitente_nombre if info else ''}".lower()
        return any(r in texto for r in self.remitentes)

    def _alerta_de(self, entrada: EntradaFeed) -> Alerta | None:
        url = entrada.enlace_cap
        if not url:
            return None
        if url in self._caps:
            return self._caps[url]
        try:
            r = self.cliente.get(url)
        except FuenteNoDisponible as e:
            logger.warning("%s: sin conexión al CAP %s: %s", self.nombre, url, e)
            return None   # no se memoriza: se reintenta en la próxima consulta
        if r.estado != 200:
            logger.warning("%s: CAP %s respondió %s", self.nombre, url, r.estado)
            return None
        try:
            doc = leer_cap(r.cuerpo)
        except FuenteNoDisponible as e:
            # Puede ser una página de mantenimiento: se reintenta más tarde.
            logger.warning("%s: CAP ilegible %s: %s", self.nombre, url, e)
            self._fallos[url] = time.monotonic()
            return None
        self._fallos.pop(url, None)
        alerta = None
        if doc.enviado < self._limite:
            logger.info("%s: se omite CAP %s antiguo (sent=%s)", self.nombre, doc.identificador, doc.enviado)
        elif doc.estado.lower() != "actual" and not self.incluir_pruebas:
            logger.info("%s: se omite CAP %s con status=%s", self.nombre, doc.identificador, doc.estado)
        elif doc.tipo_mensaje.lower() == "ack":
            pass
        elif not self.remitente_valido(doc):
            logger.warning("%s: se omite CAP %s de remitente inesperado %r",
                           self.nombre, doc.identificador, doc.remitente)
        else:
            alerta = self.convertir(doc, entrada)
        self._caps[url] = alerta
        return alerta

    def consultar(self, desde: datetime | None = None) -> Resultado:
        ahora = datetime.now(timezone.utc)
        limite = ahora - self.ventana
        if desde is not None:
            if desde.tzinfo is None:   # el contrato pide UTC; naive se toma como UTC
                desde = desde.replace(tzinfo=timezone.utc)
            # ``desde`` solo amplía la ventana (cubrir "al menos" desde ahí).
            limite = max(min(limite, desde), ahora - timedelta(days=30))
        self._limite = limite
        r = self.cliente.get(self.url_feed, self._cache.cabeceras(self.url_feed))
        if r.estado == 304 and self._cache.tiene(self.url_feed):
            entradas, sin_cambios = self._cache.valor(self.url_feed), True
        elif r.estado == 200:
            entradas, sin_cambios = leer_feed(r.cuerpo), False
            self._cache.guardar(self.url_feed, r, entradas)
        else:
            raise FuenteNoDisponible(f"{self.url_feed} respondió {r.estado}")
        alertas: list[Alerta] = []
        pedidos = 0
        for e in entradas:
            if e.publicada is not None and e.publicada < limite:
                continue
            nuevo = e.enlace_cap not in self._caps
            if nuevo:
                fallo = self._fallos.get(e.enlace_cap or "")
                if fallo is not None and time.monotonic() - fallo < self.reintento_s:
                    continue
                if pedidos >= self.max_cap:
                    continue
                pedidos += 1
            a = self._alerta_de(e)
            if a is not None:
                alertas.append(a)
                if nuevo:
                    # p. ej. un CAP que falló antes y ahora se leyó, aunque el feed dé 304
                    sin_cambios = False
        vigentes = {e.enlace_cap for e in entradas if e.enlace_cap}
        for url in list(self._caps):
            if url not in vigentes:
                del self._caps[url]
        for url in list(self._fallos):
            if url not in vigentes:
                del self._fallos[url]
        return Resultado(alertas=alertas, sin_cambios=sin_cambios)
