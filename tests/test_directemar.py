"""Pruebas de la fuente DIRECTEMAR (avisos meteorológicos de la Armada).

Sin red: los fixtures en tests/fixtures/alertas están en latin-1, como los
publica web.directemar.cl (muestras recortadas con la misma estructura real).
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from sismos_cl.fuentes import directemar
from sismos_cl.fuentes.base import FuenteNoDisponible
from sismos_cl.modelos import EstadoAlerta, TipoAlerta
from sismos_cl.transporte import Respuesta

FIX = Path(__file__).parent / "fixtures" / "alertas"
AHORA = datetime(2026, 11, 29, 15, 0, 0, tzinfo=timezone.utc)
# Fecha HTTP (Last-Modified) de ejemplo.
LM = "Sat, 28 Nov 2026 11:00:00 GMT"
LM_UTC = datetime(2026, 11, 28, 11, 0, 0, tzinfo=timezone.utc)


def fx(nombre: str) -> bytes:
    return (FIX / nombre).read_bytes()


class ClienteFalso:
    """Responde según un dict url -> ``Respuesta`` | lista de ``Respuesta`` (una
    por pedido, la última se repite) | excepción (se lanza, como un corte de
    red). Lo que no esté devuelve 404."""

    def __init__(self, rutas: dict):
        self.rutas = rutas
        self.pedidos: list[tuple[str, dict]] = []

    def get(self, url, cabeceras=None):
        self.pedidos.append((url, dict(cabeceras or {})))
        valor = self.rutas.get(url)
        if isinstance(valor, list):
            valor = valor.pop(0) if len(valor) > 1 else valor[0]
        if isinstance(valor, BaseException):
            raise valor
        return valor if valor is not None else Respuesta(404)


def resp(nombre: str, last_modified: str = LM) -> Respuesta:
    return Respuesta(200, fx(nombre), {"last-modified": last_modified, "etag": f'"{nombre}"'})


def fuente(rutas: dict) -> directemar.FuenteDirectemar:
    return directemar.FuenteDirectemar(cliente=ClienteFalso(rutas), urls=dict(directemar.URLS),
                                       reloj=lambda: AHORA)


# --------------------------------------------------------------------------- helpers puros

def test_parsear_especial():
    texto = directemar._decodificar(fx("directemar_especial.txt"))
    a = directemar.parsear_aviso(texto, "especial", LM_UTC, directemar.URLS["especial"], AHORA)
    assert a.fuente == "directemar"
    assert a.identificador == "directemar-especial"
    assert a.tipo is TipoAlerta.METEOROLOGICA
    assert a.estado is EstadoAlerta.VIGENTE
    assert "VIENTO FUERTE SUR" in a.titulo and "VALIDO" not in a.titulo
    assert a.extra["zona"] == "ARCHIPIELAGO JUAN FERNANDEZ"
    assert a.areas[0].descripcion == "ARCHIPIELAGO JUAN FERNANDEZ"
    assert a.areas[0].comunas == () and a.areas[0].circulos == ()   # costa afuera, sin comuna
    assert a.emitida == datetime(2026, 11, 28, 11, 0, tzinfo=timezone.utc)
    assert a.vigente_hasta == datetime(2026, 12, 2, 2, 0, tzinfo=timezone.utc)
    assert a.extra["boletin"] == "45"
    assert a.extra["oficial"] is True


def test_decodifica_latin1():
    # La tilde de "VALPARAÍSO" (0xCD en latin-1) debe leerse bien.
    a = directemar.parsear_aviso(directemar._decodificar(fx("directemar_especial.txt")),
                                 "especial", LM_UTC, "u", AHORA)
    assert "VALPARAÍSO" in a.descripcion


@pytest.mark.parametrize("texto", [
    "SIN AVISOS VIGENTES",
    "sin avisos vigentes / no current warnings",
    "﻿SIN AVISOS VIGENTEGS\nNO CURRENT WARNINGS",   # errata + BOM
    "   No Current Warnings  ",
])
def test_es_sin_avisos_tolerante(texto):
    assert directemar.es_sin_avisos(texto)
    assert directemar.parsear_aviso(texto, "especial", LM_UTC, "u", AHORA) is None


def test_valido_ausente_usa_last_modified():
    # El fixture 'temporal' no trae frase VALIDO: emitida = Last-Modified, sin fin.
    a = directemar.parsear_aviso(directemar._decodificar(fx("directemar_temporal.txt")),
                                 "temporal", LM_UTC, "u", AHORA)
    assert a.emitida == LM_UTC
    assert a.vigente_hasta is None
    assert a.extra["valido_desde"] is None and a.extra["valido_hasta"] is None


# --------------------------------------------------------------------------- fuente

def test_fuente_emite_solo_archivos_con_aviso():
    f = fuente({
        directemar.URLS["especial"]: resp("directemar_especial.txt"),
        directemar.URLS["maltiempo"]: resp("directemar_sin_avisos.txt"),
        directemar.URLS["temporal"]: resp("directemar_sin_avisos.txt"),
    })
    alertas = f.consultar().alertas
    assert [a.identificador for a in alertas] == ["directemar-especial"]
    assert alertas[0].estado is EstadoAlerta.VIGENTE


def test_cancela_cuando_el_aviso_se_limpia():
    f = fuente({
        directemar.URLS["especial"]: [resp("directemar_especial.txt", "Sat, 28 Nov 2026 11:00:00 GMT"),
                                      resp("directemar_sin_avisos.txt", "Mon, 30 Nov 2026 12:00:00 GMT")],
        directemar.URLS["maltiempo"]: resp("directemar_sin_avisos.txt"),
        directemar.URLS["temporal"]: resp("directemar_sin_avisos.txt"),
    })
    (a1,) = f.consultar().alertas
    assert a1.estado is EstadoAlerta.VIGENTE
    (a2,) = f.consultar().alertas
    assert a2.identificador == "directemar-especial"
    assert a2.estado is EstadoAlerta.CANCELADA
    assert a2.extra["motivo_baja"] == "sin_avisos"
    # Ya cancelada: no se vuelve a cancelar.
    assert f.consultar().alertas == []


def test_un_archivo_falla_devuelve_los_otros():
    f = fuente({
        directemar.URLS["especial"]: resp("directemar_especial.txt"),
        directemar.URLS["maltiempo"]: Respuesta(500, b"error"),
        directemar.URLS["temporal"]: resp("directemar_maltiempo.txt"),
    })
    alertas = f.consultar().alertas
    assert {a.identificador for a in alertas} == {"directemar-especial", "directemar-temporal"}


def test_todos_fallan_fuente_no_disponible():
    f = fuente({
        directemar.URLS["especial"]: Respuesta(503, b""),
        directemar.URLS["maltiempo"]: FuenteNoDisponible("sin red"),
        directemar.URLS["temporal"]: Respuesta(403, b""),
    })
    with pytest.raises(FuenteNoDisponible, match="DIRECTEMAR"):
        f.consultar()


# --------------------------------------------------------------------------- regresión

def test_fecha_usa_hora_local_no_mezcla_mes_utc():
    """A fin de mes el grupo UTC cae en el día 1 del mes siguiente: la vigencia
    debe salir de la HORA LOCAL (NOV 30 23:00 Chile = DIC 01 02:00 UTC), no del
    mes local pegado al día UTC."""
    t = ("A.-AVISO DE MAL TIEMPO EN GOLFO DE PENAS. VALIDO DESDE NOV 290800 HORA "
         "LOCAL (291100 UTC) HASTA NOV 302300 HORA LOCAL (010200 UTC).")
    a = directemar.parsear_aviso(t, "maltiempo", LM_UTC, "u", AHORA)
    assert a.vigente_hasta == datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc)
    assert a.emitida == datetime(2026, 11, 29, 11, 0, tzinfo=timezone.utc)


def test_fecha_salto_de_anio_dic_a_ene():
    a2 = datetime(2026, 12, 31, 23, 0, tzinfo=timezone.utc)
    t = "A.-AVISO ESPECIAL EN CHILOE. VALIDO DESDE DIC 312200 HORA LOCAL (010100 UTC) HASTA ENE 021200 HORA LOCAL."
    a = directemar.parsear_aviso(t, "especial", a2, "u", a2)
    assert a.emitida == datetime(2027, 1, 1, 1, 0, tzinfo=timezone.utc)


def test_centinela_singular_y_bom():
    assert directemar.parsear_aviso("SIN AVISO VIGENTE / NO CURRENT WARNING", "especial", LM_UTC, "u", AHORA) is None
    assert directemar.parsear_aviso("﻿SIN AVISOS VIGENTEGS", "temporal", LM_UTC, "u", AHORA) is None


def test_aviso_activo_con_sin_avisos_en_otra_seccion_sigue_vigente():
    t = ("A.-AVISO DE MAREJADAS EN ARCHIPIELAGO JUAN FERNANDEZ. VALIDO DESDE NOV "
         "280800 HORA LOCAL (281100 UTC) HASTA DIC 012300 HORA LOCAL (020200 UTC). "
         "B.-RESTO DEL LITORAL SIN AVISOS VIGENTES.")
    a = directemar.parsear_aviso(t, "especial", LM_UTC, "u", AHORA)
    assert a is not None and a.estado is EstadoAlerta.VIGENTE
    assert a.extra["zona"] == "ARCHIPIELAGO JUAN FERNANDEZ"


def test_basura_sin_encabezado_lanza_valueerror():
    for basura in (b"<html>mantencion</html>", b"", b"   \n  "):
        with pytest.raises(ValueError):
            directemar.parsear_aviso(directemar._decodificar(basura), "especial", LM_UTC, "u", AHORA)


def test_consultar_basura_no_emite_y_cuenta_como_fallo():
    """Dos archivos con página de error (basura) y uno con aviso: sale solo el
    aviso; la basura no emite alerta falsa."""
    f = fuente({
        directemar.URLS["especial"]: resp("directemar_especial.txt"),
        directemar.URLS["maltiempo"]: Respuesta(200, b"<html>Servicio en mantencion</html>",
                                                 {"last-modified": LM}),
        directemar.URLS["temporal"]: Respuesta(200, b"", {"last-modified": LM}),
    })
    alertas = f.consultar().alertas
    assert [a.identificador for a in alertas] == ["directemar-especial"]


def test_consultar_todo_basura_fuente_no_disponible():
    f = fuente({u: Respuesta(200, b"<html>error</html>", {"last-modified": LM})
                for u in directemar.URLS.values()})
    with pytest.raises(FuenteNoDisponible, match="DIRECTEMAR"):
        f.consultar()
