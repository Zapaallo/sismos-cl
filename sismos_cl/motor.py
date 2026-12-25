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

   Retiros: si una fuente declara ``Resultado.ventana_desde`` (su lista está
   completa desde esa hora), los reportes guardados que no vuelven en
   ``ausencias_para_retirar`` consultas seguidas (o que llegan marcados
   ``eliminado``) se retiran. Un evento que se queda sin reportes vivos se
   retracta y, si se había avisado y tiene menos de
   ``max_edad_actualizacion_min``, se emite un aviso ``cancelacion`` que
   referencia los avisos que anula.
3. Fuera de la transacción, llama a los suscriptores (``al_avisar``,
   ``al_alertar``). Una excepción en un suscriptor se registra y no afecta a
   los demás ni al motor.

Funciona con un hilo propio (``iniciar`` / ``detener``) o llamando ``paso()``
a mano; el reloj es inyectable para las pruebas.
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import logging
import threading
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone

from sismos_cl import correlacion, focos, reglas
from sismos_cl.almacen import (
    TIPO_ACTUALIZACION,
    TIPO_NUEVO,
    TIPO_OMITIDO,
    Almacen,
    EstadoFuente,
    Sesion,
)
from sismos_cl.config import Config
from sismos_cl.correlacion import CONFIRMADO, PRELIMINAR, Clave, clave
from sismos_cl.fuentes.base import Fuente, Resultado
from sismos_cl.geo import Region
from sismos_cl.modelos import Reporte
from sismos_cl.reglas import PuntoInteres

logger = logging.getLogger(__name__)

Suscriptor = Callable[[dict], None]
OrigenPuntos = Sequence[PuntoInteres] | Callable[[], Iterable[PuntoInteres]]


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


# Fuentes que se pueden crear por nombre: nombre -> (módulo, clase).
FUENTES_DISPONIBLES: dict[str, tuple[str, str]] = {
    "csn": ("sismos_cl.fuentes.csn", "FuenteCSN"),
    "usgs": ("sismos_cl.fuentes.usgs", "FuenteUSGS"),
    "emsc": ("sismos_cl.fuentes.emsc", "FuenteEMSC"),
    "emsc_ws": ("sismos_cl.fuentes.emsc", "EscuchaEMSC"),
    "gfz": ("sismos_cl.fuentes.gfz", "FuenteGFZ"),
    "ptwc": ("sismos_cl.fuentes.ptwc", "FuentePtwc"),
    "dmc": ("sismos_cl.fuentes.dmc", "FuenteDmc"),
    "senapred": ("sismos_cl.fuentes.senapred", "FuenteSenapred"),
    "senapred_telegram": ("sismos_cl.fuentes.senapred_telegram", "FuenteSenapredTelegram"),
    "senapred_eventos": ("sismos_cl.fuentes.senapred_eventos", "FuenteSenapredEventos"),
    "conaf": ("sismos_cl.fuentes.conaf", "FuenteCONAF"),
    "firms": ("sismos_cl.fuentes.firms", "FuenteFIRMS"),
    "shoa": ("sismos_cl.fuentes.shoa", "FuenteShoa"),
    "dga": ("sismos_cl.fuentes.dga", "FuenteDga"),
    "directemar": ("sismos_cl.fuentes.directemar", "FuenteDirectemar"),
    "airechile": ("sismos_cl.fuentes.airechile", "FuenteAireChile"),
    "sec": ("sismos_cl.fuentes.sec", "FuenteSec"),
}


# Solo se retira por ausencia lo que estaba al menos así de sobre el piso del feed.
MARGEN_PISO_RETIRO = 0.5


def crear_fuente(nombre: str, cliente=None) -> Fuente:
    """Crea una fuente por nombre (ver ``FUENTES_DISPONIBLES``)."""
    try:
        modulo, clase = FUENTES_DISPONIBLES[nombre]
    except KeyError:
        raise ValueError(f"fuente desconocida: {nombre!r} (hay: {', '.join(FUENTES_DISPONIBLES)})") from None
    cls = getattr(importlib.import_module(modulo), clase)
    if cliente is not None and "cliente" in inspect.signature(cls).parameters:
        return cls(cliente=cliente)
    return cls()


def websockets_disponible() -> bool:
    return importlib.util.find_spec("websockets") is not None


