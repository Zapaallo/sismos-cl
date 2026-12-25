"""Pruebas de las fuentes de incendios (CONAF y NASA FIRMS), sin red.

Fixtures en tests/fixtures/incendios:

- ``conaf_incendios_base.json``: respuesta real de la capa ArcGIS de CONAF
  (22-nov-2026), recortada; dos registros editados para tener estados
  activos (lo dice su clave ``_nota``).
- ``firms_viirs_noaa20_sudamerica.csv`` y ``firms_modis_sudamerica.csv``:
  filas reales de los archivos regionales de FIRMS (21/22-nov-2026).
- ``firms_api_viirs_sintetico.csv``: sintético, con el formato de la API de
  áreas (columna ``instrument``), para probar la agrupación.
"""

from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sismos_cl.almacen import Almacen
from sismos_cl.fuentes import conaf, firms
from sismos_cl.fuentes.base import FuenteNoDisponible
from sismos_cl.modelos import EstadoAlerta, TipoAlerta
from sismos_cl.motor import Motor
from sismos_cl.transporte import Respuesta

FIX = Path(__file__).parent / "fixtures" / "incendios"
AHORA = datetime(2026, 11, 22, 20, 15, tzinfo=timezone.utc)


def fx(nombre: str) -> bytes:
    return (FIX / nombre).read_bytes()


class ClienteFalso:
    """Responde con una función url -> Respuesta y registra los pedidos."""

    def __init__(self, responder):
        self.responder = responder
        self.pedidos: list[tuple[str, dict]] = []

    def get(self, url, cabeceras=None):
        self.pedidos.append((url, dict(cabeceras or {})))
        return self.responder(url, dict(cabeceras or {}))


# --------------------------------------------------------------------------- CONAF

def test_conaf_hora_local_a_utc():
    # 2026-11-22 15:15 "UTC" en la capa = 15:15 hora de Chile (verano, UTC-3).
    assert conaf.local_a_utc(1795360500000) == datetime(2026, 11, 22, 18, 15, tzinfo=timezone.utc)
    # En invierno Chile continental es UTC-4.
    julio = int((datetime(2026, 7, 2, 12, 0) - datetime(1970, 1, 1)).total_seconds() * 1000)
    assert conaf.local_a_utc(julio).hour == 16
    assert conaf.local_a_utc(None) is None


def test_conaf_parsear_estados_y_campos():
    alertas = {a.extra["id_conaf"]: a for a in conaf.parsear(json.loads(fx("conaf_incendios_base.json")))}
    assert len(alertas) == 5
    activo = alertas[908989779]
    assert activo.identificador == "conaf-908989779"
    assert activo.tipo == TipoAlerta.INCENDIO
    assert activo.estado == EstadoAlerta.VIGENTE
    assert activo.nivel == "en combate"
    assert activo.titulo == "Incendio forestal «CALLEJON NORTE», Chillán, Ñuble"
    assert activo.emitida == datetime(2026, 11, 22, 18, 15, tzinfo=timezone.utc)
    assert activo.extra["superficie_ha"] == 12.5
    assert activo.extra["provincia"] == "Diguillín"
    area = activo.areas[0]
    assert area.comunas == ("Chillán",) and area.regiones == ("Ñuble",)
    lat, lng, radio = area.circulos[0]
    assert (round(lat, 3), round(lng, 3)) == (-36.53, -71.973)
    assert radio == 0.5   # 12,5 ha -> ~0,2 km, se usa el mínimo
    assert "12.5 ha" in activo.descripcion and "15:15" in activo.descripcion

    assert alertas[908986154].estado == EstadoAlerta.ACTUALIZACION        # Controlado
    extinguido = alertas[908759104]
    assert extinguido.estado == EstadoAlerta.CANCELADA
    assert extinguido.extra["estado_incendio"] == "Extinguido"
    assert extinguido.titulo.startswith("Incendio forestal «PáRQUE ACONCAGUA»")  # así viene de CONAF


def test_conaf_radio_crece_con_superficie():
    assert conaf.radio_km(None) == 0.5
    assert conaf.radio_km(10_000) == pytest.approx(5.64, abs=0.01)   # 100 km²


