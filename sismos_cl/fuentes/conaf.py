"""Fuente CONAF: incendios forestales en curso y del día, según CONAF.

Canal (revisado en vivo, 22-nov-2026; detalle en docs/FUENTES_INCENDIOS.md):

La página oficial «Situación actual y pronóstico de incendios»
(``URL_PAGINA``, sección «Reporte Incendios Forestales») muestra un tablero
Power BI «publicado en la web» con el aviso «Información actualizada cada 5
minutos». Sus datos salen de la misma base que la capa pública ArcGIS
``incendios_base`` de la organización ArcGIS de CONAF (GEPRIF):

    https://services5.arcgis.com/A1ELWse9bRAi2JiV/arcgis/rest/services/incendios_base/FeatureServer/0

Esa capa es un FeatureServer estándar (solo consulta, sin clave): un
registro por incendio de la temporada en curso (desde el 1 de julio), con
``id``, ``nombre``, ``estado``, ``sup_total`` (ha), ``f_inicio``,
``f_control``, ``f_extincion``, ``lat``/``lon``, ``comuna``, ``provincia``,
``region``, ``ambito`` (CONAF/Empresa)... Responde ETag/Last-Modified y 304.
Se usa la capa y no el Power BI porque es una API REST pública y documentada
(ArcGIS REST), solo GET; el Power BI exige POST a una API interna.

**Horas**: la capa declara UTC, pero los valores son hora oficial de Chile
guardada como si fuera UTC (comprobado: la tarjeta «Hora de corte» del
tablero marca 17:11 cuando la hora real era 20:11 UTC, y la distribución de
inicios tiene su máximo a las 15-16 h, como es típico en Chile). Se
convierten como hora local de ``America/Santiago``.

Ciclo de vida (sin estado de negocio; el almacén detecta los cambios por
``identificador``):

- ``identificador`` = ``conaf-<id>``: estable durante toda la vida del
  incendio. Cada consulta devuelve la versión vigente; un cambio de
  superficie o de estado llega como la misma alerta con contenido distinto.
- ``En trayecto`` / ``Bajo observación`` / ``En combate`` -> ``VIGENTE``.
- ``Controlado`` -> ``ACTUALIZACION`` (sigue con presencia de brigadas, pero
  ya no avanza).
- ``Extinguido`` -> ``CANCELADA``. El registro queda en ``extra`` con su
  estado y superficie final.

Se piden los incendios no extinguidos más los que tuvieron novedad (inicio,
control o extinción) dentro de ``ventana`` (48 h por omisión, o desde
``desde`` si es anterior), para que la extinción de un incendio llegue al
almacén. Además se recuerdan en memoria los ``id`` vistos activos y se piden
siempre, por si CONAF marca «Extinguido» sin fecha de extinción.
"""

from __future__ import annotations

import json
import logging
import math
import unicodedata
import urllib.parse
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta
from sismos_cl.transporte import CacheCondicional, Cliente, ClienteHttp

logger = logging.getLogger(__name__)

FUENTE = "conaf"
ATRIBUCION = "CONAF - Corporación Nacional Forestal (Programa de Protección contra Incendios Forestales)"
URL_PAGINA = "https://www.conaf.cl/incendios/situacion-actual-y-pronostico-de-incendios/#reporteincendios"
URL_CAPA = ("https://services5.arcgis.com/A1ELWse9bRAi2JiV/arcgis/rest/services/"
            "incendios_base/FeatureServer/0")

ZONA_CHILE = ZoneInfo("America/Santiago")

# Campos sin los cuales no se puede armar la alerta: si faltan, la capa
# cambió de estructura y se avisa como fuente no disponible.
CAMPOS_REQUERIDOS = ("id", "nombre", "estado", "f_inicio", "sup_total", "lat", "lon", "comuna", "region")
CAMPOS = (*CAMPOS_REQUERIDOS, "f_control", "f_extincion", "provincia", "ambito", "snaspe", "comb_inicial")

