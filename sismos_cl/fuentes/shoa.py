"""Fuente SHOA / SNAM (Sistema Nacional de Alarma de Maremotos).

El SHOA (Servicio Hidrográfico y Oceanográfico de la Armada) es la autoridad
que declara el estado de amenaza de tsunami en Chile: Informativo,
Precaución, Alerta, Alarma y Cancelación, a veces por zona del territorio.

Canal (verificado el 23-nov-2026 desde una conexión en Chile; detalle en
docs/FUENTES_ALERTAS.md §4):

- **Portada** ``https://www.snamchile.cl/``: tabla HTML generada en el
  servidor con los últimos eventos (sismos >= 5). Una fila por evento:
  fecha y hora del evento (hora de Chile continental), referencia
  geográfica, fecha y hora del último boletín, estado, enlaces a cada
  boletín (``onclick='modalBol(<id>, "<estado>")'``, el texto es el número
  de boletín) y mapa (``modalMapa(lat, lon, 'ref', magnitud, 'fecha',
  'fuente')``).
- **Detalle** ``https://www.snamchile.cl/boletin.php?idBol=<id>``: HTML
  breve con el estado, el número de boletín, la evaluación ("LAS
  CARACTERISTICAS DEL SISMO NO REUNEN LAS CONDICIONES...") y los datos del
  sismo (hora local y UTC, fuente, lat/lon en grados y minutos).
- ``snamchile.cl/robots.txt`` permite todo. **No** se usa ``shoa.cl``, cuyo
  ``robots.txt`` prohíbe todo.
- **Bloqueo:** fuera de Chile el sitio responde ``403`` (balanceador AWS).
  El 23-nov-2026 también respondió ``403`` a ``curl``/``urllib`` desde una
  IP chilena, así que el filtro puede depender además del tipo de cliente.
  No se intenta eludir: la fuente lo informa con ``FuenteNoDisponible`` y un
  mensaje claro.

Ciclo de vida: ``identificador`` = ``snam-<id del primer boletín>``, estable
durante todo el evento. Cada boletín nuevo llega como la misma alerta con
contenido distinto (``ACTUALIZACION``); una cancelación la deja
``CANCELADA``. ``vigente_hasta`` = último boletín + ``vigencia`` (24 h por
omisión), porque el estado Informativo no tiene boletín de cierre.

Solo se miran los eventos con actividad dentro de ``ventana`` (24 h). El
detalle de un boletín se pide una sola vez (caché en memoria) y solo para el
último boletín de cada evento, con un tope por consulta.

Raspar HTML es frágil: si la tabla no aparece se lanza ``FuenteNoDisponible``
("¿cambió el sitio?"), nunca una excepción de otro tipo. Mantener ``ptwc``
activo como respaldo internacional.
"""

from __future__ import annotations

import html
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.fuentes.cap import ZONA_CHILE
from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta
from sismos_cl.texto import plano
from sismos_cl.transporte import CacheCondicional, Cliente, ClienteHttp

logger = logging.getLogger(__name__)

FUENTE = "shoa"
ATRIBUCION = "Servicio Hidrográfico y Oceanográfico de la Armada de Chile (SHOA) - SNAM"
URL_SNAM = "https://www.snamchile.cl"
URL_PORTADA = f"{URL_SNAM}/"
URL_BOLETIN = f"{URL_SNAM}/boletin.php?idBol={{id}}"

# Estados oficiales del SNAM, de menor a mayor, más la cancelación.
ESTADOS = ("informativo", "precaucion", "alerta", "alarma", "cancelacion")
# Niveles que implican amenaza para las costas de Chile.
CON_AMENAZA = ("precaucion", "alerta", "alarma")

MOTIVO_403 = (
    "snamchile.cl rechazó la consulta (HTTP 403/405): el sitio del SNAM solo responde desde Chile "
    "(bloqueo geográfico) y su balanceador también puede rechazar clientes "
    "automatizados. Usar una conexión en Chile o la fuente 'ptwc' como respaldo."
)

