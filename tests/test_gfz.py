"""Fuente GFZ GEOFON, sin red.

Fixture con datos de GEOFON, GFZ Helmholtz Centre for Geosciences (CC BY 4.0).
"""

import json
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from apoyo import ClienteFalso, leer_fixture

from sismos_cl.fuentes import gfz
from sismos_cl.fuentes.base import FuenteNoDisponible
from sismos_cl.transporte import Respuesta

LISTA = leer_fixture("gfz_geojson_chile.json")


def test_parsea_la_lista_y_filtra_region():
    reportes = gfz.parsear(json.loads(LISTA))
    # El cuarto evento del fixture es de Perú (-10.9): fuera de la región.
    assert [r.id_fuente for r in reportes] == ["gfz2026wvks", "gfz2026wubu", "gfz2026wtyg"]
    r = reportes[0]
    assert r.fuente == "gfz" and r.autoridad == "GFZ"
    assert r.hora == datetime(2026, 11, 21, 19, 3, 4, 70000, tzinfo=timezone.utc)
    assert (r.lat, r.lng, r.profundidad_km, r.magnitud, r.tipo_magnitud) == (-23.1, -66.57, 207.0, 5.0, "Mw")
    assert r.url == "https://geofon.gfz.de/eqinfo/event.php?id=gfz2026wvks"


@pytest.mark.parametrize(("status", "revisado"), [
    ("C:confirmed", True),
    ("M:manually revised", True),
    ("A:automatic. Disclaimer: Unless revised by a geophysicist, ...", False),
    (None, False),
])
def test_estado_a_revisado(status, revisado):
    datos = json.loads(LISTA)
    datos["features"][0]["properties"]["status"] = status
    assert gfz.parsear(datos)[0].revisado is revisado


def test_automatico_real_fuera_de_region():
    datos = json.loads(LISTA)
    automatico = gfz.parsear(datos, region=None)[3]
    assert automatico.revisado is False


def test_magnitud_minima_y_registros_malos():
    datos = json.loads(LISTA)
    datos["features"][1]["geometry"] = None
    assert [r.id_fuente for r in gfz.parsear(datos, magnitud_min=4.5)] == ["gfz2026wvks"]


def test_url_con_bbox_y_magnitud():
    q = parse_qs(urlparse(gfz.FuenteGFZ(ClienteFalso()).url()).query)
    assert q["fmt"] == ["geojson"] and q["magmin"] == ["4.0"]
    assert (q["latmin"], q["latmax"], q["lonmin"], q["lonmax"]) == (["-57.0"], ["-17.0"], ["-80.0"], ["-66.0"])


def test_intervalo_respeta_el_limite_de_geofon():
    assert gfz.FuenteGFZ.intervalo_s >= 60


def test_consulta():
    fuente = gfz.FuenteGFZ(None)
    fuente.cliente = ClienteFalso({fuente.url(): Respuesta(200, LISTA.encode())})
    assert len(fuente.consultar().reportes) == 3


@pytest.mark.parametrize("respuesta", [Respuesta(503), Respuesta(200, b"<html>"), Respuesta(200, b"{}")])
def test_respuestas_malas(respuesta):
    with pytest.raises(FuenteNoDisponible):
        gfz.FuenteGFZ(ClienteFalso(por_defecto=respuesta)).consultar()
