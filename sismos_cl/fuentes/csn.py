"""Fuente CSN: catálogo diario de sismologia.cl.

Fuente: Centro Sismológico Nacional, Universidad de Chile. Todo lo que se
muestre con estos datos debe citar la fuente (ver ``ATRIBUCION``). Revisa las
condiciones de uso del CSN antes de publicar sus datos.

La CSN no tiene una API pública. Publica una página HTML estática por día UTC
(/sismicidad/catalogo/AAAA/MM/AAAAMMDD.html) con todos los sismos de ese día:
hora UTC, latitud, longitud, profundidad, magnitud y lugar. Se consulta con
If-None-Match: mientras no haya sismos nuevos la respuesta es un 304 vacío.

Para ponerse al día tras un corte, ``consultar(desde=...)`` lee completos todos
los días desde ``desde`` hasta hoy (máximo ``MAX_DIAS_ATRAS``).

Si la página cambia de formato, la fuente no adivina: falla con
``FormatoCambiado`` y el motor lo registra en la salud de la fuente.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser

from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.modelos import Reporte
from sismos_cl.transporte import CacheCondicional, Cliente, ClienteHttp

logger = logging.getLogger(__name__)

FUENTE = "csn"
ATRIBUCION = "Centro Sismológico Nacional, Universidad de Chile"
BASE = "https://www.sismologia.cl"

# Encabezados esperados del catálogo, en orden.
ENCABEZADOS = ("Fecha Local / Lugar", "Fecha UTC", "Latitud / Longitud", "Profundidad", "Magnitud")

# Pasada la medianoche UTC se sigue leyendo el día anterior un rato, por los
# sismos de las 23:5x que la CSN publica unos minutos después.
MARGEN_DIA_ANTERIOR = timedelta(minutes=30)
# El catálogo de un día no existe (403) hasta su primer sismo. Pasado este
# plazo, que siga sin existir ya no es normal.
PLAZO_PRIMER_SISMO = timedelta(hours=6)
# Cuántos días hacia atrás se leen como máximo al ponerse al día.
MAX_DIAS_ATRAS = 7

_ID_INFORME = re.compile(r"/sismicidad/informes/\d{4}/\d{2}/(\d+)\.html$")


class FormatoCambiado(FuenteNoDisponible):
    """La página de la CSN ya no tiene la estructura esperada."""


def url_catalogo(dia: date) -> str:
    return f"{BASE}/sismicidad/catalogo/{dia:%Y}/{dia:%m}/{dia:%Y%m%d}.html"


# --- Lectura del HTML --------------------------------------------------------

class _Celda:
    def __init__(self) -> None:
        self.partes: list[str] = [""]   # texto separado por <br>
        self.enlace: str | None = None

    def texto(self) -> str:
        return " ".join(p.strip() for p in self.partes if p.strip())

    def lineas(self) -> list[str]:
        return [p.strip() for p in self.partes if p.strip()]


class _LectorTabla(HTMLParser):
    """Extrae encabezados y filas de la tabla 'sismologia detalle'."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.encontrada = False
        self.encabezados: list[str] = []
        self.filas: list[list[_Celda]] = []
        self._dentro = False
        self._celda: _Celda | None = None

    def handle_starttag(self, tag, attrs):
        atributos = dict(attrs)
        if tag == "table":
            clases = (atributos.get("class") or "").split()
            if "detalle" in clases and not self.encontrada:
                self.encontrada = self._dentro = True
            return
        if not self._dentro:
            return
        if tag == "tr":
            self.filas.append([])
            self._celda = None
        elif tag in ("td", "th"):
            self._celda = _Celda()
            if tag == "td":
                if not self.filas:
                    self.filas.append([])
                self.filas[-1].append(self._celda)
        elif tag == "br" and self._celda is not None:
            self._celda.partes.append("")
        elif tag == "a" and self._celda is not None:
            self._celda.enlace = atributos.get("href")

    def handle_endtag(self, tag):
        if not self._dentro:
            return
        if tag == "table":
            self._dentro = False
        elif tag == "th" and self._celda is not None:
            self.encabezados.append(self._celda.texto())
            self._celda = None
        elif tag == "td":
            self._celda = None

    def handle_data(self, data):
        if self._dentro and self._celda is not None:
            self._celda.partes[-1] += data


def _numero(texto: str) -> float:
    return float(texto.replace("km", "").strip())


