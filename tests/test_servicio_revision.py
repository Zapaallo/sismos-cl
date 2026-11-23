"""Correcciones de la revisión del servicio: redacción, apagado, reconciliación,
carreras del SSE, firma, SSRF, autenticación, límites y validaciones. Sin red
externa (el único servidor HTTP es uno local en 127.0.0.1)."""

from __future__ import annotations

import asyncio
import http.server
import json
import logging
import math
import threading
import warnings

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from apoyo import AHORA, SANTIAGO, VALPARAISO, FuenteFalsa, reporte
from test_servicio import AUT, SECRETO, TOKEN, URL_WEBHOOK, Receptor, alerta, app_de, stream

with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message=".*httpx2")
    from fastapi.testclient import TestClient

from sismos_cl import cli
from sismos_cl.almacen import Almacen
from sismos_cl.config import Config
from sismos_cl.motor import Motor
from sismos_cl.servicio.ajustes import AjustesServicio
from sismos_cl.servicio.app import crear_app
from sismos_cl.servicio.difusion import ALERTA, AVISO, CursorSSE, Difusor, _intercalar, flujo_sse
from sismos_cl.servicio.puntos import leer_puntos
from sismos_cl.servicio.redaccion import redactar, solo_host
from sismos_cl.servicio.registro import Registro, codificar_cursor, decodificar_cursor
from sismos_cl.servicio.webhooks import (
    ColaWebhooks,
    DestinoNoPermitido,
    crear_enviador,
    firmar,
    ip_permitida,
    leer_redes,
    verificar,
)


@pytest.fixture
def fuente():
    return FuenteFalsa("usgs")


@pytest.fixture
def motor(almacen, fuente, reloj):
    return Motor(almacen, fuentes=[fuente], puntos=[SANTIAGO, VALPARAISO], config=Config(), reloj=reloj)


def filas_webhooks(almacen):
    reg = Registro(almacen)
    with reg.conexion() as c:
        return [(f["evento"], f["ref"]) for f in c.execute("SELECT * FROM servicio_webhooks ORDER BY id")]


# --- Redacción ----------------------------------------------------------------------

@pytest.mark.parametrize("texto, secreto", [
    ("GET https://usuario:clave-larga@api.example/x falló", "clave-larga"),
    ("timeout en https://firms.example/api/area/csv/0123456789abcdef0123456789abcdef/VIIRS/1", "0123456789abcdef"),
    ("https://x.example/a?map_key=ABC123&b=1", "ABC123"),
    ("error token=sup3rs3cret0 en respuesta", "sup3rs3cret0"),
    ("https://hooks.example/services/T00000000/B00000000/XXXXXXXXXXXXXXXXXXXXXXXX", "XXXXXXXXXXXX"),
])
def test_redactar_quita_credenciales(texto, secreto):
    assert secreto not in redactar(texto, entorno={})


def test_redactar_valores_de_entorno_y_solo_host():
    assert "valor-del-entorno" not in redactar("falló con valor-del-entorno", entorno={
        "SISMOS_FIRMS_MAP_KEY": "valor-del-entorno"})
    assert redactar("ruta /api/eventos/123 normal", entorno={}) == "ruta /api/eventos/123 normal"
    assert solo_host("https://hooks.example:8443/T000/B000/secreto?x=1") == "https://hooks.example:8443"


def test_salud_redacta_userinfo_y_ruta(motor, fuente, reloj):
    fuente.caida = True
    motor.paso()
    motor.estados["usgs"].error = ("URLError: https://u:pw-secreta@x.example/api/area/csv/"
                                   "0123456789abcdef0123456789abcdef/VIIRS")
    with TestClient(app_de(motor, reloj)) as c:
        texto = c.get("/salud").text
    assert "pw-secreta" not in texto and "0123456789abcdef" not in texto


# --- Apagado ------------------------------------------------------------------------

