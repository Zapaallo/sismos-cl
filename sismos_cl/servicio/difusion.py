"""Del hilo del motor a los clientes SSE (asyncio), sin bloquear al motor.

- ``Puente``: se suscribe a ``Motor.al_avisar`` / ``al_alertar``. En el hilo
  del motor hace solo trabajo corto y local: registra la alerta en
  ``servicio_alertas`` y encola los webhooks (una inserción SQLite), y
  entrega el mensaje al ``Difusor`` con ``loop.call_soon_threadsafe``.
- ``Difusor``: vive en el *event loop*. Cada cliente tiene una cola acotada;
  si se llena (cliente lento), se vacía y se le deja un aviso de cierre: el
  cliente se reconecta con ``Last-Event-ID`` y se pone al día desde la base.
- ``flujo_sse``: el generador de un cliente: evento ``salud`` inicial, puesta
  al día desde la base, luego en vivo con *keepalive*.

Cursor SSE (campo ``id:``): ``a<aviso>.x<alerta>``, p. ej. ``a123.x45``. ``a``
es el último id de aviso entregado (``avisos.id``) y ``x`` el último id del
registro de alertas (``servicio_alertas.id``). Son dos secuencias
independientes y crecientes; el cursor lleva ambas para que al reconectar no
se pierda ninguna de las dos. Cada evento (también ``salud``) lleva el cursor
vigente tras él.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from sismos_cl.almacen import Almacen
from sismos_cl.servicio.registro import Registro, a_json, a_plano
from sismos_cl.servicio.webhooks import ColaWebhooks

logger = logging.getLogger(__name__)

AVISO = "aviso"
ALERTA = "alerta"
SALUD = "salud"
DESCONECTADO = "desconectado"
REINTENTO_MS = 5000

_CURSOR = re.compile(r"^(?:a(?P<a>\d+))?(?:[.,]?x(?P<x>\d+))?$")


@dataclass(frozen=True)
class CursorSSE:
    aviso: int = 0
    alerta: int = 0

    def texto(self) -> str:
        return f"a{self.aviso}.x{self.alerta}"

    @classmethod
    def leer(cls, texto: str, actual: CursorSSE) -> CursorSSE:
        """``a123.x45``; un componente que falta toma el valor ``actual`` (no
        se repasa esa secuencia). Un número solo (``123``) es un id de aviso."""
        texto = texto.strip()
        if texto.isdigit():
            return cls(int(texto), actual.alerta)
        m = _CURSOR.match(texto)
        if not texto or not m or (m["a"] is None and m["x"] is None):
            raise ValueError(f"cursor SSE inválido: {texto!r}")
        return cls(int(m["a"]) if m["a"] is not None else actual.aviso,
                   int(m["x"]) if m["x"] is not None else actual.alerta)


@dataclass(frozen=True)
class Mensaje:
    tipo: str              # aviso | alerta | salud
    seq: int | None        # avisos.id o servicio_alertas.id; None en salud
    datos: dict


class _Cliente:
    def __init__(self, maximo: int):
        self.cola: asyncio.Queue[Mensaje | None] = asyncio.Queue(maxsize=maximo)
        self.desbordado = False


class Difusor:
    def __init__(self, cola_max: int = 256):
        self.cola_max = cola_max
        self._clientes: set[_Cliente] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self.desbordes = 0

    def vincular(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def desvincular(self) -> None:
        self._loop = None

    @property
    def clientes(self) -> int:
        return len(self._clientes)

    def suscribir(self) -> _Cliente:
        cliente = _Cliente(self.cola_max)
        self._clientes.add(cliente)
        return cliente

    def desuscribir(self, cliente: _Cliente) -> None:
        self._clientes.discard(cliente)

    def publicar(self, mensaje: Mensaje) -> None:
        """Desde cualquier hilo. Nunca bloquea; sin *event loop* no hace nada."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        with contextlib.suppress(RuntimeError):   # el loop se cerró entre la revisión y la llamada
            loop.call_soon_threadsafe(self.difundir, mensaje)

    def difundir(self, mensaje: Mensaje) -> None:
        """En el hilo del *event loop*."""
        for cliente in list(self._clientes):
            if cliente.desbordado:
                continue
            try:
                cliente.cola.put_nowait(mensaje)
            except asyncio.QueueFull:
                # Cliente lento: se descarta lo pendiente (está en la base) y se
                # le deja la marca de cierre; se pondrá al día al reconectar.
                cliente.desbordado = True
                self.desbordes += 1
                while not cliente.cola.empty():
                    cliente.cola.get_nowait()
                cliente.cola.put_nowait(None)


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


