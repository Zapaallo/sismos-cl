"""División comunal (límites de la BCN, simplificados) con solo stdlib."""

from __future__ import annotations

import json

import pytest

from sismos_cl import division
from sismos_cl.fuentes.senapred import REGIONES


@pytest.mark.parametrize(("lat", "lng", "esperado"), [
    (-33.4378, -70.6504, ("Santiago", "Metropolitana")),       # Plaza de Armas de Santiago
    (-33.0393, -71.6273, ("Valparaíso", "Valparaíso")),        # Plaza Sotomayor, puerto
    (-33.0365, -71.6262, ("Valparaíso", "Valparaíso")),        # Muelle Prat: costa simplificada, tolerancia 1 km
    (-53.1626, -70.9078, ("Punta Arenas", "Magallanes")),
    (-30.6015, -71.1990, ("Ovalle", "Coquimbo")),
    (-27.1496, -109.4280, ("Isla de Pascua", "Valparaíso")),   # Hanga Roa
    (-36.6066, -72.1034, ("Chillán", "Ñuble")),
    (-45.5752, -72.0662, ("Coyhaique", "Aysén")),
    (-18.4783, -70.3126, ("Arica", "Arica y Parinacota")),
])
def test_comuna_de_puntos_conocidos(lat, lng, esperado):
    assert division.comuna_de(lat, lng) == esperado


@pytest.mark.parametrize(("lat", "lng"), [(-33.5, -73.0), (-30.0, -85.0), (-34.6, -58.4), (40.4, -3.7)])
def test_comuna_de_mar_o_fuera_de_chile(lat, lng):
    assert division.comuna_de(lat, lng) is None   # Pacífico, Buenos Aires, Madrid


def test_datos_empaquetados_completos():
    assert division.disponible()
    comunas = division.comunas()
    assert len(comunas) == 345   # 346 oficiales; la BCN no trae Antártica
    assert {c.region for c in comunas} == set(REGIONES)
    assert len({c.codigo for c in comunas}) == 345
    assert division.geometria_comuna("Santiago").codigo == "13101"


@pytest.mark.parametrize(("nombre", "esperado"), [
    ("Alto del Carmen", "Alto del Carmen"),
    ("AltodelCarmen", "Alto del Carmen"),
    ("ALTO DEL CARMEN", "Alto del Carmen"),
    ("Santiago Centro", "Santiago"),
    ("Llay-Llay", "Llaillay"),
    ("Llay Llay", "Llaillay"),
    ("LlayLlay", "Llaillay"),
    ("La Calera", "Calera"),
    ("Calera", "Calera"),
    ("Comuna de Viña del Mar", "Viña del Mar"),
    ("vina del mar", "Viña del Mar"),
    ("Ñiquén", "Ñiquén"),
    ("Niquen", "Ñiquén"),
    ("OHiggins", "O'Higgins"),
    ("Rapa Nui", "Isla de Pascua"),
    ("Coihaique", "Coyhaique"),
    ("Til Til", "Tiltil"),
    ("Puerto Natales", "Natales"),
])
def test_geometria_comuna_alias(nombre, esperado):
    c = division.geometria_comuna(nombre)
    assert c is not None and c.nombre == esperado


def test_geometria_comuna_region_y_desconocida():
    c = division.geometria_comuna("Los Lagos", "Región de Los Ríos")
    assert (c.nombre, c.region) == ("Los Lagos", "Los Ríos")
    assert division.geometria_comuna("Villa Inexistente") is None
    assert division.geometria_comuna("") is None


def test_distancia_y_poligonos():
    stgo = division.geometria_comuna("Santiago")
    assert stgo.contiene(-33.4378, -70.6504)
    assert stgo.distancia_km(-33.4378, -70.6504) == 0.0
    d = stgo.distancia_km(-33.43, -70.60)                     # Providencia
    assert 0 < d < 5
    assert stgo.distancia_km(-33.43, -70.60, margen_km=0.1) is None
    pols = stgo.poligonos()
    assert pols and all(len(anillo) >= 4 for p in pols for anillo in p)
    lat, lng = pols[0][0][0]
    assert -34 < lat < -33 and -71 < lng < -70


def test_archivo_alternativo_y_sin_datos(tmp_path, sin_division):
    assert not division.disponible()
    assert division.comuna_de(-33.4378, -70.6504) is None
    assert division.geometria_comuna("Santiago") is None
    # GeoJSON propio (Polygon simple, lng/lat).
    ruta = tmp_path / "propio.geojson"
    cuadrado = [[[-71.0, -33.0], [-70.0, -33.0], [-70.0, -34.0], [-71.0, -34.0], [-71.0, -33.0]]]
    ruta.write_text(json.dumps({"type": "FeatureCollection", "features": [{
        "type": "Feature", "properties": {"comuna": "Cuadrada", "region": "Metropolitana", "codigo": "99999"},
        "geometry": {"type": "Polygon", "coordinates": cuadrado}}]}), encoding="utf-8")
    division.usar_archivo(ruta)
    assert division.comuna_de(-33.5, -70.5) == ("Cuadrada", "Metropolitana")
    assert division.comuna_de(-35.0, -70.5) is None


def test_hueco_de_poligono(tmp_path, sin_division):
    ruta = tmp_path / "hueco.geojson"
    ext = [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0], [0.0, 0.0]]
    hueco = [[4.0, 4.0], [6.0, 4.0], [6.0, 6.0], [4.0, 6.0], [4.0, 4.0]]
    ruta.write_text(json.dumps({"features": [{"properties": {"comuna": "Anillo", "region": "X", "codigo": "1"},
                                               "geometry": {"type": "MultiPolygon", "coordinates": [[ext, hueco]]}}]}),
                    encoding="utf-8")
    division.usar_archivo(ruta)
    assert division.comuna_de(2.0, 2.0) == ("Anillo", "X")
    assert division.buscar_comuna(5.0, 5.0, tolerancia_km=0) is None
