"""Casos borde de las fuentes de alertas (revisión de código): seguridad XML,
fechas, CAP con varios <info>, fallos de red parciales, 304, filtros PTWC y
textos de SENAPRED. Sin red."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from test_fuentes_alertas import ClienteFalso

from sismos_cl.fuentes import cap, dmc, ptwc, senapred
from sismos_cl.fuentes.base import FuenteNoDisponible
from sismos_cl.modelos import EstadoAlerta

FIX = Path(__file__).parent / "fixtures" / "alertas"


def fx(nombre: str) -> bytes:
    return (FIX / nombre).read_bytes()


BOMBA = b'<!DOCTYPE a [<!ENTITY x "xxxxxxxx"><!ENTITY y "&x;&x;&x;&x;">]><alert>&y;</alert>'


# --------------------------------------------------------------------------- XML

def test_doctype_tras_relleno_se_rechaza():
    relleno = b"<?xml version='1.0'?>" + b"<!-- " + b" " * 8000 + b" -->"
    with pytest.raises(FuenteNoDisponible, match="DOCTYPE"):
        cap.leer_cap(relleno + BOMBA)


def test_doctype_en_utf16_se_rechaza():
    with pytest.raises(FuenteNoDisponible, match="DOCTYPE"):
        cap.leer_cap(('<?xml version="1.0" encoding="UTF-16"?>' + BOMBA.decode()).encode("utf-16"))


def test_xml_demasiado_grande():
    with pytest.raises(FuenteNoDisponible, match="grande"):
        cap.leer_cap(b"<alert>" + b" " * (cap.MAX_BYTES_XML + 1) + b"</alert>")


# --------------------------------------------------------------------------- fechas

def test_rfc822_utc_explicito_no_se_toma_como_hora_chilena():
    esperado = datetime(2026, 11, 22, 15, 38, 11, tzinfo=timezone.utc)
    assert cap.a_utc("Sun, 22 Nov 2026 15:38:11 -0000") == esperado
    assert cap.a_utc("Sun, 22 Nov 2026 15:38:11 GMT") == esperado
    assert cap.a_utc("Sun, 22 Nov 2026 15:38:11 UTC") == esperado
    # Sin zona o con abreviatura desconocida: hora de Chile (verano, UTC-3).
    assert cap.a_utc("Sun, 22 Nov 2026 15:38:11").hour == 18
    assert cap.a_utc("Sun, 22 Nov 2026 15:38:11 CLT").hour == 18


def test_solo_fecha_no_es_instante():
    assert cap.a_utc("2026-11-22") is None


def test_zona_por_omision_configurable():
    assert cap.a_utc("2026-07-01T12:00:00", timezone.utc).hour == 12


# --------------------------------------------------------------------------- CAP

CAP_VARIOS_INFO = b"""<alert xmlns="urn:oasis:names:tc:emergency:cap:1.2">
  <identifier>X-1</identifier><sender>s@ejemplo.invalid</sender><sent>2026-07-01T10:00:00-04:00</sent>
  <status>Actual</status><msgType>Update</msgType><scope>Public</scope>
  <references>ID-1, ID-2</references>
  <incidents>"incendio Los Alamos" 2026-77</incidents>
  <info><language>et</language><event>eesti</event><area><areaDesc>Tallinn</areaDesc></area></info>
  <info><language>es-CL</language><event>Alerta Roja</event><area><areaDesc>Zona A</areaDesc></area></info>
  <info><language>es-CL</language><event>Alerta Amarilla</event><area><areaDesc>Zona B</areaDesc></area></info>
