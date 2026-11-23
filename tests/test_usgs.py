"""Fuente USGS, sin red."""

import json
from datetime import timedelta, timezone

import pytest
from apoyo import AHORA, ClienteFalso, Reloj, leer_fixture, servidor_con_etag

from sismos_cl.fuentes import usgs
from sismos_cl.fuentes.base import FuenteNoDisponible
from sismos_cl.transporte import Respuesta

FEED = leer_fixture("usgs_2.5_day.geojson")


def test_parsea_el_feed_y_descarta_lo_invalido():
    reportes = usgs.parsear(json.loads(FEED))
    assert [r.id_fuente for r in reportes] == ["us6000u0rx", "us7000abcd"]
    r = reportes[0]
    assert (r.lat, r.lng, r.profundidad_km, r.magnitud) == (-21.1132, -68.68, 105.86, 4.7)
    assert r.hora.tzinfo == timezone.utc
    assert r.lugar == "45 km WNW of Ollagüe, Chile"
    assert r.revisado and not r.tsunami
    assert r.ids_alternos == ()
    assert r.actualizado is not None


def test_lee_ids_alternos_y_bandera_tsunami():
    grande = usgs.parsear(json.loads(FEED))[1]
    assert grande.tsunami is True
    assert grande.revisado is False
    assert grande.ids_alternos == ("at00sabcde", "pt26280000")


def test_feed_vacio():
    assert usgs.parsear({}) == []


def test_elige_el_feed_segun_desde():
    fuente = usgs.FuenteUSGS(ClienteFalso(), reloj=Reloj(AHORA))
    assert fuente.url_para(None).endswith("2.5_day.geojson")
    assert fuente.url_para(AHORA - timedelta(hours=5)).endswith("2.5_day.geojson")
    assert fuente.url_para(AHORA - timedelta(days=2)).endswith("2.5_week.geojson")
    assert fuente.url_para(AHORA - timedelta(days=10)).endswith("2.5_month.geojson")


def test_etag_y_304():
    url = usgs.url_feed("day")
    cliente = ClienteFalso({url: servidor_con_etag(FEED, '"abc"')})
    fuente = usgs.FuenteUSGS(cliente, reloj=Reloj(AHORA))
    assert len(fuente.consultar().reportes) == 2
    segunda = fuente.consultar()
    assert segunda.sin_cambios and len(segunda.reportes) == 2
    assert cliente.pedidos[1][1]["If-None-Match"] == '"abc"'


def test_last_modified_si_no_hay_etag():
    url = usgs.url_feed("day")
    cliente = ClienteFalso({url: Respuesta(200, FEED.encode(), {"last-modified": "Wed, 07 Oct 2026 15:00:00 GMT"})})
    fuente = usgs.FuenteUSGS(cliente, reloj=Reloj(AHORA))
    fuente.consultar()
    fuente.consultar()
    assert cliente.pedidos[1][1]["If-Modified-Since"] == "Wed, 07 Oct 2026 15:00:00 GMT"


@pytest.mark.parametrize("respuesta", [
    Respuesta(503),
    Respuesta(200, b"<html>no es json</html>"),
    Respuesta(200, b"[1, 2]"),
])
def test_respuestas_malas_son_fuente_no_disponible(respuesta):
    fuente = usgs.FuenteUSGS(ClienteFalso(por_defecto=respuesta), reloj=Reloj(AHORA))
    with pytest.raises(FuenteNoDisponible):
        fuente.consultar()


def test_status_deleted_marca_eliminado_y_ventana_del_feed():
    datos = json.loads(FEED)
    datos["features"][0]["properties"]["status"] = "deleted"
    assert usgs.parsear(datos)[0].eliminado is True
    url = usgs.url_feed("day")
    fuente = usgs.FuenteUSGS(ClienteFalso({url: Respuesta(200, FEED.encode())}), reloj=Reloj(AHORA))
    assert fuente.consultar().ventana_desde == AHORA - timedelta(days=1) + timedelta(minutes=10)
