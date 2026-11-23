"""Prioridad con autoría CSN, estado de confirmación, descarte y salud por nombre de fuente."""

from dataclasses import replace
from datetime import timedelta

from apoyo import SANTIAGO, VALPARAISO, FuenteFalsa, reporte

from sismos_cl import correlacion
from sismos_cl.config import Config
from sismos_cl.correlacion import CONFIRMADO, DESCARTADO, INFORMADO, PRELIMINAR
from sismos_cl.motor import Motor

PUNTOS = [SANTIAGO, VALPARAISO]


def motor(almacen, fuentes, reloj, **config):
    return Motor(almacen, fuentes=fuentes, puntos=PUNTOS, config=Config(**config), reloj=reloj)


# --- Prioridad y estado (funciones puras) -------------------------------------------------------

def test_prioridad_csn_gfz_usgs_emsc():
    orden = [correlacion.prioridad(f) for f in ("csn", "gfz", "usgs", "emsc", "otra")]
    assert orden == sorted(orden)


def test_emsc_con_autoridad_csn_se_muestra_si_no_hay_csn():
    u = reporte("usgs", "u1")
    e = reporte("emsc", "e1", autoridad="CSN")
    assert correlacion.principal([u, e]) == e
    c = reporte("csn", "c1")
    assert correlacion.principal([u, e, c]) == c
    # Sin autoría CSN, EMSC queda al final.
    assert correlacion.principal([u, replace(e, autoridad="GFZ")]) == u


def test_estado_de_confirmacion():
    auto = reporte("usgs", "u1")
    assert correlacion.confirmacion([auto]) == PRELIMINAR
    assert correlacion.confirmacion([auto, reporte("emsc", "e1", autoridad="csn")]) == INFORMADO
    assert correlacion.confirmacion([auto, reporte("csn", "c1")]) == CONFIRMADO
    assert correlacion.confirmacion([replace(auto, revisado=True)]) == CONFIRMADO
    assert correlacion.confirmacion([reporte("gfz", "g1", revisado=True)]) == CONFIRMADO


# --- Confirmación en el motor ------------------------------------------------------------------------

def test_confirmacion_que_cruza_un_umbral_re_avisa(almacen, reloj):
    usgs = FuenteFalsa("usgs", [reporte("usgs", "u1", mag=6.0)])
    csn = FuenteFalsa("csn")
    m = motor(almacen, [csn, usgs], reloj)
    (nuevo,) = m.paso().avisos
    assert (nuevo["confirmacion"], nuevo["magnitud_mostrada"]) == (PRELIMINAR, 6.0)

    reloj.avanzar(minutes=5)
    csn.reportes = [reporte("csn", "c1", segundos=-298, mag=5.6)]     # CSN confirma, menor
    (act,) = m.paso().avisos
    assert (act["tipo"], act["motivo"]) == ("actualizacion", "confirmacion")
    assert (act["confirmacion"], act["magnitud_mostrada"]) == (CONFIRMADO, 5.6)
    (ev,) = almacen.eventos(reloj.ahora - timedelta(days=1))
    assert ev["confirmacion"] == CONFIRMADO

    reloj.avanzar(minutes=1)
    assert m.paso().avisos == []


def test_confirmacion_sin_cruzar_umbral_no_re_avisa(almacen, reloj):
    usgs = FuenteFalsa("usgs", [reporte("usgs", "u1", mag=5.2)])
    csn = FuenteFalsa("csn")
    m = motor(almacen, [csn, usgs], reloj)
    m.paso()
    reloj.avanzar(minutes=5)
    csn.reportes = [reporte("csn", "c1", segundos=-298, mag=5.4)]
    assert m.paso().avisos == []


def test_preliminar_no_corroborado_se_descarta_y_cancela(almacen, reloj):
    lejano = reporte("csn", "otro", lat=-20.0, lng=-70.0, mag=3.5, segundos=-3600)
    csn = FuenteFalsa("csn", [lejano])                     # la CSN funciona, pero no ve el sismo
    usgs = FuenteFalsa("usgs", [reporte("usgs", "u1", mag=5.0)])
    m = motor(almacen, [csn, usgs], reloj)
    (nuevo,) = m.paso().avisos
    reloj.avanzar(minutes=10)
    assert m.paso().avisos == []
    reloj.avanzar(minutes=11)
    (cancelacion,) = m.paso().avisos
    assert (cancelacion["tipo"], cancelacion["motivo"]) == ("cancelacion", "no_confirmado")
    assert cancelacion["referencias"] == [nuevo["id"]]
    assert almacen.evento(nuevo["evento"])["confirmacion"] == DESCARTADO
    reloj.avanzar(minutes=1)
    assert m.paso().avisos == []


def test_no_se_descarta_si_la_otra_fuente_estaba_caida(almacen, reloj):
    csn = FuenteFalsa("csn", [reporte("csn", "otro", lat=-20.0, lng=-70.0, mag=3.5, segundos=-3600)])
    usgs = FuenteFalsa("usgs", [reporte("usgs", "u1", mag=5.0)])
    m = motor(almacen, [csn, usgs], reloj)
    m.paso()
    csn.caida = True
    for _ in range(6):
        reloj.avanzar(minutes=5)
        assert m.paso().avisos == []


def test_no_se_descarta_con_una_sola_fuente_sismica(almacen, reloj):
    m = motor(almacen, [FuenteFalsa("usgs", [reporte("usgs", "u1", mag=5.0)])], reloj)
    m.paso()
    reloj.avanzar(minutes=30)
    assert m.paso().avisos == []


def test_descarte_configurable(almacen, reloj):
    csn = FuenteFalsa("csn", [reporte("csn", "otro", lat=-20.0, lng=-70.0, mag=3.5, segundos=-3600)])
    usgs = FuenteFalsa("usgs", [reporte("usgs", "u1", mag=5.0)])
    m = motor(almacen, [csn, usgs], reloj, descartar_preliminar_min=None)
    m.paso()
    reloj.avanzar(minutes=40)
    assert m.paso().avisos == []


def test_informado_por_emsc_no_se_descarta(almacen, reloj):
    csn = FuenteFalsa("csn", [reporte("csn", "otro", lat=-20.0, lng=-70.0, mag=3.5, segundos=-3600)])
    emsc = FuenteFalsa("emsc", [reporte("emsc", "e1", mag=5.0, autoridad="CSN")])
    m = motor(almacen, [csn, emsc], reloj)
    (nuevo,) = m.paso().avisos
    assert nuevo["confirmacion"] == INFORMADO
    reloj.avanzar(minutes=30)
    assert m.paso().avisos == []


# --- Salud por nombre configurado --------------------------------------------------------------------

def test_aviso_omitido_con_fuente_cuyo_nombre_no_es_reporte_fuente(almacen, reloj):
    """emsc_ws produce reportes con fuente="emsc": la salud se busca por "emsc_ws"."""
    ws = FuenteFalsa("emsc_ws", [reporte("emsc", "inicial", lat=-20.0, lng=-70.0, mag=3.5)])
    m = motor(almacen, [ws], reloj)
    m.paso()
    reloj.avanzar(hours=2)
    ws.reportes = [reporte("emsc", "tarde", ahora=reloj.ahora, segundos=-90 * 60, mag=6.0)]
    assert [a["tipo"] for a in m.paso().avisos] == ["aviso_omitido"]
