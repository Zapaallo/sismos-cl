"""Almacenamiento en SQLite: reportes, eventos, avisos, alertas y salud de fuentes.

- ``reportes``: cada reporte tal cual lo publica su fuente (la última versión).
- ``eventos``: grupos de reportes que son el mismo sismo, con los valores de la
  fuente más prioritaria. Un evento absorbido por otro al reagrupar queda con
  ``reemplazado_por``.
- ``avisos``: lo que se notificó (``nuevo``, ``actualizacion``,
  ``aviso_omitido``, ``cancelacion``). El ``id`` es AUTOINCREMENT: crece siempre y nunca se
  reutiliza, aunque se purguen filas, así sirve como ``Last-Event-ID`` de SSE.
  Columnas ``acusado_por`` / ``acusado_en`` para el acuse de recibo.
- ``alertas``: alertas oficiales con ciclo de vida estilo CAP.
- ``salud_fuentes``: último intento, último éxito, error y backoff por fuente.

Conexiones: una por operación (o por sesión/ciclo), siempre cerrada. WAL para
que los lectores no bloqueen al motor, ``busy_timeout`` y ``journal_size_limit``.
Todas las horas se guardan como texto ISO 8601 UTC de largo fijo
(``2026-10-07T15:46:14.000Z``) para que se ordenen y comparen como texto.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone

from sismos_cl.correlacion import DESCARTADO, Clave, clave, confirmacion
from sismos_cl.focos import FUENTES_FOCOS
from sismos_cl.modelos import Alerta, EstadoAlerta, Reporte, TipoAlerta
from sismos_cl.reglas import Decision, EstadoAviso

TIPO_NUEVO = "nuevo"
TIPO_ACTUALIZACION = "actualizacion"
TIPO_OMITIDO = "aviso_omitido"
TIPO_CANCELACION = "cancelacion"

DIAS_POR_MES = 30.4375
VIGENCIA_TSUNAMI = timedelta(hours=24)   # si la fuente no trae caducidad (la misma que usa SHOA)

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS reportes (
    fuente          TEXT NOT NULL,
    id_fuente       TEXT NOT NULL,
    ids_alternos    TEXT NOT NULL DEFAULT ',',   -- ",id1,id2," para buscar con LIKE
    evento          INTEGER,
    hora            TEXT NOT NULL,
    lat             REAL NOT NULL,
    lng             REAL NOT NULL,
    profundidad_km  REAL,
    magnitud        REAL NOT NULL,
    tipo_magnitud   TEXT,
    lugar           TEXT,
    url             TEXT,
    tsunami         INTEGER NOT NULL DEFAULT 0,
    revisado        INTEGER NOT NULL DEFAULT 0,
    actualizado     TEXT,
    recibido_en     TEXT NOT NULL,
    modificado_en   TEXT NOT NULL,
    ausencias       INTEGER NOT NULL DEFAULT 0,  -- consultas seguidas en que la fuente no lo trajo
    retirado        INTEGER NOT NULL DEFAULT 0,  -- la fuente lo retiró (o lo marcó eliminado)
    autoridad       TEXT,                        -- agencia autora, si la fuente es un agregador
    PRIMARY KEY (fuente, id_fuente)
);
CREATE INDEX IF NOT EXISTS ix_reportes_hora ON reportes (hora);
CREATE INDEX IF NOT EXISTS ix_reportes_evento ON reportes (evento);

CREATE TABLE IF NOT EXISTS eventos (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    creado_en        TEXT NOT NULL,
    actualizado_en   TEXT NOT NULL,
    hora             TEXT NOT NULL,
    lat              REAL NOT NULL,
    lng              REAL NOT NULL,
    profundidad_km   REAL,
    magnitud         REAL NOT NULL,
    tipo_magnitud    TEXT,
    lugar            TEXT,
    url              TEXT,
    fuente           TEXT NOT NULL,     -- fuente del reporte principal
    id_fuente        TEXT NOT NULL,
    fuentes          TEXT NOT NULL,     -- "csn,usgs"
    magnitud_maxima  REAL NOT NULL,
    tsunami          INTEGER NOT NULL DEFAULT 0,
    reportes         INTEGER NOT NULL DEFAULT 0,
    reemplazado_por  INTEGER,
    retractado_en    TEXT,              -- todas sus fuentes lo retiraron (falso positivo)
    confirmacion     TEXT NOT NULL DEFAULT 'preliminar'  -- preliminar|informado|confirmado|descartado
);
CREATE INDEX IF NOT EXISTS ix_eventos_hora ON eventos (hora);
CREATE INDEX IF NOT EXISTS ix_eventos_reemplazo ON eventos (reemplazado_por);

CREATE TABLE IF NOT EXISTS avisos (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    evento          INTEGER NOT NULL,
    tipo            TEXT NOT NULL,      -- nuevo | actualizacion | aviso_omitido | cancelacion
    motivo          TEXT,               -- actualizacion: regla | nivel | magnitud | afectados;
                                        -- cancelacion: retirado | eliminado
    creado_en       TEXT NOT NULL,
    reglas          TEXT NOT NULL,      -- "regional,cercano"
    nivel           TEXT NOT NULL,
    magnitud        REAL NOT NULL,      -- la que decidió el aviso (mayor de las fuentes)
    hora            TEXT NOT NULL,
    lat             REAL NOT NULL,
    lng             REAL NOT NULL,
    profundidad_km  REAL,
    lugar           TEXT,
    fuente          TEXT NOT NULL,
    fuentes         TEXT NOT NULL,
    tsunami         INTEGER NOT NULL DEFAULT 0,
    afectados       TEXT NOT NULL DEFAULT '[]',   -- JSON
    referencias     TEXT NOT NULL DEFAULT '[]',   -- JSON: ids de avisos que cancela
    confirmacion    TEXT,               -- estado de confirmación del evento al avisar
    magnitud_mostrada REAL,             -- magnitud del reporte principal al avisar
    acusado_por     TEXT,
    acusado_en      TEXT
);
CREATE INDEX IF NOT EXISTS ix_avisos_evento ON avisos (evento);
CREATE INDEX IF NOT EXISTS ix_avisos_creado ON avisos (creado_en);

CREATE TABLE IF NOT EXISTS alertas (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    fuente           TEXT NOT NULL,
    identificador    TEXT NOT NULL,
    tipo             TEXT NOT NULL,
    estado           TEXT NOT NULL,      -- vigente | actualizacion | cancelada
    nivel            TEXT,
    titulo           TEXT NOT NULL,
    descripcion      TEXT,
    emitida          TEXT NOT NULL,
    vigente_hasta    TEXT,
    referencias      TEXT NOT NULL DEFAULT '[]',
    areas            TEXT NOT NULL DEFAULT '[]',
    url              TEXT,
    extra            TEXT NOT NULL DEFAULT '{}',
    recibida_en      TEXT NOT NULL,
    modificada_en    TEXT NOT NULL,
    cancelada_en     TEXT,               -- otra alerta la canceló
    reemplazada_por  TEXT,               -- identificador de la alerta que la actualizó
    UNIQUE (fuente, identificador)
);
CREATE INDEX IF NOT EXISTS ix_alertas_emitida ON alertas (emitida);

-- Foco satelital (FIRMS) confirmado por un incendio oficial (ver focos.py).
CREATE TABLE IF NOT EXISTS enlaces_focos (
    foco_fuente        TEXT NOT NULL,
    foco               TEXT NOT NULL,      -- identificador del foco
    incendio_fuente    TEXT NOT NULL,
    incendio           TEXT NOT NULL,      -- identificador del incendio oficial
    incendio_titulo    TEXT,
    distancia_km       REAL,
    primera_deteccion  TEXT,               -- primera detección satelital del foco
    creado_en          TEXT NOT NULL,
    PRIMARY KEY (foco_fuente, foco)
);
CREATE INDEX IF NOT EXISTS ix_enlaces_focos_incendio ON enlaces_focos (incendio_fuente, incendio);

CREATE TABLE IF NOT EXISTS salud_fuentes (
    fuente               TEXT PRIMARY KEY,
    ultimo_intento       TEXT,
    ultimo_ok            TEXT,
    primer_ok            TEXT,
    cubierto_hasta       TEXT,     -- hasta dónde se leyó sin huecos (para ``desde``)
    ultimo_error_en      TEXT,
    error                TEXT,
    fallos_consecutivos  INTEGER NOT NULL DEFAULT 0,
    recibidos            INTEGER NOT NULL DEFAULT 0,
    proximo_intento      TEXT
);

CREATE TABLE IF NOT EXISTS meta (
    clave  TEXT PRIMARY KEY,
    valor  TEXT
);
"""

