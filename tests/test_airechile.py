"""Pruebas de la fuente Aire Chile (episodios críticos de contaminación), sin red.

Fixture en tests/fixtures/alertas/airechile_comunas.json: respuesta real de la
API (día de invierno 22-jun-2021, con valores reales), recortada a unas pocas
zonas que cubren alerta/preemergencia/emergencia, bueno, regular y una sin
declaración (""), más una zona sintética ("Zona Costera", con url relativa) que
no resuelve a ninguna región.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from sismos_cl.fuentes import airechile
from sismos_cl.fuentes.base import FuenteNoDisponible
from sismos_cl.modelos import EstadoAlerta, TipoAlerta
from sismos_cl.transporte import Respuesta

FIX = Path(__file__).parent / "fixtures" / "alertas"
CRUDO = (FIX / "airechile_comunas.json").read_bytes()
FIXTURE = json.loads(CRUDO)

def RELOJ_FIJO():
    return datetime(2026, 1, 1, tzinfo=timezone.utc)


class ClienteFalso:
    """Responde con una función url -> Respuesta y registra los pedidos."""

    def __init__(self, responder):
        self.responder = responder
        self.pedidos: list[tuple[str, dict]] = []

    def get(self, url, cabeceras=None):
        self.pedidos.append((url, dict(cabeceras or {})))
        return self.responder(url, dict(cabeceras or {}))


def servir(cuerpo: bytes = CRUDO, etag: str | None = None):
    cab = {"etag": etag} if etag else {}

    def responder(url, cabeceras):
        if etag and cabeceras.get("If-None-Match") == etag:
            return Respuesta(304, b"", {})
        return Respuesta(200, cuerpo, cab)

    return responder


def _por_id(alertas) -> dict:
    return {a.identificador: a for a in alertas}


# --------------------------------------------------------------------------- parseo

def test_airechile_solo_emite_sobre_el_umbral():
    """Solo alerta/preemergencia/emergencia; bueno, regular y "" se descartan."""
    alertas = _por_id(airechile.parsear(FIXTURE, RELOJ_FIJO))
    assert set(alertas) == {
        "airechile-region-metropolitana-2021-06-22",
        "airechile-valle-central-de-ohiggins-2021-06-22",
        "airechile-curico-2021-06-22",
        "airechile-coyhaique-2021-06-22",
        "airechile-zona-costera-sintetica-2021-06-22",
    }


def test_airechile_mapeo_de_una_alerta():
    a = _por_id(airechile.parsear(FIXTURE, RELOJ_FIJO))["airechile-coyhaique-2021-06-22"]
    assert a.fuente == "airechile" and a.tipo == TipoAlerta.METEOROLOGICA
    assert a.estado == EstadoAlerta.VIGENTE and a.nivel == "emergencia"
    assert a.titulo == "Emergencia ambiental — Coyhaique"
    # 22-jun-2021 00:00 en Chile (invierno, UTC-4) = 04:00 UTC.
    assert a.emitida == datetime(2021, 6, 22, 4, 0, tzinfo=timezone.utc)
    assert a.extra["oficial"] is True and a.extra["atribucion"] == airechile.ATRIBUCION
    assert a.extra["condicion"] == "emergencia" and a.extra["fecha"] == "2021-06-22"
    assert "emergencia" in a.descripcion and "Coyhaique" in a.descripcion


def test_airechile_niveles():
    alertas = _por_id(airechile.parsear(FIXTURE, RELOJ_FIJO))
    assert alertas["airechile-valle-central-de-ohiggins-2021-06-22"].nivel == "alerta"
    assert alertas["airechile-curico-2021-06-22"].nivel == "preemergencia"
    assert alertas["airechile-coyhaique-2021-06-22"].nivel == "emergencia"


def test_airechile_area_resuelve_region_de_comuna_conocida():
    alertas = _por_id(airechile.parsear(FIXTURE, RELOJ_FIJO))
    area = alertas["airechile-coyhaique-2021-06-22"].areas[0]
    assert area.comunas == ("Coyhaique",) and area.regiones == ("Aysén",)
    # Etiqueta que ya nombra la región ("Región Metropolitana") y la del extra.
    assert alertas["airechile-region-metropolitana-2021-06-22"].areas[0].regiones == ("Metropolitana",)
    assert alertas["airechile-valle-central-de-ohiggins-2021-06-22"].areas[0].regiones == ("O'Higgins",)
    # Comuna homónima.
    assert alertas["airechile-curico-2021-06-22"].areas[0].regiones == ("Maule",)


def test_airechile_zona_sin_region_igual_emite():
    """Una etiqueta de zona que no resuelve a región emite con regiones vacías,
    y su url relativa se completa con el sitio."""
    a = _por_id(airechile.parsear(FIXTURE, RELOJ_FIJO))["airechile-zona-costera-sintetica-2021-06-22"]
    assert a.areas[0].comunas == ("Zona Costera",) and a.areas[0].regiones == ()
    assert a.extra["region"] is None
    assert a.url == "https://airechile.mma.gob.cl/comunas/zona-costera"


def test_airechile_parsear_fecha():
    assert airechile.parsear_fecha("22 de junio, 2021").isoformat() == "2021-06-22"
    assert airechile.parsear_fecha("1 de enero 2026").isoformat() == "2026-01-01"
    assert airechile.parsear_fecha("29 de noviembre, 2026").isoformat() == "2026-11-29"
    assert airechile.parsear_fecha("") is None
    assert airechile.parsear_fecha("ayer") is None
    assert airechile.parsear_fecha("31 de febrero, 2021") is None   # fecha imposible


def test_airechile_fecha_ilegible_usa_reloj():
    datos = {"data": {"fecha": "cuando sea", "comunas": [
        {"comuna": "Coyhaique", "condicion": "alerta", "extra": "", "url": ""}]}}
    a = airechile.parsear(datos, RELOJ_FIJO)[0]
    assert a.emitida == RELOJ_FIJO()
    assert a.identificador == "airechile-coyhaique-2025-12-31"   # fecha local del reloj (UTC-3 en verano)


def test_airechile_dia_sin_episodios_no_es_error():
    """Fuera de temporada todas las condiciones vienen vacías: 0 alertas, no error."""
    datos = {"data": {"fecha": "29 de noviembre, 2026", "comunas": [
        {"comuna": "Santiago", "condicion": "", "extra": "", "url": ""},
        {"comuna": "Temuco", "condicion": "bueno", "extra": "", "url": ""}]}}
    assert airechile.parsear(datos, RELOJ_FIJO) == []


def test_airechile_entrada_mala_se_salta():
    """Una entrada que no es objeto o sin comuna se ignora; las demás salen."""
    datos = {"data": {"fecha": "22 de junio, 2021", "comunas": [
        "basura",
        {"condicion": "alerta", "extra": "", "url": ""},            # sin comuna
        {"comuna": "Coyhaique", "condicion": "alerta", "extra": "", "url": ""}]}}
    alertas = airechile.parsear(datos, RELOJ_FIJO)
    assert [a.extra["zona"] for a in alertas] == ["Coyhaique"]


def test_airechile_estructura_cambiada_o_ilegible():
    with pytest.raises(FuenteNoDisponible):
        airechile.parsear([], RELOJ_FIJO)                          # no es objeto
    with pytest.raises(FuenteNoDisponible, match="data"):
        airechile.parsear({"nada": 1}, RELOJ_FIJO)                 # sin 'data'
    with pytest.raises(FuenteNoDisponible, match="comunas"):
        airechile.parsear({"data": {"fecha": "hoy"}}, RELOJ_FIJO)  # sin 'comunas'


# --------------------------------------------------------------------------- fuente

def test_airechile_consultar():
    cliente = ClienteFalso(servir())
    r = airechile.FuenteAireChile(cliente, reloj=RELOJ_FIJO).consultar()
    assert len(r.alertas) == 5 and not r.sin_cambios
    assert len(cliente.pedidos) == 1 and cliente.pedidos[0][0] == airechile.URL_API


def test_airechile_cache_condicional():
    cliente = ClienteFalso(servir(etag="v1"))
    fuente = airechile.FuenteAireChile(cliente, reloj=RELOJ_FIJO)
    r1 = fuente.consultar()
    assert len(r1.alertas) == 5 and not r1.sin_cambios
    r2 = fuente.consultar()
    assert cliente.pedidos[-1][1].get("If-None-Match") == "v1"
    assert r2.sin_cambios and len(r2.alertas) == 5


def test_airechile_errores_http_y_json():
    for respuesta in (Respuesta(503, b"caida"), Respuesta(200, b"<html>mantencion</html>")):
        cliente = ClienteFalso(lambda u, c, r=respuesta: r)
        with pytest.raises(FuenteNoDisponible):
            airechile.FuenteAireChile(cliente, reloj=RELOJ_FIJO).consultar()


# --------------------------------------------------------------------------- regresión

def test_airechile_condicion_no_texto_no_revienta():
    datos = {"data": {"fecha": "22 de junio, 2021", "comunas": [
        {"comuna": "Coyhaique", "condicion": 1},
        {"comuna": "Curicó", "condicion": "alerta", "extra": "", "url": ""}]}}
    alertas = airechile.parsear(datos, RELOJ_FIJO)
    assert [a.extra["zona"] for a in alertas] == ["Curicó"]   # el int se salta, no crashea


def test_airechile_id_no_colisiona_con_zonas_homonimas():
    datos = {"data": {"fecha": "22 de junio, 2021", "comunas": [
        {"comuna": "Valle Central", "extra": "de O'Higgins", "condicion": "alerta", "url": "/comunas/rancagua"},
        {"comuna": "Valle Central", "extra": "de Curicó", "condicion": "preemergencia", "url": "/comunas/curico"}]}}
    ids = {a.identificador for a in airechile.parsear(datos, RELOJ_FIJO)}
    assert len(ids) == 2
    assert ids == {"airechile-valle-central-de-ohiggins-2021-06-22",
                   "airechile-valle-central-de-curico-2021-06-22"}


def test_airechile_region_de_comuna_homonima_de_otra_region():
    # "Los Lagos" es comuna de Los Ríos; "O'Higgins" es comuna de Aysén: manda
    # la comuna real, no la región homónima.
    assert airechile.region_de("Los Lagos", "") == "Los Ríos"
    assert airechile.region_de("O'Higgins", "") == "Aysén"
    # Una etiqueta que nombra la región sigue resolviendo por nombre.
    assert airechile.region_de("Región Metropolitana", "") == "Metropolitana"


def test_airechile_comunas_basura_es_no_disponible():
    datos = {"data": {"fecha": "22 de junio, 2021", "comunas": [
        "basura", {"zona": "Coyhaique", "estado": "emergencia"}]}}
    with pytest.raises(FuenteNoDisponible, match="estructura"):
        airechile.parsear(datos, RELOJ_FIJO)


def test_airechile_comuna_no_texto_se_salta_y_es_no_disponible():
    datos = {"data": {"fecha": "22 de junio, 2021", "comunas": [
        {"comuna": {"nombre": "Coyhaique"}, "condicion": "emergencia"}]}}
    with pytest.raises(FuenteNoDisponible):
        airechile.parsear(datos, RELOJ_FIJO)