# Estado del incendio (normalizado sin tildes) -> estado de la alerta.
ESTADOS = {
    "en trayecto": EstadoAlerta.VIGENTE,
    "bajo observacion": EstadoAlerta.VIGENTE,
    "en combate": EstadoAlerta.VIGENTE,
    "controlado": EstadoAlerta.ACTUALIZACION,
    "extinguido": EstadoAlerta.CANCELADA,
}

MAX_PAGINAS = 20          # 20 x 1000 registros: más que una temporada completa
AUSENCIAS_PARA_RETIRAR = 3
MAX_IDS_RECORDADOS = 300  # para no armar un WHERE gigante


def normalizar(texto: str) -> str:
    sin_tildes = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return " ".join(sin_tildes.lower().split())


def local_a_utc(ms) -> datetime | None:
    """Milisegundos de la capa (hora de Chile disfrazada de UTC) -> UTC real."""
    if ms is None:
        return None
    ingenua = datetime(1970, 1, 1) + timedelta(milliseconds=float(ms))
    return ingenua.replace(tzinfo=ZONA_CHILE).astimezone(timezone.utc)


def utc_a_literal_local(dt: datetime) -> str:
    """UTC -> literal SQL de ArcGIS en la hora de Chile (como guarda la capa)."""
    return dt.astimezone(ZONA_CHILE).strftime("TIMESTAMP '%Y-%m-%d %H:%M:%S'")


def radio_km(superficie_ha: float | None) -> float:
    """Radio de un círculo con esa superficie (mínimo 0,5 km). Es solo una
    huella aproximada: CONAF publica el punto de inicio, no el perímetro."""
    if not superficie_ha or superficie_ha <= 0:
        return 0.5
    return max(0.5, round(math.sqrt(superficie_ha / 100.0 / math.pi), 2))


def _texto(valor) -> str | None:
    if valor is None:
        return None
    texto = str(valor).strip()
    return texto or None


def _hora_chile(dt: datetime | None) -> str | None:
    return dt.astimezone(ZONA_CHILE).strftime("%d-%m-%Y %H:%M") if dt else None


def a_alerta(atributos: dict) -> Alerta:
    """Un registro de la capa -> ``Alerta`` de incendio. Lanza KeyError,
    TypeError o ValueError si el registro no sirve."""
    id_conaf = int(atributos["id"])
    nombre = _texto(atributos["nombre"]) or f"Incendio {id_conaf}"
    estado_texto = _texto(atributos["estado"]) or ""
    estado_norm = normalizar(estado_texto)
    if estado_norm not in ESTADOS:
        # Estado nuevo en el vocabulario de CONAF: se trata como activo para
        # no perder un incendio, y se deja constancia.
        logger.warning("CONAF: estado desconocido %r en el incendio %s", estado_texto, id_conaf)
    estado = ESTADOS.get(estado_norm, EstadoAlerta.VIGENTE)
    inicio = local_a_utc(atributos["f_inicio"])
    if inicio is None:
        raise ValueError("sin fecha de inicio")
    control = local_a_utc(atributos.get("f_control"))
    extincion = local_a_utc(atributos.get("f_extincion"))
    lat, lng = float(atributos["lat"]), float(atributos["lon"])
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise ValueError(f"coordenadas fuera de rango: {lat}, {lng}")
    superficie = atributos.get("sup_total")
    superficie = round(float(superficie), 2) if superficie is not None else None
    comuna = _texto(atributos["comuna"])
    region = _texto(atributos["region"])
    lugar = ", ".join(x for x in (comuna, region) if x) or None

    partes = [f"Estado: {estado_texto or 'sin dato'}."]
    if superficie is not None:
        partes.append(f"Superficie: {superficie:g} ha.")
    partes.append(f"Inicio: {_hora_chile(inicio)} (hora de Chile).")
    if control:
        partes.append(f"Controlado: {_hora_chile(control)}.")
    if extincion:
        partes.append(f"Extinguido: {_hora_chile(extincion)}.")

    return Alerta(
        fuente=FUENTE,
        identificador=f"conaf-{id_conaf}",
        tipo=TipoAlerta.INCENDIO,
        estado=estado,
        titulo=f"Incendio forestal «{nombre}»" + (f", {lugar}" if lugar else ""),
        emitida=inicio,
        nivel=estado_norm or None,
        descripcion=" ".join(partes),
        areas=(Area(
            descripcion=lugar,
            circulos=((lat, lng, radio_km(superficie)),),
            regiones=(region,) if region else (),
            comunas=(comuna,) if comuna else (),
        ),),
        url=URL_PAGINA,
        extra={
            "id_conaf": id_conaf,
            "nombre": nombre,
            "estado_incendio": estado_texto or None,
            "superficie_ha": superficie,
            "lat": lat,
            "lng": lng,
            "comuna": comuna,
            "provincia": _texto(atributos.get("provincia")),
            "region": region,
            "ambito": _texto(atributos.get("ambito")),
            "snaspe": _texto(atributos.get("snaspe")),
            "combustible_inicial": _texto(atributos.get("comb_inicial")),
            "inicio": inicio.isoformat(),
            "control": control.isoformat() if control else None,
            "extincion": extincion.isoformat() if extincion else None,
            "oficial": True,
            "atribucion": ATRIBUCION,
        },
    )


