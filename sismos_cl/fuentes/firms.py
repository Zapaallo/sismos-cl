"""Fuente NASA FIRMS: focos de calor satelitales (VIIRS y MODIS) en Chile.

**No son incendios confirmados.** Un foco es un píxel caliente detectado por
un satélite en órbita polar (VIIRS: 375 m; MODIS: 1 km). Puede ser un
incendio forestal, una quema agrícola, una fuente industrial (fundición,
antorcha) o un falso positivo (reflejo, borde de nube). Cada alerta lleva
``nivel="preliminar"``, ``extra["confirmado"] = False`` y
``extra["estado_foco"] = "preliminar"``; el estado oficial de un incendio lo
da CONAF (``sismos_cl.fuentes.conaf``). Los focos nunca notifican por sí
solos: cuando un incendio oficial cercano los confirma, el motor los enlaza
(``sismos_cl.focos``) y el foco pasa a ``estado_foco="confirmado"`` con
``extra["confirmado_por"]``.

Latencia medida (22-nov-2026): los archivos se actualizan con cada pasada y
quedan publicados unas 3 h después de la adquisición (en Chile no hay datos
«ultra tiempo real», que FIRMS solo ofrece para EE. UU. y Canadá). Hay
cuatro o más pasadas por día sobre Chile (NOAA-20, NOAA-21, Suomi NPP de día y
de noche; Terra y Aqua para MODIS).

Dos formas de leer, ambas solo GET:

1. **API de áreas** (recomendada): con una ``MAP_KEY`` gratuita
   (https://firms.modaps.eosdis.nasa.gov/api/), pide solo el rectángulo de
   Chile. La clave se lee de ``map_key=`` o de la variable de entorno
   ``SISMOS_FIRMS_MAP_KEY``; nunca se guarda en el repositorio. Límite: 5000
   transacciones cada 10 minutos por clave (aquí: 1 por sensor y consulta).
2. **Archivos regionales sin clave**: los CSV de «Active Fire Data» para
   Sudamérica (24 h / 48 h / 7 d), ~1 MB cada uno, con ETag. Se filtran
   localmente. Es el modo por omisión si no hay clave.

Procesamiento:

- Filtro geográfico: polígono aproximado de Chile continental e insular
  (``POLIGONO_CHILE``; ~10-20 km de error en la frontera andina) más Rapa Nui
  y Juan Fernández. Fuera de él (Argentina, Bolivia, Perú, océano) se descarta.
- Fuentes fijas: se descartan focos a menos de su radio de puntos calientes
  permanentes conocidos (``FUENTES_FIJAS``; configurable).
- Confianza mínima: por omisión ``nominal`` (se descartan los ``low``).
- Agrupación: focos a menos de ``radio_grupo_km`` (2 km) se unen en un
  grupo (enlace simple). Cada grupo es una alerta.

Ciclo de vida:

- ``identificador`` = ``firms-<hora UTC>-<lat>-<lng>`` del primer foco del
  grupo (el más antiguo): no cambia mientras el grupo crece.
- Una sola pasada -> ``VIGENTE``; detectado en más de una pasada ->
  ``ACTUALIZACION`` (persiste o crece).
- Si dos grupos se unen, la alerta resultante lleva en ``referencias`` el
  identificador del grupo absorbido.
- Nunca ``CANCELADA``: un satélite no confirma la extinción. ``vigente_hasta``
  es la última detección + ``ventana`` (24 h); después el grupo deja de
  aparecer.

Atribución pedida por NASA: «We acknowledge the use of data and/or imagery
from NASA's Fire Information for Resource Management System (FIRMS)
(https://www.earthdata.nasa.gov/firms), part of NASA's Earth Science Data and
Information System (ESDIS).»
"""

from __future__ import annotations

import csv
import io
import logging
import math
import os
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.geo import distancia_km, en_poligono
from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta
from sismos_cl.transporte import CacheCondicional, Cliente, ClienteHttp

logger = logging.getLogger(__name__)

FUENTE = "firms"
ATRIBUCION = ("NASA FIRMS (Fire Information for Resource Management System), "
              "parte de NASA ESDIS - https://www.earthdata.nasa.gov/firms")
