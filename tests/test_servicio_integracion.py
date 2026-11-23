"""Pedidos de integración: documentación OpenAPI opcional, acuse a nombre del
usuario, atribuciones, filtro por bbox, región de guardado y montaje dentro
de otra app FastAPI. Sin red."""

from __future__ import annotations

import importlib
import warnings
from contextlib import asynccontextmanager

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from apoyo import AHORA, SANTIAGO, VALPARAISO, FuenteFalsa, reporte
from fastapi import FastAPI
from test_servicio import AUT, app_de

with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message=".*httpx2")
    from fastapi.testclient import TestClient

from sismos_cl.config import Config
from sismos_cl.fuentes import atribuciones
from sismos_cl.motor import FUENTES_DISPONIBLES, Motor
from sismos_cl.servicio import cerrar_streams, ciclo_de_vida
from sismos_cl.servicio.ajustes import AjustesServicio
from sismos_cl.servicio.app import crear_app, leer_bbox


@pytest.fixture
def fuente():
    return FuenteFalsa("usgs")


@pytest.fixture
def motor(almacen, fuente, reloj):
    return Motor(almacen, fuentes=[fuente], puntos=[SANTIAGO, VALPARAISO], config=Config(), reloj=reloj)


# --- 1. Documentación OpenAPI ----------------------------------------------------------

def test_docs_ocultas_con_autenticacion_y_visibles_sin(motor, reloj):
    with TestClient(app_de(motor, reloj)) as c:                     # con token
        for ruta in ("/docs", "/redoc", "/openapi.json"):
            assert c.get(ruta).status_code == 404, ruta
    with TestClient(app_de(motor, reloj, token=None)) as c:
        assert c.get("/openapi.json").status_code == 200
        assert c.get("/docs").status_code == 200
    app = crear_app(Config(ruta_db=motor.almacen.ruta), autenticar=lambda r: "ana", ajustes=AjustesServicio(),
                    motor=motor, iniciar_motor=False, reloj=reloj)
    with TestClient(app) as c:
        assert c.get("/openapi.json").status_code == 404
    app = crear_app(Config(ruta_db=motor.almacen.ruta), ajustes=AjustesServicio(token="t"), motor=motor,
                    iniciar_motor=False, reloj=reloj, documentacion=True)
    with TestClient(app) as c:
        assert c.get("/openapi.json").status_code == 200


# --- 2. Acuse a nombre del usuario ---------------------------------------------------------

def test_acuse_por_usuario_ignora_el_cuerpo(motor, fuente, reloj):
    fuente.reportes = [reporte(), reporte("usgs", "u2", segundos=-600, lat=-36.8, lng=-73.0, mag=6.6)]
    motor.paso()
    app = crear_app(Config(ruta_db=motor.almacen.ruta), autenticar=lambda r: r.headers.get("x-usuario"),
                    ajustes=AjustesServicio(), motor=motor, iniciar_motor=False, reloj=reloj,
                    acuse_por_usuario=True)
    with TestClient(app) as c:
        r = c.post("/avisos/1/acuse", json={"por": "otra-persona"}, headers={"X-Usuario": "ana"})
        assert r.status_code == 200 and r.json()["acusado_por"] == "ana"
    with TestClient(app_de(motor, reloj)) as c:                     # por defecto se respeta ``por``
        r = c.post("/avisos/2/acuse", json={"por": "operadora"}, headers=AUT)
        assert r.json()["acusado_por"] == "operadora"


# --- 3. Atribuciones -----------------------------------------------------------------------

@pytest.mark.parametrize("nombre", sorted(FUENTES_DISPONIBLES))
def test_todas_las_fuentes_tienen_atribucion(nombre):
    modulo, clase = FUENTES_DISPONIBLES[nombre]
    cls = getattr(importlib.import_module(modulo), clase)
    assert isinstance(cls.atribucion, str) and len(cls.atribucion) > 5


def test_atribuciones_sin_repetir_y_en_salud(motor, reloj):
    a, b, c = FuenteFalsa("emsc"), FuenteFalsa("emsc_ws"), FuenteFalsa("usgs")
    a.atribucion = b.atribucion = "EMSC"
    c.atribucion = "USGS"
    assert atribuciones([a, b, c, FuenteFalsa("sin")]) == [
        {"fuentes": ["emsc", "emsc_ws"], "atribucion": "EMSC"}, {"fuentes": ["usgs"], "atribucion": "USGS"}]
    motor.fuentes[0].atribucion = "U.S. Geological Survey"
    with TestClient(app_de(motor, reloj)) as cli:
        assert cli.get("/salud").json()["atribuciones"] == [
            {"fuentes": ["usgs"], "atribucion": "U.S. Geological Survey"}]


