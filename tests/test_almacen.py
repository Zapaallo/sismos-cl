"""Almacén SQLite: reportes, alias de id, avisos, acuse, alertas y retención."""

import os
import sqlite3
from datetime import timedelta

from apoyo import AHORA, SANTIAGO, VALPARAISO, reporte

from sismos_cl.almacen import TIPO_NUEVO, Almacen, EstadoFuente, iso
from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta
from sismos_cl.reglas import ConfigReglas, evaluar


def decision(r):
    return evaluar([r], [SANTIAGO, VALPARAISO], ConfigReglas(), AHORA)


def insertar_aviso(almacen, r, ahora=AHORA, tipo=TIPO_NUEVO):
    with almacen.sesion() as s:
        s.upsert_reporte(r, ahora)
        ev = s.crear_evento(r, [r], ahora)
        s.asignar_evento(("usgs", r.id_fuente) if r.fuente == "usgs" else (r.fuente, r.id_fuente), ev)
        return s.insertar_aviso(ev, tipo, decision(r), r, [r], ahora)


def test_pragmas_y_conexiones_cerradas(tmp_path):
    ruta = tmp_path / "s.db"
    almacen = Almacen(ruta)
    c = almacen._conectar()
    try:
        assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert c.execute("PRAGMA busy_timeout").fetchone()[0] == 10_000
        assert c.execute("PRAGMA journal_size_limit").fetchone()[0] == 16 * 1024 * 1024
    finally:
        c.close()
    insertar_aviso(almacen, reporte())
    almacen.avisos()
    almacen.eventos(AHORA - timedelta(days=1))
    # En Windows un archivo abierto no se puede borrar: si se borra, no quedó ninguna conexión.
    for sufijo in ("", "-wal", "-shm"):
        archivo = str(ruta) + sufijo
        if os.path.exists(archivo):
            os.remove(archivo)


def test_upsert_detecta_solo_cambios_relevantes(almacen):
    with almacen.sesion() as s:
        assert s.upsert_reporte(reporte(mag=4.8), AHORA).cambiado
        assert not s.upsert_reporte(reporte(mag=4.8), AHORA).cambiado
        # Cambia el texto del lugar: se guarda pero no obliga a reevaluar.
        assert not s.upsert_reporte(reporte(mag=4.8, lugar="Otro texto"), AHORA).cambiado
        assert s.upsert_reporte(reporte(mag=5.1), AHORA).cambiado
    (r, _), = almacen.reportes()
    assert r.magnitud == 5.1 and r.lugar == "Frente a Valparaíso"


def test_horas_con_microsegundos_no_parecen_cambios(almacen):
    r = reporte(segundos=-300.123456)
    with almacen.sesion() as s:
        assert s.upsert_reporte(r, AHORA).cambiado
        assert not s.upsert_reporte(r, AHORA).cambiado


def test_cambio_de_id_de_usgs_es_el_mismo_reporte(almacen):
    viejo = reporte("usgs", "us7000old", mag=5.0)
    nuevo = reporte("usgs", "us6000new", mag=5.0, ids_alternos=("us7000old",))
    with almacen.sesion() as s:
        s.upsert_reporte(viejo, AHORA)
        ev = s.crear_evento(viejo, [viejo], AHORA)
        s.asignar_evento(("usgs", "us7000old"), ev)
        cambio = s.upsert_reporte(nuevo, AHORA + timedelta(minutes=1))
        assert cambio.clave == ("usgs", "us6000new")
        assert cambio.eventos_previos == {ev}
    filas = almacen.reportes()
    assert [(r.id_fuente, e) for r, e in filas] == [("us6000new", ev)]


def test_alias_en_sentido_inverso(almacen):
    """El reporte guardado ya traía el id nuevo como alterno."""
    with almacen.sesion() as s:
        s.upsert_reporte(reporte("usgs", "a", ids_alternos=("b",)), AHORA)
        s.upsert_reporte(reporte("usgs", "b"), AHORA)
    assert [r.id_fuente for r, _ in almacen.reportes()] == ["b"]


