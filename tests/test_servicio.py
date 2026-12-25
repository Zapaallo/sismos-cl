"""Servicio HTTP: API, SSE, webhooks y autenticación. Sin red: fuentes falsas,
reloj controlado y un enviador de webhooks falso."""

from __future__ import annotations

import asyncio
import json
import threading
import time
import warnings

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from apoyo import AHORA, SANTIAGO, VALPARAISO, FuenteFalsa, reporte

with warnings.catch_warnings():   # Starlette avisa que prefiere httpx2; httpx sigue funcionando
    warnings.filterwarnings("ignore", message=".*httpx2")
    from fastapi.testclient import TestClient

from sismos_cl.almacen import Almacen
from sismos_cl.config import Config
from sismos_cl.modelos import Alerta, EstadoAlerta, TipoAlerta
from sismos_cl.motor import Motor
from sismos_cl.servicio.ajustes import AjustesServicio
from sismos_cl.servicio.app import crear_app
from sismos_cl.servicio.difusion import CursorSSE, Difusor, Mensaje, flujo_sse
from sismos_cl.servicio.registro import Registro
from sismos_cl.servicio.webhooks import ColaWebhooks, verificar

TOKEN = "token-de-prueba"
SECRETO = "secreto-de-prueba"
URL_WEBHOOK = "https://receptor.example/sismos"


def tres_sismos():
    """Tres eventos bien separados (> 90 s y > 150 km): tres avisos."""
    return [
        reporte("usgs", "u1", segundos=-900, mag=5.5),
        reporte("usgs", "u2", segundos=-600, lat=-33.4, lng=-70.6, mag=5.0, lugar="Santiago"),
        reporte("usgs", "u3", segundos=-300, lat=-36.8, lng=-73.0, mag=6.6, lugar="Concepción"),
    ]


def alerta(ident="t1", estado=EstadoAlerta.VIGENTE, tipo=TipoAlerta.TSUNAMI, **extra) -> Alerta:
    return Alerta(fuente="senapred", identificador=ident, tipo=tipo, estado=estado,
                  titulo=f"Alerta {ident}", emitida=AHORA, nivel="roja", **extra)


@pytest.fixture
def fuente():
    return FuenteFalsa("usgs")


@pytest.fixture
def motor(almacen, fuente, reloj):
    return Motor(almacen, fuentes=[fuente], puntos=[SANTIAGO, VALPARAISO], config=Config(), reloj=reloj)


def app_de(motor, reloj, **ajustes):
    base = {"token": TOKEN, "sse_keepalive_s": 20.0, "sse_duracion_max_s": 3.0}
    return crear_app(Config(ruta_db=motor.almacen.ruta), ajustes=AjustesServicio(**{**base, **ajustes}),
                     motor=motor, iniciar_motor=False, reloj=reloj)


AUT = {"Authorization": f"Bearer {TOKEN}"}


def leer_sse(lineas, parar=None):
    """Lee eventos SSE de un iterador de líneas. Devuelve (eventos, keepalives)."""
    eventos, keepalives, actual = [], 0, {}
    for linea in lineas:
        if linea == "":
            if actual:
                if "data" in actual:
                    actual["data"] = json.loads(actual["data"])
                eventos.append(actual)
                if parar and parar(actual, eventos):
                    break
            actual = {}
            continue
        if linea.startswith(":"):
            keepalives += 1
            continue
        campo, _, valor = linea.partition(": ")
        actual[campo] = valor
    return eventos, keepalives


def stream(cliente, parar=None, **kw):
    with cliente.stream("GET", "/stream", **kw) as r:
        assert r.status_code == 200, r.read()
        return r, *leer_sse(r.iter_lines(), parar)


# --- SSE -------------------------------------------------------------------------