# --- 5. bbox y región de guardado ---------------------------------------------------------------

def test_eventos_filtrados_por_bbox(motor, fuente, reloj):
    fuente.reportes = [reporte("usgs", "norte", lat=-20.0, lng=-70.0, mag=5.0),
                       reporte("usgs", "sur", segundos=-900, lat=-45.0, lng=-73.0, mag=5.0)]
    motor.paso()
    eventos, _ = motor.almacen.listar_eventos(AHORA.replace(hour=0), bbox=(-25, -15, -75, -65))
    assert [e["id_fuente"] for e in eventos] == ["norte"]
    with TestClient(app_de(motor, reloj)) as c:
        r = c.get("/eventos", params={"bbox": "-50,-40,-80,-70"}, headers=AUT).json()
        assert [e["id_fuente"] for e in r["eventos"]] == ["sur"]
        for malo in ("1,2,3", "-10,-20,-75,-65", "a,b,c,d", "0,0,0,nan", "-95,0,0,1"):
            assert c.get("/eventos", params={"bbox": malo}, headers=AUT).status_code == 400, malo


def test_leer_bbox():
    assert leer_bbox("-57,-17,-80,-66") == (-57.0, -17.0, -80.0, -66.0)


def test_region_guardado_descarta_al_ingresar(almacen, reloj):
    fuente = FuenteFalsa("usgs", [reporte("usgs", "chile", lat=-33.0, lng=-71.6),
                                  reporte("usgs", "japon", segundos=-900, lat=35.0, lng=139.0)])
    m = Motor(almacen, fuentes=[fuente], config=Config(region_guardado=(-57, -17, -80, -66)), reloj=reloj)
    m.paso()
    assert [r.id_fuente for r, _ in almacen.reportes()] == ["chile"]
    with pytest.raises(ValueError):
        Motor(almacen, fuentes=[], config=Config(region_guardado=(-17, -57, -80, -66)))


def test_region_guardado_por_defecto_guarda_todo(almacen, reloj):
    fuente = FuenteFalsa("usgs", [reporte("usgs", "japon", lat=35.0, lng=139.0)])
    Motor(almacen, fuentes=[fuente], config=Config(), reloj=reloj).paso()
    assert len(almacen.reportes()) == 1
    assert Config.desde_entorno({"SISMOS_REGION_GUARDADO": "-57,-17,-80,-66"}).region_guardado == (
        -57.0, -17.0, -80.0, -66.0)


# --- 6. Montaje dentro de otra app ------------------------------------------------------------------

def test_montada_en_otra_app_con_ciclo_de_vida(motor, fuente, reloj):
    sismos = app_de(motor, reloj, sse_duracion_max_s=0.3)
    fuente.reportes = [reporte(mag=5.8)]
    motor.paso()

    @asynccontextmanager
    async def lifespan(_anfitriona):
        async with ciclo_de_vida(sismos):
            yield

    anfitriona = FastAPI(lifespan=lifespan)
    anfitriona.mount("/sismos", sismos)
    with TestClient(anfitriona) as c:
        assert c.get("/sismos/salud").status_code == 200
        with c.stream("GET", "/sismos/stream", headers={**AUT, "Last-Event-ID": "a0"}) as r:
            texto = r.read().decode()
        assert "event: aviso" in texto and "id: a1.x0" in texto
        assert sismos.state.difusor._loop is not None     # el ciclo de vida corrió
    assert sismos.state.difusor._loop is None             # y se cerró con la anfitriona


def test_ciclo_de_vida_es_idempotente_y_cerrar_streams(motor, reloj):
    sismos = app_de(motor, reloj, sse_duracion_max_s=5)

    @asynccontextmanager
    async def lifespan(_anfitriona):
        async with ciclo_de_vida(sismos), ciclo_de_vida(sismos):   # doble: no arranca dos veces
            yield

    anfitriona = FastAPI(lifespan=lifespan)
    anfitriona.mount("/s", sismos)
    with TestClient(anfitriona) as c, c.stream("GET", "/s/stream", headers=AUT) as r:
        lineas = r.iter_lines()
        for linea in lineas:
            if linea.startswith("data:"):
                break                                  # llegó ``salud``
        cerrar_streams(sismos)
        resto = "\n".join(lineas)
    assert '"motivo":"apagado"' in resto
