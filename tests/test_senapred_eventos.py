"""Fuente ``senapred_eventos`` (eventosByDate de senapred.cl/eventos).

``senapred_web_eventos.json`` es un recorte de una respuesta real del
28-nov-2026 (ver ``_nota`` del archivo).
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sismos_cl.fuentes import senapred_eventos as se
from sismos_cl.fuentes.base import FuenteNoDisponible
from sismos_cl.fuentes.senapred import ENDPOINT_APPSYNC, fecha_senapred
from sismos_cl.modelos import EstadoAlerta, TipoAlerta
from sismos_cl.transporte import Respuesta

FIX = Path(__file__).parent / "fixtures" / "alertas"
AHORA = datetime(2026, 11, 28, 22, 10, tzinfo=timezone.utc)
COGNITO = "https://cognito-identity.us-east-1.amazonaws.com/"


def _items() -> list[dict]:
    datos = json.loads((FIX / "senapred_web_eventos.json").read_text(encoding="utf-8"))
    return datos["data"]["eventosByDate"]["items"]


def _pagina(items, token=None) -> bytes:
    return json.dumps({"data": {"eventosByDate": {"items": items, "nextToken": token}}}).encode("utf-8")


class ClienteAppSync:
    """Cognito anónimo + AppSync falsos. ``paginas`` se entrega en orden (la
    última se repite); cada una es bytes o un código HTTP."""

    def __init__(self, paginas: list):
        self.paginas = list(paginas)
        self.consultas: list[dict] = []

    def post(self, url, cuerpo, cabeceras=None):
        if url == COGNITO:
            op = cabeceras["X-Amz-Target"].rsplit(".", 1)[-1]
            if op == "GetId":
                return Respuesta(200, b'{"IdentityId": "us-east-1:x"}', {})
            return Respuesta(200, json.dumps({"Credentials": {
                "AccessKeyId": "AK", "SecretKey": "SK", "SessionToken": "TK",
                "Expiration": (AHORA + timedelta(hours=1)).timestamp()}}).encode(), {})
        assert url == ENDPOINT_APPSYNC
        self.consultas.append(json.loads(cuerpo))
        valor = self.paginas.pop(0) if len(self.paginas) > 1 else self.paginas[0]
        if isinstance(valor, int):
            return Respuesta(valor, b"", {})
        return Respuesta(200, valor, {})


class Reloj:
    def __init__(self):
        self.ahora = AHORA

    def __call__(self):
        return self.ahora


def _fuente(paginas, **kw):
    reloj = kw.pop("reloj", None) or Reloj()
    return se.FuenteSenapredEventos(cliente=ClienteAppSync(paginas), reloj=reloj, **kw), reloj


def test_fecha_con_fraccion_rara():
    assert fecha_senapred("2026-11-07T20:21:25.2525-03:00") == datetime(2026, 11, 7, 23, 21, 25, tzinfo=timezone.utc)
    assert fecha_senapred("2026-11-16T10:40:04.044-03:00") == datetime(2026, 11, 16, 13, 40, 4, tzinfo=timezone.utc)


def test_convertir_evento_real():
    a = se.convertir_evento(_items()[0])
    assert a.fuente == "senapred_eventos"
    assert a.identificador == "accidente-de-medio-de-transporte-aereo-comuna-de-colina-2026-11-28-13-17-55"
    assert a.titulo == "Accidente de medio de transporte aéreo, comuna de Colina"
    assert a.emitida == datetime(2026, 11, 28, 22, 5, tzinfo=timezone.utc)
    assert a.estado is EstadoAlerta.ACTUALIZACION and a.nivel is None
    assert a.tipo is TipoAlerta.EMERGENCIA
    assert a.url == "https://senapred.cl/evento/" + a.identificador
    assert a.descripcion.startswith("De acuerdo con la información") and "<" not in a.descripcion
    assert a.areas[0].regiones == ("Metropolitana",) and a.areas[0].comunas == ("Colina",)
    assert a.extra["id_senapred"] == "b5b2edb1-4e54-4aea-954b-1ad70ca20388"
    assert a.extra["version_anterior"] == "833b2efd-f218-48bc-9e6e-9c7e344e3085"
    assert a.extra["tipo_evento"] == "Otros" and a.extra["oficial"] is True
    assert a.extra["regiones"] == ["Región Metropolitana de Santiago"]
    assert a.extra["creado"] == "2026-11-28T22:11:57.307Z"


def test_primera_version_es_vigente_y_cierre_es_cancelada():
    por_url = {it["urlAccess"]: se.convertir_evento(it) for it in _items()}
    pintana = next(a for u, a in por_url.items() if "la-pintana" in u)
    assert pintana.estado is EstadoAlerta.VIGENTE and pintana.extra["version_anterior"] is None
    remocion = next(a for u, a in por_url.items() if u.startswith("remocion"))
    assert remocion.estado is EstadoAlerta.CANCELADA and remocion.extra["motivo_baja"] == "cierre"
    # El paréntesis no se cuela en la comuna.
    assert remocion.areas[0].comunas == ("San José de Maipo",)


def test_tipos():
    tipos = {it["urlAccess"].split("-")[0]: se.convertir_evento(it).tipo for it in _items()}
    assert tipos["sismo"] is TipoAlerta.EMERGENCIA
    assert tipos["incendio"] is TipoAlerta.INCENDIO
    assert tipos["inundacion"] is TipoAlerta.METEOROLOGICA
    assert tipos["monitoreo"] is TipoAlerta.METEOROLOGICA   # "Otros" con título meteorológico
    assert tipos["remocion"] is TipoAlerta.EMERGENCIA
    assert se.tipo_evento("Sismo", "Sismo sin riesgo de tsunami") is TipoAlerta.EMERGENCIA
    assert se.tipo_evento("Tsunami", "") is TipoAlerta.TSUNAMI
    assert se.tipo_evento("Otros", "Evacuación preventiva") is TipoAlerta.EVACUACION


def test_sin_url_access_se_descarta():
    it = dict(_items()[0], urlAccess=" ")
    assert se.convertir_evento(it) is None


def test_consulta_y_ventana():
    f, _ = _fuente([_pagina(_items())])
    r = f.consultar()
    v = f.cliente.consultas[0]["variables"]
    assert v["type"] == "Evento" and v["filter"]["isActive"] == {"eq": True}
    assert v["fechaHora"]["between"] == ["2026-11-21T19:10:00", "2026-11-29T19:10:00"]
    assert "eventosByDate" in f.cliente.consultas[0]["query"]
    # Ventana de 7 días: quedan fuera Inundación (20-nov) y Santo Domingo (7-nov).
    assert len(r.alertas) == 5


def test_pagina_vacia_con_token_sigue():
    items = _items()
    f, _ = _fuente([_pagina([], "t1"), _pagina(items[:2], "t2"), _pagina(items[2:])])
    r = f.consultar()
    assert len(f.cliente.consultas) == 3
    assert [c["variables"]["nextToken"] for c in f.cliente.consultas] == [None, "t1", "t2"]
    assert len(r.alertas) == 5


def test_paginacion_cortada_no_cuenta_ausencias():
    items = _items()
    f, reloj = _fuente([_pagina(items)], max_paginas=1)
    f.consultar()
    f.cliente.paginas = [_pagina([], "sigue")]
    for _ in range(3):
        reloj.ahora += timedelta(minutes=5)
        assert f.consultar().alertas == []


def test_cancela_tras_dos_ausencias():
    items = _items()
    colina = items[0]["urlAccess"]
    f, reloj = _fuente([_pagina(items)])
    f.consultar()
    f.cliente.paginas = [_pagina(items[1:])]
    reloj.ahora += timedelta(minutes=5)
    assert colina not in {a.identificador for a in f.consultar().alertas}
    reloj.ahora += timedelta(minutes=5)
    canceladas = [a for a in f.consultar().alertas if a.identificador == colina]
    assert len(canceladas) == 1
    assert canceladas[0].estado is EstadoAlerta.CANCELADA and canceladas[0].extra["motivo_baja"] == "ausente"
    reloj.ahora += timedelta(minutes=5)
    assert colina not in {a.identificador for a in f.consultar().alertas}


def test_respuesta_vacia_no_cuenta_ausencias():
    f, reloj = _fuente([_pagina(_items())])
    f.consultar()
    f.cliente.paginas = [_pagina([])]
    for _ in range(3):
        reloj.ahora += timedelta(minutes=5)
        assert f.consultar().alertas == []


def test_fuera_de_ventana_se_olvida_sin_cancelar():
    pintana = copy.deepcopy(next(it for it in _items() if "la-pintana" in it["urlAccess"]))
    f, reloj = _fuente([_pagina([pintana])])
    assert [a.estado for a in f.consultar().alertas] == [EstadoAlerta.VIGENTE]
    otro = dict(_items()[0])
    f.cliente.paginas = [_pagina([otro])]
    reloj.ahora += timedelta(days=1)   # La Pintana (21-nov 22:25Z) sale de la ventana
    for _ in range(3):
        reloj.ahora += timedelta(minutes=5)
        assert all(a.estado is not EstadoAlerta.CANCELADA for a in f.consultar().alertas)
    assert pintana["urlAccess"] not in f._seguidas


def test_nueva_version_es_actualizacion():
    it = copy.deepcopy(next(it for it in _items() if "la-pintana" in it["urlAccess"]))
    f, reloj = _fuente([_pagina([it])])
    assert f.consultar().alertas[0].estado is EstadoAlerta.VIGENTE
    nueva = dict(it, id="nuevo-id", parentId=it["id"], fechaHora="2026-11-22T10:00:00.000-03:00")
    f.cliente.paginas = [_pagina([nueva])]
    reloj.ahora += timedelta(minutes=5)
    a = f.consultar().alertas[0]
    assert a.identificador == it["urlAccess"] and a.estado is EstadoAlerta.ACTUALIZACION
    assert a.extra["version_anterior"] == it["id"] and a.extra["id_senapred"] == "nuevo-id"


def test_intervalo_y_cache():
    f, _ = _fuente([_pagina(_items())])
    assert f.intervalo_s == 300.0
    assert se.FuenteSenapredEventos(intervalo_s=1).intervalo_s == 60.0
    f.consultar()
    assert f.consultar().sin_cambios is True
    assert len(f.cliente.consultas) == 1


@pytest.mark.parametrize("respuesta", [
    json.dumps({"errors": [{"message": "Validation error"}]}).encode(),
    json.dumps({"data": {"alertasByDate": {"items": []}}}).encode(),
    500,
])
def test_errores_no_disponible(respuesta):
    f, _ = _fuente([respuesta])
    with pytest.raises(FuenteNoDisponible):
        f.consultar()