class Puente:
    """Callbacks del motor (hilo del motor) → registro, webhooks y difusor."""

    def __init__(self, registro: Registro, difusor: Difusor, webhooks: ColaWebhooks,
                 reloj: Callable[[], datetime] = _ahora):
        self.registro = registro
        self.difusor = difusor
        self.webhooks = webhooks
        self.reloj = reloj

    def al_avisar(self, aviso: dict) -> None:
        datos = a_plano(aviso)
        if self.webhooks.activa:
            with self.registro.conexion() as c:
                self.webhooks.encolar(c, AVISO, f"a{datos['id']}", datos, self.reloj())
            self.webhooks.avisar()
        self.difusor.publicar(Mensaje(AVISO, int(datos["id"]), datos))

    def al_alertar(self, alerta: dict) -> None:
        datos = a_plano(alerta)
        ahora = self.reloj()
        with self.registro.conexion() as c:
            seq = self.registro.registrar_alerta(datos, ahora, c)
            self.webhooks.encolar(c, ALERTA, f"x{seq}", datos, ahora)
        self.webhooks.avisar()
        self.difusor.publicar(Mensaje(ALERTA, seq, datos))


def formatear(evento: str, cursor: CursorSSE | None, datos: dict, reintento_ms: int | None = None) -> str:
    lineas = []
    if reintento_ms is not None:
        lineas.append(f"retry: {reintento_ms}")
    lineas.append(f"event: {evento}")
    if cursor is not None:
        lineas.append(f"id: {cursor.texto()}")
    lineas.append(f"data: {a_json(datos)}")   # JSON en una línea: sin saltos
    return "\n".join(lineas) + "\n\n"


async def flujo_sse(difusor: Difusor, almacen: Almacen, registro: Registro, cursor_pedido: str | None,
                    salud: Callable[[], dict], keepalive_s: float = 20.0, duracion_max_s: float = 0.0,
                    lote: int = 200) -> AsyncIterator[str]:
    """Generador de un cliente SSE. ``cursor_pedido``: Last-Event-ID o ``?desde=``
    (ya validado con ``CursorSSE.leer``); ``None`` = solo lo nuevo."""
    # El cursor "actual" se lee ANTES de suscribirse: lo que llegue entre
    # ambos momentos queda en la base con id mayor y sale en la puesta al día;
    # lo que llegue después a la cola con id ≤ cursor se descarta (repetido).
    actual = await asyncio.to_thread(lambda: CursorSSE(almacen.ultimo_id_aviso(), registro.ultimo_id_alerta()))
    cursor = CursorSSE.leer(cursor_pedido, actual) if cursor_pedido else actual
    cliente = difusor.suscribir()
    try:
        yield formatear(SALUD, cursor, await asyncio.to_thread(salud), reintento_ms=REINTENTO_MS)

        # --- Puesta al día desde la base, por lotes ---------------------------
        while True:
            avisos = await asyncio.to_thread(almacen.avisos, cursor.aviso, lote)
            alertas = await asyncio.to_thread(registro.alertas_despues_de, cursor.alerta, lote)
            pendientes = [(a["creado_en"], 0, AVISO, a["id"], a) for a in avisos]
            pendientes += [(creado, 1, ALERTA, seq, d) for seq, creado, d in alertas]
            for _, _, tipo, seq, datos in sorted(pendientes, key=lambda p: (p[0], p[1], p[3])):
                cursor = replace(cursor, aviso=seq) if tipo == AVISO else replace(cursor, alerta=seq)
                yield formatear(tipo, cursor, a_plano(datos))
            if len(avisos) < lote and len(alertas) < lote:
                break

        # --- En vivo ------------------------------------------------------------
        inicio = time.monotonic()
        while True:
            espera = keepalive_s
            if duracion_max_s > 0:
                restante = duracion_max_s - (time.monotonic() - inicio)
                if restante <= 0:
                    yield formatear(DESCONECTADO, cursor, {"motivo": "duracion_maxima"})
                    return
                espera = min(espera, restante)
            try:
                mensaje = await asyncio.wait_for(cliente.cola.get(), timeout=espera)
            except TimeoutError:
                if duracion_max_s <= 0 or time.monotonic() - inicio < duracion_max_s:
                    yield ": keepalive\n\n"
                continue
            if mensaje is None:
                logger.info("sismos: cliente SSE lento desconectado en %s", cursor.texto())
                yield formatear(DESCONECTADO, cursor, {"motivo": "cliente_lento"})
                return
            if mensaje.tipo == AVISO:
                if mensaje.seq is None or mensaje.seq <= cursor.aviso:
                    continue
                cursor = replace(cursor, aviso=mensaje.seq)
            elif mensaje.tipo == ALERTA:
                if mensaje.seq is None or mensaje.seq <= cursor.alerta:
                    continue
                cursor = replace(cursor, alerta=mensaje.seq)
            yield formatear(mensaje.tipo, cursor, mensaje.datos)
    finally:
        difusor.desuscribir(cliente)
