"""Fuente SENAPRED: eventos informados (``https://senapred.cl/eventos``).

**Aviso.** Igual que el modo web de ``senapred``, consulta la **API no
documentada** que usa la web pública para sus visitantes anónimos: el mismo
endpoint de AWS AppSync, con la identidad anónima de Cognito y la firma SigV4
de ``senapred.py``. No es un canal oficial de datos: puede cambiar o cerrarse
sin aviso. Por eso la fuente **no** está entre las fuentes por omisión.

Los eventos son los informes de SENAPRED sobre emergencias en curso (sismos
percibidos, incendios estructurales, accidentes, remociones en masa,
inundaciones...). No traen nivel de alerta ni coordenadas, ni enlazan a las
alertas de ``senapred``: solo regiones/comunas por nombre.

Consulta: ``eventosByDate`` (``type = "Evento"``, ``fechaHora`` entre
``ahora - ventana`` y ``ahora + 1 día`` en hora de Chile, orden descendente) con
el filtro de la web: ``isDeleted = false``, ``isActive = true`` e
``isPrincipal = true`` (verificado en vivo el 28-nov-2026).

**Versiones.** Cada actualización inserta un registro **nuevo** (otro ``id``)
con el mismo ``urlAccess`` y ``parentId`` = ``id`` de la versión anterior; la
primera versión trae ``parentId = "parent"`` y solo la vigente tiene
``isPrincipal = true``. Por eso el ``identificador`` es ``urlAccess``.

**Paginación.** DynamoDB corta cada página al leer ~1 MB **antes** de aplicar
el filtro: una página puede venir vacía y aun así traer ``nextToken``. Se sigue
``nextToken`` hasta ``max_paginas``; si se corta, la lista no cuenta como
completa (no suma ausencias).

**Horas.** ``fechaHora`` es hora de Chile con desfase y una fracción rara
(``2026-11-07T20:21:25.2525-03:00``); se lee con ``fecha_senapred``.
``createdAt``/``updatedAt`` son UTC (``Z``) y se guardan tal cual en ``extra``.

Ciclo de vida (el almacén detecta cambios por ``identificador``):

- ``VIGENTE`` si ``parentId == "parent"`` (primera versión), si no
  ``ACTUALIZACION``.
- ``CANCELADA`` (``motivo_baja = "cierre"``) si el título dice "cierre de
  evento"; o (``motivo_baja = "ausente"``) si un evento visto en esta
  ejecución deja de aparecer en ``ausencias_para_cancelar`` consultas
  completas seguidas (2 por omisión), sin contar respuestas vacías ni eventos
  cuya ``fechaHora`` ya salió de la ventana (se olvidan sin cancelar).

Intervalo: 300 s por omisión (los eventos cambian lento), nunca menos de 60 s.
"""

from __future__ import annotations

import logging
import re
import urllib.parse
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta

from sismos_cl.fuentes.base import Resultado
from sismos_cl.fuentes.senapred import (
    ATRIBUCION,
    ENDPOINT_APPSYNC,
    IDENTITY_POOL_ID,
    REGION_AWS,
    ZONA_CHILE,
    FuenteSenapred,
    _metadata,
    _nombres,
    _plano,
    _Seguida,
    areas_web,
    fecha_senapred,
    html_a_texto,
    tipo_web,
)
from sismos_cl.modelos import Alerta, EstadoAlerta, TipoAlerta
from sismos_cl.transporte import Cliente

logger = logging.getLogger(__name__)

FUENTE = "senapred_eventos"
URL_EVENTO = "https://senapred.cl/evento/{}"

CONSULTA_EVENTOS = """query EventosByDate($type: String!, $fechaHora: ModelStringKeyConditionInput,
  $sortDirection: ModelSortDirection, $filter: ModelEventoFilterInput, $limit: Int, $nextToken: String) {
  eventosByDate(type: $type, fechaHora: $fechaHora, sortDirection: $sortDirection,
                filter: $filter, limit: $limit, nextToken: $nextToken) {
    items { id titulo contenido fechaHora isActive isDeleted isPrincipal urlAccess parentId
            createdAt updatedAt metaData variableInformate { nombre } }
    nextToken
  }
}"""

_METEO_EVENTO = ("inundac", "anegam", "nevaz")


def tipo_evento(nombre: str | None, titulo: str | None) -> TipoAlerta:
    """Tipo según ``variableInformate.nombre`` (o ``nombreVariable``) y el título."""
    t = _plano(nombre)
    if t == "sismo":
        # El título de un sismo puede decir "sin riesgo de tsunami".
        return TipoAlerta.EMERGENCIA
    if any(k in t for k in _METEO_EVENTO):
        return TipoAlerta.METEOROLOGICA
    return tipo_web(nombre, titulo)


def _texto(item: dict, clave: str) -> str | None:
    v = item.get(clave)
    return v.strip() if isinstance(v, str) and v.strip() else None


