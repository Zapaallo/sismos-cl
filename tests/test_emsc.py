"""Fuente EMSC (FDSN y websocket), sin red.

Fixtures con datos de EMSC-CSEM SeismicPortal (CC BY 4.0).
"""

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from apoyo import AHORA, ClienteFalso, Reloj, leer_fixture, servidor_con_etag

from sismos_cl.fuentes import emsc
from sismos_cl.fuentes.base import FuenteNoDisponible
from sismos_cl.geo import Region
from sismos_cl.transporte import Respuesta

FDSN = leer_fixture("emsc_fdsn_chile.json")
TRAMAS = json.loads(leer_fixture("emsc_websocket_tramas.json"))["tramas"]


# --- Parseo ------------------------------------------------------------------

def test_parsea_el_fdsn_con_autoridad():
    reportes = emsc.parsear(json.loads(FDSN))
    assert [r.id_fuente for r in reportes] == ["20261122_0000314", "20261122_0000319", "20261122_0000313"]
    r = reportes[0]
    assert r.fuente == "emsc"
    assert r.hora == datetime(2026, 11, 22, 23, 39, 36, tzinfo=timezone.utc)
    assert (r.lat, r.lng, r.profundidad_km, r.magnitud, r.tipo_magnitud) == (-21.18, -69.02, 113.8, 2.5, "ml")
    assert r.autoridad == "CSN"
    assert r.lugar == "Tarapaca, Chile"
    assert r.revisado is False
    assert r.actualizado is not None and r.actualizado > r.hora
    assert r.url.endswith("unid=20261122_0000314")
    assert reportes[2].autoridad == "NSNA"


def test_descarta_lo_que_no_es_sismo_y_lo_mal_formado():
    datos = json.loads(FDSN)
    datos["features"][0]["properties"]["evtype"] = "qb"        # voladura
    del datos["features"][1]["properties"]["time"]              # mal formado
    assert [r.id_fuente for r in emsc.parsear(datos)] == ["20261122_0000313"]


def test_filtra_por_region():
    lejos = Region(bbox=(10, 20, 10, 20))
    assert emsc.parsear(json.loads(FDSN), lejos) == []
    assert len(emsc.parsear(json.loads(FDSN), None)) == 3


# --- Consulta FDSN -------------------------------------------------------------

def test_url_con_bbox_y_ventana_redondeada():
    fuente = emsc.FuenteEMSC(ClienteFalso(), reloj=Reloj(AHORA + timedelta(minutes=17)))
    q = parse_qs(urlparse(fuente.url_para()).query)
    assert q["starttime"] == ["2026-10-06T15:00:00"]
    assert (q["minlat"], q["maxlat"], q["minlon"], q["maxlon"]) == (["-57.0"], ["-17.0"], ["-80.0"], ["-66.0"])
    assert "minmag" not in q
    # Ponerse al día: más atrás, con tope.
    q = parse_qs(urlparse(fuente.url_para(AHORA - timedelta(days=3))).query)
    assert q["starttime"] == ["2026-10-04T15:00:00"]
    q = parse_qs(urlparse(fuente.url_para(AHORA - timedelta(days=30))).query)
    assert q["starttime"] == ["2026-09-30T15:00:00"]


def test_etag_y_304():
    reloj = Reloj(AHORA)
    fuente = emsc.FuenteEMSC(None, reloj=reloj)
    cliente = ClienteFalso({fuente.url_para(): servidor_con_etag(FDSN, 'W/"8759"')})
    fuente.cliente = cliente
    assert len(fuente.consultar().reportes) == 3
    segunda = fuente.consultar()
    assert segunda.sin_cambios and len(segunda.reportes) == 3
    assert cliente.pedidos[1][1]["If-None-Match"] == 'W/"8759"'


def test_204_es_ventana_vacia():
    fuente = emsc.FuenteEMSC(ClienteFalso(por_defecto=Respuesta(204)), reloj=Reloj(AHORA))
    res = fuente.consultar()
    assert res.reportes == [] and res.ventana_desde == datetime(2026, 10, 6, 15, tzinfo=timezone.utc)


def test_declara_ventana_completa_salvo_en_el_limite(monkeypatch):
    fuente = emsc.FuenteEMSC(ClienteFalso(por_defecto=Respuesta(200, FDSN.encode())), reloj=Reloj(AHORA))
    assert fuente.consultar().ventana_desde == datetime(2026, 10, 6, 15, tzinfo=timezone.utc)
    monkeypatch.setattr(emsc, "LIMITE", 3)
    assert fuente.consultar().ventana_desde is None
    assert emsc.FuenteEMSC().magnitud_minima_feed is None
    assert emsc.FuenteEMSC(magnitud_min=3.0).magnitud_minima_feed == 3.0


@pytest.mark.parametrize("respuesta", [
    Respuesta(503),
    Respuesta(200, b"<html>no es json</html>"),
    Respuesta(200, b"[1, 2]"),
])
def test_respuestas_malas_son_fuente_no_disponible(respuesta):
    fuente = emsc.FuenteEMSC(ClienteFalso(por_defecto=respuesta), reloj=Reloj(AHORA))
    with pytest.raises(FuenteNoDisponible):
        fuente.consultar()


# --- Websocket -----------------------------------------------------------------

def escucha(**kw):
    kw.setdefault("conectar", lambda url, ping: None)
    return emsc.EscuchaEMSC(iniciar=False, **kw)