</alert>"""


def test_varios_info_mismo_idioma_y_estonio_no_es_espanol():
    doc = cap.leer_cap(CAP_VARIOS_INFO)
    assert doc.info().evento == "Alerta Roja"           # "et"/"est" no coinciden con "es"
    assert [a.descripcion for a in doc.areas()] == ["Zona A", "Zona B"]
    a = cap.cap_a_alerta(doc, "x", senapred.TipoAlerta.EMERGENCIA)
    assert [x.descripcion for x in a.areas] == ["Zona A", "Zona B"]


def test_referencias_sin_triada_e_incidentes_entre_comillas():
    doc = cap.leer_cap(CAP_VARIOS_INFO)
    assert doc.referencias == ("ID-1", "ID-2")
    assert doc.incidentes == ("incendio Los Alamos", "2026-77")


def test_enlace_cap_con_charset_y_query():
    atom = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>e1</id><title>t</title>
      <updated>2026-07-01T10:00:00Z</updated><category term="Alerta"/>
      <link rel="alternate" href="https://ejemplo.invalid/pagina.html"/>
      <link rel="related" type="application/cap+xml; charset=utf-8" href="https://ejemplo.invalid/x?id=1"/>
      </entry>
      <entry><id>e2</id><title>t2</title><updated>2026-07-01T10:00:00Z</updated>
      <link rel="alternate" href="https://ejemplo.invalid/a_cap.xml?v=2"/></entry></feed>"""
    e1, e2 = cap.leer_feed(atom)
    assert e1.enlace_cap == "https://ejemplo.invalid/x?id=1"
    assert e1.categoria == "Alerta"
    assert e2.enlace_cap == "https://ejemplo.invalid/a_cap.xml?v=2"


# --------------------------------------------------------------------------- FuenteFeedCap

def _rss(*items: tuple[str, str]) -> bytes:
    ahora = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000")
    cuerpo = "".join(f"<item><title>{t}</title><link>{u}</link><guid>{u}</guid><pubDate>{ahora}</pubDate></item>"
                     for t, u in items)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>{cuerpo}</channel></rss>'.encode()


def _fuente_sintetica(rutas, **kw):
    return senapred.FuenteSenapred(cliente=ClienteFalso(rutas), url_feed="https://ejemplo.invalid/rss",
                                   ventana=timedelta(days=365 * 20), **kw)


def test_un_cap_caido_no_aborta_la_consulta_y_se_recupera_aunque_el_feed_de_304():
    rss = _rss(("a", "https://ejemplo.invalid/a.xml"), ("b", "https://ejemplo.invalid/b.xml"))
    rutas = {
        "https://ejemplo.invalid/rss": rss,
        "https://ejemplo.invalid/a.xml": [FuenteNoDisponible("timeout"), fx("senapred_cap_sintetico_roja.xml")],
        "https://ejemplo.invalid/b.xml": fx("senapred_cap_sintetico_cancela.xml"),
    }
    f = _fuente_sintetica(rutas)
    r1 = f.consultar()
    assert [a.identificador for a in r1.alertas] == ["SENAPRED-EJEMPLO-0002"]
    r2 = f.consultar()                                   # feed: 304; a.xml ahora responde
    assert {a.identificador for a in r2.alertas} == {"SENAPRED-EJEMPLO-0001", "SENAPRED-EJEMPLO-0002"}
    assert r2.sin_cambios is False                       # hubo una alerta nueva pese al 304
    r3 = f.consultar()
    assert r3.sin_cambios is True


def test_cap_ilegible_se_reintenta_despues():
    rss = _rss(("a", "https://ejemplo.invalid/a.xml"))
    rutas = {
        "https://ejemplo.invalid/rss": rss,
        "https://ejemplo.invalid/a.xml": [b"<html>mantenimiento</html>", fx("senapred_cap_sintetico_roja.xml")],
    }
    f = _fuente_sintetica(rutas)
    assert f.consultar().alertas == []
    f._cap.reintento_s = 0   # el modo CAP delega en FuenteSenapredCap
    assert len(f.consultar().alertas) == 1


def test_desde_naive_no_revienta():
    rss = _rss(("a", "https://ejemplo.invalid/a.xml"))
    f = _fuente_sintetica({"https://ejemplo.invalid/rss": rss,
                           "https://ejemplo.invalid/a.xml": fx("senapred_cap_sintetico_roja.xml")})
    f.consultar(desde=datetime(2026, 1, 1))


# --------------------------------------------------------------------------- PTWC

