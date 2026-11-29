"""Pruebas de las fuentes de alertas oficiales (PTWC, SENAPRED, DMC, SHOA).

Sin red: los fixtures en tests/fixtures/alertas son muestras públicas reales
(recortadas: sin firma XML, correos personales reemplazados), salvo los
``senapred_cap_sintetico_*`` que lo dicen en su nombre.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sismos_cl.fuentes import cap, dmc, ptwc, senapred, shoa
from sismos_cl.fuentes.base import FuenteNoDisponible
from sismos_cl.modelos import EstadoAlerta, TipoAlerta
from sismos_cl.transporte import Respuesta

FIX = Path(__file__).parent / "fixtures" / "alertas"


def fx(nombre: str) -> bytes:
    return (FIX / nombre).read_bytes()


class ClienteFalso:
    """Responde según un dict url -> valor. Registra pedidos.

    El valor puede ser bytes (200 con ETag), un código HTTP, una excepción
    (se lanza, como un corte de red) o una lista de esos (uno por pedido; el
    último se repite). Si el pedido trae ``If-None-Match`` igual al ETag,
    responde 304.
    """

    def __init__(self, rutas: dict):
        self.rutas = rutas
        self.pedidos: list[tuple[str, dict]] = []

    def get(self, url, cabeceras=None):
        cabeceras = dict(cabeceras or {})
        self.pedidos.append((url, cabeceras))
        valor = self.rutas.get(url, 404)
        if isinstance(valor, list):
            valor = valor.pop(0) if len(valor) > 1 else valor[0]
        if isinstance(valor, BaseException):
            raise valor
        if isinstance(valor, int):
            return Respuesta(valor, b"", {})
        etag = f'"{hash(valor) & 0xFFFF:x}"'
        if cabeceras.get("If-None-Match") == etag:
            return Respuesta(304, b"", {"etag": etag})
        return Respuesta(200, valor, {"etag": etag})


# --------------------------------------------------------------------------- cap.py

def test_a_utc_con_zona_y_sin_zona():
    assert cap.a_utc("2026-11-21T15:04:37-00:00") == datetime(2026, 11, 21, 15, 4, 37, tzinfo=timezone.utc)
    assert cap.a_utc("2026-11-22T15:43:06-03:00") == datetime(2026, 11, 22, 18, 43, 6, tzinfo=timezone.utc)
    assert cap.a_utc("Sun, 22 Nov 2026 15:38:11 -0300").hour == 18
    # Sin zona: hora de Chile. En julio (invierno) Chile continental es UTC-4,
    # en enero (verano) UTC-3: lo resuelve zoneinfo, no un desfase fijo.
    assert cap.a_utc("2026-07-01T12:00:00").hour == 16
    assert cap.a_utc("2026-01-15T12:00:00").hour == 15
    assert cap.a_utc("") is None
    assert cap.a_utc("no es fecha") is None


def test_rechaza_doctype():
    with pytest.raises(FuenteNoDisponible):
        cap.leer_cap(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><alert/>')


def test_no_es_cap():
    with pytest.raises(FuenteNoDisponible):
        cap.leer_cap(b"<html><body>mantenimiento</body></html>")


def test_leer_cap_ptwc_info():
    doc = cap.leer_cap(fx("ptwc_cap_weca42_info.xml"))
    assert doc.identificador == "PHEB-1-26325053"
    assert doc.tipo_mensaje == "Alert"
    info = doc.info()
    assert info.evento == "Tsunami Information"
    assert info.parametros["EventPreliminaryMagnitude"] == "4.8"
    assert info.areas[0].circulos == ((18.608, -68.78, 0.0),)
    assert any(u.endswith("PHEB.json") for _d, u in info.recursos)


def test_leer_cap_referencias():
    doc = cap.leer_cap(fx("ptwc_cap_wepa40_amenaza_3.xml"))
    assert doc.tipo_mensaje == "Update"
    assert doc.referencias == ("PHEB-1-26198000", "PHEB-2-26198000")


def test_leer_cap_11_con_prefijo():
    doc = cap.leer_cap(fx("senapred_alert_hub_cap_ejemplo.xml"))
    assert doc.estado == "Test"
    assert doc.info().evento == "flood"


def test_leer_feed_atom_ptwc():
    (e,) = cap.leer_feed(fx("ptwc_atom_weca42_info.xml"))
    assert e.enlace_cap.endswith("/WECA42/PHEBCAP.xml")
    assert e.publicada == datetime(2026, 11, 21, 15, 4, 37, tzinfo=timezone.utc)
    assert "Category: Information" in e.resumen


def test_leer_feed_rss_dmc():
    entradas = cap.leer_feed(fx("dmc_rss.xml"))
    assert len(entradas) == 3
    assert entradas[0].enlace_cap.endswith("_cap.xml")
    assert entradas[0].categoria == "Aviso"
    assert entradas[0].publicada == datetime(2026, 11, 22, 18, 38, 11, tzinfo=timezone.utc)


def test_poligono_lng_lat():
    doc = cap.leer_cap(fx("dmc_cap_aviso.xml"))
    pol = doc.info().areas[0].poligonos[0]
    lng, lat = pol[0]
    assert lat == pytest.approx(-52.371637) and lng == pytest.approx(-72.545638)


# --------------------------------------------------------------------------- PTWC

def test_nivel_ptwc():
    assert ptwc.nivel_ptwc("Tsunami Information") == "information"
    assert ptwc.nivel_ptwc("Tsunami Potential Threat") == "threat"
    assert ptwc.nivel_ptwc("Tsunami 0.3-1 meters") == "threat"
    assert ptwc.nivel_ptwc("Tsunami Warning") == "warning"
    assert ptwc.nivel_ptwc("Tsunami Advisory") == "advisory"
    assert ptwc.nivel_ptwc("Tsunami Watch") == "watch"
    assert ptwc.nivel_ptwc(None, "") is None


def test_producto_y_final():
    assert ptwc.producto_de_url("https://www.tsunami.gov/events/PHEB/2026/07/17/26198000/1/WEPA40/x") == "WEPA40"
    assert ptwc.es_final("...PTWC FINAL TSUNAMI THREAT MESSAGE...")
    assert not ptwc.es_final("PTWC TSUNAMI THREAT MESSAGE")


def test_zonas_json():
    zonas = ptwc.zonas_desde_json(fx("ptwc_json_wepa40_amenaza_1.json"))
    assert ("Mexico", "Potential Threat") in zonas and ("Guatemala", "Potential Threat") in zonas
    assert ptwc.zonas_desde_json(b"{roto") == []
    assert ptwc.titular_json(fx("ptwc_json_wepa40_amenaza_1.json")) == "...PTWC TSUNAMI THREAT MESSAGE..."


def _entrada(producto: str, n: int, evento: str = "26198000", fecha: str = "2026/07/17") -> cap.EntradaFeed:
    base = f"https://www.tsunami.gov/events/PHEB/{fecha}/{evento}/{n}/{producto}"
    return cap.EntradaFeed(
        id=f"urn:uuid:{evento}-{n}", titulo="LUGAR", enlace_cap=f"{base}/PHEBCAP.xml",
        enlaces=(cap.Enlace("related", "CapXML document", "application/cap+xml", f"{base}/PHEBCAP.xml"),
                 cap.Enlace("alternate", "Bulletin", "application/xml", f"{base}/{producto}.txt")),
        publicada=datetime(2026, 7, 17, 15, tzinfo=timezone.utc), categoria=None, resumen=None,
    )


def test_construir_alerta_amenaza():
    doc = cap.leer_cap(fx("ptwc_cap_wepa40_amenaza_1.xml"))
    zonas = ptwc.zonas_desde_json(fx("ptwc_json_wepa40_amenaza_1.json"))
    a = ptwc.construir_alerta(_entrada("WEPA40", 1), doc, zonas)
    assert a.fuente == "ptwc" and a.tipo is TipoAlerta.TSUNAMI
    assert a.estado is EstadoAlerta.VIGENTE
    assert a.nivel == "threat"
    assert a.identificador == "PHEB-1-26198000"
    assert a.emitida == datetime(2026, 7, 17, 14, 55, 22, tzinfo=timezone.utc)
    assert a.extra["producto"] == "WEPA40"
    assert a.extra["epicentro"] == (14.445, -93.047)
    assert {r for ar in a.areas for r in ar.regiones} == {"Mexico", "Guatemala"}
    assert "CHIAPAS" in a.titulo
    assert not ptwc.afecta_chile(a)


def test_construir_alerta_actualizacion():
    doc = cap.leer_cap(fx("ptwc_cap_wepa40_amenaza_3.xml"))
    a = ptwc.construir_alerta(_entrada("WEPA40", 3), doc)
    assert a.estado is EstadoAlerta.ACTUALIZACION
    assert a.referencias == ("PHEB-1-26198000", "PHEB-2-26198000")
    assert a.nivel == "threat"


def test_construir_alerta_final_sin_info():
    doc = cap.leer_cap(fx("ptwc_cap_wepa40_final_sin_info.xml"))
    boletin = fx("ptwc_boletin_wepa40_final.txt").decode()
    a = ptwc.construir_alerta(_entrada("WEPA40", 5, "24001001", "2024/01/01"), doc, boletin=boletin)
    assert a.estado is EstadoAlerta.CANCELADA
    assert a.extra["final"] is True
    assert a.nivel == "cancelacion"
    assert len(a.referencias) == 4


def test_info_chile_afecta_chile():
    doc = cap.leer_cap(fx("ptwc_cap_wepa42_info_chile.xml"))
    a = ptwc.construir_alerta(_entrada("WEPA42", 1, "26145000", "2026/05/25"), doc)
    assert a.nivel == "information"
    assert ptwc.afecta_chile(a)


def test_fuente_ptwc_filtra_caribe_y_usa_cache():
    atom = fx("ptwc_atom_weca42_info.xml")
    url_cap = "https://www.tsunami.gov/events/PHEB/2026/11/21/26325053/1/WECA42/PHEBCAP.xml"
    cliente = ClienteFalso({ptwc.URL_FEED: atom, url_cap: fx("ptwc_cap_weca42_info.xml")})
    f = ptwc.FuentePtwc(cliente=cliente)
    assert f.consultar().alertas == []          # WECA42 (Caribe) se filtra por omisión
    todas = ptwc.FuentePtwc(cliente=cliente, productos=None).consultar()
    (a,) = todas.alertas
    assert a.nivel == "information" and a.extra["producto"] == "WECA42"
    assert a.extra["afecta_chile"] is False
    # Segunda consulta: el CAP ya procesado no se vuelve a pedir; se manda If-None-Match.
    f2 = ptwc.FuentePtwc(cliente=cliente, productos=None)
    f2.consultar()
    n = len(cliente.pedidos)
    r = f2.consultar()
    nuevos = cliente.pedidos[n:]
    assert [u for u, _ in nuevos] == [ptwc.URL_FEED]
    assert "If-None-Match" in nuevos[0][1]
    assert r.sin_cambios is True and len(r.alertas) == 1   # 304: mismas alertas, sin novedades


def test_fuente_ptwc_cap_caido_usa_atom():
    cliente = ClienteFalso({ptwc.URL_FEED: fx("ptwc_atom_weca42_info.xml")})   # CAP y boletín: 404
    (a,) = ptwc.FuentePtwc(cliente=cliente, productos=None).consultar().alertas
    # Mismo identificador que tendría el CAP, para no romper la cadena de references.
    assert a.identificador == "PHEB-1-26325053"
    assert a.nivel == "information"
    assert a.extra["sin_cap"] is True


def test_fuente_ptwc_feed_caido():
    with pytest.raises(FuenteNoDisponible):
        ptwc.FuentePtwc(cliente=ClienteFalso({ptwc.URL_FEED: 503})).consultar()


# --------------------------------------------------------------------------- SENAPRED

def test_nivel_y_tipo_senapred():
    assert senapred.nivel_senapred("Se declara ALERTA ROJA para la comuna") == "roja"
    assert senapred.nivel_senapred("Alerta Amarilla por evento meteorológico") == "amarilla"
    assert senapred.nivel_senapred("Alerta Temprana Preventiva para la Región") == "temprana_preventiva"
    assert senapred.nivel_senapred("Comunicado") is None
    assert senapred.tipo_senapred("Evacuación preventiva del borde costero") is TipoAlerta.EVACUACION
    assert senapred.tipo_senapred("Precaución por tsunami") is TipoAlerta.TSUNAMI
    assert senapred.tipo_senapred("Incendio forestal") is TipoAlerta.EMERGENCIA


def test_regiones_y_comunas():
    assert senapred.regiones_en("Región de La Araucanía y Región del Biobío") == ("Biobío", "La Araucanía")
    assert senapred.regiones_en("Región de Ñuble") == ("Ñuble",)
    assert senapred.regiones_en("Región Metropolitana") == ("Metropolitana",)
    assert senapred.regiones_en("Calle Santiago 123") == ()
    assert senapred.comunas_en("Alerta Roja para las comunas de Ercilla, Collipulli y Angol por incendio") == (
        "Ercilla", "Collipulli", "Angol")


def test_convertir_cap_senapred_roja():
    doc = cap.leer_cap(fx("senapred_cap_sintetico_roja.xml"))
    a = senapred.convertir_cap(doc)
    assert a.fuente == "senapred"
    assert a.nivel == "roja"
    # Solo cuentan evento, titular y descripción; "Evacúe" va en la instrucción.
    assert a.tipo is TipoAlerta.EMERGENCIA
    assert a.estado is EstadoAlerta.VIGENTE
    assert a.emitida == datetime(2026, 2, 3, 19, 45, tzinfo=timezone.utc)
    assert a.vigente_hasta == datetime(2026, 2, 4, 19, 45, tzinfo=timezone.utc)
    (area,) = a.areas
    assert area.regiones == ("La Araucanía",)
    assert area.comunas == ("09203",)   # el geocódigo tiene prioridad sobre el texto


def test_convertir_cap_senapred_cancela():
    doc = cap.leer_cap(fx("senapred_cap_sintetico_cancela.xml"))
    a = senapred.convertir_cap(doc)
    assert a.estado is EstadoAlerta.CANCELADA
    assert a.tipo is TipoAlerta.TSUNAMI
    assert a.referencias == ("SENAPRED-EJEMPLO-0001",)
    assert a.emitida == datetime(2026, 7, 5, 14, 0, tzinfo=timezone.utc)
    assert set(a.areas[0].regiones) == {"Valparaíso", "Biobío"}


def test_fuente_senapred_ignora_contenido_de_ejemplo_del_alert_hub():
    rss = fx("senapred_alert_hub_rss.xml")
    url_cap = "https://cap-sources.s3.amazonaws.com/cl-senapred-es/2015-04-03-13-07-14.xml"
    cliente = ClienteFalso({senapred.URL_ALERT_HUB: rss, url_cap: fx("senapred_alert_hub_cap_ejemplo.xml")})
    f = senapred.FuenteSenapred(cliente=cliente, url_feed=senapred.URL_ALERT_HUB)
    assert f.consultar().alertas == []
    assert [u for u, _ in cliente.pedidos] == [senapred.URL_ALERT_HUB]   # entradas viejas: ni se piden
    # Aunque se amplíe la ventana, el CAP de ejemplo (status Test, remitente ajeno) se descarta.
    f = senapred.FuenteSenapred(cliente=cliente, url_feed=senapred.URL_ALERT_HUB, ventana=timedelta(days=365 * 20))
    assert f.consultar().alertas == []
    f = senapred.FuenteSenapred(cliente=cliente, url_feed=senapred.URL_ALERT_HUB, ventana=timedelta(days=365 * 20),
                                incluir_pruebas=True)
    assert f.consultar().alertas == []   # remitente no es SENAPRED


def test_fuente_senapred_acepta_cap_propio():
    ahora = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000")
    rss = f"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
      <item><title>Alerta Roja</title><link>https://ejemplo.invalid/a.xml</link>
      <guid>g1</guid><pubDate>{ahora}</pubDate></item></channel></rss>""".encode()
    cliente = ClienteFalso({"https://ejemplo.invalid/rss": rss,
                            "https://ejemplo.invalid/a.xml": fx("senapred_cap_sintetico_roja.xml")})
    f = senapred.FuenteSenapred(cliente=cliente, url_feed="https://ejemplo.invalid/rss",
                                ventana=timedelta(days=365 * 20))
    (a,) = f.consultar().alertas
    assert a.nivel == "roja"
    # Con la ventana por omisión (3 días) el CAP, enviado en febrero, se descarta
    # aunque el feed lo publique con fecha de hoy.
    f = senapred.FuenteSenapred(cliente=cliente, url_feed="https://ejemplo.invalid/rss")
    assert f.consultar().alertas == []


