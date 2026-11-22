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
