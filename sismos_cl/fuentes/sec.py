"""Fuente SEC: cortes de energía eléctrica (clientes sin suministro), según la
Superintendencia de Electricidad y Combustibles (SEC).

Canal (revisado en vivo, 29-nov-2026):

El mapa público «Interrupciones en Línea» de la SEC publica cuántos clientes
están sin suministro. Sus datos salen de cuatro consultas POST (las mismas que
emite el JavaScript del mapa; un GET devuelve 405). El cuerpo es JSON y la base
es:

    https://apps.sec.cl/INTONLINEv1/ClientesAfectados/{Get, GetPorFecha,
                                                        GetClientesNacional}

- ``Get`` (cuerpo vacío) -> serie horaria nacional de los últimos 7 días:
  ``[{anho, mes, dia, hora, clientes_afectados}]``.
- ``GetPorFecha`` (cuerpo ``{anho, mes, dia, hora}``) -> clientes afectados por
  comuna de esa hora: ``[{NOMBRE_REGION, NOMBRE_COMUNA, CLIENTES_AFECTADOS}]``.
- ``GetClientesNacional`` (cuerpo vacío) -> total de clientes del país
  ``[{CLIENTES}]``, para dar contexto de porcentaje.

(Existe además ``GetClientesRegional`` con cuerpo ``{region}`` para el total de
clientes de una región, pero obligaría a un POST por región; no se usa, así que
el porcentaje de ``extra`` es sobre el total **nacional**.)

**Agregado, no por incidente.** La SEC no publica cada corte, sino el conteo de
clientes afectados por comuna. Se emite **una alerta VIGENTE por región** cuya
suma de clientes afectados supera ``min_clientes_region`` (20 000 por omisión,
un corte regional de magnitud; configurable en el constructor). Una sola alerta
por región es la granularidad correcta: emitir una por comuna serían cientos de
avisos minúsculos. Las comunas de la región quedan en el área y en ``extra``.

Ciclo de vida (sin estado de negocio ni de transporte): el ``identificador`` es
estable por región (``sec-<region>``), así el almacén actualiza la misma alerta
mientras el corte crece o decrece, y la da por cancelada **por ausencia** cuando
la región vuelve a estar bajo el umbral y deja de emitirse (mismo criterio que
CONAF y DGA; no se inventa una ``CANCELADA``). El costo es que no se guarda
historial por hora; a cambio, refleja un corte en curso como un único aviso.

**Horas.** ``anho/mes/dia/hora`` son hora **local de Chile**; se convierten a
UTC con ``America/Santiago`` (sensible al horario de verano, como en DGA/CONAF).
Se toma como «hora del dato» el punto más reciente de ``Get`` que no sea futuro
respecto del reloj: ``Get`` solo trae horas que ya tienen dato, así que nunca se
elige una hora vacía o por venir. En Windows hace falta el paquete ``tzdata``.

**Robustez.** Si ``Get`` o ``GetPorFecha`` responden algo que no es 200 o un
JSON legible con la forma esperada, se lanza ``FuenteNoDisponible``. Una fila
suelta ilegible se salta. ``GetClientesNacional`` es opcional: si falla, el
porcentaje queda en ``None`` y la fuente sigue.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.fuentes.senapred import regiones_en
from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta
from sismos_cl.texto import plano
from sismos_cl.transporte import Cliente, ClienteHttp

logger = logging.getLogger(__name__)

FUENTE = "sec"
ATRIBUCION = "SEC - Superintendencia de Electricidad y Combustibles"
URL_PAGINA = "https://apps.sec.cl/INTONLINEv1/"
URL_BASE = "https://apps.sec.cl/INTONLINEv1/ClientesAfectados"

ZONA_CHILE = ZoneInfo("America/Santiago")

# Clientes afectados por región para emitir alerta (suma de sus comunas). Un
# corte de esta magnitud es noticia regional; por debajo se omite.
MIN_CLIENTES_REGION = 20_000
# A partir de aquí la alerta se marca de nivel "mayor" (si no, "menor").
UMBRAL_MAYOR = 50_000
# Margen para el desfase entre el reloj del servidor de la SEC y el nuestro al
# decidir cuál es la última hora con dato (nunca una hora claramente futura).
TOLERANCIA_RELOJ = timedelta(minutes=10)


def local_a_utc(anho: int, mes: int, dia: int, hora: int) -> datetime:
    """``anho/mes/dia/hora`` (hora de Chile) -> UTC real (con horario de verano)."""
    return datetime(anho, mes, dia, hora, tzinfo=ZONA_CHILE).astimezone(timezone.utc)


def _hora_chile(dt: datetime) -> str:
    return dt.astimezone(ZONA_CHILE).strftime("%d-%m-%Y %H:%M")


def _entero(valor) -> int | None:
    """Entero no negativo, o ``None`` si no se puede leer. Un ``bool`` no es un
    conteo válido (``True`` daría 1), así que se rechaza."""
    if isinstance(valor, bool):
        return None
    try:
        n = int(valor)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def _slug(region: str) -> str:
    """Nombre de región -> identificador estable en ASCII ("O'Higgins" ->
    "o-higgins", "Ñuble" -> "nuble")."""
    return re.sub(r"[^a-z0-9]+", "-", plano(region).replace("'", "-")).strip("-") or "region"


def _region_canonica(nombre_sec: str) -> str:
    """Nombre de región de la SEC -> nombre canónico de ``senapred.REGIONES``
    ("Biobio" -> "Biobío"); si no se reconoce, el nombre tal cual."""
    reconocidas = regiones_en(nombre_sec)
    return reconocidas[0] if reconocidas else nombre_sec


def punto_mas_reciente(serie, limite: datetime | None = None) -> tuple[dict, datetime]:
    """Serie horaria de ``Get`` -> ``(punto, emitida_utc)`` del dato más reciente
    (mayor ``anho/mes/dia/hora``) que no sea posterior a ``limite``. Lanza
    ``FuenteNoDisponible`` si la serie no es una lista o no trae ningún punto
    legible."""
    if not isinstance(serie, list):
        raise FuenteNoDisponible("SEC: 'Get' no devolvió una lista")
    mejor: tuple[tuple[int, int, int, int], dict, datetime] | None = None
    for p in serie:
        if not isinstance(p, dict):
            continue
        claves = tuple(_entero(p.get(k)) for k in ("anho", "mes", "dia", "hora"))
        if any(c is None for c in claves):
            continue
        # Solo horas que ya traen conteo: un slot con ``clientes_afectados``
        # nulo/ausente es un hueco por venir y no debe ganarle a la última hora
        # con dato real.
        if _entero(p.get("clientes_afectados")) is None:
            continue
        try:
            cuando = local_a_utc(*claves)
        except ValueError:          # fecha imposible
            continue
        if limite is not None and cuando > limite:
            continue
        if mejor is None or claves > mejor[0]:
            mejor = (claves, p, cuando)
    if mejor is None:
        raise FuenteNoDisponible("SEC: 'Get' no trae ninguna hora con dato utilizable")
    return mejor[1], mejor[2]


def agrupar_por_region(filas) -> dict[str, dict]:
    """Filas de ``GetPorFecha`` -> ``{region_canonica: {"total": n, "comunas":
    {nombre: n}, "region_sec": <nombre crudo>}}``. Agrupa por la región
    **canónica**, así dos grafías de la misma región ("Biobio"/"Biobío",
    "O`Higgins"/"O'Higgins") suman juntas y no producen dos alertas con el mismo
    identificador. Suma las comunas repetidas; una comuna con 0 clientes no entra
    al área. Lanza ``FuenteNoDisponible`` si no es una lista o si, viniendo
    filas, ninguna se pudo leer; una fila suelta ilegible se salta."""
    if not isinstance(filas, list):
        raise FuenteNoDisponible("SEC: 'GetPorFecha' no devolvió una lista")
    regiones: dict[str, dict] = {}
    leidas = 0
    for f in filas:
        if not isinstance(f, dict):
            continue
        region_sec = f.get("NOMBRE_REGION")
        clientes = _entero(f.get("CLIENTES_AFECTADOS"))
        if not isinstance(region_sec, str) or not region_sec.strip() or clientes is None:
            continue
        region_sec = region_sec.strip()
        leidas += 1
        canonica = _region_canonica(region_sec)
        grupo = regiones.setdefault(canonica, {"total": 0, "comunas": {}, "region_sec": region_sec})
        grupo["total"] += clientes
        comuna = f.get("NOMBRE_COMUNA")
        if clientes > 0 and isinstance(comuna, str) and comuna.strip():
            comuna = comuna.strip()
            grupo["comunas"][comuna] = grupo["comunas"].get(comuna, 0) + clientes
    if filas and not leidas:
        raise FuenteNoDisponible("SEC: ninguna fila de 'GetPorFecha' se pudo leer (¿cambió la estructura?)")
    return regiones


def a_alerta(region: str, grupo: dict, emitida: datetime,
             total_nacional: int | None) -> Alerta:
    """Una región agregada (``region`` ya canónica) -> ``Alerta`` VIGENTE de
    corte de energía."""
    total = grupo["total"]
    region_sec = grupo.get("region_sec", region)
    nivel = "mayor" if total >= UMBRAL_MAYOR else "menor"
    comunas = sorted(grupo["comunas"].items(), key=lambda kv: (-kv[1], kv[0]))
    porcentaje = round(total * 100 / total_nacional, 2) if total_nacional else None

    partes = [f"{total} clientes sin suministro eléctrico en {region}."]
    if porcentaje is not None:
        partes.append(f"Es el {porcentaje:g}% de los clientes del país.")
    partes.append(f"Hora del dato: {_hora_chile(emitida)} (hora de Chile).")
    if comunas:
        top = ", ".join(f"{nombre} ({n})" for nombre, n in comunas[:3])
        partes.append(f"Comunas más afectadas: {top}.")

    return Alerta(
        fuente=FUENTE,
        identificador=f"sec-{_slug(region)}",
        tipo=TipoAlerta.EMERGENCIA,
        estado=EstadoAlerta.VIGENTE,
        titulo=f"Corte de energía — {total} clientes sin suministro en {region}",
        emitida=emitida,
        nivel=nivel,
        descripcion=" ".join(partes),
        areas=(Area(
            descripcion=region_sec,
            regiones=(region,),
            comunas=tuple(nombre for nombre, _ in comunas),
        ),),
        url=URL_PAGINA,
        extra={
            "hora": emitida.isoformat(),
            "region": region,
            "region_sec": region_sec,
            "clientes_afectados": total,
            "clientes_region_total": None,   # no se consulta GetClientesRegional
            "porcentaje": porcentaje,
            "comunas": [{"comuna": nombre, "clientes": n} for nombre, n in comunas],
            "total_nacional": total_nacional,
            "oficial": True,
            "atribucion": ATRIBUCION,
        },
    )


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


class FuenteSec(Fuente):
    nombre = FUENTE
    # El dato es horario; consultar más seguido no aporta.
    intervalo_s = 600.0
    atribucion = ATRIBUCION

    def __init__(self, cliente: Cliente | None = None, url_base: str = URL_BASE,
                 min_clientes_region: int = MIN_CLIENTES_REGION,
                 reloj: Callable[[], datetime] = _ahora):
        self.cliente = cliente or ClienteHttp()
        self.url_base = url_base.rstrip("/")
        self.min_clientes_region = int(min_clientes_region)
        self.reloj = reloj

    def _pedir(self, ruta: str, cuerpo: dict | None = None):
        """POST a ``ClientesAfectados/<ruta>`` -> JSON. ``cuerpo`` None manda
        cuerpo vacío (como el mapa). Lanza ``FuenteNoDisponible`` si no es 200 o
        el JSON es ilegible."""
        url = f"{self.url_base}/{ruta}"
        datos = json.dumps(cuerpo).encode("utf-8") if cuerpo is not None else b""
        r = self.cliente.post(url, datos, {"Content-Type": "application/json; charset=utf-8"})
        if r.estado != 200:
            raise FuenteNoDisponible(f"SEC respondió {r.estado} para {ruta}")
        try:
            return json.loads(r.cuerpo)
        except ValueError as e:
            raise FuenteNoDisponible(f"SEC: JSON ilegible en {ruta}: {e}") from e

    def _total_nacional(self) -> int | None:
        """Total de clientes del país (opcional: ante cualquier fallo, ``None``)."""
        try:
            datos = self._pedir("GetClientesNacional")
        except FuenteNoDisponible as e:
            logger.warning("SEC: no se pudo obtener el total nacional (%s)", e)
            return None
        if isinstance(datos, list) and datos and isinstance(datos[0], dict):
            return _entero(datos[0].get("CLIENTES"))
        return None

    def consultar(self, desde: datetime | None = None) -> Resultado:
        serie = self._pedir("Get")
        punto, emitida = punto_mas_reciente(serie, self.reloj() + TOLERANCIA_RELOJ)
        # Se pregunta por la MISMA hora local del punto (anho/mes/dia/hora), no
        # por ``emitida`` reconvertida: en el salto de horario de verano el
        # round-trip a hora local puede caer en otra hora.
        filas = self._pedir("GetPorFecha", {k: _entero(punto.get(k))
                                            for k in ("anho", "mes", "dia", "hora")})
        regiones = agrupar_por_region(filas)
        # Si la hora elegida declara clientes afectados a nivel país pero el
        # desglose por comuna vino vacío, es una respuesta sospechosa: no se
        # cancela todo por ausencia, se marca la fuente como no disponible.
        if _entero(punto.get("clientes_afectados")) and not regiones:
            raise FuenteNoDisponible("SEC: 'Get' declara clientes afectados pero 'GetPorFecha' vino vacío")
        total_nacional = self._total_nacional()
        alertas = [a_alerta(region, grupo, emitida, total_nacional)
                   for region, grupo in regiones.items()
                   if grupo["total"] >= self.min_clientes_region]
        return Resultado(alertas=alertas)