# --------------------------------------------------------------------------- DMC

def test_fuente_dmc():
    rss = fx("dmc_rss.xml")
    entradas = cap.leer_feed(rss)
    rutas: dict[str, bytes | int] = {dmc.URL_FEED: rss}
    rutas[entradas[0].enlace_cap] = fx("dmc_cap_aviso.xml")
    f = dmc.FuenteDmc(cliente=ClienteFalso(rutas), ventana=timedelta(days=365 * 20))
    (a,) = f.consultar().alertas            # los otros dos CAP dan 404 y se omiten
    assert a.fuente == "dmc" and a.nivel == "aviso" and a.tipo is TipoAlerta.METEOROLOGICA
    assert a.areas[0].regiones == ("Magallanes",)
    assert a.extra["categoria"] == "meteorologica"
    assert a.emitida == datetime(2026, 11, 22, 18, 43, 6, tzinfo=timezone.utc)


# --------------------------------------------------------------------------- SHOA

def test_shoa_sin_portada_no_disponible():
    # Detalle de SHOA/SNAM en test_fuentes_alertas_chile.py.
    with pytest.raises(FuenteNoDisponible, match="snamchile"):
        shoa.FuenteShoa(cliente=ClienteFalso({})).consultar()


@pytest.mark.parametrize("texto", [
    "#SENAPREDInforma Se cancelan las Alertas Rojas para la comuna de Ercilla",
    "SENAPRED canceló Alerta Roja para la comuna de Ercilla",
    "Se dejan sin efecto las alertas para la comuna de Ercilla",
    "Se dejó sin efecto la Alerta Roja",
    "Alertas canceladas en la comuna de Ercilla",
])
def test_cancelacion_variantes(texto):
    assert senapred.es_cancelacion(texto)


def test_no_es_cancelacion_futura():
    assert not senapred.es_cancelacion("Rige hasta que se cancele la alerta")


def test_comunas_cortan_en_salto_de_linea_y_clausula():
    assert senapred.comunas_en("en la comuna de Quillón\nSENAPRED activó") == ("Quillón",)
    assert senapred.comunas_en("en la comuna de Ovalle, se solicita evacuar") == ("Ovalle",)
    assert senapred.comunas_en("comunas de Ercilla, Collipulli y Angol, Región de La Araucanía") == (
        "Ercilla", "Collipulli", "Angol")
