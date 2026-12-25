"""Fuente DGA: estaciones hidrométricas en alerta de crecida, según la
Dirección General de Aguas (DGA, Ministerio de Obras Públicas).

Canal (revisado en vivo, 29-nov-2026):

La red hidrometeorológica de la DGA publica el estado de alerta de cada
estación en una capa ArcGIS MapServer pública (solo consulta, sin clave):

    https://rest-sit.mop.gob.cl/arcgis/rest/services/DGA/ALERTAS/MapServer/0

Cada registro (geometría de punto, ``x``=lon, ``y``=lat) combina los datos de
la estación (``CODBNA``, ``NOMBRERED``, ``CODCOMUNA``) con su última medición
de la vista de alertas (``mod_fechra``, ``mod_indale``, ``mod_valor``,
``mod_alerta``). Los nombres de campo vienen con prefijo de esquema (p. ej.
``SITMOP_PROD.SDE.V_DGA_GIS_ALERTAS.mod_indale``); se leen por el sufijo tras
el último punto, porque el prefijo podría cambiar.

``mod_indale`` es el nivel de alerta: 0 = sin alerta, 1 = Azul, 2 = Amarilla,
3 = Roja. La vista trae hasta dos filas por estación (sus dos últimas
lecturas); se conserva solo la más reciente por ``CODBNA`` (la de mayor
``mod_fechra``) y se emite alerta solo si esa lectura está en nivel >= 1. Así,
una estación que vuelve al nivel 0 deja de emitir aunque su lectura anterior
estuviera en alerta.

**Horas**: ``mod_fechra`` llega como milisegundos de época, pero (como en la
capa de CONAF) parece ser hora oficial de Chile guardada como si fuera UTC; se
convierte como hora local de ``America/Santiago``. Es un supuesto sin
confirmar documentalmente.

**Paginación**: ``maxRecordCount`` es 1000 y la capa tiene ~1024 filas, pero
no admite ``resultOffset``/``resultRecordCount`` (los ignora) ni ``orderBy``.
Se pide primero la lista completa de ``OBJECTID`` (``returnIdsOnly``, sin
tope), se ordena y se consulta por tramos con ``OBJECTID`` entre dos valores
(URL corta: el proxy rechaza consultas largas, p. ej. un ``IN`` de 1000 ids).

Ciclo de vida (sin estado de negocio ni de transporte por estación): la capa
no publica cancelaciones. Cada estación en alerta se emite ``VIGENTE`` con su
``identificador`` estable ``dga-<CODBNA>``; cuando vuelve a la normalidad
desaparece del resultado y el almacén la da por cancelada por ausencia. Es el
mismo criterio que CONAF usa ante un registro que deja de aparecer (descartarlo
sin inventar una cancelación).
"""

from __future__ import annotations

import json
import logging
import urllib.parse
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sismos_cl.division import comuna_de
from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta
from sismos_cl.transporte import CacheCondicional, Cliente, ClienteHttp

logger = logging.getLogger(__name__)

FUENTE = "dga"
ATRIBUCION = "DGA - Dirección General de Aguas, Ministerio de Obras Públicas"
URL_PAGINA = "https://dga.mop.gob.cl"
URL_CAPA = ("https://rest-sit.mop.gob.cl/arcgis/rest/services/"
            "DGA/ALERTAS/MapServer/0")

ZONA_CHILE = ZoneInfo("America/Santiago")

# Radio de la huella del punto: la DGA publica la ubicación de la estación, no
# una zona inundable, así que es solo una huella aproximada alrededor del río.
RADIO_KM = 5.0

# Nivel de alerta (mod_indale) -> nombre. El 0 ("sin alerta") no emite.
NIVELES = {1: "azul", 2: "amarilla", 3: "roja"}

# Campos (por su sufijo tras el último punto) sin los cuales no se puede armar
# la alerta: si faltan, la capa cambió de estructura y se avisa como no disponible.
CAMPOS_REQUERIDOS = ("CODBNA", "NOMBRERED", "mod_fechra", "mod_indale", "mod_valor", "mod_alerta")