AVISO_CSN = (
    "sismos: la fuente 'csn' está activa. Los datos del Centro Sismológico Nacional "
    "(Universidad de Chile) son de uso libre solo con fines académicos y de divulgación; "
    "cualquier otro uso requiere autorización expresa y por escrito del CSN "
    "(ver docs/FUENTES_SISMOS.md §1.4). Cita siempre: \"Centro Sismológico Nacional, Universidad de Chile\"."
)
_aviso_csn_emitido = False


def _avisar_csn() -> None:
    """Recuerda una sola vez (por proceso) los términos de uso del CSN."""
    global _aviso_csn_emitido
    if not _aviso_csn_emitido:
        _aviso_csn_emitido = True
        logger.warning(AVISO_CSN)


def nombres_por_defecto(config: Config) -> list[str]:
    """``config.fuentes`` (por defecto EMSC, USGS, GFZ y PTWC), más ``emsc_ws``
    si ``emsc_ws_auto`` y la biblioteca ``websockets`` está instalada. La CSN
    es opcional: activarla emite una advertencia (una vez) sobre sus términos."""
    nombres = list(dict.fromkeys(config.fuentes))
    if "csn" in nombres:
        _avisar_csn()
    if config.emsc_ws_auto and "emsc_ws" not in nombres and websockets_disponible():
        nombres.append("emsc_ws")
    return nombres


def fuentes_por_defecto(config: Config) -> list[Fuente]:
    """Crea las fuentes de ``nombres_por_defecto`` con un cliente HTTP compartido."""
    from sismos_cl.transporte import USER_AGENT, ClienteHttp

    cliente = ClienteHttp(timeout_s=config.timeout_http_s, user_agent=config.user_agent or USER_AGENT)
    return [crear_fuente(nombre, cliente) for nombre in nombres_por_defecto(config)]


