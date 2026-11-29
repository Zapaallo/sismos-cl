"""Fuente Aire Chile: episodios críticos de contaminación atmosférica, según
el Ministerio del Medio Ambiente («Gestión de Episodios Críticos»).

Canal (revisado en vivo, 29-nov-2026):

El portal Aire Chile publica el estado de calidad del aire de cada zona
saturada en una API JSON pública (solo consulta, sin clave):

    https://airechile.mma.gob.cl/api/v1/comunas

Devuelve un único objeto con la declaración vigente del día:
``data.fecha`` (fecha en texto, p. ej. "22 de junio, 2021") y
``data.comunas[]``, una entrada por zona con ``comuna`` (nombre de la zona),
``extra`` (texto que la acompaña, p. ej. "y Padre Las Casas"), ``condicion``,
``css`` y ``url``. ``condicion`` es uno de "" (sin declaración / fuera de
temporada), "bueno", "regular", "alerta", "preemergencia" o "emergencia".

**Umbral**: solo se emite alerta para episodios >= "alerta" (es decir,
``condicion`` en {alerta, preemergencia, emergencia}). "bueno", "regular" y ""
son calidad del aire normal o sin declaración, no avisos, y se descartan.

Ciclo de vida: la API entrega la declaración del día en curso (no un
histórico). Como son declaraciones diarias que se repiten, el
``identificador`` incluye la fecha: ``airechile-<zona>-<AAAA-MM-DD>``. Así, el
episodio de un día nuevo es una alerta nueva y no reemplaza en el almacén al
del día anterior (que queda cancelado por ausencia, como en CONAF/DGA). La
alternativa —un id estable por zona que se actualice en el lugar— perdería el
inicio de cada nuevo episodio si el anterior siguiera «vigente», así que se
prefiere por zona + fecha.

**Horas**: ``data.fecha`` es la fecha de la declaración; se toma como el día a
las 00:00 de ``America/Santiago`` convertido a UTC. Si no se puede leer, se usa
la hora actual.

Las zonas vienen por nombre (sin coordenadas). Se mapea cada zona a su región
canónica con ``regiones_en`` (para etiquetas que ya nombran la región, p. ej.
"Región Metropolitana") y, si no, con la comuna homónima
(``geometria_comuna``, que resuelve "Coyhaique" -> "Aysén"). Algunas etiquetas
son nombres de zona (p. ej. "Valle Central") que no resuelven a ninguna región;
en ese caso el área queda solo con el nombre, sin región.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from sismos_cl.division import geometria_comuna
from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.fuentes.senapred import regiones_en
from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta
from sismos_cl.texto import plano
from sismos_cl.transporte import CacheCondicional, Cliente, ClienteHttp

logger = logging.getLogger(__name__)

FUENTE = "airechile"
ATRIBUCION = "Ministerio del Medio Ambiente - Gestión de Episodios Críticos (airechile.mma.gob.cl)"
URL_SITIO = "https://airechile.mma.gob.cl"
URL_API = f"{URL_SITIO}/api/v1/comunas"

ZONA_CHILE = ZoneInfo("America/Santiago")

# Solo se emiten los episodios declarados (>= "alerta"). Lo demás es calidad
# normal o sin declaración.
NIVELES_EMITIDOS = ("alerta", "preemergencia", "emergencia")

MESES = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6,
    "julio": 7, "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10,
    "noviembre": 11, "diciembre": 12,
}
# "22 de junio, 2021" (ya sin tildes); la coma antes del año es opcional.
_RE_FECHA = re.compile(r"(\d{1,2})\s+de\s+([a-z]+),?\s+(\d{4})")


def _texto(valor) -> str | None:
    """Solo acepta cadenas: un valor no-``str`` (número, objeto, lista) es un
    dato malformado y se rechaza (``None``), no se convierte con ``str()``."""
    if not isinstance(valor, str):
        return None
    return valor.strip() or None


def _condicion(valor) -> str:
    """``condicion`` normalizada (minúscula, sin tildes), o "" si no es texto.
    Un valor no-``str`` nunca debe reventar el filtro de niveles."""
    return plano(valor) if isinstance(valor, str) else ""


def parsear_fecha(texto) -> date | None:
    """"22 de junio, 2021" -> ``date``. ``None`` si no se puede leer."""
    m = _RE_FECHA.search(plano(texto))
    if not m:
        return None
    dia, nombre_mes, anio = m.groups()
    mes = MESES.get(nombre_mes)
    if not mes:
        return None
    try:
        return date(int(anio), mes, int(dia))
    except ValueError:
        return None


def _slug(comuna: str) -> str:
    return "-".join(plano(comuna).replace("'", "").split()) or "zona"


def _url(valor) -> str:
    """URL de la entrada. Suele venir relativa ("/comunas/coyhaique")."""
    u = _texto(valor)
    if not u:
        return URL_SITIO
    if u.startswith(("http://", "https://")):
        return u
    return URL_SITIO + (u if u.startswith("/") else "/" + u)


def region_de(comuna: str, extra: str | None) -> str | None:
    """Región canónica de la zona. Primero por la **comuna real**
    (``geometria_comuna``), que manda sobre el nombre: así "Los Lagos" (comuna
    de Los Ríos) y "O'Higgins" (comuna de Aysén) no se clasifican por su región
    homónima. Si la comuna no resuelve (es una etiqueta de zona o nombra la
    región, p. ej. "Región Metropolitana"), se cae a ``regiones_en`` sobre el
    nombre y el ``extra``. ``None`` si no corresponde a ninguna región."""
    c = geometria_comuna(comuna)
    if c and c.region:
        return c.region
    regiones = regiones_en(f"{comuna} {extra or ''}".strip())
    return regiones[0] if regiones else None


def convertir(entrada: dict, momento: datetime, fecha_iso: str, fecha_texto: str | None) -> Alerta:
    """Una entrada de ``data.comunas`` ya filtrada (condición >= "alerta") ->
    ``Alerta`` de episodio ambiental. Lanza ValueError si no sirve."""
    comuna = _texto(entrada.get("comuna"))
    if not comuna:
        raise ValueError("sin comuna/zona")
    nivel = _condicion(entrada.get("condicion"))
    extra_texto = _texto(entrada.get("extra"))
    region = region_de(comuna, extra_texto)
    zona = comuna + (f" {extra_texto}" if extra_texto else "")

    partes = [f"Episodio de calidad del aire en nivel {nivel}.", f"Zona: {zona}."]
    if fecha_texto:
        partes.append(f"Declaración del {fecha_texto} (airechile.mma.gob.cl).")

    return Alerta(
        fuente=FUENTE,
        identificador=f"airechile-{_slug(zona)}-{fecha_iso}",
        tipo=TipoAlerta.METEOROLOGICA,
        estado=EstadoAlerta.VIGENTE,
        titulo=f"{nivel.capitalize()} ambiental — {comuna}",
        emitida=momento,
        nivel=nivel,
        descripcion=" ".join(partes),
        areas=(Area(
            descripcion=zona,
            regiones=(region,) if region else (),
            comunas=(comuna,),
        ),),
        url=_url(entrada.get("url")),
        extra={
            "zona": zona,
            "condicion": nivel,
            "fecha": fecha_iso,
            "extra_texto": extra_texto,
            "region": region,
            "oficial": True,
            "atribucion": ATRIBUCION,
        },
    )


def parsear(datos, reloj: Callable[[], datetime]) -> list[Alerta]:
    """Respuesta JSON de la API -> alertas de los episodios declarados. Lanza
    ``FuenteNoDisponible`` si la estructura no es la esperada; una entrada mala
    se salta. Un día sin episodios devuelve lista vacía (es lo habitual fuera
    de temporada)."""
    if not isinstance(datos, dict):
        raise FuenteNoDisponible("Aire Chile: la respuesta no es un objeto JSON")
    data = datos.get("data")
    if not isinstance(data, dict):
        raise FuenteNoDisponible("Aire Chile: la respuesta no trae 'data'")
    comunas = data.get("comunas")
    if not isinstance(comunas, list):
        raise FuenteNoDisponible("Aire Chile: la respuesta no trae 'comunas'")

    fecha_texto = _texto(data.get("fecha"))
    fecha = parsear_fecha(fecha_texto)
    if fecha is not None:
        momento = datetime.combine(fecha, time()).replace(tzinfo=ZONA_CHILE).astimezone(timezone.utc)
        fecha_iso = fecha.isoformat()
    else:
        momento = reloj()
        fecha_iso = momento.astimezone(ZONA_CHILE).date().isoformat()
        logger.warning("Aire Chile: fecha ilegible %r, se usa la hora actual", fecha_texto)

    alertas, declarados, bien_formadas = [], 0, 0
    for entrada in comunas:
        if not isinstance(entrada, dict):
            logger.warning("Aire Chile: entrada ignorada (no es objeto): %r", entrada)
            continue
        if "comuna" in entrada and "condicion" in entrada:
            bien_formadas += 1
        if _condicion(entrada.get("condicion")) not in NIVELES_EMITIDOS:
            continue
        declarados += 1
        try:
            alertas.append(convertir(entrada, momento, fecha_iso, fecha_texto))
        except (TypeError, ValueError) as e:
            logger.warning("Aire Chile: entrada ignorada (%s): %r", e, entrada.get("comuna"))
    # Lista con entradas pero ninguna con la forma esperada (comuna + condicion):
    # la estructura cambió. Un día fuera de temporada trae entradas bien
    # formadas con condicion "" y devuelve [] sin error.
    if comunas and not bien_formadas:
        raise FuenteNoDisponible("Aire Chile: 'comunas' sin entradas con 'comuna'/'condicion' (¿cambió la estructura?)")
    if declarados and not alertas:
        raise FuenteNoDisponible("Aire Chile: ningún episodio declarado se pudo leer (¿cambió la estructura?)")
    return alertas


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


class FuenteAireChile(Fuente):
    nombre = FUENTE
    # Declaraciones diarias; no tiene sentido consultar más seguido.
    intervalo_s = 1800.0
    atribucion = ATRIBUCION

    def __init__(self, cliente: Cliente | None = None, url_api: str = URL_API,
                 reloj: Callable[[], datetime] = _ahora):
        self.cliente = cliente or ClienteHttp()
        self.url_api = url_api
        self.reloj = reloj
        self._cache = CacheCondicional()

    def consultar(self, desde: datetime | None = None) -> Resultado:
        respuesta = self.cliente.get(self.url_api, self._cache.cabeceras(self.url_api))
        if respuesta.estado == 304 and self._cache.tiene(self.url_api):
            return Resultado(alertas=list(self._cache.valor(self.url_api)), sin_cambios=True)
        if respuesta.estado != 200:
            raise FuenteNoDisponible(f"Aire Chile respondió {respuesta.estado} para {self.url_api}")
        try:
            datos = json.loads(respuesta.cuerpo)
        except ValueError as e:
            raise FuenteNoDisponible(f"Aire Chile: JSON ilegible: {e}") from e
        alertas = parsear(datos, self.reloj)
        self._cache.guardar(self.url_api, respuesta, alertas)
        return Resultado(alertas=alertas, sin_cambios=False)