def test_nivel_ptwc_ignora_warning_center_y_negaciones():
    assert ptwc.nivel_ptwc("NWS PACIFIC TSUNAMI WARNING CENTER HONOLULU HI", "Tsunami Information") == "information"
    assert ptwc.nivel_ptwc("No tsunami warning, watch or advisory is in effect") == "information"
    assert ptwc.nivel_ptwc("...NO TSUNAMI THREAT FROM A NEARBY EARTHQUAKE...") == "information"
    assert ptwc.nivel_ptwc("Tsunami Warning") == "warning"


def test_id_canonico_y_ruta():
    url = "https://www.tsunami.gov/events/PHEB/2026/07/17/26198000/3/WEPA40/PHEBCAP.xml"
    assert ptwc.id_canonico(url) == "PHEB-3-26198000"
    r = ptwc.ruta_evento(url)
    assert ptwc.url_boletin(r, 2, "PHEBCAP.xml") == url.replace("/3/", "/2/")


def _atom(*entradas: tuple[str, int, str, tuple[float, float]]) -> bytes:
    """(evento, n, producto, (lat, lng)) -> Atom con el formato de tsunami.gov."""
    cuerpo = ""
    for evento, n, prod, (lat, lng) in entradas:
        base = f"https://www.tsunami.gov/events/PHEB/2026/05/25/{evento}/{n}/{prod}"
        cuerpo += f"""<entry><title>LUGAR</title><updated>2026-05-25T22:00:00Z</updated>
          <geo:lat>{lat}</geo:lat><geo:long>{lng}</geo:long>
          <summary type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml">Category: Threat</div></summary>
          <id>urn:uuid:{evento}-{n}</id>
          <link rel="related" title="CapXML document" href="{base}/PHEBCAP.xml" type="application/cap+xml"/>
          <link rel="alternate" title="Bulletin" href="{base}/{prod}.txt" type="application/xml"/></entry>"""
    return f"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:geo="http://www.w3.org/2003/01/geo/wgs84_pos#"><id>x</id><title>t</title>{cuerpo}</feed>""".encode()


def _url(evento: str, n: int, archivo: str, prod: str = "WEPA42") -> str:
    return f"https://www.tsunami.gov/events/PHEB/2026/05/25/{evento}/{n}/{prod}/{archivo}"


def test_ptwc_red_caida_en_recurso_secundario_degrada_y_reintenta():
    ev = "26145000"
    rutas = {
        ptwc.URL_FEED: _atom((ev, 1, "WEPA42", (-22.5, -69.0))),
        _url(ev, 1, "PHEBCAP.xml"): fx("ptwc_cap_wepa42_info_chile.xml"),
        "https://www.tsunami.gov/events/PHEB/2026/05/25/26145000/1/WEPA42/PHEB.json": [
            FuenteNoDisponible("timeout"), fx("ptwc_json_wepa40_amenaza_1.json")],
    }
    cliente = ClienteFalso(rutas)
    f = ptwc.FuentePtwc(cliente=cliente)
    (a,) = f.consultar().alertas               # sin zonas, pero no se pierde la entrada
    assert a.extra["zonas"] == []
    (a,) = f.consultar().alertas               # el JSON falló: no se memorizó, se reintenta
    assert a.extra["zonas"]
    n = len(cliente.pedidos)
    f.consultar()                              # ahora sí quedó memorizado
    assert [u for u, _ in cliente.pedidos[n:]] == [ptwc.URL_FEED]


def test_ptwc_cap_con_corte_de_red_usa_atom():
    ev = "26145000"
    rutas = {ptwc.URL_FEED: _atom((ev, 1, "WEPA42", (-22.5, -69.0))),
             _url(ev, 1, "PHEBCAP.xml"): FuenteNoDisponible("timeout"),
             _url(ev, 1, "WEPA42.txt"): FuenteNoDisponible("timeout")}
    (a,) = ptwc.FuentePtwc(cliente=ClienteFalso(rutas), solo_chile=True).consultar().alertas
    assert a.identificador == "PHEB-1-26145000"
    assert a.extra["epicentro"] == (-22.5, -69.0)      # de geo:lat/geo:long del Atom
    assert a.extra["afecta_chile"] is True