def _fila_a_reporte(celdas: list[_Celda]) -> Reporte:
    lugar_celda, utc_celda, coord_celda, prof_celda, mag_celda = celdas

    coincidencia = _ID_INFORME.search(lugar_celda.enlace or "")
    if not coincidencia:
        raise ValueError(f"sin enlace al informe: {lugar_celda.enlace!r}")
    lineas_lugar = lugar_celda.lineas()
    lugar = lineas_lugar[1] if len(lineas_lugar) > 1 else None

    hora = datetime.strptime(utc_celda.texto(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)

    coordenadas = coord_celda.lineas()
    if len(coordenadas) != 2:
        raise ValueError(f"coordenadas inesperadas: {coord_celda.texto()!r}")
    lat, lng = float(coordenadas[0]), float(coordenadas[1])

    magnitud_texto = mag_celda.texto().split()
    if not magnitud_texto:
        raise ValueError("sin magnitud")
    magnitud = float(magnitud_texto[0])
    tipo = magnitud_texto[1] if len(magnitud_texto) > 1 else None

    if not (-90 <= lat <= 90 and -180 <= lng <= 180 and -2 <= magnitud <= 10):
        raise ValueError(f"valores fuera de rango: {lat}, {lng}, M{magnitud}")

    return Reporte(
        fuente=FUENTE,
        id_fuente=coincidencia.group(1),
        hora=hora,
        lat=lat,
        lng=lng,
        magnitud=round(magnitud, 1),
        profundidad_km=_numero(prof_celda.texto()) if prof_celda.texto() else None,
        tipo_magnitud=tipo,
        lugar=lugar,
        url=BASE + (lugar_celda.enlace or ""),
    )


def parsear(html: str) -> list[Reporte]:
    """Lee una página de catálogo. Lanza ``FormatoCambiado`` si no la reconoce."""
    lector = _LectorTabla()
    lector.feed(html)
    lector.close()

    if not lector.encontrada:
        raise FormatoCambiado("no está la tabla del catálogo")
    encabezados = tuple(lector.encabezados)
    if len(encabezados) != len(ENCABEZADOS) or not all(
        real.startswith(esperado) for real, esperado in zip(encabezados, ENCABEZADOS, strict=True)
    ):
        raise FormatoCambiado(f"encabezados distintos: {encabezados}")

    filas = [f for f in lector.filas if f]
    reportes = []
    errores = []
    for celdas in filas:
        if len(celdas) != len(ENCABEZADOS):
            errores.append(f"{len(celdas)} columnas")
            continue
        try:
            reportes.append(_fila_a_reporte(celdas))
        except ValueError as e:
            errores.append(str(e))

    if filas and not reportes:
        # Ninguna fila se pudo leer: es un cambio de formato, no un día raro.
        raise FormatoCambiado(f"ninguna fila legible ({errores[0]})")
    for error in errores:
        logger.warning("CSN: fila ignorada: %s", error)
    return reportes


# --- Consulta ----------------------------------------------------------------

def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _inicio(dia: date) -> datetime:
    return datetime(dia.year, dia.month, dia.day, tzinfo=timezone.utc)


class FuenteCSN(Fuente):
    """Lee el catálogo del día (y de días anteriores cuando hace falta)."""

    nombre = FUENTE
    intervalo_s = 60.0
    atribucion = ATRIBUCION

    def __init__(self, cliente: Cliente | None = None, reloj: Callable[[], datetime] = _ahora):
        self.cliente = cliente or ClienteHttp()
        self.reloj = reloj
        self._cache = CacheCondicional()

    def dias(self, desde: datetime | None = None) -> list[date]:
        """Días UTC a leer, del más antiguo al más reciente."""
        ahora = self.reloj()
        hoy = ahora.date()
        primero = hoy
        if ahora - _inicio(hoy) < MARGEN_DIA_ANTERIOR:
            primero = hoy - timedelta(days=1)
        if desde is not None:
            primero = min(primero, max(desde.astimezone(timezone.utc).date(),
                                       hoy - timedelta(days=MAX_DIAS_ATRAS)))
        return [primero + timedelta(days=i) for i in range((hoy - primero).days + 1)]

    def consultar(self, desde: datetime | None = None) -> Resultado:
        ahora = self.reloj()
        reportes: list[Reporte] = []
        dias = self.dias(desde)
        urls = {url_catalogo(dia): dia for dia in dias}
        todos_304 = True

        for url, dia in urls.items():
            respuesta = self.cliente.get(url, self._cache.cabeceras(url))

            if respuesta.estado == 304 and self._cache.tiene(url):
                reportes.extend(self._cache.valor(url))
                continue
            todos_304 = False
            if respuesta.estado in (403, 404):
                # S3 responde 403 a lo que no existe: el día aún no tiene sismos.
                if ahora - _inicio(dia) < PLAZO_PRIMER_SISMO:
                    continue
                raise FormatoCambiado(f"no existe el catálogo del {dia:%Y-%m-%d} ({respuesta.estado})")
            if respuesta.estado != 200:
                raise FuenteNoDisponible(f"CSN respondió {respuesta.estado} para {url}")

            leidos = parsear(respuesta.texto())
            self._cache.guardar(url, respuesta, leidos)
            reportes.extend(leidos)

        # Solo se guarda la caché de los días que se siguen consultando.
        self._cache.conservar_solo({url_catalogo(d) for d in self.dias()})
        # Cada catálogo trae todos los sismos de su día: la lista está completa
        # desde el inicio del primer día leído.
        return Resultado(reportes=reportes, sin_cambios=todos_304, ventana_desde=_inicio(dias[0]))
