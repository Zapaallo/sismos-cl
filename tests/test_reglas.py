"""Motor de reglas: cercano, regional, tsunami, antigüedad y actualizaciones."""

from apoyo import AHORA, ANTOFAGASTA, SANTIAGO, VALPARAISO, reporte

from sismos_cl import reglas
from sismos_cl.geo import Region
from sismos_cl.reglas import ConfigReglas, EstadoAviso, PuntoInteres, evaluar, motivo_actualizacion

CFG = ConfigReglas()
PUNTOS = [SANTIAGO, VALPARAISO, ANTOFAGASTA]


def test_cercano_lista_todos_los_puntos_afectados_con_distancia():
    d = evaluar([reporte(mag=5.0)], PUNTOS, CFG, AHORA)
    assert d.regla == "cercano"
    assert [a.punto_id for a in d.afectados] == ["valpo", "stgo"]   # ordenados por distancia
    valpo = d.afectados[0]
    assert valpo.distancia_km < valpo.distancia_hipocentral_km     # profundidad 30 km
    assert valpo.intensidad_estimada is not None
    assert valpo.motivos == ("cercano",)


def test_chico_y_cerca_no_avisa():
    assert evaluar([reporte(mag=4.4)], PUNTOS, CFG, AHORA) is None


def test_distancia_hipocentral_decide():
    # Sismo profundo justo debajo de un punto: epicentro a 0 km, hipocentro a 250 km.
    profundo = reporte(lat=SANTIAGO.lat, lng=SANTIAGO.lng, profundidad=250, mag=5.0)
    assert evaluar([profundo], [SANTIAGO], CFG, AHORA) is None
    epicentral = ConfigReglas(usar_distancia_hipocentral=False)
    assert evaluar([profundo], [SANTIAGO], epicentral, AHORA).regla == "cercano"


def test_umbral_y_radio_por_punto():
    sensible = PuntoInteres("lab", "Laboratorio", -33.45, -70.66, magnitud_min=3.5, radio_km=400)
    d = evaluar([reporte(mag=4.0)], [SANTIAGO, sensible], CFG, AHORA)
    assert [a.punto_id for a in d.afectados] == ["lab"]


def test_grande_y_lejos_avisa_como_regional_sin_puntos_afectados():
    d = evaluar([reporte(lat=-42.5, lng=-74.5, mag=6.8)], PUNTOS, CFG, AHORA)
    assert d.reglas == ("regional",)
    assert d.afectados == ()
    assert d.nivel == "fuerte"


def test_la_region_solo_aplica_a_la_regla_regional():
    # Un punto fuera de la región por defecto (Córdoba, Argentina) igual recibe "cercano".
    cordoba = PuntoInteres("cba", "Córdoba", -31.42, -64.18)
    sismo = reporte(lat=-31.6, lng=-64.9, mag=5.5)
    assert not reglas.REGION_CHILE.contiene(sismo.lat, sismo.lng)
    d = evaluar([sismo], [cordoba], CFG, AHORA)
    assert d.reglas == ("cercano",)
    # Y uno grande fuera de la región, lejos de todo, no avisa.
    assert evaluar([reporte(lat=36.0, lng=140.0, mag=7.5)], PUNTOS, CFG, AHORA) is None


def test_region_configurable():
    solo_norte = ConfigReglas(region=Region(bbox=(-30, -17, -80, -66)))
    assert evaluar([reporte(lat=-42.5, lng=-74.5, mag=6.8)], PUNTOS, solo_norte, AHORA) is None
    d = evaluar([reporte(lat=-20.0, lng=-71.5, mag=6.8)], PUNTOS, solo_norte, AHORA)
    assert "regional" in d.reglas


def test_sin_puntos_solo_queda_la_regla_regional():
    assert evaluar([reporte(mag=5.5)], [], CFG, AHORA) is None
    assert evaluar([reporte(mag=6.6)], [], CFG, AHORA).regla == "regional"


def test_tsunami_afecta_a_los_puntos_costeros():
    lejano = reporte(lat=36.0, lng=140.0, mag=8.1, tsunami=True)   # Japón, posible tsunami transpacífico
    d = evaluar([lejano], PUNTOS, CFG, AHORA)
    assert d.reglas == ("tsunami",)
    assert d.tsunami
    assert {a.punto_id for a in d.afectados} == {"valpo", "anto"}
    assert all(a.motivos == ("tsunami",) for a in d.afectados)
    assert evaluar([lejano], PUNTOS, ConfigReglas(tsunami_activo=False), AHORA) is None


def test_basta_que_una_fuente_supere_el_umbral():
    csn = reporte("csn", "c1", mag=4.3)
    usgs = reporte("usgs", "u1", mag=4.7)
    d = evaluar([csn, usgs], PUNTOS, CFG, AHORA)
    assert d.regla == "cercano" and d.magnitud == 4.7


def test_sismo_viejo_sale_omitido():
    d = evaluar([reporte(segundos=-61 * 60, mag=7.0)], PUNTOS, CFG, AHORA)
    assert d is not None and d.omitido
    assert not evaluar([reporte(segundos=-59 * 60, mag=7.0)], PUNTOS, CFG, AHORA).omitido


def test_niveles():
    assert reglas.nivel_de(4.9) == "menor"
    assert reglas.nivel_de(5.0) == "moderado"
    assert reglas.nivel_de(7.4) == "mayor"
    assert reglas.nivel_de(8.8) == "gran"


def anterior(m=5.0, reglas_=("cercano",), afectados=("valpo", "stgo")):
    return EstadoAviso(frozenset(reglas_), reglas.nivel_de(m), m, frozenset(afectados))


def test_actualizacion_por_magnitud_regla_nivel_y_afectados():
    # +0.3 sin cambio de nivel ni de puntos: nada.
    assert motivo_actualizacion(anterior(5.1), evaluar([reporte(mag=5.4)], PUNTOS, CFG, AHORA), CFG) is None
    # +0.5: magnitud.
    assert motivo_actualizacion(anterior(5.1), evaluar([reporte(mag=5.6)], PUNTOS, CFG, AHORA), CFG) == "magnitud"
    # 5.8 -> 6.0 cambia de nivel.
    assert motivo_actualizacion(anterior(5.8), evaluar([reporte(mag=6.0)], PUNTOS, CFG, AHORA), CFG) == "nivel"
    # Pasa a regional.
    assert motivo_actualizacion(anterior(6.4), evaluar([reporte(mag=6.6)], PUNTOS, CFG, AHORA), CFG) == "regla"
    # Crece el conjunto de puntos afectados.
    assert motivo_actualizacion(anterior(5.0, afectados=("valpo",)),
                                evaluar([reporte(mag=5.0)], PUNTOS, CFG, AHORA), CFG) == "afectados"
    # Una baja no re-avisa.
    assert motivo_actualizacion(anterior(5.6), evaluar([reporte(mag=5.0)], PUNTOS, CFG, AHORA), CFG) is None
