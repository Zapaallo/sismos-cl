"""Relevancia de alertas oficiales para los puntos de interés."""

from __future__ import annotations

import json
import warnings

import pytest
from apoyo import AHORA, SANTIAGO, VALPARAISO, FuenteFalsa

from sismos_cl.almacen import Almacen
from sismos_cl.config import Config
from sismos_cl.geo import distancia_km
from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta
from sismos_cl.motor import Motor
from sismos_cl.reglas import PuntoInteres
from sismos_cl.relevancia import ConfigRelevancia, afectados_de_alerta, con_relevancia, es_confirmada

# Puntos genéricos (ciudades), sin datos de nadie.
VINA = PuntoInteres("vina", "Viña del Mar", -33.02, -71.55,
                    etiquetas={"region": "Valparaíso", "comuna": "Viña del Mar"})
TALCA = PuntoInteres("talca", "Talca", -35.43, -71.66, etiquetas={"region": "Región del Maule"})
STGO = PuntoInteres("stgo", "Santiago", -33.45, -70.66, etiquetas={"regiones": ["Metropolitana"]})
INTERIOR = PuntoInteres("interior", "Interior", -33.25, -71.30, etiquetas={"costero": False})
PUNTOS = [VINA, TALCA, STGO, INTERIOR]


def alerta(tipo=TipoAlerta.INCENDIO, areas=(), fuente="conaf", **kw) -> Alerta:
    return Alerta(fuente=fuente, identificador=kw.pop("identificador", "a1"), tipo=tipo,
                  estado=EstadoAlerta.VIGENTE, titulo="Alerta de prueba", emitida=AHORA, areas=areas, **kw)


def ids(afectados):
    return [a["punto_id"] for a in afectados]


def test_circulo_con_margen_por_tipo():
    # Incendio a ~10 km de Viña, radio 2 km: dentro del margen de 15 km.
    centro = (-33.11, -71.55)
    d = distancia_km(VINA.lat, VINA.lng, *centro)
    a = alerta(areas=(Area(circulos=((*centro, 2.0),)),))
    afectados = afectados_de_alerta(a, PUNTOS)
    assert ids(afectados) == ["vina"]
    assert afectados[0] == {"punto_id": "vina", "nombre": "Viña del Mar", "distancia_km": round(d - 2.0, 1),
                       "motivos": ["circulo"]}
    # Una emergencia con el mismo círculo (margen 0) no alcanza a Viña.
    assert afectados_de_alerta(alerta(tipo=TipoAlerta.EMERGENCIA, areas=a.areas), PUNTOS) == []
    # Dentro del círculo: distancia 0.
    grande = alerta(tipo=TipoAlerta.EMERGENCIA, areas=(Area(circulos=((*centro, 20.0),)),))
    assert afectados_de_alerta(grande, [VINA])[0]["distancia_km"] == 0.0


def test_foco_firms_margen_menor_y_no_confirmado():
    centro = (-33.11, -71.55)   # ~10 km de Viña
    foco = alerta(fuente="firms", areas=(Area(circulos=((*centro, 0.5),)),), nivel="preliminar",
                  extra={"confirmado": False})
    assert not es_confirmada(foco)
    assert afectados_de_alerta(foco, [VINA]) == []          # margen 5 km
    cerca = alerta(fuente="firms", areas=(Area(circulos=((-33.04, -71.55, 0.5),)),), extra={"confirmado": False})
    assert ids(afectados_de_alerta(cerca, [VINA])) == ["vina"]
    datos = con_relevancia({"tipo": "incendio", "extra": {"confirmado": False}, "areas": []}, [VINA])
    assert datos["confirmada"] is False and datos["relevante"] is False and datos["afectados"] == []
    assert es_confirmada(alerta(extra={"confirmado": True})) and es_confirmada(alerta())


def test_poligono_dentro_y_cerca_del_borde():
    # Cuadrado (lng, lat) alrededor de Viña; Santiago fuera y lejos.
    cuadrado = ((-71.6, -33.1), (-71.5, -33.1), (-71.5, -32.9), (-71.6, -32.9))
    a = alerta(tipo=TipoAlerta.METEOROLOGICA, areas=(Area(poligonos=(cuadrado,)),))
    afectados = afectados_de_alerta(a, PUNTOS)
    assert ids(afectados) == ["vina"]
    assert afectados[0]["distancia_km"] == 0.0 and afectados[0]["motivos"] == ["poligono"]
    # Punto a ~5 km al este del borde: afectado solo con margen >= 5 km.
    afuera = PuntoInteres("e", "Este", -33.0, -71.45)
    assert afectados_de_alerta(a, [afuera]) == []
    cfg = ConfigRelevancia(margen_otras_km=8)
    r = afectados_de_alerta(a, [afuera], cfg)
    assert ids(r) == ["e"] and 4.0 < r[0]["distancia_km"] < 5.5