def test_cerrar_difusor_termina_los_streams(almacen):
    registro = Registro(almacen)

    async def escenario():
        difusor = Difusor()
        difusor.vincular(asyncio.get_running_loop())
        flujo = flujo_sse(difusor, almacen, registro, None, lambda: {}, keepalive_s=30)
        assert "event: salud" in await anext(flujo)
        siguiente = asyncio.ensure_future(anext(flujo))
        await asyncio.sleep(0.05)
        difusor.cerrar_desde_hilo()          # como el manejador de señales del servidor
        final = await asyncio.wait_for(siguiente, 2)
        assert "event: desconectado" in final and '"apagado"' in final
        with pytest.raises(StopAsyncIteration):
            await anext(flujo)
        # Un cliente que llega durante el apagado se despide de inmediato.
        tarde = flujo_sse(difusor, almacen, registro, None, lambda: {})
        assert '"apagado"' in await anext(tarde)

    asyncio.run(escenario())


# --- Reconciliación (caída entre el motor y el servicio) ---------------------------

def test_reconciliacion_recupera_avisos_y_alertas_no_registrados(motor, fuente, reloj, almacen):
    ajustes = {"webhooks": (URL_WEBHOOK,), "webhook_secreto": SECRETO}
    app_de(motor, reloj, **ajustes)          # primera vez: marca de agua en 0
    motor.al_avisar.clear()                  # simula morir entre el COMMIT del motor y el puente
    motor.al_alertar.clear()
    fuente.reportes = [reporte(mag=5.8)]
    fuente.alertas = [alerta()]
    motor.paso()
    assert filas_webhooks(almacen) == []

    app2 = app_de(motor, reloj, **ajustes)   # "reinicio": reconcilia al armarse
    assert filas_webhooks(almacen) == [("aviso", "a1"), ("alerta", "x1")]
    assert app2.state.puente.reconciliar() == 0        # idempotente
    assert filas_webhooks(almacen) == [("aviso", "a1"), ("alerta", "x1")]

    # Las alertas canceladas por referencia (otra fila cambia) también se registran.
    fuente.alertas = [alerta("c1", estado=alerta().estado.CANCELADA, referencias=("t1",))]
    reloj.avanzar(seconds=60)
    motor.paso()
    refs = [r for e, r in filas_webhooks(almacen) if e == "alerta"]
    assert refs == ["x1", "x2", "x3"]       # t1 cancelada y c1


def test_sin_cursor_no_pierde_aviso_confirmado_aun_no_difundido(motor, fuente, reloj):
    app = app_de(motor, reloj, sse_duracion_max_s=0.3)
    motor.al_avisar.clear()                  # confirmado en la base, sin difundir
    fuente.reportes = [reporte(mag=5.8)]
    motor.paso()
    with TestClient(app) as c:
        _, eventos, _ = stream(c, headers=AUT)
    assert [(e["event"], e["id"]) for e in eventos] == [("salud", "a0.x0"), ("aviso", "a1.x0"),
                                                        ("desconectado", "a1.x0")]


def test_cursor_del_futuro_se_acota_y_no_bloquea_lo_nuevo(motor, fuente, reloj):
    app = app_de(motor, reloj, sse_duracion_max_s=5)
    fuente.reportes = [reporte(mag=5.8)]
    hilos = []

    def parar(e, eventos):
        if len(eventos) == 1:
            hilos.append(threading.Thread(target=motor.paso))
            hilos[0].start()
        return e["event"] == "aviso"

    with TestClient(app) as c:
        _, eventos, _ = stream(c, parar=parar, headers={**AUT, "Last-Event-ID": "a999.x999"})
    hilos[0].join()
    assert eventos[0]["id"] == "a0.x0" and (eventos[1]["event"], eventos[1]["id"]) == ("aviso", "a1.x0")


@pytest.mark.parametrize("malo", ["a1x2", ".x1", ",x1", "a1,x2", "a1.", "x", "١٢٣", "²",
                                  f"a{2**63}", "a-1", "A1"])
def test_cursor_sse_estricto(malo):
    with pytest.raises(ValueError):
        CursorSSE.leer(malo, CursorSSE())


def test_last_event_id_vacio_usa_desde_y_largo_rechazado(motor, fuente, reloj):
    fuente.reportes = [reporte(mag=5.8)]
    motor.paso()
    app = app_de(motor, reloj, sse_duracion_max_s=0.2)
    motor.al_avisar.clear()
    with TestClient(app) as c:
        _, ev, _ = stream(c, headers={**AUT, "Last-Event-ID": "   "}, params={"desde": "a0"})
        assert [e["event"] for e in ev] == ["salud", "aviso", "desconectado"]
        assert c.get("/stream", headers={**AUT, "Last-Event-ID": "a" + "1" * 80}).status_code == 400