# Debajo de maxRecordCount (1000) con holgura: un tramo de N OBJECTID puede
# traer hasta ~2N filas (la vista tiene hasta 2 lecturas por estación), así que
# 450 ids caben en una página aunque cada id traiga sus dos filas.
TAMANO_PAGINA = 450
MAX_PAGINAS = 40          # 40 x 450 ids: muy por encima de la red completa


def local_a_utc(ms) -> datetime | None:
    """Milisegundos de la capa (hora de Chile disfrazada de UTC) -> UTC real.
    Supuesto sin confirmar, igual que en la capa de CONAF."""
    if ms is None:
        return None
    try:
        ingenua = datetime(1970, 1, 1) + timedelta(milliseconds=float(ms))
    except (OverflowError, ValueError, OSError):   # valor corrupto fuera de rango
        return None
    return ingenua.replace(tzinfo=ZONA_CHILE).astimezone(timezone.utc)


def momento(valor) -> datetime | None:
    """``mod_fechra`` -> UTC. Acepta milisegundos de época (número o texto) y,
    por tolerancia, una fecha ISO (sin zona = hora de Chile)."""
    if valor is None:
        return None
    if isinstance(valor, (int, float)):
        return local_a_utc(valor)
    texto = str(valor).strip()
    if not texto:
        return None
    try:
        return local_a_utc(float(texto))
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZONA_CHILE)
    return dt.astimezone(timezone.utc)


def _texto(valor) -> str | None:
    if valor is None:
        return None
    texto = str(valor).strip()
    return texto or None


def _entero(valor) -> int:
    try:
        return int(valor)
    except (TypeError, ValueError):
        return 0


def _flotante(valor) -> float | None:
    try:
        return round(float(valor), 3) if valor is not None else None
    except (TypeError, ValueError):
        return None


def _hora_chile(dt: datetime | None) -> str | None:
    return dt.astimezone(ZONA_CHILE).strftime("%d-%m-%Y %H:%M") if dt else None


def _desprefijar(atributos: dict) -> dict:
    """Quita el prefijo de esquema de cada campo ("...V_DGA_GIS_ALERTAS.mod_indale"
    -> "mod_indale"), quedándose con el sufijo tras el último punto."""
    return {str(clave).rsplit(".", 1)[-1]: valor for clave, valor in atributos.items()}


def convertir(atributos: dict, geometria: dict) -> Alerta:
    """Un registro (atributos ya sin prefijo + geometría) -> ``Alerta`` de
    crecida. Lanza KeyError, TypeError o ValueError si el registro no sirve."""
    codbna = _texto(atributos["CODBNA"])
    if not codbna:
        raise ValueError("sin CODBNA")
    nivel_num = _entero(atributos["mod_indale"])
    nivel = NIVELES.get(nivel_num) or f"nivel {nivel_num}"
    red = _texto(atributos.get("NOMBRERED")) or f"estación {codbna}"
    valor = _flotante(atributos.get("mod_valor"))
    umbral = _flotante(atributos.get("mod_alerta"))
    lat, lng = float(geometria["y"]), float(geometria["x"])
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise ValueError(f"coordenadas fuera de rango: {lat}, {lng}")
    medido = momento(atributos.get("mod_fechra"))
    if medido is None:
        raise ValueError("sin fecha de medición")
    codcomuna = _texto(atributos.get("CODCOMUNA"))
    ubicacion = comuna_de(lat, lng)
    comuna, region = ubicacion if ubicacion else (None, None)
    lugar = ", ".join(x for x in (comuna, region) if x) or None

    partes = [f"Nivel {nivel}."]
    if valor is not None and umbral is not None:
        partes.append(f"Valor medido: {valor:g} (umbral {umbral:g}).")
    partes.append(f"Estación: {red}" + (f", {lugar}" if lugar else "") + ".")
    partes.append(f"Medición: {_hora_chile(medido)} (hora de Chile).")

    return Alerta(
        fuente=FUENTE,
        identificador=f"dga-{codbna}",
        tipo=TipoAlerta.METEOROLOGICA,
        estado=EstadoAlerta.VIGENTE,
        titulo=f"Alerta {nivel} de crecida — {red}",
        emitida=medido,
        nivel=nivel,
        descripcion=" ".join(partes),
        areas=(Area(
            descripcion=lugar,
            circulos=((lat, lng, RADIO_KM),),
            regiones=(region,) if region else (),
            comunas=(comuna,) if comuna else (),
        ),),
        url=URL_PAGINA,
        extra={
            "codbna": codbna,
            "red": red,
            "nivel_num": nivel_num,
            "valor": valor,
            "umbral": umbral,
            "codcomuna": codcomuna,
            "comuna": comuna,
            "region": region,
            "lat": lat,
            "lng": lng,
            "medido": medido.isoformat(),
            "oficial": True,
            "atribucion": ATRIBUCION,
        },
    )


