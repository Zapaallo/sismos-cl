"""Cuándo un evento sísmico genera aviso, y a qué puntos de interés afecta.

Reglas (un evento puede cumplir varias):

- ``cercano``: M ≥ umbral a ≤ radio de **algún** punto de interés. Cada punto
  puede tener su propio umbral y radio. Se listan **todos** los puntos
  afectados con su distancia (hipocentral por defecto), no solo el más
  cercano. No depende de ninguna región.
- ``regional``: M ≥ umbral alto con epicentro dentro de la región configurada
  (bbox y/o polígono). La región se aplica **solo** a esta regla.
- ``tsunami``: la fuente marca posible tsunami (p. ej. la bandera ``tsunami``
  de USGS). Afecta a los puntos con la etiqueta ``costero``. No es una alerta
  oficial: las alertas oficiales llegan como ``Alerta`` (SHOA, SENAPRED, PTWC).

Un evento se evalúa con **todos** sus reportes: basta que una fuente supere
el umbral (criterio conservador). La magnitud del aviso es la mayor de los
reportes que cumplieron alguna regla.

Antigüedad: un evento más viejo que ``antiguedad_max_min`` (60 min) al
evaluarlo no genera aviso ``nuevo``; la decisión sale marcada ``omitido`` para
que el motor registre un ``aviso_omitido`` (típicamente tras un corte). Las
**actualizaciones** de un evento ya avisado siguen hasta
``max_edad_actualizacion_min`` (6 h): las revisiones de magnitud llegan tarde
y una subida de 6.2 a 7.5 tiene que llegar igual.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sismos_cl import geo
from sismos_cl.geo import REGION_CHILE, Region
from sismos_cl.modelos import Reporte

CERCANO = "cercano"
REGIONAL = "regional"
TSUNAMI = "tsunami"
# Orden de importancia, de mayor a menor.
REGLAS = (TSUNAMI, REGIONAL, CERCANO)

# Niveles por magnitud (umbral inferior, nombre), de menor a mayor.
NIVELES: tuple[tuple[float, str], ...] = (
    (float("-inf"), "menor"),
    (5.0, "moderado"),
    (6.0, "fuerte"),
    (7.0, "mayor"),
    (8.0, "gran"),
)


@dataclass(frozen=True)
class PuntoInteres:
    """Un lugar que importa al consumidor (oficina, planta, ciudad...)."""

    id: str
    nombre: str
    lat: float
    lng: float
    magnitud_min: float | None = None   # umbral propio de "cercano" (None = el general)
    radio_km: float | None = None       # radio propio de "cercano" (None = el general)
    etiquetas: Mapping[str, Any] = field(default_factory=dict, hash=False, compare=False)

    def etiqueta(self, nombre: str, defecto: Any = None) -> Any:
        return self.etiquetas.get(nombre, defecto)


@dataclass(frozen=True)
class ConfigReglas:
    cercano_magnitud_min: float = 4.5
    cercano_radio_km: float = 200.0
    usar_distancia_hipocentral: bool = True
    regional_magnitud_min: float = 6.5
    region: Region = REGION_CHILE
    tsunami_activo: bool = True
    tsunami_etiqueta: str = "costero"
    antiguedad_max_min: float = 60.0
    max_edad_actualizacion_min: float = 360.0
    delta_magnitud_actualizacion: float = 0.5
    niveles: tuple[tuple[float, str], ...] = NIVELES
    estimar_intensidad: bool = True


@dataclass(frozen=True)
class Afectado:
    punto_id: str
    nombre: str
    distancia_km: float               # epicentral
    distancia_hipocentral_km: float
    motivos: tuple[str, ...]          # reglas por las que está afectado
    intensidad_estimada: float | None = None   # MMI, solo una estimación (ver geo)

    def como_dict(self) -> dict:
        return {
            "punto_id": self.punto_id,
            "nombre": self.nombre,
            "distancia_km": round(self.distancia_km, 1),
            "distancia_hipocentral_km": round(self.distancia_hipocentral_km, 1),
            "motivos": list(self.motivos),
            "intensidad_estimada": (round(self.intensidad_estimada, 1)
                                    if self.intensidad_estimada is not None else None),
        }


@dataclass(frozen=True)
class EstadoAviso:
    """Lo que se avisó de un evento; para decidir si un cambio merece actualización."""

    reglas: frozenset[str]
    nivel: str
    magnitud: float
    afectados: frozenset[str]
    magnitud_mostrada: float | None = None   # la del reporte principal en el último aviso
    confirmacion: str | None = None          # estado de confirmación en el último aviso


@dataclass(frozen=True)
class Decision:
    reglas: tuple[str, ...]           # en orden de REGLAS
    nivel: str
    magnitud: float
    afectados: tuple[Afectado, ...]   # ordenados por distancia
    tsunami: bool = False
    omitido: bool = False             # superó la antigüedad máxima: no se avisa como nuevo
    edad_min: float = 0.0             # minutos desde el sismo al evaluar

    @property
    def regla(self) -> str:
        return self.reglas[0]

    def estado(self) -> EstadoAviso:
        return EstadoAviso(frozenset(self.reglas), self.nivel, self.magnitud,
                           frozenset(a.punto_id for a in self.afectados))


def nivel_de(magnitud: float, niveles: Sequence[tuple[float, str]] = NIVELES) -> str:
    nombre = niveles[0][1]
    for umbral, n in niveles:
        if magnitud >= umbral:
            nombre = n
    return nombre


def _indice_nivel(nombre: str, niveles: Sequence[tuple[float, str]]) -> int:
    for i, (_, n) in enumerate(niveles):
        if n == nombre:
            return i
    return -1


def evaluar(
    reportes: Iterable[Reporte],
    puntos: Sequence[PuntoInteres],
    cfg: ConfigReglas,
    ahora: datetime,
) -> Decision | None:
    """Evalúa un evento (todos sus reportes). ``None`` si no cumple ninguna regla."""
    reportes = list(reportes)
    if not reportes:
        return None
    reglas: set[str] = set()
    magnitud = None
    # punto_id -> (distancia usada, Afectado)
    afectados: dict[str, tuple[float, Afectado]] = {}
    motivos: dict[str, set[str]] = {}

    def anotar(punto: PuntoInteres, r: Reporte, motivo: str, epi: float, hipo: float) -> None:
        motivos.setdefault(punto.id, set()).add(motivo)
        usada = hipo if cfg.usar_distancia_hipocentral else epi
        actual = afectados.get(punto.id)
        if actual is None or usada < actual[0]:
            intensidad = geo.intensidad_estimada(r.magnitud, hipo) if cfg.estimar_intensidad else None
            afectados[punto.id] = (usada, Afectado(punto.id, punto.nombre, epi, hipo, (), intensidad))

    for r in reportes:
        cumple = False
        for punto in puntos:
            epi = geo.distancia_km(r.lat, r.lng, punto.lat, punto.lng)
            hipo = geo.distancia_hipocentral_km(epi, r.profundidad_km)
            usada = hipo if cfg.usar_distancia_hipocentral else epi
            m_min = punto.magnitud_min if punto.magnitud_min is not None else cfg.cercano_magnitud_min
            radio = punto.radio_km if punto.radio_km is not None else cfg.cercano_radio_km
            if r.magnitud >= m_min and usada <= radio:
                reglas.add(CERCANO)
                cumple = True
                anotar(punto, r, CERCANO, epi, hipo)
            if cfg.tsunami_activo and r.tsunami and punto.etiqueta(cfg.tsunami_etiqueta):
                anotar(punto, r, TSUNAMI, epi, hipo)
        if r.magnitud >= cfg.regional_magnitud_min and cfg.region.contiene(r.lat, r.lng):
            reglas.add(REGIONAL)
            cumple = True
        if cfg.tsunami_activo and r.tsunami:
            reglas.add(TSUNAMI)
            cumple = True
        if cumple and (magnitud is None or r.magnitud > magnitud):
            magnitud = r.magnitud

    if not reglas or magnitud is None:
        return None

    lista = []
    for punto_id, (usada, a) in afectados.items():
        orden_motivos = tuple(m for m in REGLAS if m in motivos[punto_id])
        lista.append((usada, a.nombre, Afectado(a.punto_id, a.nombre, a.distancia_km,
                                                a.distancia_hipocentral_km, orden_motivos,
                                                a.intensidad_estimada)))
    lista.sort(key=lambda t: (t[0], t[1]))

    hora = min(r.hora for r in reportes)
    return Decision(
        reglas=tuple(r for r in REGLAS if r in reglas),
        nivel=nivel_de(magnitud, cfg.niveles),
        magnitud=magnitud,
        afectados=tuple(a for _, _, a in lista),
        tsunami=any(r.tsunami for r in reportes),
        omitido=ahora - hora > timedelta(minutes=cfg.antiguedad_max_min),
        edad_min=(ahora - hora).total_seconds() / 60,
    )


def umbrales(cfg: ConfigReglas, puntos: Sequence[PuntoInteres] = ()) -> set[float]:
    """Magnitudes en que cambia alguna regla o nivel."""
    valores = {cfg.cercano_magnitud_min, cfg.regional_magnitud_min}
    valores |= {u for u, _ in cfg.niveles if u != float("-inf")}
    valores |= {p.magnitud_min for p in puntos if p.magnitud_min is not None}
    return valores


def cruza_umbral(m1: float, m2: float, valores: Iterable[float]) -> bool:
    """Entre ``m1`` y ``m2`` hay algún umbral (en cualquier sentido)."""
    bajo, alto = min(m1, m2), max(m1, m2)
    return any(bajo < u <= alto for u in valores)


def motivo_actualizacion(anterior: EstadoAviso, nueva: Decision, cfg: ConfigReglas) -> str | None:
    """Por qué ``nueva`` merece un aviso de actualización frente a lo ya
    avisado, o ``None`` si no lo merece. Solo se re-avisa cuando la situación
    empeora o se amplía; las bajas de magnitud no generan aviso."""
    if set(nueva.reglas) - anterior.reglas:
        return "regla"
    if _indice_nivel(nueva.nivel, cfg.niveles) > _indice_nivel(anterior.nivel, cfg.niveles):
        return "nivel"
    if nueva.magnitud - anterior.magnitud >= cfg.delta_magnitud_actualizacion - 1e-9:
        return "magnitud"
    if {a.punto_id for a in nueva.afectados} - anterior.afectados:
        return "afectados"
    return None