# Tope de tamaño de las páginas (la portada y un boletín pesan pocos KB).
MAX_BYTES = 2 * 1024 * 1024

_RE_FECHA = re.compile(r"(\d{1,2})[-/](\d{1,2})[-/](\d{4})\s+(\d{1,2}):(\d{2})")
# Un argumento de una llamada JS en ``onclick``: número o cadena entre comillas
# simples o dobles (admite comillas escapadas), seguido de "," o ")".
_RE_ARG_JS = re.compile(r"""\s*(?:(-?\d+(?:\.\d+)?)|(["'])((?:\\.|(?!\2).)*)\2)\s*([,)])""", re.S)
_RE_CANCELA = re.compile(r"\bcancela\w*")
_NIVEL_SNAM = r"(?:alarma|alerta|precaucion)s?(?:\s+de\s+(?:tsunami|maremoto))?"
# Lo que se cancela ("cancelacion de alerta y alarma de tsunami..."), no lo que queda.
_RE_LO_CANCELADO = re.compile(
    rf"\bcancela\w*\s+(?:(?:de|del|la|el|los|las|estado|estados|para)\s+)*{_NIVEL_SNAM}"
    rf"(?:\s*(?:,|\by\b|\be\b)\s*(?:(?:de|del|la|el|los|las)\s+)*{_NIVEL_SNAM})*"
)
# Participio pospuesto: "alarma de tsunami cancelada".
_RE_CANCELADO_DESPUES = re.compile(rf"{_NIVEL_SNAM}[^\n.;,]{{0,60}}?\bcancelad[oa]s?\b")
# Cláusulas: líneas, oraciones y "... y se mantiene ...", "..., se declara ...".
_RE_CLAUSULA = re.compile(r"[\n.;]|\by\s+se\b|,\s*se\b")
_RE_VIGENCIA = re.compile(r"\b(?:mantien|manten|declar|continu|permanec|rige)\w*")


def _args_js(texto: str, funcion: str) -> list[str] | None:
    """Argumentos (como texto) de la primera llamada ``funcion(...)``; ``None`` si no está."""
    m = re.search(rf"\b{funcion}\s*\(", texto)
    if not m:
        return None
    args: list[str] = []
    pos = m.end()
    while (a := _RE_ARG_JS.match(texto, pos)) is not None:
        args.append(a.group(1) if a.group(1) is not None else re.sub(r"\\(.)", r"\1", a.group(3)))
        pos = a.end()
        if a.group(4) == ")":
            break
    return args


def nivel_snam(*textos: str | None) -> str | None:
    """Nivel normalizado (``ESTADOS``) a partir del texto de estado.

    - Si hay varias zonas con niveles distintos gana el más alto.
    - "Cancelación" gana, salvo que el texto mantenga otro nivel ("se cancela
      la alarma y se mantiene precaución..."): entonces queda ese nivel.
    """
    # ``plano`` junta las líneas; se normaliza cada una para no perder las cláusulas.
    t = "\n".join(plano(linea) for x in textos if x for linea in x.splitlines() if linea.strip())
    if not t:
        return None
    cancela = bool(_RE_CANCELA.search(t))
    if cancela:
        t = _RE_CANCELADO_DESPUES.sub(" ", _RE_LO_CANCELADO.sub(" ", t))
        # Una cláusula que sigue cancelando sin mantener nada ("cancelacion para
        # las costas de arica del estado de precaucion") no aporta nivel vigente.
        t = " ; ".join(c for c in _RE_CLAUSULA.split(t)
                       if not _RE_CANCELA.search(c) or _RE_VIGENCIA.search(c))
    for nivel in ("alarma", "alerta", "precaucion"):
        if re.search(rf"\b{nivel}\b", t):
            return nivel
    if cancela:
        return "cancelacion"
    if "informativo" in t or "sin amenaza" in t or "no reunen" in t:
        return "informativo"
    return None


