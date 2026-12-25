"""Motor de punta a punta, sin red: fuentes falsas y reloj controlado."""

import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from apoyo import AHORA, CALAMA, SANTIAGO, VALPARAISO, FuenteFalsa, Reloj, reporte

from sismos_cl import reglas
from sismos_cl.config import Config
from sismos_cl.modelos import Alerta, EstadoAlerta, Reporte, TipoAlerta
from sismos_cl.motor import Motor

PUNTOS = [SANTIAGO, VALPARAISO]


def motor(almacen, fuentes, reloj, puntos=PUNTOS, **config):
    return Motor(almacen, fuentes=fuentes, puntos=puntos, config=Config(**config), reloj=reloj)


def eventos(almacen, desde=AHORA - timedelta(days=2)):
    return almacen.eventos(desde)


# --- Agrupación y avisos básicos ----------------------------------------------

def test_mismo_sismo_de_dos_fuentes_un_evento_y_un_aviso(almacen):
    """El sismo del 2026-10-07 al NE de Chile, como lo informaron ambas fuentes."""
    hora = datetime(2026, 10, 7, 15, 46, 14, tzinfo=timezone.utc)
    u = Reporte("usgs", "us6000u0rx", hora, -21.1132, -68.68, 4.7, 105.86, "mb", "45 km WNW of Ollagüe, Chile")
    c = Reporte("csn", "385728", hora, -21.139, -68.799, 4.3, 120.0, "Mlv", "38 km al SO de Mina Collahuasi")
    reloj = Reloj(hora + timedelta(minutes=8))
    m = motor(almacen, [FuenteFalsa("csn", [c]), FuenteFalsa("usgs", [u])], reloj, puntos=[CALAMA])
    recibidos = []
    m.suscribir_avisos(recibidos.append)

    res = m.paso()
    assert len(res.avisos) == 1 == len(recibidos)
    aviso = res.avisos[0]
    assert (aviso["tipo"], aviso["regla"], aviso["magnitud"]) == ("nuevo", "cercano", 4.7)
    assert aviso["fuente"] == "csn"                       # valores mostrados: CSN
    assert aviso["fuentes"] == ["csn", "usgs"]
    assert [a["punto_id"] for a in aviso["afectados"]] == ["calama"]

    (ev,) = eventos(almacen, hora - timedelta(hours=1))
    assert (ev["fuente"], ev["magnitud"], ev["magnitud_maxima"]) == ("csn", 4.3, 4.7)
    assert ev["aviso"]["id"] == aviso["id"]

    reloj.avanzar(seconds=60)
    assert m.paso().avisos == []                          # nada cambió: no se repite


def test_replica_dos_eventos_csn_y_un_usgs_dan_dos_eventos_y_dos_avisos(almacen, reloj):
    principal = reporte("csn", "c1", segundos=-300, mag=6.1)
    replica = reporte("csn", "c2", segundos=-240, lat=-33.05, lng=-71.55, mag=5.4)
    u = reporte("usgs", "us1", segundos=-296, lat=-33.02, lng=-71.62, mag=6.0)
    m = motor(almacen, [FuenteFalsa("csn", [principal, replica]), FuenteFalsa("usgs", [u])], reloj)
    res = m.paso()
    assert len(res.avisos) == 2
    evs = eventos(almacen)
    assert len(evs) == 2
    por_id = {e["id_fuente"]: e for e in evs}
    assert por_id["c1"]["fuentes"] == ["csn", "usgs"]
    assert por_id["c2"]["fuentes"] == ["csn"]


def test_reporte_bajo_la_magnitud_minima_no_se_guarda(almacen, reloj):
    m = motor(almacen, [FuenteFalsa("usgs", [reporte(mag=2.9)])], reloj)
    m.paso()
    assert almacen.reportes() == []


# --- Actualizaciones ---------------------------------------------------------------

