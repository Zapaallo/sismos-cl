"""Motor: consulta las fuentes, guarda, agrupa, aplica las reglas y avisa.

Cada paso (``paso()``):

1. Consulta las fuentes a las que les toca (cada una con su intervalo; tras
   un fallo, espera con backoff exponencial hasta ``backoff_max_s``). A cada
   fuente se le pasa ``desde``: lo último que cubrió sin huecos menos un
   margen, para ponerse al día tras un corte.
2. En **una** transacción: guarda los reportes (solo los que cambian
   disparan trabajo), reagrupa el vecindario de los cambios, evalúa las
   reglas de los eventos tocados, registra avisos y alertas y la salud de
   las fuentes. Si algo falla, se deshace todo, incluido el avance de
   ``desde``: el próximo paso lo reintenta.
3. Fuera de la transacción, llama a los suscriptores (``al_avisar``,
   ``al_alertar``). Una excepción en un suscriptor se registra y no afecta a
   los demás ni al motor.

Funciona con un hilo propio (``iniciar`` / ``detener``) o llamando ``paso()``
a mano; el reloj es inyectable para las pruebas.
"""

from __future__ import annotations

import logging
import threading
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone

from sismos_cl import correlacion, reglas
from sismos_cl.almacen import (
    TIPO_ACTUALIZACION,
    TIPO_NUEVO,
    TIPO_OMITIDO,
    Almacen,
    EstadoFuente,
    Sesion,
)
from sismos_cl.config import Config
from sismos_cl.correlacion import Clave, clave
from sismos_cl.fuentes.base import Fuente, Resultado
from sismos_cl.geo import Region
from sismos_cl.modelos import Reporte
from sismos_cl.reglas import PuntoInteres

logger = logging.getLogger(__name__)

Suscriptor = Callable[[dict], None]
OrigenPuntos = Sequence[PuntoInteres] | Callable[[], Iterable[PuntoInteres]]


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def fuentes_por_defecto(config: Config) -> list[Fuente]:
    """CSN y USGS según la configuración. Las fuentes de alertas oficiales se
    agregan pasando ``fuentes=`` al motor."""
    from sismos_cl.fuentes.csn import FuenteCSN
    from sismos_cl.fuentes.usgs import FuenteUSGS
    from sismos_cl.transporte import USER_AGENT, ClienteHttp

    cliente = ClienteHttp(timeout_s=config.timeout_http_s, user_agent=config.user_agent or USER_AGENT)
    fuentes: list[Fuente] = []
    if config.csn_activo:
        fuentes.append(FuenteCSN(cliente))
    if config.usgs_activo:
        fuentes.append(FuenteUSGS(cliente))
    return fuentes


@dataclass
class ResultadoPaso:
    avisos: list[dict] = field(default_factory=list)
    alertas: list[dict] = field(default_factory=list)
    consultadas: list[str] = field(default_factory=list)
    fallidas: dict[str, str] = field(default_factory=dict)


