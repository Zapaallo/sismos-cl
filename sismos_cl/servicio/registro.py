"""Tablas propias del servicio, en la misma base SQLite del almacén.

- ``servicio_alertas``: registro de cambios de alertas. La fila de una alerta
  en ``alertas`` se actualiza en el lugar (su ``id`` no cambia), así que no
  sirve como cursor de SSE. Cada versión de una alerta (``alertas.id`` +
  ``modificada_en``) se anota aquí una vez, con id ``AUTOINCREMENT`` y la foto
  de la alerta: es la secuencia ``x`` del cursor SSE. ``UNIQUE (alerta,
  modificada_en)`` hace idempotente el registro.
- ``servicio_webhooks``: cola persistente de entregas (ver ``webhooks.py``);
  ``UNIQUE (url, evento, ref)`` evita encolar dos veces lo mismo.
- ``servicio_meta``: marcas de agua (último aviso ya registrado).

El registro se **reconcilia** contra el almacén (ver ``difusion.Puente``): lo
que el motor confirmó y el servicio no alcanzó a registrar (caída entre ambos
pasos) se recupera al arrancar o en la próxima reconciliación.

Este módulo no depende de FastAPI.
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from enum import Enum
from typing import Any

from sismos_cl import almacen as _almacen
from sismos_cl.almacen import Almacen, aviso_a_dict, iso

ENTERO_MAX = 2**63 - 1

# El almacén no expone (aún) el conversor de filas de alertas.
_alerta_a_dict = getattr(_almacen, "alerta_a_dict", None) or _almacen._alerta_dict

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS servicio_alertas (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    alerta         INTEGER,            -- alertas.id
    creado_en      TEXT NOT NULL,
    datos          TEXT NOT NULL       -- JSON: la alerta como se entregó
);
CREATE TABLE IF NOT EXISTS servicio_webhooks (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    url              TEXT NOT NULL,
    evento           TEXT NOT NULL,     -- aviso | alerta
    ref              TEXT NOT NULL,     -- id SSE del contenido (a123 / x45)
    cuerpo           TEXT NOT NULL,     -- JSON exacto que se firma y envía
    creado_en        TEXT NOT NULL,
    intentos         INTEGER NOT NULL DEFAULT 0,
    proximo_intento  TEXT NOT NULL,
    estado           TEXT NOT NULL DEFAULT 'pendiente',   -- pendiente | entregado | fallido
    ultimo_error     TEXT,
    entregado_en     TEXT
);
CREATE TABLE IF NOT EXISTS servicio_meta (
    clave  TEXT PRIMARY KEY,
    valor  TEXT
);
CREATE INDEX IF NOT EXISTS ix_servicio_webhooks_pendientes ON servicio_webhooks (estado, proximo_intento);
CREATE UNIQUE INDEX IF NOT EXISTS ux_servicio_webhooks ON servicio_webhooks (url, evento, ref);
CREATE INDEX IF NOT EXISTS ix_servicio_webhooks_creado ON servicio_webhooks (creado_en);
CREATE INDEX IF NOT EXISTS ix_servicio_alertas_creado ON servicio_alertas (creado_en);
"""
_ESQUEMA_VERSION = """
CREATE UNIQUE INDEX IF NOT EXISTS ux_servicio_alertas_version ON servicio_alertas (alerta, modificada_en);
"""


