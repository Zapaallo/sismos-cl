"""Fuente CSN, sin red: HTML de prueba y servidor simulado."""

import logging
from datetime import date, datetime, timedelta, timezone

import pytest
from apoyo import ClienteFalso, Reloj, leer_fixture, servidor_con_etag

from sismos_cl.fuentes import csn
from sismos_cl.fuentes.base import FuenteNoDisponible
from sismos_cl.transporte import Respuesta

HTML = leer_fixture("csn_catalogo.html")

TABLA_VACIA = """<table class="sismologia detalle"><tr><th>Fecha Local / Lugar</th><th>Fecha UTC</th>
<th>Latitud / Longitud</th><th>Profundidad</th><th>Magnitud</th></tr></table>"""

ENLACE = '<a href="/sismicidad/informes/2026/10/{id}.html">2026-10-07 14:26:52</a><br>{lugar}'


def fila(lugar_html, utc="2026-10-07 17:26:52", coords="-24.009<br> -67.303", prof="239 km", mag="3.2 Mlv"):
    return (f"<tr><td>{lugar_html}</td><td>{utc}</td><td>{coords}</td>"
            f'<td>{prof}</td><td class="magnitud">{mag}</td></tr>')


def con_filas(*filas):
    return TABLA_VACIA.replace("</table>", "".join(filas) + "</table>")


# --- Parseo ------------------------------------------------------------------

def test_lee_el_catalogo_real():
    reportes = csn.parsear(HTML)
    assert [r.id_fuente for r in reportes] == ["385737", "385730", "385728"]
    r = reportes[0]
    assert r.fuente == "csn"
    assert r.hora == datetime(2026, 10, 7, 17, 26, 52, tzinfo=timezone.utc)
    assert (r.lat, r.lng, r.profundidad_km) == (-24.009, -67.303, 239.0)
    assert (r.magnitud, r.tipo_magnitud) == (3.2, "Mlv")
    assert r.lugar == "76 km al SE de Socaire"
    assert r.url == "https://www.sismologia.cl/sismicidad/informes/2026/10/385737.html"


def test_atribucion_constante():
    assert csn.ATRIBUCION == "Centro Sismológico Nacional, Universidad de Chile"
    assert csn.FuenteCSN.atribucion == csn.ATRIBUCION


def test_dia_sin_sismos():
    assert csn.parsear(TABLA_VACIA) == []


def test_entidades_html_en_el_lugar():
    html = con_filas(fila(ENLACE.format(id="1", lugar="22 km al N de Ollag&uuml;e")))
    assert csn.parsear(html)[0].lugar == "22 km al N de Ollagüe"


@pytest.mark.parametrize("html", [
    "<html><body><p>Sitio en mantención</p></body></html>",
    HTML.replace("<th>Latitud / Longitud</th>", "<th>Coordenadas</th>"),
    HTML.replace("<th>Profundidad</th>", "<th>Profundidad</th><th>Intensidad</th>"),
    con_filas(fila(ENLACE.format(id="1", lugar="x"), utc="07/10/2026 17:26")),
])
def test_cambio_de_formato(html):
    with pytest.raises(csn.FormatoCambiado):
        csn.parsear(html)


def test_formato_cambiado_es_fuente_no_disponible():
    assert issubclass(csn.FormatoCambiado, FuenteNoDisponible)


@pytest.mark.parametrize("mala", [
    fila(ENLACE.format(id="2", lugar="Mal"), coords="sin datos"),
    fila(ENLACE.format(id="2", lugar="Mal"), coords="-240.0<br> -67.3"),
    fila("2026-10-07 14:26:52<br>Sin enlace"),
])
def test_una_fila_mala_se_salta(mala, caplog):
    html = con_filas(fila(ENLACE.format(id="1", lugar="Bien")), mala)
    with caplog.at_level(logging.WARNING, logger="sismos_cl.fuentes.csn"):
        assert [r.id_fuente for r in csn.parsear(html)] == ["1"]
    assert "fila ignorada" in caplog.text


# --- Consulta ----------------------------------------------------------------

def preparar(ahora, paginas):
    reloj = Reloj(ahora)
    cliente = ClienteFalso({url: servidor_con_etag(html) for url, html in paginas.items()},
                           por_defecto=Respuesta(403, b"<Error><Code>AccessDenied</Code></Error>"))
    return csn.FuenteCSN(cliente, reloj=reloj), cliente, reloj