def test_intercalar_no_adelanta_una_secuencia_sobre_la_otra():
    avisos = [{"id": i, "creado_en": f"2026-10-07T12:0{i}:00.000Z"} for i in (1, 2)]   # lote lleno
    alertas = [(1, "2026-10-07T12:01:30.000Z", {}), (2, "2026-10-07T14:00:00.000Z", {})]
    salida = [(t, s) for _, _, s, t, _ in _intercalar(avisos, alertas, lote=2)]
    # La alerta de las 14:00 espera: puede haber avisos entre 12:02 y 14:00 en el próximo lote.
    assert salida == [(AVISO, 1), (ALERTA, 1), (AVISO, 2)]
    assert len(_intercalar(avisos[:1], alertas, lote=2)) == 3     # ningún lote lleno: todo


def test_puesta_al_dia_por_lotes_en_orden(motor, fuente, reloj, almacen):
    app = app_de(motor, reloj, sse_duracion_max_s=0.3, sse_lote_ponerse_al_dia=2)
    for i in range(5):
        fuente.reportes = [reporte("usgs", f"u{i}", segundos=-60, lat=-20.0 - 3 * i, lng=-70.0, mag=6.7)]
        motor.paso()
        reloj.avanzar(seconds=120)
    with TestClient(app) as c:
        _, ev, _ = stream(c, headers={**AUT, "Last-Event-ID": "a0"})
    assert [e["id"] for e in ev if e["event"] == "aviso"] == [f"a{i}.x0" for i in range(1, 6)]


# --- Firma -------------------------------------------------------------------------------

def test_verificar_rechaza_repeticion_y_cabeceras_ausentes():
    import time
    cuerpo = b'{"x":1}'
    ts = int(time.time())
    assert verificar(SECRETO, str(ts), cuerpo, firmar(SECRETO, ts, cuerpo))
    viejo = ts - 3600
    assert not verificar(SECRETO, str(viejo), cuerpo, firmar(SECRETO, viejo, cuerpo))
    assert not verificar(SECRETO, None, cuerpo, "sha256=x")
    assert not verificar(SECRETO, str(ts), cuerpo, None)
    assert not verificar(SECRETO, "abc", cuerpo, "sha256=x")


# --- SSRF ------------------------------------------------------------------------------------

@pytest.mark.parametrize("ip, permitida", [
    ("8.8.8.8", True), ("2001:4860:4860::8888", True),
    ("127.0.0.1", False), ("10.1.2.3", False), ("192.168.0.1", False), ("172.16.0.1", False),
    ("169.254.169.254", False), ("100.64.0.1", False), ("0.0.0.0", False), ("::1", False),
    ("fe80::1", False), ("::ffff:127.0.0.1", False), ("224.0.0.1", False),
])
def test_ip_permitida(ip, permitida):
    assert ip_permitida(ip) is permitida


def test_ip_permitida_con_lista_explicita():
    assert ip_permitida("10.1.2.3", leer_redes(["10.0.0.0/8"]))
    assert not ip_permitida("192.168.0.1", leer_redes(["10.0.0.0/8"]))


@pytest.fixture
def servidor_local():
    """Servidor HTTP en 127.0.0.1: /ok → 200, /redirige → 302 a /ok."""
    recibidos = []

    class Manejador(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            recibidos.append(self.path)
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if self.path == "/redirige":
                self.send_response(302)
                self.send_header("Location", "/ok")
            else:
                self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            recibidos.append("GET " + self.path)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Manejador)
    hilo = threading.Thread(target=srv.serve_forever, daemon=True)
    hilo.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", recibidos
    srv.shutdown()
    srv.server_close()


def test_enviador_bloquea_loopback_por_defecto(servidor_local):
    base, recibidos = servidor_local
    with pytest.raises(DestinoNoPermitido):
        crear_enviador()(base + "/ok", b"{}", {}, 2)
    assert recibidos == []                    # no llegó nada