ENTORNO_MAP_KEY = "SISMOS_FIRMS_MAP_KEY"
URL_API = "https://firms.modaps.eosdis.nasa.gov/api/area/csv"
URL_ARCHIVOS = "https://firms.modaps.eosdis.nasa.gov/data/active_fire"
URL_MAPA = "https://firms.modaps.eosdis.nasa.gov/map/"

# Sensores de la API de áreas (tiempo casi real).
SENSORES_API = ("VIIRS_NOAA20_NRT", "VIIRS_NOAA21_NRT", "VIIRS_SNPP_NRT", "MODIS_NRT")

# Archivos regionales sin clave: (carpeta, prefijo del archivo).
ARCHIVOS_SUDAMERICA = (
    ("noaa-20-viirs-c2", "J1_VIIRS_C2"),
    ("noaa-21-viirs-c2", "J2_VIIRS_C2"),
    ("suomi-npp-viirs-c2", "SUOMI_VIIRS_C2"),
    ("modis-c6.1", "MODIS_C6_1"),
)

# Rectángulo (oeste, sur, este, norte) que cubre Chile continental; para la API.
BBOX_CHILE = (-76.0, -56.6, -66.3, -17.4)

# Polígono aproximado de Chile continental (lat, lng): costa con margen en el
# océano y frontera andina por puntos de paso conocidos. Error de 10-20 km en
# la frontera: un foco justo en la línea puede quedar de cualquier lado.
POLIGONO_CHILE: tuple[tuple[float, float], ...] = (
    (-18.35, -76.0), (-18.35, -70.37), (-17.50, -69.47), (-18.10, -69.15), (-18.90, -69.00),
    (-19.30, -68.65), (-20.00, -68.60), (-20.50, -68.45), (-21.22, -68.25), (-21.60, -68.10),
    (-22.00, -67.95), (-22.83, -67.88), (-22.82, -67.18), (-23.20, -67.20), (-24.40, -68.25),
    (-24.72, -68.54), (-26.00, -68.50), (-26.90, -68.30), (-27.11, -68.54), (-28.07, -69.33),
    (-29.00, -69.95), (-30.20, -69.83), (-31.00, -70.30), (-32.00, -70.20), (-32.83, -70.07),
    (-33.36, -69.77), (-34.00, -69.90), (-34.50, -70.25), (-35.98, -70.40), (-36.50, -70.95),
    (-37.50, -71.15), (-38.66, -70.89), (-39.58, -71.48), (-40.71, -71.94), (-41.50, -71.85),
    (-42.50, -71.75), (-43.50, -71.70), (-44.50, -71.70), (-45.47, -71.60), (-46.54, -71.70),
    (-47.50, -72.40), (-48.50, -72.70), (-49.27, -73.04), (-50.00, -73.40), (-50.70, -72.30),
    (-51.60, -72.30), (-52.00, -71.90), (-52.15, -69.55), (-52.40, -68.43), (-52.65, -68.61),
    (-54.90, -68.61), (-54.95, -66.90), (-55.30, -66.40), (-56.60, -66.40), (-56.60, -76.0),
)

# Territorio insular lejano: (lat, lng, radio_km).
ISLAS = (
    (-27.12, -109.35, 25.0),   # Rapa Nui
    (-33.64, -78.85, 30.0),    # Archipiélago Juan Fernández
)

# Puntos calientes permanentes (no incendios): (lat, lng, radio_km, nombre).
# Se detectan en todas las pasadas, de día y de noche, con todos los sensores.
FUENTES_FIJAS: tuple[tuple[float, float, float, str], ...] = (
    (-22.317, -68.881, 3.0, "Complejo minero-industrial Chuquicamata (Calama)"),
)

CONFIANZAS = ("baja", "nominal", "alta")


@dataclass(frozen=True)
class Foco:
    lat: float
    lng: float
    hora: datetime          # adquisición, UTC
    sensor: str             # "VIIRS" o "MODIS"
    satelite: str           # N20, N21, N, Terra (T), Aqua (A)...
    confianza: str          # "baja" | "nominal" | "alta"
    frp_mw: float | None    # potencia radiativa del fuego
    dia: bool

    @property
    def clave(self) -> str:
        return f"firms-{self.hora:%Y%m%dT%H%MZ}-{self.lat:.3f}-{self.lng:.3f}"


