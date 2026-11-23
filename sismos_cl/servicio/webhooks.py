"""Webhooks: cola persistente en SQLite, firma HMAC-SHA256 y reintentos.

Cada aviso o alerta se encola una vez por URL (tabla ``servicio_webhooks``)
en la misma transacción que lo registra; un hilo propio entrega lo pendiente.
Así el motor nunca espera a la red y un reinicio no pierde entregas: al
arrancar, el hilo retoma lo que quedó pendiente.

Petición: ``POST`` con cuerpo JSON ``{"evento": "aviso"|"alerta", "id":
"a123"|"x45", "datos": {...}}`` y cabeceras:

- ``X-Sismos-Evento``: ``aviso`` o ``alerta``.
- ``X-Sismos-Entrega``: id de la entrega (igual en todos sus reintentos).
- ``X-Sismos-Timestamp``: segundos Unix del envío.
- ``X-Sismos-Firma``: ``sha256=<hex>`` = HMAC-SHA256(secreto, ``"<timestamp>.<cuerpo>"``).

Éxito: cualquier respuesta 2xx. Si no, se reintenta con espera
``base × 2^(intentos-1)`` (tope ``espera_max_s``) hasta ``max_intentos``;
después la entrega queda ``fallido``.

Este módulo no depende de FastAPI.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone

from sismos_cl import __version__
from sismos_cl.almacen import desde_iso, iso
from sismos_cl.servicio.registro import Registro, a_json

logger = logging.getLogger(__name__)

# (url, cuerpo, cabeceras, timeout_s) -> código HTTP. Lanza si no hubo respuesta.
Enviador = Callable[[str, bytes, dict[str, str], float], int]


def firmar(secreto: str, timestamp: int, cuerpo: bytes) -> str:
    mensaje = str(timestamp).encode() + b"." + cuerpo
    return "sha256=" + hmac.new(secreto.encode(), mensaje, hashlib.sha256).hexdigest()


def verificar(secreto: str, timestamp: str, cuerpo: bytes, firma: str, ahora: float | None = None,
              tolerancia_s: float = 300) -> bool:
    """Lo que debe hacer el receptor: comparar en tiempo constante y rechazar timestamps viejos."""
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if ahora is not None and abs(ahora - ts) > tolerancia_s:
        return False
    return hmac.compare_digest(firmar(secreto, ts, cuerpo), firma)


def enviar_urllib(url: str, cuerpo: bytes, cabeceras: dict[str, str], timeout_s: float) -> int:
    pedido = urllib.request.Request(url, data=cuerpo, headers=cabeceras, method="POST")
    try:
        with urllib.request.urlopen(pedido, timeout=timeout_s) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


class ColaWebhooks:
    def __init__(self, registro: Registro, urls: Sequence[str], secreto: str | None,
                 enviar: Enviador = enviar_urllib, reloj: Callable[[], datetime] = _ahora,
                 max_intentos: int = 15, espera_base_s: float = 5.0, espera_max_s: float = 3600.0,
                 timeout_s: float = 10.0):
        if urls and not secreto:
            raise ValueError("los webhooks requieren un secreto")
        self.registro = registro
        self.urls = tuple(urls)
        self.secreto = secreto or ""
        self.enviar = enviar
        self.reloj = reloj
        self.max_intentos = max_intentos
        self.espera_base_s = espera_base_s
        self.espera_max_s = espera_max_s
        self.timeout_s = timeout_s
        self._despertar = threading.Event()
        self._parar = threading.Event()
        self._hilo: threading.Thread | None = None

    @property
    def activa(self) -> bool:
        return bool(self.urls)

    def encolar(self, c, evento: str, ref: str, datos: dict, ahora: datetime) -> None:
        """Encola en la conexión ``c`` (misma transacción que el registro)."""
        if not self.urls:
            return
        cuerpo = a_json({"evento": evento, "id": ref, "datos": datos})
        for url in self.urls:
            c.execute(
                "INSERT INTO servicio_webhooks (url, evento, ref, cuerpo, creado_en, proximo_intento) "
                "VALUES (?, ?, ?, ?, ?, ?)", (url, evento, ref, cuerpo, iso(ahora), iso(ahora)))

    def avisar(self) -> None:
        """Despierta al hilo (hay algo nuevo en la cola)."""
        self._despertar.set()

    def espera(self, intentos: int) -> float:
        return min(self.espera_base_s * (2 ** max(intentos - 1, 0)), self.espera_max_s)

    def procesar(self, limite: int = 50) -> int:
        """Entrega lo pendiente que ya toca. Devuelve cuántas entregas intentó."""
        ahora = self.reloj()
        with self.registro.conexion() as c:
            filas = c.execute(
                "SELECT * FROM servicio_webhooks WHERE estado='pendiente' AND proximo_intento <= ? "
                "ORDER BY id LIMIT ?", (iso(ahora), limite)).fetchall()
        for f in filas:
            if self._parar.is_set() and self._hilo is not None:
                break
            self._entregar(f)
        return len(filas)

    def _entregar(self, f) -> None:
        cuerpo = f["cuerpo"].encode("utf-8")
        ts = int(self.reloj().timestamp())
        cabeceras = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": f"sismos-cl/{__version__} (webhook)",
            "X-Sismos-Evento": f["evento"],
            "X-Sismos-Entrega": str(f["id"]),
            "X-Sismos-Timestamp": str(ts),
            "X-Sismos-Firma": firmar(self.secreto, ts, cuerpo),
        }
        error: str | None = None
        try:
            codigo = self.enviar(f["url"], cuerpo, cabeceras, self.timeout_s)
            if not 200 <= codigo < 300:
                error = f"HTTP {codigo}"
        except Exception as e:
            error = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
        ahora = self.reloj()
        intentos = f["intentos"] + 1
        with self.registro.conexion() as c:
            if error is None:
                c.execute("UPDATE servicio_webhooks SET estado='entregado', intentos=?, entregado_en=?, "
                          "ultimo_error=NULL WHERE id=?", (intentos, iso(ahora), f["id"]))
                return
            estado = "fallido" if intentos >= self.max_intentos else "pendiente"
            proximo = ahora + timedelta(seconds=self.espera(intentos))
            c.execute("UPDATE servicio_webhooks SET estado=?, intentos=?, proximo_intento=?, ultimo_error=? "
                      "WHERE id=?", (estado, intentos, iso(proximo), error[:500], f["id"]))
        # Sin la URL completa en el log: puede llevar credenciales en la query.
        logger.warning("sismos: webhook %s (entrega %s, intento %d) falló: %s%s", _host(f["url"]), f["id"],
                       intentos, error, " — se descarta" if estado == "fallido" else "")

    def resumen(self) -> dict[str, int]:
        with self.registro.conexion() as c:
            filas = c.execute("SELECT estado, COUNT(*) AS n FROM servicio_webhooks GROUP BY estado").fetchall()
        return {f["estado"]: f["n"] for f in filas}

    def segundos_hasta_proximo(self, tope: float = 30.0) -> float:
        with self.registro.conexion() as c:
            fila = c.execute("SELECT MIN(proximo_intento) FROM servicio_webhooks WHERE estado='pendiente'").fetchone()
        if not fila or not fila[0]:
            return tope
        return max(0.05, min(tope, (desde_iso(fila[0]) - self.reloj()).total_seconds()))

    # --- Hilo --------------------------------------------------------------------

    def iniciar(self) -> None:
        if not self.urls or (self._hilo and self._hilo.is_alive()):
            return
        self._parar.clear()
        self._hilo = threading.Thread(target=self._bucle, name="sismos-webhooks", daemon=True)
        self._hilo.start()

    def _bucle(self) -> None:
        while not self._parar.is_set():
            try:
                while self.procesar() and not self._parar.is_set():
                    pass
                espera = self.segundos_hasta_proximo()
            except Exception:
                logger.exception("sismos: falló el despacho de webhooks")
                espera = 5.0
            self._despertar.wait(espera)
            self._despertar.clear()

    def detener(self, timeout_s: float = 15.0) -> None:
        self._parar.set()
        self._despertar.set()
        if self._hilo:
            self._hilo.join(timeout=timeout_s)


def _host(url: str) -> str:
    from urllib.parse import urlsplit
    partes = urlsplit(url)
    return f"{partes.scheme}://{partes.hostname or ''}{partes.path}"