def test_subida_de_magnitud_re_avisa_como_actualizacion(almacen, reloj):
    fuente = FuenteFalsa("usgs", [reporte(mag=5.0)])
    m = motor(almacen, [fuente], reloj)
    assert [a["tipo"] for a in m.paso().avisos] == ["nuevo"]

    for mag, esperado in ((5.3, []), (5.6, [("actualizacion", "magnitud")]),
                          (6.7, [("actualizacion", "regla")]), (6.5, [])):
        fuente.reportes = [reporte(mag=mag)]
        reloj.avanzar(seconds=60)
        assert [(a["tipo"], a["motivo"]) for a in m.paso().avisos] == esperado, mag
    avisos = almacen.avisos()
    assert [a["magnitud"] for a in avisos] == [6.7, 5.6, 5.0]
    assert len({a["evento"] for a in avisos}) == 1


def test_crecen_los_puntos_afectados(almacen, reloj):
    lejos = reporte(lat=-32.0, lng=-71.8, mag=5.0, profundidad=10)     # cerca de Valparaíso, no de Santiago
    fuente = FuenteFalsa("usgs", [lejos])
    m = motor(almacen, [fuente], reloj, cercano_radio_km=170)
    (aviso,) = m.paso().avisos
    assert [a["punto_id"] for a in aviso["afectados"]] == ["valpo"]
    fuente.reportes = [replace(lejos, lat=-32.6, lng=-71.3)]           # corrigen la ubicación
    reloj.avanzar(seconds=60)
    (actualizacion,) = m.paso().avisos
    assert actualizacion["motivo"] == "afectados"
    assert {a["punto_id"] for a in actualizacion["afectados"]} == {"valpo", "stgo"}


def test_cambio_de_id_de_usgs_no_duplica_evento_ni_aviso(almacen, reloj):
    fuente = FuenteFalsa("usgs", [reporte("usgs", "us7000old", mag=5.0)])
    m = motor(almacen, [fuente], reloj)
    assert len(m.paso().avisos) == 1
    fuente.reportes = [reporte("usgs", "us6000new", mag=5.0, ids_alternos=("us7000old", "at00x"))]
    reloj.avanzar(seconds=60)
    assert m.paso().avisos == []
    (ev,) = eventos(almacen)
    assert ev["id_fuente"] == "us6000new"
    assert [r.id_fuente for r, _ in almacen.reportes()] == ["us6000new"]


# --- Correcciones: reagrupar ----------------------------------------------------

def test_correccion_de_hora_separa_el_grupo(almacen, reloj):
    c = reporte("csn", "c1", mag=5.0)
    u = reporte("usgs", "us1", segundos=-295, mag=5.1)
    fuente_usgs = FuenteFalsa("usgs", [u])
    m = motor(almacen, [FuenteFalsa("csn", [c]), fuente_usgs], reloj)
    m.paso()
    (ev,) = eventos(almacen)
    assert ev["fuentes"] == ["csn", "usgs"]

    # USGS corrige: era otro sismo, 10 minutos después y lejos.
    fuente_usgs.reportes = [replace(u, hora=u.hora + timedelta(minutes=10), lat=-30.0, lng=-71.4)]
    reloj.avanzar(minutes=11)
    m.paso()
    evs = {e["id_fuente"]: e for e in eventos(almacen)}
    assert set(evs) == {"c1", "us1"}
    assert evs["c1"]["id"] == ev["id"]                  # la CSN conserva el evento
    assert evs["c1"]["fuentes"] == ["csn"]
    assert evs["us1"]["fuentes"] == ["usgs"]


def test_correccion_que_une_dos_eventos_no_duplica_el_aviso(almacen, reloj):
    c = reporte("csn", "c1", mag=5.0)
    u_lejos = reporte("usgs", "us1", segundos=-295, lat=-31.0, lng=-71.6, mag=5.1)
    fuente_usgs = FuenteFalsa("usgs", [u_lejos])
    m = motor(almacen, [FuenteFalsa("csn", [c]), fuente_usgs], reloj, cercano_radio_km=300)
    assert len(m.paso().avisos) == 2
    assert len(eventos(almacen)) == 2

    fuente_usgs.reportes = [replace(u_lejos, lat=-33.02, lng=-71.58)]   # era el mismo sismo
    reloj.avanzar(seconds=60)
    assert m.paso().avisos == []
    (ev,) = eventos(almacen)
    assert ev["fuentes"] == ["csn", "usgs"]
    absorbidos = [e for e in almacen.eventos(AHORA - timedelta(days=1), incluir_reemplazados=True)
                  if e["reemplazado_por"] is not None]
    assert [e["reemplazado_por"] for e in absorbidos] == [ev["id"]]


