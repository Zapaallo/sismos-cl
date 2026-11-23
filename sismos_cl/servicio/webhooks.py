"""Webhooks: cola persistente en SQLite, firma HMAC-SHA256 y reintentos.

Cada aviso o alerta se encola una vez por URL (tabla ``servicio_webhooks``,
``UNIQUE (url, evento, ref)``) en la misma transacción que lo registra; un
hilo propio entrega lo pendiente. Así el motor nunca espera a la red y un
reinicio no pierde entregas: al arrancar, el hilo retoma lo que quedó
pendiente.

Petición: ``POST`` con cuerpo JSON ``{"evento": "aviso"|"alerta", "id":
"a123"|"x45", "datos": {...}}`` y cabeceras:

- ``X-Sismos-Evento``: ``aviso`` o ``alerta``.
- ``X-Sismos-Entrega``: id de la entrega (igual en todos sus reintentos).
- ``X-Sismos-Timestamp``: segundos Unix del envío.
- ``X-Sismos-Firma``: ``sha256=<hex>`` = HMAC-SHA256(secreto, ``"<timestamp>.<cuerpo>"``).

Éxito: cualquier respuesta 2xx. Las redirecciones **no** se siguen (cuentan
como fallo). Si no, se reintenta con espera ``base × 2^(intentos-1)`` (tope
``espera_max_s``) hasta ``max_intentos``; después la entrega queda
``fallido``.

Destinos: por defecto solo direcciones IP públicas. Loopback, redes
privadas, *link-local* (incluida la de metadatos de nubes, 169.254.169.254),
CGNAT, multicast y reservadas se rechazan salvo que estén en
``redes_permitidas`` (CIDR). La IP se comprueba **después** de conectar y
antes de enviar nada (protege contra *DNS rebinding*). No se usan los
proxies del entorno.

Este módulo no depende de FastAPI.
"""

from __future__ import annotations

import functools
import hashlib
import hmac
import http.client
import ipaddress
import logging
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta, timezone

from sismos_cl import __version__
from sismos_cl.almacen import desde_iso, iso
from sismos_cl.servicio.redaccion import redactar, solo_host
from sismos_cl.servicio.registro import Registro, a_json

logger = logging.getLogger(__name__)

# (url, cuerpo, cabeceras, timeout_s) -> código HTTP. Lanza si no hubo respuesta.
Enviador = Callable[[str, bytes, dict[str, str], float], int]
Red = ipaddress.IPv4Network | ipaddress.IPv6Network


def firmar(secreto: str, timestamp: int, cuerpo: bytes) -> str:
    mensaje = str(timestamp).encode() + b"." + cuerpo
    return "sha256=" + hmac.new(secreto.encode(), mensaje, hashlib.sha256).hexdigest()


def verificar(secreto: str, timestamp: str | int | None, cuerpo: bytes, firma: str | None,
              ahora: float | None = None, tolerancia_s: float = 300) -> bool:
    """Lo que debe hacer el receptor: rechazar timestamps fuera de
    ``tolerancia_s`` respecto de ``ahora`` (por defecto ``time.time()``) y
    comparar la firma en tiempo constante. Cabeceras ausentes → ``False``."""
    if not isinstance(firma, str) or isinstance(timestamp, bool) or not isinstance(timestamp, (str, int)):
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    ahora = time.time() if ahora is None else ahora
    if abs(ahora - ts) > tolerancia_s:
        return False
    return hmac.compare_digest(firmar(secreto, ts, cuerpo), firma)


# --- Envío HTTP con destinos restringidos ------------------------------------------

class DestinoNoPermitido(OSError):
    """La URL resolvió a una IP que no es pública ni está permitida."""


def leer_redes(textos: Iterable[str]) -> tuple[Red, ...]:
    return tuple(ipaddress.ip_network(t.strip(), strict=False) for t in textos if t.strip())


def ip_permitida(ip: str, redes_permitidas: Sequence[Red] = ()) -> bool:
    direccion = ipaddress.ip_address(ip.split("%", 1)[0])
    if isinstance(direccion, ipaddress.IPv6Address) and direccion.ipv4_mapped is not None:
        direccion = direccion.ipv4_mapped
    if any(direccion.version == red.version and direccion in red for red in redes_permitidas):
        return True
    return direccion.is_global and not direccion.is_multicast


class _ConexionHTTP(http.client.HTTPConnection):
    def __init__(self, *args, redes_permitidas: Sequence[Red] = (), **kwargs):
        self._redes = tuple(redes_permitidas)
        super().__init__(*args, **kwargs)

    def connect(self) -> None:
        super().connect()
        ip = self.sock.getpeername()[0]
        if not ip_permitida(ip, self._redes):
            self.sock.close()
            self.sock = None
            raise DestinoNoPermitido(f"destino no permitido ({ip}); ver SISMOS_WEBHOOK_REDES_PERMITIDAS")


class _ConexionHTTPS(http.client.HTTPSConnection, _ConexionHTTP):
    """MRO: HTTPSConnection.connect → _ConexionHTTP.connect (comprueba la IP) → TLS."""