def confianza(valor: str, sensor: str) -> str:
    """VIIRS: l/n/h (o low/nominal/high). MODIS: 0-100 (clases de FIRMS:
    <30 baja, 30-79 nominal, >=80 alta)."""
    texto = (valor or "").strip().lower()
    if texto in ("l", "low"):
        return "baja"
    if texto in ("n", "nominal"):
        return "nominal"
    if texto in ("h", "high"):
        return "alta"
    numero = float(texto)   # ValueError si no se entiende
    if sensor == "VIIRS":
        raise ValueError(f"confianza VIIRS inesperada: {valor!r}")
    return "baja" if numero < 30 else "nominal" if numero < 80 else "alta"


def leer_csv(texto: str) -> list[Foco]:
    """CSV de FIRMS (API o archivo) -> focos. Lanza ``FuenteNoDisponible`` si
    no es un CSV de FIRMS (p. ej. «Invalid MAP_KEY.»)."""
    lector = csv.DictReader(io.StringIO(texto))
    cabecera = set(lector.fieldnames or ())
    requeridas = {"latitude", "longitude", "acq_date", "acq_time", "confidence"}
    if not requeridas <= cabecera:
        muestra = texto.strip().splitlines()[0][:120] if texto.strip() else "(vacío)"
        raise FuenteNoDisponible(f"FIRMS: respuesta inesperada: {muestra}")
    sensor_por_columnas = "MODIS" if "brightness" in cabecera else "VIIRS"
    focos = []
    for fila in lector:
        try:
            instrumento = (fila.get("instrument") or sensor_por_columnas).strip().upper()
            sensor = "MODIS" if instrumento.startswith("MODIS") else "VIIRS"
            hhmm = fila["acq_time"].strip().zfill(4)
            hora = datetime.strptime(f"{fila['acq_date'].strip()} {hhmm}", "%Y-%m-%d %H%M").replace(
                tzinfo=timezone.utc)
            frp = fila.get("frp")
            focos.append(Foco(
                lat=float(fila["latitude"]), lng=float(fila["longitude"]), hora=hora, sensor=sensor,
                satelite=(fila.get("satellite") or "").strip(),
                confianza=confianza(fila["confidence"], sensor),
                frp_mw=float(frp) if frp not in (None, "") else None,
                dia=(fila.get("daynight") or "").strip().upper() == "D",
            ))
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError) as e:
            logger.debug("FIRMS: fila ignorada (%s): %r", e, fila)
    return focos


def en_chile(lat: float, lng: float) -> bool:
    if en_poligono(lat, lng, POLIGONO_CHILE):
        return True
    return any(distancia_km(lat, lng, la, ln) <= r for la, ln, r in ISLAS)


def agrupar(focos: Sequence[Foco], radio_km: float) -> list[list[Foco]]:
    """Enlace simple: dos focos a menos de ``radio_km`` van al mismo grupo.
    Usa una grilla para no comparar todos con todos."""
    if not focos:
        return []
    celda = max(radio_km / 111.0, 1e-3)   # grados de latitud por celda
    padre = list(range(len(focos)))

    def raiz(i: int) -> int:
        while padre[i] != i:
            padre[i] = padre[padre[i]]
            i = padre[i]
        return i

    grilla: dict[tuple[int, int], list[int]] = {}
    for i, f in enumerate(focos):
        escala = max(math.cos(math.radians(f.lat)), 0.1)
        grilla.setdefault((math.floor(f.lat / celda), math.floor(f.lng * escala / celda)), []).append(i)
    for (cy, cx), indices in grilla.items():
        vecinos = [j for dy in (-1, 0, 1) for dx in (-1, 0, 1) for j in grilla.get((cy + dy, cx + dx), ())]
        for i in indices:
            for j in vecinos:
                if j <= i:
                    continue
                a, b = focos[i], focos[j]
                if distancia_km(a.lat, a.lng, b.lat, b.lng) <= radio_km:
                    ri, rj = raiz(i), raiz(j)
                    if ri != rj:
                        padre[rj] = ri
    grupos: dict[int, list[Foco]] = {}
    for i, f in enumerate(focos):
        grupos.setdefault(raiz(i), []).append(f)
    return [sorted(g, key=lambda f: (f.hora, f.lat, f.lng)) for g in grupos.values()]