# --- Cortes, ponerse al día y avisos omitidos --------------------------------------

def test_ponerse_al_dia_tras_un_corte_y_aviso_omitido(almacen, reloj):
    inicio = reloj.ahora
    pendientes: list[Reporte] = []
    fuente = FuenteFalsa("csn", al_consultar=lambda desde: [r for r in pendientes
                                                            if desde is None or r.hora >= desde])
    m = motor(almacen, [fuente], reloj)
    m.paso()                                             # primer éxito: empieza la vigilancia
    assert fuente.desdes == [None]

    fuente.caida = True
    for _ in range(6):                                   # ~3 h caída
        reloj.avanzar(minutes=30)
        m.paso()
    # Durante el corte ocurrieron dos sismos: uno hace 2 h y otro hace 10 min.
    viejo = reporte("csn", "viejo", ahora=reloj.ahora, segundos=-2 * 3600, mag=6.0)
    reciente = reporte("csn", "reciente", ahora=reloj.ahora, segundos=-600, lat=-33.3, lng=-71.0, mag=5.2)
    pendientes.extend([viejo, reciente])

    fuente.caida = False
    reloj.avanzar(minutes=30)
    recibidos = []
    m.suscribir_avisos(recibidos.append)
    res = m.paso()
    # Se pidió desde el último éxito (menos el margen), no desde "ahora".
    assert fuente.desdes[-1] == inicio - timedelta(seconds=Config().margen_desde_s)
    tipos = {a["evento"]: a["tipo"] for a in res.avisos}
    assert sorted(tipos.values()) == ["aviso_omitido", "nuevo"]
    assert sorted(a["tipo"] for a in recibidos) == ["aviso_omitido", "nuevo"]
    assert [a["tipo"] for a in almacen.avisos(tipo="aviso_omitido")] == ["aviso_omitido"]

    reloj.avanzar(seconds=60)
    assert m.paso().avisos == []                         # el omitido se registra una sola vez


def test_primer_arranque_no_registra_omitidos_de_antes(almacen, reloj):
    """Lo ocurrido antes de que el motor existiera no es un aviso perdido."""
    viejo = reporte("usgs", "u1", segundos=-3 * 3600, mag=6.0)
    m = motor(almacen, [FuenteFalsa("usgs", [viejo])], reloj)
    assert m.paso().avisos == []
    assert len(eventos(almacen)) == 1


def test_la_salud_persiste_entre_reinicios(almacen, reloj):
    fuente = FuenteFalsa("usgs")
    motor(almacen, [fuente], reloj).paso()
    reloj.avanzar(hours=2)
    otra = FuenteFalsa("usgs")
    motor(almacen, [otra], reloj).paso()
    assert otra.desdes == [AHORA - timedelta(seconds=300)]


def test_falla_del_proceso_no_avanza_el_cursor(almacen, reloj, monkeypatch):
    fuente = FuenteFalsa("usgs", [reporte()])
    m = motor(almacen, [fuente], reloj)
    m.paso()
    reloj.avanzar(minutes=5)
    fuente.reportes = [reporte(mag=6.0)]

    def roto(*_a, **_k):
        raise RuntimeError("falla al evaluar")
    monkeypatch.setattr(reglas, "evaluar", roto)
    with pytest.raises(RuntimeError):
        m.paso()
    monkeypatch.undo()
    assert m.estados["usgs"].ultimo_ok == AHORA
    assert almacen.estados_fuentes()["usgs"].ultimo_ok == AHORA
    m.paso()
    assert fuente.desdes[-1] == AHORA - timedelta(seconds=300)
    assert m.estados["usgs"].ultimo_ok == reloj.ahora


