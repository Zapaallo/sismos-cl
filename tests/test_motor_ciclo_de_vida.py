"""Motor: actualizaciones tardías, retiros/cancelaciones, cambio de puntos y fuentes por defecto."""

from dataclasses import replace
from datetime import timedelta

import pytest
from apoyo import AHORA, ANTOFAGASTA, SANTIAGO, VALPARAISO, FuenteFalsa, reporte

from sismos_cl import motor as motor_mod
from sismos_cl.config import Config
from sismos_cl.modelos import Alerta, EstadoAlerta, TipoAlerta
from sismos_cl.motor import FUENTES_DISPONIBLES, Motor, crear_fuente, fuentes_por_defecto, nombres_por_defecto
from sismos_cl.reglas import PuntoInteres

PUNTOS = [SANTIAGO, VALPARAISO]


def motor(almacen, fuentes, reloj, puntos=PUNTOS, **config):
    return Motor(almacen, fuentes=fuentes, puntos=puntos, config=Config(**config), reloj=reloj)


def tipos(res):
    return [(a["tipo"], a["motivo"]) for a in res.avisos]


# --- 1. Actualizaciones hasta 6 h ----------------------------------------------------

def test_subida_tardia_de_magnitud_llega_hasta_6_horas(almacen, reloj):
    sismo = reporte(mag=6.2)
    fuente = FuenteFalsa("usgs", [sismo])
    m = motor(almacen, [fuente], reloj)
    assert tipos(m.paso()) == [("nuevo", None)]

    reloj.avanzar(minutes=90)                      # pasada la hora: igual se actualiza
    fuente.reportes = [replace(sismo, magnitud=7.5)]
    assert tipos(m.paso()) == [("actualizacion", "regla")]

    reloj.avanzar(hours=6)                         # más de 6 h: ya no
    fuente.reportes = [replace(sismo, magnitud=8.3)]
    assert m.paso().avisos == []


def test_evento_nuevo_despues_de_60_min_no_es_nuevo(almacen, reloj):
    fuente = FuenteFalsa("usgs")
    m = motor(almacen, [fuente], reloj)
    m.paso()
    reloj.avanzar(hours=2)
    fuente.reportes = [reporte(ahora=reloj.ahora, segundos=-90 * 60, mag=6.0)]
    assert tipos(m.paso()) == [("aviso_omitido", None)]


def test_limite_de_actualizacion_configurable(almacen, reloj):
    sismo = reporte(mag=6.2)
    fuente = FuenteFalsa("usgs", [sismo])
    m = motor(almacen, [fuente], reloj, max_edad_actualizacion_min=60)
    m.paso()
    reloj.avanzar(minutes=90)
    fuente.reportes = [replace(sismo, magnitud=7.5)]
    assert m.paso().avisos == []


# --- 2. Retiros y cancelaciones ----------------------------------------------------------

def con_ventana(fuente, reloj):
    fuente.ventana_desde = reloj.ahora - timedelta(days=1)


def test_evento_retirado_por_su_fuente_emite_cancelacion(almacen, reloj):
    fuente = FuenteFalsa("usgs", [reporte(mag=5.0)])
    con_ventana(fuente, reloj)
    m = motor(almacen, [fuente], reloj)
    (nuevo,) = m.paso().avisos

    fuente.reportes = []
    for _ in range(2):                             # dos ausencias: todavía no
        reloj.avanzar(seconds=60)
        con_ventana(fuente, reloj)
        assert m.paso().avisos == []
    reloj.avanzar(seconds=60)
    con_ventana(fuente, reloj)
    recibidos = []
    m.suscribir_avisos(recibidos.append)
    (cancelacion,) = m.paso().avisos
    assert (cancelacion["tipo"], cancelacion["motivo"]) == ("cancelacion", "retirado")
    assert cancelacion["referencias"] == [nuevo["id"]]
    assert cancelacion["evento"] == nuevo["evento"]
    assert recibidos == [cancelacion]
    ev = almacen.evento(nuevo["evento"])
    assert ev["retractado_en"] is not None

    reloj.avanzar(seconds=60)
    con_ventana(fuente, reloj)
    assert m.paso().avisos == []                   # se cancela una sola vez