def parsear(datos) -> list[Alerta]:
    """Respuesta JSON de la capa -> alertas. Se queda con la lectura más
    reciente por estación y emite solo las de nivel >= 1. Lanza
    ``FuenteNoDisponible`` si la estructura no es la esperada; un registro malo
    se salta. Una red sin ninguna estación en alerta devuelve lista vacía."""
    if not isinstance(datos, dict):
        raise FuenteNoDisponible("DGA: la respuesta no es un objeto JSON")
    if "error" in datos:
        error = datos["error"] if isinstance(datos["error"], dict) else {}
        raise FuenteNoDisponible(f"DGA: la capa respondió error {error.get('code')}: {error.get('message')}")
    features = datos.get("features")
    if not isinstance(features, list):
        raise FuenteNoDisponible("DGA: la respuesta no trae 'features'")
    campos = datos.get("fields")
    if isinstance(campos, list):
        sufijos = {str(c.get("name", "")).rsplit(".", 1)[-1] for c in campos if isinstance(c, dict)}
        faltan = [c for c in CAMPOS_REQUERIDOS if c not in sufijos]
        if faltan:
            raise FuenteNoDisponible(f"DGA: la capa cambió de estructura, faltan campos {faltan}")

    # Una sola lectura (la más reciente) por estación. Si dos filas de la misma
    # estación comparten ``mod_fechra``, desempata el OBJECTID mayor (más nuevo).
    recientes: dict[str, tuple[datetime | None, int, dict, dict]] = {}
    for f in features:
        if not isinstance(f, dict):
            continue
        crudos = f.get("attributes")
        if not isinstance(crudos, dict):
            continue
        atributos = _desprefijar(crudos)
        codbna = _texto(atributos.get("CODBNA"))
        if not codbna:
            continue
        try:
            cuando = momento(atributos.get("mod_fechra"))
        except (OverflowError, ValueError, TypeError):
            cuando = None
        oid = _entero(atributos.get("OBJECTID"))
        previo = recientes.get(codbna)
        if previo is None or (cuando is not None and (previo[0] is None
                              or (cuando, oid) >= (previo[0], previo[1]))):
            recientes[codbna] = (cuando, oid, atributos, f.get("geometry") or {})

    alertas, con_alerta = [], 0
    for codbna, (_, _oid, atributos, geometria) in recientes.items():
        if _entero(atributos.get("mod_indale")) < 1:
            continue
        con_alerta += 1
        try:
            alertas.append(convertir(atributos, geometria))
        except (KeyError, TypeError, ValueError) as e:
            logger.warning("DGA: registro ignorado (%s): %r", e, codbna)
    if con_alerta and not alertas:
        raise FuenteNoDisponible("DGA: ninguna estación en alerta se pudo leer (¿cambió la estructura?)")
    return alertas


def _tramos(ids: list[int]) -> list[list[int]]:
    """Divide los OBJECTID ordenados en tramos de a lo más ``TAMANO_PAGINA``
    (cada tramo cabe en una página de la capa)."""
    tramos = [ids[i:i + TAMANO_PAGINA] for i in range(0, len(ids), TAMANO_PAGINA)]
    if len(tramos) > MAX_PAGINAS:
        logger.warning("DGA: %d tramos, se recorta a %d", len(tramos), MAX_PAGINAS)
        tramos = tramos[:MAX_PAGINAS]
    return tramos


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