def test_por_nombre_de_region_y_comuna_sin_tildes():
    a = alerta(tipo=TipoAlerta.EVACUACION, fuente="senapred_telegram",
               areas=(Area(descripcion="Maule", regiones=("MAULE",)),))
    r = afectados_de_alerta(a, PUNTOS)
    assert r == [{"punto_id": "talca", "nombre": "Talca", "distancia_km": None, "motivos": ["region"]}]
    b = alerta(tipo=TipoAlerta.EMERGENCIA, areas=(Area(regiones=("Región de Valparaíso", "Región Metropolitana"),
                                                       comunas=("vina del mar",)),))
    r = afectados_de_alerta(b, PUNTOS)
    # Con límites comunales: la comuna reconocida acota el área (las regiones solo desambiguan).
    assert r == [{"punto_id": "vina", "nombre": "Viña del Mar", "distancia_km": 0.0, "motivos": ["comuna"]}]
    # Dict tal como lo guarda el almacén.
    d = {"tipo": "emergencia", "areas": [{"descripcion": None, "poligonos": [], "circulos": [],
                                          "regiones": [], "comunas": ["Comuna de Viña del Mar"]}]}
    assert ids(afectados_de_alerta(d, PUNTOS)) == ["vina"]


def test_por_nombre_sin_datos_de_comunas(sin_division):
    """Sin el GeoJSON de comunas: todo por etiquetas, como antes."""
    b = alerta(tipo=TipoAlerta.EMERGENCIA, areas=(Area(regiones=("Región de Valparaíso", "Región Metropolitana"),
                                                       comunas=("vina del mar",)),))
    r = afectados_de_alerta(b, PUNTOS)
    assert ids(r) == ["stgo", "vina"]   # mismo orden (sin distancia): por nombre
    assert r[1]["motivos"] == ["region", "comuna"] and r[1]["distancia_km"] is None
    d = {"tipo": "emergencia", "areas": [{"regiones": [], "comunas": ["Comuna de Viña del Mar"]}]}
    assert ids(afectados_de_alerta(d, PUNTOS)) == ["vina"]
    # Un punto sin etiquetas no se puede ubicar.
    assert afectados_de_alerta(alerta(areas=(Area(regiones=("Valparaíso",)),)), [INTERIOR]) == []


def test_lugar_deducido_de_coordenadas():
    # INTERIOR no trae etiquetas de lugar: cae en Casablanca (Valparaíso).
    reg = alerta(tipo=TipoAlerta.EVACUACION, areas=(Area(regiones=("Región de Valparaíso",)),))
    r = afectados_de_alerta(reg, [INTERIOR, TALCA])
    assert r == [{"punto_id": "interior", "nombre": "Interior", "distancia_km": None, "motivos": ["region"]}]
    com = alerta(tipo=TipoAlerta.EVACUACION, areas=(Area(comunas=("Casablanca",), regiones=("Valparaíso",)),))
    assert afectados_de_alerta(com, [INTERIOR]) == [
        {"punto_id": "interior", "nombre": "Interior", "distancia_km": 0.0, "motivos": ["comuna"]}]


def test_comuna_con_margen_y_alias():
    # Plaza de Armas de Santiago está en "Santiago Centro"; Providencia queda fuera con margen 0.
    plaza = PuntoInteres("plaza", "Plaza de Armas", -33.4378, -70.6504)
    afuera = PuntoInteres("prov", "Providencia", -33.4300, -70.6000)    # ~2-3 km del límite de Santiago
    a = alerta(tipo=TipoAlerta.EMERGENCIA, areas=(Area(comunas=("Santiago Centro",)),))
    assert ids(afectados_de_alerta(a, [plaza, afuera])) == ["plaza"]
    r = afectados_de_alerta(a, [plaza, afuera], ConfigRelevancia(margen_otras_km=10))
    assert ids(r) == ["plaza", "prov"] and r[1]["motivos"] == ["comuna"] and 0 < r[1]["distancia_km"] <= 10
    # Incendio por nombre de comuna: margen de incendio (15 km).
    inc = alerta(areas=(Area(comunas=("Santiago",)),))
    assert ids(afectados_de_alerta(inc, [plaza, afuera])) == ["plaza", "prov"]
    # Etiqueta explícita de comuna aunque las coordenadas caigan fuera: coincide, con la distancia real.
    etiquetado = PuntoInteres("e", "Etiquetado", -33.4300, -70.6000, etiquetas={"comuna": "Santiago"})
    r = afectados_de_alerta(a, [etiquetado])
    assert ids(r) == ["e"] and r[0]["distancia_km"] > 0
    # Comuna desconocida: por etiqueta, sin distancia.
    raro = alerta(tipo=TipoAlerta.EMERGENCIA, areas=(Area(comunas=("Villa Inexistente",)),))
    p = PuntoInteres("x", "X", -33.0, -71.0, etiquetas={"comuna": "Villa Inexistente"})
    assert afectados_de_alerta(raro, [p])[0]["distancia_km"] is None