def parsear(datos) -> list[Alerta]:
    """Respuesta JSON de la capa -> alertas. Lanza ``FuenteNoDisponible`` si
    la estructura no es la esperada; un registro malo se salta."""
    if not isinstance(datos, dict):
        raise FuenteNoDisponible("CONAF: la respuesta no es un objeto JSON")
    if "error" in datos:
        error = datos["error"] if isinstance(datos["error"], dict) else {}
        raise FuenteNoDisponible(f"CONAF: la capa respondió error {error.get('code')}: {error.get('message')}")
    features = datos.get("features")
    if not isinstance(features, list):
        raise FuenteNoDisponible("CONAF: la respuesta no trae 'features'")
    campos = datos.get("fields")
    if isinstance(campos, list):
        nombres = {c.get("name") for c in campos if isinstance(c, dict)}
        faltan = [c for c in CAMPOS_REQUERIDOS if c not in nombres]
        if faltan:
            raise FuenteNoDisponible(f"CONAF: la capa cambió de estructura, faltan campos {faltan}")
    alertas = []
    for f in features:
        try:
            alertas.append(a_alerta(f["attributes"]))
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError) as e:
            ident = f.get("attributes", {}).get("id") if isinstance(f, dict) else None
            logger.warning("CONAF: registro ignorado (%s): %r", e, ident)
    if features and not alertas:
        raise FuenteNoDisponible("CONAF: ningún registro se pudo leer (¿cambió la estructura?)")
    return alertas


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