class FuenteDga(Fuente):
    nombre = FUENTE
    # La red se refresca cada ~30 min; no tiene sentido consultar más seguido.
    intervalo_s = 300.0
    atribucion = ATRIBUCION

    def __init__(self, cliente: Cliente | None = None, url_capa: str = URL_CAPA,
                 reloj: Callable[[], datetime] = _ahora):
        self.cliente = cliente or ClienteHttp()
        self.url_capa = url_capa.rstrip("/")
        self.reloj = reloj
        self._cache = CacheCondicional()

    def url_ids(self) -> str:
        return f"{self.url_capa}/query?" + urllib.parse.urlencode(
            {"where": "1=1", "returnIdsOnly": "true", "f": "json"})

    def url_consulta(self, desde_id: int, hasta_id: int) -> str:
        parametros = {
            "where": f"OBJECTID>={desde_id} AND OBJECTID<={hasta_id}",
            "outFields": "*",
            "outSR": "4326",
            "returnGeometry": "true",
            "f": "json",
        }
        return f"{self.url_capa}/query?{urllib.parse.urlencode(parametros)}"

    def _pedir(self, url: str) -> tuple[dict, bool]:
        """Devuelve (datos JSON, sin_cambios). 304 reutiliza el valor cacheado."""
        respuesta = self.cliente.get(url, self._cache.cabeceras(url))
        if respuesta.estado == 304 and self._cache.tiene(url):
            return self._cache.valor(url), True
        if respuesta.estado != 200:
            raise FuenteNoDisponible(f"DGA respondió {respuesta.estado} para {url}")
        try:
            datos = json.loads(respuesta.cuerpo)
        except ValueError as e:
            raise FuenteNoDisponible(f"DGA: JSON ilegible: {e}") from e
        if isinstance(datos, dict) and "error" in datos:
            error = datos["error"] if isinstance(datos["error"], dict) else {}
            raise FuenteNoDisponible(f"DGA: la capa respondió error {error.get('code')}: {error.get('message')}")
        self._cache.guardar(url, respuesta, datos)
        return datos, False

    def _ids(self) -> tuple[list[int], bool]:
        datos, igual = self._pedir(self.url_ids())
        ids = datos.get("objectIds") if isinstance(datos, dict) else None
        if ids is None:
            return [], igual          # capa vacía: ArcGIS devuelve objectIds: null
        if not isinstance(ids, list):
            raise FuenteNoDisponible("DGA: la capa no devolvió 'objectIds'")
        try:
            return sorted(int(i) for i in ids), igual
        except (TypeError, ValueError) as e:
            raise FuenteNoDisponible(f"DGA: 'objectIds' con valores no numéricos: {e}") from e

    def consultar(self, desde: datetime | None = None) -> Resultado:
        ids, sin_cambios = self._ids()
        urls = {self.url_ids()}
        features: list[dict] = []
        campos = None
        for tramo in _tramos(ids):
            url = self.url_consulta(tramo[0], tramo[-1])
            urls.add(url)
            datos, igual = self._pedir(url)
            sin_cambios = sin_cambios and igual
            if not isinstance(datos, dict) or not isinstance(datos.get("features"), list):
                raise FuenteNoDisponible("DGA: una página no trae 'features'")
            if datos.get("exceededTransferLimit"):
                logger.warning("DGA: página truncada por la capa (tramo %s-%s)", tramo[0], tramo[-1])
            features.extend(datos["features"])
            if campos is None:
                campos = datos.get("fields")
        self._cache.conservar_solo(urls)

        alertas = parsear({"features": features, "fields": campos})
        # Sin duplicados si un mismo CODBNA quedara en dos tramos (no debería).
        unicas = {a.identificador: a for a in alertas}
        return Resultado(alertas=list(unicas.values()), sin_cambios=sin_cambios)