def test_ptwc_solo_chile_no_pierde_el_final_y_recupera_intermedios():
    ev = "26145000"
    rutas = {
        # Primera consulta: boletín 1 (Chile). Segunda: boletín 4, FINAL, epicentro "lejos".
        ptwc.URL_FEED: [_atom((ev, 1, "WEPA42", (-22.5, -69.0))), _atom((ev, 4, "WEPA42", (10.0, 150.0)))],
        _url(ev, 1, "PHEBCAP.xml"): fx("ptwc_cap_wepa42_info_chile.xml"),
        _url(ev, 4, "PHEBCAP.xml"): fx("ptwc_cap_wepa40_final_sin_info.xml"),
        _url(ev, 4, "WEPA42.txt"): fx("ptwc_boletin_wepa40_final.txt"),
    }
    cliente = ClienteFalso(rutas)
    f = ptwc.FuentePtwc(cliente=cliente, solo_chile=True)
    (a1,) = f.consultar().alertas
    assert a1.extra["afecta_chile"] is True
    r = f.consultar()
    finales = [a for a in r.alertas if a.estado is EstadoAlerta.CANCELADA]
    assert len(finales) == 1 and finales[0].extra["afecta_chile"] is True
    pedidos = [u for u, _ in cliente.pedidos]
    assert _url(ev, 2, "PHEBCAP.xml") in pedidos and _url(ev, 3, "PHEBCAP.xml") in pedidos


def test_ptwc_no_rellena_hacia_atras_un_evento_nuevo():
    ev = "26145000"
    cliente = ClienteFalso({ptwc.URL_FEED: _atom((ev, 4, "WEPA42", (-22.5, -69.0)))})
    ptwc.FuentePtwc(cliente=cliente).consultar()
    assert _url(ev, 3, "PHEBCAP.xml") not in [u for u, _ in cliente.pedidos]


# --------------------------------------------------------------------------- SENAPRED

def test_rebaja_de_nivel_no_es_cancelacion():
    t = "Se cancela Alerta Roja y se declara Alerta Amarilla para la comuna de Ercilla"
    assert not senapred.es_cancelacion(t)
    assert senapred.nivel_senapred(t) == "amarilla"
    assert senapred.es_cancelacion("Se cancela Alerta Roja para la comuna de Ercilla")


def test_regiones_sin_falsos_positivos_y_apostrofo_agudo():
    assert senapred.regiones_en("comuna de San Pedro de Atacama, Región de Antofagasta") == ("Antofagasta",)
    assert senapred.regiones_en("localidad de Villa O'Higgins, Región de Aysén") == ("Aysén",)
    assert senapred.regiones_en("Región de O´Higgins") == ("O'Higgins",)
    assert senapred.regiones_en("Región del Libertador General Bernardo O’Higgins") == ("O'Higgins",)


def test_comunas_cortan_en_region_con_tilde_y_mayusculas():
    assert senapred.comunas_en(
        "Se declara Alerta Roja para las comunas de Ercilla y Collipulli, Región de La Araucanía, por incendio"
    ) == ("Ercilla", "Collipulli")
    assert senapred.comunas_en("ALERTA ROJA PARA LAS COMUNAS DE ERCILLA Y COLLIPULLI.") == ("ERCILLA", "COLLIPULLI")


def test_area_sin_geocodigo_usa_texto():
    xml = fx("senapred_cap_sintetico_roja.xml").replace(
        b"<geocode><valueName>CUT_comuna</valueName><value>09203</value></geocode>", b"")
    (area,) = senapred.convertir_cap(cap.leer_cap(xml)).areas
    assert area.comunas == ("Ercilla", "Collipulli")
    assert area.regiones == ("La Araucanía",)


# --------------------------------------------------------------------------- DMC

def test_dmc_nivel_sin_entrada_usa_titular():
    xml = fx("dmc_cap_aviso.xml").replace(b"<headline>Viento", b"<headline>Alerta: Viento")
    assert dmc.convertir_cap(cap.leer_cap(xml)).nivel == "alerta"
