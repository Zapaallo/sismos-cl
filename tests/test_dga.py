"""Pruebas de la fuente DGA (estaciones en alerta de crecida), sin red.

Fixture en tests/fixtures/alertas/dga_alertas.json: respuesta real de la capa
ArcGIS de la DGA (29-nov-2026), recortada a unas pocas estaciones y con los
nombres de campo con prefijo de esquema, tal como llegan. Lleva dos lecturas
para 05410002-7 y 04703002-1 (para probar que se conserva la más reciente) y
una estación (05426003-2) cuya última lectura volvió al nivel 0.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import pytest

from sismos_cl.fuentes import dga
from sismos_cl.fuentes.base import FuenteNoDisponible
from sismos_cl.modelos import EstadoAlerta, TipoAlerta
from sismos_cl.transporte import Respuesta

FIX = Path(__file__).parent / "fixtures" / "alertas"


def fx(nombre: str) -> bytes:
    return (FIX / nombre).read_bytes()


FIXTURE = json.loads(fx("dga_alertas.json"))
FEATURES = FIXTURE["features"]
CAMPOS = FIXTURE["fields"]


def _oid(feature: dict) -> int:
    for clave, valor in feature["attributes"].items():
        if clave.endswith(".OBJECTID"):
            return int(valor)
    raise KeyError("sin OBJECTID")


class ClienteFalso:
    """Responde con una función url -> Respuesta y registra los pedidos."""

    def __init__(self, responder):
        self.responder = responder
        self.pedidos: list[tuple[str, dict]] = []

    def get(self, url, cabeceras=None):
        self.pedidos.append((url, dict(cabeceras or {})))
        return self.responder(url, dict(cabeceras or {}))


def servir(features: list[dict] = FEATURES, etag: str | None = None):
    """Responder que sirve la capa de la DGA desde el fixture: la consulta de
    ids devuelve los OBJECTID; una consulta por tramo, las features del rango."""
    cab = {"etag": etag} if etag else {}

    def responder(url, cabeceras):
        if etag and cabeceras.get("If-None-Match") == etag:
            return Respuesta(304, b"", {})
        consulta = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        if consulta.get("returnIdsOnly") == ["true"]:
            cuerpo = {"objectIdFieldName": "OBJECTID", "objectIds": [_oid(f) for f in features]}
        else:
            a, b = (int(x) for x in re.findall(r"\d+", consulta["where"][0]))
            dentro = [f for f in features if a <= _oid(f) <= b]
            cuerpo = {"fields": CAMPOS, "features": dentro}
        return Respuesta(200, json.dumps(cuerpo).encode(), cab)

    return responder


def _por_id(alertas) -> dict:
    return {a.identificador: a for a in alertas}


# --------------------------------------------------------------------------- parseo

def test_dga_parsear_niveles_dedup_y_area():
    alertas = _por_id(dga.parsear(FIXTURE))
    # Tres estaciones en alerta: las dos de nivel 0 (05426003-2 ya normalizada
    # y la sintética) no emiten.
    assert set(alertas) == {"dga-04302001-3", "dga-05410002-7", "dga-04703002-1"}

    azul = alertas["dga-04302001-3"]
    assert azul.fuente == "dga" and azul.tipo == TipoAlerta.METEOROLOGICA
    assert azul.estado == EstadoAlerta.VIGENTE and azul.nivel == "azul"
    assert azul.titulo == "Alerta azul de crecida — rio toro antes junta rio la laguna"
    assert azul.emitida == dga.local_a_utc(1795912200000)
    assert azul.extra["oficial"] is True and azul.extra["atribucion"] == dga.ATRIBUCION
    assert azul.extra["codbna"] == "04302001-3" and azul.extra["nivel_num"] == 1

    # Se queda con la lectura más reciente de cada estación (mayor mod_fechra).
    assert alertas["dga-05410002-7"].nivel == "amarilla"
    assert alertas["dga-05410002-7"].extra["valor"] == 2.35          # no 2.4
    assert alertas["dga-04703002-1"].nivel == "roja"
    assert alertas["dga-04703002-1"].extra["valor"] == 2.091         # no 2.112

    # Área: círculo en el punto + comuna/región resueltas desde las coordenadas.
    area = alertas["dga-04703002-1"].areas[0]
    assert area.comunas == ("Salamanca",) and area.regiones == ("Coquimbo",)
    lat, lng, radio = area.circulos[0]
    assert (round(lat, 4), round(lng, 4)) == (-31.9667, -70.5944) and radio == dga.RADIO_KM
    desc = alertas["dga-04703002-1"].descripcion
    assert "2.091" in desc and "umbral 1.7" in desc and "hora de Chile" in desc


def test_dga_desprefijar_y_sufijo():
    crudo = {"SITMOP_PROD.SDE.V_DGA_GIS_ALERTAS.mod_indale": 3,
             "SITMOP_PROD.SITMOP_DESA.TG_RED_HIDROMETEO.CODBNA": "x"}
    assert dga._desprefijar(crudo) == {"mod_indale": 3, "CODBNA": "x"}


def test_dga_momento_hora_chile():
    # 2026-11-29 00:30 hora de Chile (verano, UTC-3) = 03:30 UTC.
    assert dga.local_a_utc(1795912200000) == datetime(2026, 11, 29, 3, 30, tzinfo=timezone.utc)
    # En invierno Chile continental es UTC-4.
    julio = int((datetime(2026, 7, 2, 12, 0) - datetime(1970, 1, 1)).total_seconds() * 1000)
    assert dga.local_a_utc(julio).hour == 16
    # Épocas como texto y fecha ISO sin zona (se toma como hora de Chile).
    assert dga.momento("1795912200000") == datetime(2026, 11, 29, 3, 30, tzinfo=timezone.utc)
    assert dga.momento("2026-11-29T00:30:00") == datetime(2026, 11, 29, 3, 30, tzinfo=timezone.utc)
    assert dga.momento(None) is None and dga.momento("basura") is None


def test_dga_sin_estaciones_en_alerta_devuelve_vacio():
    solo_cero = [f for f in FEATURES if _oid(f) == 3900]   # la sintética, nivel 0
    assert dga.parsear({"fields": CAMPOS, "features": solo_cero}) == []


def test_dga_estructura_cambiada_o_ilegible():
    sin_campo = {"fields": [c for c in CAMPOS if not c["name"].endswith(".mod_indale")],
                 "features": FEATURES}
    with pytest.raises(FuenteNoDisponible, match="mod_indale"):
        dga.parsear(sin_campo)
    with pytest.raises(FuenteNoDisponible, match="error 400"):
        dga.parsear({"error": {"code": 400, "message": "Invalid query"}})
    with pytest.raises(FuenteNoDisponible):
        dga.parsear([])
    with pytest.raises(FuenteNoDisponible):
        dga.parsear({"nada": 1})
    # Una estación en alerta que no se puede leer (sin geometría) y es la única.
    rota = {"attributes": {"SITMOP_PROD.SDE.V_DGA_GIS_ALERTAS.mod_indale": 3,
                           "SITMOP_PROD.X.CODBNA": "99-9",
                           "SITMOP_PROD.X.mod_fechra": 1795912200000}, "geometry": {}}
    with pytest.raises(FuenteNoDisponible, match="ninguna estación"):
        dga.parsear({"features": [rota]})


# --------------------------------------------------------------------------- fuente

def test_dga_consultar_pide_ids_y_tramo():
    cliente = ClienteFalso(servir())
    r = dga.FuenteDga(cliente).consultar()
    assert len(r.alertas) == 3 and not r.sin_cambios
    # Una consulta de ids + una por tramo (todas las estaciones caben en una página).
    assert len(cliente.pedidos) == 2
    assert "returnIdsOnly=true" in cliente.pedidos[0][0]
    assert "OBJECTID" in urllib.parse.unquote(cliente.pedidos[1][0])


def test_dga_paginacion_y_dedup_entre_tramos(monkeypatch):
    # Página chica: los OBJECTID ordenados se parten en dos tramos, y las dos
    # lecturas de 05410002-7 (3450 y 3451) quedan en tramos distintos.
    monkeypatch.setattr(dga, "TAMANO_PAGINA", 4)
    cliente = ClienteFalso(servir())
    r = dga.FuenteDga(cliente).consultar()
    assert len(r.alertas) == 3                       # sin duplicar la estación partida
    # 1 consulta de ids + 2 tramos.
    assert len(cliente.pedidos) == 3
    # Aun partida entre tramos, gana la lectura más reciente.
    assert _por_id(r.alertas)["dga-05410002-7"].extra["valor"] == 2.35


def test_dga_cache_condicional():
    cliente = ClienteFalso(servir(etag="v1"))
    fuente = dga.FuenteDga(cliente)
    r1 = fuente.consultar()
    assert len(r1.alertas) == 3 and not r1.sin_cambios
    r2 = fuente.consultar()
    assert cliente.pedidos[-1][1].get("If-None-Match") == "v1"
    assert r2.sin_cambios and len(r2.alertas) == 3


def test_dga_errores_http_y_json():
    for respuesta in (Respuesta(503, b"caida"), Respuesta(200, b"<html>mantencion</html>")):
        cliente = ClienteFalso(lambda u, c, r=respuesta: r)
        with pytest.raises(FuenteNoDisponible):
            dga.FuenteDga(cliente).consultar()


# --------------------------------------------------------------------------- regresión

def test_dga_consultar_pagina_no_dict_es_no_disponible():
    """Un tramo que responde algo que no es un objeto con 'features' (lista,
    objeto raro) no debe devolver silencio ni reventar: FuenteNoDisponible."""
    def responder(url, cabeceras):
        consulta = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        if consulta.get("returnIdsOnly") == ["true"]:
            cuerpo = {"objectIds": [_oid(f) for f in FEATURES]}
            return Respuesta(200, json.dumps(cuerpo).encode())
        return Respuesta(200, b"[]")   # lista, no objeto
    with pytest.raises(FuenteNoDisponible, match="features"):
        dga.FuenteDga(ClienteFalso(responder)).consultar()


def test_dga_capa_vacia_objectids_null():
    """ArcGIS devuelve objectIds: null cuando no hay registros: 0 alertas, no error."""
    def responder(url, cabeceras):
        return Respuesta(200, json.dumps({"objectIdFieldName": "OBJECTID", "objectIds": None}).encode())
    r = dga.FuenteDga(ClienteFalso(responder)).consultar()
    assert r.alertas == []


def test_dga_objectids_no_numericos_es_no_disponible():
    def responder(url, cabeceras):
        return Respuesta(200, json.dumps({"objectIds": ["x", None]}).encode())
    with pytest.raises(FuenteNoDisponible, match="no numéricos"):
        dga.FuenteDga(ClienteFalso(responder)).consultar()


def test_dga_registro_malo_no_tumba_a_los_buenos():
    """Un feature con atributos no-dict o mod_fechra corrupto se salta; las
    demás estaciones en alerta siguen saliendo."""
    malos = [
        {"attributes": ["basura"], "geometry": {}},
        {"attributes": {"SITMOP.X.CODBNA": "88-8", "SITMOP.X.mod_indale": 2,
                        "SITMOP.X.mod_fechra": 1e20}, "geometry": {"x": -70, "y": -33}},
    ]
    alertas = dga.parsear({"fields": CAMPOS, "features": [*FEATURES, *malos]})
    assert {a.identificador for a in alertas} == {"dga-04302001-3", "dga-05410002-7", "dga-04703002-1"}


def test_dga_dedup_desempata_por_objectid_con_igual_fecha():
    """Dos lecturas de la misma estación con el mismo mod_fechra: gana el
    OBJECTID mayor (el más nuevo), no el orden en la lista."""
    base = {"SITMOP.X.CODBNA": "07001-1", "SITMOP.X.NOMBRERED": "rio x",
            "SITMOP.X.mod_fechra": 1795912200000, "SITMOP.X.mod_valor": 1.0, "SITMOP.X.mod_alerta": 2.0}
    geo = {"x": -71.0, "y": -34.0}
    viejo_alerta = {"attributes": {**base, "SITMOP.X.OBJECTID": 10, "SITMOP.X.mod_indale": 1}, "geometry": geo}
    nuevo_cero = {"attributes": {**base, "SITMOP.X.OBJECTID": 11, "SITMOP.X.mod_indale": 0}, "geometry": geo}
    # El OBJECTID 11 (nivel 0) es el más nuevo pese a ir primero en la lista.
    assert dga.parsear({"features": [nuevo_cero, viejo_alerta]}) == []
