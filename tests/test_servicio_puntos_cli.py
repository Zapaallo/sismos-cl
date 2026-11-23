"""Carga de puntos de interés (JSON/CSV) y la línea de comandos, sin red."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from apoyo import FuenteFalsa, reporte

from sismos_cl import cli
from sismos_cl.servicio.puntos import cargar_puntos, leer_puntos, proveedor_archivo


def test_puntos_json(tmp_path):
    ruta = tmp_path / "puntos.json"
    ruta.write_text(json.dumps({"puntos": [
        {"id": "stgo", "nombre": "Santiago", "lat": -33.45, "lng": -70.66},
        {"id": "valpo", "nombre": "Valparaíso", "lat": -33.05, "lng": -71.62, "radio_km": 150,
         "magnitud_min": 4.0, "etiquetas": {"costero": True}, "zona": "centro"},
    ]}), encoding="utf-8")
    stgo, valpo = cargar_puntos(ruta)
    assert (stgo.id, stgo.radio_km, stgo.magnitud_min) == ("stgo", None, None)
    assert (valpo.radio_km, valpo.magnitud_min) == (150.0, 4.0)
    assert valpo.etiqueta("costero") is True and valpo.etiqueta("zona") == "centro"


def test_puntos_csv_con_punto_y_coma_y_etiquetas_booleanas(tmp_path):
    ruta = tmp_path / "puntos.csv"
    ruta.write_text("\ufeffid;nombre;lat;lng;radio_km;costero\n"
                    "valpo;Valparaíso;-33.05;-71.62;;si\n"
                    "stgo;Santiago;-33.45;-70.66;300;no\n", encoding="utf-8")
    valpo, stgo = proveedor_archivo(ruta)()
    assert valpo.etiqueta("costero") is True and stgo.etiqueta("costero") is False
    assert valpo.radio_km is None and stgo.radio_km == 300.0


@pytest.mark.parametrize("texto, formato", [
    ('[{"id": "a", "nombre": "A", "lat": 0}]', "json"),
    ('[{"id": "a", "nombre": "A", "lat": 95, "lng": 0}]', "json"),
    ('[{"id": "a", "nombre": "A", "lat": 1, "lng": 0}, {"id": "a", "nombre": "B", "lat": 1, "lng": 0}]', "json"),
    ("id,nombre,lat\na,A,1\n", "csv"),
    ('{"id": "a"}', "json"),
])
def test_puntos_invalidos(texto, formato):
    with pytest.raises(ValueError):
        leer_puntos(texto, formato)


def test_cli_consultar_imprime_eventos(monkeypatch, capsys):
    fuente = FuenteFalsa("usgs", [reporte(mag=5.2, lugar="Frente a Valparaíso", ahora=datetime.now(timezone.utc))])
    monkeypatch.setattr("sismos_cl.motor.fuentes_por_defecto", lambda config: [fuente])
    assert cli.main(["consultar", "--horas", "48"]) == 0
    salida = capsys.readouterr().out
    assert "1 evento(s)" in salida and "M5.2" in salida and "Frente a Valparaíso" in salida


def test_cli_consultar_falla_si_todas_las_fuentes_fallan(monkeypatch, capsys):
    fuente = FuenteFalsa("usgs")
    fuente.caida = True
    monkeypatch.setattr("sismos_cl.motor.fuentes_por_defecto", lambda config: [fuente])
    assert cli.main(["consultar"]) == 1
    assert "usgs caída" in capsys.readouterr().err


def test_cli_probar_fuentes(monkeypatch, capsys):
    buena, mala = FuenteFalsa("csn", [reporte()]), FuenteFalsa("usgs")
    mala.caida = True
    monkeypatch.setattr(cli, "_fabricas_fuentes", lambda: {"csn": lambda: buena, "usgs": lambda: mala})
    assert cli.main(["probar-fuentes"]) == 0
    salida = capsys.readouterr().out
    assert "csn       ok" in salida and "usgs      NO DISPONIBLE" in salida
    assert cli.main(["probar-fuentes", "nada"]) == 2


def test_cli_config_invalida(monkeypatch, capsys):
    monkeypatch.setenv("SISMOS_CERCANO_RADIO_KM", "lejos")
    assert cli.main(["consultar"]) == 2
    assert "SISMOS_CERCANO_RADIO_KM" in capsys.readouterr().err
