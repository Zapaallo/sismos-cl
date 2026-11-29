"""Transporte HTTP mínimo, solo con la biblioteca estándar.

Las fuentes reciben un ``ClienteHttp`` (o cualquier objeto con los mismos
métodos ``get`` / ``post``), así las pruebas inyectan un cliente falso y nunca
tocan la red.

``CacheCondicional`` guarda por URL el ETag / Last-Modified y el valor ya
procesado de la última respuesta, para pedir con ``If-None-Match`` /
``If-Modified-Since`` y reutilizar el valor ante un 304.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol

from sismos_cl import __version__
from sismos_cl.fuentes.base import FuenteNoDisponible

# Formato estándar de bots ("compatible; nombre/versión; +url"): identifica
# al cliente con honestidad y es el que aceptan balanceadores que rechazan
# agentes sin ese formato (p. ej. snamchile.cl).
USER_AGENT = f"Mozilla/5.0 (compatible; sismos-cl/{__version__}; +https://github.com/Zapaallo/sismos-cl)"


@dataclass(frozen=True)
class Respuesta:
    estado: int
    cuerpo: bytes = b""
    cabeceras: dict[str, str] = field(default_factory=dict)   # nombres en minúscula

    def cabecera(self, nombre: str) -> str | None:
        return self.cabeceras.get(nombre.lower())

    def texto(self) -> str:
        # Varias fuentes publican UTF-8 sin declararlo.
        return self.cuerpo.decode("utf-8", errors="replace")


class Cliente(Protocol):
    def get(self, url: str, cabeceras: dict[str, str] | None = None) -> Respuesta: ...

    # Solo lo usan las fuentes que consultan una API por POST (p. ej. SENAPRED
    # web); los clientes falsos de las demás pruebas pueden no implementarlo.
    def post(self, url: str, cuerpo: bytes, cabeceras: dict[str, str] | None = None) -> Respuesta: ...


class ClienteHttp:
    """GET/POST con urllib. Devuelve cualquier estado HTTP como ``Respuesta``
    (incluidos 304 y 4xx/5xx); solo los errores de red lanzan
    ``FuenteNoDisponible``."""

    def __init__(self, timeout_s: float = 15.0, user_agent: str = USER_AGENT,
                 max_bytes: int = 20 * 1024 * 1024):
        self.timeout_s = timeout_s
        self.user_agent = user_agent
        self.max_bytes = max_bytes

    def get(self, url: str, cabeceras: dict[str, str] | None = None) -> Respuesta:
        return self._pedir("GET", url, None, cabeceras)

    def post(self, url: str, cuerpo: bytes, cabeceras: dict[str, str] | None = None) -> Respuesta:
        return self._pedir("POST", url, cuerpo, cabeceras)

    def _pedir(self, metodo: str, url: str, cuerpo: bytes | None,
               cabeceras: dict[str, str] | None) -> Respuesta:
        pedido = urllib.request.Request(url, data=cuerpo, method=metodo, headers={
            "User-Agent": self.user_agent, "Accept-Encoding": "identity", **(cabeceras or {}),
        })
        try:
            with urllib.request.urlopen(pedido, timeout=self.timeout_s) as r:
                datos = r.read(self.max_bytes + 1)
                if len(datos) > self.max_bytes:
                    raise FuenteNoDisponible(f"respuesta demasiado grande: {url}")
                return Respuesta(r.status, datos, {k.lower(): v for k, v in r.headers.items()})
        except urllib.error.HTTPError as e:
            # 304 y los códigos de error llegan como excepción en urllib.
            datos = e.read(self.max_bytes + 1) if e.fp else b""
            return Respuesta(e.code, datos[:self.max_bytes],
                             {k.lower(): v for k, v in (e.headers or {}).items()})
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            raise FuenteNoDisponible(f"sin conexión con {url}: {e}") from e


class CacheCondicional:
    """Validadores HTTP y último valor procesado, por URL."""

    def __init__(self) -> None:
        self._por_url: dict[str, tuple[str | None, str | None, Any]] = {}

    def cabeceras(self, url: str) -> dict[str, str]:
        guardado = self._por_url.get(url)
        if not guardado:
            return {}
        etag, modificado, _ = guardado
        cabeceras = {}
        if etag:
            cabeceras["If-None-Match"] = etag
        if modificado:
            cabeceras["If-Modified-Since"] = modificado
        return cabeceras

    def tiene(self, url: str) -> bool:
        return url in self._por_url

    def valor(self, url: str) -> Any:
        return self._por_url[url][2]

    def guardar(self, url: str, respuesta: Respuesta, valor: Any) -> None:
        etag = respuesta.cabecera("etag")
        modificado = respuesta.cabecera("last-modified")
        if etag or modificado:
            self._por_url[url] = (etag, modificado, valor)
        else:
            self._por_url.pop(url, None)

    def conservar_solo(self, urls: set[str]) -> None:
        for url in list(self._por_url):
            if url not in urls:
                del self._por_url[url]
