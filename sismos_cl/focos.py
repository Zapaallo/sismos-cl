"""Correlación entre focos satelitales (FIRMS) e incendios oficiales (CONAF).

Un foco satelital es información preliminar: no notifica por sí solo. Cuando
un incendio oficial (CONAF, o cualquier alerta de incendio que no sea un foco
y no esté marcada ``extra["confirmado"] is False``) queda cerca de uno o más
focos en el tiempo y el espacio, se enlazan:

- en el incendio oficial, ``extra["focos_satelitales"]``::

      {"ids": ["firms-...", ...], "cantidad": 2,
       "primera_deteccion": "2026-11-22T18:40:00+00:00", "fuente": "firms"}

- en cada foco, ``extra["confirmado_por"]``::

      {"fuente": "conaf", "identificador": "conaf-123",
       "titulo": "Incendio forestal «X», Comuna, Región", "distancia_km": 0.8}

  y además ``extra["estado_foco"] = "confirmado"`` y
  ``extra["confirmado"] = True`` (sigue siendo de la fuente ``firms``).

Criterio (``ParametrosFocos``): la distancia entre las áreas (centro a
centro menos los dos radios) es ``<= distancia_km`` y el periodo en que el
foco se vio (primera a última detección) toca la ventana
``[emitida - antes, emitida + despues]`` del incendio oficial.

Los enlaces se guardan en la tabla ``enlaces_focos`` del almacén (uno por
foco: el incendio más cercano). Así sobreviven a que la fuente vuelva a
emitir el foco o el incendio sin esos campos, a que el foco se actualice o
caduque, y a que dos grupos de focos se unan (el grupo resultante hereda el
enlace del absorbido por ``referencias``). El motor llama a ``preparar``
antes de guardar cada alerta (añade los enlaces ya conocidos: si nada cambió,
la alerta queda igual y no se vuelve a difundir) y a ``enlazar`` solo cuando
la alerta guardada es nueva o cambió (busca enlaces nuevos en ambos sentidos).
Funciona en ambos órdenes de llegada y es idempotente.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sismos_cl.geo import distancia_km
from sismos_cl.modelos import Alerta

# Fuentes cuyas alertas de incendio son focos satelitales (no confirmados).
FUENTES_FOCOS = frozenset({"firms"})
ESTADOS_FOCO = ("preliminar", "confirmado")


@dataclass(frozen=True)
class ParametrosFocos:
    distancia_km: float = 3.0                 # entre el área del foco y la del incendio
    antes: timedelta = timedelta(hours=24)    # focos vistos hasta 24 h antes del inicio oficial
    despues: timedelta = timedelta(hours=6)   # ... y hasta 6 h después


# --- Lectura de alertas (Alerta o dict del almacén) ------------------------------

def _como_dict(alerta: Alerta | Mapping[str, Any]) -> Mapping[str, Any]:
    if isinstance(alerta, Alerta):
        return {"fuente": alerta.fuente, "identificador": alerta.identificador, "tipo": alerta.tipo.value,
                "titulo": alerta.titulo, "emitida": alerta.emitida, "extra": alerta.extra,
                "referencias": list(alerta.referencias),
                "areas": [dataclasses.asdict(a) for a in alerta.areas]}
    return alerta


def _tipo(d: Mapping[str, Any]) -> str:
    t = d.get("tipo")
    return str(getattr(t, "value", t) or "")


def _extra(d: Mapping[str, Any]) -> Mapping[str, Any]:
    extra = d.get("extra")
    return extra if isinstance(extra, Mapping) else {}


def es_foco(alerta: Alerta | Mapping[str, Any]) -> bool:
    """Alerta de incendio que es un foco satelital (FIRMS)."""
    d = _como_dict(alerta)
    return _tipo(d) == "incendio" and (d.get("fuente") in FUENTES_FOCOS
                                       or _extra(d).get("estado_foco") in ESTADOS_FOCO)


def confirmado_por(alerta: Alerta | Mapping[str, Any]) -> dict | None:
    """El incendio oficial que confirmó el foco, o ``None``."""
    valor = _extra(_como_dict(alerta)).get("confirmado_por")
    return dict(valor) if isinstance(valor, Mapping) else None


def es_incendio_oficial(alerta: Alerta | Mapping[str, Any]) -> bool:
    d = _como_dict(alerta)
    return (_tipo(d) == "incendio" and not es_foco(d) and d.get("fuente") is not None
            and _extra(d).get("confirmado") is not False)


def _hora(valor: Any) -> datetime | None:
    if isinstance(valor, datetime):
        return valor if valor.tzinfo else valor.replace(tzinfo=timezone.utc)
    if isinstance(valor, str) and valor:
        try:
            return datetime.fromisoformat(valor.replace("Z", "+00:00")).astimezone(timezone.utc)
        except ValueError:
            return None
    return None


def ubicacion(alerta: Alerta | Mapping[str, Any]) -> tuple[float, float, float] | None:
    """(lat, lng, radio_km) aproximados: el primer círculo, si no el centro de
    los vértices del primer polígono, si no ``extra`` lat/lng. ``None`` si la
    alerta no trae geometría (p. ej. solo nombres de comunas)."""
    d = _como_dict(alerta)
    for area in d.get("areas") or ():
        if not isinstance(area, Mapping):
            continue
        for c in area.get("circulos") or ():
            if len(c) >= 3:
                return float(c[0]), float(c[1]), max(0.0, float(c[2] or 0))
        for pol in area.get("poligonos") or ():
            puntos = [(float(p[1]), float(p[0])) for p in pol if len(p) >= 2]   # (lng, lat) -> (lat, lng)
            if len(puntos) >= 3:
                lat = sum(p[0] for p in puntos) / len(puntos)
                lng = sum(p[1] for p in puntos) / len(puntos)
                return lat, lng, max(distancia_km(lat, lng, p[0], p[1]) for p in puntos)
    extra = _extra(d)
    try:
        return float(extra["lat"]), float(extra["lng"]), 0.0
    except (KeyError, TypeError, ValueError):
        return None


def periodo_foco(alerta: Alerta | Mapping[str, Any]) -> tuple[datetime, datetime] | None:
    """(primera, última) detección del foco."""
    d = _como_dict(alerta)
    extra = _extra(d)
    primera = _hora(extra.get("primera_deteccion")) or _hora(d.get("emitida"))
    if primera is None:
        return None
    ultima = _hora(extra.get("ultima_deteccion")) or primera
    return primera, max(primera, ultima)


def coincidencia(foco: Alerta | Mapping[str, Any], incendio: Alerta | Mapping[str, Any],
                 p: ParametrosFocos) -> float | None:
    """Distancia (km) entre las áreas si el foco corresponde al incendio
    según ``p``; ``None`` si no."""
    periodo = periodo_foco(foco)
    inicio = _hora(_como_dict(incendio).get("emitida"))
    uf, ui = ubicacion(foco), ubicacion(incendio)
    if periodo is None or inicio is None or uf is None or ui is None:
        return None
    primera, ultima = periodo
    if primera > inicio + p.despues or ultima < inicio - p.antes:
        return None
    d = max(0.0, distancia_km(uf[0], uf[1], ui[0], ui[1]) - uf[2] - ui[2])
    return round(d, 2) if d <= p.distancia_km + 1e-9 else None


# --- Enriquecer el extra -------------------------------------------------------------

def extra_de_foco(extra: Mapping[str, Any], enlace: Mapping[str, Any] | None) -> dict:
    salida = {k: v for k, v in extra.items() if k != "confirmado_por"}
    if enlace is None:
        salida.setdefault("estado_foco", "preliminar")
        return salida
    salida.update({
        "confirmado": True,
        "estado_foco": "confirmado",
        "confirmado_por": {
            "fuente": enlace["incendio_fuente"],
            "identificador": enlace["incendio"],
            "titulo": enlace["incendio_titulo"],
            "distancia_km": enlace["distancia_km"],
        },
    })
    return salida


def extra_de_incendio(extra: Mapping[str, Any], enlaces: list[Mapping[str, Any]]) -> dict:
    salida = {k: v for k, v in extra.items() if k != "focos_satelitales"}
    if enlaces:
        primeras = [h for h in (_hora(e["primera_deteccion"]) for e in enlaces) if h is not None]
        salida["focos_satelitales"] = {
            "ids": sorted(e["foco"] for e in enlaces),
            "cantidad": len(enlaces),
            "primera_deteccion": min(primeras).isoformat() if primeras else None,
            "fuente": "/".join(sorted({e["foco_fuente"] for e in enlaces})),
        }
    return salida


# --- Con el almacén --------------------------------------------------------------------

def preparar(s, alerta: Alerta) -> Alerta:
    """La alerta con los enlaces ya guardados (antes de ``guardar_alerta``)."""
    if es_foco(alerta):
        extra = extra_de_foco(alerta.extra, s.enlace_de_foco(alerta.fuente, alerta.identificador))
    elif es_incendio_oficial(alerta):
        extra = extra_de_incendio(alerta.extra, s.enlaces_de_incendio(alerta.fuente, alerta.identificador))
    else:
        return alerta
    return alerta if extra == alerta.extra else dataclasses.replace(alerta, extra=extra)


def _refrescar_incendio(s, fuente: str, identificador: str, ahora: datetime) -> dict | None:
    fila = s.alerta(fuente, identificador)
    if fila is None:
        return None
    extra = extra_de_incendio(fila["extra"], s.enlaces_de_incendio(fuente, identificador))
    return s.reescribir_extra(fuente, identificador, extra, ahora)


def _refrescar_foco(s, fuente: str, identificador: str, ahora: datetime) -> dict | None:
    fila = s.alerta(fuente, identificador)
    if fila is None:
        return None
    extra = extra_de_foco(fila["extra"], s.enlace_de_foco(fuente, identificador))
    return s.reescribir_extra(fuente, identificador, extra, ahora)


def enlazar(s, fila: Mapping[str, Any], p: ParametrosFocos, ahora: datetime) -> list[dict]:
    """Busca enlaces nuevos para una alerta recién guardada (nueva o cambiada).
    Devuelve las filas que se reescribieron (la propia y las del otro lado)."""
    if es_foco(fila):
        return _enlazar_foco(s, fila, p, ahora)
    if es_incendio_oficial(fila):
        return _enlazar_incendio(s, fila, p, ahora)
    return []


def _identificador_referencia(ref: str) -> str:
    # CAP: "remitente,identificador,enviada"; también se acepta el identificador solo.
    partes = ref.split(",")
    return partes[1].strip() if len(partes) == 3 else ref.strip()


def _enlazar_foco(s, fila: Mapping[str, Any], p: ParametrosFocos, ahora: datetime) -> list[dict]:
    fuente, ident = fila["fuente"], fila["identificador"]
    periodo = periodo_foco(fila)
    if periodo is None:
        return []
    existente = s.enlace_de_foco(fuente, ident)
    incendios_tocados: set[tuple[str, str]] = set()
    if existente is None:
        nuevo = None
        # Grupos unidos: hereda el enlace de un grupo absorbido.
        for ref in fila.get("referencias") or ():
            heredado = s.enlace_de_foco(fuente, _identificador_referencia(str(ref)))
            if heredado is not None:
                nuevo = (heredado["incendio_fuente"], heredado["incendio"], heredado["incendio_titulo"],
                         heredado["distancia_km"])
                break
        if nuevo is None:
            mejor = None
            for inc in s.incendios_entre(periodo[0] - p.despues, periodo[1] + p.antes, focos=False):
                if not es_incendio_oficial(inc):
                    continue
                d = coincidencia(fila, inc, p)
                if d is not None and (mejor is None or d < mejor[0]):
                    mejor = (d, inc)
            if mejor is not None:
                d, inc = mejor
                nuevo = (inc["fuente"], inc["identificador"], inc["titulo"], d)
        if nuevo is None:
            return []
        s.guardar_enlace(fuente, ident, *nuevo, periodo[0], ahora)
        incendios_tocados.add((nuevo[0], nuevo[1]))
    elif fila.get("referencias"):
        # Se unió con otro grupo: el resumen del incendio puede cambiar.
        incendios_tocados.add((existente["incendio_fuente"], existente["incendio"]))
    else:
        return []
    salida = []
    propia = _refrescar_foco(s, fuente, ident, ahora)
    if propia is not None:
        salida.append(propia)
    for inc_fuente, inc_ident in sorted(incendios_tocados):
        fila_inc = _refrescar_incendio(s, inc_fuente, inc_ident, ahora)
        if fila_inc is not None:
            salida.append(fila_inc)
    return salida


def _enlazar_incendio(s, fila: Mapping[str, Any], p: ParametrosFocos, ahora: datetime) -> list[dict]:
    inicio = _hora(fila.get("emitida"))
    if inicio is None or ubicacion(fila) is None:
        return []
    salida = []
    for foco in s.incendios_entre(inicio - p.antes, inicio + p.despues, focos=True, sin_enlace=True):
        if not es_foco(foco):
            continue
        d = coincidencia(foco, fila, p)
        if d is None:
            continue
        periodo = periodo_foco(foco)
        s.guardar_enlace(foco["fuente"], foco["identificador"], fila["fuente"], fila["identificador"],
                         fila["titulo"], d, periodo[0] if periodo else inicio, ahora)
        refrescada = _refrescar_foco(s, foco["fuente"], foco["identificador"], ahora)
        if refrescada is not None:
            salida.append(refrescada)
    if salida:
        propia = _refrescar_incendio(s, fila["fuente"], fila["identificador"], ahora)
        if propia is not None:
            salida.append(propia)
    return salida
