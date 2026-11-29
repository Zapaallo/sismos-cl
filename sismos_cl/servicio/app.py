"""Servicio HTTP opcional (FastAPI): API de lectura, acuse, SSE y webhooks.

Requiere el extra ``servicio`` (``pip install "sismos-cl[servicio]"``). Ver
``docs/SERVICIO.md`` para el contrato completo.

``crear_app(config)`` arma el motor (con las fuentes por defecto) y lo arranca
con la app; para pruebas o integraciones se puede pasar ``motor=`` y
``iniciar_motor=False`` y llamar ``motor.paso()`` a mano.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import inspect
import logging
import math
from collections.abc import Callable, Iterable, Sequence
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from sismos_cl import __version__
from sismos_cl.almacen import Almacen
from sismos_cl.config import Config
from sismos_cl.frescura import evaluar_frescura
from sismos_cl.fuentes.base import Fuente
from sismos_cl.modelos import TipoAlerta
from sismos_cl.motor import Motor
from sismos_cl.reglas import PuntoInteres
from sismos_cl.relevancia import con_relevancia
from sismos_cl.servicio.ajustes import AjustesServicio
from sismos_cl.servicio.difusion import SALUD, CursorSSE, Difusor, Mensaje, Puente, flujo_sse
from sismos_cl.servicio.puntos import proveedor_archivo
from sismos_cl.servicio.redaccion import redactar
from sismos_cl.servicio.registro import ENTERO_MAX, Registro, a_plano, codificar_cursor, decodificar_cursor
from sismos_cl.servicio.validar import anotar_validacion
from sismos_cl.servicio.webhooks import ColaWebhooks, Enviador, crear_enviador, leer_redes

logger = logging.getLogger(__name__)

# autenticar(request) -> usuario (cualquier valor no None) o None. Puede ser async.
Autenticador = Callable[[Request], Any]
OrigenPuntos = Sequence[PuntoInteres] | Callable[[], Iterable[PuntoInteres]]

_ANONIMO = object()
# Tiempos de apagado (s): la suma queda bajo el stop_grace_period del compose (30 s).
DETENER_MOTOR_S = 10.0
DETENER_WEBHOOKS_S = 5.0


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _digest(texto: str) -> bytes:
    return hashlib.sha256(texto.encode("utf-8")).digest()


def leer_bbox(texto: str) -> tuple[float, float, float, float]:
    """``"lat_min,lat_max,lng_min,lng_max"`` (mismo orden que ``SISMOS_REGION_BBOX``)."""
    try:
        partes = tuple(float(p) for p in texto.split(","))
    except ValueError:
        raise ValueError("bbox: se esperan 4 números lat_min,lat_max,lng_min,lng_max") from None
    if len(partes) != 4 or not all(math.isfinite(p) for p in partes):
        raise ValueError("bbox: se esperan 4 números lat_min,lat_max,lng_min,lng_max")
    lat_min, lat_max, lng_min, lng_max = partes
    if not (-90 <= lat_min <= lat_max <= 90 and -180 <= lng_min <= lng_max <= 180):
        raise ValueError("bbox fuera de rango o invertido")
    return lat_min, lat_max, lng_min, lng_max


def ciclo_de_vida(app: FastAPI):
    """Context manager asíncrono que arranca y detiene lo que la app necesita
    (motor, webhooks, difusor SSE, tareas de salud). Sirve para montar la app
    dentro de otra: el *lifespan* de una sub-app montada no corre solo.

    Ejemplo::

        sismos = crear_app(config)

        @asynccontextmanager
        async def lifespan(anfitriona):
            async with ciclo_de_vida(sismos):
                yield

        anfitriona = FastAPI(lifespan=lifespan)
        anfitriona.mount("/sismos", sismos)

    Es idempotente: si el lifespan propio ya lo inició, no hace nada.
    """
    return app.state.ciclo_de_vida(app)


def cerrar_streams(app: FastAPI) -> None:
    """Cierra los streams SSE abiertos (cada cliente recibe ``desconectado``
    con motivo ``apagado``). Llamar al recibir la señal de apagado, antes de
    que el servidor espere a las conexiones abiertas. Seguro desde cualquier
    hilo."""
    app.state.difusor.cerrar_desde_hilo()


class Acuse(BaseModel):
    por: str | None = Field(default=None, max_length=200)


def crear_app(
    config: Config | None = None,
    puntos_provider: OrigenPuntos | None = None,
    autenticar: Autenticador | None = None,
    *,
    ajustes: AjustesServicio | None = None,
    motor: Motor | None = None,
    fuentes: Sequence[Fuente] | None = None,
    iniciar_motor: bool = True,
    enviar_webhook: Enviador | None = None,
    reloj: Callable[[], datetime] = _ahora,
    documentacion: bool | None = None,
    acuse_por_usuario: bool = False,
) -> FastAPI:
    """App FastAPI lista para ``uvicorn``.

    - ``puntos_provider``: lista de ``PuntoInteres`` o función que la devuelve
      (el motor la relee cada ``recarga_puntos_s``). Si falta, se usa el
      archivo ``SISMOS_PUNTOS`` (``ajustes.ruta_puntos``). Se ignora si se pasa ``motor``.
    - ``autenticar``: ``(request) -> usuario | None``. Reemplaza al token
      estático; ``None`` = 401. Aplica a todo salvo ``/salud``.
    - ``ajustes``: por defecto ``AjustesServicio.desde_entorno()``.
    - ``documentacion``: publica ``/docs``, ``/redoc`` y ``/openapi.json``. Por
      defecto (``None``) solo si no hay autenticación configurada (ni
      ``autenticar`` ni token): con autenticación se ocultan.
    - ``acuse_por_usuario``: el acuse queda a nombre del usuario autenticado
      (``str(usuario)``) y se ignora ``por`` del cuerpo. Útil con ``autenticar``.

    Para montarla dentro de otra app FastAPI (cuyo *lifespan* no corre el de
    esta), ver ``ciclo_de_vida`` y ``cerrar_streams``.
    """
    config = config or Config.desde_entorno()
    ajustes = ajustes or AjustesServicio.desde_entorno()

    if motor is None:
        origen: OrigenPuntos = ()
        if puntos_provider is not None:
            origen = puntos_provider
        elif ajustes.ruta_puntos:
            origen = proveedor_archivo(ajustes.ruta_puntos)
        motor = Motor(Almacen(config.ruta_db), fuentes=fuentes, puntos=origen, config=config, reloj=reloj)
    almacen = motor.almacen
    registro = Registro(almacen)
    webhooks = ColaWebhooks(
        registro, ajustes.webhooks, ajustes.webhook_secreto,
        enviar=enviar_webhook or crear_enviador(leer_redes(ajustes.webhook_redes_permitidas)),
        reloj=reloj, max_intentos=ajustes.webhook_max_intentos, espera_base_s=ajustes.webhook_espera_base_s,
        espera_max_s=ajustes.webhook_espera_max_s, timeout_s=ajustes.webhook_timeout_s)
    difusor = Difusor(ajustes.sse_cola_max)
    relevancia = motor.config.relevancia()
    puente = Puente(registro, difusor, webhooks, reloj, puntos=lambda: motor.puntos, relevancia=relevancia)
    motor.suscribir_avisos(puente.al_avisar)
    motor.suscribir_alertas(puente.al_alertar)
    # Lo que el motor confirmó y el servicio no alcanzó a registrar (caída).
    puente.reconciliar()

    def salud() -> dict:
        fuentes_salud = {}
        por_nombre = {f.nombre: f for f in motor.fuentes}
        ahora = reloj()
        for nombre, s in motor.salud().items():
            fuente = por_nombre.get(nombre)
            fuentes_salud[nombre] = {
                "ultimo_ok": s["ultimo_ok"], "ultimo_intento": s["ultimo_intento"],
                "proximo_intento": s["proximo_intento"], "atrasada": s["atrasada"],
                "fallos_consecutivos": s["fallos_consecutivos"], "error": redactar(s["error"]),
                "atribucion": s["atribucion"],
                "frescura": evaluar_frescura(s["ultimo_ok"], ahora, motor.intervalo(fuente))
                if fuente is not None else None,
            }
        if not fuentes_salud or all(f["ultimo_ok"] is None for f in fuentes_salud.values()):
            estado = "iniciando"
        elif any(f["atrasada"] for f in fuentes_salud.values()):
            estado = "degradado"
        else:
            estado = "ok"
        return a_plano({
            "estado": estado,
            "version": __version__,
            "motor_activo": motor.activo,
            "puntos": len(motor.puntos),   # sin releer el proveedor
            "puntos_error": motor.error_puntos is not None,
            "fuentes": fuentes_salud,
            "webhooks": webhooks.resumen() if webhooks.activa else None,
            "clientes_sse": difusor.clientes,
            "atribuciones": motor.atribuciones(),
        })

    def firma_salud(s: dict) -> tuple:
        return (s["estado"], s["motor_activo"], s["puntos_error"],
                tuple(sorted((n, f["atrasada"], f["fallos_consecutivos"] > 0) for n, f in s["fuentes"].items())))

    async def vigilar() -> None:
        """Emite ``salud`` cuando cambia, reconcilia el registro (red de seguridad
        si falló un callback) y lo purga cada hora."""
        anterior = None
        ultima_purga = 0.0
        loop = asyncio.get_running_loop()
        while True:
            try:
                s = await asyncio.to_thread(salud)
                if anterior is not None and firma_salud(s) != anterior:
                    difusor.difundir(Mensaje(SALUD, None, s))
                anterior = firma_salud(s)
                await asyncio.to_thread(puente.reconciliar)
                if loop.time() - ultima_purga >= 3600:
                    await asyncio.to_thread(registro.purgar, reloj(), ajustes.retencion_registro_dias)
                    ultima_purga = loop.time()
            except Exception:
                logger.exception("sismos: falló la revisión de salud del servicio")
            await asyncio.sleep(ajustes.salud_cada_s)

    corriendo = {"activo": False}

    @asynccontextmanager
    async def ciclo(_app: FastAPI | None = None):
        if corriendo["activo"]:   # ya lo inició otro (lifespan propio o el de la app anfitriona)
            yield
            return
        corriendo["activo"] = True
        difusor.vincular(asyncio.get_running_loop(), puente.cursor_actual())
        webhooks.iniciar()
        if iniciar_motor:
            motor.iniciar()
        tarea = asyncio.create_task(vigilar())
        try:
            yield
        finally:
            difusor.cerrar()   # por si el servidor no avisó antes (ver cli.Servidor)
            tarea.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await tarea
            if iniciar_motor:
                await asyncio.to_thread(motor.detener, DETENER_MOTOR_S)
            await asyncio.to_thread(webhooks.detener, DETENER_WEBHOOKS_S)
            difusor.desvincular()
            corriendo["activo"] = False

    if documentacion is None:
        documentacion = autenticar is None and not ajustes.token
    rutas_doc = {} if documentacion else {"docs_url": None, "redoc_url": None, "openapi_url": None}
    app = FastAPI(title="sismos-cl", version=__version__, lifespan=ciclo,
                  description="Sismos, tsunamis y alertas de Chile. No reemplaza los canales oficiales.",
                  **rutas_doc)
    app.state.ciclo_de_vida = ciclo
    app.state.motor = motor
    app.state.registro = registro
    app.state.webhooks = webhooks
    app.state.difusor = difusor
    app.state.puente = puente
    app.state.salud = salud
    if ajustes.cors_origenes:
        from fastapi.middleware.cors import CORSMiddleware
        app.add_middleware(CORSMiddleware, allow_origins=list(ajustes.cors_origenes), allow_credentials=False,
                           allow_methods=["GET", "POST"],
                           allow_headers=["Authorization", "Content-Type", "Last-Event-ID"])

    # --- Autenticación ---------------------------------------------------------

    autenticar_async = autenticar is not None and inspect.iscoroutinefunction(autenticar)

    async def _usuario(request: Request, token_en_url: bool = False) -> Any:
        if autenticar is not None:
            # Un autenticador síncrono puede hacer E/S: se corre fuera del event loop.
            if autenticar_async:
                usuario = await autenticar(request)
            else:
                usuario = await asyncio.to_thread(autenticar, request)
            if inspect.isawaitable(usuario):
                usuario = await usuario
            if usuario is None:
                raise HTTPException(401, "no autorizado", headers={"WWW-Authenticate": "Bearer"})
            return usuario
        if not ajustes.token:
            return _ANONIMO
        dado = ""
        cabecera = request.headers.get("authorization", "")
        if cabecera[:7].lower() == "bearer ":
            dado = cabecera[7:].strip()
        if not dado and token_en_url and ajustes.sse_token_en_url:
            dado = request.query_params.get("token", "")
        # Resúmenes de largo fijo: la comparación no filtra el largo del token.
        if not dado or not hmac.compare_digest(_digest(dado), _digest(ajustes.token)):
            raise HTTPException(401, "no autorizado", headers={"WWW-Authenticate": "Bearer"})
        return "token"

    async def lector(request: Request) -> Any:
        return await _usuario(request)

    async def lector_stream(request: Request) -> Any:
        return await _usuario(request, token_en_url=True)

    async def escritor(request: Request) -> Any:
        usuario = await _usuario(request)
        if usuario is _ANONIMO:
            raise HTTPException(403, "escritura deshabilitada: configure SISMOS_TOKEN o un autenticador")
        return usuario

    # --- Endpoints -------------------------------------------------------------

    @app.get("/salud")
    def get_salud() -> dict:
        return salud()

    @app.get("/eventos", dependencies=[Depends(lector)])
    def get_eventos(horas: float = Query(24, gt=0, le=24 * 800), min_magnitud: float | None = None,
                    limite: int = Query(100, ge=1, le=500), cursor: str | None = None,
                    bbox: str | None = Query(None, max_length=100)) -> dict:
        try:
            pos = decodificar_cursor(cursor) if cursor else None
            caja = leer_bbox(bbox) if bbox else None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        eventos, siguiente = almacen.listar_eventos(reloj() - timedelta(hours=horas), min_magnitud=min_magnitud,
                                                    limite=limite, cursor=pos, bbox=caja)
        return a_plano({"eventos": eventos, "siguiente": codificar_cursor(siguiente)})

    @app.get("/eventos/{evento_id}", dependencies=[Depends(lector)])
    def get_evento(evento_id: int = Path(ge=1, le=ENTERO_MAX)) -> dict:
        evento = almacen.evento(evento_id)
        if evento is None:
            raise HTTPException(404, "evento no encontrado")
        evento["avisos"] = almacen.avisos_de_evento(evento_id)
        return a_plano(evento)

    @app.get("/avisos", dependencies=[Depends(lector)])
    def get_avisos(desde_id: int | None = Query(None, ge=0, le=ENTERO_MAX),
                   limite: int = Query(100, ge=1, le=500), sin_acusar: bool = False) -> dict:
        # ``ultimo_id`` se lee antes y se descartan los avisos posteriores: la
        # respuesta es una foto coherente aunque el motor inserte en medio.
        ultimo = almacen.ultimo_id_aviso()
        avisos = [a for a in almacen.avisos(despues_de=desde_id, limite=limite, sin_acusar=sin_acusar)
                  if a["id"] <= ultimo]
        return a_plano({"avisos": avisos, "ultimo_id": ultimo})

    @app.post("/avisos/{aviso_id}/acuse")
    def post_acuse(aviso_id: int = Path(ge=1, le=ENTERO_MAX), cuerpo: Acuse | None = None,
                   usuario: Any = Depends(escritor)) -> dict:  # noqa: B008 (closure: no sirve Annotated)
        pedido = None if acuse_por_usuario else (cuerpo.por if cuerpo else None)
        por = pedido or str(usuario)
        if almacen.acusar_aviso(aviso_id, por, reloj()):
            aviso = almacen.aviso(aviso_id) or {}
            return {"id": aviso_id, "acusado": True, "acusado_por": aviso.get("acusado_por"),
                    "acusado_en": aviso.get("acusado_en")}
        aviso = almacen.aviso(aviso_id)
        if aviso is None:
            raise HTTPException(404, "aviso no encontrado")
        raise HTTPException(409, {"mensaje": "el aviso ya estaba acusado", "acusado_por": aviso["acusado_por"],
                                  "acusado_en": aviso["acusado_en"]})

    @app.get("/alertas", dependencies=[Depends(lector)])
    def get_alertas(vigentes: bool = True, tipo: TipoAlerta | None = None,
                    fuente: str | None = Query(None, max_length=200,
                                               description="Fuentes separadas por coma, p.ej. senapred,conaf"),
                    limite: int = Query(200, ge=1, le=1000)) -> dict:
        fuentes = [f.strip() for f in (fuente or "").split(",") if f.strip()]
        alertas = almacen.alertas(solo_vigentes=vigentes, ahora=reloj(), fuentes=fuentes,
                                  limite=limite if tipo is None else 5000)
        if tipo is not None:
            alertas = [a for a in alertas if a["tipo"] == tipo.value][:limite]
        puntos = motor.puntos   # los vigentes, sin releer el origen
        ahora = reloj()
        return a_plano({"alertas": [anotar_validacion(con_relevancia(a, puntos, relevancia), ahora, almacen)
                                    for a in alertas]})

    @app.get("/stream", dependencies=[Depends(lector_stream)])
    async def get_stream(request: Request, desde: str | None = Query(None, max_length=60)) -> StreamingResponse:
        # Last-Event-ID (reconexión automática del navegador) manda sobre ?desde=; vacío = ausente.
        pedido = (request.headers.get("last-event-id") or "").strip() or (desde or "").strip() or None
        if pedido:
            try:
                if len(pedido) > 60:
                    raise ValueError("cursor SSE demasiado largo")
                CursorSSE.leer(pedido, CursorSSE())
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
        generador = flujo_sse(difusor, almacen, registro, pedido, salud, keepalive_s=ajustes.sse_keepalive_s,
                              duracion_max_s=ajustes.sse_duracion_max_s, lote=ajustes.sse_lote_ponerse_al_dia)
        return StreamingResponse(generador, media_type="text/event-stream", headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        })

    return app