def a_json(obj: Any) -> str:
    """JSON compacto; horas como ISO 8601 UTC, dataclasses y enums como valores."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=_por_defecto)


def _por_defecto(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return iso(obj)
    if isinstance(obj, Enum):
        return obj.value
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    if isinstance(obj, (set, frozenset, tuple)):
        return list(obj)
    raise TypeError(f"no serializable: {type(obj).__name__}")


def a_plano(obj: Any) -> Any:
    """El objeto convertido a tipos JSON (para respuestas de FastAPI)."""
    return json.loads(a_json(obj))


class Registro:
    def __init__(self, almacen: Almacen):
        if almacen.ruta in ("", ":memory:") or almacen.ruta.startswith("file::memory:"):
            raise ValueError("el servicio necesita una base SQLite en archivo (no ':memory:')")
        self.almacen = almacen
        self.ruta = almacen.ruta
        with self.conexion() as c:
            c.executescript(_ESQUEMA)
            columnas = {f[1] for f in c.execute("PRAGMA table_info(servicio_alertas)")}
            if "modificada_en" not in columnas:
                c.execute("ALTER TABLE servicio_alertas ADD COLUMN modificada_en TEXT")
            c.executescript(_ESQUEMA_VERSION)

    @contextmanager
    def conexion(self) -> Iterator[sqlite3.Connection]:
        """Conexión con transacción (confirma al salir bien), con los mismos
        PRAGMA que el almacén; siempre se cierra."""
        c = sqlite3.connect(self.ruta, timeout=self.almacen.busy_timeout_ms / 1000)
        c.row_factory = sqlite3.Row
        c.execute(f"PRAGMA busy_timeout={int(self.almacen.busy_timeout_ms)}")
        c.execute(f"PRAGMA journal_size_limit={int(self.almacen.journal_size_limit)}")
        c.execute("PRAGMA synchronous=NORMAL")
        try:
            with c:
                yield c
        finally:
            c.close()

    # --- Meta ----------------------------------------------------------------

    @staticmethod
    def leer_meta(c: sqlite3.Connection, clave: str) -> str | None:
        fila = c.execute("SELECT valor FROM servicio_meta WHERE clave=?", (clave,)).fetchone()
        return fila[0] if fila else None

    @staticmethod
    def guardar_meta(c: sqlite3.Connection, clave: str, valor: str) -> None:
        c.execute("INSERT INTO servicio_meta (clave, valor) VALUES (?, ?) "
                  "ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor", (clave, valor))

    # --- Registro de alertas -------------------------------------------------

    @staticmethod
    def alertas_sin_registrar(c: sqlite3.Connection, desde: str, limite: int) -> list[dict]:
        """Versiones de alertas (modificadas desde ``desde``) que aún no están en
        el registro, en orden de modificación."""
        return [_alerta_a_dict(f) for f in c.execute(
            """SELECT * FROM alertas a WHERE a.modificada_en >= ? AND NOT EXISTS
               (SELECT 1 FROM servicio_alertas s WHERE s.alerta = a.id AND s.modificada_en = a.modificada_en)
               ORDER BY a.modificada_en, a.id LIMIT ?""", (desde, limite))]

    @staticmethod
    def avisos_despues_de(c: sqlite3.Connection, despues_de: int, limite: int) -> list[dict]:
        return [aviso_a_dict(f) for f in c.execute("SELECT * FROM avisos WHERE id > ? ORDER BY id LIMIT ?",
                                                   (despues_de, limite))]

    @staticmethod
    def registrar_alerta(c: sqlite3.Connection, alerta: dict, ahora: datetime) -> int | None:
        """Anota una versión de alerta. ``None`` si ya estaba (idempotente)."""
        cursor = c.execute(
            "INSERT OR IGNORE INTO servicio_alertas (alerta, modificada_en, creado_en, datos) VALUES (?, ?, ?, ?)",
            (alerta.get("id"), alerta.get("modificada_en"), iso(ahora), a_json(alerta)))
        return int(cursor.lastrowid) if cursor.rowcount == 1 else None

    def ultimo_id_alerta(self) -> int:
        with self.conexion() as c:
            fila = c.execute("SELECT seq FROM sqlite_sequence WHERE name='servicio_alertas'").fetchone()
        return int(fila[0]) if fila else 0

    def alertas_despues_de(self, despues_de: int, limite: int) -> list[tuple[int, str, dict]]:
        """(seq, creado_en, alerta) posteriores a ``despues_de``, del más antiguo al más nuevo."""
        with self.conexion() as c:
            filas = c.execute("SELECT id, creado_en, datos FROM servicio_alertas WHERE id > ? ORDER BY id LIMIT ?",
                              (despues_de, limite)).fetchall()
        return [(f["id"], f["creado_en"], json.loads(f["datos"])) for f in filas]

    def pendientes(self, aviso_desde: int, alerta_desde: int, limite: int
                   ) -> tuple[list[dict], list[tuple[int, str, dict]]]:
        """Avisos y cambios de alertas posteriores a cada cursor, leídos en una
        misma transacción de lectura (una foto coherente de ambas secuencias)."""
        with self.conexion() as c:
            c.execute("BEGIN")
            avisos = self.avisos_despues_de(c, aviso_desde, limite)
            filas = c.execute("SELECT id, creado_en, datos FROM servicio_alertas WHERE id > ? ORDER BY id LIMIT ?",
                              (alerta_desde, limite)).fetchall()
        return avisos, [(f["id"], f["creado_en"], json.loads(f["datos"])) for f in filas]

    def purgar(self, ahora: datetime, dias: float) -> int:
        """Borra el registro de alertas y las entregas terminadas más viejas que
        ``dias``. Las versiones de alertas que siguen en ``alertas`` se
        conservan (si no, la reconciliación las volvería a registrar)."""
        limite = iso(ahora - timedelta(days=dias))
        with self.conexion() as c:
            n = c.execute(
                """DELETE FROM servicio_alertas WHERE creado_en < ? AND NOT EXISTS
                   (SELECT 1 FROM alertas a WHERE a.id = servicio_alertas.alerta
                    AND a.modificada_en = servicio_alertas.modificada_en)""", (limite,)).rowcount
            n += c.execute("DELETE FROM servicio_webhooks WHERE estado != 'pendiente' AND creado_en < ?",
                           (limite,)).rowcount
        return n

    # --- Lecturas (atajos al almacén) ---------------------------------------

    def eventos(self, desde: datetime, min_magnitud: float | None, limite: int,
                cursor: tuple[str, int] | None) -> tuple[list[dict], tuple[str, int] | None]:
        """Ver ``Almacen.listar_eventos``."""
        return self.almacen.listar_eventos(desde, min_magnitud=min_magnitud, limite=limite, cursor=cursor)

    def avisos_de_evento(self, evento: int) -> list[dict]:
        return self.almacen.avisos_de_evento(evento)

    def aviso(self, aviso: int) -> dict | None:
        return self.almacen.aviso(aviso)


def codificar_cursor(cursor: tuple[str, int] | None) -> str | None:
    if cursor is None:
        return None
    return base64.urlsafe_b64encode(f"{cursor[0]}|{cursor[1]}".encode()).decode().rstrip("=")


def decodificar_cursor(texto: str) -> tuple[str, int]:
    """Cursor de ``/eventos``. Devuelve la hora normalizada (ISO UTC de largo
    fijo, como se guarda) para que la comparación como texto sea correcta."""
    try:
        crudo = base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4)).decode()
        hora, ident = crudo.rsplit("|", 1)
        momento = datetime.fromisoformat(hora.replace("Z", "+00:00"))
        if momento.tzinfo is None:
            raise ValueError("hora sin zona")
        if not ident.isascii() or not ident.isdigit():
            raise ValueError("id inválido")
        n = int(ident)
        if n > ENTERO_MAX:
            raise ValueError("id fuera de rango")
        return iso(momento), n
    except (ValueError, binascii.Error, UnicodeDecodeError) as e:
        raise ValueError("cursor inválido") from e
