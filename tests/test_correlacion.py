"""Agrupación de reportes en eventos (correcciones de la revisión)."""

from apoyo import reporte

from sismos_cl import correlacion
from sismos_cl.correlacion import ParametrosCorrelacion, agrupar, asignar_eventos, clave


def ids(grupos):
    return sorted(sorted(f"{r.fuente}:{r.id_fuente}" for r in g) for g in grupos)


def test_mismo_sismo_de_dos_fuentes_es_un_grupo_y_manda_la_csn():
    u = reporte("usgs", "us1", mag=5.0)
    c = reporte("csn", "c1", segundos=-290, lat=-33.1, lng=-71.5, mag=5.3)
    grupos = agrupar([u, c])
    assert ids(grupos) == [["csn:c1", "usgs:us1"]]
    assert correlacion.principal(grupos[0]) == c


def test_a_dos_reportes_de_la_misma_fuente_nunca_comparten_grupo():
    # Idénticos en todo salvo el id: siguen siendo dos sismos para la CSN.
    a = reporte("csn", "c1")
    b = reporte("csn", "c2")
    assert ids(agrupar([a, b])) == [["csn:c1"], ["csn:c2"]]


def test_a_ni_siquiera_a_traves_de_otra_fuente():
    """Sin enlace completo, c1-us1-c2 terminaría juntando dos reportes CSN."""
    c1 = reporte("csn", "c1", segundos=-300)
    c2 = reporte("csn", "c2", segundos=-240)
    u = reporte("usgs", "us1", segundos=-270)
    grupos = agrupar([c1, c2, u])
    for g in grupos:
        fuentes = [r.fuente for r in g]
        assert len(fuentes) == len(set(fuentes))
    assert len(grupos) == 2


def test_b_magnitud_muy_distinta_no_se_agrupa():
    u = reporte("usgs", "us1", mag=6.5)
    c = reporte("csn", "c1", segundos=-295, mag=5.3)
    assert len(agrupar([u, c])) == 2
    assert len(agrupar([u, reporte("csn", "c1", segundos=-295, mag=5.5)])) == 1   # ΔM = 1.0 justo


def test_tiempo_y_distancia():
    u = reporte("usgs", "us1")
    assert len(agrupar([u, reporte("csn", "c1", segundos=-300 + 91)])) == 2       # 91 s
    assert len(agrupar([u, reporte("csn", "c1", lat=-24.0, lng=-70.5)])) == 2     # ~1000 km
    assert len(agrupar([u, reporte("csn", "c1", segundos=-300 + 89)])) == 1


def test_replica_60_s_despues_cerca_de_un_usgs():
    """Dos eventos CSN a 60 s y un USGS cerca de ambos -> dos eventos; el
    USGS se queda con el más parecido."""
    principal = reporte("csn", "c1", segundos=-300, mag=6.1)
    replica = reporte("csn", "c2", segundos=-240, lat=-33.05, lng=-71.55, mag=5.4)
    u = reporte("usgs", "us1", segundos=-296, lat=-33.02, lng=-71.62, mag=6.0)
    grupos = agrupar([replica, u, principal])
    assert ids(grupos) == [["csn:c1", "usgs:us1"], ["csn:c2"]]


def test_parametros_configurables():
    u = reporte("usgs", "us1")
    c = reporte("csn", "c1", segundos=-300 + 120)
    assert len(agrupar([u, c], ParametrosCorrelacion(ventana_s=180))) == 1


def test_prioridad_de_fuentes():
    otra = reporte("emsc", "e1")
    u = reporte("usgs", "us1")
    assert correlacion.principal([otra, u]) == u
    assert correlacion.prioridad("csn") < correlacion.prioridad("usgs") < correlacion.prioridad("emsc")


def test_asignar_eventos_mantiene_ids_estables():
    c = reporte("csn", "c1")
    u = reporte("usgs", "us1")
    grupos = agrupar([c, u])
    assert asignar_eventos(grupos, {clave(c): 7, clave(u): 7}) == [7]


def test_asignar_eventos_al_separar_queda_con_el_de_mayor_prioridad():
    c = reporte("csn", "c1")
    u = reporte("usgs", "us1", segundos=+600)   # corregido: ya no es el mismo sismo
    grupos = agrupar([c, u])
    asignados = dict(zip((g[0].fuente for g in grupos), asignar_eventos(grupos, {clave(c): 3, clave(u): 3}),
                         strict=True))
    assert asignados == {"csn": 3, "usgs": None}


def test_asignar_eventos_al_unir_queda_con_uno_solo():
    c = reporte("csn", "c1")
    u = reporte("usgs", "us1")
    grupos = agrupar([c, u])
    assert asignar_eventos(grupos, {clave(c): 1, clave(u): 2}) == [1]