def test_si_vuelve_a_aparecer_a_tiempo_no_se_retira(almacen, reloj):
    sismo = reporte(mag=5.0)
    fuente = FuenteFalsa("usgs", [sismo])
    con_ventana(fuente, reloj)
    m = motor(almacen, [fuente], reloj)
    m.paso()
    for reportes in ([], [], [sismo], [], []):    # la cuenta se reinicia al volver
        fuente.reportes = reportes
        reloj.avanzar(seconds=60)
        con_ventana(fuente, reloj)
        assert m.paso().avisos == []


def test_si_queda_otra_fuente_el_evento_sigue(almacen, reloj):
    csn = FuenteFalsa("csn", [reporte("csn", "c1", mag=5.0)])
    usgs = FuenteFalsa("usgs", [reporte("usgs", "u1", segundos=-295, mag=5.1)])
    con_ventana(usgs, reloj)
    m = motor(almacen, [csn, usgs], reloj)
    m.paso()
    usgs.reportes = []
    for _ in range(3):
        reloj.avanzar(seconds=60)
        con_ventana(usgs, reloj)
        assert m.paso().avisos == []
    (ev,) = almacen.eventos(AHORA - timedelta(days=1))
    assert ev["fuentes"] == ["csn"] and ev["retractado_en"] is None


def test_usgs_eliminado_cancela_de_inmediato(almacen, reloj):
    sismo = reporte(mag=5.0)
    fuente = FuenteFalsa("usgs", [sismo])
    m = motor(almacen, [fuente], reloj)
    m.paso()
    reloj.avanzar(seconds=60)
    fuente.reportes = [replace(sismo, eliminado=True)]
    assert tipos(m.paso()) == [("cancelacion", "retirado")]


def test_retiro_de_un_evento_viejo_no_cancela(almacen, reloj):
    sismo = reporte(mag=5.0)
    fuente = FuenteFalsa("usgs", [sismo])
    m = motor(almacen, [fuente], reloj)
    m.paso()
    reloj.avanzar(hours=7)
    fuente.reportes = [replace(sismo, eliminado=True)]
    assert m.paso().avisos == []


def test_sin_ventana_declarada_nunca_se_retira(almacen, reloj):
    fuente = FuenteFalsa("usgs", [reporte(mag=5.0)])
    m = motor(almacen, [fuente], reloj)
    m.paso()
    fuente.reportes = []
    for _ in range(5):
        reloj.avanzar(seconds=60)
        assert m.paso().avisos == []


# --- 3. Fuentes por defecto y alertas -------------------------------------------------------

def test_fuentes_por_defecto_y_opcionales(monkeypatch):
    monkeypatch.setattr(motor_mod, "websockets_disponible", lambda: False)
    assert [f.nombre for f in fuentes_por_defecto(Config())] == ["emsc", "usgs", "gfz", "ptwc"]
    assert crear_fuente("gfz").nombre == "gfz"
    monkeypatch.setattr(motor_mod, "websockets_disponible", lambda: True)
    assert nombres_por_defecto(Config()) == ["emsc", "usgs", "gfz", "ptwc", "emsc_ws"]
    assert nombres_por_defecto(Config(emsc_ws_auto=False)) == ["emsc", "usgs", "gfz", "ptwc"]
    assert set(FUENTES_DISPONIBLES) >= {"emsc", "emsc_ws", "gfz"}
    monkeypatch.setattr(motor_mod, "websockets_disponible", lambda: False)
    opcionales = fuentes_por_defecto(Config(fuentes=("dmc", "senapred", "senapred_telegram", "conaf", "firms", "shoa")))
    assert [f.nombre for f in opcionales] == ["dmc", "senapred", "senapred_telegram", "conaf", "firms", "shoa"]
    assert set(FUENTES_DISPONIBLES) >= {"csn", "usgs", "ptwc", "dmc", "senapred", "conaf", "firms"}
    with pytest.raises(ValueError, match="desconocida"):
        crear_fuente("nada")