def test_enviador_permitido_explicito_y_sin_redirecciones(servidor_local):
    base, recibidos = servidor_local
    enviar = crear_enviador(leer_redes(["127.0.0.0/8"]))
    assert enviar(base + "/ok", b"{}", {}, 2) == 200
    assert enviar(base + "/redirige", b"{}", {}, 2) == 302    # 3xx = fallo, no se sigue
    assert recibidos == ["/ok", "/redirige"]


def test_cola_por_url_no_bloquea_a_las_demas(almacen, reloj):
    registro = Registro(almacen)
    caida, sana = "https://caida.example/h", "https://sana.example/h"
    intentos = []

    def enviar(url, cuerpo, cabeceras, timeout_s):
        intentos.append(url)
        return 500 if url == caida else 200

    cola = ColaWebhooks(registro, (caida, sana), SECRETO, enviar=enviar, reloj=reloj)
    with registro.conexion() as c:
        for i in range(3):
            cola.encolar(c, "aviso", f"a{i}", {"id": i}, reloj())
            cola.encolar(c, "aviso", f"a{i}", {"id": i}, reloj())   # idempotente
    assert cola.procesar() == 4
    assert intentos.count(caida) == 1 and intentos.count(sana) == 3
    assert cola.resumen() == {"pendiente": 3, "entregado": 3}


def test_log_de_webhook_solo_host(almacen, reloj, caplog):
    registro = Registro(almacen)
    url = "https://hooks.example/services/T0000/B0000/tokensecretodelwebhook123"
    cola = ColaWebhooks(registro, (url,), SECRETO, enviar=Receptor([None]), reloj=reloj)
    with registro.conexion() as c:
        cola.encolar(c, "aviso", "a1", {"id": 1}, reloj())
    with caplog.at_level(logging.WARNING):
        cola.procesar()
    assert "tokensecretodelwebhook123" not in caplog.text and "hooks.example" in caplog.text


# --- Autenticación -------------------------------------------------------------------------

def test_autenticador_sincrono_corre_fuera_del_event_loop(motor, reloj):
    en_loop = []

    def autenticar(request):
        try:
            asyncio.get_running_loop()
            en_loop.append(True)
        except RuntimeError:
            en_loop.append(False)
        return "ana"

    app = crear_app(Config(ruta_db=motor.almacen.ruta), autenticar=autenticar,
                    ajustes=AjustesServicio(), motor=motor, iniciar_motor=False, reloj=reloj)
    with TestClient(app) as c:
        assert c.get("/avisos").status_code == 200
    assert en_loop == [False]


def test_token_en_url_con_root_path_y_bearer_vacio(motor, reloj):
    app = app_de(motor, reloj, sse_duracion_max_s=0.1, sse_token_en_url=True)
    with TestClient(app, root_path="/api") as c:
        _, ev, _ = stream(c, params={"token": TOKEN}, headers={"Authorization": "Bearer "})
        assert ev[0]["event"] == "salud"
    # Desactivado por defecto.
    with TestClient(app_de(motor, reloj, sse_duracion_max_s=0.1)) as c:
        assert c.get("/stream", params={"token": TOKEN}).status_code == 401


def test_cors_opcional(motor, reloj):
    with TestClient(app_de(motor, reloj, cors_origenes=("https://panel.example",))) as c:
        r = c.get("/salud", headers={"Origin": "https://panel.example"})
        assert r.headers["access-control-allow-origin"] == "https://panel.example"
    with TestClient(app_de(motor, reloj)) as c:
        assert "access-control-allow-origin" not in c.get("/salud", headers={"Origin": "https://x"}).headers


# --- Límites ------------------------------------------------------------------------------

def test_enteros_fuera_de_rango_son_422(motor, reloj):
    with TestClient(app_de(motor, reloj)) as c:
        assert c.get(f"/eventos/{2**64}", headers=AUT).status_code == 422
        assert c.get("/avisos", params={"desde_id": 2**64}, headers=AUT).status_code == 422
        assert c.post(f"/avisos/{2**64}/acuse", headers=AUT).status_code == 422