def test_conaf_estructura_cambiada():
    datos = json.loads(fx("conaf_incendios_base.json"))
    datos["fields"] = [c for c in datos["fields"] if c["name"] != "sup_total"]
    with pytest.raises(FuenteNoDisponible, match="sup_total"):
        conaf.parsear(datos)
    with pytest.raises(FuenteNoDisponible, match="error 400"):
        conaf.parsear({"error": {"code": 400, "message": "Invalid query"}})
    with pytest.raises(FuenteNoDisponible):
        conaf.parsear({"features": [{"attributes": {"nombre": "x"}}]})
    with pytest.raises(FuenteNoDisponible):
        conaf.parsear([])


def test_conaf_estado_desconocido_se_trata_como_activo():
    datos = json.loads(fx("conaf_incendios_base.json"))
    datos["features"][0]["attributes"]["estado"] = "Reactivado"
    a = conaf.parsear(datos)[0]
    assert a.estado == EstadoAlerta.VIGENTE and a.extra["estado_incendio"] == "Reactivado"


def _where(url: str) -> str:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["where"][0]


def test_conaf_consulta_where_cache_y_seguimiento():
    cuerpo = fx("conaf_incendios_base.json")

    def responder(url, cabeceras):
        if cabeceras.get("If-None-Match") == "e1":
            return Respuesta(304, b"", {})
        return Respuesta(200, cuerpo, {"etag": "e1"})

    cliente = ClienteFalso(responder)
    fuente = conaf.FuenteCONAF(cliente, reloj=lambda: AHORA)
    r1 = fuente.consultar()
    assert len(r1.alertas) == 5 and not r1.sin_cambios
    where = _where(cliente.pedidos[0][0])
    # Ventana de 48 h redondeada a la hora, en hora de Chile: 20-nov 20:00 UTC = 17:00 local.
    assert "estado <> 'Extinguido'" in where
    assert "f_inicio >= TIMESTAMP '2026-11-20 17:00:00'" in where
    assert "id IN" not in where
    # Los activos se recuerdan y se piden por id en la consulta siguiente.
    assert fuente._activos == {908989779, 908986154}
    r2 = fuente.consultar()
    assert "id IN (908986154,908989779)" in _where(cliente.pedidos[1][0])
    # Primera vez con esa URL: sin validadores todavía.
    assert "If-None-Match" not in cliente.pedidos[1][1]
    r3 = fuente.consultar()
    assert cliente.pedidos[2][1].get("If-None-Match") == "e1"
    assert r3.sin_cambios and len(r3.alertas) == len(r2.alertas) == 5


def test_conaf_tras_reinicio_vuelve_a_pedir_los_incendios_guardados(tmp_path):
    """Un incendio extinguido durante un corte largo queda fuera de la ventana:
    si no se pide por id, sigue "en combate" para siempre."""
    almacen = Almacen(tmp_path / "s.db")
    cuerpo = json.loads(fx("conaf_incendios_base.json"))
    activa = next(a for a in conaf.parsear(cuerpo) if a.estado == EstadoAlerta.VIGENTE)
    with almacen.sesion() as s:
        s.guardar_alerta(activa, AHORA)
    cliente = ClienteFalso(lambda url, _: Respuesta(200, json.dumps(cuerpo).encode(), {}))
    Motor(almacen, fuentes=[conaf.FuenteCONAF(cliente, reloj=lambda: AHORA)], reloj=lambda: AHORA).paso()
    assert f"id IN ({activa.extra['id_conaf']})" in _where(cliente.pedidos[0][0])