def a_utc_chile(texto: str | None) -> datetime | None:
    """``22-11-2026 23:41`` (o ``22/11/2026 23:41``), hora de Chile continental -> UTC."""
    if not texto:
        return None
    m = _RE_FECHA.search(texto.replace("\xa0", " "))
    if not m:
        return None
    d, mes, a, h, mi = (int(x) for x in m.groups())
    try:
        local = datetime(a, mes, d, h, mi, tzinfo=ZONA_CHILE)
    except ValueError:
        return None
    return local.astimezone(timezone.utc)


def _lineas(texto: str) -> str:
    """Espacios normalizados en cada línea, sin líneas vacías."""
    lineas = (" ".join(x.split()) for x in texto.replace("\xa0", " ").splitlines())
    return "\n".join(x for x in lineas if x)


def _texto_html(fragmento: str) -> str:
    """HTML -> texto: ``<br>`` como salto de línea, sin etiquetas, sin entidades."""
    t = re.sub(r"<(script|style)\b.*?</\1\s*>", "", fragmento, flags=re.S | re.I)
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = re.sub(r"</p\s*>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    return _lineas(html.unescape(t))


# --------------------------------------------------------------------------- portada

@dataclass
class _Celda:
    texto: str = ""
    onclicks: list[tuple[str, str]] = field(default_factory=list)   # (onclick, texto del enlace)


class _LectorTablas(HTMLParser):
    """Junta todas las filas (``<tr>``) del documento como listas de celdas,
    con la tabla a la que pertenece cada una (``tabla_de_fila``; una tabla
    anidada cuenta aparte). Tolera HTML mal cerrado (``</th></strong>``, ``<BR/>``)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.filas: list[list[_Celda]] = []
        self.tabla_de_fila: list[int] = []
        self._tablas: list[int] = []        # pila de tablas abiertas
        self._n_tablas = 0
        self._fila: list[_Celda] | None = None
        self._fila_tabla = 0
        self._celda: _Celda | None = None
        self._enlace: list | None = None   # [onclick, texto]

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._n_tablas += 1
            self._tablas.append(self._n_tablas)
        elif tag == "tr":
            self._cerrar_fila()
            self._fila = []
            self._fila_tabla = self._tablas[-1] if self._tablas else 0
        elif tag in ("td", "th"):
            self._cerrar_celda()
            if self._fila is None:
                self._fila = []
                self._fila_tabla = self._tablas[-1] if self._tablas else 0
            self._celda = _Celda()
        elif tag == "br" and self._celda is not None:
            self._celda.texto += "\n"
        elif tag == "a" and self._celda is not None:
            onclick = dict(attrs).get("onclick") or ""
            self._enlace = [onclick, ""]

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag == "a":
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag == "a" and self._enlace is not None and self._celda is not None:
            if self._enlace[0]:
                self._celda.onclicks.append((self._enlace[0], self._enlace[1].strip()))
            self._enlace = None
        elif tag in ("td", "th"):
            self._cerrar_celda()
        elif tag == "tr":
            self._cerrar_fila()
        elif tag == "table":
            self._cerrar_fila()
            if self._tablas:
                self._tablas.pop()

    def handle_data(self, data):
        if self._celda is not None:
            self._celda.texto += data
        if self._enlace is not None:
            self._enlace[1] += data

    def _cerrar_celda(self):
        if self._celda is not None and self._fila is not None:
            self._fila.append(self._celda)
        self._celda = None
        self._enlace = None

    def _cerrar_fila(self):
        self._cerrar_celda()
        if self._fila:
            self.filas.append(self._fila)
            self.tabla_de_fila.append(self._fila_tabla)
        self._fila = None

    def close(self):
        super().close()
        self._cerrar_fila()


@dataclass(frozen=True)
class BoletinRef:
    id: int
    numero: int | None
    estado: str          # estado del boletín según el enlace (texto plano)


@dataclass(frozen=True)
class FilaSnam:
    """Un evento de la tabla de la portada."""

    hora_evento: datetime              # UTC
    referencia: str
    hora_boletin: datetime | None      # UTC, último boletín
    estado: str                        # texto tal cual (varias líneas si hay zonas)
    boletines: tuple[BoletinRef, ...]  # ordenados por id
    lat: float | None = None
    lng: float | None = None
    magnitud: float | None = None
    fuente_sismica: str | None = None


_COLUMNAS = {
    "evento": ("evento",),
    "referencia": ("referencia",),
    "boletin": ("fecha hora boletin",),
    "estado": ("estado",),
    "ver": ("ver boletin", "ver"),
    "mapa": ("mapa",),
}


def _indices(cabecera: list[_Celda]) -> dict[str, int]:
    textos = [" ".join(plano(c.texto).split()) for c in cabecera]
    indices: dict[str, int] = {}
    for clave, claves in _COLUMNAS.items():
        for i, t in enumerate(textos):
            if i not in indices.values() and any(k in t for k in claves):
                indices[clave] = i
                break
    # Orden conocido de la portada como respaldo.
    for pos, clave in enumerate(_COLUMNAS):
        if clave not in indices and pos < len(cabecera) and pos not in indices.values():
            indices[clave] = pos
    return indices


def _float(texto: str | None) -> float | None:
    try:
        return float(texto) if texto not in (None, "") else None
    except ValueError:
        return None


def _boletines(celda: _Celda) -> tuple[BoletinRef, ...]:
    refs = []
    for onclick, texto in celda.onclicks:
        args = _args_js(onclick, "modalBol")   # modalBol(<id>, "<estado>"[, ...])
        if not args or not args[0].isdigit():
            continue
        numero = int(texto) if texto.isdigit() else None
        refs.append(BoletinRef(int(args[0]), numero, _texto_html(args[1]) if len(args) > 1 else ""))
    return tuple(sorted(refs, key=lambda b: b.id))


def leer_portada(texto: str) -> list[FilaSnam]:
    """Portada de snamchile.cl -> filas de eventos, en el orden de la página
    (la más reciente primero).

    Lanza ``FuenteNoDisponible`` si no encuentra la tabla de boletines, o si
    la tabla trae filas pero ninguna se pudo leer (el sitio cambió)."""
    lector = _LectorTablas()
    try:
        lector.feed(texto)
        lector.close()
    except Exception as e:   # html.parser es tolerante; por si acaso
        raise FuenteNoDisponible(f"SNAM: HTML ilegible: {e}") from e
    cabecera_idx = None
    for i, fila in enumerate(lector.filas):
        textos = " ".join(plano(c.texto) for c in fila)
        if "estado" in textos and "boletin" in textos and "referencia" in textos:
            cabecera_idx = i
            break
    if cabecera_idx is None:
        raise FuenteNoDisponible(
            "SNAM: no se encontró la tabla de boletines en la portada de snamchile.cl (¿cambió el sitio?)")
    idx = _indices(lector.filas[cabecera_idx])
    tabla = lector.tabla_de_fila[cabecera_idx]
    filas: list[FilaSnam] = []
    candidatas = 0
    for celdas, de_tabla in zip(lector.filas[cabecera_idx + 1:], lector.tabla_de_fila[cabecera_idx + 1:], strict=True):
        if de_tabla != tabla or len(celdas) < 4:   # filas de otra tabla de la página
            continue
        candidatas += 1

        def celda(clave: str, celdas=celdas) -> _Celda:
            i = idx.get(clave)
            return celdas[i] if i is not None and i < len(celdas) else _Celda()

        boletines = _boletines(celda("ver"))
        hora_evento = a_utc_chile(celda("evento").texto)
        if not boletines or hora_evento is None:
            logger.warning("SNAM: fila ignorada (sin boletín o sin fecha): %r",
                           [c.texto.strip()[:40] for c in celdas])
            continue
        lat = lng = mag = None
        fuente_sismica = None
        for onclick, _t in celda("mapa").onclicks:
            # modalMapa(lat, lon, 'ref', magnitud, 'fecha', 'fuente'); HTMLParser ya decodificó las entidades.
            args = _args_js(onclick, "modalMapa") or []
            if len(args) >= 2 and _float(args[0]) is not None and _float(args[1]) is not None:
                lat, lng = _float(args[0]), _float(args[1])
                mag = _float(args[3]) if len(args) > 3 else None
                fuente_sismica = (" ".join(args[5].split()) or None) if len(args) > 5 else None
                break
        filas.append(FilaSnam(
            hora_evento=hora_evento,
            referencia=" ".join(celda("referencia").texto.split()),
            hora_boletin=a_utc_chile(celda("boletin").texto),
            estado=_lineas(celda("estado").texto),   # ya es texto: no se vuelve a decodificar
            boletines=boletines,
            lat=lat, lng=lng, magnitud=mag, fuente_sismica=fuente_sismica,
        ))
    if candidatas and not filas:
        raise FuenteNoDisponible("SNAM: la tabla de boletines no se pudo leer (¿cambió el sitio?)")
    return filas


# --------------------------------------------------------------------------- detalle

_RE_GMS = re.compile(
    r"(\d+(?:\.\d+)?)\s*°\s*(?:(\d+(?:\.\d+)?)\s*['’′]?\s*)?"
    r"(?:(\d+(?:\.\d+)?)\s*(?:[\"”″]|'')\s*)?([NSEWO])\b", re.I)
_RE_DECIMAL = re.compile(r"\s*(-?\d+(?:\.\d+)?)\s*°?\s*([NSEWO])?\b", re.I)


def _grados(texto: str | None) -> float | None:
    """``13°30’S`` -> -13.5; ``172°18’E`` -> 172.3; también con segundos
    (``13°30'36"S``) o decimal con hemisferio (``33.45 S``). ``O`` = oeste."""
    if not texto or not texto.strip():
        return None
    m = _RE_GMS.search(texto)
    if m:
        valor = float(m.group(1)) + (float(m.group(2)) / 60 if m.group(2) else 0.0) \
            + (float(m.group(3)) / 3600 if m.group(3) else 0.0)
        hemisferio = m.group(4)
    else:
        m = _RE_DECIMAL.match(texto)
        if not m:
            return None
        valor, hemisferio = float(m.group(1)), m.group(2)
    if hemisferio and hemisferio.upper() in ("S", "W", "O"):
        valor = -abs(valor)
    return round(valor, 4)


def _campo(texto: str, nombre: str) -> str | None:
    """Valor de ``NOMBRE: valor`` en la misma línea (``None`` si está vacío)."""
    m = re.search(rf"^[ \t]*{nombre}[ \t]*(?::|[ \t])[ \t]*(\S.*?)[ \t]*$", texto, re.M | re.I)
    return m.group(1) if m else None


def leer_boletin(texto_html: str) -> dict:
    """HTML de ``boletin.php`` -> dict con ``estado``, ``numero``,
    ``evaluacion``, ``hora_evento`` (UTC), ``fuente``, ``lat``, ``lng``,
    ``magnitud`` y ``referencia``. Campos ausentes quedan en ``None``."""
    t = _texto_html(texto_html)
    lineas = t.splitlines()
    # El estado son las líneas antes de "BOLETIN:" (una por zona).
    i_bol = next((i for i, x in enumerate(lineas) if re.match(r"BOLET[IÍ]N\b", x, re.I)), None)
    estado = "\n".join(lineas[:i_bol]) if i_bol else (lineas[0] if lineas else None)
    numero = _campo(t, "BOLET[IÍ]N")
    m_eval = re.search(r"EVALUACI[OÓ]N\s*:?\s*(.+?)(?:\n\s*(?:DATOS DEL SISMO|SERVICIO HIDROGR[AÁ]FICO)|\Z)",
                       t, re.S | re.I)
    m_utc = re.search(r"\(\s*(\d{1,2})[-/](\d{1,2})[-/](\d{4})\s+(\d{1,2}):(\d{2})\s*U\.?T\.?C\.?\s*\)", t, re.I)
    hora = None
    if m_utc:
        d, mes, a, h, mi = (int(x) for x in m_utc.groups())
        try:
            hora = datetime(a, mes, d, h, mi, tzinfo=timezone.utc)
        except ValueError:
            hora = None
    if hora is None:   # sin la hora UTC entre paréntesis: la hora local
        hora = a_utc_chile(_campo(t, "HORA LOCAL(?: CONTINENTAL)?") or _campo(t, "EVENTO"))
    # La primera "MAGNITUD:" trae "6.5, 595 KM AL E DE ..."; se toma el número.
    mag = _campo(t, "MAGNITUD")
    return {
        "estado": estado,
        "numero": int(numero) if numero and numero.isdigit() else None,
        "evaluacion": " ".join(m_eval.group(1).split()) if m_eval else None,
        "hora_evento": hora,
        "fuente": _campo(t, "FUENTE"),
        "lat": _grados(_campo(t, "LATITUD")),
        "lng": _grados(_campo(t, "LONGITUD")),
        "magnitud": _float(mag.split(",")[0].strip()) if mag else None,
        "referencia": _campo(t, "REFERENCIA GEOGR[AÁ]FICA"),
    }


# --------------------------------------------------------------------------- alerta

def construir_alerta(fila: FilaSnam, detalle: dict | None = None,
                     vigencia: timedelta = timedelta(hours=24)) -> Alerta:
    """Fila de la portada (+ detalle del último boletín, si se pudo leer) -> ``Alerta``."""
    detalle = detalle or {}
    primero, ultimo = fila.boletines[0], fila.boletines[-1]
    estado_texto = fila.estado or ultimo.estado or (detalle.get("estado") or "")
    nivel = nivel_snam(estado_texto) or nivel_snam(ultimo.estado, detalle.get("estado"))
    numero = detalle.get("numero") or ultimo.numero or len(fila.boletines)
    if nivel == "cancelacion":
        estado = EstadoAlerta.CANCELADA
    elif len(fila.boletines) > 1 or numero > 1:
        estado = EstadoAlerta.ACTUALIZACION
    else:
        estado = EstadoAlerta.VIGENTE
    lat = fila.lat if fila.lat is not None else detalle.get("lat")
    lng = fila.lng if fila.lng is not None else detalle.get("lng")
    magnitud = fila.magnitud if fila.magnitud is not None else detalle.get("magnitud")
    emitida = fila.hora_boletin or fila.hora_evento
    estado_corto = " / ".join(estado_texto.splitlines()) or (nivel or "").upper()
    titulo = f"SHOA boletín N° {numero}: {estado_corto} - {fila.referencia}"
    if magnitud is not None:
        titulo += f" (M{magnitud:g})"
    areas: tuple[Area, ...] = ()
    if lat is not None and lng is not None:
        # Punto del epicentro (radio 0): el SNAM no publica la zona afectada como geometría.
        areas = (Area(descripcion=fila.referencia or None, circulos=((lat, lng, 0.0),)),)
    elif fila.referencia:
        areas = (Area(descripcion=fila.referencia),)
    extra = {
        "autoridad": "SHOA",
        "estado_texto": estado_texto,
        "estados_zona": estado_texto.splitlines(),
        "amenaza": nivel in CON_AMENAZA,
        "numero_boletin": numero,
        "boletin_id": ultimo.id,
        "boletines": [b.id for b in fila.boletines],
        "referencia": fila.referencia,
        "magnitud": magnitud,
        "epicentro": [lat, lng] if lat is not None and lng is not None else None,
        "fuente_sismica": fila.fuente_sismica or detalle.get("fuente"),
        # La hora UTC del boletín es exacta; la de la portada es local (ambigua al cambiar la hora).
        "hora_evento": (detalle.get("hora_evento") or fila.hora_evento).isoformat(),
        "evaluacion": detalle.get("evaluacion"),
    }
    return Alerta(
        fuente=FUENTE,
        identificador=f"snam-{primero.id}",
        tipo=TipoAlerta.TSUNAMI,
        estado=estado,
        titulo=titulo,
        emitida=emitida,
        nivel=nivel,
        descripcion=detalle.get("evaluacion"),
        areas=areas,
        vigente_hasta=emitida + vigencia,
        url=URL_BOLETIN.format(id=ultimo.id),
        extra=extra,
    )


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


class FuenteShoa(Fuente):
    """Lee la portada del SNAM y, para cada evento reciente, el detalle de su
    último boletín (una vez por boletín, hasta ``max_detalles`` por consulta)."""

    nombre = FUENTE
    atribucion = ATRIBUCION
    intervalo_s = 60.0

    def __init__(self, cliente: Cliente | None = None, url_portada: str = URL_PORTADA,
                 ventana: timedelta = timedelta(hours=24), vigencia: timedelta = timedelta(hours=24),
                 leer_detalle: bool = True, max_detalles: int = 3,
                 reloj: Callable[[], datetime] = _ahora):
        self.cliente = cliente or ClienteHttp(max_bytes=MAX_BYTES)
        self.url_portada = url_portada
        self.ventana = ventana
        self.vigencia = vigencia
        self.leer_detalle = leer_detalle
        self.max_detalles = max_detalles
        self.reloj = reloj
        self._cache = CacheCondicional()
        self._detalles: dict[int, dict] = {}   # id de boletín -> detalle leído

    def _detalle(self, id_boletin: int) -> dict | None:
        url = URL_BOLETIN.format(id=id_boletin)
        try:
            r = self.cliente.get(url)
        except FuenteNoDisponible as e:
            logger.warning("SNAM: sin conexión con %s: %s", url, e)
            return None
        if r.estado != 200:
            logger.warning("SNAM: %s respondió %s", url, r.estado)
            return None
        try:
            detalle = leer_boletin(r.texto())
        except Exception as e:   # un detalle ilegible no debe tumbar la consulta
            logger.warning("SNAM: boletín %s ilegible: %s", id_boletin, e)
            return None
        if all(detalle.get(k) is None for k in ("numero", "evaluacion", "hora_evento")):
            # Página de error o de mantenimiento con 200: no se guarda y se reintenta.
            logger.warning("SNAM: boletín %s sin datos reconocibles", id_boletin)
            return None
        return detalle

    def consultar(self, desde: datetime | None = None) -> Resultado:
        r = self.cliente.get(self.url_portada, self._cache.cabeceras(self.url_portada))
        sin_cambios = False
        if r.estado == 304 and self._cache.tiene(self.url_portada):
            filas = self._cache.valor(self.url_portada)
            sin_cambios = True
        elif r.estado in (403, 405):
            raise FuenteNoDisponible(MOTIVO_403)
        elif r.estado != 200:
            raise FuenteNoDisponible(f"snamchile.cl respondió {r.estado}")
        else:
            filas = leer_portada(r.texto())
            self._cache.guardar(self.url_portada, r, filas)

        corte = self.reloj() - self.ventana
        if desde is not None:
            corte = min(corte, desde if desde.tzinfo else desde.replace(tzinfo=timezone.utc))
        pedidos = 0
        alertas = []
        for f in filas:
            if max(f.hora_evento, f.hora_boletin or f.hora_evento) < corte:
                continue
            ultimo = f.boletines[-1].id
            if self.leer_detalle and ultimo not in self._detalles and pedidos < self.max_detalles:
                pedidos += 1
                detalle = self._detalle(ultimo)
                if detalle is not None:   # si falló, se reintenta en la consulta siguiente
                    self._detalles[ultimo] = detalle
                    sin_cambios = False
            alertas.append(construir_alerta(f, self._detalles.get(ultimo), self.vigencia))
        # La caché de detalles solo guarda lo que sigue en la portada.
        en_portada = {b.id for f in filas for b in f.boletines}
        for id_b in list(self._detalles):
            if id_b not in en_portada:
                del self._detalles[id_b]
        return Resultado(alertas=alertas, sin_cambios=sin_cambios)