def test_procesa_tramas_y_filtra_region():
    recibidos = []
    e = escucha(al_recibir=recibidos.append)
    assert e.procesar(TRAMAS[0]) is None        # Indonesia
    assert e.procesar(TRAMAS[1]) is None        # Xizang
    r = e.procesar(TRAMAS[2])                    # Tarapacá
    assert r is not None and r.fuente == "emsc" and r.autoridad == "CSN"
    assert e.procesar("no es json") is None
    assert e.procesar('{"action": "create"}') is None
    assert recibidos == [r]
    res = e.drenar()
    assert res.reportes == [r] and not res.sin_cambios
    assert e.drenar().sin_cambios


def test_drenar_deja_la_ultima_version_y_marca_borrados():
    e = escucha()
    trama = json.loads(TRAMAS[2])
    e.procesar(json.dumps(trama))
    trama["data"]["properties"]["mag"] = 2.9
    trama["action"] = "update"
    e.procesar(json.dumps(trama))
    trama["action"] = "delete"
    trama["data"]["id"] = trama["data"]["properties"]["unid"] = "20261122_0000999"
    e.procesar(json.dumps(trama))
    reportes = e.drenar().reportes
    assert [(r.id_fuente, r.magnitud, r.eliminado) for r in reportes] == [
        ("20261122_0000314", 2.9, False), ("20261122_0000999", 2.9, True)]


class _WsFalso:
    """Conexión falsa: entrega las tramas y luego se cierra con error."""

    def __init__(self, tramas):
        self.tramas = list(tramas)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def recv(self):
        if not self.tramas:
            raise ConnectionError("cerrado por el servidor")
        return self.tramas.pop(0)


def esperar(condicion, segundos=5.0):
    fin = time.monotonic() + segundos
    while time.monotonic() < fin:
        if condicion():
            return True
        time.sleep(0.02)
    return False


def test_hilo_reconecta_y_entrega_al_motor():
    conexiones = []

    def conectar(url, ping):
        conexiones.append((url, ping))
        return _WsFalso(TRAMAS)

    e = emsc.EscuchaEMSC(conectar=conectar, espera_min_s=0.01, espera_max_s=0.02, iniciar=True)
    try:
        assert esperar(lambda: len(conexiones) >= 2)        # reconectó tras el cierre
        assert conexiones[0] == (emsc.URL_WEBSOCKET, 15.0)
        res = e.consultar()
        assert res.reportes and all(r.id_fuente == "20261122_0000314" for r in res.reportes)
        assert e.ultimo_error and "cerrado" in e.ultimo_error
    finally:
        e.detener()
    assert not e._hilo.is_alive()


def test_desconectado_mucho_tiempo_es_fuente_no_disponible():
    def conectar(url, ping):
        raise OSError("sin red")

    e = emsc.EscuchaEMSC(conectar=conectar, espera_min_s=0.01, espera_max_s=0.02, tolerancia_s=0.0,
                         iniciar=True)
    try:
        assert esperar(lambda: e.ultimo_error is not None)
        with pytest.raises(FuenteNoDisponible, match="sin red"):
            e.consultar()
    finally:
        e.detener()


def test_detenida_es_fuente_no_disponible():
    e = escucha()
    e.detener()
    with pytest.raises(FuenteNoDisponible):
        e.consultar()                  # no se vuelve a arrancar sola


def test_no_conecta_hasta_iniciar_o_primera_consulta():
    conexiones = []

    def conectar(url, ping):
        conexiones.append(url)
        return _WsFalso([])

    e = emsc.EscuchaEMSC(conectar=conectar, espera_min_s=0.01, espera_max_s=0.02)
    time.sleep(0.05)
    assert conexiones == [] and e._hilo is None
    try:
        assert e.consultar().sin_cambios           # arranca en la primera consulta
        assert esperar(lambda: conexiones)
    finally:
        e.detener()


def test_motor_inicia_y_detiene_la_escucha(tmp_path):
    from sismos_cl.almacen import Almacen
    from sismos_cl.motor import Motor

    conexiones = []

    def conectar(url, ping):
        conexiones.append(url)
        return _WsFalso([])

    e = emsc.EscuchaEMSC(conectar=conectar, espera_min_s=0.01, espera_max_s=0.02)
    m = Motor(Almacen(tmp_path / "s.db"), fuentes=[e])
    assert e._hilo is None
    m.iniciar()
    try:
        assert esperar(lambda: conexiones)
    finally:
        assert m.detener(5)
    assert not e._hilo.is_alive()


def test_pide_websockets_si_no_esta(monkeypatch):
    import builtins

    original = builtins.__import__

    def importar(nombre, *a, **kw):
        if nombre == "websockets":
            raise ImportError("no instalado")
        return original(nombre, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", importar)
    with pytest.raises(ImportError, match="tiempo-real"):
        emsc.EscuchaEMSC(iniciar=False)


def test_no_bloquea_el_bucle():
    # La escucha corre su propio bucle asyncio: no interfiere con uno del llamador.
    async def principal():
        e = emsc.EscuchaEMSC(conectar=lambda u, p: _WsFalso([]), espera_min_s=0.01, espera_max_s=0.02,
                             iniciar=True)
        await asyncio.sleep(0.05)
        e.detener()
        return e.conexiones

    assert asyncio.run(principal()) >= 1
