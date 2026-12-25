"""Fuente DIRECTEMAR: avisos meteorológicos del Servicio Meteorológico de la
Armada de Chile.

Canal (verificado en vivo el 29-nov-2026): tres archivos de texto plano, de
ámbito nacional, publicados por el jefe de turno del Servicio Meteorológico:

- ``.../avisos/especial.txt``  - Aviso Especial de Condiciones Meteorológicas.
- ``.../avisos/maltiempo.txt`` - Aviso de Mal Tiempo.
- ``.../avisos/temporal.txt``  - Aviso de Temporal.

Los archivos vienen en **latin-1** (se decodifican así, no como UTF-8) y traen
secciones fijas rotuladas "A.-", "B.-", "C.-". El titular va tras "A.-" hasta
el primer punto o la palabra "VALIDO". Cuando no hay aviso vigente el archivo
dice algo como "SIN AVISOS VIGENTES / NO CURRENT WARNINGS", pero el texto
puede venir mal escrito ("VIGENTEGS"), con un BOM o con mayúsculas/espacios
distintos, así que el centinela se detecta de forma tolerante (``plano`` +
``sin avisos`` / ``no current warnings``); en ese caso no se emite nada.

El encabezado ``Last-Modified`` es fiable: se usa para la caché condicional
(``CacheCondicional``, igual que SHOA/CONAF) y como hora de emisión cuando el
cuerpo no trae un sello claro.

**Parseo de vigencia.** De la frase "VALIDO DESDE <MES> <DDHHMM> HORA LOCAL
(<DDHHMM> UTC) HASTA <MES> <DDHHMM> HORA LOCAL (<DDHHMM> UTC)" se toma el mes,
el día y la hora **locales** (los que van con "HORA LOCAL") y se convierten a
UTC con ``America/Santiago``. No se mezcla el mes local con el día del grupo
UTC: en el último día del mes esos dos no coinciden (el grupo UTC ya es el día
siguiente). El año sale del reloj. Si la frase falta o no se puede leer, se
emite igual con ``emitida`` = ``Last-Modified`` y ``vigente_hasta`` = ``None``.

Un archivo sin el encabezado "A.-AVISO" que tampoco es el centinela "sin
avisos" (una página de error, mantención o un cuerpo vacío) se trata como
ilegible: no emite alerta ni cancela, y cuenta como fallo de ese archivo.

Ciclo de vida (mínimo, por archivo; el almacén detecta cambios por
``identificador``):

- ``identificador`` = ``directemar-<tipo>`` (``especial`` / ``maltiempo`` /
  ``temporal``), estable por archivo. Se usa la clave del archivo y **no** el
  número de boletín para que un contenido nuevo reemplace al anterior en el
  lugar (un identificador por boletín dejaría el aviso viejo sin cancelar). El
  número de boletín, si aparece, y un hash del texto quedan en ``extra`` para
  rastrear cambios.
- ``VIGENTE`` mientras el archivo tiene un aviso.
- ``CANCELADA`` cuando un archivo que antes tenía aviso vuelve a mostrar el
  centinela "sin avisos" (igual que SHOA/SENAPRED: lo que estaba activo y
  desaparece se cancela). Un fallo de lectura **no** cancela: no es una
  limpieza del aviso.

Los avisos nombran zonas marítimas ("ARCHIPIELAGO JUAN FERNANDEZ", "GOLFO DE
PENAS"), no comunas: no se inventan coincidencias de comuna. La zona va solo en
``Area.descripcion``, así que la relevancia por punto no las hará coincidir
(son costa afuera).

Los tres archivos se piden de forma independiente: que uno falle no tumba a los
otros; solo si fallan los tres se lanza ``FuenteNoDisponible``.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta
from sismos_cl.texto import plano
from sismos_cl.transporte import CacheCondicional, Cliente, ClienteHttp

logger = logging.getLogger(__name__)

FUENTE = "directemar"
ATRIBUCION = "Servicio Meteorológico de la Armada de Chile / DIRECTEMAR"
URL_SITIO = "https://www.directemar.cl"
ZONA_CHILE = ZoneInfo("America/Santiago")
URL_BASE = "http://web.directemar.cl/met/jturno/avisos"
URLS = {
    "especial": f"{URL_BASE}/especial.txt",
    "maltiempo": f"{URL_BASE}/maltiempo.txt",
    "temporal": f"{URL_BASE}/temporal.txt",
}
NOMBRES = {
    "especial": "Aviso Especial de Condiciones Meteorológicas",
    "maltiempo": "Aviso de Mal Tiempo",
    "temporal": "Aviso de Temporal",
}

# Tope de tamaño: cada aviso pesa unos pocos KB.
MAX_BYTES = 1 * 1024 * 1024
# Si el aviso cae a más de medio año del reloj, se corrige el año (los grupos
# de la frase VALIDO no traen año).
MEDIO_ANIO = timedelta(days=183)

# Abreviaturas de mes (español y, por si acaso, inglés), ya en minúscula.
MESES = {
    "ene": 1, "jan": 1, "feb": 2, "mar": 3, "abr": 4, "apr": 4, "may": 5,
    "jun": 6, "jul": 7, "ago": 8, "aug": 8, "sep": 9, "oct": 10, "nov": 11,
    "dic": 12, "dec": 12,
}

# "VALIDO DESDE NOV 280800 HORA LOCAL (281100 UTC) HASTA DIC 012300 HORA LOCAL
# (020200 UTC)" sobre el texto normalizado (``plano``, en minúscula y sin
# tildes). Se toma el mes y el DDHHMM **locales** (los de "HORA LOCAL"); el
# grupo UTC entre paréntesis se ignora (sería otro día a fin de mes).
_RE_VALIDO = re.compile(
    r"valido\s+desde\s+([a-z]{3})\s*(\d{6})\s+hora\s+local(?:\s*\(\s*\d{6}\s*utc\s*\))?"
    r"\s+hasta\s+([a-z]{3})\s*(\d{6})\s+hora\s+local"
)
# Encabezado de un aviso vigente: la sección "A.-" que empieza con "AVISO".
_RE_ENCABEZADO = re.compile(r"A\.\-\s*AVISO", re.I)
# Número de boletín, si el texto lo trae de forma inequívoca ("BOLETIN N° 45").
_RE_BOLETIN = re.compile(r"\bBOLET[IÍ]N\s*N?°?\s*(\d+)\b", re.I)


def es_sin_avisos(texto: str) -> bool:
    """¿El archivo es el centinela "sin avisos vigentes"? Tolera erratas
    ("VIGENTEGS"), BOM, singular/plural y variantes de caja/espacios. Solo se
    consulta cuando el archivo no trae encabezado de aviso (ver
    ``parsear_aviso``), así que no hay que distinguirlo de un aviso activo que
    mencione "sin avisos" en otra sección."""
    t = plano(texto)
    return "sin aviso" in t or "no current warning" in t


def _limpiar(texto: str) -> str:
    """Espacios normalizados, conservando mayúsculas y tildes."""
    return " ".join(texto.split())


def _a_utc(mes_abr: str, ddhhmm: str, ahora: datetime) -> datetime | None:
    """Mes (abreviatura) + ``DDHHMM`` en **hora de Chile**, sin año -> UTC. El
    año sale del reloj y se corrige si el aviso cae a más de medio año."""
    mes = MESES.get(mes_abr)
    if mes is None:
        return None
    d, h, mi = int(ddhhmm[:2]), int(ddhhmm[2:4]), int(ddhhmm[4:6])

    def en_utc(anio: int) -> datetime | None:
        try:
            return datetime(anio, mes, d, h, mi, tzinfo=ZONA_CHILE).astimezone(timezone.utc)
        except ValueError:   # día inexistente (p. ej. 29-feb en año no bisiesto)
            return None

    dt = en_utc(ahora.year)
    if dt is None:
        return None
    # shortcut: se asume que el aviso es del año en curso; si queda a más de
    # medio año del reloj se ajusta el año (sirve en el salto de dic a ene).
    # Revisar si DIRECTEMAR empieza a incluir el año en el cuerpo.
    if dt - ahora > MEDIO_ANIO:
        dt = en_utc(ahora.year - 1) or dt
    elif ahora - dt > MEDIO_ANIO:
        dt = en_utc(ahora.year + 1) or dt
    return dt


def _titulo_y_zona(limpio: str) -> tuple[str, str | None]:
    """Titular (texto tras "A.-" hasta el primer punto o "VALIDO") y zona
    marítima (lo que sigue al primer " EN " del titular)."""
    m = re.search(r"A\.\-\s*(.+)", limpio)
    cuerpo = m.group(1) if m else limpio
    titulo = re.split(r"\.\s|\bV[AÁ]LIDO\b", cuerpo, maxsplit=1, flags=re.I)[0].strip(" .")
    # shortcut: la zona se toma del primer " EN <...> " del titular; cubre los
    # avisos actuales ("... EN ARCHIPIELAGO JUAN FERNANDEZ"). Revisar si cambia
    # la redacción.
    z = re.search(r"\bEN\s+(.+)$", titulo)
    zona = z.group(1).strip() if z else None
    return titulo, zona


def parsear_aviso(texto: str, tipo: str, emitida_respaldo: datetime, url: str,
                  ahora: datetime) -> Alerta | None:
    """Texto de un aviso -> ``Alerta`` (``None`` si es el centinela "sin
    avisos"). Lanza ``ValueError`` si el texto no es ni un aviso (sin
    encabezado "A.-AVISO") ni el centinela: una página de error, de mantención
    o un cuerpo vacío. Público para poder probarlo con fixtures, sin red."""
    if not _RE_ENCABEZADO.search(texto):
        # Sin encabezado de aviso: o es el centinela, o es basura ilegible.
        if es_sin_avisos(texto):
            return None
        raise ValueError("texto sin encabezado de aviso ni centinela 'sin avisos'")
    limpio = _limpiar(texto)
    titulo, zona = _titulo_y_zona(limpio)
    desde = hasta = None
    m = _RE_VALIDO.search(plano(texto))
    if m:
        desde = _a_utc(m.group(1), m.group(2), ahora)
        hasta = _a_utc(m.group(3), m.group(4), ahora)
    emitida = desde or emitida_respaldo
    mb = _RE_BOLETIN.search(limpio)
    boletin = mb.group(1) if mb else None
    areas: tuple[Area, ...] = (Area(descripcion=zona),) if zona else ()
    return Alerta(
        fuente=FUENTE,
        identificador=f"{FUENTE}-{tipo}",
        tipo=TipoAlerta.METEOROLOGICA,
        estado=EstadoAlerta.VIGENTE,
        titulo=titulo or NOMBRES.get(tipo, tipo),
        emitida=emitida,
        nivel=tipo,
        descripcion=limpio[:800],
        areas=areas,
        vigente_hasta=hasta,
        url=url,
        extra={
            "tipo_aviso": tipo,
            "zona": zona,
            "valido_desde": desde.isoformat() if desde else None,
            "valido_hasta": hasta.isoformat() if hasta else None,
            "boletin": boletin,
            "last_modified": emitida_respaldo.isoformat() if emitida_respaldo else None,
            "hash_texto": hashlib.sha1(texto.encode("utf-8")).hexdigest()[:12],
            "oficial": True,
            "atribucion": ATRIBUCION,
        },
    )


def _decodificar(cuerpo: bytes) -> str:
    """Cuerpo de un aviso -> texto. Se decodifica como latin-1 y se quita el
    BOM del inicio (los avisos no son UTF-8)."""
    texto = cuerpo.decode("latin-1")
    for bom in ("﻿", "ï»¿"):   # BOM nativo o un BOM UTF-8 leído como latin-1
        if texto.startswith(bom):
            texto = texto[len(bom):]
    return texto


def _fecha_http(texto: str | None) -> datetime | None:
    """``Last-Modified`` (fecha HTTP) -> ``datetime`` UTC."""
    if not texto:
        return None
    try:
        dt = parsedate_to_datetime(texto)
    except (TypeError, ValueError):
        return None
    if dt is None:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


class FuenteDirectemar(Fuente):
    """Lee los tres avisos meteorológicos de DIRECTEMAR y emite una alerta por
    archivo con aviso vigente."""

    nombre = FUENTE
    atribucion = ATRIBUCION
    intervalo_s = 300.0

    def __init__(self, cliente: Cliente | None = None, urls: dict[str, str] | None = None,
                 reloj: Callable[[], datetime] = _ahora):
        self.cliente = cliente or ClienteHttp(max_bytes=MAX_BYTES)
        self.urls = dict(urls or URLS)
        self.reloj = reloj
        self._cache = CacheCondicional()
        self._seguidas: dict[str, Alerta] = {}   # tipo -> última alerta activa

    def consultar(self, desde: datetime | None = None) -> Resultado:
        ahora = self.reloj()
        alertas: list[Alerta] = []
        fallos = 0
        sin_cambios = True
        for tipo, url in self.urls.items():
            try:
                r = self.cliente.get(url, self._cache.cabeceras(url))
            except FuenteNoDisponible as e:
                logger.warning("DIRECTEMAR: sin conexión con %s: %s", url, e)
                fallos += 1
                continue
            if r.estado == 304 and self._cache.tiene(url):
                alerta = self._cache.valor(url)
            elif r.estado != 200:
                logger.warning("DIRECTEMAR: %s respondió %s", url, r.estado)
                fallos += 1
                continue
            else:
                sin_cambios = False
                emitida = _fecha_http(r.cabecera("last-modified")) or ahora
                try:
                    alerta = parsear_aviso(_decodificar(r.cuerpo), tipo, emitida, url, ahora)
                except ValueError as e:
                    logger.warning("DIRECTEMAR: %s ilegible: %s", url, e)
                    fallos += 1
                    continue
                self._cache.guardar(url, r, alerta)
            if alerta is not None:
                alertas.append(alerta)
                self._seguidas[tipo] = alerta
            else:
                previa = self._seguidas.pop(tipo, None)
                if previa is not None:
                    alertas.append(replace(previa, estado=EstadoAlerta.CANCELADA,
                                           extra={**previa.extra, "motivo_baja": "sin_avisos"}))
        if fallos == len(self.urls):
            raise FuenteNoDisponible(
                "DIRECTEMAR: no se pudo leer ninguno de los avisos de web.directemar.cl")
        return Resultado(alertas=alertas, sin_cambios=sin_cambios)