class Motor:
    def __init__(
        self,
        almacen: Almacen,
        fuentes: Sequence[Fuente] | None = None,
        puntos: OrigenPuntos = (),
        config: Config | None = None,
        region: Region | None = None,
        reloj: Callable[[], datetime] = _ahora,
    ):
        self.almacen = almacen
        self.config = config or Config()
        self.reglas = self.config.reglas(region)
        self.parametros = self.config.correlacion()
        self.fuentes = list(fuentes) if fuentes is not None else fuentes_por_defecto(self.config)
        nombres = [f.nombre for f in self.fuentes]
        if len(set(nombres)) != len(nombres):
            raise ValueError(f"nombres de fuente repetidos: {nombres}")
        self.reloj = reloj

        self.al_avisar: list[Suscriptor] = []
        self.al_alertar: list[Suscriptor] = []

        guardados = almacen.estados_fuentes()
        self.estados: dict[str, EstadoFuente] = {
            n: guardados.get(n) or EstadoFuente(fuente=n) for n in nombres
        }

        self._origen_puntos = puntos
        self._puntos: list[PuntoInteres] = list(puntos) if not callable(puntos) else []
        self._puntos_leidos_en: datetime | None = None
        self.error_puntos: str | None = None
        self._ultima_purga: datetime | None = None

        self._candado = threading.Lock()
        self._parar = threading.Event()
        self._hilo: threading.Thread | None = None

    # --- Suscripción -----------------------------------------------------------

    def suscribir_avisos(self, funcion: Suscriptor) -> Suscriptor:
        self.al_avisar.append(funcion)
        return funcion

    def suscribir_alertas(self, funcion: Suscriptor) -> Suscriptor:
        self.al_alertar.append(funcion)
        return funcion

    # --- Puntos de interés -------------------------------------------------------

    def puntos(self, ahora: datetime | None = None) -> list[PuntoInteres]:
        """Puntos vigentes. Si el origen es una función, se relee cada
        ``recarga_puntos_s``; si falla, se sigue con la última lista buena."""
        if not callable(self._origen_puntos):
            return self._puntos
        ahora = ahora or self.reloj()
        vencidos = (self._puntos_leidos_en is None or
                    (ahora - self._puntos_leidos_en).total_seconds() >= self.config.recarga_puntos_s)
        if vencidos:
            try:
                self._puntos = list(self._origen_puntos())
                self.error_puntos = None
            except Exception as e:
                self.error_puntos = str(e) or type(e).__name__
                logger.error("sismos: no se pudieron leer los puntos de interés: %s", self.error_puntos)
            self._puntos_leidos_en = ahora
        return self._puntos

    # --- Planificación de fuentes ------------------------------------------------

    def intervalo(self, fuente: Fuente) -> float:
        return float(self.config.intervalos_s.get(fuente.nombre, fuente.intervalo_s))

    def espera_tras_fallo(self, fuente: Fuente, fallos: int) -> float:
        """Backoff exponencial: 2×, 4×, 8×... el intervalo, con tope."""
        return min(self.intervalo(fuente) * (2 ** max(fallos, 1)), self.config.backoff_max_s)

    def desde_para(self, estado: EstadoFuente, ahora: datetime) -> datetime | None:
        if estado.cubierto_hasta is None:
            return None   # primera vez: lo que la fuente entregue por defecto
        desde = estado.cubierto_hasta - timedelta(seconds=self.config.margen_desde_s)
        return max(desde, ahora - timedelta(hours=self.config.max_ponerse_al_dia_h))

    def le_toca(self, fuente: Fuente, ahora: datetime) -> bool:
        proximo = self.estados[fuente.nombre].proximo_intento
        return proximo is None or ahora >= proximo

    def segundos_hasta_proximo(self) -> float:
        ahora = self.reloj()
        esperas = [((self.estados[f.nombre].proximo_intento or ahora) - ahora).total_seconds()
                   for f in self.fuentes]
        return max(0.5, min([30.0, *esperas]))

    # --- Paso --------------------------------------------------------------------

    def paso(self) -> ResultadoPaso:
        """Una pasada: consulta lo que toca, procesa y notifica."""
        with self._candado:
            resultado = self._paso()
        self._notificar(resultado)
        return resultado

    def _paso(self) -> ResultadoPaso:
        ahora = self.reloj()
        puntos = self.puntos(ahora)
        salida = ResultadoPaso()
        recibidos: list[tuple[str, Resultado]] = []
        nuevos_estados: dict[str, EstadoFuente] = {}

        for fuente in self.fuentes:
            if not self.le_toca(fuente, ahora):
                continue
            estado = self.estados[fuente.nombre]
            salida.consultadas.append(fuente.nombre)
            try:
                res = fuente.consultar(self.desde_para(estado, ahora))
            except Exception as e:
                error = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
                fallos = estado.fallos_consecutivos + 1
                nuevos_estados[fuente.nombre] = replace(
                    estado, ultimo_intento=ahora, ultimo_error_en=ahora, error=error,
                    fallos_consecutivos=fallos,
                    proximo_intento=ahora + timedelta(seconds=self.espera_tras_fallo(fuente, fallos)),
                )
                salida.fallidas[fuente.nombre] = error
                logger.warning("sismos: falló la fuente %s (%d seguidos): %s", fuente.nombre, fallos, error)
                continue
            recibidos.append((fuente.nombre, res))
            nuevos_estados[fuente.nombre] = replace(
                estado, ultimo_intento=ahora, ultimo_ok=ahora, primer_ok=estado.primer_ok or ahora,
                cubierto_hasta=ahora, error=None, fallos_consecutivos=0,
                recibidos=len(res.reportes) + len(res.alertas),
                proximo_intento=ahora + timedelta(seconds=self.intervalo(fuente)),
            )

        with self.almacen.sesion() as s:
            semillas: list[Clave] = []
            eventos_extra: set[int] = set()
            for _, res in recibidos:
                for r in res.reportes:
                    if r.magnitud < self.config.magnitud_minima:
                        continue
                    cambio = s.upsert_reporte(r, ahora)
                    if cambio.cambiado:
                        semillas.append(cambio.clave)
                        eventos_extra |= cambio.eventos_previos
                for a in res.alertas:
                    fila = s.guardar_alerta(a, ahora)
                    if fila is not None:
                        salida.alertas.append(fila)

            estados = {**self.estados, **nuevos_estados}
            tocados = self._reagrupar(s, list(dict.fromkeys(semillas)), eventos_extra, ahora)
            salida.avisos = self._evaluar(s, tocados, puntos, estados, ahora)
            for e in nuevos_estados.values():
                s.guardar_estado_fuente(e)
        # Confirmada la transacción, el estado en memoria refleja lo guardado.
        self.estados.update(nuevos_estados)

        if self._ultima_purga is None or \
                (ahora - self._ultima_purga).total_seconds() >= self.config.purga_cada_s:
            self.almacen.purgar(ahora, self.config.retencion_reportes_dias, self.config.retencion_avisos_meses)
            self._ultima_purga = ahora
        return salida

    def _reagrupar(self, s: Sesion, semillas: list[Clave], eventos_extra: set[int],
                   ahora: datetime) -> dict[int, list[Reporte]]:
        """Recalcula los grupos alrededor de los reportes cambiados. Devuelve
        los eventos cuyo contenido cambió, con sus reportes."""
        if not semillas and not eventos_extra:
            return {}
        p = self.parametros
        vecinos = s.vecindario(semillas, p.ventana_s, eventos_extra)
        grupos = correlacion.agrupar((r for r, _ in vecinos.values()), p)
        evento_de = {k: ev for k, (_, ev) in vecinos.items() if ev is not None}
        asignados = correlacion.asignar_eventos(grupos, evento_de, p.prioridad)
        semillas_set = set(semillas)

        tocados: dict[int, list[Reporte]] = {}
        nuevo_de: dict[Clave, int] = {}
        for grupo, ev in zip(grupos, asignados, strict=True):
            principal = correlacion.principal(grupo, p.prioridad)
            claves = {clave(r) for r in grupo}
            if ev is None:
                ev = s.crear_evento(principal, grupo, ahora)
                cambio = True
            else:
                antes = {k for k, e in evento_de.items() if e == ev}
                cambio = claves != antes or bool(claves & semillas_set)
                if cambio:
                    s.actualizar_evento(ev, principal, grupo, ahora)
            for k in claves:
                nuevo_de[k] = ev
                if evento_de.get(k) != ev:
                    s.asignar_evento(k, ev)
            if cambio:
                tocados[ev] = grupo

        usados = set(nuevo_de.values())
        for viejo in (set(evento_de.values()) | eventos_extra) - usados:
            destinos = Counter(nuevo_de[k] for k, e in evento_de.items() if e == viejo and k in nuevo_de)
            por = destinos.most_common(1)[0][0] if destinos else None
            s.marcar_reemplazado(viejo, por, ahora)
        return tocados

    def _evaluar(self, s: Sesion, tocados: dict[int, list[Reporte]], puntos: Sequence[PuntoInteres],
                 estados: dict[str, EstadoFuente], ahora: datetime) -> list[dict]:
        avisos = []
        prioridad = self.parametros.prioridad
        for ev, grupo in sorted(tocados.items()):
            decision = reglas.evaluar(grupo, puntos, self.reglas, ahora)
            if decision is None:
                continue
            principal = correlacion.principal(grupo, prioridad)
            if decision.omitido:
                # Solo si alguna fuente ya estaba en marcha cuando ocurrió: lo
                # anterior a la primera consulta no es un aviso perdido.
                vigilado = any(estados.get(r.fuente) and estados[r.fuente].primer_ok
                               and r.hora >= estados[r.fuente].primer_ok for r in grupo)
                if vigilado and not s.tiene_aviso(ev):
                    avisos.append(s.insertar_aviso(ev, TIPO_OMITIDO, decision, principal, grupo, ahora))
                    logger.warning("sismos: aviso omitido (evento %s, M%.1f, %s)", ev, decision.magnitud,
                                   principal.lugar or "")
                continue
            anterior = s.ultimo_estado_avisado(ev)
            if anterior is None:
                aviso = s.insertar_aviso(ev, TIPO_NUEVO, decision, principal, grupo, ahora)
            else:
                motivo = reglas.motivo_actualizacion(anterior, decision, self.reglas)
                if motivo is None:
                    continue
                aviso = s.insertar_aviso(ev, TIPO_ACTUALIZACION, decision, principal, grupo, ahora, motivo)
            avisos.append(aviso)
            logger.warning("SISMO M%.1f %s (%s, %s, %d puntos)", decision.magnitud, principal.lugar or "",
                           aviso["tipo"], ",".join(decision.reglas), len(decision.afectados))
        return avisos

    def _notificar(self, resultado: ResultadoPaso) -> None:
        for lista, datos in ((self.al_avisar, resultado.avisos), (self.al_alertar, resultado.alertas)):
            for item in datos:
                for funcion in list(lista):
                    try:
                        funcion(item)
                    except Exception:
                        logger.exception("sismos: falló un suscriptor (%r)", funcion)

    # --- Estado ------------------------------------------------------------------

    def salud(self) -> dict[str, dict]:
        """Estado de cada fuente; ``atrasada`` si lleva más de 3 intervalos sin éxito."""
        ahora = self.reloj()
        salida = {}
        for f in self.fuentes:
            e = self.estados[f.nombre]
            limite = timedelta(seconds=3 * self.intervalo(f))
            salida[f.nombre] = {
                "ultimo_intento": e.ultimo_intento, "ultimo_ok": e.ultimo_ok, "error": e.error,
                "fallos_consecutivos": e.fallos_consecutivos, "recibidos": e.recibidos,
                "proximo_intento": e.proximo_intento,
                "atrasada": e.ultimo_ok is None or ahora - e.ultimo_ok > limite,
                "atribucion": getattr(f, "atribucion", None),
            }
        return salida

    # --- Hilo --------------------------------------------------------------------

    def iniciar(self) -> None:
        if self._hilo and self._hilo.is_alive():
            return
        self._parar.clear()
        self._hilo = threading.Thread(target=self._bucle, name="sismos-motor", daemon=True)
        self._hilo.start()

    def _bucle(self) -> None:
        while not self._parar.is_set():
            try:
                self.paso()
            except Exception:
                # Nunca se detiene: un error raro (p. ej. base bloqueada) se
                # registra y se reintenta en el próximo paso.
                logger.exception("sismos: falló un paso del motor")
            self._parar.wait(self.segundos_hasta_proximo())

    def detener(self, timeout_s: float = 30.0) -> bool:
        """Pide detenerse y espera el paso en curso. ``True`` si el hilo terminó."""
        self._parar.set()
        if self._hilo:
            self._hilo.join(timeout=timeout_s)
            return not self._hilo.is_alive()
        return True

    @property
    def activo(self) -> bool:
        return bool(self._hilo and self._hilo.is_alive())

    def __enter__(self) -> Motor:
        self.iniciar()
        return self

    def __exit__(self, *_exc) -> None:
        self.detener()
