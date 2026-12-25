"""Verificaciones de sanidad de una ``Alerta`` antes de confiar en ella.

Son chequeos *puros* y baratos sobre los valores de una alerta recién armada
por una fuente: atrapan lo que delata un error de parseo o un cambio en el
formato del origen (una hora en el futuro, una vigencia anterior a la emisión,
una coordenada en Europa, un nivel que la fuente nunca emite, un título vacío).

``revisar_alerta`` devuelve una lista de problemas en español (lista vacía =
sana) y **nunca** lanza: un campo ausente o con tipo inesperado es, a lo más,
otro problema en la lista. Acepta tanto un objeto ``Alerta`` como el dict que
sirve el almacén (``alerta_a_dict``), donde las horas pueden venir como texto
ISO y las áreas como dicts.

Es una verificación deliberadamente *generosa*: solo marca lo claramente
erróneo. Los vocabularios de ``nivel`` son orientativos (ver
``NIVELES_CONOCIDOS``).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone

from sismos_cl.geo import REGION_CHILE
from sismos_cl.modelos import Alerta, TipoAlerta
from sismos_cl.texto import plano

# Margen hacia el futuro que se tolera en ``emitida`` (desfase de relojes).
TOLERANCIA_FUTURO = timedelta(minutes=10)

# Rectángulo (lat_min, lat_max, lng_min, lng_max) para marcar coordenadas
# claramente fuera de Chile (p. ej. un par (lng, lat) invertido, o un error de
# parseo que deja el punto en Europa). Se parte del bbox de la región sísmica
# por defecto (``geo.REGION_CHILE``, el mismo que usa ``Config.region_bbox``) y
# se ensancha al oeste hasta -110 para no marcar Rapa Nui / Isla Sala y Gómez
# (lng ~-105..-109), que el bbox sísmico no cubre. La franja antártica chilena
# (lat < -57) queda fuera: es una verificación orientativa, no una frontera.
_LAT_MIN, _LAT_MAX, _, _LNG_MAX = REGION_CHILE.bbox
BBOX_CHILE: tuple[float, float, float, float] = (_LAT_MIN, _LAT_MAX, -110.0, _LNG_MAX)

# Niveles que cada tipo emite de verdad, según las fuentes (SHOA/PTWC para
# tsunami; CONAF/FIRMS para incendio; SENAPRED/DMC/DGA/AireChile/Directemar para
# meteorológica; SEC/SENAPRED para emergencia). Se comparan normalizados con
# ``texto.plano`` (minúsculas, sin tildes). Lista ORIENTATIVA y generosa: un
# tipo que no esté aquí (evacuación, otra) no se revisa; ``nivel`` None tampoco.
NIVELES_CONOCIDOS: dict[TipoAlerta, frozenset[str]] = {
    TipoAlerta.TSUNAMI: frozenset(map(plano, (
        "informativo", "precaucion", "alerta", "alarma", "cancelacion",
        # PTWC emite en inglés.
        "warning", "threat", "advisory", "watch", "information",
    ))),
    TipoAlerta.INCENDIO: frozenset(map(plano, (
        "en combate", "controlado", "extinguido", "preliminar",
    ))),
    TipoAlerta.METEOROLOGICA: frozenset(map(plano, (
        "azul", "amarilla", "roja", "verde", "temprana_preventiva",
        "alerta", "alarma", "aviso", "precaucion", "cancelacion",
        "preemergencia", "emergencia", "especial", "maltiempo", "temporal",
    ))),
    TipoAlerta.EMERGENCIA: frozenset(map(plano, (
        "menor", "mayor", "roja", "amarilla", "temprana_preventiva",
        "precaucion", "cancelacion", "evacuar",
    ))),
}


def revisar_alerta(alerta: Alerta | Mapping, ahora: datetime) -> list[str]:
    """Problemas de sanidad de ``alerta`` (lista vacía = sana). No lanza.

    ``ahora`` debe ser ``datetime`` con zona (UTC). ``alerta`` es un objeto
    ``Alerta`` o el dict servido por el almacén.
    """
    problemas: list[str] = []
    ahora_utc = _utc(ahora)

    # 1. emitida: con zona UTC y no en el futuro (más allá de la tolerancia).
    emitida = _como_dt(_obtener(alerta, "emitida"))
    if emitida is None:
        problemas.append("emitida ausente o inválida")
    else:
        if emitida.tzinfo is None:
            problemas.append("emitida sin zona horaria (se espera UTC)")
        if _utc(emitida) > ahora_utc + TOLERANCIA_FUTURO:
            problemas.append("emitida en el futuro")

    # 2. vigente_hasta, si viene, posterior a emitida.
    vigente = _como_dt(_obtener(alerta, "vigente_hasta"))
    if vigente is not None and emitida is not None and _utc(vigente) <= _utc(emitida):
        problemas.append("vigente_hasta anterior a emitida")

    # 3. coordenadas con geometría dentro del bbox de Chile.
    lat_min, lat_max, lng_min, lng_max = BBOX_CHILE
    for area in _obtener(alerta, "areas") or ():
        for lat, lng in _coordenadas(area):
            if not (lat_min <= lat <= lat_max and lng_min <= lng <= lng_max):
                problemas.append(f"coordenada fuera de Chile: {lat:.4f}, {lng:.4f}")

    # 4. nivel dentro del vocabulario conocido del tipo (si lo hay).
    nivel = _obtener(alerta, "nivel")
    tipo = _obtener(alerta, "tipo")
    conocidos = NIVELES_CONOCIDOS.get(tipo) if tipo is not None else None
    if nivel is not None and conocidos is not None and plano(str(nivel)) not in conocidos:
        problemas.append(f"nivel desconocido para {_valor_tipo(tipo)}: {nivel}")

    # 5. título no vacío.
    titulo = _obtener(alerta, "titulo")
    if not (isinstance(titulo, str) and titulo.strip()):
        problemas.append("titulo vacio")

    return problemas


def es_sana(alerta: Alerta | Mapping, ahora: datetime) -> bool:
    """``True`` si ``revisar_alerta`` no encuentra problemas."""
    return not revisar_alerta(alerta, ahora)


# --- Auxiliares ---------------------------------------------------------------

def _obtener(alerta: Alerta | Mapping, campo: str):
    """Lee ``campo`` de un ``Alerta`` o de un dict servido, sin lanzar."""
    if isinstance(alerta, Mapping):
        return alerta.get(campo)
    return getattr(alerta, campo, None)


def _como_dt(valor) -> datetime | None:
    """``datetime`` a partir de un ``datetime`` o de texto ISO; None si no."""
    if isinstance(valor, str):
        try:
            return datetime.fromisoformat(valor)
        except ValueError:
            return None
    return valor if isinstance(valor, datetime) else None


def _utc(dt: datetime) -> datetime:
    """``dt`` en UTC; un naive se asume UTC (solo para poder comparar)."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _coordenadas(area):
    """(lat, lng) de círculos y vértices de polígonos de un ``Area`` o dict.

    Los círculos son (lat, lng, radio); los polígonos, vértices (lng, lat).
    Un área solo con región/comuna no aporta coordenadas. No lanza ante datos
    malformados: simplemente los omite.
    """
    for c in _obtener(area, "circulos") or ():
        try:
            yield float(c[0]), float(c[1])
        except (TypeError, ValueError, IndexError):
            continue
    for poligono in _obtener(area, "poligonos") or ():
        for vertice in poligono or ():
            try:
                yield float(vertice[1]), float(vertice[0])   # (lng, lat) -> (lat, lng)
            except (TypeError, ValueError, IndexError):
                continue


def _valor_tipo(tipo) -> str:
    """Nombre del tipo para el mensaje (valor del enum o su texto)."""
    return tipo.value if isinstance(tipo, TipoAlerta) else str(tipo)
