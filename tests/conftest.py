"""Fixtures comunes. Las utilidades viven en ``apoyo.py``."""

import pytest
from apoyo import Reloj

from sismos_cl.almacen import Almacen


@pytest.fixture
def almacen(tmp_path) -> Almacen:
    return Almacen(tmp_path / "sismos.db")


@pytest.fixture
def reloj() -> Reloj:
    return Reloj()


@pytest.fixture
def sin_division(tmp_path):
    """Simula que el GeoJSON de comunas no está disponible."""
    from sismos_cl import division

    division.usar_archivo(tmp_path / "no_existe.geojson")
    yield
    division.usar_archivo(None)
