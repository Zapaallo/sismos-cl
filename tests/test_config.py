import pytest

from sismos_cl.config import Config
from sismos_cl.geo import Region


def test_valores_por_defecto_sin_entorno():
    c = Config.desde_entorno({})
    assert c == Config()
    r = c.reglas()
    assert (r.cercano_magnitud_min, r.cercano_radio_km, r.regional_magnitud_min) == (4.5, 200, 6.5)
    assert r.antiguedad_max_min == 60 and r.max_edad_actualizacion_min == 360
    assert c.fuentes == ("emsc", "usgs", "gfz", "ptwc")
    assert c.retencion_reportes_dias == 90 and c.retencion_avisos_meses == 24
    p = c.correlacion()
    assert (p.ventana_s, p.distancia_km, p.delta_magnitud) == (90, 150, 1.0)


def test_lee_variables_sismos():
    entorno = {
        "SISMOS_CERCANO_RADIO_KM": "150",
        "SISMOS_FUENTES": "csn, usgs,dmc",
        "SISMOS_REGION_BBOX": "-40,-30,-75,-70",
        "SISMOS_INTERVALOS_S": "csn:30, usgs:90",
        "SISMOS_PRIORIDAD_FUENTES": "usgs,csn",
        "SISMOS_RUTA_DB": "/var/lib/sismos/sismos.db",
        "OTRA_COSA": "x",
    }
    c = Config.desde_entorno(entorno)
    assert c.cercano_radio_km == 150
    assert c.fuentes == ("csn", "usgs", "dmc")
    assert c.region_bbox == (-40, -30, -75, -70)
    assert c.intervalos_s == {"csn": 30, "usgs": 90}
    assert c.prioridad_fuentes == ("usgs", "csn")
    assert c.ruta_db == "/var/lib/sismos/sismos.db"


def test_bbox_vacio_es_sin_region_y_region_explicita_gana():
    c = Config.desde_entorno({"SISMOS_REGION_BBOX": ""})
    assert c.region_bbox is None
    assert c.reglas().region.contiene(36, 140)
    poligono = Region(poligono=((-30, -75), (-30, -70), (-40, -72)))
    assert Config().reglas(region=poligono).region is poligono


def test_sobreescribir_y_errores():
    assert Config.desde_entorno({"SISMOS_CERCANO_RADIO_KM": "150"}, cercano_radio_km=50).cercano_radio_km == 50
    with pytest.raises(ValueError, match="SISMOS_CERCANO_RADIO_KM"):
        Config.desde_entorno({"SISMOS_CERCANO_RADIO_KM": "lejos"})
    with pytest.raises(ValueError, match="SISMOS_TSUNAMI_ACTIVO"):
        Config.desde_entorno({"SISMOS_TSUNAMI_ACTIVO": "quizás"})
