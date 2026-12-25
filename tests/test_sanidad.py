"""Verificaciones de sanidad de una ``Alerta`` (``sismos_cl.sanidad``)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sismos_cl import sanidad
from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta

AHORA = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


def alerta(**sobre) -> Alerta:
    """Alerta sana por defecto; los kwargs reemplazan campos."""
    base = dict(
        fuente="shoa",
        identificador="x-1",
        tipo=TipoAlerta.TSUNAMI,
        estado=EstadoAlerta.VIGENTE,
        titulo="Alerta de tsunami para la costa de Valparaíso",
        emitida=AHORA - timedelta(minutes=5),
        nivel="alerta",
        areas=(Area(circulos=((-33.03, -71.63, 10.0),)),),   # Valparaíso
    )
    base.update(sobre)
    return Alerta(**base)


def test_alerta_sana_sin_problemas():
    assert sanidad.revisar_alerta(alerta(), AHORA) == []
    assert sanidad.es_sana(alerta(), AHORA) is True


def test_emitida_en_el_futuro():
    problemas = sanidad.revisar_alerta(alerta(emitida=AHORA + timedelta(hours=1)), AHORA)
    assert "emitida en el futuro" in problemas
    # Dentro de la tolerancia no se marca.
    assert sanidad.revisar_alerta(alerta(emitida=AHORA + timedelta(minutes=5)), AHORA) == []


def test_vigente_hasta_anterior_a_emitida():
    a = alerta(emitida=AHORA, vigente_hasta=AHORA - timedelta(hours=1))
    assert "vigente_hasta anterior a emitida" in sanidad.revisar_alerta(a, AHORA)


def test_coordenada_fuera_de_chile():
    a = alerta(areas=(Area(circulos=((40.0, 2.0, 10.0),)),))   # Europa
    problemas = sanidad.revisar_alerta(a, AHORA)
    assert any(p.startswith("coordenada fuera de Chile") for p in problemas)


def test_nivel_bogus_para_tsunami():
    problemas = sanidad.revisar_alerta(alerta(nivel="banana"), AHORA)
    assert any(p.startswith("nivel desconocido para tsunami") for p in problemas)


def test_nivel_conocido_pasa():
    assert sanidad.revisar_alerta(alerta(nivel="alarma"), AHORA) == []


def test_nivel_none_pasa():
    assert sanidad.revisar_alerta(alerta(nivel=None), AHORA) == []


def test_titulo_vacio():
    assert "titulo vacio" in sanidad.revisar_alerta(alerta(titulo="  "), AHORA)


def test_area_solo_region_no_dispara_coordenada():
    a = alerta(areas=(Area(regiones=("Valparaíso",)),))
    assert sanidad.revisar_alerta(a, AHORA) == []


def test_emitida_naive_se_marca():
    a = alerta(emitida=datetime(2026, 11, 29, 12, 0))   # sin zona
    assert "emitida sin zona horaria (se espera UTC)" in sanidad.revisar_alerta(a, AHORA)


def test_dict_servido_tambien_se_revisa():
    # El almacén sirve horas como texto ISO y áreas como dicts.
    servido = {
        "tipo": "incendio",
        "titulo": "Incendio forestal",
        "nivel": "nivel_inventado",
        "emitida": (AHORA - timedelta(minutes=1)).isoformat(),
        "vigente_hasta": None,
        "areas": [{"circulos": [[-36.8, -73.0, 5.0]], "poligonos": [], "regiones": [], "comunas": []}],
    }
    problemas = sanidad.revisar_alerta(servido, AHORA)
    assert any(p.startswith("nivel desconocido para incendio") for p in problemas)
    # La coordenada del Biobío es válida: no debe marcarse.
    assert not any(p.startswith("coordenada fuera de Chile") for p in problemas)
