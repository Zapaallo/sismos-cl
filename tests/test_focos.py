"""Focos satelitales (FIRMS) confirmados por incendios oficiales (CONAF)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from apoyo import AHORA, SANTIAGO, FuenteFalsa, Reloj

from sismos_cl import focos
from sismos_cl.config import Config
from sismos_cl.fuentes import conaf, firms
from sismos_cl.motor import Motor
from sismos_cl.relevancia import con_relevancia

INICIO = AHORA - timedelta(hours=2)          # inicio oficial del incendio
LAT, LNG = -33.50, -70.70                    # cerca de Santiago (punto de interés)


def foco(hora: datetime, lat: float = LAT, lng: float = LNG, n: int = 1):
    grupo = [firms.Foco(lat=lat + i * 0.001, lng=lng, hora=hora, sensor="VIIRS", satelite="N20",
                        confianza="nominal", frp_mw=5.0, dia=True) for i in range(n)]
    return firms.grupo_a_alerta(grupo, timedelta(hours=24))


def incendio(id_conaf: int = 77, lat: float = LAT + 0.01, lng: float = LNG, superficie: float = 3.0,
             estado: str = "En combate", inicio: datetime = INICIO):
    local = inicio.astimezone(conaf.ZONA_CHILE).replace(tzinfo=timezone.utc)
    return conaf.a_alerta({
        "id": id_conaf, "nombre": "Prueba", "estado": estado, "sup_total": superficie,
        "f_inicio": int(local.timestamp() * 1000), "lat": lat, "lon": lng,
        "comuna": "Pudahuel", "region": "Metropolitana", "provincia": "Santiago",
    })


def armar(almacen, reloj, **config):
    f_firms, f_conaf = FuenteFalsa("firms"), FuenteFalsa("conaf")
    m = Motor(almacen, fuentes=[f_firms, f_conaf], puntos=[SANTIAGO], config=Config(**config), reloj=reloj)
    return m, f_firms, f_conaf


def por_id(almacen) -> dict[str, dict]:
    return {a["identificador"]: a for a in almacen.alertas(limite=1000)}


def test_foco_antes_que_el_incendio_se_enlaza(almacen):
    reloj = Reloj()
    m, f_firms, f_conaf = armar(almacen, reloj)
    a_foco = foco(INICIO - timedelta(hours=3))
    f_firms.alertas = [a_foco]
    m.paso()
    assert por_id(almacen)[a_foco.identificador]["extra"]["estado_foco"] == "preliminar"

    f_conaf.alertas = [incendio()]
    reloj.avanzar(minutes=10)
    r = m.paso()
    filas = por_id(almacen)
    inc, fc = filas["conaf-77"], filas[a_foco.identificador]
    assert inc["extra"]["focos_satelitales"] == {
        "ids": [a_foco.identificador], "cantidad": 1,
        "primera_deteccion": (INICIO - timedelta(hours=3)).isoformat(), "fuente": "firms"}
    assert fc["extra"]["confirmado_por"]["identificador"] == "conaf-77"
    assert fc["extra"]["confirmado_por"]["fuente"] == "conaf"
    assert fc["extra"]["estado_foco"] == "confirmado"
    assert fc["extra"]["confirmado"] is True
    assert fc["fuente"] == "firms"
    # Cada alerta sale una sola vez, en su última versión.
    ids = [a["identificador"] for a in r.alertas]
    assert sorted(ids) == sorted({"conaf-77", a_foco.identificador})


def test_foco_despues_del_incendio_se_enlaza(almacen):
    reloj = Reloj()
    m, f_firms, f_conaf = armar(almacen, reloj)
    f_conaf.alertas = [incendio()]
    m.paso()
    assert "focos_satelitales" not in por_id(almacen)["conaf-77"]["extra"]

    a_foco = foco(INICIO + timedelta(hours=1))
    f_firms.alertas = [a_foco]
    reloj.avanzar(minutes=10)
    m.paso()
    filas = por_id(almacen)
    assert filas["conaf-77"]["extra"]["focos_satelitales"]["ids"] == [a_foco.identificador]
    assert filas[a_foco.identificador]["extra"]["confirmado_por"]["identificador"] == "conaf-77"


def test_idempotente_y_el_enlace_sobrevive_a_reemisiones(almacen):
    reloj = Reloj()
    m, f_firms, f_conaf = armar(almacen, reloj)
    a_foco = foco(INICIO - timedelta(hours=1))
    f_firms.alertas = [a_foco]
    f_conaf.alertas = [incendio()]
    m.paso()
    antes = por_id(almacen)

    # Las fuentes reemiten lo mismo (sin los campos del enlace): nada cambia.
    for _ in range(3):
        reloj.avanzar(minutes=15)
        assert m.paso().alertas == []
    assert por_id(almacen) == antes

    # El foco crece (otra pasada) y el incendio cambia de superficie: el enlace sigue.
    crecido = firms.grupo_a_alerta(
        [firms.Foco(LAT, LNG, INICIO - timedelta(hours=1), "VIIRS", "N20", "nominal", 5.0, True),
         firms.Foco(LAT, LNG + 0.002, INICIO + timedelta(hours=1), "VIIRS", "N21", "alta", 9.0, True)],
        timedelta(hours=24))
    assert crecido.identificador == a_foco.identificador
    f_firms.alertas = [crecido]
    f_conaf.alertas = [incendio(superficie=40.0)]
    reloj.avanzar(minutes=15)
    m.paso()
    filas = por_id(almacen)
    assert filas[a_foco.identificador]["extra"]["n_pasadas"] == 2
    assert filas[a_foco.identificador]["extra"]["confirmado_por"]["identificador"] == "conaf-77"
    assert filas["conaf-77"]["extra"]["superficie_ha"] == 40.0
    assert filas["conaf-77"]["extra"]["focos_satelitales"]["cantidad"] == 1

    # El foco caduca (deja de venir): el enlace no se pierde.
    f_firms.alertas = []
    f_conaf.alertas = [incendio(superficie=40.0, estado="Extinguido")]
    reloj.avanzar(days=2)
    m.paso()
    filas = por_id(almacen)
    assert filas["conaf-77"]["extra"]["focos_satelitales"]["ids"] == [a_foco.identificador]
    assert filas[a_foco.identificador]["extra"]["confirmado_por"]["identificador"] == "conaf-77"


def test_no_enlaza_fuera_de_distancia(almacen):
    reloj = Reloj()
    m, f_firms, f_conaf = armar(almacen, reloj)
    lejos = foco(INICIO, lat=LAT - 0.1)            # ~11 km al sur
    f_firms.alertas = [lejos]
    f_conaf.alertas = [incendio()]
    m.paso()
    filas = por_id(almacen)
    assert "focos_satelitales" not in filas["conaf-77"]["extra"]
    assert "confirmado_por" not in filas[lejos.identificador]["extra"]
    assert filas[lejos.identificador]["extra"]["estado_foco"] == "preliminar"


def test_no_enlaza_fuera_de_ventana(almacen):
    reloj = Reloj()
    m, f_firms, f_conaf = armar(almacen, reloj)
    viejo = foco(INICIO - timedelta(hours=30))      # última detección 30 h antes del inicio
    tardio = foco(INICIO + timedelta(hours=7), lng=LNG + 0.001)   # 7 h después
    f_firms.alertas = [viejo, tardio]
    f_conaf.alertas = [incendio()]
    m.paso()
    filas = por_id(almacen)
    assert "focos_satelitales" not in filas["conaf-77"]["extra"]
    assert "confirmado_por" not in filas[viejo.identificador]["extra"]
    assert "confirmado_por" not in filas[tardio.identificador]["extra"]


def test_ventana_y_distancia_configurables(almacen):
    reloj = Reloj()
    m, f_firms, f_conaf = armar(almacen, reloj, focos_distancia_km=15, focos_ventana_despues_h=8)
    f_conaf.alertas = [incendio()]
    m.paso()
    lejos_tardio = foco(INICIO + timedelta(hours=7), lat=LAT - 0.1)
    f_firms.alertas = [lejos_tardio]
    reloj.avanzar(minutes=10)
    m.paso()
    assert por_id(almacen)["conaf-77"]["extra"]["focos_satelitales"]["cantidad"] == 1


def test_varios_focos_un_incendio_y_el_mas_cercano_gana(almacen):
    reloj = Reloj()
    m, f_firms, f_conaf = armar(almacen, reloj)
    f1 = foco(INICIO - timedelta(hours=5))
    f2 = foco(INICIO + timedelta(hours=2), lng=LNG + 0.02)   # ~1.9 km al este, otro grupo
    f_firms.alertas = [f1, f2]
    f_conaf.alertas = [incendio(), incendio(id_conaf=78, lat=LAT + 0.2)]   # el 78 a ~21 km
    m.paso()
    filas = por_id(almacen)
    resumen = filas["conaf-77"]["extra"]["focos_satelitales"]
    assert resumen["cantidad"] == 2
    assert resumen["ids"] == sorted([f1.identificador, f2.identificador])
    assert resumen["primera_deteccion"] == (INICIO - timedelta(hours=5)).isoformat()
    assert "focos_satelitales" not in filas["conaf-78"]["extra"]


def test_grupo_unido_hereda_el_enlace(almacen):
    reloj = Reloj()
    m, f_firms, f_conaf = armar(almacen, reloj)
    a = foco(INICIO - timedelta(hours=1))
    f_conaf.alertas = [incendio()]
    f_firms.alertas = [a]
    m.paso()
    # Un grupo nuevo, más antiguo, absorbe al primero (referencias).
    unido = firms.grupo_a_alerta(
        [firms.Foco(LAT - 0.03, LNG, INICIO - timedelta(hours=4), "VIIRS", "N20", "nominal", 5.0, True),
         firms.Foco(LAT, LNG, INICIO - timedelta(hours=1), "VIIRS", "N20", "nominal", 5.0, True)],
        timedelta(hours=24), referencias=[a.identificador])
    f_firms.alertas = [unido]
    reloj.avanzar(minutes=10)
    m.paso()
    filas = por_id(almacen)
    assert filas[unido.identificador]["extra"]["confirmado_por"]["identificador"] == "conaf-77"
    assert filas["conaf-77"]["extra"]["focos_satelitales"]["ids"] == [unido.identificador]


def test_difusion_foco_nunca_relevante(almacen):
    reloj = Reloj()
    m, f_firms, f_conaf = armar(almacen, reloj)
    suelto = foco(INICIO, lat=-33.45, lng=-70.66)      # sobre Santiago, sin incendio oficial
    f_firms.alertas = [suelto]
    m.paso()
    d = con_relevancia(por_id(almacen)[suelto.identificador], [SANTIAGO])
    assert d["afectados"] and d["afectados"][0]["punto_id"] == "stgo"
    assert d["relevante"] is False
    assert d["confirmada"] is False
    assert d["preliminar"] is True
    assert "confirmado_por" not in d

    f_conaf.alertas = [incendio(lat=-33.45, lng=-70.66)]
    reloj.avanzar(minutes=10)
    m.paso()
    filas = por_id(almacen)
    d = con_relevancia(filas[suelto.identificador], [SANTIAGO])
    assert d["relevante"] is False and d["confirmada"] is False and d["preliminar"] is False
    assert d["confirmado_por"]["identificador"] == "conaf-77"
    oficial = con_relevancia(filas["conaf-77"], [SANTIAGO])
    assert oficial["relevante"] is True and oficial["confirmada"] is True and oficial["preliminar"] is False
    assert oficial["extra"]["focos_satelitales"]["cantidad"] == 1


def test_coincidencia_pura():
    p = focos.ParametrosFocos()
    assert focos.coincidencia(foco(INICIO), incendio(), p) is not None
    assert focos.coincidencia(foco(INICIO, lat=LAT - 0.1), incendio(), p) is None
    assert focos.es_foco(foco(INICIO)) and not focos.es_incendio_oficial(foco(INICIO))
    assert focos.es_incendio_oficial(incendio()) and not focos.es_foco(incendio())


def test_purga_borra_enlaces_huerfanos(almacen):
    reloj = Reloj()
    m, f_firms, f_conaf = armar(almacen, reloj)
    f_firms.alertas = [foco(INICIO)]
    f_conaf.alertas = [incendio()]
    m.paso()
    almacen.purgar(AHORA + timedelta(days=800))
    with almacen.sesion() as s:
        assert s.c.execute("SELECT COUNT(*) FROM enlaces_focos").fetchone()[0] == 0