# Columnas agregadas después de la primera versión del esquema: (tabla, columna, definición).
_COLUMNAS_NUEVAS = (
    ("reportes", "ausencias", "INTEGER NOT NULL DEFAULT 0"),
    ("reportes", "retirado", "INTEGER NOT NULL DEFAULT 0"),
    ("eventos", "retractado_en", "TEXT"),
    ("avisos", "referencias", "TEXT NOT NULL DEFAULT '[]'"),
    ("eventos", "confirmacion", "TEXT NOT NULL DEFAULT 'preliminar'"),
    ("reportes", "autoridad", "TEXT"),
    ("avisos", "confirmacion", "TEXT"),
    ("avisos", "magnitud_mostrada", "REAL"),
)


def _migrar(c: sqlite3.Connection) -> None:
    for tabla, columna, definicion in _COLUMNAS_NUEVAS:
        existentes = {f[1] for f in c.execute(f"PRAGMA table_info({tabla})")}
        if columna not in existentes:
            c.execute(f"ALTER TABLE {tabla} ADD COLUMN {columna} {definicion}")
    # Boletines de tsunami guardados sin caducidad: quedaban vigentes para siempre.
    c.execute("UPDATE alertas SET vigente_hasta = strftime('%Y-%m-%dT%H:%M:%f', emitida, ?) || 'Z'"
              " WHERE tipo = 'tsunami' AND vigente_hasta IS NULL",
              (f"+{int(VIGENCIA_TSUNAMI.total_seconds())} seconds",))


def iso(momento: datetime | None) -> str | None:
    if momento is None:
        return None
    if momento.tzinfo is None:
        raise ValueError("se esperaba una hora con zona (UTC)")
    return momento.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + \
        f"{momento.astimezone(timezone.utc).microsecond // 1000:03d}Z"


def desde_iso(texto: str | None) -> datetime | None:
    if not texto:
        return None
    return datetime.fromisoformat(texto.replace("Z", "+00:00")).astimezone(timezone.utc)


def _csv(valores: Iterable[str]) -> str:
    return ",".join(valores)


def _lista_csv(texto: str | None) -> list[str]:
    return [v for v in (texto or "").split(",") if v]


def _reporte(fila: sqlite3.Row) -> Reporte:
    return Reporte(
        fuente=fila["fuente"], id_fuente=fila["id_fuente"], hora=desde_iso(fila["hora"]),
        lat=fila["lat"], lng=fila["lng"], magnitud=fila["magnitud"],
        profundidad_km=fila["profundidad_km"], tipo_magnitud=fila["tipo_magnitud"],
        lugar=fila["lugar"], url=fila["url"], ids_alternos=tuple(_lista_csv(fila["ids_alternos"])),
        tsunami=bool(fila["tsunami"]), revisado=bool(fila["revisado"]),
        actualizado=desde_iso(fila["actualizado"]), eliminado=bool(fila["retirado"]),
        autoridad=fila["autoridad"],
    )


def normalizar(r: Reporte) -> Reporte:
    """El reporte tal como queda guardado (horas al milisegundo, UTC)."""
    return replace(r, hora=desde_iso(iso(r.hora)), actualizado=desde_iso(iso(r.actualizado)))


def aviso_a_dict(fila: sqlite3.Row) -> dict:
    """Fila de ``avisos`` como dict listo para entregar: listas en vez de CSV,
    ``afectados`` y ``referencias`` decodificados, ``regla`` principal."""
    d = dict(fila)
    d["reglas"] = _lista_csv(d["reglas"])
    d["fuentes"] = _lista_csv(d["fuentes"])
    d["afectados"] = json.loads(d["afectados"] or "[]")
    d["referencias"] = json.loads(d.get("referencias") or "[]")
    d["tsunami"] = bool(d["tsunami"])
    d["regla"] = d["reglas"][0] if d["reglas"] else None
    return d


def evento_a_dict(fila: sqlite3.Row) -> dict:
    """Fila de ``eventos`` como dict listo para entregar."""
    d = dict(fila)
    d["fuentes"] = _lista_csv(d["fuentes"])
    d["tsunami"] = bool(d["tsunami"])
    return d


# Nombres anteriores (privados), se mantienen por compatibilidad.
_aviso_dict = aviso_a_dict
_evento_dict = evento_a_dict