def convertir_evento(item, zona=ZONA_CHILE) -> Alerta | None:
    """Elemento crudo de ``eventosByDate`` -> ``Alerta`` (sin memoria). ``None``
    si le falta ``urlAccess``, título o fecha legibles."""
    if not isinstance(item, dict):
        return None
    url_access, titulo = _texto(item, "urlAccess"), _texto(item, "titulo")
    fecha_cruda = item.get("fechaHora")
    emitida = fecha_senapred(fecha_cruda, zona)
    if url_access is None or titulo is None or emitida is None:
        return None
    titulo = " ".join(titulo.split())
    meta = _metadata(item.get("metaData"))
    vi = item.get("variableInformate")
    nombre = vi.get("nombre") if isinstance(vi, dict) else None
    if not isinstance(nombre, str) or not nombre.strip():
        nombre = meta.get("nombreVariable") if isinstance(meta.get("nombreVariable"), str) else None
    contenido = item.get("contenido") if isinstance(item.get("contenido"), str) else None
    texto = html_a_texto(contenido) or None
    # "(Cierre de evento)" o "(Ampliación de información)" no son parte de la comuna.
    areas, regiones, provincias = areas_web(meta, re.sub(r"\([^)]*\)", " ", titulo), texto)
    padre = _texto(item, "parentId")
    version_anterior = None if padre in (None, "parent") else padre
    extra = {
        "id_senapred": _texto(item, "id"),
        "version_anterior": version_anterior,
        "tipo_evento": nombre.strip() if nombre else None,
        "fecha_hora_original": fecha_cruda,
        "regiones": regiones,
        "comunas": _nombres(meta.get("comunas")),
        "provincias": provincias,
        "creado": _texto(item, "createdAt"),
        "actualizado": _texto(item, "updatedAt"),
        "oficial": True,
    }
    if "cierre de evento" in _plano(titulo):
        estado = EstadoAlerta.CANCELADA
        extra["motivo_baja"] = "cierre"
    else:
        estado = EstadoAlerta.ACTUALIZACION if version_anterior else EstadoAlerta.VIGENTE
    return Alerta(
        fuente=FUENTE,
        identificador=url_access,
        tipo=tipo_evento(nombre, titulo),
        estado=estado,
        titulo=titulo,
        emitida=emitida,
        nivel=None,
        descripcion=texto,
        areas=areas,
        url=URL_EVENTO.format(urllib.parse.quote(url_access, safe="-_.~/")),
        extra=extra,
    )


class FuenteSenapredEventos(FuenteSenapred):
    """Eventos informados por SENAPRED (ver aviso en el docstring del módulo).
    Reusa credenciales, firma y paginación de ``FuenteSenapred``."""

    nombre = FUENTE
    atribucion = ATRIBUCION
    intervalo_s = 300.0
    consulta = CONSULTA_EVENTOS
    campo_graphql = "eventosByDate"

    def __init__(
        self,
        cliente: Cliente | None = None,
        ventana: timedelta | None = None,
        *,
        endpoint: str = ENDPOINT_APPSYNC,
        identity_pool_id: str = IDENTITY_POOL_ID,
        region: str = REGION_AWS,
        intervalo_s: float | None = None,
        ausencias_para_cancelar: int = 2,
        tam_pagina: int = 1000,
        max_paginas: int = 10,
        reloj: Callable[[], datetime] | None = None,
    ):
        super().__init__(cliente, ventana=ventana or timedelta(days=7), endpoint=endpoint,
                         identity_pool_id=identity_pool_id, region=region, intervalo_s=intervalo_s,
                         ausencias_para_cancelar=ausencias_para_cancelar, tam_pagina=tam_pagina,
                         max_paginas=max_paginas, reloj=reloj)

    def variables(self, ahora: datetime, token: str | None = None) -> dict:
        v = super().variables(ahora, token)
        v["type"] = "Evento"
        v["filter"] = {"isDeleted": {"eq": False}, "isActive": {"eq": True}, "isPrincipal": {"eq": True}}
        return v

    def procesar(self, crudos: list, ahora: datetime, completa: bool = True) -> Resultado:
        """Aplica ventana y ciclo de vida a una consulta **exitosa**."""
        limite = ahora - self.ventana
        vistos: dict[str, Alerta] = {}
        descartados = 0
        for crudo in crudos:
            try:
                a = convertir_evento(crudo)
            except Exception:   # un elemento raro no tumba la consulta
                logger.exception("SENAPRED eventos: elemento ilegible")
                a = None
            if a is None:
                descartados += 1
                continue
            if a.emitida >= limite:
                vistos.setdefault(a.identificador, a)   # orden DESC: gana la más reciente
        if descartados:
            logger.warning("SENAPRED eventos: %d elemento(s) sin urlAccess, título o fecha legibles", descartados)

        salida: list[Alerta] = []
        for ident, a in vistos.items():
            if a.estado is EstadoAlerta.CANCELADA:
                self._olvidar(ident)
            else:
                self._seguidas[ident] = _Seguida(a, ())
            salida.append(a)

        sospechosa = not crudos and any(s.alerta.emitida >= limite for s in self._seguidas.values())
        if sospechosa:
            logger.warning("SENAPRED eventos: la consulta no trajo ningún evento; no se cuentan ausencias")
        for ident in list(self._seguidas):
            if ident in vistos:
                self._seguidas[ident].faltas = 0
                continue
            seguida = self._seguidas[ident]
            if seguida.alerta.emitida < limite:
                logger.info("SENAPRED eventos: %s salió de la ventana; se deja de seguir", ident)
                self._olvidar(ident)
            elif completa and not sospechosa:
                seguida.faltas += 1
                if seguida.faltas >= self.ausencias:
                    a = seguida.alerta
                    salida.append(replace(a, estado=EstadoAlerta.CANCELADA,
                                          extra={**a.extra, "motivo_baja": "ausente"}))
                    self._olvidar(ident)
        return Resultado(alertas=salida)