def test_url_del_catalogo():
    assert csn.url_catalogo(date(2026, 10, 7)) == \
        "https://www.sismologia.cl/sismicidad/catalogo/2026/10/20261007.html"


def test_segunda_consulta_sin_cambios_usa_el_304():
    hoy = csn.url_catalogo(date(2026, 10, 7))
    fuente, cliente, _ = preparar(datetime(2026, 10, 7, 18, 0, tzinfo=timezone.utc), {hoy: HTML})
    primera = fuente.consultar()
    assert len(primera.reportes) == 3 and not primera.sin_cambios
    segunda = fuente.consultar()
    assert len(segunda.reportes) == 3 and segunda.sin_cambios
    assert cliente.pedidos[1][1].get("If-None-Match") == '"v1"'


def test_tras_la_medianoche_lee_tambien_el_dia_anterior():
    ayer = csn.url_catalogo(date(2026, 10, 7))
    hoy = csn.url_catalogo(date(2026, 10, 8))
    fuente, cliente, reloj = preparar(datetime(2026, 10, 8, 0, 10, tzinfo=timezone.utc), {ayer: HTML})
    # Hoy todavía no tiene catálogo (403): no es error a los 10 minutos.
    assert len(fuente.consultar().reportes) == 3
    assert [u for u, _ in cliente.pedidos] == [ayer, hoy]

    reloj.ahora = datetime(2026, 10, 8, 0, 40, tzinfo=timezone.utc)
    cliente.pedidos.clear()
    fuente.consultar()
    assert [u for u, _ in cliente.pedidos] == [hoy]
    assert not fuente._cache.tiene(ayer)


def test_ponerse_al_dia_lee_completos_los_dias_anteriores():
    """Tras un corte, ``desde`` hace leer todos los días desde entonces."""
    paginas = {csn.url_catalogo(date(2026, 10, d)): HTML for d in (5, 6, 7)}
    fuente, cliente, _ = preparar(datetime(2026, 10, 7, 12, 0, tzinfo=timezone.utc), paginas)
    desde = datetime(2026, 10, 5, 22, 0, tzinfo=timezone.utc)
    fuente.consultar(desde=desde)
    assert [u for u, _ in cliente.pedidos] == list(paginas)


def test_ponerse_al_dia_tiene_tope():
    fuente, _, _ = preparar(datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc), {})
    dias = fuente.dias(datetime(2026, 9, 1, tzinfo=timezone.utc))
    assert len(dias) == csn.MAX_DIAS_ATRAS + 1
    assert dias[-1] == date(2026, 10, 20)


def test_desde_de_hoy_no_agrega_dias():
    fuente, _, _ = preparar(datetime(2026, 10, 7, 12, 0, tzinfo=timezone.utc), {})
    assert fuente.dias(datetime(2026, 10, 7, 11, 0, tzinfo=timezone.utc)) == [date(2026, 10, 7)]


def test_catalogo_del_dia_que_no_aparece_en_horas_es_error():
    fuente, _, _ = preparar(datetime(2026, 10, 8, 7, 0, tzinfo=timezone.utc), {})
    with pytest.raises(csn.FormatoCambiado):
        fuente.consultar()


def test_error_del_servidor():
    fuente = csn.FuenteCSN(ClienteFalso(por_defecto=Respuesta(500)),
                           reloj=lambda: datetime(2026, 10, 7, 18, 0, tzinfo=timezone.utc))
    with pytest.raises(FuenteNoDisponible):
        fuente.consultar()


def test_un_dia_anterior_ausente_tras_un_corte_es_error():
    """Si falta un día ya cerrado, no se avanza: el motor reintenta."""
    hoy = csn.url_catalogo(date(2026, 10, 7))
    fuente, _, _ = preparar(datetime(2026, 10, 7, 12, 0, tzinfo=timezone.utc), {hoy: HTML})
    with pytest.raises(csn.FormatoCambiado):
        fuente.consultar(desde=datetime(2026, 10, 7, 12, 0, tzinfo=timezone.utc) - timedelta(days=1))


def test_ventana_completa_desde_el_primer_dia_leido():
    paginas = {csn.url_catalogo(date(2026, 10, d)): HTML for d in (6, 7)}
    fuente, _, _ = preparar(datetime(2026, 10, 7, 12, 0, tzinfo=timezone.utc), paginas)
    res = fuente.consultar(desde=datetime(2026, 10, 6, 20, 0, tzinfo=timezone.utc))
    assert res.ventana_desde == datetime(2026, 10, 6, tzinfo=timezone.utc)