def test_sse_cabeceras_y_ponerse_al_dia_con_last_event_id(motor, fuente, reloj):
    fuente.reportes = tres_sismos()
    fuente.alertas = [alerta()]
    motor.paso()                               # avisos 1..3 y alerta t1, sin app corriendo
    app = app_de(motor, reloj, sse_duracion_max_s=0.3)
    # Al armarse, el servicio registra las alertas existentes como ya vistas
    # (t1 = x1, sin webhooks); lo nuevo sigue la secuencia.
    fuente.alertas = [alerta("t2")]
    reloj.avanzar(seconds=60)
    motor.paso()
    with TestClient(app) as c:
        r, eventos, _ = stream(c, headers={**AUT, "Last-Event-ID": "a1.x1"})
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache"
    assert r.headers["x-accel-buffering"] == "no"

    assert eventos[0]["event"] == "salud" and eventos[0]["id"] == "a1.x1" and eventos[0]["retry"] == "5000"
    resto = [(e["event"], e["id"]) for e in eventos[1:]]
    assert resto == [("aviso", "a2.x1"), ("aviso", "a3.x1"), ("alerta", "a3.x2"),
                     ("desconectado", "a3.x2")]
    assert eventos[1]["data"]["id"] == 2 and eventos[3]["data"]["identificador"] == "t2"
    assert eventos[-1]["data"] == {"motivo": "duracion_maxima"}


def test_sse_last_event_id_manda_sobre_desde_y_sin_cursor_no_repasa(motor, fuente, reloj):
    fuente.reportes = tres_sismos()
    motor.paso()
    app = app_de(motor, reloj, sse_duracion_max_s=0.2)
    with TestClient(app) as c:
        _, ev, _ = stream(c, headers={**AUT, "Last-Event-ID": "a2"}, params={"desde": "a0"})
        assert [e["id"] for e in ev if e["event"] == "aviso"] == ["a3.x0"]
        _, ev, _ = stream(c, headers=AUT, params={"desde": "a1.x0"})
        assert [e["data"]["id"] for e in ev if e["event"] == "aviso"] == [2, 3]
        _, ev, _ = stream(c, headers=AUT)
        assert [e["event"] for e in ev] == ["salud", "desconectado"]
        assert ev[0]["id"] == "a3.x0"              # el cursor inicial sirve para reconectar
        assert c.get("/stream", headers={**AUT, "Last-Event-ID": "basura"}).status_code == 400


def test_sse_keepalive(motor, reloj):
    app = app_de(motor, reloj, sse_keepalive_s=0.1, sse_duracion_max_s=0.45)
    with TestClient(app) as c:
        _, eventos, keepalives = stream(c, headers=AUT)
    assert keepalives >= 2
    assert [e["event"] for e in eventos] == ["salud", "desconectado"]


def test_sse_entrega_en_vivo_desde_el_hilo_del_motor(motor, fuente, reloj):
    app = app_de(motor, reloj, sse_duracion_max_s=5.0)
    fuente.reportes = [reporte(mag=5.8)]
    fuente.alertas = [alerta()]
    hilos = []

    def parar(e, eventos):
        if e["event"] == "salud" and len(eventos) == 1:
            # Como el motor real: el paso corre en otro hilo.
            hilos.append(threading.Thread(target=motor.paso))
            hilos[0].start()
        return e["event"] == "alerta"

    inicio = time.monotonic()
    with TestClient(app) as c:
        _, eventos, _ = stream(c, parar=parar, headers=AUT)
    hilos[0].join()
    assert time.monotonic() - inicio < 4
    assert [(e["event"], e["id"]) for e in eventos] == [("salud", "a0.x0"), ("aviso", "a1.x0"),
                                                         ("alerta", "a1.x1")]
    aviso = eventos[1]["data"]
    assert aviso["tipo"] == "nuevo" and aviso["magnitud"] == 5.8
    assert {a["punto_id"] for a in aviso["afectados"]} == {"valpo", "stgo"}


