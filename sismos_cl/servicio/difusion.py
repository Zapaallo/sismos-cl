"""Del hilo del motor a los clientes SSE (asyncio), sin bloquear al motor.

- ``Puente``: se suscribe a ``Motor.al_avisar`` / ``al_alertar``, pero no usa
  el contenido del callback: lo toma como señal para **reconciliar** contra
  el almacén. Lee los avisos posteriores a su marca de agua y las versiones de
  alertas aún no registradas y, en **una** transacción, las anota en
  ``servicio_alertas``, encola los webhooks y avanza la marca. Todo es
  idempotente: si el proceso muere entre la confirmación del motor y este
  registro, la reconciliación del arranque (o la periódica) lo recupera, y
  si dos pasos del motor notifican fuera de orden, se publica igual en orden
  de id. Después entrega los mensajes al ``Difusor`` con
  ``loop.call_soon_threadsafe``. Cada alerta se registra (y se difunde)
  con ``afectados``, ``relevante`` y ``confirmada`` en el primer nivel,
  calculados con los puntos de interés vigentes del motor al registrarla
  (ver ``relevancia.con_relevancia``).
- ``Difusor``: vive en el *event loop*. Guarda el cursor de lo último
  difundido; cada cliente tiene una cola acotada; si se llena (cliente lento),
  se vacía y se le deja una marca de cierre: el cliente se reconecta con
  ``Last-Event-ID`` y se pone al día desde la base. ``cerrar()`` avisa a todos
  los clientes al apagar el servidor.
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
import threading
import time
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from sismos_cl.almacen import Almacen, iso
from sismos_cl.reglas import PuntoInteres
from sismos_cl.relevancia import ConfigRelevancia, con_relevancia
from sismos_cl.servicio.registro import ENTERO_MAX, Registro, a_json, a_plano
from sismos_cl.servicio.validar import anotar_validacion
from sismos_cl.servicio.webhooks import ColaWebhooks

logger = logging.getLogger(__name__)

AVISO = "aviso"
ALERTA = "alerta"
SALUD = "salud"
DESCONECTADO = "desconectado"
REINTENTO_MS = 5000

# Formatos exactos: a123.x45 | a123 | x45 | 123 (dígitos ASCII).
_CURSOR = re.compile(r"(?:a(?P<a>[0-9]+)(?:\.x(?P<ax>[0-9]+))?|x(?P<x>[0-9]+)|(?P<n>[0-9]+))", re.ASCII)


@dataclass(frozen=True)
class CursorSSE:
    aviso: int = 0
    alerta: int = 0

    def texto(self) -> str:
        return f"a{self.aviso}.x{self.alerta}"

    def acotar(self, maximo: CursorSSE) -> CursorSSE:
        """Un cursor "del futuro" (p. ej. tras restaurar la base) se baja al actual."""
        return CursorSSE(min(self.aviso, maximo.aviso), min(self.alerta, maximo.alerta))

    @classmethod
    def leer(cls, texto: str, actual: CursorSSE) -> CursorSSE:
        """``a123.x45``, ``a123``, ``x45`` o ``123`` (id de aviso). Un componente
        que falta toma el valor ``actual`` (no se repasa esa secuencia)."""
        m = _CURSOR.fullmatch(texto.strip())
        if not m:
            raise ValueError(f"cursor SSE inválido: {texto[:40]!r}")
        a = m["a"] or m["n"]
        x = m["ax"] or m["x"]
        valores = [int(v) for v in (a, x) if v is not None]
        if any(v > ENTERO_MAX for v in valores):
            raise ValueError("cursor SSE fuera de rango")
        return cls(int(a) if a is not None else actual.aviso, int(x) if x is not None else actual.alerta)


@dataclass(frozen=True)
class Mensaje:
    tipo: str              # aviso | alerta | salud
    seq: int | None        # avisos.id o servicio_alertas.id; None en salud
    datos: dict


_LENTO = object()
_CIERRE = object()


class _Cliente:
    def __init__(self, maximo: int):
        self.cola: asyncio.Queue = asyncio.Queue(maxsize=maximo)
        self.desbordado = False

    def terminar(self, marca: object) -> None:
        while not self.cola.empty():
            self.cola.get_nowait()
        self.cola.put_nowait(marca)


class Difusor:
    def __init__(self, cola_max: int = 256):
        self.cola_max = cola_max
        self._clientes: set[_Cliente] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self.cursor = CursorSSE()      # lo último difundido (solo se toca en el loop)
        self.cerrado = False
        self.desbordes = 0

    def vincular(self, loop: asyncio.AbstractEventLoop, cursor: CursorSSE | None = None) -> None:
        self._loop = loop
        self.cerrado = False
        if cursor is not None:
            self.cursor = cursor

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
        self._en_loop(self.difundir, mensaje)

    def cerrar_desde_hilo(self) -> None:
        self._en_loop(self.cerrar)

    def _en_loop(self, funcion, *args) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        with contextlib.suppress(RuntimeError):   # el loop se cerró entre la revisión y la llamada
            loop.call_soon_threadsafe(funcion, *args)

    def difundir(self, mensaje: Mensaje) -> None:
        """En el hilo del *event loop*."""
        if mensaje.seq is not None:
            if mensaje.tipo == AVISO:
                self.cursor = replace(self.cursor, aviso=max(self.cursor.aviso, mensaje.seq))
            elif mensaje.tipo == ALERTA:
                self.cursor = replace(self.cursor, alerta=max(self.cursor.alerta, mensaje.seq))
        if self.cerrado:
            return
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
                cliente.terminar(_LENTO)

    def cerrar(self) -> None:
        """En el loop: el servidor se apaga; cada cliente recibe ``desconectado``."""
        self.cerrado = True
        for cliente in list(self._clientes):
            cliente.desbordado = True
            cliente.terminar(_CIERRE)


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


class Puente:
    """Callbacks del motor (cualquier hilo) → reconciliación → difusor."""

    LOTE = 500
    MARGEN_ALERTAS = timedelta(days=1)   # tolera relojes que retroceden

    def __init__(self, registro: Registro, difusor: Difusor, webhooks: ColaWebhooks,
                 reloj: Callable[[], datetime] = _ahora,
                 puntos: Callable[[], Sequence[PuntoInteres]] | None = None,
                 relevancia: ConfigRelevancia | None = None):
        """``puntos``: devuelve los puntos de interés vigentes (p. ej.
        ``lambda: motor.puntos``), para calcular los ``afectados`` de cada
        alerta. Sin él, las alertas salen con ``afectados`` vacío."""
        self.registro = registro
        self.almacen = registro.almacen
        self.difusor = difusor
        self.webhooks = webhooks
        self.reloj = reloj
        self.puntos = puntos or (lambda: ())
        self.relevancia = relevancia or ConfigRelevancia()
        self._candado = threading.Lock()
        # La primera reconciliación del proceso revisa todas las alertas; las
        # siguientes, solo las modificadas en el último día.
        self._alertas_recientes_solo = False
        with registro.conexion() as c:
            c.execute("BEGIN IMMEDIATE")
            hasta = registro.leer_meta(c, "aviso_hasta")
            if hasta is None:
                # Primera vez: lo anterior no se reenvía; las alertas existentes
                # quedan registradas como ya vistas (sin webhooks).
                fila = c.execute("SELECT seq FROM sqlite_sequence WHERE name='avisos'").fetchone()
                hasta = str(int(fila[0]) if fila else 0)
                puntos_vigentes = self._puntos()
                for a in registro.alertas_sin_registrar(c, "", 1_000_000):
                    registro.registrar_alerta(c, self._preparar(a, puntos_vigentes), reloj())
                registro.guardar_meta(c, "aviso_hasta", hasta)
            self.aviso_hasta = int(hasta)
        self.cursor = CursorSSE(self.aviso_hasta, registro.ultimo_id_alerta())

    def _puntos(self) -> Sequence[PuntoInteres]:
        try:
            return tuple(self.puntos())
        except Exception:   # sin puntos no se deja de difundir la alerta
            logger.exception("sismos: no se pudieron leer los puntos para la relevancia de alertas")
            return ()

    def _preparar(self, alerta: dict, puntos: Sequence[PuntoInteres]) -> dict:
        enriquecida = con_relevancia(alerta, puntos, self.relevancia)
        return a_plano(anotar_validacion(enriquecida, self.reloj(), self.almacen))

    def cursor_actual(self) -> CursorSSE:
        with self._candado:
            return self.cursor

    def al_avisar(self, _aviso: dict) -> None:
        self.reconciliar()

    def al_alertar(self, _alerta: dict) -> None:
        self.reconciliar()

    def reconciliar(self) -> int:
        """Registra y publica todo lo pendiente. Devuelve cuántos mensajes publicó."""
        total = 0
        with self._candado:
            while True:
                mensajes, seguir = self._lote()
                for m in mensajes:   # en orden, dentro del candado
                    self.difusor.publicar(m)
                total += len(mensajes)
                if not seguir:
                    break
        if total and self.webhooks.activa:
            self.webhooks.avisar()
        return total

    def _lote(self) -> tuple[list[Mensaje], bool]:
        ahora = self.reloj()
        mensajes: list[Mensaje] = []
        with self.registro.conexion() as c:
            # Avisos y alertas se leen en la misma transacción: una foto coherente
            # (si no, un paso del motor en medio publicaría su alerta antes que su aviso).
            c.execute("BEGIN IMMEDIATE")
            avisos = self.registro.avisos_despues_de(c, self.aviso_hasta, self.LOTE)
            for a in avisos:
                datos = a_plano(a)
                self.webhooks.encolar(c, AVISO, f"a{datos['id']}", datos, ahora)
                mensajes.append(Mensaje(AVISO, int(datos["id"]), datos))
            nuevo_hasta = avisos[-1]["id"] if avisos else self.aviso_hasta
            if nuevo_hasta != self.aviso_hasta:
                self.registro.guardar_meta(c, "aviso_hasta", str(nuevo_hasta))
            desde = iso(ahora - self.MARGEN_ALERTAS) if self._alertas_recientes_solo else ""
            alertas = self.registro.alertas_sin_registrar(c, desde, self.LOTE)
            puntos = self._puntos() if alertas else ()
            for a in alertas:
                datos = self._preparar(a, puntos)
                seq = self.registro.registrar_alerta(c, datos, ahora)
                if seq is None:
                    continue
                self.webhooks.encolar(c, ALERTA, f"x{seq}", datos, ahora)
                mensajes.append(Mensaje(ALERTA, seq, datos))
        self.aviso_hasta = nuevo_hasta
        self._alertas_recientes_solo = True
        for m in mensajes:
            self.cursor = (replace(self.cursor, aviso=m.seq) if m.tipo == AVISO
                           else replace(self.cursor, alerta=m.seq))
        return mensajes, len(avisos) == self.LOTE or len(alertas) == self.LOTE


def formatear(evento: str, cursor: CursorSSE | None, datos: dict, reintento_ms: int | None = None) -> str:
    lineas = []
    if reintento_ms is not None:
        lineas.append(f"retry: {reintento_ms}")
    lineas.append(f"event: {evento}")
    if cursor is not None:
        lineas.append(f"id: {cursor.texto()}")
    lineas.append(f"data: {a_json(datos)}")   # JSON en una línea: sin saltos
    return "\n".join(lineas) + "\n\n"


def _intercalar(avisos: list[dict], alertas: list[tuple[int, str, dict]], lote: int) -> list[tuple]:
    """Mezcla un lote de avisos y uno de alertas por hora de creación sin
    adelantarse: si una secuencia llenó su lote, de la otra solo se emite lo
    que no es posterior a lo último leído de la llena (el resto sale en el
    próximo lote, ya en orden). Dentro de cada secuencia se respeta el id."""
    elementos = [(a["creado_en"], 0, a["id"], AVISO, a) for a in avisos]
    elementos += [(creado, 1, seq, ALERTA, d) for seq, creado, d in alertas]
    cortes = []
    if len(avisos) == lote:
        cortes.append(max(a["creado_en"] for a in avisos))
    if len(alertas) == lote:
        cortes.append(max(creado for _, creado, _ in alertas))
    if cortes:
        corte = min(cortes)
        salida, abiertas = [], {AVISO: True, ALERTA: True}
        for e in sorted(elementos, key=lambda e: (e[1], e[2])):   # por secuencia, en orden de id
            if abiertas[e[3]] and e[0] <= corte:
                salida.append(e)
            else:
                abiertas[e[3]] = False   # no saltarse ids: lo que sigue va en otro lote
        elementos = salida
    return sorted(elementos, key=lambda e: (e[0], e[1], e[2]))


async def flujo_sse(difusor: Difusor, almacen: Almacen, registro: Registro, cursor_pedido: str | None,
                    salud: Callable[[], dict], keepalive_s: float = 20.0, duracion_max_s: float = 0.0,
                    lote: int = 200) -> AsyncIterator[str]:
    """Generador de un cliente SSE. ``cursor_pedido``: Last-Event-ID o ``?desde=``
    (ya validado con ``CursorSSE.leer``); ``None`` = solo lo nuevo."""
    inicio = time.monotonic()
    # Suscribirse y leer el cursor de lo ya difundido ocurre sin ``await`` de
    # por medio (en el loop): lo difundido antes queda ≤ cursor, lo de después
    # entra a la cola. Lo registrado y aún no difundido sale en la puesta al
    # día y su copia en la cola se descarta por id.
    cliente = difusor.suscribir()
    actual = difusor.cursor
    cursor = CursorSSE.leer(cursor_pedido, actual).acotar(actual) if cursor_pedido else actual

    def fin(motivo: str) -> str:
        return formatear(DESCONECTADO, cursor, {"motivo": motivo})

    def vencido() -> bool:
        return duracion_max_s > 0 and time.monotonic() - inicio >= duracion_max_s

    try:
        if difusor.cerrado:
            yield fin("apagado")
            return
        yield formatear(SALUD, cursor, await asyncio.to_thread(salud), reintento_ms=REINTENTO_MS)

        # --- Puesta al día desde la base, por lotes ---------------------------
        while True:
            if cliente.desbordado:
                break    # la marca (_LENTO o _CIERRE) ya está en la cola
            if vencido():
                yield fin("duracion_maxima")
                return
            avisos, alertas = await asyncio.to_thread(registro.pendientes, cursor.aviso, cursor.alerta, lote)
            for _, _, seq, tipo, datos in _intercalar(avisos, alertas, lote):
                cursor = replace(cursor, aviso=seq) if tipo == AVISO else replace(cursor, alerta=seq)
                yield formatear(tipo, cursor, a_plano(datos))
            if len(avisos) < lote and len(alertas) < lote:
                break

        # --- En vivo ------------------------------------------------------------
        while True:
            espera = keepalive_s
            if duracion_max_s > 0:
                restante = duracion_max_s - (time.monotonic() - inicio)
                if restante <= 0:
                    yield fin("duracion_maxima")
                    return
                espera = min(espera, restante)
            try:
                mensaje = await asyncio.wait_for(cliente.cola.get(), timeout=espera)
            except TimeoutError:
                if not vencido():
                    yield ": keepalive\n\n"
                continue
            if mensaje is _LENTO:
                logger.info("sismos: cliente SSE lento desconectado en %s", cursor.texto())
                yield fin("cliente_lento")
                return
            if mensaje is _CIERRE:
                yield fin("apagado")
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
