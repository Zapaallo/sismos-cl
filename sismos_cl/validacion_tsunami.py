"""Corroboración sísmica de una alerta de tsunami.

Una alerta de tsunami (SHOA ``shoa`` / PTWC ``ptwc``) describe una amenaza,
pero no siempre trae el sismo que la originó de forma utilizable aguas abajo.
Aquí se cruza la alerta con los sismos que el sistema ya sigue para decidir si
existe un terremoto de tamaño, hora y lugar plausibles que la respalde.

Es una **señal de validación, no un filtro**: que no haya respaldo no invalida
la alerta (la fuente sísmica puede no estar aún en el almacén, o ser otra
magnitud/ubicación); solo informa. La autoridad sigue siendo SHOA/SENAPRED.

Funciones puras, sin I/O: el llamador ya trae los eventos (p. ej. de
``Almacen.listar_eventos`` / ``eventos``), que son dicts con ``id``, ``hora``
(ISO UTC), ``lat``, ``lng``, ``magnitud`` y ``magnitud_maxima``; también se
aceptan ``Reporte``.

Coordenadas del epicentro de la alerta: tanto ``shoa`` como ``ptwc`` las
dejan en ``extra["epicentro"]`` = ``[lat, lng]`` (o ``None``); como respaldo
se usa el primer círculo de un área. Si no hay coordenadas, el cruce es solo
por hora y magnitud (``distancia_km`` queda en ``None``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from typing import Any

from sismos_cl.geo import distancia_km

# Los tsunamis son de escala de cuenca: un sismo a más de 1000 km puede generar
# el maremoto que llega a Chile. 1500 km da margen sin volver el radio inútil.
RADIO_KM_DEFECTO = 1500.0


def _a_utc(valor: Any) -> datetime | None:
    """``datetime`` (ingenuo -> se asume UTC) o texto ISO -> ``datetime`` UTC."""
    if isinstance(valor, datetime):
        dt = valor
    elif isinstance(valor, str) and valor:
        try:
            dt = datetime.fromisoformat(valor.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _campo(obj: Any, nombre: str) -> Any:
    """Campo de un dict o de un objeto (``Reporte``, ``Alerta``)."""
    if isinstance(obj, Mapping):
        return obj.get(nombre)
    return getattr(obj, nombre, None)


def _num(valor: Any) -> float | None:
    try:
        return float(valor)
    except (TypeError, ValueError):
        return None


def _tipo(alerta: Any) -> str:
    """Tipo de la alerta como texto, sea ``Alerta`` (enum) o dict (texto)."""
    t = _campo(alerta, "tipo")
    return str(getattr(t, "value", t) or "")


def _coords_alerta(alerta: Any) -> tuple[float, float] | None:
    """Epicentro de la alerta: ``extra["epicentro"]`` o el primer círculo de
    un área. ``None`` si no hay geometría utilizable."""
    extra = _campo(alerta, "extra")
    epi = extra.get("epicentro") if isinstance(extra, Mapping) else None
    if isinstance(epi, (list, tuple)) and len(epi) >= 2:
        lat, lng = _num(epi[0]), _num(epi[1])
        if lat is not None and lng is not None:
            return lat, lng
    for area in _campo(alerta, "areas") or ():
        circulos = _campo(area, "circulos") or ()
        for c in circulos:
            if len(c) >= 2:
                lat, lng = _num(c[0]), _num(c[1])
                if lat is not None and lng is not None:
                    return lat, lng
    return None


def respaldo_sismico(alerta: Any, eventos: Iterable[Any], *, ventana_min: float = 90,
                     magnitud_min: float = 6.5, radio_km: float | None = None) -> dict | None:
    """Mejor sismo que respalda la alerta de tsunami, o ``None``.

    Un evento respalda la alerta si está dentro de ``ventana_min`` minutos de
    su hora de emisión, tiene magnitud ``>= magnitud_min`` y —cuando tanto la
    alerta como el evento traen coordenadas— cae dentro de ``radio_km`` (por
    omisión ``RADIO_KM_DEFECTO``). Sin coordenadas en alguno de los dos, el
    cruce es solo por hora y magnitud y ``distancia_km`` queda en ``None``.

    La magnitud del evento se toma de ``magnitud_maxima`` (la mayor entre
    fuentes) si existe, si no de ``magnitud``; un evento sin magnitud se
    ignora. El "mejor" es el de menor diferencia de tiempo y, a igualdad, el
    de mayor magnitud. Devuelve
    ``{"evento_id", "magnitud", "distancia_km", "delta_min"}``.
    """
    emitida = _a_utc(_campo(alerta, "emitida"))
    if emitida is None:
        return None
    radio = RADIO_KM_DEFECTO if radio_km is None else radio_km
    coords_a = _coords_alerta(alerta)

    mejor: tuple[float, float] | None = None   # clave de orden (delta_min, -magnitud)
    elegido: dict | None = None
    for ev in eventos:
        magnitud = _num(_campo(ev, "magnitud_maxima"))
        if magnitud is None:
            magnitud = _num(_campo(ev, "magnitud"))
        if magnitud is None or magnitud < magnitud_min:
            continue
        hora = _a_utc(_campo(ev, "hora"))
        if hora is None:
            continue
        delta_min = abs((emitida - hora).total_seconds()) / 60.0
        if delta_min > ventana_min:
            continue
        distancia = None
        lat, lng = _num(_campo(ev, "lat")), _num(_campo(ev, "lng"))
        if coords_a is not None and lat is not None and lng is not None:
            distancia = distancia_km(coords_a[0], coords_a[1], lat, lng)
            if distancia > radio:
                continue
        clave = (delta_min, -magnitud)
        if mejor is None or clave < mejor:
            mejor = clave
            evento_id = _campo(ev, "id")
            if evento_id is None:
                evento_id = _campo(ev, "id_fuente")
            elegido = {
                "evento_id": evento_id,
                "magnitud": magnitud,
                "distancia_km": round(distancia, 1) if distancia is not None else None,
                "delta_min": round(delta_min, 1),
            }
    return elegido


def con_respaldo(alerta_dict: Mapping[str, Any], eventos: Iterable[Any], **kw: Any) -> dict:
    """Copia superficial del dict de la alerta con ``respaldada_por_sismo``
    (bool) y ``respaldo_sismico`` (el match o ``None``) en el primer nivel.

    Solo tiene sentido para alertas de tsunami; para cualquier otro tipo se
    devuelve el dict sin cambios (no se agregan claves)."""
    if _tipo(alerta_dict) != "tsunami":
        return dict(alerta_dict)
    match = respaldo_sismico(alerta_dict, eventos, **kw)
    return {**alerta_dict, "respaldada_por_sismo": match is not None, "respaldo_sismico": match}