def _firma(puntos: Sequence[PuntoInteres]) -> tuple:
    return tuple(sorted((p.id, p.lat, p.lng, p.magnitud_min, p.radio_km,
                         repr(sorted(p.etiquetas.items(), key=repr))) for p in puntos))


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
        self._region_guardado: Region | None = None
        if self.config.region_guardado:
            lat_min, lat_max, lng_min, lng_max = self.config.region_guardado
            if lat_min > lat_max or lng_min > lng_max:
                raise ValueError("region_guardado: se espera lat_min,lat_max,lng_min,lng_max")
            self._region_guardado = Region(bbox=self.config.region_guardado)
        self.parametros = self.config.correlacion()
        self.parametros_focos = self.config.focos()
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
        self._firma_puntos: tuple | None = None
        # Reporte.fuente -> nombres de las fuentes configuradas que lo producen
        # (p. ej. "emsc" lo producen "emsc" y "emsc_ws").
        self._origen: dict[str, set[str]] = {}
        # Fuentes que alguna vez entregaron reportes de sismos.
        self._sismicas: set[str] = set()
        self._ultima_purga: datetime | None = None

        self._candado = threading.Lock()
        self._candado_puntos = threading.Lock()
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

    @property
    def puntos(self) -> tuple[PuntoInteres, ...]:
        """Los puntos de interés en uso, sin releer el origen. Seguro de leer
        desde cualquier hilo (devuelve una copia)."""
        with self._candado_puntos:
            return tuple(self._puntos)

    def puntos_vigentes(self, ahora: datetime | None = None) -> list[PuntoInteres]:
        """Puntos vigentes. Si el origen es una función, se relee cada
        ``recarga_puntos_s``; si falla, se sigue con la última lista buena."""
        if not callable(self._origen_puntos):
            with self._candado_puntos:
                return list(self._puntos)
        ahora = ahora or self.reloj()
        vencidos = (self._puntos_leidos_en is None or
                    (ahora - self._puntos_leidos_en).total_seconds() >= self.config.recarga_puntos_s)
        if vencidos:
            try:
                leidos = list(self._origen_puntos())
                with self._candado_puntos:
                    self._puntos = leidos
                self.error_puntos = None
            except Exception as e:
                self.error_puntos = str(e) or type(e).__name__
                logger.error("sismos: no se pudieron leer los puntos de interés: %s", self.error_puntos)
            self._puntos_leidos_en = ahora
        with self._candado_puntos:
            return list(self._puntos)

    def actualizar_puntos(self, puntos: OrigenPuntos) -> list[dict]:
        """Reemplaza los puntos de interés y recalcula los afectados de los
        eventos recientes (``max_edad_actualizacion_min``). Emite
        ``actualizacion`` solo donde crece el conjunto de afectados."""
        with self._candado:
            self._origen_puntos = puntos
            with self._candado_puntos:
                self._puntos = list(puntos) if not callable(puntos) else []
            self._puntos_leidos_en = None
            ahora = self.reloj()
            nuevos = self.puntos_vigentes(ahora)
            with self.almacen.sesion() as s:
                avisos = self._reevaluar_recientes(s, nuevos, ahora, set())
            self._firma_puntos = _firma(nuevos)
        self._notificar(ResultadoPaso(avisos=avisos))
        return avisos

    # --- Planificación de fuentes ------------------------------------------------

    def intervalo(self, fuente: Fuente) -> float:
        return float(self.config.intervalos_s.get(fuente.nombre, fuente.intervalo_s))

    def espera_tras_fallo(self, fuente: Fuente, fallos: int) -> float:
        """Backoff exponencial: 2×, 4×, 8×... el intervalo, con tope."""
        # Exponente acotado: 2**1024 no cabe en un float y botaba el paso de todas las fuentes.
        return min(self.intervalo(fuente) * (2 ** min(max(fallos, 1), 30)), self.config.backoff_max_s)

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
        puntos = self.puntos_vigentes(ahora)
        salida = ResultadoPaso()
        recibidos: list[tuple[str, Resultado]] = []
        nuevos_estados: dict[str, EstadoFuente] = {}

        for fuente in self.fuentes:
            if not self.le_toca(fuente, ahora):
                continue
            estado = self.estados[fuente.nombre]
            salida.consultadas.append(fuente.nombre)
            try:
                recordar = getattr(fuente, "recordar", None)
                if callable(recordar):
                    recordar(self.almacen.identificadores_vigentes(fuente.nombre))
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
            recibidos.append((fuente, res))
            nuevos_estados[fuente.nombre] = replace(
                estado, ultimo_intento=ahora, ultimo_ok=ahora, primer_ok=estado.primer_ok or ahora,
                cubierto_hasta=ahora, error=None, fallos_consecutivos=0,
                recibidos=len(res.reportes) + len(res.alertas),
                proximo_intento=ahora + timedelta(seconds=self.intervalo(fuente)),
            )

        with self.almacen.sesion() as s:
            semillas: list[Clave] = []
            eventos_extra: set[int] = set()
            for fuente, res in recibidos:
                try:
                    with s.punto():
                        nuevas, extra, alertas = self._guardar(s, fuente, res, ahora)
                except Exception as e:
                    # Datos que la base no acepta: falla esa fuente, no el paso de todas.
                    logger.exception("sismos: no se pudo guardar lo de la fuente %s", fuente.nombre)
                    estado = self.estados[fuente.nombre]
                    fallos = estado.fallos_consecutivos + 1
                    error = f"{type(e).__name__}: {e}"
                    salida.fallidas[fuente.nombre] = error
                    nuevos_estados[fuente.nombre] = replace(
                        estado, ultimo_intento=ahora, ultimo_error_en=ahora, error=error, fallos_consecutivos=fallos,
                        proximo_intento=ahora + timedelta(seconds=self.espera_tras_fallo(fuente, fallos)))
                    continue
                semillas += nuevas
                eventos_extra |= extra
                salida.alertas += alertas

            estados = {**self.estados, **nuevos_estados}
            tocados, retractados = self._reagrupar(s, list(dict.fromkeys(semillas)), eventos_extra, ahora)
            salida.avisos = self._evaluar(s, tocados, puntos, estados, ahora)
            salida.avisos += self._cancelar(s, retractados, ahora)
            salida.avisos += self._descartar(s, estados, ahora)
            firma = _firma(puntos)
            if self._firma_puntos is not None and firma != self._firma_puntos:
                salida.avisos += self._reevaluar_recientes(s, puntos, ahora, set(tocados))
            for e in nuevos_estados.values():
                s.guardar_estado_fuente(e)
        # Una alerta reescrita al enlazarla sale una vez, en su última versión.
        ultimas = {(a["fuente"], a["identificador"]): a for a in salida.alertas}
        salida.alertas = list(ultimas.values())
        # Confirmada la transacción, el estado en memoria refleja lo guardado.
        self.estados.update(nuevos_estados)
        self._firma_puntos = firma

        if self._ultima_purga is None or \
                (ahora - self._ultima_purga).total_seconds() >= self.config.purga_cada_s:
            self._ultima_purga = ahora
            try:
                self.almacen.purgar(ahora, self.config.retencion_reportes_dias, self.config.retencion_avisos_meses)
            except Exception:
                # Lo del paso ya está guardado: que falle la purga no debe impedir notificarlo.
                logger.exception("sismos: falló la purga")
        return salida

    def _guardar(self, s: Sesion, fuente: Fuente, res: Resultado,
                 ahora: datetime) -> tuple[list[Clave], set[int], list[dict]]:
        """Guarda lo que trajo una fuente: (reportes cambiados, eventos por revisar, alertas nuevas o cambiadas)."""
        semillas: list[Clave] = []
        eventos_extra: set[int] = set()
        alertas: list[dict] = []
        presentes: set[str] = set()
        if res.reportes:
            self._sismicas.add(fuente.nombre)
        for r in res.reportes:
            self._origen.setdefault(r.fuente, set()).add(fuente.nombre)
            presentes.add(r.id_fuente)
            presentes.update(r.ids_alternos)
            if r.magnitud < self.config.magnitud_minima and not r.eliminado:
                continue
            if self._region_guardado is not None and not self._region_guardado.contiene(r.lat, r.lng):
                continue
            cambio = s.upsert_reporte(r, ahora)
            if cambio.retirado and cambio.evento is not None:
                eventos_extra.add(cambio.evento)        # eliminado por la fuente
            elif cambio.cambiado:
                semillas.append(cambio.clave)
            eventos_extra |= cambio.eventos_previos
        if res.ventana_desde is not None:
            desde = max(res.ventana_desde, ahora - self._ventana_reciente())
            piso = getattr(fuente, "magnitud_minima_feed", None)
            eventos_extra |= s.registrar_presencia(
                fuente.nombre, presentes, desde, self.config.ausencias_para_retirar,
                piso + MARGEN_PISO_RETIRO if piso is not None else None)
        for a in res.alertas:
            # Focos satelitales <-> incendios oficiales: los enlaces ya
            # conocidos se añaden antes de comparar; los nuevos se
            # buscan solo si la alerta es nueva o cambió.
            fila = s.guardar_alerta(focos.preparar(s, a), ahora)
            if fila is not None:
                alertas.append(fila)
                alertas += focos.enlazar(s, fila, self.parametros_focos, ahora)
        for ident in res.alertas_retiradas:
            fila = s.retirar_alerta(fuente.nombre, ident, ahora)
            if fila is not None:
                alertas.append(fila)
        return semillas, eventos_extra, alertas

    def _ventana_reciente(self) -> timedelta:
        return timedelta(minutes=self.config.max_edad_actualizacion_min)

    def _reagrupar(self, s: Sesion, semillas: list[Clave], eventos_extra: set[int],
                   ahora: datetime) -> tuple[dict[int, list[Reporte]], list[int]]:
        """Recalcula los grupos alrededor de los reportes cambiados. Devuelve
        los eventos cuyo contenido cambió (con sus reportes) y los eventos
        retractados (se quedaron sin reportes vivos)."""
        if not semillas and not eventos_extra:
            return {}, []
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
                # Un evento que perdió un reporte retirado también cambió.
                cambio = claves != antes or bool(claves & semillas_set) or ev in eventos_extra
                if cambio:
                    s.actualizar_evento(ev, principal, grupo, ahora)
            for k in claves:
                nuevo_de[k] = ev
                if evento_de.get(k) != ev:
                    s.asignar_evento(k, ev)
            if cambio:
                tocados[ev] = grupo

        usados = set(nuevo_de.values())
        retractados: list[int] = []
        for viejo in sorted((set(evento_de.values()) | eventos_extra) - usados):
            destinos = Counter(nuevo_de[k] for k, e in evento_de.items() if e == viejo and k in nuevo_de)
            if not destinos and s.tiene_retirados(viejo):
                s.retractar_evento(viejo, ahora)       # sus fuentes lo retiraron
                retractados.append(viejo)
                continue
            por = destinos.most_common(1)[0][0] if destinos else None
            s.marcar_reemplazado(viejo, por, ahora)
        return tocados, retractados

    def _cancelar(self, s: Sesion, retractados: list[int], ahora: datetime) -> list[dict]:
        avisos = []
        for ev in retractados:
            hora = s.hora_evento(ev)
            if hora is None or ahora - hora > self._ventana_reciente():
                continue
            referencias = s.avisos_vigentes(ev)
            if not referencias:
                continue
            aviso = s.insertar_cancelacion(ev, referencias, "retirado", ahora)
            avisos.append(aviso)
            logger.warning("sismos: evento %s retirado por sus fuentes; se cancelan los avisos %s", ev, referencias)
        return avisos

    def _nombres_de(self, fuente_reporte: str) -> set[str]:
        return self._origen.get(fuente_reporte) or {fuente_reporte}

    def _descartar(self, s: Sesion, estados: dict[str, EstadoFuente], ahora: datetime) -> list[dict]:
        """Preliminares de una sola fuente que ninguna otra fuente sísmica
        corroboró en ``descartar_preliminar_min``: pasan a ``descartado`` y, si
        se habían avisado, se cancelan (motivo ``no_confirmado``). Solo cuenta
        si alguna otra fuente sísmica siguió funcionando durante el plazo."""
        if self.config.descartar_preliminar_min is None:
            return []
        plazo = timedelta(minutes=self.config.descartar_preliminar_min)
        avisos = []
        for ev, creado, fuente_ev in s.preliminares_sin_corroborar(ahora - plazo, ahora - self._ventana_reciente()):
            propias = self._nombres_de(fuente_ev)
            otras_activas = [n for n in self._sismicas - propias
                             if n in estados and estados[n].ultimo_ok and estados[n].ultimo_ok >= creado + plazo]
            if not otras_activas:
                continue
            s.descartar_evento(ev, ahora)
            referencias = s.avisos_vigentes(ev)
            if referencias:
                avisos.append(s.insertar_cancelacion(ev, referencias, "no_confirmado", ahora))
                logger.warning("sismos: evento %s no confirmado por otras fuentes; se cancelan %s", ev, referencias)
        return avisos

    def _reevaluar_recientes(self, s: Sesion, puntos: Sequence[PuntoInteres], ahora: datetime,
                             excluir: set[int]) -> list[dict]:
        """Tras cambiar los puntos: re-avisa eventos recientes ya avisados cuyo
        conjunto de afectados crece, y avisa como ``nuevo`` los que no tenían
        aviso si ahora cumplen una regla y siguen dentro de la antigüedad máxima."""
        avisos = []
        prioridad = self.parametros.prioridad
        for ev, grupo in sorted(s.eventos_recientes(ahora - self._ventana_reciente()).items()):
            if ev in excluir:
                continue
            anterior = s.ultimo_estado_avisado(ev)
            decision = reglas.evaluar(grupo, puntos, self.reglas, ahora)
            if decision is None:
                continue
            principal = correlacion.principal(grupo, prioridad)
            if anterior is None:
                if not decision.omitido and not s.tiene_aviso(ev):
                    avisos.append(s.insertar_aviso(ev, TIPO_NUEVO, decision, principal, grupo, ahora))
                continue
            if not ({a.punto_id for a in decision.afectados} - anterior.afectados):
                continue
            avisos.append(s.insertar_aviso(ev, TIPO_ACTUALIZACION, decision, principal, grupo, ahora,
                                           "afectados"))
        return avisos

    def _evaluar(self, s: Sesion, tocados: dict[int, list[Reporte]], puntos: Sequence[PuntoInteres],
                 estados: dict[str, EstadoFuente], ahora: datetime) -> list[dict]:
        avisos = []
        prioridad = self.parametros.prioridad
        for ev, grupo in sorted(tocados.items()):
            decision = reglas.evaluar(grupo, puntos, self.reglas, ahora)
            principal = correlacion.principal(grupo, prioridad)
            anterior = s.ultimo_estado_avisado(ev)
            if self._cambio_por_confirmacion(anterior, grupo, principal, puntos, ahora):
                if decision is None:
                    nivel = reglas.nivel_de(principal.magnitud, self.reglas.niveles)
                    decision = reglas.Decision(reglas=(), nivel=nivel, magnitud=principal.magnitud, afectados=())
                avisos.append(s.insertar_aviso(ev, TIPO_ACTUALIZACION, decision, principal, grupo, ahora,
                                               "confirmacion"))
                continue
            if decision is None:
                continue
            if decision.omitido and anterior is not None:
                # Ya avisado: las actualizaciones siguen hasta max_edad_actualizacion_min.
                if decision.edad_min > self.reglas.max_edad_actualizacion_min:
                    continue
                motivo = reglas.motivo_actualizacion(anterior, decision, self.reglas)
                if motivo is not None:
                    avisos.append(s.insertar_aviso(ev, TIPO_ACTUALIZACION, decision, principal, grupo,
                                                   ahora, motivo))
                continue
            if decision.omitido:
                # Solo si alguna fuente ya estaba en marcha cuando ocurrió: lo
                # anterior a la primera consulta no es un aviso perdido.
                # La salud se lleva por nombre de fuente configurada, que puede no
                # coincidir con Reporte.fuente (emsc_ws produce fuente="emsc").
                vigilado = any(estados.get(n) and estados[n].primer_ok and r.hora >= estados[n].primer_ok
                               for r in grupo for n in self._nombres_de(r.fuente))
                if vigilado and not s.tiene_aviso(ev):
                    avisos.append(s.insertar_aviso(ev, TIPO_OMITIDO, decision, principal, grupo, ahora))
                    logger.warning("sismos: aviso omitido (evento %s, M%.1f, %s)", ev, decision.magnitud,
                                   principal.lugar or "")
                continue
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

    def _cambio_por_confirmacion(self, anterior, grupo: list[Reporte], principal: Reporte,
                                 puntos: Sequence[PuntoInteres], ahora: datetime) -> bool:
        """Lo avisado era preliminar, ahora está confirmado y la magnitud mostrada
        cambió ≥ ``delta_magnitud_confirmacion`` cruzando un umbral."""
        if anterior is None or anterior.confirmacion != PRELIMINAR or anterior.magnitud_mostrada is None:
            return False
        if correlacion.confirmacion(grupo) != CONFIRMADO:
            return False
        edad_min = (ahora - min(r.hora for r in grupo)).total_seconds() / 60
        if edad_min > self.reglas.max_edad_actualizacion_min:
            return False
        delta = abs(principal.magnitud - anterior.magnitud_mostrada)
        return delta >= self.config.delta_magnitud_confirmacion - 1e-9 and reglas.cruza_umbral(
            anterior.magnitud_mostrada, principal.magnitud, reglas.umbrales(self.reglas, puntos))

    def _notificar(self, resultado: ResultadoPaso) -> None:
        for lista, datos in ((self.al_avisar, resultado.avisos), (self.al_alertar, resultado.alertas)):
            for item in datos:
                for funcion in list(lista):
                    try:
                        funcion(item)
                    except Exception:
                        logger.exception("sismos: falló un suscriptor (%r)", funcion)

    # --- Estado ------------------------------------------------------------------

    def atribuciones(self) -> list[dict[str, str]]:
        """Atribuciones de las fuentes activas, sin repetir (para el pie de una UI)."""
        from sismos_cl.fuentes import atribuciones
        return atribuciones(self.fuentes)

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
        """Arranca el hilo del motor y las fuentes con hilo propio (p. ej.
        ``EscuchaEMSC``, que no conecta hasta este momento)."""
        if self._hilo and self._hilo.is_alive():
            return
        for f in self.fuentes:
            iniciar = getattr(f, "iniciar", None)
            if callable(iniciar):
                try:
                    iniciar()
                except Exception:
                    logger.exception("sismos: no se pudo iniciar la fuente %s", f.nombre)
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
        for f in self.fuentes:
            # Fuentes con hilo propio (p. ej. EscuchaEMSC).
            detener = getattr(f, "detener", None)
            if callable(detener):
                try:
                    detener()
                except Exception:
                    logger.exception("sismos: no se pudo detener la fuente %s", f.nombre)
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