def test_cursor_de_eventos_normalizado_y_acotado():
    texto = codificar_cursor(("2026-10-07T15:00:00+00:00", 3))
    assert decodificar_cursor(texto) == ("2026-10-07T15:00:00.000Z", 3)
    for malo in (("2026-10-07T15:00:00", 3), ("2026-10-07T15:00:00Z", 2**63)):
        with pytest.raises(ValueError):
            decodificar_cursor(codificar_cursor(malo))


def test_registro_rechaza_base_en_memoria():
    with pytest.raises(ValueError):
        Registro(Almacen(":memory:"))


@pytest.mark.parametrize("cambios", [
    {"sse_keepalive_s": 0}, {"salud_cada_s": 0}, {"sse_lote_ponerse_al_dia": 0},
    {"sse_duracion_max_s": -1}, {"sse_keepalive_s": math.inf}, {"webhook_max_intentos": 0},
    {"webhook_espera_max_s": 1, "webhook_espera_base_s": 5},
    {"webhooks": ("http://",), "webhook_secreto": "s"},
    {"webhook_redes_permitidas": ("no-es-red",)},
])
def test_ajustes_invalidos(cambios):
    with pytest.raises(ValueError):
        AjustesServicio(**cambios)


@pytest.mark.parametrize("entorno", [
    {"SISMOS_SSE_COLA_MAX": "inf"}, {"SISMOS_SSE_KEEPALIVE_S": "nan"}, {"SISMOS_SSE_TOKEN_EN_URL": "quizas"},
    {"SISMOS_SSE_COLA_MAX": "2.5"},
])
def test_ajustes_de_entorno_invalidos(entorno):
    with pytest.raises(ValueError):
        AjustesServicio.desde_entorno(entorno)


@pytest.mark.parametrize("punto", [
    {"id": "a", "nombre": "A", "lat": 1, "lng": 1, "radio_km": "nan"},
    {"id": "a", "nombre": "A", "lat": 1, "lng": 1, "radio_km": 0},
    {"id": "a", "nombre": "A", "lat": "nan", "lng": 1},
    {"id": "a", "nombre": "A", "lat": 1, "lng": 1, "magnitud_min": "inf"},
    {"id": "  ", "nombre": "A", "lat": 1, "lng": 1},
    {"id": "a", "nombre": "A", "lat": 1, "lng": 1, "etiquetas": ["costero"]},
    {"id": "a", "nombre": "A", "lat": "x", "lng": 1},
])
def test_puntos_con_numeros_o_campos_invalidos(punto):
    with pytest.raises(ValueError):
        leer_puntos(json.dumps([punto]), "json")


def test_puntos_elemento_que_no_es_objeto():
    with pytest.raises(ValueError):
        leer_puntos('[1]', "json")


# --- CLI ----------------------------------------------------------------------------------------

def test_filtro_de_acceso_redacta_token():
    registro = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                                 ("1.2.3.4:5", "GET", "/stream?token=supersecreto123", "1.1", 200), None)
    cli.FiltroAcceso().filter(registro)
    assert "supersecreto123" not in registro.getMessage() and "/stream" in registro.getMessage()


def test_cli_puerto_invalido_no_afecta_otros_comandos_y_oserror(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("SISMOS_PORT", "no-es-puerto")
    monkeypatch.setattr("sismos_cl.motor.fuentes_por_defecto", lambda config: [FuenteFalsa("usgs")])
    assert cli.main(["consultar"]) == 0
    assert cli.main(["consultar", "--puntos", str(tmp_path / "no-existe.json")]) == 2
    assert "error:" in capsys.readouterr().err
    with pytest.raises(ValueError):
        cli._puerto("70000")


def test_cli_redacta_errores_de_fuentes(monkeypatch, capsys):
    fuente = FuenteFalsa("usgs")

    def falla(desde=None):
        raise OSError("https://x.example/api/0123456789abcdef0123456789abcdef/a")
    fuente.consultar = falla
    monkeypatch.setattr(cli, "_fabricas_fuentes", lambda: {"usgs": lambda: fuente})
    cli.main(["probar-fuentes"])
    assert "0123456789abcdef" not in capsys.readouterr().out


def test_ahora_es_utc():   # salvaguarda para los tests que usan el reloj fijo
    assert AHORA.utcoffset().total_seconds() == 0
