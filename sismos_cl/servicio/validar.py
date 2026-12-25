"""Anota validaciones en el dict de una alerta ya servida: geografía (las
regiones/comunas que nombra existen), sanidad (nivel, hora y coordenadas
coherentes) y, para tsunamis, respaldo sísmico (hay un sismo plausible detrás).

Son señales **advisory**: marcan la alerta, no la ocultan ni la borran. Un
cliente puede decidir no notificar lo que venga con ``sana=false`` o
``geografia_valida=false``, pero el dato igual se entrega. Los problemas de
sanidad se registran en el log para poder revisarlos.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sismos_cl.modelos import TipoAlerta
from sismos_cl.sanidad import revisar_alerta
from sismos_cl.validacion_geografica import revisar_areas
from sismos_cl.validacion_tsunami import con_respaldo

logger = logging.getLogger(__name__)

# Ventana y magnitud para buscar el sismo que respalda un aviso de tsunami.
RESPALDO_VENTANA_H = 3
RESPALDO_MAG_MIN = 6.0


def _como_utc(valor) -> datetime | None:
    """``emitida`` del dict (datetime o texto ISO) -> datetime UTC, o ``None``."""
    if isinstance(valor, datetime):
        dt = valor
    elif isinstance(valor, str) and valor:
        try:
            dt = datetime.fromisoformat(valor.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def anotar_validacion(d: dict, ahora: datetime, almacen=None) -> dict:
    """Agrega al dict servido: ``geografia_valida`` (+ ``geografia`` si falla),
    ``sana`` (+ ``sanidad`` con los problemas si los hay) y, en los tsunamis,
    ``respaldada_por_sismo`` y ``respaldo_sismico`` (necesita ``almacen`` para
    leer los sismos recientes). Nunca lanza por la validación."""
    geo = revisar_areas(d.get("areas") or ())
    desconocidas = bool(geo["regiones_desconocidas"] or geo["comunas_desconocidas"])
    d["geografia_valida"] = not desconocidas
    if desconocidas:
        d["geografia"] = geo

    problemas = revisar_alerta(d, ahora)
    d["sana"] = not problemas
    if problemas:
        d["sanidad"] = problemas
        logger.warning("sismos: alerta %s/%s con reparos de sanidad: %s",
                       d.get("fuente"), d.get("identificador"), problemas)

    if d.get("tipo") == TipoAlerta.TSUNAMI.value and almacen is not None:
        try:
            # La ventana se ancla en la hora del aviso (``emitida``), no en
            # ``ahora``: el sismo precede al aviso y un aviso de hace horas no
            # debe perder su respaldo. Si no hay emitida legible, se usa ``ahora``.
            centro = _como_utc(d.get("emitida")) or ahora
            eventos, _ = almacen.listar_eventos(
                centro - timedelta(hours=RESPALDO_VENTANA_H),
                hasta=centro + timedelta(minutes=30),
                min_magnitud=RESPALDO_MAG_MIN, limite=50)
            d = con_respaldo(d, eventos)
        except Exception:   # el cruce es un extra: nunca tumba la difusión
            logger.exception("sismos: no se pudo cruzar el tsunami con sismos recientes")
    return d