def test_alerta_cancelada_por_referencia_en_el_motor(almacen, reloj):
    fuente = FuenteFalsa("ptwc")
    fuente.alertas = [Alerta("ptwc", "a1", TipoAlerta.TSUNAMI, EstadoAlerta.VIGENTE, "Amenaza de tsunami", AHORA)]
    m = motor(almacen, [fuente], reloj)
    recibidas = []
    m.suscribir_alertas(recibidas.append)
    m.paso()
    fuente.alertas = [Alerta("ptwc", "a2", TipoAlerta.TSUNAMI, EstadoAlerta.CANCELADA, "Fin de la amenaza",
                             AHORA + timedelta(hours=1), referencias=("a1",))]
    reloj.avanzar(seconds=60)
    m.paso()
    assert [a["identificador"] for a in recibidas] == ["a1", "a2"]
    estados = {a["identificador"]: a["estado"] for a in almacen.alertas()}
    assert estados == {"a1": "cancelada", "a2": "cancelada"}
    assert almacen.alertas(solo_vigentes=True, ahora=AHORA) == []


# --- 4. Cambio de puntos de interés ------------------------------------------------------------

def test_actualizar_puntos_re_avisa_solo_si_crecen_los_afectados(almacen, reloj):
    sismo = reporte(lat=-32.0, lng=-71.8, mag=5.0, profundidad=10)
    m = motor(almacen, [FuenteFalsa("usgs", [sismo])], reloj, puntos=[VALPARAISO])
    (nuevo,) = m.paso().avisos
    assert [a["punto_id"] for a in nuevo["afectados"]] == ["valpo"]

    reloj.avanzar(minutes=90)                      # sigue dentro de las 6 h
    lejano = PuntoInteres("pmo", "Puerto Montt", -41.47, -72.94)
    assert m.actualizar_puntos([VALPARAISO, lejano]) == []

    cercano = PuntoInteres("lsr", "Los Vilos", -31.91, -71.51)
    recibidos = []
    m.suscribir_avisos(recibidos.append)
    (act,) = m.actualizar_puntos([VALPARAISO, lejano, cercano])
    assert (act["tipo"], act["motivo"]) == ("actualizacion", "afectados")
    assert {a["punto_id"] for a in act["afectados"]} == {"valpo", "lsr"}
    assert recibidos == [act]
    assert m.actualizar_puntos([VALPARAISO, lejano, cercano]) == []   # sin cambios


def test_puntos_desde_funcion_que_cambian_recalculan_en_el_paso(almacen, reloj):
    lista = [VALPARAISO]
    sismo = reporte(lat=-32.0, lng=-71.8, mag=5.0, profundidad=10)
    m = motor(almacen, [FuenteFalsa("usgs", [sismo])], reloj, puntos=lambda: list(lista), recarga_puntos_s=60)
    m.paso()
    lista.append(PuntoInteres("lsr", "Los Vilos", -31.91, -71.51))
    reloj.avanzar(seconds=61)
    assert tipos(m.paso()) == [("actualizacion", "afectados")]


def test_cambio_de_puntos_no_toca_eventos_viejos(almacen, reloj):
    sismo = reporte(lat=-32.0, lng=-71.8, mag=5.0, profundidad=10)
    m = motor(almacen, [FuenteFalsa("usgs", [sismo])], reloj, puntos=[VALPARAISO])
    m.paso()
    reloj.avanzar(hours=7)
    assert m.actualizar_puntos([VALPARAISO, PuntoInteres("lsr", "Los Vilos", -31.91, -71.51)]) == []