def test_conaf_incendio_borrado_de_la_capa_se_retira(tmp_path):
    almacen = Almacen(tmp_path / "s.db")
    completo = json.loads(fx("conaf_incendios_base.json"))
    ident = next(a.identificador for a in conaf.parsear(completo) if a.estado == EstadoAlerta.VIGENTE)
    sin_el = {**completo, "features": [f for f in completo["features"]
                                      if f"conaf-{f['attributes']['id']}" != ident]}
    vacio = {**completo, "features": []}
    capa = [completo]
    ahora = [AHORA]
    cliente = ClienteFalso(lambda url, _: Respuesta(200, json.dumps(capa[0]).encode(), {}))
    m = Motor(almacen, fuentes=[conaf.FuenteCONAF(cliente, reloj=lambda: ahora[0])], reloj=lambda: ahora[0])

    def pasos(datos, n):
        capa[0] = datos
        salida = []
        for _ in range(n):
            ahora[0] += timedelta(minutes=5)
            salida += m.paso().alertas
        return salida

    pasos(completo, 1)
    assert pasos(vacio, 5) == []                      # capa a medio recargar: no retira nada
    assert pasos(sin_el, 2) == []
    [a] = pasos(sin_el, 1)
    assert (a["identificador"], a["estado"], a["nivel"]) == (ident, "cancelada", "retirado")
    assert ident not in almacen.identificadores_vigentes("conaf")
    assert pasos(sin_el, 3) == []
    [a] = pasos(completo, 1)                          # CONAF lo repuso
    assert (a["identificador"], a["estado"]) == (ident, "vigente")


def _seguir(tmp_path, responder):
    """Motor con un incendio ya guardado; devuelve (paso, vigentes, id)."""
    almacen = Almacen(tmp_path / "s.db")
    activa = next(a for a in conaf.parsear(json.loads(fx("conaf_incendios_base.json")))
                  if a.estado == EstadoAlerta.VIGENTE)
    with almacen.sesion() as s:
        s.guardar_alerta(activa, AHORA)
    ahora = [AHORA]
    m = Motor(almacen, fuentes=[conaf.FuenteCONAF(ClienteFalso(responder), reloj=lambda: ahora[0])],
              reloj=lambda: ahora[0])

    def paso():
        ahora[0] += timedelta(minutes=3)
        return m.paso()
    return paso, lambda: almacen.identificadores_vigentes("conaf"), activa.extra["id_conaf"], almacen


def _capa(cambiar):
    datos = json.loads(fx("conaf_incendios_base.json"))
    datos["features"] = [f for f in (cambiar(f) for f in datos["features"]) if f]
    return json.dumps(datos).encode()


def test_conaf_un_304_no_cuenta_como_otra_ausencia(tmp_path):
    def responder(_url, cabeceras):
        return Respuesta(304, b"", {}) if "If-None-Match" in cabeceras else Respuesta(200, parcial, {"etag": "e1"})

    parcial = _capa(lambda f: f if f["attributes"]["id"] != 908986154 and f["attributes"]["id"] != 908989779 else None)
    paso, vigentes, ident, _ = _seguir(tmp_path, responder)
    for _ in range(8):
        paso()
    assert f"conaf-{ident}" in vigentes()


def test_conaf_registro_ilegible_no_es_un_incendio_borrado(tmp_path):
    def romper(f):
        return {"attributes": {**f["attributes"], "lat": None}} if f["attributes"]["id"] == ident_roto[0] else f

    ident_roto = [908986154]
    paso, vigentes, ident, _ = _seguir(tmp_path, lambda *_: Respuesta(200, _capa(romper), {}))
    ident_roto[0] = ident
    for _ in range(5):
        paso()
    assert f"conaf-{ident}" in vigentes()