def test_sin_geometria_ni_nombres_y_tsunami():
    assert afectados_de_alerta(alerta(areas=(Area(descripcion="algo"),)), PUNTOS) == []
    assert afectados_de_alerta(alerta(), PUNTOS) == []
    assert afectados_de_alerta(alerta(areas=(Area(regiones=("Maule",)),)), []) == []
    # Tsunami sin geometría (zona "CHILE" de PTWC): ninguno, aunque coincida el nombre.
    t = alerta(tipo=TipoAlerta.TSUNAMI, fuente="ptwc", areas=(Area(descripcion="CHILE", regiones=("Maule",)),))
    assert afectados_de_alerta(t, PUNTOS) == []
    # Tsunami con geometría: se usa el margen; un punto no costero queda fuera.
    con_geo = alerta(tipo=TipoAlerta.TSUNAMI, areas=(Area(circulos=((-33.1, -71.5, 50.0),)),))
    assert ids(afectados_de_alerta(con_geo, PUNTOS)) == ["vina"]


def test_orden_y_limite():
    puntos = [PuntoInteres(f"p{i}", f"P{i}", -33.0 - i * 0.01, -71.5) for i in range(30)]
    a = alerta(tipo=TipoAlerta.EMERGENCIA, areas=(Area(circulos=((-33.5, -71.5, 1.0),)),))
    r = afectados_de_alerta(a, puntos, ConfigRelevancia(margen_otras_km=100))
    assert len(r) == 20
    assert [x["distancia_km"] for x in r] == sorted(x["distancia_km"] for x in r)
    assert r[0]["punto_id"] == "p29"


def test_config_relevancia_desde_entorno():
    cfg = Config.desde_entorno({"SISMOS_RELEVANCIA_MARGEN_INCENDIO_KM": "30",
                                "SISMOS_RELEVANCIA_MAX_AFECTADOS": "5"}).relevancia()
    assert cfg.margen_incendio_km == 30 and cfg.max_afectados == 5 and cfg.margen_foco_km == 5


def test_difusion_sse_webhook_y_api_incluyen_afectados(tmp_path, reloj):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    with warnings.catch_warnings():   # Starlette avisa que prefiere httpx2; httpx sigue funcionando
        warnings.filterwarnings("ignore", message=".*httpx2")
        from fastapi.testclient import TestClient
    from sismos_cl.servicio.ajustes import AjustesServicio
    from sismos_cl.servicio.app import crear_app

    fuente = FuenteFalsa("usgs")
    motor = Motor(Almacen(tmp_path / "s.db"), fuentes=[fuente], puntos=[SANTIAGO, VALPARAISO], config=Config(),
                  reloj=reloj)
    pedidos = []

    def enviar(url, cuerpo, cabeceras, timeout):
        pedidos.append(json.loads(cuerpo))
        return 200

    app = crear_app(Config(ruta_db=motor.almacen.ruta),
                    ajustes=AjustesServicio(sse_duracion_max_s=0.5, webhooks=("https://receptor.example/x",),
                                            webhook_secreto="s"),
                    motor=motor, iniciar_motor=False, reloj=reloj, enviar_webhook=enviar)
    # Las alertas llegan con el servicio ya armado (las previas se registran sin webhooks).
    fuente.alertas = [
        alerta(identificador="inc", areas=(Area(circulos=((-33.10, -71.60, 1.0),)),)),
        alerta(identificador="foco", fuente="firms", areas=(Area(circulos=((-20.0, -69.0, 0.4),)),),
               extra={"confirmado": False}),
    ]
    motor.paso()
    with TestClient(app) as c:
        eventos = []
        with c.stream("GET", "/stream", params={"desde": "x0"}) as r:
            for linea in r.iter_lines():
                if linea.startswith("data: ") and '"identificador"' in linea:
                    eventos.append(json.loads(linea[6:]))
        api = c.get("/alertas").json()["alertas"]
    app.state.webhooks.procesar()

    por_id = {e["identificador"]: e for e in eventos}
    inc, foco = por_id["inc"], por_id["foco"]
    assert inc["relevante"] is True and inc["confirmada"] is True
    assert ids(inc["afectados"]) == ["valpo"] and inc["afectados"][0]["motivos"] == ["circulo"]
    assert foco["relevante"] is False and foco["confirmada"] is False and foco["afectados"] == []
    assert {a["identificador"]: a["relevante"] for a in api} == {"inc": True, "foco": False}
    assert {p["datos"]["identificador"]: p["datos"]["afectados"] for p in pedidos}["inc"] == inc["afectados"]
