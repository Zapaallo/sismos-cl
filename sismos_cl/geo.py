"""Geometría básica: distancias, regiones y una estimación de intensidad.

Todo en grados decimales (lat, lng) y kilómetros.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

RADIO_TIERRA_KM = 6371.0


def distancia_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Distancia epicentral en superficie (haversine, Tierra esférica)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * RADIO_TIERRA_KM * math.asin(min(1.0, math.sqrt(a)))


def distancia_hipocentral_km(epicentral_km: float, profundidad_km: float | None) -> float:
    """Distancia en línea recta al hipocentro: sqrt(epicentral² + profundidad²).

    Sin profundidad conocida se usa la epicentral. Aproximación plana, válida
    para las distancias de interés (cientos de km)."""
    if profundidad_km is None or profundidad_km <= 0:
        return epicentral_km
    return math.hypot(epicentral_km, profundidad_km)


# --- Regiones -----------------------------------------------------------------

@dataclass(frozen=True)
class Region:
    """Zona geográfica: un rectángulo (bbox) y/o un polígono.

    ``bbox`` es (lat_min, lat_max, lng_min, lng_max). ``poligono`` es una
    secuencia de vértices (lat, lng), cerrado implícitamente. Si hay ambos, el
    punto debe estar en los dos. No cruza el antimeridiano.
    """

    bbox: tuple[float, float, float, float] | None = None
    poligono: tuple[tuple[float, float], ...] | None = None
    nombre: str | None = None

    def contiene(self, lat: float, lng: float) -> bool:
        if self.bbox is None and not self.poligono:
            return True
        if self.bbox is not None:
            lat_min, lat_max, lng_min, lng_max = self.bbox
            if not (lat_min <= lat <= lat_max and lng_min <= lng <= lng_max):
                return False
        return not self.poligono or en_poligono(lat, lng, self.poligono)


# Chile continental y su costa, con margen sobre Argentina y el océano. Es la
# región por defecto de la regla "regional".
REGION_CHILE = Region(bbox=(-57.0, -17.0, -80.0, -66.0), nombre="Chile continental")


def en_poligono(lat: float, lng: float, vertices: Sequence[tuple[float, float]]) -> bool:
    """Punto en polígono por trazado de rayos (vértices en (lat, lng))."""
    dentro = False
    n = len(vertices)
    for i in range(n):
        lat_a, lng_a = vertices[i]
        lat_b, lng_b = vertices[(i + 1) % n]
        if (lat_a > lat) != (lat_b > lat):
            lng_corte = lng_a + (lat - lat_a) * (lng_b - lng_a) / (lat_b - lat_a)
            if lng < lng_corte:
                dentro = not dentro
    return dentro


# --- Intensidad (estimación) -----------------------------------------------------

def intensidad_estimada(magnitud: float, hipocentral_km: float) -> float:
    """ESTIMACIÓN de intensidad Mercalli Modificada (MMI) en un punto.

    Ecuación de predicción de intensidad de Allen, Wald y Worden (2012),
    "Intensity attenuation for active crustal regions", Journal of
    Seismology 16:409-433, modelo con distancia hipocentral R (km):

        Rm = m1 + m2·exp(M − 5)
        I  = c0 + c1·M + c2·ln(√(R² + Rm²))            si R ≤ 50 km
        I  = ... + c4·ln(R / 50)                        si R > 50 km

    con c0=2.085, c1=1.428, c2=−1.402, c4=0.078, m1=−0.209, m2=2.042.

    Es una ecuación genérica para corteza activa: no está calibrada para la
    subducción chilena ni considera el suelo local, la directividad ni la
    profundidad más allá de R. Sirve para ordenar puntos por posible efecto,
    **no** para decidir evacuaciones. Resultado acotado a [1, 12].
    """
    c0, c1, c2, c4, m1, m2 = 2.085, 1.428, -1.402, 0.078, -0.209, 2.042
    r = max(hipocentral_km, 0.1)
    rm = m1 + m2 * math.exp(magnitud - 5)
    intensidad = c0 + c1 * magnitud + c2 * math.log(math.sqrt(r * r + rm * rm))
    if r > 50:
        intensidad += c4 * math.log(r / 50)
    return max(1.0, min(12.0, intensidad))


ROMANOS = ("I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII")


def a_romano(intensidad: float) -> str:
    """Intensidad redondeada en números romanos (I-XII)."""
    return ROMANOS[max(1, min(12, round(intensidad))) - 1]