# --- Backoff -----------------------------------------------------------------------

def test_backoff_exponencial_con_tope(almacen, reloj):
    fuente = FuenteFalsa("usgs", intervalo_s=60)
    fuente.caida = True
    m = motor(almacen, [fuente], reloj, backoff_max_s=400)
    esperas = []
    for _ in range(5):
        m.paso()
        e = m.estados["usgs"]
        esperas.append((e.proximo_intento - reloj.ahora).total_seconds())
        reloj.ahora = e.proximo_intento
    assert esperas == [120, 240, 400, 400, 400]
    assert m.estados["usgs"].fallos_consecutivos == 5
    assert "caída" in m.salud()["usgs"]["error"]
    assert m.salud()["usgs"]["atrasada"]

    fuente.caida = False
    m.paso()
    e = m.estados["usgs"]
    assert (e.fallos_consecutivos, e.error) == (0, None)
    assert (e.proximo_intento - reloj.ahora).total_seconds() == 60
    assert almacen.estados_fuentes()["usgs"].fallos_consecutivos == 0


def test_una_fuente_caida_por_semanas_no_detiene_a_las_demas(almacen, reloj):
    """2**1024 no cabe en un float: con 1023 fallos previos se caía el paso completo."""
    caida, sana = FuenteFalsa("dmc", intervalo_s=60.0), FuenteFalsa("usgs", intervalo_s=60.0)
    caida.caida = True
    m = motor(almacen, [caida, sana], reloj)
    m.estados["dmc"] = replace(m.estados["dmc"], fallos_consecutivos=1023)
    m.paso()
    assert m.estados["dmc"].fallos_consecutivos == 1024
    assert m.espera_tras_fallo(caida, 10**6) == m.config.backoff_max_s
    assert m.estados["usgs"].ultimo_ok == reloj.ahora


def test_datos_que_la_base_rechaza_solo_afectan_a_su_fuente(almacen, reloj):
    sin_zona = replace(reporte("csn", "malo"), hora=datetime(2026, 1, 1))
    mala = FuenteFalsa("csn", [reporte("csn", "antes"), sin_zona])
    sana = FuenteFalsa("usgs", [reporte("usgs", "bueno")])
    m = motor(almacen, [mala, sana], reloj)
    res = m.paso()
    assert list(res.fallidas) == ["csn"]
    assert m.estados["csn"].fallos_consecutivos == 1 and m.estados["csn"].proximo_intento > reloj.ahora
    assert m.estados["usgs"].ultimo_ok == reloj.ahora
    assert [r.id_fuente for r, _ in almacen.reportes()] == ["bueno"]     # lo de csn se deshizo entero


def test_si_falla_la_purga_igual_se_notifica(almacen, reloj, monkeypatch):
    m = motor(almacen, [FuenteFalsa("usgs", [reporte("a")])], reloj)
    recibidos = []
    m.suscribir_avisos(recibidos.append)
    monkeypatch.setattr(almacen, "purgar", lambda *_: 1 / 0)
    assert len(m.paso().avisos) == len(recibidos)
    assert m.estados["usgs"].ultimo_ok == reloj.ahora


def test_tsunami_sin_caducidad_vence_a_las_24_h(almacen, reloj):
    a = Alerta("ptwc", "t1", TipoAlerta.TSUNAMI, EstadoAlerta.VIGENTE, "Threat", AHORA)
    with almacen.sesion() as s:
        s.guardar_alerta(a, AHORA)
        assert s.guardar_alerta(a, AHORA) is None
        s.c.execute("UPDATE alertas SET vigente_hasta=NULL")             # guardada por una versión anterior
    otro = type(almacen)(almacen.ruta)
    assert len(otro.alertas(solo_vigentes=True, ahora=AHORA + timedelta(hours=23))) == 1
    assert otro.alertas(solo_vigentes=True, ahora=AHORA + timedelta(hours=25)) == []


