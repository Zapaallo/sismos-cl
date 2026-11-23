"""Agrupación de reportes de distintas fuentes en un mismo evento (sismo).

Reglas para que dos reportes sean el mismo sismo:

- Son de fuentes **distintas**. Dos reportes distintos de una misma fuente
  nunca comparten grupo (una réplica 60 s después no es el mismo sismo).
- |Δt| ≤ ``ventana_s`` (90 s), distancia epicentral ≤ ``distancia_km``
  (150 km) y |ΔM| ≤ ``delta_magnitud`` (1.0).
- Enlace completo: en un grupo, **todos** los pares de reportes cumplen lo
  anterior (no se encadenan reportes por transitividad).

El algoritmo es aglomerativo y determinista: ordena todos los pares
compatibles por cercanía (tiempo, distancia y magnitud normalizados) y los va
uniendo del más cercano al más lejano si la unión sigue siendo válida. Así,
con dos reportes CSN a 60 s y uno USGS cerca de ambos, el USGS se queda con
el más parecido y el otro CSN queda como evento propio.

Todo se recalcula sobre un conjunto de reportes, así que una corrección de
hora o ubicación (o un cambio de id en USGS) reagrupa sin estado escondido.
``asignar_eventos`` mantiene estables los ids de evento entre recálculos.

El valor que se muestra de un evento es el de la fuente con mayor prioridad
(``PRIORIDAD_FUENTES``: CSN mide mejor los sismos chilenos, luego GFZ, USGS,
EMSC y cualquier otra en orden alfabético). Un reporte de un agregador con
``autoridad="CSN"`` (EMSC retransmitiendo la solución del CSN) cuenta como de
autoría CSN para mostrar, si no hay un reporte propio del CSN.

Estado de confirmación de un evento (``confirmacion``):

- ``preliminar``: solo soluciones automáticas o de agencias no autoritativas.
- ``informado``: hay una solución del CSN vista a través de un agregador.
- ``confirmado``: hay un reporte del CSN, o uno revisado (USGS, GFZ...).
- ``descartado``: lo asigna el motor (retractado, o preliminar que nadie
  corroboró a tiempo).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from sismos_cl import geo
from sismos_cl.modelos import Reporte

PRIORIDAD_FUENTES: tuple[str, ...] = ("csn", "gfz", "usgs", "emsc")

PRELIMINAR = "preliminar"
INFORMADO = "informado"
CONFIRMADO = "confirmado"
DESCARTADO = "descartado"
# La agencia autoritativa para Chile.
AUTORIDAD_CSN = "csn"

Clave = tuple[str, str]   # (fuente, id_fuente)


@dataclass(frozen=True)
class ParametrosCorrelacion:
    ventana_s: float = 90.0
    distancia_km: float = 150.0
    delta_magnitud: float = 1.0
    prioridad: tuple[str, ...] = PRIORIDAD_FUENTES


def clave(reporte: Reporte) -> Clave:
    return (reporte.fuente, reporte.id_fuente)


def prioridad(fuente: str, orden: Sequence[str] = PRIORIDAD_FUENTES) -> tuple[int, str]:
    """Menor es más prioritario. Fuentes fuera de ``orden`` van después, por nombre."""
    return (orden.index(fuente) if fuente in orden else len(orden), fuente)


def autoria_csn(r: Reporte) -> bool:
    """El reporte es una solución del CSN (propia o retransmitida por un agregador)."""
    return r.fuente == AUTORIDAD_CSN or (r.autoridad or "").strip().lower() == AUTORIDAD_CSN


def prioridad_reporte(r: Reporte, orden: Sequence[str] = PRIORIDAD_FUENTES) -> tuple:
    """Como ``prioridad`` pero un reporte con autoría CSN va justo detrás del
    reporte propio del CSN y antes que las demás fuentes."""
    if r.fuente != AUTORIDAD_CSN and autoria_csn(r) and AUTORIDAD_CSN in orden:
        return (*prioridad(AUTORIDAD_CSN, orden), 1)
    return (*prioridad(r.fuente, orden), 0)


def principal(grupo: Iterable[Reporte], orden: Sequence[str] = PRIORIDAD_FUENTES) -> Reporte:
    """El reporte cuyos valores se muestran: el de la fuente más prioritaria."""
    return min(grupo, key=lambda r: (prioridad_reporte(r, orden), r.hora, r.id_fuente))


def confirmacion(grupo: Iterable[Reporte]) -> str:
    """``confirmado``, ``informado`` o ``preliminar`` según los reportes del grupo
    (``descartado`` lo decide el motor)."""
    grupo = list(grupo)
    if any(r.fuente == AUTORIDAD_CSN or r.revisado for r in grupo):
        return CONFIRMADO
    if any(autoria_csn(r) for r in grupo):
        return INFORMADO
    return PRELIMINAR


def _diferencias(a: Reporte, b: Reporte) -> tuple[float, float, float]:
    dt = abs((a.hora - b.hora).total_seconds())
    km = geo.distancia_km(a.lat, a.lng, b.lat, b.lng)
    dm = abs(a.magnitud - b.magnitud)
    return dt, km, dm


def compatibles(a: Reporte, b: Reporte, p: ParametrosCorrelacion | None = None) -> bool:
    p = p or ParametrosCorrelacion()
    if a.fuente == b.fuente:
        return False
    dt, km, dm = _diferencias(a, b)
    return dt <= p.ventana_s and km <= p.distancia_km and dm <= p.delta_magnitud + 1e-9


def puntaje(a: Reporte, b: Reporte, p: ParametrosCorrelacion | None = None) -> float:
    """Qué tan parecidos son (0 = idénticos). Solo tiene sentido entre compatibles."""
    p = p or ParametrosCorrelacion()
    dt, km, dm = _diferencias(a, b)
    return dt / p.ventana_s + km / p.distancia_km + dm / max(p.delta_magnitud, 1e-9)


def agrupar(reportes: Iterable[Reporte], p: ParametrosCorrelacion | None = None) -> list[list[Reporte]]:
    """Agrupa reportes en eventos. Cada grupo sale ordenado por prioridad de
    fuente; los grupos, por hora del reporte principal."""
    p = p or ParametrosCorrelacion()
    # Un reporte por clave (el último gana) y orden estable.
    unicos = {clave(r): r for r in reportes}
    lista = sorted(unicos.values(), key=lambda r: (r.hora, r.fuente, r.id_fuente))

    pares = []
    for i, a in enumerate(lista):
        for j in range(i + 1, len(lista)):
            b = lista[j]
            if (b.hora - a.hora).total_seconds() > p.ventana_s:
                break   # ordenados por hora: los siguientes están aún más lejos
            if compatibles(a, b, p):
                pares.append((puntaje(a, b, p), clave(a), clave(b), i, j))
    pares.sort()

    grupo_de = list(range(len(lista)))            # índice -> id de grupo
    miembros: dict[int, list[int]] = {i: [i] for i in range(len(lista))}
    for _, _, _, i, j in pares:
        gi, gj = grupo_de[i], grupo_de[j]
        if gi == gj:
            continue
        fuentes_i = {lista[k].fuente for k in miembros[gi]}
        if any(lista[k].fuente in fuentes_i for k in miembros[gj]):
            continue   # el grupo ya tiene un reporte de esa fuente
        if not all(compatibles(lista[x], lista[y], p) for x in miembros[gi] for y in miembros[gj]):
            continue   # enlace completo
        for k in miembros[gj]:
            grupo_de[k] = gi
        miembros[gi].extend(miembros.pop(gj))

    grupos = [sorted((lista[k] for k in ks), key=lambda r: prioridad_reporte(r, p.prioridad))
              for ks in miembros.values()]
    grupos.sort(key=lambda g: (g[0].hora, g[0].fuente, g[0].id_fuente))
    return grupos


def asignar_eventos(
    grupos: Sequence[Sequence[Reporte]],
    evento_de: Mapping[Clave, int],
    orden: Sequence[str] = PRIORIDAD_FUENTES,
) -> list[int | None]:
    """Decide qué id de evento existente conserva cada grupo tras reagrupar.

    ``evento_de`` es el evento que tenía cada reporte antes. Un evento queda
    con el grupo que reúne más de sus reportes; en empate, con el grupo que
    contiene su reporte de mayor prioridad. Cada evento se asigna a lo más a
    un grupo; los grupos sin evento devuelven ``None`` (evento nuevo).
    """
    candidatos = []
    for indice, grupo in enumerate(grupos):
        votos: dict[int, list[Reporte]] = {}
        for r in grupo:
            evento = evento_de.get(clave(r))
            if evento is not None:
                votos.setdefault(evento, []).append(r)
        for evento, reportes in votos.items():
            mejor = min(prioridad_reporte(r, orden) for r in reportes)
            candidatos.append((-len(reportes), mejor, evento, indice))
    candidatos.sort()

    asignado: list[int | None] = [None] * len(grupos)
    usados: set[int] = set()
    for _, _, evento, indice in candidatos:
        if asignado[indice] is None and evento not in usados:
            asignado[indice] = evento
            usados.add(evento)
    return asignado