class FuenteCONAF(Fuente):
    nombre = FUENTE
    # La capa cambia cada pocos minutos en temporada; no tiene sentido más seguido.
    intervalo_s = 120.0
    atribucion = ATRIBUCION

    def __init__(self, cliente: Cliente | None = None, url_capa: str = URL_CAPA,
                 ventana: timedelta = timedelta(hours=48),
                 reloj: Callable[[], datetime] = _ahora):
        self.cliente = cliente or ClienteHttp()
        self.url_capa = url_capa.rstrip("/")
        self.ventana = ventana
        self.reloj = reloj
        self._cache = CacheCondicional()
        self._activos: set[int] = set()   # ids vistos sin extinguir (estado de transporte)
        self._pedidos: set[int] = set()   # ids pedidos explícitamente en la última consulta
        self._faltas: dict[int, int] = {}   # consultas seguidas en que un id pedido no volvió

    def recordar(self, identificadores: list[str]) -> None:
        """Incendios guardados sin extinguir: el motor los pasa antes de cada consulta, así
        se revalidan aunque haya habido un reinicio o no se haya podido guardar su cierre.
        CONAF suele no llenar ``f_extincion``, así que la ventana no los trae."""
        self._activos.update(int(i.removeprefix("conaf-")) for i in identificadores)

    def where(self, desde: datetime | None) -> str:
        corte = self.reloj() - self.ventana
        if desde is not None and desde < corte:
            corte = desde
        # Redondeo a la hora: la URL queda estable y sirve la caché condicional.
        corte = corte.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
        literal = utc_a_literal_local(corte)
        condiciones = ["estado <> 'Extinguido'"] + [f"{c} >= {literal}" for c in
                                                    ("f_inicio", "f_control", "f_extincion")]
        ids = sorted(self._activos)[-MAX_IDS_RECORDADOS:]
        self._pedidos = set(ids)
        if ids:
            condiciones.append(f"id IN ({','.join(str(i) for i in ids)})")
        return " OR ".join(condiciones)

    def url_consulta(self, where: str, offset: int = 0) -> str:
        parametros = {
            "where": where,
            "outFields": ",".join(CAMPOS),
            "returnGeometry": "false",
            "orderByFields": "id",
            "f": "json",
        }
        if offset:
            parametros["resultOffset"] = str(offset)
        return f"{self.url_capa}/query?{urllib.parse.urlencode(parametros)}"

    def _pagina(self, url: str) -> tuple[list[Alerta], set[int], bool, bool]:
        """Devuelve (alertas, ids presentes, sin_cambios, hay_mas)."""
        respuesta = self.cliente.get(url, self._cache.cabeceras(url))
        if respuesta.estado == 304 and self._cache.tiene(url):
            alertas, ids, hay_mas = self._cache.valor(url)
            return list(alertas), ids, True, hay_mas
        if respuesta.estado != 200:
            raise FuenteNoDisponible(f"CONAF respondió {respuesta.estado} para {url}")
        try:
            datos = json.loads(respuesta.cuerpo)
        except ValueError as e:
            raise FuenteNoDisponible(f"CONAF: JSON ilegible: {e}") from e
        alertas = parsear(datos)
        hay_mas = bool(datos.get("exceededTransferLimit"))
        # También los registros que no se pudieron leer: están en la capa, no se han borrado.
        ids = {f["attributes"].get("id") for f in datos["features"] if isinstance(f, dict) and "attributes" in f}
        self._cache.guardar(url, respuesta, (alertas, ids, hay_mas))
        return alertas, ids, False, hay_mas

    def consultar(self, desde: datetime | None = None) -> Resultado:
        where = self.where(desde)
        alertas: list[Alerta] = []
        vistos: set[int] = set()
        urls: set[str] = set()
        sin_cambios = True
        offset = 0
        for _ in range(MAX_PAGINAS):
            url = self.url_consulta(where, offset)
            urls.add(url)
            pagina, ids, igual, hay_mas = self._pagina(url)
            alertas.extend(pagina)
            vistos |= ids
            sin_cambios = sin_cambios and igual
            if not hay_mas or not ids:
                break
            offset += len(ids)
        else:
            logger.warning("CONAF: se cortó la paginación en %d páginas", MAX_PAGINAS)
        self._cache.conservar_solo(urls)

        # Sin duplicados (la paginación podría solapar si la capa cambia entre páginas).
        unicas = {a.identificador: a for a in alertas}
        # Pedido por id y ausente: CONAF lo borró. Para no retirar un incendio activo por
        # pillar la capa a medio recargar, solo cuentan lecturas con contenido nuevo (no un
        # 304), completas en una página y no vacías, y se exigen varias seguidas.
        retirados = []
        if vistos and not sin_cambios and len(urls) == 1:
            self._faltas = {i: self._faltas.get(i, 0) + 1 for i in self._pedidos - vistos}
            retirados = [i for i, n in self._faltas.items() if n >= AUSENCIAS_PARA_RETIRAR]
        for id_conaf in retirados:
            logger.warning("CONAF: el incendio %s ya no aparece en la capa; se retira", id_conaf)
            self._activos.discard(id_conaf)
        for a in unicas.values():
            id_conaf = a.extra["id_conaf"]
            if a.estado == EstadoAlerta.CANCELADA:
                self._activos.discard(id_conaf)
            else:
                self._activos.add(id_conaf)
        return Resultado(alertas=list(unicas.values()), sin_cambios=sin_cambios,
                         alertas_retiradas=[f"conaf-{i}" for i in retirados])