def grupo_a_alerta(grupo: Sequence[Foco], ventana: timedelta, referencias: Iterable[str] = ()) -> Alerta:
    primero = grupo[0]
    ultima = max(f.hora for f in grupo)
    pasadas = sorted({(f.satelite, f.hora) for f in grupo})
    lat_c = sum(f.lat for f in grupo) / len(grupo)
    lng_c = sum(f.lng for f in grupo) / len(grupo)
    # El píxel MODIS mide ~1 km y el VIIRS ~375 m: margen de medio píxel grande.
    radio = max(distancia_km(lat_c, lng_c, f.lat, f.lng) for f in grupo) + 0.5
    frps = [f.frp_mw for f in grupo if f.frp_mw is not None]
    sensores = sorted({f.sensor for f in grupo})
    conf_max = max((f.confianza for f in grupo), key=CONFIANZAS.index)
    n = len(grupo)
    return Alerta(
        fuente=FUENTE,
        identificador=primero.clave,
        tipo=TipoAlerta.INCENDIO,
        estado=EstadoAlerta.VIGENTE if len(pasadas) == 1 else EstadoAlerta.ACTUALIZACION,
        titulo=f"Foco satelital (no confirmado): {n} {'detecciones' if n != 1 else 'detección'} "
               f"{'/'.join(sensores)} en {lat_c:.3f}, {lng_c:.3f}",
        emitida=primero.hora,
        nivel="preliminar",
        descripcion=(
            f"Foco de calor detectado por satélite, no confirmado como incendio forestal. "
            f"{n} foco(s) en {len(pasadas)} pasada(s); confianza máxima {conf_max}; "
            f"primera detección {primero.hora:%Y-%m-%d %H:%M} UTC, última {ultima:%Y-%m-%d %H:%M} UTC."
            + (f" Potencia radiativa total {sum(frps):.1f} MW." if frps else "")
        ),
        areas=(Area(descripcion="foco satelital (no confirmado)",
                    circulos=((round(lat_c, 4), round(lng_c, 4), round(radio, 2)),)),),
        vigente_hasta=ultima + ventana,
        referencias=tuple(sorted(set(referencias))),
        url=f"{URL_MAPA}#d:24hrs;@{lng_c:.3f},{lat_c:.3f},12z",
        extra={
            "confirmado": False,
            "estado_foco": "preliminar",
            "nota": "foco satelital (no confirmado)",
            "n_focos": n,
            "n_pasadas": len(pasadas),
            "sensores": sensores,
            "satelites": sorted({f.satelite for f in grupo if f.satelite}),
            "confianza_max": conf_max,
            "frp_max_mw": max(frps) if frps else None,
            "frp_total_mw": round(sum(frps), 2) if frps else None,
            "primera_deteccion": primero.hora.isoformat(),
            "ultima_deteccion": ultima.isoformat(),
            "lat": round(lat_c, 5),
            "lng": round(lng_c, 5),
            "atribucion": ATRIBUCION,
        },
    )


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


