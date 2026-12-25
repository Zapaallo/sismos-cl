"""Pruebas de la validación de nombres geográficos de las alertas."""

from __future__ import annotations

from datetime import datetime, timezone

from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta
from sismos_cl.validacion_geografica import geografia_valida, revisar_areas


def _alerta(*areas: Area) -> Alerta:
    return Alerta(
        fuente="prueba",
        identificador="x1",
        tipo=TipoAlerta.EMERGENCIA,
        estado=EstadoAlerta.VIGENTE,
        titulo="t",
        emitida=datetime(2026, 11, 29, tzinfo=timezone.utc),
        areas=areas,
    )


def test_alerta_limpia_sin_problemas():
    a = _alerta(Area(regiones=("Metropolitana",), comunas=("Santiago",)))
    assert revisar_areas(a.areas) == {"regiones_desconocidas": [], "comunas_desconocidas": []}
    assert geografia_valida(a) is True


def test_region_inexistente_se_lista():
    problemas = revisar_areas([Area(regiones=("Region Inventada",), comunas=("Santiago",))])
    assert problemas["regiones_desconocidas"] == ["Region Inventada"]
    assert problemas["comunas_desconocidas"] == []


def test_comuna_falsa_se_lista():
    # "Valle Central" es una etiqueta de zona, no una comuna real.
    problemas = revisar_areas([Area(regiones=("Metropolitana",), comunas=("Valle Central",))])
    assert problemas["comunas_desconocidas"] == ["Valle Central"]
    assert problemas["regiones_desconocidas"] == []


def test_area_offshore_solo_descripcion_es_valida():
    a = _alerta(Area(descripcion="Zona marítima: desde Arica hasta Antofagasta"))
    assert geografia_valida(a) is True
    assert revisar_areas(a.areas) == {"regiones_desconocidas": [], "comunas_desconocidas": []}


def test_tildes_y_mayusculas_resuelven():
    a = _alerta(Area(regiones=("Región del Biobío",), comunas=("CONCEPCIÓN",)))
    assert geografia_valida(a) is True


def test_forma_dict_servida():
    # Las áreas servidas son asdict(Area): mismas claves regiones/comunas.
    servida = {"areas": [{"descripcion": None, "regiones": ["Metropolitana"], "comunas": ["Puente Alto"]}]}
    assert geografia_valida(servida) is True

    mala = {"areas": [{"regiones": ["Region Inventada"], "comunas": ["Villa Imaginaria"]}]}
    assert geografia_valida(mala) is False
    problemas = revisar_areas(mala["areas"])
    assert problemas["regiones_desconocidas"] == ["Region Inventada"]
    assert problemas["comunas_desconocidas"] == ["Villa Imaginaria"]


def test_no_repite_nombres_entre_areas():
    areas = (Area(comunas=("Lugar Falso",)), Area(comunas=("Lugar Falso", "Santiago")))
    assert revisar_areas(areas)["comunas_desconocidas"] == ["Lugar Falso"]


def test_sin_areas_es_valida():
    assert geografia_valida(_alerta()) is True
    assert geografia_valida({"areas": []}) is True