class _ManejadorHTTP(urllib.request.HTTPHandler):
    def __init__(self, redes: Sequence[Red]):
        super().__init__()
        self._redes = redes

    def http_open(self, req):
        return self.do_open(functools.partial(_ConexionHTTP, redes_permitidas=self._redes), req)


class _ManejadorHTTPS(urllib.request.HTTPSHandler):
    def __init__(self, redes: Sequence[Red]):
        super().__init__()
        self._redes = redes

    def https_open(self, req):
        return self.do_open(functools.partial(_ConexionHTTPS, redes_permitidas=self._redes), req,
                            context=self._context)


class _SinRedirecciones(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None   # urllib levanta HTTPError con el 3xx: cuenta como fallo


def crear_enviador(redes_permitidas: Sequence[Red] = ()) -> Enviador:
    """Enviador urllib: sin redirecciones, sin proxies, solo destinos públicos
    o dentro de ``redes_permitidas``."""
    redes = tuple(redes_permitidas)
    abridor = urllib.request.build_opener(urllib.request.ProxyHandler({}), _SinRedirecciones(),
                                          _ManejadorHTTP(redes), _ManejadorHTTPS(redes))

    def enviar(url: str, cuerpo: bytes, cabeceras: dict[str, str], timeout_s: float) -> int:
        pedido = urllib.request.Request(url, data=cuerpo, headers=cabeceras, method="POST")
        try:
            with abridor.open(pedido, timeout=timeout_s) as r:
                return r.status
        except urllib.error.HTTPError as e:
            with e:
                return e.code
        except urllib.error.URLError as e:
            if isinstance(e.reason, DestinoNoPermitido):
                raise e.reason from None
            raise

    return enviar


enviar_urllib: Enviador = crear_enviador()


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
        """Encola en la conexión ``c`` (misma transacción que el registro).
        Idempotente: lo ya encolado para esa URL y ``ref`` se ignora."""
        if not self.urls:
            return
        cuerpo = a_json({"evento": evento, "id": ref, "datos": datos})
        for url in self.urls:
            c.execute(
                "INSERT OR IGNORE INTO servicio_webhooks (url, evento, ref, cuerpo, creado_en, proximo_intento) "
                "VALUES (?, ?, ?, ?, ?, ?)", (url, evento, ref, cuerpo, iso(ahora), iso(ahora)))

    def avisar(self) -> None:
        """Despierta al hilo (hay algo nuevo en la cola)."""
        self._despertar.set()

    def espera(self, intentos: int) -> float:
        return min(self.espera_base_s * (2 ** max(intentos - 1, 0)), self.espera_max_s)

    def procesar(self, limite_por_url: int = 20) -> int:
        """Entrega lo pendiente que ya toca, en orden de id dentro de cada URL e
        intercalando URLs. Si una URL falla, sus demás entregas esperan a la
        próxima ronda: una URL caída cuesta a lo más un *timeout* por ronda y
        no frena a las otras. Devuelve cuántas entregas intentó."""
        ahora = iso(self.reloj())
        with self.registro.conexion() as c:
            urls = [f[0] for f in c.execute(
                "SELECT DISTINCT url FROM servicio_webhooks WHERE estado='pendiente' AND proximo_intento <= ?",
                (ahora,))]
            pendientes = {u: list(c.execute(
                "SELECT * FROM servicio_webhooks WHERE estado='pendiente' AND proximo_intento <= ? AND url = ? "
                "ORDER BY id LIMIT ?", (ahora, u, limite_por_url))) for u in urls}
        intentadas = 0
        while pendientes:
            for url in list(pendientes):
                if self._parar.is_set() and self._hilo is not None:
                    return intentadas
                fila = pendientes[url].pop(0)
                intentadas += 1
                if not self._entregar(fila) or not pendientes[url]:
                    del pendientes[url]
        return intentadas

    def _entregar(self, f) -> bool:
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
                return True
            error = redactar(error, largo_max=500) or ""
            estado = "fallido" if intentos >= self.max_intentos else "pendiente"
            proximo = ahora + timedelta(seconds=self.espera(intentos))
            c.execute("UPDATE servicio_webhooks SET estado=?, intentos=?, proximo_intento=?, ultimo_error=? "
                      "WHERE id=?", (estado, intentos, iso(proximo), error, f["id"]))
        # Solo el host en el log: la ruta o la query pueden llevar el token del webhook.
        logger.warning("sismos: webhook %s (entrega %s, intento %d) falló: %s%s", solo_host(f["url"]), f["id"],
                       intentos, error, " — se descarta" if estado == "fallido" else "")
        return False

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
            # Se limpia ANTES de procesar: un avisar() durante el proceso no se pierde.
            self._despertar.clear()
            try:
                while self.procesar() and not self._parar.is_set():
                    pass
                espera = self.segundos_hasta_proximo()
            except Exception:
                logger.exception("sismos: falló el despacho de webhooks")
                espera = 5.0
            self._despertar.wait(espera)

    def detener(self, timeout_s: float = 15.0) -> None:
        self._parar.set()
        self._despertar.set()
        if self._hilo:
            self._hilo.join(timeout=timeout_s)