def test_cliente_lento_se_desconecta_con_evento_final_sin_bloquear(almacen):
    registro = Registro(almacen)

    async def escenario():
        difusor = Difusor(cola_max=2)
        difusor.vincular(asyncio.get_running_loop())
        flujo = flujo_sse(difusor, almacen, registro, None, lambda: {"estado": "ok"}, keepalive_s=5)
        assert "event: salud" in await anext(flujo)
        assert difusor.clientes == 1
        # Publicar desde otro hilo (el motor) nunca espera, aunque nadie lea.
        t0 = time.monotonic()
        hilo = threading.Thread(target=lambda: [difusor.publicar(Mensaje("aviso", i, {"id": i}))
                                                for i in range(1, 50)])
        hilo.start()
        hilo.join()
        assert time.monotonic() - t0 < 1
        await asyncio.sleep(0.05)                 # que el loop procese los call_soon_threadsafe
        assert difusor.desbordes == 1
        final = await anext(flujo)
        assert "event: desconectado" in final and "cliente_lento" in final
        assert "id: a0.x0" in final               # lo descartado se recupera al reconectar
        with pytest.raises(StopAsyncIteration):
            await anext(flujo)
        assert difusor.clientes == 0

    asyncio.run(escenario())


def test_cursor_sse():
    actual = CursorSSE(10, 7)
    assert CursorSSE.leer("a3.x4", actual) == CursorSSE(3, 4)
    assert CursorSSE.leer("a3", actual) == CursorSSE(3, 7)
    assert CursorSSE.leer("x2", actual) == CursorSSE(10, 2)
    assert CursorSSE.leer("5", actual) == CursorSSE(5, 7)
    for malo in ("", "b1", "a1.y2", "a-1"):
        with pytest.raises(ValueError):
            CursorSSE.leer(malo, actual)


# --- API -----------------------------------------------------------------------

def test_eventos_paginados_filtro_y_detalle(motor, fuente, reloj):
    fuente.reportes = tres_sismos()
    motor.paso()
    with TestClient(app_de(motor, reloj)) as c:
        p1 = c.get("/eventos", params={"limite": 2}, headers=AUT).json()
        assert [e["id_fuente"] for e in p1["eventos"]] == ["u3", "u2"]
        assert p1["eventos"][0]["aviso"]["tipo"] == "nuevo"
        p2 = c.get("/eventos", params={"limite": 2, "cursor": p1["siguiente"]}, headers=AUT).json()
        assert [e["id_fuente"] for e in p2["eventos"]] == ["u1"] and p2["siguiente"] is None
        filtrados = c.get("/eventos", params={"min_magnitud": 6}, headers=AUT).json()["eventos"]
        assert [e["id_fuente"] for e in filtrados] == ["u3"]
        assert c.get("/eventos", params={"cursor": "%%%"}, headers=AUT).status_code == 400

        ev = c.get(f"/eventos/{p1['eventos'][0]['id']}", headers=AUT).json()
        assert ev["reportes"][0]["id_fuente"] == "u3" and ev["reportes"][0]["hora"].endswith("Z")
        assert [a["tipo"] for a in ev["avisos"]] == ["nuevo"]
        assert c.get("/eventos/999", headers=AUT).status_code == 404


def test_avisos_y_acuse(motor, fuente, reloj):
    fuente.reportes = tres_sismos()
    motor.paso()
    with TestClient(app_de(motor, reloj)) as c:
        r = c.get("/avisos", params={"desde_id": 1}, headers=AUT).json()
        assert [a["id"] for a in r["avisos"]] == [2, 3] and r["ultimo_id"] == 3
        assert c.post("/avisos/2/acuse", json={"por": "operadora"}).status_code == 401
        ok = c.post("/avisos/2/acuse", json={"por": "operadora"}, headers=AUT)
        assert ok.status_code == 200 and ok.json()["acusado_por"] == "operadora"
        otra = c.post("/avisos/2/acuse", json={"por": "otro"}, headers=AUT)
        assert otra.status_code == 409 and otra.json()["detail"]["acusado_por"] == "operadora"
        assert c.post("/avisos/99/acuse", json={}, headers=AUT).status_code == 404
        sin = c.get("/avisos", params={"sin_acusar": True}, headers=AUT).json()["avisos"]
        assert [a["id"] for a in sin] == [3, 1]


