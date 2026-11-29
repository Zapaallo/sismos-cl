"""Pruebas del cableo de validación servida (sismos_cl/servicio/validar.py)."""

from __future__ import annotations

from datetime import datetime, timezone

from sismos_cl.servicio import validar


def _alerta(**kw) -> dict:
    base = {
        "tipo": "tsunami", "fuente": "shoa", "identificador": "snam-1",
        "titulo": "Alerta de tsunami", "nivel": "alerta",
        "emitida": "2026-11-29T12:00:00Z",
        "areas": [{"descripcion": "", "regiones": [], "comunas": [], "circulos": [], "poligonos": []}],
        "extra": {"epicentro": [-30.0, -71.5]},
    }
    base.update(kw)
    return base


class AlmacenFalso:
    """Registra la ventana con que se piden los eventos y devuelve los dados."""

    def __init__(self, eventos):
        self.eventos = eventos
        self.pedidos = []

    def listar_eventos(self, desde, hasta=None, min_magnitud=None, limite=100):
        self.pedidos.append((desde, hasta, min_magnitud))
        return list(self.eventos), None


AHORA = datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc)   # 6 h después del aviso


def test_respaldo_tsunami_se_ancla_en_emitida_no_en_ahora():
    # Sismo M7.5 diez minutos antes del aviso (11:50), con el aviso de las 12:00.
    sismo = {"id": 5, "hora": "2026-11-29T11:50:00Z", "lat": -30.0, "lng": -71.5,
             "magnitud": 7.5, "magnitud_maxima": 7.5}
    alm = AlmacenFalso([sismo])
    r = validar.anotar_validacion(_alerta(), AHORA, alm)
    # La ventana se pidió alrededor de las 12:00 (emitida), no de las 18:00 (ahora).
    desde, hasta, _ = alm.pedidos[0]
    assert desde < datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc) <= hasta
    assert hasta < AHORA
    assert r["respaldada_por_sismo"] is True and r["respaldo_sismico"]["magnitud"] == 7.5


def test_validacion_no_revienta_si_el_almacen_falla():
    class AlmacenRoto:
        def listar_eventos(self, *a, **k):
            raise RuntimeError("db caída")

    r = validar.anotar_validacion(_alerta(), AHORA, AlmacenRoto())
    assert "respaldada_por_sismo" not in r   # el cruce falló, pero no tumbó la alerta
    assert r["sana"] is True


def test_no_tsunami_no_consulta_eventos():
    alm = AlmacenFalso([])
    r = validar.anotar_validacion(_alerta(tipo="incendio", nivel="en combate"), AHORA, alm)
    assert alm.pedidos == [] and "respaldada_por_sismo" not in r
