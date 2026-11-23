"""Tablas y lecturas propias del servicio, en la misma base SQLite del almacén.

- ``servicio_alertas``: registro de cambios de alertas. La fila de una alerta
  en ``alertas`` se actualiza en el lugar (su ``id`` no cambia), así que no
  sirve como cursor de SSE. Cada vez que el motor entrega una alerta nueva o
  cambiada se agrega aquí una fila con id ``AUTOINCREMENT`` y la foto de la
  alerta en ese momento: es la secuencia ``x`` del cursor SSE.
- ``servicio_webhooks``: cola persistente de entregas (ver ``webhooks.py``).

Las lecturas de eventos paginadas y por aviso viven aquí porque el almacén no
las expone; abren su propia conexión (solo lectura) y se cierran siempre.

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

from sismos_cl.almacen import Almacen, _aviso_dict, _evento_dict, iso

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS servicio_alertas (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    alerta      INTEGER,            -- alertas.id
    creado_en   TEXT NOT NULL,
    datos       TEXT NOT NULL       -- JSON: la alerta como se entregó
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
CREATE INDEX IF NOT EXISTS ix_servicio_webhooks_pendientes ON servicio_webhooks (estado, proximo_intento);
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
        self.almacen = almacen
        self.ruta = almacen.ruta
        with self.conexion() as c:
            c.executescript(_ESQUEMA)

    @contextmanager
    def conexion(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.ruta, timeout=self.almacen.busy_timeout_ms / 1000)
        c.row_factory = sqlite3.Row
        c.execute(f"PRAGMA busy_timeout={int(self.almacen.busy_timeout_ms)}")
        try:
            with c:
                yield c
        finally:
            c.close()

    # --- Registro de alertas -------------------------------------------------

    def registrar_alerta(self, alerta: dict, ahora: datetime, c: sqlite3.Connection | None = None) -> int:
        if c is None:
            with self.conexion() as c2:
                return self.registrar_alerta(alerta, ahora, c2)
        cursor = c.execute("INSERT INTO servicio_alertas (alerta, creado_en, datos) VALUES (?, ?, ?)",
                           (alerta.get("id"), iso(ahora), a_json(alerta)))
        return int(cursor.lastrowid)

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

    def purgar(self, ahora: datetime, dias: float) -> int:
        limite = iso(ahora - timedelta(days=dias))
        with self.conexion() as c:
            n = c.execute("DELETE FROM servicio_alertas WHERE creado_en < ?", (limite,)).rowcount
            n += c.execute("DELETE FROM servicio_webhooks WHERE estado != 'pendiente' AND creado_en < ?",
                           (limite,)).rowcount
        return n

    # --- Lecturas de eventos y avisos ---------------------------------------

    def eventos(self, desde: datetime, min_magnitud: float | None, limite: int,
                cursor: tuple[str, int] | None) -> tuple[list[dict], tuple[str, int] | None]:
        """Eventos con hora ≥ ``desde`` (más reciente primero), sin los
        reemplazados. ``min_magnitud`` compara con la magnitud máxima entre
        fuentes. Paginación por *keyset* ``(hora, id)``; devuelve el cursor
        de la página siguiente o ``None``."""
        sql = "SELECT * FROM eventos WHERE hora >= ? AND reemplazado_por IS NULL"
        parametros: list[Any] = [iso(desde)]
        if min_magnitud is not None:
            sql += " AND magnitud_maxima >= ?"
            parametros.append(min_magnitud)
        if cursor is not None:
            sql += " AND (hora < ? OR (hora = ? AND id < ?))"
            parametros += [cursor[0], cursor[0], cursor[1]]
        sql += " ORDER BY hora DESC, id DESC LIMIT ?"
        parametros.append(limite + 1)
        with self.conexion() as c:
            filas = c.execute(sql, parametros).fetchall()
            eventos = [_evento_dict(f) for f in filas[:limite]]
            for e in eventos:
                fila = c.execute(
                    """SELECT * FROM avisos WHERE evento = ? OR evento IN
                       (SELECT id FROM eventos WHERE reemplazado_por = ?) ORDER BY id DESC LIMIT 1""",
                    (e["id"], e["id"]),
                ).fetchone()
                e["aviso"] = _aviso_dict(fila) if fila else None
        siguiente = (eventos[-1]["hora"], eventos[-1]["id"]) if len(filas) > limite else None
        return eventos, siguiente

    def avisos_de_evento(self, evento: int) -> list[dict]:
        with self.conexion() as c:
            return [_aviso_dict(f) for f in c.execute(
                """SELECT * FROM avisos WHERE evento = ? OR evento IN
                   (SELECT id FROM eventos WHERE reemplazado_por = ?) ORDER BY id""", (evento, evento))]

    def aviso(self, aviso: int) -> dict | None:
        with self.conexion() as c:
            fila = c.execute("SELECT * FROM avisos WHERE id = ?", (aviso,)).fetchone()
        return _aviso_dict(fila) if fila else None


def codificar_cursor(cursor: tuple[str, int] | None) -> str | None:
    if cursor is None:
        return None
    return base64.urlsafe_b64encode(f"{cursor[0]}|{cursor[1]}".encode()).decode().rstrip("=")


def decodificar_cursor(texto: str) -> tuple[str, int]:
    try:
        crudo = base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4)).decode()
        hora, ident = crudo.rsplit("|", 1)
        datetime.fromisoformat(hora.replace("Z", "+00:00"))
        return hora, int(ident)
    except (ValueError, binascii.Error, UnicodeDecodeError) as e:
        raise ValueError("cursor inválido") from e