def test_ids_de_aviso_crecen_siempre_aunque_se_purgue(almacen):
    a1 = insertar_aviso(almacen, reporte(id_fuente="u1"), ahora=AHORA - timedelta(days=800))
    a2 = insertar_aviso(almacen, reporte(id_fuente="u2"))
    assert a2["id"] > a1["id"]
    almacen.purgar(AHORA, avisos_meses=24)
    a3 = insertar_aviso(almacen, reporte(id_fuente="u3"))
    assert a3["id"] == a2["id"] + 1
    assert almacen.ultimo_id_aviso() == a3["id"]
    # Ponerse al día como un cliente SSE con Last-Event-ID.
    assert [a["id"] for a in almacen.avisos(despues_de=a1["id"])] == [a2["id"], a3["id"]]
    assert [a["id"] for a in almacen.avisos(limite=1)] == [a3["id"]]


def test_contenido_del_aviso(almacen):
    aviso = insertar_aviso(almacen, reporte(mag=5.0))
    assert aviso["tipo"] == "nuevo"
    assert aviso["regla"] == "cercano"
    assert [a["punto_id"] for a in aviso["afectados"]] == ["valpo", "stgo"]
    assert aviso["afectados"][0]["distancia_hipocentral_km"] > aviso["afectados"][0]["distancia_km"]
    assert aviso["acusado_en"] is None


def test_acuse_de_recibo(almacen):
    aviso = insertar_aviso(almacen, reporte())
    assert [a["id"] for a in almacen.avisos(sin_acusar=True)] == [aviso["id"]]
    assert almacen.acusar_aviso(aviso["id"], "operador-1", AHORA)
    assert not almacen.acusar_aviso(aviso["id"], "operador-2", AHORA)   # se conserva el primero
    assert not almacen.acusar_aviso(999, "x", AHORA)
    (guardado,) = almacen.avisos()
    assert (guardado["acusado_por"], guardado["acusado_en"]) == ("operador-1", iso(AHORA))
    assert almacen.avisos(sin_acusar=True) == []


def test_retencion(almacen):
    with almacen.sesion() as s:
        s.upsert_reporte(reporte(id_fuente="viejo", segundos=-100 * 86400), AHORA)
        s.upsert_reporte(reporte(id_fuente="nuevo"), AHORA)
    viejo_con_aviso = reporte(id_fuente="viejo2", segundos=-100 * 86400)
    insertar_aviso(almacen, viejo_con_aviso, ahora=AHORA - timedelta(days=100))
    borrados = almacen.purgar(AHORA, reportes_dias=90, avisos_meses=24)
    assert borrados["reportes"] == 2
    assert borrados["avisos"] == 0
    assert [r.id_fuente for r, _ in almacen.reportes()] == ["nuevo"]
    # El evento con aviso se conserva aunque ya no tenga reportes.
    assert len(almacen.eventos(AHORA - timedelta(days=365))) == 1
    borrados = almacen.purgar(AHORA + timedelta(days=800), reportes_dias=90, avisos_meses=24)
    assert borrados["avisos"] == 1 and borrados["eventos"] == 1


def alerta(identificador, estado=EstadoAlerta.VIGENTE, referencias=(), titulo="Alerta roja", **extra):
    return Alerta(fuente="senapred", identificador=identificador, tipo=TipoAlerta.EVACUACION, estado=estado,
                  titulo=titulo, emitida=AHORA, nivel="roja", referencias=tuple(referencias),
                  areas=(Area(descripcion="Costa", regiones=("Valparaíso",)),), **extra)


def test_alertas_ciclo_de_vida(almacen):
    with almacen.sesion() as s:
        nueva = s.guardar_alerta(alerta("a1"), AHORA)
        assert nueva["estado"] == "vigente"
        assert nueva["areas"][0]["regiones"] == ["Valparaíso"]
        assert s.guardar_alerta(alerta("a1"), AHORA) is None              # sin cambios
        assert s.guardar_alerta(alerta("a1", titulo="Alerta roja (corregida)"), AHORA) is not None
        s.guardar_alerta(alerta("a2", EstadoAlerta.ACTUALIZACION, ["senapred,a1,2026-10-07T15:00:00-03:00"]),
                         AHORA)
    vigentes = almacen.alertas(solo_vigentes=True, ahora=AHORA)
    assert [a["identificador"] for a in vigentes] == ["a2"]
    with almacen.sesion() as s:
        s.guardar_alerta(alerta("a3", EstadoAlerta.CANCELADA, ["a2"]), AHORA)
    todas = {a["identificador"]: a for a in almacen.alertas()}
    assert todas["a1"]["reemplazada_por"] == "a2"
    assert todas["a2"]["estado"] == "cancelada" and todas["a2"]["cancelada_en"]
    assert almacen.alertas(solo_vigentes=True, ahora=AHORA) == []


