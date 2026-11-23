import pytest

from sismos_cl import geo
from sismos_cl.geo import Region


def test_distancia_santiago_valparaiso():
    assert geo.distancia_km(-33.45, -70.66, -33.05, -71.62) == pytest.approx(99, abs=5)


def test_distancia_cero_y_simetrica():
    assert geo.distancia_km(-33.0, -71.0, -33.0, -71.0) == 0
    a = geo.distancia_km(-20, -70, -40, -73)
    assert a == pytest.approx(geo.distancia_km(-40, -73, -20, -70))


def test_distancia_hipocentral():
    assert geo.distancia_hipocentral_km(30, 40) == pytest.approx(50)
    assert geo.distancia_hipocentral_km(30, None) == 30
    assert geo.distancia_hipocentral_km(30, -1) == 30


def test_region_bbox_y_poligono():
    caja = Region(bbox=(-40, -30, -75, -70))
    assert caja.contiene(-35, -72)
    assert not caja.contiene(-25, -72)
    triangulo = Region(poligono=((-30, -75), (-30, -70), (-40, -72.5)))
    assert triangulo.contiene(-32, -72.5)
    assert not triangulo.contiene(-39, -74.5)
    assert Region().contiene(36, 140)   # sin límites: todo


def test_region_chile_por_defecto():
    assert geo.REGION_CHILE.contiene(-33.45, -70.66)       # Santiago
    assert geo.REGION_CHILE.contiene(-18.48, -70.31)       # Arica
    assert not geo.REGION_CHILE.contiene(-34.6, -58.4)     # Buenos Aires
    assert not geo.REGION_CHILE.contiene(36.0, 140.0)      # Japón


def test_intensidad_estimada_razonable_y_monotona():
    cerca = geo.intensidad_estimada(7.0, 20)
    lejos = geo.intensidad_estimada(7.0, 300)
    assert cerca > lejos
    assert geo.intensidad_estimada(8.0, 100) > geo.intensidad_estimada(6.0, 100)
    assert 6 <= geo.intensidad_estimada(7.0, 50) <= 7.5
    assert 1 <= geo.intensidad_estimada(2.0, 1000) <= 12
    assert geo.a_romano(6.4) == "VI"
    assert geo.a_romano(0.2) == "I"


def test_coeficientes_allen_2012_y_sigma():
    # Valor de referencia calculado a mano con la tabla 3 (M7, R=50 km).
    assert geo.intensidad_estimada(7.0, 50) == pytest.approx(6.54, abs=0.01)
    assert geo.sigma_intensidad(0) == pytest.approx(1.19)
    assert geo.sigma_intensidad(1000) == pytest.approx(0.82, abs=0.01)