def test_alertas_vigentes_y_por_tipo(motor, fuente, reloj):
    fuente.alertas = [alerta("t1"), alerta("i1", tipo=TipoAlerta.INCENDIO),
                      alerta("c1", estado=EstadoAlerta.CANCELADA, referencias=("t0",))]
    motor.paso()
    with TestClient(app_de(motor, reloj)) as c:
        vigentes = c.get("/alertas", headers=AUT).json()["alertas"]
        assert {a["identificador"] for a in vigentes} == {"t1", "i1"}
        todas = c.get("/alertas", params={"vigentes": False}, headers=AUT).json()["alertas"]
        assert len(todas) == 3
        tsunami = c.get("/alertas", params={"tipo": "tsunami"}, headers=AUT).json()["alertas"]
        assert [a["identificador"] for a in tsunami] == ["t1"]
        assert c.get("/alertas", params={"tipo": "nada"}, headers=AUT).status_code == 422
        por_fuente = c.get("/alertas", params={"fuente": " otra , senapred"}, headers=AUT).json()["alertas"]
        assert {a["identificador"] for a in por_fuente} == {"t1", "i1"}
        assert c.get("/alertas", params={"fuente": "otra"}, headers=AUT).json()["alertas"] == []


def test_salud_abierta_y_sin_secretos(motor, fuente, reloj):
    fuente.caida = True
    motor.paso()
    motor.estados["usgs"].error = "FuenteNoDisponible: GET https://x.example/api?map_key=ABC123 falló"
    with TestClient(app_de(motor, reloj)) as c:
        r = c.get("/salud")                       # sin token
    assert r.status_code == 200
    s = r.json()
    assert s["estado"] == "iniciando" and s["fuentes"]["usgs"]["fallos_consecutivos"] == 1
    assert "ABC123" not in r.text and TOKEN not in r.text


# --- Autenticación -------------------------------------------------------------------

def test_sin_token_lectura_abierta_y_post_deshabilitado(motor, fuente, reloj):
    fuente.reportes = [reporte()]
    motor.paso()
    with TestClient(app_de(motor, reloj, token=None, sse_duracion_max_s=0.1)) as c:
        assert c.get("/avisos").status_code == 200
        assert c.get("/eventos").status_code == 200
        _, ev, _ = stream(c)
        assert ev[0]["event"] == "salud"
        r = c.post("/avisos/1/acuse", json={"por": "x"})
        assert r.status_code == 403


def test_con_token_todo_menos_salud_requiere_bearer(motor, reloj):
    with TestClient(app_de(motor, reloj, sse_duracion_max_s=0.1, sse_token_en_url=True)) as c:
        assert c.get("/salud").status_code == 200
        for ruta in ("/eventos", "/avisos", "/alertas", "/stream", "/eventos/1"):
            r = c.get(ruta)
            assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer", ruta
        assert c.get("/avisos", headers={"Authorization": "Bearer otro"}).status_code == 401
        assert c.get("/avisos", params={"token": TOKEN}).status_code == 401   # solo /stream acepta ?token=
        _, ev, _ = stream(c, params={"token": TOKEN})
        assert ev[0]["event"] == "salud"


def test_autenticador_propio(motor, fuente, reloj):
    fuente.reportes = [reporte()]
    motor.paso()

    async def autenticar(request):
        return request.headers.get("x-usuario")   # None = 401

    app = crear_app(Config(ruta_db=motor.almacen.ruta), autenticar=autenticar,
                    ajustes=AjustesServicio(token=None), motor=motor, iniciar_motor=False, reloj=reloj)
    with TestClient(app) as c:
        assert c.get("/salud").status_code == 200
        assert c.get("/avisos").status_code == 401
        assert c.get("/avisos", headers={"X-Usuario": "ana"}).status_code == 200
        r = c.post("/avisos/1/acuse", headers={"X-Usuario": "ana"})
        assert r.status_code == 200 and r.json()["acusado_por"] == "ana"


# --- Webhooks ----------------------------------------------------------------------

class Receptor:
    def __init__(self, codigos):
        self.codigos = list(codigos)
        self.pedidos = []

    def __call__(self, url, cuerpo, cabeceras, timeout_s):
        self.pedidos.append((url, cuerpo, dict(cabeceras)))
        codigo = self.codigos.pop(0) if self.codigos else 200
        if codigo is None:
            raise OSError("conexión rechazada")
        return codigo


