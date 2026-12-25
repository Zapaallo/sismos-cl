"""Corroboración sísmica de alertas de tsunami (``validacion_tsunami``)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta
from sismos_cl.validacion_tsunami import con_respaldo, respaldo_sismico

EMITIDA = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
# Epicentro frente a la costa central; un evento en el mismo punto da distancia 0.
LAT, LNG = -30.0, -72.0


def alerta_dict(epicentro=(LAT, LNG), tipo="tsunami", emitida=EMITIDA):
    extra = {"epicentro": list(epicentro)} if epicentro is not None else {}
    return {"tipo": tipo, "emitida": emitida.isoformat().replace("+00:00", "Z"), "extra": extra, "areas": []}


def evento(minutos_antes=10, magnitud=7.5, lat=LAT, lng=LNG, id=1, hora=None):
    ev = {"id": id, "lat": lat, "lng": lng, "magnitud": magnitud}
    ev["hora"] = hora if hora is not None else (EMITIDA - timedelta(minutes=minutos_antes))
    return ev


def test_respaldo_con_sismo_coincidente():
    m = respaldo_sismico(alerta_dict(), [evento(minutos_antes=10, magnitud=7.5, id=42)])
    assert m is not None
    assert m["evento_id"] == 42
    assert m["magnitud"] == 7.5
    assert m["distancia_km"] == 0.0
    assert m["delta_min"] == 10.0


def test_sismo_demasiado_antiguo_no_respalda():
    assert respaldo_sismico(alerta_dict(), [evento(minutos_antes=180)]) is None


def test_sismo_demasiado_pequeno_no_respalda():
    assert respaldo_sismico(alerta_dict(), [evento(magnitud=5.0)]) is None


def test_sismo_demasiado_lejos_no_respalda():
    # Mismo instante y magnitud, pero al otro lado del planeta.
    lejano = evento(magnitud=8.0, lat=35.0, lng=140.0)
    assert respaldo_sismico(alerta_dict(), [lejano]) is None


def test_sin_coordenadas_cruza_por_hora_y_magnitud():
    # Alerta sin epicentro: el evento lejano igual respalda (distancia None).
    m = respaldo_sismico(alerta_dict(epicentro=None), [evento(lat=35.0, lng=140.0, id=7)])
    assert m is not None and m["evento_id"] == 7 and m["distancia_km"] is None


def test_evento_sin_magnitud_se_omite_sin_romper():
    sin_mag = {"id": 1, "hora": EMITIDA, "lat": LAT, "lng": LNG}   # sin "magnitud"
    bueno = evento(id=2, magnitud=7.0)
    m = respaldo_sismico(alerta_dict(), [sin_mag, bueno])
    assert m is not None and m["evento_id"] == 2


def test_horas_ingenuas_toleradas():
    naive = datetime(2026, 11, 20, 12, 0)   # sin zona -> se asume UTC
    alerta = {"tipo": "tsunami", "emitida": naive, "extra": {"epicentro": [LAT, LNG]}}
    ev = evento(hora=naive - timedelta(minutes=5), id=9)
    m = respaldo_sismico(alerta, [ev])
    assert m is not None and m["evento_id"] == 9 and m["delta_min"] == 5.0


def test_mejor_match_por_cercania_temporal():
    # Menor delta gana aunque la magnitud sea algo menor.
    cercano = evento(minutos_antes=3, magnitud=6.8, id="cercano")
    lejano = evento(minutos_antes=60, magnitud=8.5, id="lejano")
    m = respaldo_sismico(alerta_dict(), [lejano, cercano])
    assert m["evento_id"] == "cercano"


def test_respaldo_desde_objeto_alerta():
    alerta = Alerta(
        fuente="shoa", identificador="snam-1", tipo=TipoAlerta.TSUNAMI,
        estado=EstadoAlerta.VIGENTE, titulo="prueba", emitida=EMITIDA,
        areas=(Area(circulos=((LAT, LNG, 0.0),)),),
        extra={"epicentro": [LAT, LNG]},
    )
    assert respaldo_sismico(alerta, [evento(id=5)])["evento_id"] == 5


def test_con_respaldo_agrega_claves_en_tsunami():
    base = alerta_dict()
    salida = con_respaldo(base, [evento(id=3)])
    assert salida["respaldada_por_sismo"] is True
    assert salida["respaldo_sismico"]["evento_id"] == 3
    assert "respaldada_por_sismo" not in base   # copia superficial, no muta


def test_con_respaldo_sin_match():
    salida = con_respaldo(alerta_dict(), [])
    assert salida["respaldada_por_sismo"] is False
    assert salida["respaldo_sismico"] is None


def test_con_respaldo_no_tsunami_sin_cambios():
    base = alerta_dict(tipo="incendio")
    salida = con_respaldo(base, [evento()])
    assert salida == base
    assert "respaldada_por_sismo" not in salida
