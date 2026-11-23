"""Pruebas de SHOA/SNAM (snamchile.cl) y del canal de Telegram de SENAPRED.

Sin red. Muestras reales del 23-nov-2026: ``snam_portada.html`` (recortada a
la tabla), ``snam_boletin_3540.html`` y ``telegram_senapred.html`` (solo los
mensajes). ``snam_portada_sintetica.html`` y
``telegram_senapred_sintetico.html`` son **sintéticas** y lo dicen.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from test_fuentes_alertas import ClienteFalso, fx

from sismos_cl.fuentes import senapred_telegram as tg
from sismos_cl.fuentes import shoa
from sismos_cl.fuentes.base import FuenteNoDisponible
from sismos_cl.modelos import EstadoAlerta, TipoAlerta

PORTADA = shoa.URL_PORTADA
TG = tg.URL_WEB.format(canal=tg.CANAL)


def reloj(*args):
    return lambda: datetime(*args, tzinfo=timezone.utc)


def bol(id_: int) -> str:
    return shoa.URL_BOLETIN.format(id=id_)


# --------------------------------------------------------------------------- SHOA: parseo

def test_leer_portada_real():
    filas = shoa.leer_portada(fx("snam_portada.html").decode("utf-8"))
    assert len(filas) == 10
    f = filas[0]
    # 22-11-2026 23:41 hora de Chile continental (verano, UTC-3) = 02:41 UTC del 23.
    assert f.hora_evento == datetime(2026, 11, 23, 2, 41, tzinfo=timezone.utc)
    assert f.hora_boletin == datetime(2026, 11, 23, 2, 51, tzinfo=timezone.utc)
    assert f.referencia == "595 KM AL E DE LUGANVILLE, VANUATU"
    assert f.estado == "INFORMATIVO PARA LAS COSTAS DE CHILE"
    assert [(b.id, b.numero) for b in f.boletines] == [(3540, 1)]
    assert (f.lat, f.lng, f.magnitud, f.fuente_sismica) == (-13.5, 172.3, 6.5, "PTWC")
    assert filas[1].fuente_sismica == "CSN" and filas[1].lng == -67.04


def test_leer_boletin_real():
    d = shoa.leer_boletin(fx("snam_boletin_3540.html").decode("utf-8"))
    assert d["estado"] == "INFORMATIVO" and d["numero"] == 1
    assert d["evaluacion"].startswith("LAS CARACTERISTICAS DEL SISMO NO REUNEN")
    assert d["evaluacion"].endswith("EN LAS COSTAS DE CHILE")
    assert d["hora_evento"] == datetime(2026, 11, 23, 2, 41, tzinfo=timezone.utc)
    assert (d["lat"], d["lng"], d["magnitud"], d["fuente"]) == (-13.5, 172.3, 6.5, "PTWC")
    assert d["referencia"] == "595 KM AL E DE LUGANVILLE, VANUATU"


@pytest.mark.parametrize(("texto", "nivel"), [
    ("INFORMATIVO PARA LAS COSTAS DE CHILE", "informativo"),
    ("PRECAUCIÓN PARA LAS COSTAS DE CHILE", "precaucion"),
    ("ALERTA DE TSUNAMI PARA LAS COSTAS DE ANTOFAGASTA", "alerta"),
    ("ALARMA DE TSUNAMI PARA MAULE\nPRECAUCIÓN PARA EL RESTO", "alarma"),     # gana la zona más alta
    ("PRECAUCIÓN PARA ARICA\nALERTA PARA TARAPACÁ", "alerta"),
    ("CANCELACIÓN DE PRECAUCIÓN PARA LAS COSTAS DE CHILE", "cancelacion"),
    ("CANCELACION DE ALARMA DE TSUNAMI", "cancelacion"),
    ("SE CANCELA LA ALARMA Y SE MANTIENE PRECAUCIÓN PARA BIOBÍO", "precaucion"),   # rebaja, no cierre
    ("", None),
    ("TEXTO DESCONOCIDO", None),
])
def test_nivel_snam(texto, nivel):
    assert shoa.nivel_snam(texto) == nivel


def test_estados_se_mantienen():
    assert shoa.ESTADOS == ("informativo", "precaucion", "alerta", "alarma", "cancelacion")


def test_hora_chile_en_invierno_y_verano():
    assert shoa.a_utc_chile("01-07-2026 12:00").hour == 16     # UTC-4
    assert shoa.a_utc_chile("15-01-2026 12:00").hour == 15     # UTC-3
    assert shoa.a_utc_chile("sin fecha") is None


# --------------------------------------------------------------------------- SHOA: fuente

def test_fuente_shoa_real_con_detalle_y_cache():
    cli = ClienteFalso({PORTADA: fx("snam_portada.html"), bol(3540): fx("snam_boletin_3540.html")})
    f = shoa.FuenteShoa(cliente=cli, reloj=reloj(2026, 11, 23, 12, 0))
    (a,) = f.consultar().alertas            # solo el de Vanuatu está dentro de 24 h
    assert a.fuente == "shoa" and a.identificador == "snam-3540"
    assert a.tipo is TipoAlerta.TSUNAMI and a.estado is EstadoAlerta.VIGENTE
    assert a.nivel == "informativo" and a.extra["amenaza"] is False
    assert a.extra["autoridad"] == "SHOA" and a.extra["numero_boletin"] == 1
    assert a.extra["magnitud"] == 6.5 and a.extra["epicentro"] == [-13.5, 172.3]
    assert a.areas[0].circulos == ((-13.5, 172.3, 0.0),)
    assert a.descripcion.startswith("LAS CARACTERISTICAS DEL SISMO")
    assert a.url == "https://www.snamchile.cl/boletin.php?idBol=3540"
    assert a.emitida == datetime(2026, 11, 23, 2, 51, tzinfo=timezone.utc)
    assert a.vigente_hasta == a.emitida + timedelta(hours=24)
    assert "N° 1" in a.titulo and "VANUATU" in a.titulo
    # Segunda consulta: el detalle no se vuelve a pedir y la alerta sale igual.
    (b,) = f.consultar().alertas
    assert b == a and b.extra == a.extra
    assert [u for u, _ in cli.pedidos].count(bol(3540)) == 1


def test_fuente_shoa_ventana_amplia_y_tope_de_detalles():
    cli = ClienteFalso({PORTADA: fx("snam_portada.html")})   # los detalles dan 404
    f = shoa.FuenteShoa(cliente=cli, ventana=timedelta(days=30), max_detalles=2,
                        reloj=reloj(2026, 11, 23, 12, 0))
    alertas = f.consultar().alertas
    assert len(alertas) == 10 and all(a.descripcion is None for a in alertas)
    assert sum(1 for u, _ in cli.pedidos if "boletin.php" in u) == 2
    # Detalle caído: se reintenta en la consulta siguiente (sin pasar el tope).
    f.consultar()
    assert sum(1 for u, _ in cli.pedidos if "boletin.php" in u) == 4


def test_fuente_shoa_sintetica_niveles_y_ciclo_de_vida():
    cli = ClienteFalso({PORTADA: fx("snam_portada_sintetica.html")})
    f = shoa.FuenteShoa(cliente=cli, leer_detalle=False, reloj=reloj(2026, 11, 23, 14, 0))
    por_id = {a.identificador: a for a in f.consultar().alertas}
    assert set(por_id) == {"snam-9010", "snam-9005", "snam-9001"}     # el del 1-nov queda fuera
    alarma, cancelada, alerta = por_id["snam-9010"], por_id["snam-9005"], por_id["snam-9001"]
    assert alarma.nivel == "alarma" and alarma.estado is EstadoAlerta.ACTUALIZACION
    assert alarma.extra["numero_boletin"] == 2 and alarma.extra["boletines"] == [9010, 9011]
    assert alarma.extra["estados_zona"] == ["ALARMA DE TSUNAMI PARA LAS COSTAS DE MAULE Y BIOBIO",
                                            "PRECAUCIÓN PARA EL RESTO DE LAS COSTAS DE CHILE"]
    assert alarma.url.endswith("idBol=9011") and alarma.extra["amenaza"] is True
    assert cancelada.nivel == "cancelacion" and cancelada.estado is EstadoAlerta.CANCELADA
    assert cancelada.extra["amenaza"] is False
    assert alerta.nivel == "alerta" and alerta.estado is EstadoAlerta.VIGENTE
    # 23-11-2026 02:00 de Chile = 05:00 UTC.
    assert alerta.extra["hora_evento"] == "2026-11-23T05:00:00+00:00"


def test_fuente_shoa_403_mensaje_claro():
    with pytest.raises(FuenteNoDisponible, match="solo responde desde Chile"):
        shoa.FuenteShoa(cliente=ClienteFalso({PORTADA: 403})).consultar()


def test_fuente_shoa_otros_errores():
    with pytest.raises(FuenteNoDisponible, match="503"):
        shoa.FuenteShoa(cliente=ClienteFalso({PORTADA: 503})).consultar()
    with pytest.raises(FuenteNoDisponible):
        shoa.FuenteShoa(cliente=ClienteFalso({PORTADA: FuenteNoDisponible("corte")})).consultar()


@pytest.mark.parametrize("cuerpo", [
    b"<html><body><h1>Sitio en mantenimiento</h1></body></html>",
    b"<html><body><table><tr><td>otra cosa</td></tr></table></body></html>",
    b"",
    b"\xff\xfe<<<<no es html",
])
def test_fuente_shoa_html_cambiado_da_error_claro(cuerpo):
    with pytest.raises(FuenteNoDisponible, match="tabla de boletines"):
        shoa.FuenteShoa(cliente=ClienteFalso({PORTADA: cuerpo})).consultar()


def test_fuente_shoa_tabla_con_filas_ilegibles():
    html = (b"<table><tr><th>Fecha Evento</th><th>Referencia</th><th>Fecha Hora Boletin</th>"
            b"<th>Estado</th><th>Ver Boletin</th></tr>"
            b"<tr><td>??</td><td>x</td><td>??</td><td>INFORMATIVO</td><td>1</td></tr></table>")
    with pytest.raises(FuenteNoDisponible, match="no se pudo leer"):
        shoa.FuenteShoa(cliente=ClienteFalso({PORTADA: html})).consultar()


def test_fuente_shoa_tabla_vacia_no_es_error():
    html = (b"<table><tr><th>Fecha Evento</th><th>Referencia</th><th>Fecha Hora Boletin</th>"
            b"<th>Estado</th><th>Ver Boletin</th><th>Mapa</th></tr></table>")
    assert shoa.FuenteShoa(cliente=ClienteFalso({PORTADA: html})).consultar().alertas == []


# --------------------------------------------------------------------------- Telegram: parseo

@pytest.mark.parametrize(("hashtag", "nombre"), [
    ("AltodelCarmen", "Alto del Carmen"),
    ("AltoDelCarmen", "Alto del Carmen"),
    ("MontePatria", "Monte Patria"),
    ("SanPedrodeAtacama", "San Pedro de Atacama"),
    ("IsladePascua", "Isla de Pascua"),
    ("VillaAlemana", "Villa Alemana"),
    ("PadreLasCasas", "Padre Las Casas"),
    ("Ovalle", "Ovalle"),
    ("Vicuña", "Vicuña"),
    ("SAE", "SAE"),
])
def test_legible(hashtag, nombre):
    assert tg.legible(hashtag) == nombre


def test_leer_pagina_real():
    mensajes = tg.leer_pagina(fx("telegram_senapred.html").decode("utf-8"))
    assert len(mensajes) == 20
    _post, hora, texto = next(m for m in mensajes if m[0] == "SenapredChile/1696")
    assert hora == datetime(2026, 11, 15, 0, 2, 1, tzinfo=timezone.utc)
    assert "se solicita EVACUAR sector La Ensenada" in texto and "#Ovalle" in texto
    assert "¡ATENCIÓN!" in texto and "<" not in texto


def test_filtra_posts_educativos_y_campanas():
    mensajes = tg.leer_pagina(fx("telegram_senapred.html").decode("utf-8"))
    ignorados = {p for p, h, t in mensajes if tg.convertir(p, h, t) is None}
    # Balance de la directora, 2 videos de pronóstico, #SENAPREDPreviene y #YoMePreparo.
    assert ignorados == {f"SenapredChile/{n}" for n in (1685, 1693, 1700, 1701, 1702, 1703)}


def test_convertir_evacuacion_real():
    mensajes = {p: (h, t) for p, h, t in tg.leer_pagina(fx("telegram_senapred.html").decode("utf-8"))}
    a = tg.convertir("SenapredChile/1696", *mensajes["SenapredChile/1696"])
    assert a.fuente == "senapred_telegram" and a.identificador == "SenapredChile/1696"
    assert a.url == "https://t.me/SenapredChile/1696"
    assert a.tipo is TipoAlerta.EVACUACION and a.estado is EstadoAlerta.VIGENTE
    assert a.nivel == "evacuar" and a.extra["severidad"] == 5
    assert a.extra["amenaza"] == "crecida" and a.extra["sae"] is True
    assert a.areas[0].comunas == ("Ovalle",) and a.areas[0].regiones == ("Coquimbo",)
    assert a.extra["autoridad"] == "SENAPRED" and a.extra["post"] == 1696
    assert a.vigente_hasta == a.emitida + timedelta(hours=12)
    assert a.titulo.startswith("SENAPRED: Por desborde del Río Grande")


def test_convertir_precaucion_real_con_hashtag_camelcase():
    mensajes = {p: (h, t) for p, h, t in tg.leer_pagina(fx("telegram_senapred.html").decode("utf-8"))}
    a = tg.convertir("SenapredChile/1694", *mensajes["SenapredChile/1694"])
    assert a.nivel == "precaucion" and a.extra["severidad"] == 1 and a.tipo is TipoAlerta.EMERGENCIA
    assert a.areas[0].comunas == ("Alto del Carmen",) and a.areas[0].regiones == ("Atacama",)
    # "riberas de los Ríos y El Tránsito" no es la Región de Los Ríos.
    b = tg.convertir("SenapredChile/1684", *mensajes["SenapredChile/1684"])
    assert b.areas[0].regiones == ("Atacama",) and b.areas[0].comunas == ("Alto del Carmen",)


@pytest.mark.parametrize(("texto", "accion", "amenaza"), [
    ("¡ATENCIÓN! Se solicita EVACUAR por incendio forestal", "evacuar", "incendio_forestal"),
    ("#SENAPREDInforma Se declara Alerta Amarilla para la comuna de Pucón por actividad del volcán Villarrica",
     "amarilla", "volcanica"),
    ("#SENAPREDInforma Se declara Alerta Temprana Preventiva para la Región de Ñuble por amenaza de incendio "
     "forestal", "temprana_preventiva", "incendio_forestal"),
    ("¡ATENCIÓN! EVITE transitar por la ruta por remoción en masa", "precaucion", "remocion_en_masa"),
    ("¡ATENCIÓN! Por tsunami EVACUAR el borde costero", "evacuar", "tsunami"),
    ("¡ATENCIÓN! EVITE el sector por emergencia química", "precaucion", "otra"),
])
def test_accion_y_amenaza(texto, accion, amenaza):
    assert tg.es_operativo(texto)
    assert tg.accion_de(texto) == accion and tg.amenaza_de(texto) == amenaza


def test_no_operativos():
    assert not tg.es_operativo("#YoMePreparo ¡Atención! Si te piden evacuar, hazlo.")
    assert not tg.es_operativo("Recuerda que ante un tsunami debes evacuar.")
    assert not tg.es_operativo("¡ATENCIÓN! Revisa nuestro nuevo video.")       # sin acción
    assert not tg.es_operativo("Se solicita evacuar.")                          # sin marca ni declaración


# --------------------------------------------------------------------------- Telegram: fuente

def test_fuente_telegram_real_solo_vigentes():
    cli = ClienteFalso({TG: fx("telegram_senapred.html")})
    # 12 h después del último operativo (1699, 15-nov 05:14 UTC) ya nada está vigente.
    f = tg.FuenteSenapredTelegram(cliente=cli, reloj=reloj(2026, 11, 15, 6, 0))
    ids = [a.identificador for a in f.consultar().alertas]
    assert ids == [f"SenapredChile/{n}" for n in (1695, 1696, 1697, 1698, 1699)]
    f.reloj = reloj(2026, 11, 23, 12, 0)
    assert f.consultar().alertas == []
    f = tg.FuenteSenapredTelegram(cliente=cli, vigencia=timedelta(days=30), reloj=reloj(2026, 11, 23, 12, 0))
    assert len(f.consultar().alertas) == 14


def test_fuente_telegram_sintetica_alerta_roja_incendio_y_cancelacion():
    cli = ClienteFalso({TG: fx("telegram_senapred_sintetico.html")})
    f = tg.FuenteSenapredTelegram(cliente=cli, reloj=reloj(2026, 11, 23, 21, 0))
    por_id = {a.identificador.rsplit("/", 1)[1]: a for a in f.consultar().alertas}
    assert set(por_id) == {"9001", "9002", "9004", "9005"}          # 9003 es educativo
    roja = por_id["9001"]
    assert roja.tipo is TipoAlerta.INCENDIO and roja.nivel == "roja" and roja.extra["severidad"] == 4
    assert roja.extra["amenaza"] == "incendio_forestal" and roja.extra["alerta_declarada"] == "roja"
    assert roja.areas[0].comunas == ("Quillón",) and roja.areas[0].regiones == ("Ñuble",)
    assert roja.extra["sae"] is False
    evac = por_id["9002"]
    assert evac.tipo is TipoAlerta.INCENDIO and evac.nivel == "evacuar" and evac.extra["sae"] is True
    tsunami = por_id["9004"]
    assert tsunami.tipo is TipoAlerta.TSUNAMI and tsunami.nivel == "evacuar"
    assert tsunami.areas[0].comunas == ("Isla de Pascua",) and tsunami.areas[0].regiones == ("Valparaíso",)
    cancela = por_id["9005"]
    assert cancela.estado is EstadoAlerta.CANCELADA and cancela.nivel == "cancelacion"
    # Cancela la Alerta Roja de Quillón, no la evacuación ni el tsunami.
    assert cancela.referencias == ("SenapredChile/9001",)


def test_fuente_telegram_errores():
    with pytest.raises(FuenteNoDisponible, match="429"):
        tg.FuenteSenapredTelegram(cliente=ClienteFalso({TG: 429})).consultar()
    with pytest.raises(FuenteNoDisponible, match="cambió la página"):
        tg.FuenteSenapredTelegram(cliente=ClienteFalso({TG: b"<html><body>Captcha</body></html>"})).consultar()
    vacia = b'<html><section class="tgme_channel_history"></section></html>'
    assert tg.FuenteSenapredTelegram(cliente=ClienteFalso({TG: vacia})).consultar().alertas == []


# --------------------------------------------------------------------------- en el almacén

def test_ciclo_de_vida_en_el_almacen(almacen):
    ahora = datetime(2026, 11, 23, 21, 0, tzinfo=timezone.utc)
    # SHOA: mismo identificador en cada consulta; sin cambios no hay fila nueva.
    f = shoa.FuenteShoa(cliente=ClienteFalso({PORTADA: fx("snam_portada_sintetica.html")}),
                        leer_detalle=False, reloj=lambda: ahora)
    alertas = f.consultar().alertas
    with almacen.sesion() as s:
        assert all(s.guardar_alerta(a, ahora) is not None for a in alertas)
        assert all(s.guardar_alerta(a, ahora) is None for a in f.consultar().alertas)
    # Telegram: la cancelación marca cancelada la Alerta Roja referenciada.
    t = tg.FuenteSenapredTelegram(cliente=ClienteFalso({TG: fx("telegram_senapred_sintetico.html")}),
                                  reloj=lambda: ahora)
    with almacen.sesion() as s:
        for a in t.consultar().alertas:
            s.guardar_alerta(a, ahora)
    vigentes = {a["identificador"] for a in almacen.alertas(solo_vigentes=True, ahora=ahora)}
    assert "SenapredChile/9001" not in vigentes and "SenapredChile/9002" in vigentes
    assert "snam-9010" in vigentes and "snam-9005" not in vigentes
    # Pasada la vigencia (12 h), los mensajes de Telegram dejan de estar vigentes.
    despues = {a["identificador"] for a in almacen.alertas(solo_vigentes=True, ahora=ahora + timedelta(hours=13))}
    assert not any(i.startswith("SenapredChile/") for i in despues)


# --------------------------------------------------------------------------- bordes (revisión)

@pytest.mark.parametrize(("texto", "nivel"), [
    ("SE CANCELA ALARMA Y ALERTA DE TSUNAMI", "cancelacion"),
    ("CANCELACION DE ALERTA Y ALARMA DE TSUNAMI", "cancelacion"),
    ("CANCELACIÓN PARA LAS COSTAS DE ARICA DEL ESTADO DE PRECAUCIÓN", "cancelacion"),
    ("ALARMA DE TSUNAMI CANCELADA", "cancelacion"),
    ("CANCELACIÓN DE ALARMA PARA MAULE, SE MANTIENE ALERTA PARA BIOBÍO", "alerta"),
    ("CANCELACIÓN DE ALARMA DE TSUNAMI PARA MAULE\nPRECAUCIÓN PARA EL RESTO", "precaucion"),
])
def test_nivel_snam_cancelaciones(texto, nivel):
    assert shoa.nivel_snam(texto) == nivel


_CABECERA_SNAM = ("<tr><th>Fecha Evento</th><th>Referencia</th><th>Fecha Hora Boletin</th>"
                  "<th>Estado</th><th>Ver Boletin</th><th>Mapa</th></tr>")


def test_modal_js_con_comillas_escapadas_y_args_extra():
    html_ = ("<table>" + _CABECERA_SNAM +
             "<tr><td>23-11-2026 10:00</td><td>X</td><td>23-11-2026 10:10</td><td>ALERTA</td>"
             "<td><a onclick='modalBol(7, \"ALERTA \\\"A\\\"\", 3)'>1</a></td>"
             "<td><a onclick=\"modalMapa(-33.1, -71.6, 'O\\'HIGGINS', 7.1, '23-11-2026', 'CSN')\">Ver</a></td>"
             "</tr></table>")
    (f,) = shoa.leer_portada(html_)
    assert f.boletines[0].id == 7 and f.boletines[0].estado == 'ALERTA "A"'
    assert (f.lat, f.lng, f.magnitud, f.fuente_sismica) == (-33.1, -71.6, 7.1, "CSN")


def test_portada_tablas_anidadas_y_ajenas():
    otra = "<table><tr><td>a</td><td>b</td><td>c</td><td>d</td><td>e</td></tr></table>"
    html_ = f"<table><tr><td><table>{_CABECERA_SNAM}</table></td></tr></table>{otra}"
    assert shoa.leer_portada(html_) == []      # la tabla de otra sección no son eventos


def test_grados_con_segundos_y_decimal():
    assert shoa._grados("13°30'36\"S") == -13.51
    assert shoa._grados("33.45 S") == -33.45
    assert shoa._grados("71.6 W") == -71.6
    assert shoa._grados("-33.45") == -33.45


def test_leer_boletin_campos_vacios_y_variantes():
    d = shoa.leer_boletin("<style>p{color:red}</style>ALERTA DE TSUNAMI PARA ARICA<br>PRECAUCION PARA EL RESTO"
                          "<br>BOLETIN: 002<br>EVALUACION: SE ESPERA TSUNAMI<br>SERVICIO HIDROGRAFICO"
                          "<br>HORA LOCAL: 22-11-2026 23:41 (23-11-2026 02:41 UTC)<br>FUENTE:<br>LATITUD: 1°S")
    assert d["estado"] == "ALERTA DE TSUNAMI PARA ARICA\nPRECAUCION PARA EL RESTO"
    assert d["fuente"] is None and d["lat"] == -1.0
    assert d["evaluacion"] == "SE ESPERA TSUNAMI"
    assert d["hora_evento"] == datetime(2026, 11, 23, 2, 41, tzinfo=timezone.utc)


def test_detalle_de_pagina_de_error_no_se_cachea():
    cli = ClienteFalso({PORTADA: fx("snam_portada.html"),
                        bol(3540): b"<html><h1>Mantenimiento</h1></html>"})
    f = shoa.FuenteShoa(cliente=cli, reloj=reloj(2026, 11, 23, 12, 0))
    (a,) = f.consultar().alertas
    assert a.descripcion is None and 3540 not in f._detalles


def test_hora_evento_del_boletin_tiene_prioridad():
    fila = shoa.leer_portada(fx("snam_portada.html").decode("utf-8"))[0]
    hora = datetime(2026, 11, 23, 2, 42, tzinfo=timezone.utc)
    a = shoa.construir_alerta(fila, {"hora_evento": hora})
    assert a.extra["hora_evento"] == hora.isoformat()


def test_clientes_por_omision_limitan_tamano():
    assert shoa.FuenteShoa().cliente.max_bytes <= 2 * 1024 * 1024
    assert tg.FuenteSenapredTelegram().cliente.max_bytes <= 2 * 1024 * 1024


@pytest.mark.parametrize(("hashtag", "nombre"), [
    ("RiodelCarmen", "Rio del Carmen"),
    ("SanPedrodelaPaz", "San Pedro de la Paz"),
    ("SanJuandelaCosta", "San Juan de la Costa"),
    ("CaletadelosBronces", "Caleta de los Bronces"),
    ("SanJosedeMaipo", "San Jose de Maipo"),
    ("CerroGrandeSur", "Cerro Grande Sur"),
    ("HijuelasCentro", "Hijuelas Centro"),
    ("VerdeAlto", "Verde Alto"),
    ("AlertaSAE", "Alerta SAE"),
    ("SENAPREDInforma", "SENAPRED Informa"),
])
def test_legible_bordes(hashtag, nombre):
    assert tg.legible(hashtag) == nombre


def test_legible_con_nombres_conocidos():
    # Punto de extensión: un listado de nombres decide los casos dudosos.
    assert tg.legible("PuebloCandelasNorte", conocidos={"pueblo candelas norte"}) == "Pueblo Candelas Norte"
    assert tg.legible("PuebloCandelasNorte") == "Pueblo Can de las Norte"


@pytest.mark.parametrize("texto", [
    "Se declara Alerta Roja comunal para la comuna de Quillón por incendio forestal",
    "Se declara Alerta Roja por incendio forestal para la comuna de Quillón",
])
def test_declaracion_con_palabras_intermedias(texto):
    assert tg.es_operativo(texto)


def test_simulacro_no_es_operativo():
    assert not tg.es_operativo("#SENAPREDInforma Mañana simulacro de evacuación por tsunami en Arica")
    assert tg.es_operativo("¡ATENCIÓN! Esto no es un simulacro: EVACUAR el borde costero por tsunami")


@pytest.mark.parametrize(("texto", "sae"), [
    ("¡ATENCIÓN! SAE: actividad normal", False),
    ("¡ATENCIÓN! No se activó mensajería SAE", False),
    ("Se activó el Sistema de Alerta de Emergencia (#SAE)", True),
    ("Se activó mensajería #SAE", True),
    ("Mensaje SAE enviado a la comuna", True),
])
def test_sae(texto, sae):
    assert tg.sae_activado(texto) is sae


@pytest.mark.parametrize(("texto", "amenaza"), [
    ("Alerta Preventiva por marejadas en el borde costero", "otra"),
    ("Crecida del estero en sector El Volcán", "crecida"),
    ("Alerta Amarilla por el volcán Láscar", "volcanica"),
    ("Erupción del volcán Villarrica", "volcanica"),
])
def test_amenaza_bordes(texto, amenaza):
    assert tg.amenaza_de(texto) == amenaza


def test_regiones_en_lista():
    assert set(tg.regiones_de("Alerta para las regiones de Coquimbo, Valparaíso y Metropolitana por sistema "
                              "frontal")) == {"Coquimbo", "Valparaíso", "Metropolitana"}
    assert set(tg.regiones_de("regiones de Tarapacá y Arica")) == {"Tarapacá", "Arica y Parinacota"}


def test_vias_de_evacuacion_no_es_orden():
    t = "#SENAPREDInforma Se declara Alerta Roja para la comuna de Quillón. Identifique vías de evacuación"
    assert tg.accion_de(t) == "roja"


H = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)


def test_cancelacion_de_evacuacion_sin_severidad():
    a = tg.convertir("SenapredChile/1", H, "#SENAPREDInforma Se cancela la evacuación en la comuna de Quillón")
    assert a.estado is EstadoAlerta.CANCELADA and a.extra["severidad"] == 0 and a.extra["accion"] is None


def test_cancela_alerta_roja_que_tambien_ordenaba_evacuar():
    roja = tg.convertir("SenapredChile/1", H, "#SENAPREDInforma Se declara Alerta Roja para la comuna de "
                        "Quillón por incendio forestal. Se solicita evacuar sector Los Robles")
    assert roja.extra["accion"] == "evacuar"
    c = tg.convertir("SenapredChile/2", H, "#SENAPREDInforma Se cancela Alerta Roja para la comuna de "
                     "Quillón por incendio forestal", anteriores=[roja])
    assert c.referencias == ("SenapredChile/1",)


def test_cancelacion_regional_enlaza_alertas_comunales():
    roja = tg.convertir("SenapredChile/1", H, "#SENAPREDInforma Se declara Alerta Roja para la comuna de "
                        "Quillón, Región de Ñuble, por incendio forestal")
    c = tg.convertir("SenapredChile/2", H, "#SENAPREDInforma Se cancelan las alertas por incendio forestal "
                     "en la Región de Ñuble", anteriores=[roja])
    assert c.estado is EstadoAlerta.CANCELADA and c.referencias == ("SenapredChile/1",)


def test_rebaja_de_nivel_es_actualizacion():
    roja = tg.convertir("SenapredChile/1", H, "#SENAPREDInforma Se declara Alerta Roja para la comuna de "
                        "Quillón por incendio forestal")
    b = tg.convertir("SenapredChile/2", H, "#SENAPREDInforma Se cancela Alerta Roja y se declara Alerta "
                     "Amarilla para la comuna de Quillón por incendio forestal", anteriores=[roja])
    assert b.estado is EstadoAlerta.ACTUALIZACION and b.nivel == "amarilla"
    assert b.referencias == ("SenapredChile/1",)


def _pagina(*posts: tuple[str, str]) -> bytes:
    cuerpo = "".join(
        f'<div class="tgme_widget_message_wrap"><div data-post="{p}" class="tgme_widget_message js-widget_message">'
        f'{t}<time datetime="2026-11-23T12:0{i}:00+00:00"></time></div></div>' for i, (p, t) in enumerate(posts))
    return f'<section class="tgme_channel_history">{cuerpo}</section>'.encode()


def _texto(t: str) -> str:
    return f'<div class="tgme_widget_message_text js-message_text" dir="auto">{t}</div>'


def test_leer_pagina_atributos_en_otro_orden_y_respuestas():
    txt = _texto("¡ATENCIÓN! EVACUAR")
    respuesta = ('<div class="tgme_widget_message_reply"><div class="tgme_widget_message_text '
                 'js-message_reply_text">¡ATENCIÓN! EVACUAR</div></div>')
    pagina = _pagina(("SenapredChile/1", txt), ("SenapredChile/2", respuesta), ("OtroCanal/3", txt)).decode()
    assert [p for p, _h, _t in tg.leer_pagina(pagina, canal="SenapredChile")] == ["SenapredChile/1"]


def test_leer_pagina_estructura_cambiada_es_error():
    with pytest.raises(FuenteNoDisponible):
        tg.leer_pagina('<div class="tgme_widget_message"><p>sin data-post</p></div>')


def test_cancelacion_posterior_marca_cancelada_la_original():
    pagina = _pagina(
        ("SenapredChile/1", _texto("#SENAPREDInforma Se declara Alerta Roja para la comuna de #Quillón "
                                   "por incendio forestal")),
        ("SenapredChile/2", _texto("#SENAPREDInforma Se cancela Alerta Roja para la comuna de #Quillón\n"
                                   "por incendio forestal")),
    )
    f = tg.FuenteSenapredTelegram(cliente=ClienteFalso({TG: pagina}), reloj=reloj(2026, 11, 23, 13, 0))
    por_id = {a.identificador: a for a in f.consultar().alertas}
    assert por_id["SenapredChile/2"].referencias == ("SenapredChile/1",)
    assert por_id["SenapredChile/1"].estado is EstadoAlerta.CANCELADA