def test_webhook_firmado_reintenta_y_sobrevive_reinicio(motor, fuente, reloj):
    falla = Receptor([500])
    app = app_de(motor, reloj, webhooks=(URL_WEBHOOK,), webhook_secreto=SECRETO)
    cola: ColaWebhooks = app.state.webhooks
    cola.enviar = falla
    fuente.reportes = [reporte(mag=5.8)]
    motor.paso()                                   # el puente encola; el motor no espera a la red
    assert falla.pedidos == []
    assert cola.procesar() == 1
    assert cola.resumen() == {"pendiente": 1}

    # "Reinicio": otra cola sobre la misma base, con un receptor que responde bien.
    ok = Receptor([200])
    nueva = ColaWebhooks(Registro(Almacen(motor.almacen.ruta)), (URL_WEBHOOK,), SECRETO, enviar=ok, reloj=reloj)
    assert nueva.procesar() == 0                   # todavía en backoff (5 s)
    reloj.avanzar(seconds=6)
    assert nueva.procesar() == 1
    assert nueva.resumen() == {"entregado": 1}

    url, cuerpo, cab = ok.pedidos[0]
    assert url == URL_WEBHOOK
    assert cab["X-Sismos-Evento"] == "aviso"
    assert cab["X-Sismos-Entrega"] == falla.pedidos[0][2]["X-Sismos-Entrega"]   # misma entrega
    ahora = reloj().timestamp()
    assert verificar(SECRETO, cab["X-Sismos-Timestamp"], cuerpo, cab["X-Sismos-Firma"], ahora=ahora)
    assert not verificar("otro", cab["X-Sismos-Timestamp"], cuerpo, cab["X-Sismos-Firma"], ahora=ahora)
    assert not verificar(SECRETO, cab["X-Sismos-Timestamp"], cuerpo + b" ", cab["X-Sismos-Firma"], ahora=ahora)
    # Sin ``ahora`` se usa la hora real: este timestamp (2026-10) ya es viejo → repetición rechazada.
    assert not verificar(SECRETO, cab["X-Sismos-Timestamp"], cuerpo, cab["X-Sismos-Firma"])
    datos = json.loads(cuerpo)
    assert datos["evento"] == "aviso" and datos["id"] == "a1" and datos["datos"]["magnitud"] == 5.8


def test_webhook_alerta_y_descarte_tras_max_intentos(motor, fuente, reloj):
    caido = Receptor([None, 503, 503])
    app = app_de(motor, reloj, webhooks=(URL_WEBHOOK,), webhook_secreto=SECRETO, webhook_max_intentos=3)
    cola: ColaWebhooks = app.state.webhooks
    cola.enviar = caido
    fuente.alertas = [alerta()]
    motor.paso()
    for espera in (0, 6, 11):
        reloj.avanzar(seconds=espera)
        assert cola.procesar() == 1
    assert cola.resumen() == {"fallido": 1}
    assert json.loads(caido.pedidos[0][1])["id"] == "x1"


def test_webhooks_exigen_secreto():
    with pytest.raises(ValueError):
        AjustesServicio(webhooks=(URL_WEBHOOK,))
    with pytest.raises(ValueError):
        AjustesServicio(webhooks=("ftp://x",), webhook_secreto="s")
    a = AjustesServicio.desde_entorno({"SISMOS_WEBHOOKS": f"{URL_WEBHOOK}, https://b.example/h",
                                       "SISMOS_WEBHOOK_SECRETO": "sec-xyz", "SISMOS_TOKEN": "tok-xyz"})
    assert a.webhooks == (URL_WEBHOOK, "https://b.example/h") and a.token == "tok-xyz"
    assert "xyz" not in repr(a)


def test_hilo_de_webhooks_entrega_en_segundo_plano(motor, fuente, reloj):
    ok = Receptor([200])
    app = app_de(motor, reloj, webhooks=(URL_WEBHOOK,), webhook_secreto=SECRETO)
    app.state.webhooks.enviar = ok
    with TestClient(app):
        fuente.reportes = [reporte(mag=5.8)]
        motor.paso()
        limite = time.monotonic() + 3
        while not ok.pedidos and time.monotonic() < limite:
            time.sleep(0.02)
    assert len(ok.pedidos) == 1