def test_cada_fuente_con_su_intervalo(almacen, reloj):
    rapida = FuenteFalsa("csn", intervalo_s=30)
    lenta = FuenteFalsa("usgs", intervalo_s=120)
    m = motor(almacen, [rapida, lenta], reloj, intervalos_s={"usgs": 90})
    for _ in range(6):
        m.paso()
        reloj.avanzar(seconds=30)
    assert len(rapida.desdes) == 6
    assert len(lenta.desdes) == 2      # t=0 y t=90


def test_una_fuente_caida_no_frena_a_las_demas(almacen, reloj):
    caida = FuenteFalsa("csn")
    caida.caida = True
    m = motor(almacen, [caida, FuenteFalsa("usgs", [reporte(mag=5.0)])], reloj)
    res = m.paso()
    assert len(res.avisos) == 1
    assert list(res.fallidas) == ["csn"]


# --- Suscriptores, alertas, puntos ---------------------------------------------------

def test_un_suscriptor_que_falla_no_afecta_a_los_demas(almacen, reloj, caplog):
    m = motor(almacen, [FuenteFalsa("usgs", [reporte(mag=5.0)])], reloj)
    recibidos = []

    def roto(_aviso):
        raise ValueError("suscriptor roto")
    m.suscribir_avisos(roto)
    m.suscribir_avisos(recibidos.append)
    res = m.paso()
    assert len(recibidos) == 1 == len(res.avisos)
    assert "falló un suscriptor" in caplog.text


def test_alertas_oficiales_se_guardan_y_notifican_una_vez(almacen, reloj):
    fuente = FuenteFalsa("senapred")
    fuente.alertas = [Alerta("senapred", "a1", TipoAlerta.TSUNAMI, EstadoAlerta.VIGENTE, "Evacuación preventiva",
                             AHORA, nivel="roja")]
    m = motor(almacen, [fuente], reloj)
    recibidas = []
    m.suscribir_alertas(recibidas.append)
    m.paso()
    reloj.avanzar(seconds=60)
    m.paso()
    assert [a["identificador"] for a in recibidas] == ["a1"]
    assert len(almacen.alertas(solo_vigentes=True, ahora=AHORA)) == 1


def test_puntos_desde_funcion_y_error_conserva_la_ultima_lista(almacen, reloj):
    llamadas = {"n": 0}

    def leer():
        llamadas["n"] += 1
        if llamadas["n"] > 1:
            raise OSError("origen de puntos caído")
        return [SANTIAGO]
    m = motor(almacen, [FuenteFalsa("usgs")], reloj, puntos=leer, recarga_puntos_s=60)
    assert m.puntos_vigentes() == [SANTIAGO]
    reloj.avanzar(seconds=61)
    assert m.puntos_vigentes() == [SANTIAGO]
    assert m.puntos == (SANTIAGO,)
    assert "caído" in m.error_puntos


def test_nombres_de_fuente_repetidos(almacen, reloj):
    with pytest.raises(ValueError):
        motor(almacen, [FuenteFalsa("usgs"), FuenteFalsa("usgs")], reloj)


def test_retencion_desde_el_motor(almacen, reloj):
    fuente = FuenteFalsa("usgs", [reporte("usgs", "viejo", segundos=-100 * 86400, mag=3.5)])
    m = motor(almacen, [fuente], reloj)
    m.paso()
    assert almacen.reportes() == []


# --- Hilo ----------------------------------------------------------------------------

def test_hilo_inicia_y_se_detiene_limpio(almacen):
    listo = threading.Event()
    fuente = FuenteFalsa("usgs", [reporte(mag=5.0, ahora=datetime.now(timezone.utc))])
    m = Motor(almacen, fuentes=[fuente], puntos=PUNTOS)
    m.suscribir_avisos(lambda _a: listo.set())
    with m:
        assert m.activo
        assert listo.wait(5)
    assert not m.activo
    assert m.detener()
