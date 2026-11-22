"""Utilidades comunes de las pruebas: sin red, reloj controlado."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sismos_cl.almacen import Almacen
from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.modelos import Reporte
from sismos_cl.reglas import PuntoInteres
from sismos_cl.transporte import Respuesta

FIXTURES = Path(__file__).parent / "fixtures"

AHORA = datetime(2026, 10, 7, 15, 0, 0, tzinfo=timezone.utc)

# Puntos genéricos (ciudades), sin datos de nadie.
SANTIAGO = PuntoInteres("stgo", "Santiago", -33.45, -70.66)
VALPARAISO = PuntoInteres("valpo", "Valparaíso", -33.05, -71.62, etiquetas={"costero": True})
ANTOFAGASTA = PuntoInteres("anto", "Antofagasta", -23.65, -70.40, etiquetas={"costero": True})
CALAMA = PuntoInteres("calama", "Calama", -22.4544, -68.9294)


def leer_fixture(nombre: str) -> str:
    return (FIXTURES / nombre).read_text(encoding="utf-8")


def reporte(fuente="usgs", id_fuente="a1", segundos=-300.0, lat=-33.0, lng=-71.6, mag=5.0,
            profundidad=30.0, ahora=AHORA, **extra) -> Reporte:
    return Reporte(fuente=fuente, id_fuente=id_fuente, hora=ahora + timedelta(seconds=segundos),
                   lat=lat, lng=lng, magnitud=mag, profundidad_km=profundidad,
                   tipo_magnitud=extra.pop("tipo_magnitud", "mww"), lugar=extra.pop("lugar", "Frente a Valparaíso"),
                   **extra)


class Reloj:
    """Reloj mutable para inyectar en fuentes y motor."""

    def __init__(self, ahora: datetime = AHORA):
        self.ahora = ahora

    def __call__(self) -> datetime:
        return self.ahora

    def avanzar(self, **delta) -> datetime:
        self.ahora += timedelta(**delta)
        return self.ahora


class FuenteFalsa(Fuente):
    """Fuente programable: devuelve ``self.reportes`` o falla si ``self.caida``."""

    def __init__(self, nombre: str, reportes: list[Reporte] | None = None, intervalo_s: float = 60.0,
                 al_consultar: Callable[[datetime | None], list[Reporte]] | None = None):
        self.nombre = nombre
        self.intervalo_s = intervalo_s
        self.reportes = list(reportes or [])
        self.alertas: list = []
        self.caida = False
        self.al_consultar = al_consultar
        self.desdes: list[datetime | None] = []

    def consultar(self, desde=None) -> Resultado:
        self.desdes.append(desde)
        if self.caida:
            raise FuenteNoDisponible(f"{self.nombre} caída")
        reportes = self.al_consultar(desde) if self.al_consultar else self.reportes
        return Resultado(reportes=list(reportes), alertas=list(self.alertas))


class ClienteFalso:
    """Cliente HTTP falso: ``rutas`` URL -> (estado, cuerpo, cabeceras) o función(pedido)."""

    def __init__(self, rutas: dict | None = None, por_defecto: Respuesta | None = None):
        self.rutas = rutas or {}
        self.por_defecto = por_defecto or Respuesta(404)
        self.pedidos: list[tuple[str, dict]] = []

    def get(self, url: str, cabeceras=None) -> Respuesta:
        cabeceras = dict(cabeceras or {})
        self.pedidos.append((url, cabeceras))
        destino = self.rutas.get(url)
        if destino is None:
            return self.por_defecto
        if callable(destino):
            return destino(url, cabeceras)
        return destino


def servidor_con_etag(cuerpo: str, etag: str = '"v1"') -> Callable:
    """Ruta que responde 200 con ETag, o 304 si el pedido trae ese ETag."""
    def responder(_url, cabeceras):
        if cabeceras.get("If-None-Match") == etag:
            return Respuesta(304)
        return Respuesta(200, cuerpo.encode("utf-8"), {"etag": etag})
    return responder


@pytest.fixture
def almacen(tmp_path) -> Almacen:
    return Almacen(tmp_path / "sismos.db")


@pytest.fixture
def reloj() -> Reloj:
    return Reloj()