def test_conaf_si_no_se_pudo_guardar_el_cierre_se_reintenta(tmp_path, monkeypatch):
    def extinguir(f):
        return {"attributes": {**f["attributes"], "estado": "Extinguido", "f_extincion": None}}

    paso, vigentes, ident, almacen = _seguir(tmp_path, lambda url, _: Respuesta(
        200, _capa(lambda f: extinguir(f) if f"{f['attributes']['id']}" in _where(url) else None), {}))
    with monkeypatch.context() as mp:
        mp.setattr(almacen, "sesion", lambda: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            paso()
    assert f"conaf-{ident}" in vigentes()
    paso()
    assert vigentes() == []


def test_conaf_desde_antiguo_amplia_ventana():
    fuente = conaf.FuenteCONAF(ClienteFalso(lambda u, c: Respuesta(200, b"")), reloj=lambda: AHORA)
    where = fuente.where(AHORA - timedelta(days=5, minutes=30))
    assert "TIMESTAMP '2026-11-17 16:00:00'" in where


def test_conaf_paginacion():
    datos = json.loads(fx("conaf_incendios_base.json"))
    p1 = dict(datos, features=datos["features"][:3], exceededTransferLimit=True)
    p2 = dict(datos, features=datos["features"][3:])

    def responder(url, cabeceras):
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        return Respuesta(200, json.dumps(p2 if q.get("resultOffset") == ["3"] else p1).encode())

    cliente = ClienteFalso(responder)
    r = conaf.FuenteCONAF(cliente, reloj=lambda: AHORA).consultar()
    assert len(cliente.pedidos) == 2 and len(r.alertas) == 5


def test_conaf_errores_http_y_json():
    for respuesta in (Respuesta(503, b"caida"), Respuesta(200, b"<html>mantencion</html>")):
        fuente = conaf.FuenteCONAF(ClienteFalso(lambda u, c, r=respuesta: r), reloj=lambda: AHORA)
        with pytest.raises(FuenteNoDisponible):
            fuente.consultar()


# --------------------------------------------------------------------------- FIRMS

def test_firms_leer_csv_y_confianza():
    focos = firms.leer_csv(fx("firms_modis_sudamerica.csv").decode())
    assert len(focos) == 5 and all(f.sensor == "MODIS" for f in focos)
    assert [f.confianza for f in focos] == ["nominal", "baja", "baja", "nominal", "nominal"]
    assert focos[0].hora == datetime(2026, 11, 21, 8, 2, tzinfo=timezone.utc)
    viirs = firms.leer_csv(fx("firms_api_viirs_sintetico.csv").decode())
    assert {f.confianza for f in viirs} == {"baja", "nominal", "alta"}
    with pytest.raises(FuenteNoDisponible, match="Invalid MAP_KEY"):
        firms.leer_csv("Invalid MAP_KEY.\n")


def test_firms_en_chile():
    assert firms.en_chile(-33.45, -70.66)       # Santiago
    assert firms.en_chile(-53.16, -70.91)       # Punta Arenas
    assert firms.en_chile(-27.12, -109.35)      # Rapa Nui
    assert not firms.en_chile(-32.89, -68.83)   # Mendoza
    assert not firms.en_chile(-38.74, -68.84)   # Neuquén
    assert not firms.en_chile(-19.53, -67.67)   # Bolivia
    assert not firms.en_chile(-34.10, -58.90)   # Buenos Aires


def test_firms_archivos_sin_clave_filtra_y_agrupa():
    rutas = {
        "J1_VIIRS_C2": fx("firms_viirs_noaa20_sudamerica.csv"),
        "MODIS_C6_1": fx("firms_modis_sudamerica.csv"),
    }

    def responder(url, cabeceras):
        for clave, cuerpo in rutas.items():
            if clave in url:
                return Respuesta(200, cuerpo, {"etag": "x"})
        return Respuesta(404, b"")   # Suomi NPP / NOAA-21 caídos: no tapan al resto

    cliente = ClienteFalso(responder)
    madrugada = datetime(2026, 11, 22, 5, 30, tzinfo=timezone.utc)
    fuente = firms.FuenteFIRMS(cliente, reloj=lambda: madrugada, entorno={})
    assert fuente.modo == "archivos"
    r = fuente.consultar()
    assert all("South_America_24h.csv" in u for u, _ in cliente.pedidos)
    assert all("api" not in u for u, _ in cliente.pedidos)
    # Quedan: el foco VIIRS de Santiago sur y el MODIS de Atacama (confianza 46).
    # Fuera: Neuquén y Bolivia (geografía), Chuquicamata (fuente fija),
    # Maule MODIS (confianza 21).
    coords = sorted((round(a.extra["lat"], 2), round(a.extra["lng"], 2)) for a in r.alertas)
    assert coords == [(-33.62, -70.64), (-28.68, -70.61)]
    for a in r.alertas:
        assert a.tipo == TipoAlerta.INCENDIO and a.nivel == "preliminar"
        assert a.extra["confirmado"] is False
        assert "no confirmado" in a.titulo
        assert a.estado == EstadoAlerta.VIGENTE
        assert a.vigente_hasta == datetime.fromisoformat(a.extra["ultima_deteccion"]) + timedelta(hours=24)


def test_firms_api_con_clave_agrupa_y_referencia_union():
    cuerpo = fx("firms_api_viirs_sintetico.csv")
    cliente = ClienteFalso(lambda u, c: Respuesta(200, cuerpo) if "VIIRS_NOAA20" in u else Respuesta(200, b""))
    fuente = firms.FuenteFIRMS(cliente, entorno={"SISMOS_FIRMS_MAP_KEY": "clave-de-prueba"},
                               reloj=lambda: AHORA)
    assert fuente.modo == "api"
    r = fuente.consultar()
    urls = [u for u, _ in cliente.pedidos]
    assert urls[0] == f"{firms.URL_API}/clave-de-prueba/VIIRS_NOAA20_NRT/-76,-56.6,-66.3,-17.4/2"
    assert len(urls) == len(firms.SENSORES_API)
    # 3 focos juntos (2 pasadas) + 1 aislado; el "low" y el de Buenos Aires fuera.
    por_n = sorted(r.alertas, key=lambda a: a.extra["n_focos"])
    assert [a.extra["n_focos"] for a in por_n] == [1, 3]
    grupo = por_n[1]
    assert grupo.estado == EstadoAlerta.ACTUALIZACION and grupo.extra["n_pasadas"] == 2
    assert grupo.identificador == "firms-20261122T1747Z--37.004--72.499"
    assert grupo.extra["confianza_max"] == "alta"
    assert grupo.extra["frp_total_mw"] == pytest.approx(28.7)
    assert grupo.areas[0].circulos[0][2] < 2.0

    # Un foco nuevo entre el grupo y el aislado los une: la alerta resultante
    # conserva el id del más antiguo y referencia al absorbido.
    aislado = por_n[0].identificador
    filas = cuerpo.decode().splitlines()
    # Cadena de focos cada ~1,8 km desde el aislado (-36.2, -71.9) hasta el grupo.
    puntos = [(-36.2 - 0.0135 * k, -71.9 - 0.0101 * k) for k in range(1, 60)]
    extra = [f"{la:.4f},{ln:.4f},340,0.4,0.37,2026-11-22,1900,N20,VIIRS,n,2.0NRT,300,3,D" for la, ln in puntos]
    nuevo = "\n".join([*filas, *extra]).encode()
    cliente.responder = lambda u, c: Respuesta(200, nuevo) if "VIIRS_NOAA20" in u else Respuesta(200, b"")
    r2 = fuente.consultar()
    unido = [a for a in r2.alertas if a.identificador == grupo.identificador]
    assert unido and aislado in unido[0].referencias


def test_firms_clave_no_aparece_en_errores():
    cliente = ClienteFalso(lambda u, c: Respuesta(400, b"Invalid MAP_KEY."))
    fuente = firms.FuenteFIRMS(cliente, map_key="secreta123", reloj=lambda: AHORA)
    with pytest.raises(FuenteNoDisponible) as e:
        fuente.consultar()
    assert "secreta123" not in str(e.value) and "Invalid MAP_KEY" in str(e.value)


def test_firms_desde_antiguo_usa_periodo_mayor():
    fuente = firms.FuenteFIRMS(ClienteFalso(lambda u, c: Respuesta(200, b"")), entorno={},
                               reloj=lambda: AHORA)
    assert all(u.endswith("_48h.csv") for u in fuente.urls(AHORA - timedelta(hours=30)))
    assert all(u.endswith("_7d.csv") for u in fuente.urls(AHORA - timedelta(days=3)))
    con_clave = firms.FuenteFIRMS(map_key="k", reloj=lambda: AHORA)
    assert con_clave.urls(AHORA - timedelta(days=3))[0].endswith("/4")