# --- Piso de magnitud del feed ----------------------------------------------------------------

def test_no_se_retira_por_ausencia_lo_que_pudo_caer_bajo_el_piso_del_feed(almacen, reloj):
    chico = reporte("usgs", "chico", mag=2.8)                       # < 2.5 + 0.5: no se retira
    grande = reporte("usgs", "grande", lat=-20.0, lng=-70.0, mag=5.0)
    fuente = FuenteFalsa("usgs", [chico, grande])
    fuente.magnitud_minima_feed = 2.5
    con_ventana(fuente, reloj)
    m = motor(almacen, [fuente], reloj, magnitud_minima=2.5)
    m.paso()
    fuente.reportes = []
    for _ in range(5):
        reloj.avanzar(seconds=60)
        con_ventana(fuente, reloj)
        m.paso()
    retirados = {r.id_fuente: r.eliminado for r, _ in almacen.reportes()}
    assert retirados == {"chico": False, "grande": True}

    # Un borrado explícito retira siempre, sin importar la magnitud.
    reloj.avanzar(seconds=60)
    fuente.reportes = [replace(chico, eliminado=True)]
    m.paso()
    assert {r.id_fuente: r.eliminado for r, _ in almacen.reportes()}["chico"] is True


def test_piso_del_feed_usgs_segun_nivel():
    from sismos_cl.fuentes.usgs import FuenteUSGS
    assert FuenteUSGS(nivel="2.5").magnitud_minima_feed == 2.5
    assert FuenteUSGS(nivel="4.5").magnitud_minima_feed == 4.5
    assert FuenteUSGS(nivel="all").magnitud_minima_feed is None
    assert FuenteUSGS(nivel="significant").magnitud_minima_feed == float("inf")


# --- Punto nuevo cerca de un evento reciente sin aviso ------------------------------------------

def test_punto_nuevo_cerca_de_un_evento_reciente_sin_aviso_avisa_nuevo(almacen, reloj):
    sismo = reporte(lat=-32.0, lng=-71.8, mag=5.0, profundidad=10)
    m = motor(almacen, [FuenteFalsa("usgs", [sismo])], reloj, puntos=[ANTOFAGASTA])
    assert m.paso().avisos == []                   # lejos de Antofagasta
    reloj.avanzar(minutes=20)
    (aviso,) = m.actualizar_puntos([ANTOFAGASTA, PuntoInteres("lsr", "Los Vilos", -31.91, -71.51)])
    assert (aviso["tipo"], aviso["regla"]) == ("nuevo", "cercano")
    assert [a["punto_id"] for a in aviso["afectados"]] == ["lsr"]


def test_punto_nuevo_fuera_de_los_60_min_no_avisa_nuevo(almacen, reloj):
    sismo = reporte(lat=-32.0, lng=-71.8, mag=5.0, profundidad=10)
    m = motor(almacen, [FuenteFalsa("usgs", [sismo])], reloj, puntos=[ANTOFAGASTA])
    m.paso()
    reloj.avanzar(minutes=70)
    assert m.actualizar_puntos([ANTOFAGASTA, PuntoInteres("lsr", "Los Vilos", -31.91, -71.51)]) == []


def test_activar_csn_advierte_una_sola_vez(monkeypatch, caplog):
    monkeypatch.setattr(motor_mod, "_aviso_csn_emitido", False)
    monkeypatch.setattr(motor_mod, "websockets_disponible", lambda: False)
    assert "csn" not in nombres_por_defecto(Config())
    assert "autorización" not in caplog.text
    con_csn = Config.desde_entorno({"SISMOS_FUENTES": "csn,usgs"})
    assert nombres_por_defecto(con_csn) == ["csn", "usgs"]
    nombres_por_defecto(con_csn)
    assert caplog.text.count("autorización expresa y por escrito del CSN") == 1
    assert "FUENTES_SISMOS.md §1.4" in caplog.text