_SQL_ULTIMO_AVISO = """SELECT * FROM avisos WHERE evento = ? OR evento IN
    (SELECT id FROM eventos WHERE reemplazado_por = ?) ORDER BY id DESC LIMIT 1"""

Cursor = tuple[str, int]   # (hora ISO, id) del último evento de la página


def _alerta_dict(fila: sqlite3.Row) -> dict:
    d = dict(fila)
    for nombre in ("referencias", "areas", "extra"):
        d[nombre] = json.loads(d[nombre])
    return d




alerta_a_dict = _alerta_dict
"""Alias público de la conversión de una fila de ``alertas`` a dict."""
# Campos que, si cambian, obligan a reagrupar y reevaluar.
_CAMPOS_RELEVANTES = ("hora", "lat", "lng", "magnitud", "profundidad_km", "tsunami", "eliminado",
                      "revisado", "autoridad")


@dataclass
class CambioReporte:
    clave: Clave
    cambiado: bool                                   # nuevo o con cambios relevantes
    eventos_previos: set[int] = field(default_factory=set)   # eventos de filas absorbidas por alias
    retirado: bool = False                           # quedó retirado (la fuente lo marcó eliminado)
    evento: int | None = None


@dataclass
class EstadoFuente:
    """Salud de una fuente (espejo de la tabla ``salud_fuentes``)."""

    fuente: str
    ultimo_intento: datetime | None = None
    ultimo_ok: datetime | None = None
    primer_ok: datetime | None = None
    cubierto_hasta: datetime | None = None
    ultimo_error_en: datetime | None = None
    error: str | None = None
    fallos_consecutivos: int = 0
    recibidos: int = 0
    proximo_intento: datetime | None = None


_COLUMNAS_SALUD = ("ultimo_intento", "ultimo_ok", "primer_ok", "cubierto_hasta", "ultimo_error_en",
                   "error", "fallos_consecutivos", "recibidos", "proximo_intento")
_HORAS_SALUD = {"ultimo_intento", "ultimo_ok", "primer_ok", "cubierto_hasta", "ultimo_error_en",
                "proximo_intento"}


def _estado_fuente(fila: sqlite3.Row) -> EstadoFuente:
    valores = {c: (desde_iso(fila[c]) if c in _HORAS_SALUD else fila[c]) for c in _COLUMNAS_SALUD}
    return EstadoFuente(fuente=fila["fuente"], **valores)


