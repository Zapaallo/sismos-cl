"""Frescura de los datos de una fuente: función pura, datos en línea."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sismos_cl.frescura import evaluar_frescura, resumen_frescura

AHORA = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)
INTERVALO = 60.0   # umbral atrasada 180 s, umbral vieja 600 s


def test_sin_datos():
    r = evaluar_frescura(None, AHORA, INTERVALO)
    assert r["estado"] == "sin_datos"
    assert r["edad_s"] is None
    assert r["umbral_atrasada_s"] == 180.0
    assert r["umbral_vieja_s"] == 600.0


def test_fresca():
    r = evaluar_frescura(AHORA - timedelta(seconds=120), AHORA, INTERVALO)
    assert r["estado"] == "fresca"
    assert r["edad_s"] == 120.0


def test_atrasada():
    r = evaluar_frescura(AHORA - timedelta(seconds=300), AHORA, INTERVALO)
    assert r["estado"] == "atrasada"
    assert r["edad_s"] == 300.0


def test_vieja():
    r = evaluar_frescura(AHORA - timedelta(seconds=900), AHORA, INTERVALO)
    assert r["estado"] == "vieja"
    assert r["edad_s"] == 900.0


def test_limites_exactos():
    # En el umbral se queda del lado bueno (<=).
    assert evaluar_frescura(AHORA - timedelta(seconds=180), AHORA, INTERVALO)["estado"] == "fresca"
    assert evaluar_frescura(AHORA - timedelta(seconds=600), AHORA, INTERVALO)["estado"] == "atrasada"


def test_edad_negativa_por_desfase_de_reloj():
    r = evaluar_frescura(AHORA + timedelta(seconds=30), AHORA, INTERVALO)
    assert r["estado"] == "fresca"
    assert r["edad_s"] == 0.0


def test_resumen_peor_caso_y_por_fuente():
    fuentes = {
        "a": {"ultimo_ok": AHORA - timedelta(seconds=10), "intervalo_s": 60.0},    # fresca
        "b": {"ultimo_ok": AHORA - timedelta(seconds=300), "intervalo_s": 60.0},   # atrasada
        "c": {"ultimo_ok": AHORA - timedelta(seconds=900), "intervalo_s": 60.0},   # vieja
        "d": {"ultimo_ok": None, "intervalo_s": 60.0},                             # sin_datos
    }
    r = resumen_frescura(fuentes, AHORA)
    assert r["estado"] == "sin_datos"   # el peor de todos
    assert r["fuentes"]["a"]["estado"] == "fresca"
    assert r["fuentes"]["b"]["estado"] == "atrasada"
    assert r["fuentes"]["c"]["estado"] == "vieja"
    assert r["fuentes"]["d"]["estado"] == "sin_datos"


def test_resumen_peor_es_vieja_cuando_todas_tienen_datos():
    fuentes = {
        "a": {"ultimo_ok": AHORA - timedelta(seconds=10), "intervalo_s": 60.0},    # fresca
        "b": {"ultimo_ok": AHORA - timedelta(seconds=900), "intervalo_s": 60.0},   # vieja
    }
    assert resumen_frescura(fuentes, AHORA)["estado"] == "vieja"


def test_resumen_vacio():
    assert resumen_frescura({}, AHORA) == {"estado": "sin_datos", "fuentes": {}}


def test_factores_a_medida():
    r = evaluar_frescura(AHORA - timedelta(seconds=120), AHORA, INTERVALO,
                         factor_atrasada=1.0, factor_vieja=2.0)
    assert r["estado"] == "atrasada"   # 120 s: entre 60 y 120
    assert r["umbral_atrasada_s"] == 60.0
    assert r["umbral_vieja_s"] == 120.0
