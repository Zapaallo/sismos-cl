"""Fuente EMSC: SeismicPortal del Centro Sismológico Euro-Mediterráneo.

Datos bajo CC BY 4.0 (https://seismicportal.eu/terms.html); hay que citar
``ATRIBUCION`` en todo lo que se muestre.

Para Chile EMSC republica casi todo el catálogo del CSN (``auth=CSN``) y lo
recibe unos 45 s antes de que el CSN actualice sismologia.cl (medido en
docs/FUENTES_SISMOS.md). Para sismos M4+ puede reemplazar después la solución
del CSN por la suya o la de otra agencia (``auth=EMSC``, ``GFZ``...). La
agencia que calculó la solución queda en ``Reporte.autoridad``.

Hay dos formas de leerla:

- ``FuenteEMSC``: consulta el servicio FDSN (GeoJSON) cada 60 s con el
  rectángulo de Chile. Sin dependencias.
- ``EscuchaEMSC``: websocket de EMSC (push), en un hilo propio. Requiere el
  extra opcional ``sismos-cl[tiempo-real]`` (biblioteca ``websockets``). El
  motor la consulta como a cualquier fuente: ``consultar()`` entrega lo que
  llegó desde la última vez (``drenar()``).

EMSC no marca las soluciones como revisadas, así que ``revisado`` es siempre
False: es una fuente de primer aviso, no la confirmación.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.geo import REGION_CHILE, Region
from sismos_cl.modelos import Reporte
from sismos_cl.transporte import CacheCondicional, Cliente, ClienteHttp

logger = logging.getLogger(__name__)

FUENTE = "emsc"
ATRIBUCION = "EMSC-CSEM SeismicPortal, https://www.seismicportal.eu (CC BY 4.0)"
LICENCIA = "CC-BY-4.0"
URL_FDSN = "https://www.seismicportal.eu/fdsnws/event/1/query"
URL_WEBSOCKET = "wss://www.seismicportal.eu/standing_order/websocket"
URL_EVENTO = "https://www.seismicportal.eu/eventdetails.html?unid={unid}"

# Ventana normal de consulta y máxima al ponerse al día tras un corte.
VENTANA = timedelta(hours=24)
MAX_ATRAS = timedelta(days=7)
LIMITE = 1000

# Tipos de evento de EMSC que no son sismos (voladuras, explosiones, ...).
_NO_SISMOS = {"qb", "kx", "sb", "nt", "km", "ex", "sx"}


def _hora(texto: str) -> datetime:
    hora = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    return hora if hora.tzinfo else hora.replace(tzinfo=timezone.utc)


def reporte_desde_feature(f: dict) -> Reporte | None:
    """Un feature GeoJSON de EMSC (FDSN o websocket) a ``Reporte``.
    Devuelve None si no es un sismo; lanza KeyError/TypeError/ValueError si está mal formado."""
    p = f["properties"]
    if p.get("mag") is None or (p.get("evtype") or "").lower() in _NO_SISMOS:
        return None
    unid = str(p.get("unid") or f["id"])
    # La profundidad de ``geometry`` viene con signo negativo (cota); se usa la de ``properties``.
    profundidad = p.get("depth")
    return Reporte(
        fuente=FUENTE,
        id_fuente=unid,
        hora=_hora(p["time"]),
        lat=float(p["lat"]),
        lng=float(p["lon"]),
        magnitud=round(float(p["mag"]), 1),
        profundidad_km=abs(float(profundidad)) if profundidad is not None else None,
        tipo_magnitud=str(p["magtype"]) if p.get("magtype") else None,
        lugar=str(p["flynn_region"]).title() if p.get("flynn_region") else None,
        url=URL_EVENTO.format(unid=unid),
        revisado=False,
        actualizado=_hora(p["lastupdate"]) if p.get("lastupdate") else None,
        autoridad=str(p["auth"]) if p.get("auth") else None,
    )


def parsear(datos: dict, region: Region | None = REGION_CHILE) -> list[Reporte]:
    """Convierte un FeatureCollection de EMSC en reportes dentro de ``region``.
    Un registro malo se salta."""
    reportes = []
    for f in datos.get("features") or []:
        try:
            r = reporte_desde_feature(f)
        except (KeyError, TypeError, ValueError) as e:
            ident = f.get("id") if isinstance(f, dict) else f
            logger.warning("EMSC: registro ignorado (%s): %r", e, ident)
            continue
        if r is not None and (region is None or region.contiene(r.lat, r.lng)):
            reportes.append(r)
    return reportes


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


class FuenteEMSC(Fuente):
    """Consulta periódica al FDSN de EMSC con el rectángulo de la región."""

    nombre = FUENTE
    intervalo_s = 60.0
    atribucion = ATRIBUCION

    def __init__(self, cliente: Cliente | None = None, region: Region = REGION_CHILE,
                 magnitud_min: float | None = None, reloj: Callable[[], datetime] = _ahora):
        if region.bbox is None:
            raise ValueError("FuenteEMSC necesita una región con bbox")
        self.cliente = cliente or ClienteHttp()
        self.region = region
        self.magnitud_min = magnitud_min
        # Con ``minmag`` el FDSN tiene piso: lo que baja de él desaparece sin
        # haber sido borrado (ver ``Fuente.magnitud_minima_feed``).
        self.magnitud_minima_feed = magnitud_min
        self.reloj = reloj
        self._cache = CacheCondicional()

    def inicio(self, desde: datetime | None = None) -> datetime:
        """Desde cuándo se pide: 24 h, o más atrás si ``desde`` lo pide (tope 7 días).
        Se redondea a la hora para que la URL se repita y sirva el ETag."""
        ahora = self.reloj()
        inicio = ahora - VENTANA
        if desde is not None:
            inicio = min(inicio, max(desde.astimezone(timezone.utc), ahora - MAX_ATRAS))
        return inicio.replace(minute=0, second=0, microsecond=0)

    def url_para(self, desde: datetime | None = None) -> str:
        lat_min, lat_max, lng_min, lng_max = self.region.bbox
        parametros = {
            "format": "json",
            "starttime": self.inicio(desde).strftime("%Y-%m-%dT%H:%M:%S"),
            "minlat": lat_min, "maxlat": lat_max, "minlon": lng_min, "maxlon": lng_max,
            "orderby": "time",
            "limit": LIMITE,
        }
        if self.magnitud_min is not None:
            parametros["minmag"] = self.magnitud_min
        return f"{URL_FDSN}?{urlencode(parametros)}"

    def consultar(self, desde: datetime | None = None) -> Resultado:
        # La lista está completa desde ``inicio`` (salvo que llegue al límite):
        # así el motor puede retirar los eventos que EMSC borra o fusiona.
        inicio = self.inicio(desde)
        url = self.url_para(desde)
        respuesta = self.cliente.get(url, self._cache.cabeceras(url))
        if respuesta.estado == 304 and self._cache.tiene(url):
            reportes, ventana = self._cache.valor(url)
            return Resultado(reportes=list(reportes), sin_cambios=True, ventana_desde=ventana)
        if respuesta.estado == 204:
            # FDSN: sin eventos en la ventana.
            self._cache.conservar_solo(set())
            return Resultado(ventana_desde=inicio)
        if respuesta.estado != 200:
            raise FuenteNoDisponible(f"EMSC respondió {respuesta.estado} para {url}")
        try:
            datos = json.loads(respuesta.cuerpo)
        except ValueError as e:
            raise FuenteNoDisponible(f"EMSC: JSON ilegible: {e}") from e
        if not isinstance(datos, dict) or not isinstance(datos.get("features"), list):
            raise FuenteNoDisponible("EMSC: el JSON no es un FeatureCollection")
        reportes = parsear(datos, self.region)
        ventana = inicio if len(datos["features"]) < LIMITE else None
        self._cache.guardar(url, respuesta, (reportes, ventana))
        self._cache.conservar_solo({url})
        return Resultado(reportes=reportes, ventana_desde=ventana)


# --- Websocket (push) --------------------------------------------------------

def _conectar_websockets(url: str, ping_s: float):
    try:
        import websockets
    except ImportError as e:   # pragma: no cover - depende del entorno
        raise ImportError(
            "EscuchaEMSC necesita la biblioteca 'websockets': pip install 'sismos-cl[tiempo-real]'"
        ) from e
    return websockets.connect(url, ping_interval=ping_s, ping_timeout=ping_s * 2, max_size=2**20)


class EscuchaEMSC(Fuente):
    """Escucha el websocket de EMSC en un hilo y acumula los reportes de la región.

    El motor la trata como una fuente de intervalo corto: ``consultar()`` llama a
    ``drenar()``. Si el socket lleva más de ``tolerancia_s`` desconectado y no
    hay nada pendiente, ``consultar()`` lanza ``FuenteNoDisponible`` para que la
    salud de la fuente lo muestre (y conviene tener también ``FuenteEMSC``).

    ``al_recibir`` (opcional) se llama desde el hilo de la escucha con cada
    reporte, para quien quiera reaccionar sin esperar al motor.

    Los reportes salen con ``fuente="emsc"``, igual que los de ``FuenteEMSC``,
    para que el motor reconozca el mismo evento venga por donde venga; el
    nombre de la fuente (para salud e intervalos) es ``emsc_ws``.

    No conecta al crearse: arranca con ``iniciar()`` (lo llama
    ``Motor.iniciar``) o, si nadie lo hizo, en el primer ``consultar()``. Se
    detiene con ``detener()`` (lo llama ``Motor.detener``); después de eso
    ``consultar()`` no la vuelve a arrancar.
    """

    nombre = "emsc_ws"
    intervalo_s = 5.0
    atribucion = ATRIBUCION

    def __init__(self, region: Region | None = REGION_CHILE, url: str = URL_WEBSOCKET,
                 ping_s: float = 15.0, espera_min_s: float = 5.0, espera_max_s: float = 60.0,
                 tolerancia_s: float = 120.0, al_recibir: Callable[[Reporte], None] | None = None,
                 conectar: Callable[[str, float], object] = _conectar_websockets,
                 iniciar: bool = False):
        if conectar is _conectar_websockets:
            try:
                import websockets  # noqa: F401
            except ImportError as e:
                raise ImportError(
                    "EscuchaEMSC necesita la biblioteca 'websockets': pip install 'sismos-cl[tiempo-real]'"
                ) from e
        self.region = region
        self.url = url
        self.ping_s = ping_s
        self.espera_min_s = espera_min_s
        self.espera_max_s = espera_max_s
        self.tolerancia_s = tolerancia_s
        self.al_recibir = al_recibir
        self._conectar = conectar
        self._cola: queue.Queue[Reporte] = queue.Queue()
        self._parar = threading.Event()
        self._hilo: threading.Thread | None = None
        self._detenida = False
        self._bucle: asyncio.AbstractEventLoop | None = None
        self.conectado = False
        self.conexiones = 0
        self.ultimo_error: str | None = None
        self._desconectado_desde: float | None = time.monotonic()
        if iniciar:
            self.iniciar()

    # -- ciclo de vida --

    def iniciar(self) -> None:
        if self._hilo and self._hilo.is_alive():
            return
        self._parar.clear()
        self._detenida = False
        self._hilo = threading.Thread(target=self._correr, name="sismos-emsc-ws", daemon=True)
        self._hilo.start()

    def detener(self, espera_s: float = 5.0) -> None:
        self._detenida = True
        self._parar.set()
        if self._bucle is not None:
            with contextlib.suppress(RuntimeError):
                self._bucle.call_soon_threadsafe(lambda: None)
        if self._hilo is not None:
            self._hilo.join(espera_s)

    # -- datos --

    def procesar(self, trama: str | bytes) -> Reporte | None:
        """Lee una trama del websocket; si es un sismo de la región, lo encola."""
        try:
            mensaje = json.loads(trama)
            r = reporte_desde_feature(mensaje["data"])
        except (KeyError, TypeError, ValueError) as e:
            logger.warning("EMSC websocket: trama ignorada (%s)", e)
            return None
        if r is None or (self.region is not None and not self.region.contiene(r.lat, r.lng)):
            return None
        if "delete" in str(mensaje.get("action", "")).lower():
            # No documentado por EMSC; si llega, se trata como borrado.
            r = replace(r, eliminado=True)
        self._cola.put(r)
        if self.al_recibir is not None:
            try:
                self.al_recibir(r)
            except Exception:
                logger.exception("EMSC websocket: falló al_recibir")
        return r

    def drenar(self) -> Resultado:
        """Lo recibido desde la última llamada; de cada evento, solo su última versión."""
        ultimos: dict[str, Reporte] = {}
        while True:
            try:
                r = self._cola.get_nowait()
            except queue.Empty:
                break
            ultimos.pop(r.id_fuente, None)
            ultimos[r.id_fuente] = r
        reportes = list(ultimos.values())
        return Resultado(reportes=reportes, sin_cambios=not reportes)

    def consultar(self, desde: datetime | None = None) -> Resultado:
        # ``desde`` no aplica: el websocket no tiene historia. Para ponerse al
        # día tras un corte está FuenteEMSC.
        if self._hilo is None and not self._detenida:
            self.iniciar()          # arranque diferido: la primera consulta del motor
            return self.drenar()
        resultado = self.drenar()
        if resultado.reportes:
            return resultado
        if self._hilo is None or not self._hilo.is_alive():
            raise FuenteNoDisponible("EMSC websocket: la escucha no está corriendo")
        desde_corte = self._desconectado_desde
        if not self.conectado and desde_corte is not None and time.monotonic() - desde_corte > self.tolerancia_s:
            raise FuenteNoDisponible(f"EMSC websocket desconectado ({self.ultimo_error or 'sin detalle'})")
        return resultado

    # -- hilo --

    def _correr(self) -> None:
        self._bucle = asyncio.new_event_loop()
        try:
            self._bucle.run_until_complete(self._escuchar())
        finally:
            self._bucle.close()
            self._bucle = None

    async def _dormir(self, segundos: float) -> None:
        fin = time.monotonic() + segundos
        while not self._parar.is_set() and time.monotonic() < fin:
            await asyncio.sleep(min(0.2, max(0.0, fin - time.monotonic())))

    async def _escuchar(self) -> None:
        espera = self.espera_min_s
        while not self._parar.is_set():
            try:
                async with self._conectar(self.url, self.ping_s) as ws:
                    self.conectado = True
                    self.conexiones += 1
                    self._desconectado_desde = None
                    espera = self.espera_min_s
                    logger.info("EMSC websocket conectado")
                    while not self._parar.is_set():
                        try:
                            trama = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        except TimeoutError:
                            continue
                        self.procesar(trama)
            except ImportError:
                raise
            except Exception as e:
                self.ultimo_error = f"{type(e).__name__}: {e}"
                if not self._parar.is_set():
                    logger.warning("EMSC websocket: %s; reintento en %.0f s", self.ultimo_error, espera)
            finally:
                if self.conectado or self._desconectado_desde is None:
                    self._desconectado_desde = time.monotonic()
                self.conectado = False
            if self._parar.is_set():
                break
            await self._dormir(espera)
            espera = min(espera * 2, self.espera_max_s)