class Sesion:
    """Operaciones dentro de una transacción (un ciclo del motor)."""

    def __init__(self, conexion: sqlite3.Connection):
        self.c = conexion

    @contextmanager
    def punto(self) -> Iterator[None]:
        """Punto de guardado: si falla lo de adentro, se deshace solo eso."""
        self.c.execute("SAVEPOINT punto")
        try:
            yield
        except BaseException:
            self.c.execute("ROLLBACK TO punto")
            raise
        finally:
            self.c.execute("RELEASE punto")

    # --- Reportes ------------------------------------------------------------

    def upsert_reporte(self, r: Reporte, ahora: datetime) -> CambioReporte:
        """Guarda la última versión de un reporte.

        Reconoce cambios de id de la fuente: si ``r.id_fuente`` o alguno de
        ``r.ids_alternos`` ya está guardado (como id o como alterno) para la
        misma fuente, esa fila es este mismo reporte y se renombra al id nuevo.
        """
        r = normalizar(r)
        ids = [r.id_fuente, *r.ids_alternos]
        marcas = ",".join("?" * len(ids))
        filas = self.c.execute(
            f"SELECT * FROM reportes WHERE fuente = ? AND (id_fuente IN ({marcas}) OR ids_alternos LIKE ?)",
            (r.fuente, *ids, f"%,{r.id_fuente},%"),
        ).fetchall()
        valores = (iso(r.hora), r.lat, r.lng, r.profundidad_km, r.magnitud, r.tipo_magnitud, r.lugar,
                   r.url, int(r.tsunami), int(r.revisado), iso(r.actualizado),
                   "," + _csv(r.ids_alternos) + ",", int(r.eliminado), r.autoridad)
        k = clave(r)

        if len(filas) == 1 and filas[0]["id_fuente"] == r.id_fuente:
            fila = filas[0]
            anterior = _reporte(fila)
            if anterior == r:
                if fila["ausencias"]:
                    self.c.execute("UPDATE reportes SET ausencias=0 WHERE fuente=? AND id_fuente=?", k)
                return CambioReporte(k, False, evento=fila["evento"])
            relevante = any(getattr(anterior, c) != getattr(r, c) for c in _CAMPOS_RELEVANTES)
            self.c.execute(
                """UPDATE reportes SET hora=?, lat=?, lng=?, profundidad_km=?, magnitud=?, tipo_magnitud=?,
                   lugar=?, url=?, tsunami=?, revisado=?, actualizado=?, ids_alternos=?, retirado=?,
                   autoridad=?, ausencias=0, modificado_en=? WHERE fuente=? AND id_fuente=?""",
                (*valores, iso(ahora), r.fuente, r.id_fuente),
            )
            return CambioReporte(k, relevante, retirado=r.eliminado, evento=fila["evento"])

        # Nuevo, o el mismo reporte con otro id: las filas viejas se reemplazan.
        filas = sorted(filas, key=lambda f: f["recibido_en"])
        evento = filas[0]["evento"] if filas else None
        recibido = filas[0]["recibido_en"] if filas else iso(ahora)
        previos = {f["evento"] for f in filas if f["evento"] is not None}
        for f in filas:
            self.c.execute("DELETE FROM reportes WHERE fuente=? AND id_fuente=?", (f["fuente"], f["id_fuente"]))
        self.c.execute(
            """INSERT INTO reportes (hora, lat, lng, profundidad_km, magnitud, tipo_magnitud, lugar, url,
               tsunami, revisado, actualizado, ids_alternos, retirado, autoridad, fuente, id_fuente, evento,
               recibido_en, modificado_en) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (*valores, r.fuente, r.id_fuente, evento, recibido, iso(ahora)),
        )
        return CambioReporte(k, True, previos, retirado=r.eliminado, evento=evento)

    def registrar_presencia(self, fuente: str, presentes: set[str], desde: datetime,
                            umbral: int, magnitud_desde: float | None = None) -> set[int]:
        """Tras una consulta exitosa cuya lista está completa desde ``desde``:
        los reportes guardados de esa fuente que no vinieron suman una
        ausencia; al llegar a ``umbral`` seguidas quedan retirados. Con
        ``magnitud_desde`` solo cuentan los reportes de magnitud ≥ ese valor
        (los menores pueden haber caído bajo el piso del feed). Devuelve los
        eventos de los reportes recién retirados."""
        eventos: set[int] = set()
        filas = self.c.execute(
            """SELECT id_fuente, ausencias, evento FROM reportes
               WHERE fuente=? AND hora >= ? AND retirado=0 AND magnitud >= ?""",
            (fuente, iso(desde), magnitud_desde if magnitud_desde is not None else -99.0),
        ).fetchall()
        for f in filas:
            if f["id_fuente"] in presentes:
                continue
            ausencias = f["ausencias"] + 1
            retirar = ausencias >= umbral
            self.c.execute("UPDATE reportes SET ausencias=?, retirado=? WHERE fuente=? AND id_fuente=?",
                           (ausencias, int(retirar), fuente, f["id_fuente"]))
            if retirar and f["evento"] is not None:
                eventos.add(f["evento"])
        return eventos

    def reporte(self, k: Clave) -> tuple[Reporte, int | None] | None:
        fila = self.c.execute("SELECT * FROM reportes WHERE fuente=? AND id_fuente=?", k).fetchone()
        return (_reporte(fila), fila["evento"]) if fila else None

    def vecindario(self, semillas: Iterable[Clave], ventana_s: float, eventos: Iterable[int] = (),
                   maximo: int = 2000) -> dict[Clave, tuple[Reporte, int | None]]:
        """Reportes que pueden quedar en el mismo grupo que las semillas: los
        que están a ≤ ventana en el tiempo y los que comparten evento, cerrado
        transitivamente (acotado a ``maximo``)."""
        encontrados: dict[Clave, tuple[Reporte, int | None]] = {}
        frontera: list[sqlite3.Row] = []
        for k in semillas:
            fila = self.c.execute("SELECT * FROM reportes WHERE fuente=? AND id_fuente=? AND retirado=0",
                                  k).fetchone()
            if fila:
                frontera.append(fila)
        eventos_vistos: set[int] = set()
        eventos_pendientes = set(eventos)
        ventana = timedelta(seconds=ventana_s)

        while (frontera or eventos_pendientes) and len(encontrados) < maximo:
            nuevas: list[sqlite3.Row] = []
            for fila in frontera:
                k = (fila["fuente"], fila["id_fuente"])
                if k in encontrados:
                    continue
                encontrados[k] = (_reporte(fila), fila["evento"])
                if fila["evento"] is not None and fila["evento"] not in eventos_vistos:
                    eventos_pendientes.add(fila["evento"])
                hora = desde_iso(fila["hora"])
                nuevas.extend(self.c.execute(
                    "SELECT * FROM reportes WHERE hora BETWEEN ? AND ? AND retirado=0",
                    (iso(hora - ventana), iso(hora + ventana)),
                ).fetchall())
            for evento in eventos_pendientes - eventos_vistos:
                eventos_vistos.add(evento)
                nuevas.extend(self.c.execute("SELECT * FROM reportes WHERE evento = ? AND retirado=0",
                                             (evento,)).fetchall())
            eventos_pendientes = set()
            frontera = [f for f in nuevas if (f["fuente"], f["id_fuente"]) not in encontrados]
        return encontrados

    def asignar_evento(self, k: Clave, evento: int) -> None:
        self.c.execute("UPDATE reportes SET evento=? WHERE fuente=? AND id_fuente=?", (evento, *k))

    # --- Eventos -------------------------------------------------------------

    def crear_evento(self, principal: Reporte, grupo: list[Reporte], ahora: datetime) -> int:
        cursor = self.c.execute(
            """INSERT INTO eventos (creado_en, actualizado_en, hora, lat, lng, magnitud, fuente, id_fuente,
               fuentes, magnitud_maxima) VALUES (?, ?, ?, 0, 0, 0, '', '', '', 0)""",
            (iso(ahora), iso(ahora), iso(principal.hora)),
        )
        evento = int(cursor.lastrowid)
        self.actualizar_evento(evento, principal, grupo, ahora)
        return evento

    def actualizar_evento(self, evento: int, principal: Reporte, grupo: list[Reporte], ahora: datetime) -> None:
        self.c.execute(
            """UPDATE eventos SET actualizado_en=?, hora=?, lat=?, lng=?, profundidad_km=?, magnitud=?,
               tipo_magnitud=?, lugar=?, url=?, fuente=?, id_fuente=?, fuentes=?, magnitud_maxima=?,
               tsunami=?, reportes=?, reemplazado_por=NULL, retractado_en=NULL, confirmacion=? WHERE id=?""",
            (iso(ahora), iso(principal.hora), principal.lat, principal.lng, principal.profundidad_km,
             principal.magnitud, principal.tipo_magnitud, principal.lugar, principal.url,
             principal.fuente, principal.id_fuente, _csv(sorted({r.fuente for r in grupo})),
             max(r.magnitud for r in grupo), int(any(r.tsunami for r in grupo)), len(grupo),
             confirmacion(grupo), evento),
        )

    def marcar_reemplazado(self, evento: int, por: int | None, ahora: datetime) -> None:
        self.c.execute("UPDATE eventos SET reemplazado_por=?, reportes=0, actualizado_en=? WHERE id=?",
                       (por, iso(ahora), evento))
        if por is not None:
            # Lo que apuntaba al evento absorbido pasa a apuntar al que lo absorbió.
            self.c.execute("UPDATE eventos SET reemplazado_por=? WHERE reemplazado_por=?", (por, evento))

    def tiene_retirados(self, evento: int) -> bool:
        return self.c.execute("SELECT 1 FROM reportes WHERE evento=? AND retirado=1 LIMIT 1",
                              (evento,)).fetchone() is not None

    def retractar_evento(self, evento: int, ahora: datetime) -> None:
        self.c.execute("UPDATE eventos SET retractado_en=?, reportes=0, actualizado_en=?, confirmacion=? "
                       "WHERE id=?", (iso(ahora), iso(ahora), DESCARTADO, evento))

    def descartar_evento(self, evento: int, ahora: datetime) -> None:
        """Preliminar que nadie corroboró: queda visible pero ``descartado``."""
        self.c.execute("UPDATE eventos SET confirmacion=?, actualizado_en=? WHERE id=?",
                       (DESCARTADO, iso(ahora), evento))

    def preliminares_sin_corroborar(self, creado_antes: datetime,
                                    desde: datetime) -> list[tuple[int, datetime, str]]:
        """Eventos preliminares de una sola fuente, creados antes de ``creado_antes``
        y con hora desde ``desde``: candidatos a descartar. (id, creado_en, fuente)."""
        return [(f["id"], desde_iso(f["creado_en"]), f["fuentes"]) for f in self.c.execute(
            """SELECT id, creado_en, fuentes FROM eventos WHERE confirmacion = 'preliminar'
               AND reemplazado_por IS NULL AND retractado_en IS NULL
               AND creado_en <= ? AND hora >= ? AND fuentes NOT LIKE '%,%'""",
            (iso(creado_antes), iso(desde)))]

    def hora_evento(self, evento: int) -> datetime | None:
        fila = self.c.execute("SELECT hora FROM eventos WHERE id=?", (evento,)).fetchone()
        return desde_iso(fila["hora"]) if fila else None

    def eventos_recientes(self, desde: datetime) -> dict[int, list[Reporte]]:
        """Eventos vigentes (ni absorbidos ni retractados) desde una hora, con sus reportes vivos."""
        grupos: dict[int, list[Reporte]] = {}
        for fila in self.c.execute(
            """SELECT r.* FROM reportes r JOIN eventos e ON e.id = r.evento
               WHERE e.hora >= ? AND e.reemplazado_por IS NULL AND e.retractado_en IS NULL
               AND r.retirado = 0 ORDER BY r.evento""", (iso(desde),),
        ):
            grupos.setdefault(fila["evento"], []).append(_reporte(fila))
        return grupos

    def _linaje(self, evento: int) -> list[int]:
        """El evento y todos los que fueron absorbidos por él."""
        ids = [evento]
        ids += [f[0] for f in self.c.execute("SELECT id FROM eventos WHERE reemplazado_por=?", (evento,))]
        return ids

    # --- Avisos --------------------------------------------------------------

    def ultimo_estado_avisado(self, evento: int) -> EstadoAviso | None:
        """Lo último que se avisó del evento (o de los que absorbió), sin contar omitidos."""
        ids = self._linaje(evento)
        marcas = ",".join("?" * len(ids))
        filas = self.c.execute(
            f"""SELECT reglas, nivel, magnitud, afectados, magnitud_mostrada, confirmacion
                FROM avisos WHERE evento IN ({marcas})
                AND tipo IN (?, ?) AND id > ? ORDER BY id""",
            (*ids, TIPO_NUEVO, TIPO_ACTUALIZACION, self._ultima_cancelacion(ids)),
        ).fetchall()
        if not filas:
            return None
        # Se acumula todo lo avisado: una baja posterior no hace "olvidar" lo ya notificado.
        reglas: set[str] = set()
        afectados: set[str] = set()
        for f in filas:
            reglas |= set(_lista_csv(f["reglas"]))
            afectados |= {a["punto_id"] for a in json.loads(f["afectados"])}
        ultimo = filas[-1]
        magnitud = max(f["magnitud"] for f in filas)
        return EstadoAviso(frozenset(reglas), ultimo["nivel"], magnitud, frozenset(afectados),
                           ultimo["magnitud_mostrada"], ultimo["confirmacion"])

    def _ultima_cancelacion(self, ids: list[int]) -> int:
        marcas = ",".join("?" * len(ids))
        fila = self.c.execute(f"SELECT MAX(id) FROM avisos WHERE evento IN ({marcas}) AND tipo = ?",
                              (*ids, TIPO_CANCELACION)).fetchone()
        return fila[0] or 0

    def avisos_vigentes(self, evento: int) -> list[int]:
        """Ids de avisos nuevo/actualizacion del evento aún no cancelados."""
        ids = self._linaje(evento)
        marcas = ",".join("?" * len(ids))
        return [f[0] for f in self.c.execute(
            f"SELECT id FROM avisos WHERE evento IN ({marcas}) AND tipo IN (?, ?) AND id > ? ORDER BY id",
            (*ids, TIPO_NUEVO, TIPO_ACTUALIZACION, self._ultima_cancelacion(ids)))]

    def insertar_cancelacion(self, evento: int, referencias: list[int], motivo: str, ahora: datetime) -> dict:
        """Aviso ``cancelacion`` con los datos del último aviso que cancela."""
        cursor = self.c.execute(
            """INSERT INTO avisos (evento, tipo, motivo, creado_en, reglas, nivel, magnitud, hora, lat, lng,
               profundidad_km, lugar, fuente, fuentes, tsunami, afectados, referencias, confirmacion,
               magnitud_mostrada)
               SELECT ?, ?, ?, ?, reglas, nivel, magnitud, hora, lat, lng, profundidad_km, lugar, fuente,
               fuentes, tsunami, afectados, ?, ?, magnitud_mostrada FROM avisos WHERE id = ?""",
            (evento, TIPO_CANCELACION, motivo, iso(ahora), json.dumps(referencias), DESCARTADO,
             referencias[-1]),
        )
        return aviso_a_dict(self.c.execute("SELECT * FROM avisos WHERE id=?", (cursor.lastrowid,)).fetchone())

    def tiene_aviso(self, evento: int, tipo: str | None = None) -> bool:
        ids = self._linaje(evento)
        marcas = ",".join("?" * len(ids))
        sql = f"SELECT 1 FROM avisos WHERE evento IN ({marcas})"
        parametros: tuple = tuple(ids)
        if tipo:
            sql += " AND tipo = ?"
            parametros += (tipo,)
        return self.c.execute(sql + " LIMIT 1", parametros).fetchone() is not None

    def insertar_aviso(self, evento: int, tipo: str, decision: Decision, principal: Reporte,
                       grupo: list[Reporte], ahora: datetime, motivo: str | None = None) -> dict:
        cursor = self.c.execute(
            """INSERT INTO avisos (evento, tipo, motivo, creado_en, reglas, nivel, magnitud, hora, lat, lng,
               profundidad_km, lugar, fuente, fuentes, tsunami, afectados, confirmacion, magnitud_mostrada)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (evento, tipo, motivo, iso(ahora), _csv(decision.reglas), decision.nivel, decision.magnitud,
             iso(principal.hora), principal.lat, principal.lng, principal.profundidad_km, principal.lugar,
             principal.fuente, _csv(sorted({r.fuente for r in grupo})), int(decision.tsunami),
             json.dumps([a.como_dict() for a in decision.afectados], ensure_ascii=False),
             confirmacion(grupo), principal.magnitud),
        )
        return aviso_a_dict(self.c.execute("SELECT * FROM avisos WHERE id=?", (cursor.lastrowid,)).fetchone())

    # --- Alertas -------------------------------------------------------------

    def guardar_alerta(self, a: Alerta, ahora: datetime) -> dict | None:
        """Guarda una alerta oficial. Devuelve la fila si es nueva o cambió;
        ``None`` si ya estaba igual. Aplica el ciclo de vida: una cancelación
        marca canceladas las alertas que referencia; una actualización las
        marca reemplazadas."""
        hasta = a.vigente_hasta
        if hasta is None and a.tipo == TipoAlerta.TSUNAMI:
            hasta = a.emitida + VIGENCIA_TSUNAMI   # PTWC no siempre trae caducidad
        valores = (a.tipo.value, a.estado.value, a.nivel, a.titulo, a.descripcion, iso(a.emitida),
                   iso(hasta), json.dumps(list(a.referencias), ensure_ascii=False),
                   json.dumps([asdict(x) for x in a.areas], ensure_ascii=False), a.url,
                   json.dumps(a.extra, ensure_ascii=False, default=str, sort_keys=True))
        fila = self.c.execute("SELECT * FROM alertas WHERE fuente=? AND identificador=?",
                              (a.fuente, a.identificador)).fetchone()
        columnas = ("tipo", "estado", "nivel", "titulo", "descripcion", "emitida", "vigente_hasta",
                    "referencias", "areas", "url", "extra")
        if fila is not None:
            if tuple(fila[c] for c in columnas) == valores:
                return None
            self.c.execute(
                f"UPDATE alertas SET {', '.join(c + '=?' for c in columnas)}, modificada_en=? "
                "WHERE fuente=? AND identificador=?",
                (*valores, iso(ahora), a.fuente, a.identificador),
            )
        else:
            self.c.execute(
                f"INSERT INTO alertas ({', '.join(columnas)}, fuente, identificador, recibida_en, modificada_en) "
                f"VALUES ({', '.join('?' * (len(columnas) + 4))})",
                (*valores, a.fuente, a.identificador, iso(ahora), iso(ahora)),
            )

        for referencia in a.referencias:
            # CAP: "remitente,identificador,enviada"; también se acepta el identificador solo.
            partes = referencia.split(",")
            ident = partes[1].strip() if len(partes) == 3 else referencia.strip()
            if a.estado == EstadoAlerta.CANCELADA:
                self.c.execute(
                    "UPDATE alertas SET estado=?, cancelada_en=?, modificada_en=? "
                    "WHERE fuente=? AND identificador=? AND identificador != ?",
                    (EstadoAlerta.CANCELADA.value, iso(ahora), iso(ahora), a.fuente, ident, a.identificador),
                )
            else:
                self.c.execute(
                    "UPDATE alertas SET reemplazada_por=?, modificada_en=? "
                    "WHERE fuente=? AND identificador=? AND identificador != ?",
                    (a.identificador, iso(ahora), a.fuente, ident, a.identificador),
                )
        return _alerta_dict(self.c.execute("SELECT * FROM alertas WHERE fuente=? AND identificador=?",
                                           (a.fuente, a.identificador)).fetchone())

    def retirar_alerta(self, fuente: str, identificador: str, ahora: datetime) -> dict | None:
        """Cancela una alerta que la fuente borró; ``None`` si no estaba vigente.
        Si la fuente la vuelve a publicar, ``guardar_alerta`` la reactiva."""
        k = (fuente, identificador)
        n = self.c.execute("UPDATE alertas SET estado='cancelada', nivel='retirado', modificada_en=?"
                           " WHERE fuente=? AND identificador=? AND estado != 'cancelada'", (iso(ahora), *k)).rowcount
        return _alerta_dict(self.c.execute("SELECT * FROM alertas WHERE fuente=? AND identificador=?",
                                           k).fetchone()) if n else None

    def alerta(self, fuente: str, identificador: str) -> dict | None:
        fila = self.c.execute("SELECT * FROM alertas WHERE fuente=? AND identificador=?",
                              (fuente, identificador)).fetchone()
        return _alerta_dict(fila) if fila is not None else None

    def reescribir_extra(self, fuente: str, identificador: str, extra: dict, ahora: datetime) -> dict | None:
        """Reemplaza el ``extra`` de una alerta guardada. Devuelve la fila si cambió."""
        texto = json.dumps(extra, ensure_ascii=False, default=str, sort_keys=True)
        cursor = self.c.execute(
            "UPDATE alertas SET extra=?, modificada_en=? WHERE fuente=? AND identificador=? AND extra != ?",
            (texto, iso(ahora), fuente, identificador, texto))
        return self.alerta(fuente, identificador) if cursor.rowcount else None

    # --- Enlaces foco satelital <-> incendio oficial ----------------------------

    def enlace_de_foco(self, fuente: str, foco: str) -> dict | None:
        fila = self.c.execute("SELECT * FROM enlaces_focos WHERE foco_fuente=? AND foco=?",
                              (fuente, foco)).fetchone()
        return dict(fila) if fila is not None else None

    def enlaces_de_incendio(self, fuente: str, incendio: str) -> list[dict]:
        """Focos enlazados al incendio, sin los grupos absorbidos por otro."""
        return [dict(f) for f in self.c.execute(
            """SELECT e.* FROM enlaces_focos e LEFT JOIN alertas a
               ON a.fuente = e.foco_fuente AND a.identificador = e.foco
               WHERE e.incendio_fuente=? AND e.incendio=? AND a.reemplazada_por IS NULL
               ORDER BY e.foco""", (fuente, incendio))]

    def guardar_enlace(self, foco_fuente: str, foco: str, incendio_fuente: str, incendio: str,
                       titulo: str | None, distancia: float | None, primera_deteccion: datetime | None,
                       ahora: datetime) -> None:
        """Enlaza un foco con un incendio oficial (si el foco ya tenía uno, se conserva)."""
        self.c.execute(
            """INSERT OR IGNORE INTO enlaces_focos (foco_fuente, foco, incendio_fuente, incendio,
               incendio_titulo, distancia_km, primera_deteccion, creado_en) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (foco_fuente, foco, incendio_fuente, incendio, titulo, distancia, iso(primera_deteccion), iso(ahora)))

    def incendios_entre(self, desde: datetime, hasta: datetime, focos: bool,
                        sin_enlace: bool = False) -> list[dict]:
        """Candidatos para enlazar. ``focos=False``: incendios que no son focos
        satelitales con ``emitida`` en [desde, hasta]. ``focos=True``: focos
        (no absorbidos) vistos en algún momento de [desde, hasta] (por
        ``emitida`` y ``vigente_hasta``); con ``sin_enlace``, solo los que aún
        no están enlazados."""
        marcas = ",".join("?" * len(FUENTES_FOCOS))
        fuentes = tuple(sorted(FUENTES_FOCOS))
        if not focos:
            sql = (f"SELECT * FROM alertas WHERE tipo='incendio' AND fuente NOT IN ({marcas}) "
                   "AND emitida >= ? AND emitida <= ? ORDER BY emitida")
            return [_alerta_dict(f) for f in self.c.execute(sql, (*fuentes, iso(desde), iso(hasta)))]
        sql = (f"SELECT * FROM alertas a WHERE tipo='incendio' AND fuente IN ({marcas}) "
               "AND reemplazada_por IS NULL AND emitida <= ? AND COALESCE(vigente_hasta, emitida) >= ?")
        if sin_enlace:
            sql += (" AND NOT EXISTS (SELECT 1 FROM enlaces_focos e"
                    " WHERE e.foco_fuente = a.fuente AND e.foco = a.identificador)")
        return [_alerta_dict(f) for f in self.c.execute(sql + " ORDER BY emitida",
                                                        (*fuentes, iso(hasta), iso(desde)))]

    # --- Salud y meta --------------------------------------------------------

    def guardar_estado_fuente(self, e: EstadoFuente) -> None:
        valores = [iso(getattr(e, c)) if c in _HORAS_SALUD else getattr(e, c) for c in _COLUMNAS_SALUD]
        self.c.execute(
            f"INSERT INTO salud_fuentes (fuente, {', '.join(_COLUMNAS_SALUD)}) "
            f"VALUES (?, {', '.join('?' * len(_COLUMNAS_SALUD))}) ON CONFLICT(fuente) DO UPDATE SET "
            + ", ".join(f"{c}=excluded.{c}" for c in _COLUMNAS_SALUD),
            (e.fuente, *valores),
        )


class Almacen:
    def __init__(self, ruta: str | os.PathLike[str], busy_timeout_ms: int = 10_000,
                 journal_size_limit: int = 16 * 1024 * 1024):
        self.ruta = os.fspath(ruta)
        self.busy_timeout_ms = busy_timeout_ms
        self.journal_size_limit = journal_size_limit
        with self._conexion() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(_ESQUEMA)
            _migrar(c)

    # --- Conexiones ----------------------------------------------------------

    def _conectar(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.ruta, timeout=self.busy_timeout_ms / 1000)
        c.row_factory = sqlite3.Row
        c.execute(f"PRAGMA busy_timeout={int(self.busy_timeout_ms)}")
        c.execute(f"PRAGMA journal_size_limit={int(self.journal_size_limit)}")
        c.execute("PRAGMA synchronous=NORMAL")
        return c

    @contextmanager
    def _conexion(self) -> Iterator[sqlite3.Connection]:
        """Conexión con transacción: confirma al salir bien, deshace si falla, y
        siempre cierra (``with sqlite3.Connection`` solo confirma, no cierra)."""
        c = self._conectar()
        try:
            with c:
                yield c
        finally:
            c.close()

    @contextmanager
    def sesion(self) -> Iterator[Sesion]:
        """Una transacción para todas las escrituras de un ciclo."""
        with self._conexion() as c:
            c.execute("BEGIN IMMEDIATE")
            yield Sesion(c)

    # --- Lecturas ------------------------------------------------------------

    def eventos(self, desde: datetime, hasta: datetime | None = None, limite: int = 500,
                incluir_reemplazados: bool = False) -> list[dict]:
        """Eventos con hora en [desde, hasta], del más reciente al más antiguo,
        cada uno con su último aviso (o ``None``). Sin paginación: ver
        ``listar_eventos``."""
        return self.listar_eventos(desde, hasta, limite=limite, incluir_reemplazados=incluir_reemplazados)[0]

    def listar_eventos(self, desde: datetime, hasta: datetime | None = None, min_magnitud: float | None = None,
                       limite: int = 100, cursor: Cursor | None = None,
                       incluir_reemplazados: bool = False,
                       bbox: tuple[float, float, float, float] | None = None) -> tuple[list[dict], Cursor | None]:
        """Página de eventos con hora en [desde, hasta], del más reciente al más antiguo.

        - ``min_magnitud`` compara con la magnitud máxima entre fuentes.
        - ``bbox`` ``(lat_min, lat_max, lng_min, lng_max)`` filtra por el
          epicentro mostrado del evento (no cruza el antimeridiano).
        - Paginación por *keyset* ``(hora, id)``: pasa como ``cursor`` el
          segundo valor devuelto para pedir la página siguiente; ``None`` =
          no hay más.
        - Cada evento trae ``aviso``: su último aviso (o ``None``), contando
          los de eventos que absorbió.
        """
        sql = "SELECT * FROM eventos WHERE hora >= ?"
        parametros: list = [iso(desde)]
        if hasta is not None:
            sql += " AND hora <= ?"
            parametros.append(iso(hasta))
        if not incluir_reemplazados:
            sql += " AND reemplazado_por IS NULL"
        if min_magnitud is not None:
            sql += " AND magnitud_maxima >= ?"
            parametros.append(min_magnitud)
        if bbox is not None:
            lat_min, lat_max, lng_min, lng_max = bbox
            sql += " AND lat BETWEEN ? AND ? AND lng BETWEEN ? AND ?"
            parametros += [lat_min, lat_max, lng_min, lng_max]
        if cursor is not None:
            sql += " AND (hora < ? OR (hora = ? AND id < ?))"
            parametros += [cursor[0], cursor[0], cursor[1]]
        sql += " ORDER BY hora DESC, id DESC LIMIT ?"
        parametros.append(limite + 1)
        with self._conexion() as c:
            filas = c.execute(sql, parametros).fetchall()
            eventos = [evento_a_dict(f) for f in filas[:limite]]
            for e in eventos:
                fila = c.execute(_SQL_ULTIMO_AVISO, (e["id"], e["id"])).fetchone()
                e["aviso"] = aviso_a_dict(fila) if fila else None
        siguiente = (eventos[-1]["hora"], eventos[-1]["id"]) if len(filas) > limite else None
        return eventos, siguiente

    def avisos_de_evento(self, evento: int) -> list[dict]:
        """Todos los avisos de un evento (y de los que absorbió), en orden de id."""
        with self._conexion() as c:
            return [aviso_a_dict(f) for f in c.execute(
                """SELECT * FROM avisos WHERE evento = ? OR evento IN
                   (SELECT id FROM eventos WHERE reemplazado_por = ?) ORDER BY id""", (evento, evento))]

    def aviso(self, aviso: int) -> dict | None:
        with self._conexion() as c:
            fila = c.execute("SELECT * FROM avisos WHERE id = ?", (aviso,)).fetchone()
        return aviso_a_dict(fila) if fila else None

    def evento(self, evento: int) -> dict | None:
        with self._conexion() as c:
            fila = c.execute("SELECT * FROM eventos WHERE id=?", (evento,)).fetchone()
            if not fila:
                return None
            d = evento_a_dict(fila)
            d["reportes"] = [_reporte(f) for f in c.execute(
                "SELECT * FROM reportes WHERE evento=? ORDER BY fuente", (evento,))]
            return d

    def reportes(self, desde: datetime | None = None) -> list[tuple[Reporte, int | None]]:
        with self._conexion() as c:
            filas = c.execute("SELECT * FROM reportes WHERE hora >= ? ORDER BY hora",
                              (iso(desde) if desde else "",)).fetchall()
        return [(_reporte(f), f["evento"]) for f in filas]

    def avisos(self, despues_de: int | None = None, limite: int = 100, tipo: str | None = None,
               sin_acusar: bool = False) -> list[dict]:
        """Avisos en orden de id. Con ``despues_de`` (Last-Event-ID) devuelve
        solo los posteriores, del más antiguo al más nuevo; sin él, los
        ``limite`` más recientes, del más nuevo al más antiguo."""
        condiciones, parametros = [], []
        if despues_de is not None:
            condiciones.append("id > ?")
            parametros.append(despues_de)
        if tipo:
            condiciones.append("tipo = ?")
            parametros.append(tipo)
        if sin_acusar:
            condiciones.append("acusado_en IS NULL")
        where = (" WHERE " + " AND ".join(condiciones)) if condiciones else ""
        orden = "ASC" if despues_de is not None else "DESC"
        with self._conexion() as c:
            return [aviso_a_dict(f) for f in c.execute(
                f"SELECT * FROM avisos{where} ORDER BY id {orden} LIMIT ?", (*parametros, limite))]

    def ultimo_id_aviso(self) -> int:
        """Último id asignado (aunque esa fila ya se haya purgado)."""
        with self._conexion() as c:
            fila = c.execute("SELECT seq FROM sqlite_sequence WHERE name='avisos'").fetchone()
        return int(fila[0]) if fila else 0

    def acusar_aviso(self, aviso: int, por: str, ahora: datetime) -> bool:
        """Marca un aviso como recibido. ``False`` si no existe o ya estaba acusado
        (se conserva el primer acuse)."""
        with self._conexion() as c:
            cursor = c.execute(
                "UPDATE avisos SET acusado_por=?, acusado_en=? WHERE id=? AND acusado_en IS NULL",
                (por, iso(ahora), aviso),
            )
            return cursor.rowcount == 1

    def alertas(self, solo_vigentes: bool = False, ahora: datetime | None = None,
                limite: int = 200, fuentes: Sequence[str] | None = None) -> list[dict]:
        """``fuentes``: solo las de esas fuentes (p. ej. ``("senapred", "senapred_eventos")``)."""
        condiciones: list[str] = []
        parametros: list = []
        if solo_vigentes:
            ahora = ahora or datetime.now(timezone.utc)
            condiciones.append("estado != 'cancelada' AND reemplazada_por IS NULL"
                               " AND (vigente_hasta IS NULL OR vigente_hasta > ?)")
            parametros.append(iso(ahora))
        if fuentes:
            condiciones.append(f"fuente IN ({','.join('?' * len(fuentes))})")
            parametros.extend(fuentes)
        sql = "SELECT * FROM alertas" + (" WHERE " + " AND ".join(condiciones) if condiciones else "")
        sql += " ORDER BY emitida DESC LIMIT ?"
        parametros.append(limite)
        with self._conexion() as c:
            return [_alerta_dict(f) for f in c.execute(sql, parametros)]

    def identificadores_vigentes(self, fuente: str) -> list[str]:
        with self._conexion() as c:
            return [f["identificador"] for f in c.execute(
                "SELECT identificador FROM alertas WHERE fuente=? AND estado != 'cancelada'"
                " AND reemplazada_por IS NULL", (fuente,))]

    def estados_fuentes(self) -> dict[str, EstadoFuente]:
        with self._conexion() as c:
            return {f["fuente"]: _estado_fuente(f) for f in c.execute("SELECT * FROM salud_fuentes")}

    # --- Retención -----------------------------------------------------------

    def purgar(self, ahora: datetime, reportes_dias: float = 90, avisos_meses: float = 24) -> dict[str, int]:
        """Borra reportes más viejos que ``reportes_dias`` y avisos/alertas más
        viejos que ``avisos_meses``. Los eventos se borran cuando ya no les
        quedan reportes ni avisos."""
        limite_reportes = iso(ahora - timedelta(days=reportes_dias))
        limite_avisos = iso(ahora - timedelta(days=avisos_meses * DIAS_POR_MES))
        with self._conexion() as c:
            borrados = {
                "reportes": c.execute("DELETE FROM reportes WHERE hora < ?", (limite_reportes,)).rowcount,
                "avisos": c.execute("DELETE FROM avisos WHERE creado_en < ?", (limite_avisos,)).rowcount,
                "alertas": c.execute("DELETE FROM alertas WHERE emitida < ?", (limite_avisos,)).rowcount,
            }
            c.execute(
                """DELETE FROM enlaces_focos WHERE
                   NOT EXISTS (SELECT 1 FROM alertas a WHERE a.fuente = foco_fuente AND a.identificador = foco)
                   OR NOT EXISTS (SELECT 1 FROM alertas a
                                  WHERE a.fuente = incendio_fuente AND a.identificador = incendio)""")
            borrados["eventos"] = c.execute(
                """DELETE FROM eventos WHERE hora < ?
                   AND id NOT IN (SELECT evento FROM reportes WHERE evento IS NOT NULL)
                   AND id NOT IN (SELECT evento FROM avisos)
                   AND id NOT IN (SELECT reemplazado_por FROM eventos e2
                                  WHERE e2.reemplazado_por IS NOT NULL AND e2.id IN (SELECT evento FROM avisos))""",
                (limite_reportes,),
            ).rowcount
        return borrados