class FuenteFIRMS(Fuente):
    nombre = FUENTE
    # Los datos llegan por pasada de satélite (pocas por hora como mucho).
    intervalo_s = 600.0
    atribucion = ATRIBUCION

    def __init__(self, cliente: Cliente | None = None, map_key: str | None = None,
                 sensores: Sequence[str] = SENSORES_API,
                 confianza_minima: str = "nominal",
                 radio_grupo_km: float = 2.0,
                 ventana: timedelta = timedelta(hours=24),
                 fuentes_fijas: Sequence[tuple[float, float, float, str]] = FUENTES_FIJAS,
                 reloj: Callable[[], datetime] = _ahora,
                 entorno: dict[str, str] | None = None):
        if confianza_minima not in CONFIANZAS:
            raise ValueError(f"confianza_minima debe ser una de {CONFIANZAS}")
        self.cliente = cliente or ClienteHttp()
        entorno = os.environ if entorno is None else entorno
        self.map_key = (map_key or entorno.get(ENTORNO_MAP_KEY) or "").strip() or None
        self.sensores = tuple(sensores)
        self.confianza_minima = confianza_minima
        self.radio_grupo_km = radio_grupo_km
        self.ventana = ventana
        self.fuentes_fijas = tuple(fuentes_fijas)
        self.reloj = reloj
        self._cache = CacheCondicional()
        self._emitidos: set[str] = set()   # identificadores de la consulta anterior

    @property
    def modo(self) -> str:
        return "api" if self.map_key else "archivos"

    def urls(self, desde: datetime | None) -> list[str]:
        atras = self.reloj() - desde if desde is not None else timedelta(0)
        atras = max(atras, self.ventana)
        if self.map_key:
            # day_range cuenta días UTC hacia atrás incluyendo hoy: 2 cubre 24 h.
            dias = min(5, max(2, math.ceil(atras / timedelta(days=1)) + 1))
            bbox = ",".join(f"{v:g}" for v in BBOX_CHILE)
            return [f"{URL_API}/{self.map_key}/{s}/{bbox}/{dias}" for s in self.sensores]
        periodo = "24h" if atras <= timedelta(hours=24) else "48h" if atras <= timedelta(hours=48) else "7d"
        return [f"{URL_ARCHIVOS}/{carpeta}/csv/{prefijo}_South_America_{periodo}.csv"
                for carpeta, prefijo in ARCHIVOS_SUDAMERICA]

    def _descargar(self, url: str) -> tuple[list[Foco], bool]:
        respuesta = self.cliente.get(url, self._cache.cabeceras(url))
        if respuesta.estado == 304 and self._cache.tiene(url):
            return list(self._cache.valor(url)), True
        if respuesta.estado != 200:
            detalle = respuesta.texto().strip()[:80]
            # La clave no se escribe en los mensajes de error.
            visible = url.replace(self.map_key, "***") if self.map_key else url
            raise FuenteNoDisponible(f"FIRMS respondió {respuesta.estado} para {visible}: {detalle}")
        focos = [f for f in leer_csv(respuesta.texto()) if en_chile(f.lat, f.lng)]
        self._cache.guardar(url, respuesta, focos)
        return focos, False

    def filtrar(self, focos: Iterable[Foco], desde: datetime) -> list[Foco]:
        minima = CONFIANZAS.index(self.confianza_minima)
        salida = []
        for f in focos:
            if f.hora < desde or CONFIANZAS.index(f.confianza) < minima:
                continue
            if any(distancia_km(f.lat, f.lng, la, ln) <= r for la, ln, r, _ in self.fuentes_fijas):
                continue
            salida.append(f)
        return salida

    def consultar(self, desde: datetime | None = None) -> Resultado:
        urls = self.urls(desde)
        focos: list[Foco] = []
        sin_cambios = True
        errores = []
        for url in urls:
            try:
                nuevos, igual = self._descargar(url)
            except FuenteNoDisponible as e:
                # Un sensor caído (p. ej. Suomi NPP fuera de servicio) no
                # debe tapar a los demás.
                errores.append(str(e))
                continue
            focos.extend(nuevos)
            sin_cambios = sin_cambios and igual
        if len(errores) == len(urls):
            raise FuenteNoDisponible("; ".join(errores))
        for e in errores:
            logger.warning("FIRMS: %s", e)
        self._cache.conservar_solo(set(urls))

        corte = self.reloj() - self.ventana
        if desde is not None and desde < corte:
            corte = desde
        # Un foco puede venir en dos archivos (mismo satélite en API y archivo
        # no, pero sí repetido entre periodos): se deja uno por clave.
        unicos = {(f.clave, f.satelite): f for f in self.filtrar(focos, corte)}
        grupos = agrupar(list(unicos.values()), self.radio_grupo_km)

        # Grupos que se unieron: la alerta nueva referencia a la absorbida.
        clave_a_grupo = {f.clave: g[0].clave for g in grupos for f in g}
        referencias: dict[str, set[str]] = {}
        for ident in self._emitidos:
            # El identificador es la clave del primer foco del grupo.
            actual = clave_a_grupo.get(ident)
            if actual is not None and actual != ident:
                referencias.setdefault(actual, set()).add(ident)
        alertas = [grupo_a_alerta(g, self.ventana, referencias.get(g[0].clave, ())) for g in grupos]
        self._emitidos = {a.identificador for a in alertas}
        return Resultado(alertas=alertas, sin_cambios=sin_cambios and not errores)