def test_alerta_vencida_no_es_vigente(almacen):
    with almacen.sesion() as s:
        s.guardar_alerta(alerta("a1", vigente_hasta=AHORA + timedelta(hours=1)), AHORA)
    assert len(almacen.alertas(solo_vigentes=True, ahora=AHORA)) == 1
    assert almacen.alertas(solo_vigentes=True, ahora=AHORA + timedelta(hours=2)) == []


def test_salud_de_fuentes(almacen):
    with almacen.sesion() as s:
        s.guardar_estado_fuente(EstadoFuente("csn", ultimo_ok=AHORA, fallos_consecutivos=0, recibidos=3))
        s.guardar_estado_fuente(EstadoFuente("csn", ultimo_ok=AHORA, error="x", fallos_consecutivos=2))
    estado = almacen.estados_fuentes()["csn"]
    assert (estado.ultimo_ok, estado.error, estado.fallos_consecutivos) == (AHORA, "x", 2)


def test_sesion_deshace_si_falla(almacen):
    try:
        with almacen.sesion() as s:
            s.upsert_reporte(reporte(), AHORA)
            raise RuntimeError("falla a mitad del ciclo")
    except RuntimeError:
        pass
    assert almacen.reportes() == []


def test_lectores_concurrentes_no_bloquean(almacen):
    """Con WAL, un lector puede leer mientras hay una transacción de escritura abierta."""
    with almacen.sesion() as s:
        s.upsert_reporte(reporte(), AHORA)
        lector = sqlite3.connect(almacen.ruta, timeout=1)
        try:
            assert lector.execute("SELECT COUNT(*) FROM reportes").fetchone()[0] == 0
        finally:
            lector.close()


def test_listar_eventos_paginado_y_filtrado(almacen):
    with almacen.sesion() as s:
        for i in range(5):
            r = reporte(id_fuente=f"u{i}", segundos=-60 * i, mag=3.0 + i)
            s.upsert_reporte(r, AHORA)
            s.asignar_evento(("usgs", r.id_fuente), s.crear_evento(r, [r], AHORA))
    pagina, cursor = almacen.listar_eventos(AHORA - timedelta(hours=1), limite=2)
    assert [e["id_fuente"] for e in pagina] == ["u0", "u1"]
    pagina2, cursor2 = almacen.listar_eventos(AHORA - timedelta(hours=1), limite=2, cursor=cursor)
    assert [e["id_fuente"] for e in pagina2] == ["u2", "u3"]
    pagina3, cursor3 = almacen.listar_eventos(AHORA - timedelta(hours=1), limite=2, cursor=cursor2)
    assert [e["id_fuente"] for e in pagina3] == ["u4"] and cursor3 is None
    grandes, _ = almacen.listar_eventos(AHORA - timedelta(hours=1), min_magnitud=6.0)
    assert [e["id_fuente"] for e in grandes] == ["u3", "u4"]
    assert almacen.eventos(AHORA - timedelta(hours=1)) == almacen.listar_eventos(AHORA - timedelta(hours=1),
                                                                                limite=500)[0]


def test_avisos_de_evento_y_aviso(almacen):
    from sismos_cl import almacen as modulo

    a = insertar_aviso(almacen, reporte())
    assert [x["id"] for x in almacen.avisos_de_evento(a["evento"])] == [a["id"]]
    assert almacen.aviso(a["id"])["id"] == a["id"]
    assert almacen.aviso(999) is None
    assert modulo._aviso_dict is modulo.aviso_a_dict and modulo._evento_dict is modulo.evento_a_dict
