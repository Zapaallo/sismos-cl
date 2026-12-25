"""Pruebas de la fuente SEC (clientes sin suministro eléctrico), sin red.

Fixtures en tests/fixtures/alertas/:

- ``sec_por_fecha.json``: respuesta real de ``GetPorFecha`` (29-nov-2026, hora 0
  de Chile), clientes afectados por comuna. Su mayor región es Metropolitana
  (14 362 clientes, repartidos en 44 comunas), seguida de Valparaíso (1 228).
- ``sec_serie.json``: cola real de la serie horaria de ``Get``; su último punto
  es el 29-11-2026 hora 0 (hora de Chile), que equivale a las 03:00 UTC.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from sismos_cl.fuentes import sec
from sismos_cl.fuentes.base import FuenteNoDisponible
from sismos_cl.modelos import EstadoAlerta, TipoAlerta
from sismos_cl.transporte import Respuesta

FIX = Path(__file__).parent / "fixtures" / "alertas"

SERIE = json.loads((FIX / "sec_serie.json").read_bytes())
POR_FECHA = json.loads((FIX / "sec_por_fecha.json").read_bytes())
TOTAL_NACIONAL = 8_156_814

# Hora del último punto de la serie (29-11-2026 hora 0 de Chile = 03:00 UTC).
EMITIDA = datetime(2026, 11, 29, 3, 0, tzinfo=timezone.utc)
RELOJ = lambda: datetime(2026, 11, 29, 3, 30, tzinfo=timezone.utc)   # noqa: E731


class ClienteFalso:
    """Cliente con ``post`` que responde según el último segmento de la URL
    (``Get``, ``GetPorFecha``, ``GetClientesNacional``) y registra los pedidos."""

    def __init__(self, respuestas: dict[str, Respuesta]):
        self.respuestas = respuestas
        self.pedidos: list[tuple[str, bytes, dict]] = []

    def post(self, url, cuerpo, cabeceras=None):
        self.pedidos.append((url, cuerpo, dict(cabeceras or {})))
        return self.respuestas[url.rsplit("/", 1)[-1]]

    def cuerpo_de(self, ruta: str) -> dict:
        for url, cuerpo, _ in self.pedidos:
            if url.rsplit("/", 1)[-1] == ruta:
                return json.loads(cuerpo) if cuerpo else {}
        raise KeyError(ruta)


def ok(datos) -> Respuesta:
    return Respuesta(200, json.dumps(datos).encode())


def cliente_completo(**sobrescribir) -> ClienteFalso:
    respuestas = {
        "Get": ok(SERIE),
        "GetPorFecha": ok(POR_FECHA),
        "GetClientesNacional": ok([{"CLIENTES": TOTAL_NACIONAL}]),
    }
    respuestas.update(sobrescribir)
    return ClienteFalso(respuestas)


def _por_id(alertas) -> dict:
    return {a.identificador: a for a in alertas}


# --------------------------------------------------------------------------- horas

def test_sec_local_a_utc_verano_e_invierno():
    # 29-nov (verano austral, UTC-3): 00:00 de Chile = 03:00 UTC.
    assert sec.local_a_utc(2026, 11, 29, 0) == EMITIDA
    # 2-jul (invierno, UTC-4): 12:00 de Chile = 16:00 UTC.
    assert sec.local_a_utc(2026, 7, 2, 12) == datetime(2026, 7, 2, 16, 0, tzinfo=timezone.utc)


def test_sec_punto_mas_reciente_y_futuro():
    futuro = {"anho": 2026, "mes": 11, "dia": 29, "hora": 5, "clientes_afectados": 1}
    serie = [*SERIE, futuro]
    # Sin límite gana el punto de hora 5; con el reloj a las 03:30 UTC, ese
    # punto (08:00 UTC) es futuro y se descarta: gana el de hora 0.
    _p, cuando = sec.punto_mas_reciente(serie)
    assert cuando == datetime(2026, 11, 29, 8, 0, tzinfo=timezone.utc)
    _p, cuando = sec.punto_mas_reciente(serie, RELOJ() + sec.TOLERANCIA_RELOJ)
    assert cuando == EMITIDA

    with pytest.raises(FuenteNoDisponible):
        sec.punto_mas_reciente([])                 # serie vacía
    with pytest.raises(FuenteNoDisponible):
        sec.punto_mas_reciente("no es lista")
    with pytest.raises(FuenteNoDisponible):
        sec.punto_mas_reciente([{"hora": None}])   # ningún punto legible


# --------------------------------------------------------------------------- agregado

def test_sec_agrupar_suma_comunas_y_salta_filas_malas():
    filas = [
        {"NOMBRE_REGION": "X", "NOMBRE_COMUNA": "c", "CLIENTES_AFECTADOS": 5},
        {"NOMBRE_REGION": "X", "NOMBRE_COMUNA": "c", "CLIENTES_AFECTADOS": 3},   # comuna repetida: se suma
        {"NOMBRE_REGION": "X", "NOMBRE_COMUNA": "d", "CLIENTES_AFECTADOS": 2},
        {"NOMBRE_REGION": "X", "CLIENTES_AFECTADOS": "nope"},                    # clientes ilegible: se salta
        {"nada": 1},                                                            # sin región: se salta
        "no es dict",
    ]
    grupos = sec.agrupar_por_region(filas)
    assert grupos == {"X": {"total": 10, "comunas": {"c": 8, "d": 2}, "region_sec": "X"}}

    with pytest.raises(FuenteNoDisponible):
        sec.agrupar_por_region("no es lista")
    with pytest.raises(FuenteNoDisponible, match="ninguna fila"):
        sec.agrupar_por_region([{"nada": 1}, "basura"])


def test_sec_agrupar_fixture_real():
    grupos = sec.agrupar_por_region(POR_FECHA)
    assert grupos["Metropolitana"]["total"] == 14362
    assert len(grupos["Metropolitana"]["comunas"]) == 44
    assert grupos["Valparaíso"]["total"] == 1228       # agrupa por región canónica
    assert grupos["Coquimbo"]["total"] == 209


# --------------------------------------------------------------------------- a_alerta

def test_sec_a_alerta_campos_y_nivel_mayor():
    grupo = {"total": 60000, "comunas": {"A": 40000, "B": 20000}, "region_sec": "Biobio"}
    a = sec.a_alerta("Biobío", grupo, EMITIDA, TOTAL_NACIONAL)   # región ya canónica
    assert a.fuente == "sec" and a.identificador == "sec-biobio"
    assert a.tipo == TipoAlerta.EMERGENCIA and a.estado == EstadoAlerta.VIGENTE
    assert a.nivel == "mayor"                        # >= UMBRAL_MAYOR
    assert a.emitida == EMITIDA
    assert a.titulo == "Corte de energía — 60000 clientes sin suministro en Biobío"
    # Región canónica en el área; comunas ordenadas por clientes (desc).
    assert a.areas[0].regiones == ("Biobío",) and a.areas[0].comunas == ("A", "B")
    assert a.extra["clientes_afectados"] == 60000 and a.extra["total_nacional"] == TOTAL_NACIONAL
    assert a.extra["porcentaje"] == round(60000 * 100 / TOTAL_NACIONAL, 2)
    assert a.extra["comunas"][0] == {"comuna": "A", "clientes": 40000}
    assert a.extra["oficial"] is True and a.extra["atribucion"] == sec.ATRIBUCION
    assert "hora de Chile" in a.descripcion


def test_sec_a_alerta_sin_total_nacional():
    a = sec.a_alerta("Metropolitana", {"total": 100, "comunas": {}}, EMITIDA, None)
    assert a.nivel == "menor" and a.extra["porcentaje"] is None
    assert "%" not in a.descripcion


def test_sec_slug_y_region_canonica():
    assert sec._region_canonica("Valparaiso") == "Valparaíso"
    assert sec._region_canonica("RegionInventada") == "RegionInventada"
    assert sec._slug("O'Higgins") == "o-higgins"
    assert sec._slug("Ñuble") == "nuble"


# --------------------------------------------------------------------------- fuente

def test_sec_consultar_emite_una_por_region_sobre_umbral():
    cliente = cliente_completo()
    r = sec.FuenteSec(cliente, min_clientes_region=1000, reloj=RELOJ).consultar()
    # Solo Metropolitana (14 362) y Valparaíso (1 228) superan 1 000.
    por_id = _por_id(r.alertas)
    assert set(por_id) == {"sec-metropolitana", "sec-valparaiso"}

    rm = por_id["sec-metropolitana"]
    assert rm.extra["clientes_afectados"] == 14362 and rm.emitida == EMITIDA
    assert rm.extra["porcentaje"] == round(14362 * 100 / TOTAL_NACIONAL, 2)
    # Comuna más afectada de la RM: Curacaví (11 768).
    assert rm.areas[0].comunas[0] == "Curacavi" and "Curacavi (11768)" in rm.descripcion

    # GetPorFecha se pidió con la hora del punto más reciente de la serie.
    assert cliente.cuerpo_de("GetPorFecha") == {"anho": 2026, "mes": 11, "dia": 29, "hora": 0}


def test_sec_umbral_por_defecto_no_emite():
    # Con el umbral por omisión (20 000) ninguna región del fixture emite.
    r = sec.FuenteSec(cliente_completo(), reloj=RELOJ).consultar()
    assert r.alertas == []


def test_sec_total_nacional_opcional():
    cliente = cliente_completo(GetClientesNacional=Respuesta(503, b"caido"))
    r = sec.FuenteSec(cliente, min_clientes_region=1000, reloj=RELOJ).consultar()
    assert {a.identificador for a in r.alertas} == {"sec-metropolitana", "sec-valparaiso"}
    for a in r.alertas:
        assert a.extra["total_nacional"] is None and a.extra["porcentaje"] is None


def test_sec_post_no_200_o_ilegible_es_no_disponible():
    with pytest.raises(FuenteNoDisponible, match="Get"):
        sec.FuenteSec(cliente_completo(Get=Respuesta(503, b"caido")), reloj=RELOJ).consultar()
    with pytest.raises(FuenteNoDisponible):
        sec.FuenteSec(cliente_completo(GetPorFecha=Respuesta(500, b"err")),
                      min_clientes_region=1000, reloj=RELOJ).consultar()
    with pytest.raises(FuenteNoDisponible, match="ilegible"):
        sec.FuenteSec(cliente_completo(Get=Respuesta(200, b"<html>")), reloj=RELOJ).consultar()


# --------------------------------------------------------------------------- regresión

def test_sec_agrupa_grafias_de_region_sin_colision():
    """Dos grafías de la misma región suman juntas y dan un solo identificador."""
    filas = [
        {"NOMBRE_REGION": "O`Higgins", "NOMBRE_COMUNA": "Rancagua", "CLIENTES_AFECTADOS": 12000},
        {"NOMBRE_REGION": "O'Higgins", "NOMBRE_COMUNA": "Machalí", "CLIENTES_AFECTADOS": 12000},
    ]
    grupos = sec.agrupar_por_region(filas)
    assert set(grupos) == {"O'Higgins"} and grupos["O'Higgins"]["total"] == 24000
    a = sec.a_alerta("O'Higgins", grupos["O'Higgins"], EMITIDA, None)
    assert a.identificador == "sec-o-higgins"


def test_sec_comuna_en_cero_no_entra_al_area():
    filas = [
        {"NOMBRE_REGION": "Biobío", "NOMBRE_COMUNA": "Concepción", "CLIENTES_AFECTADOS": 25000},
        {"NOMBRE_REGION": "Biobío", "NOMBRE_COMUNA": "Talcahuano", "CLIENTES_AFECTADOS": 0},
    ]
    grupos = sec.agrupar_por_region(filas)
    assert grupos["Biobío"]["comunas"] == {"Concepción": 25000}   # Talcahuano (0) queda fuera


def test_sec_entero_rechaza_bool():
    assert sec._entero(True) is None and sec._entero(False) is None
    assert sec._entero(5) == 5


def test_sec_punto_salta_horas_sin_dato():
    serie = [
        {"anho": 2026, "mes": 11, "dia": 28, "hora": 23, "clientes_afectados": 17103},
        {"anho": 2026, "mes": 11, "dia": 29, "hora": 0, "clientes_afectados": None},
    ]
    punto, _ = sec.punto_mas_reciente(serie, sec.local_a_utc(2026, 11, 29, 2))
    assert punto["hora"] == 23 and punto["clientes_afectados"] == 17103


def test_sec_consultar_usa_la_hora_del_punto_no_el_roundtrip():
    """La hora del salto de horario de verano no debe moverse al reconvertir."""
    pedidos = {}

    class Cli:
        def post(self, url, cuerpo, cabeceras=None):
            ruta = url.rsplit("/", 1)[-1]
            cuerpo_json = json.loads(cuerpo) if cuerpo else None
            pedidos[ruta] = cuerpo_json
            if ruta == "Get":
                datos = [{"anho": 2026, "mes": 9, "dia": 6, "hora": 0, "clientes_afectados": 30000}]
            elif ruta == "GetPorFecha":
                datos = [{"NOMBRE_REGION": "Metropolitana", "NOMBRE_COMUNA": "Santiago",
                          "CLIENTES_AFECTADOS": 30000}]
            else:
                datos = [{"CLIENTES": 8000000}]
            return Respuesta(200, json.dumps(datos).encode())

    f = sec.FuenteSec(Cli(), reloj=lambda: sec.local_a_utc(2026, 9, 6, 12))
    r = f.consultar()
    assert pedidos["GetPorFecha"] == {"anho": 2026, "mes": 9, "dia": 6, "hora": 0}
    assert [a.identificador for a in r.alertas] == ["sec-metropolitana"]


def test_sec_getporfecha_vacio_con_afectados_es_no_disponible():
    class Cli:
        def post(self, url, cuerpo, cabeceras=None):
            ruta = url.rsplit("/", 1)[-1]
            if ruta == "Get":
                datos = [{"anho": 2026, "mes": 11, "dia": 29, "hora": 0, "clientes_afectados": 30000}]
            elif ruta == "GetPorFecha":
                datos = []
            else:
                datos = [{"CLIENTES": 8000000}]
            return Respuesta(200, json.dumps(datos).encode())

    with pytest.raises(FuenteNoDisponible, match="vacío"):
        sec.FuenteSec(Cli(), reloj=lambda: sec.local_a_utc(2026, 11, 29, 2)).consultar()
