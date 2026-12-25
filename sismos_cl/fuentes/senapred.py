"""Fuente SENAPRED (Servicio Nacional de Prevención y Respuesta ante Desastres).

**Aviso.** El modo por omisión consulta la **API no documentada** que usa la
web pública ``https://senapred.cl/alertas`` para sus visitantes anónimos. No
es un canal oficial de datos: puede cambiar o cerrarse sin aviso y SENAPRED
no publica condiciones de uso para ella. Por eso la fuente **no** está entre
las fuentes por omisión de la biblioteca: quien la active debe evaluar si su
uso es apropiado. Lo ideal es que SENAPRED publique un feed oficial (CAP); el
borrador de solicitud está en docs/FUENTES_ALERTAS.md.

Modos:

1. **Web (por omisión).** Hace lo mismo que el navegador:

   - Pide una identidad anónima al *Identity Pool* de Amazon Cognito
     (``GetId`` + ``GetCredentialsForIdentity``) y recibe credenciales
     temporales de AWS. Se guardan en memoria hasta 5 minutos antes de que
     expiren.
   - Firma con AWS Signature V4 (``hmac``/``hashlib``, sin boto3) una
     consulta GraphQL ``alertasByDate`` al endpoint de AWS AppSync.

   ``ENDPOINT_APPSYNC``, ``IDENTITY_POOL_ID`` y ``REGION_AWS`` salen de la
   configuración pública del frontend (el JavaScript que descarga cualquier
   visitante de senapred.cl/alertas; no son secretos ni claves de nadie). Se
   pueden cambiar por parámetro si SENAPRED los rota.

2. **CAP vía WMO Alert Hub** (``url_feed=...``). Se conserva el lector CAP
   (``convertir_cap``, ``FuenteSenapredCap``). El feed registrado
   ``cl-senapred-es`` (``URL_ALERT_HUB``) existe pero al 22-nov-2026 solo
   trae mensajes de ejemplo ajenos a Chile; se exige remitente SENAPRED y se
   ignoran entradas antiguas.

Ventana: solo interesan las alertas cuya ``fechaHora`` cae en los últimos
``ventana`` (7 días por omisión). Se pide ``[ahora - ventana, ahora + 1 día]``
en hora de Chile: el día extra evita perder alertas con fecha "de mañana"
según UTC o con hora programada. Las alertas con ``fechaHora`` más antigua
quedan fuera aunque sigan activas en la web.

**Horas.** ``fechaHora`` es la hora oficial de Chile con su desfase
explícito (``2026-11-22T17:55:22.2222-03:00``, verificado en vivo el
23-nov-2026), así que se convierte a UTC con ese desfase. La ventana se pide
en hora de Chile porque el filtro de AppSync compara el texto tal cual. Si
algún día llegara sin desfase o con ``Z``, se interpreta como hora de Chile
(``America/Santiago`` vía ``zoneinfo``, nunca un desfase fijo): en la muestra
la hora siempre es la local (una alerta de las 16:01 cita "estaciones DGA a
las 14:00 horas"; leída como UTC serían las 13:01 de Chile). El sello de
creación al final de ``urlAccess`` (``...-2026-11-22-17-57-09``) no trae
zona y también es hora de Chile: va 1-2 minutos después de la ``fechaHora``
de las alertas recién declaradas. En Windows hace falta el paquete ``tzdata``.

Ciclo de vida (el almacén detecta cambios por ``identificador``):

- ``identificador`` = ``id`` de SENAPRED: estable, la web edita el registro
  en el lugar cuando mantiene, modifica o rebaja una alerta.
- ``VIGENTE`` / ``extra["evento"] = "nueva"``: primera versión ("Se declara
  Alerta ...").
- ``ACTUALIZACION``: el título dice "Monitoreo...", "Se mantiene..."
  (``evento = "mantiene"``) o "Se modifica...", "Modifica cobertura...",
  una rebaja (``evento = "modifica"``); o la ``fechaHora`` es posterior al
  sello de creación de ``urlAccess``; o, en esta ejecución, cambió la
  ``fechaHora``, el nivel, el título o las regiones. El estado se deduce del
  contenido siempre que se puede, para que un reinicio no "des-actualice"
  alertas ya guardadas.
- ``CANCELADA`` (``evento = "cancela"``): el título cancela sin declarar otro
  nivel (se emite aunque venga con ``isActive = false``); o una alerta vista
  activa en esta ejecución vuelve con ``isActive = false``; o deja de
  aparecer entre las activas en ``ausencias_para_cancelar`` consultas
  **exitosas** seguidas (2 por omisión). No cuenta una consulta fallida, una
  paginación cortada, una respuesta sin ningún elemento (sospechosa) ni una
  alerta cuya ``fechaHora`` ya salió de la ventana (se olvida sin cancelar).

Intervalo: 120 s por omisión, nunca menos de 60 s (si se consulta antes, se
devuelve el último resultado sin tocar la red). El motor aplica el backoff
tras fallos. ``desde`` no amplía la ventana.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import logging
import re
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.fuentes.cap import (
    DocumentoCap,
    EntradaFeed,
    FuenteFeedCap,
    area_a_modelo,
    cap_a_alerta,
)
from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta
from sismos_cl.texto import plano
from sismos_cl.transporte import Cliente, ClienteHttp

logger = logging.getLogger(__name__)

# Apóstrofos que aparecen en "O'Higgins": ´ (U+00B4) se descompone con NFKD en
# espacio + tilde combinante, así que se reemplaza antes de normalizar.
_APOSTROFOS = str.maketrans({"´": "'", "‘": "'", "ʼ": "'", "`": "'", "’": "'"})


def _plano(texto: str | None) -> str:
    return plano(texto.translate(_APOSTROFOS) if texto else texto)

FUENTE = "senapred"
ATRIBUCION = "SENAPRED - Servicio Nacional de Prevención y Respuesta ante Desastres"
URL_ALERT_HUB = "https://cap-sources.s3.amazonaws.com/cl-senapred-es/rss.xml"

# Configuración pública del frontend de senapred.cl/alertas (ver docstring).
REGION_AWS = "us-east-1"
IDENTITY_POOL_ID = "us-east-1:17c696bc-53e1-49a2-991f-f1b65f752fda"
ENDPOINT_APPSYNC = "https://rz2uv7ifxbgflh2bqmp6kmh4le.appsync-api.us-east-1.amazonaws.com/graphql"
URL_ALERTA = "https://senapred.cl/alerta/{}"

ZONA_CHILE = ZoneInfo("America/Santiago")
INTERVALO_MINIMO_S = 60.0
MAX_BYTES_API = 10 * 1024 * 1024

CONSULTA_ALERTAS = """query AlertasByDate($type: String!, $fechaHora: ModelStringKeyConditionInput,
  $sortDirection: ModelSortDirection, $filter: ModelAlertaFilterInput, $limit: Int, $nextToken: String) {
  alertasByDate(type: $type, fechaHora: $fechaHora, sortDirection: $sortDirection,
                filter: $filter, limit: $limit, nextToken: $nextToken) {
    items { id titulo contenido fechaHora isActive urlAccess metaData
            variableRiesgo { nombre } }
    nextToken
  }
}"""

NIVELES_CODIGO = {"r": "roja", "a": "amarilla", "v": "temprana_preventiva"}

# Nombre canónico de cada región y variantes con que aparece en los textos
# (ya sin tildes y en minúsculas).
REGIONES: dict[str, tuple[str, ...]] = {
    "Arica y Parinacota": ("arica y parinacota", "arica"),
    "Tarapacá": ("tarapaca",),
    "Antofagasta": ("antofagasta",),
    "Atacama": ("atacama",),
    "Coquimbo": ("coquimbo",),
    "Valparaíso": ("valparaiso",),
    "Metropolitana": ("metropolitana", "region metropolitana", "santiago"),
    "O'Higgins": ("o'higgins", "ohiggins", "libertador general bernardo"),
    "Maule": ("maule",),
    "Ñuble": ("nuble",),
    "Biobío": ("biobio", "bio bio", "bio-bio"),
    "La Araucanía": ("araucania",),
    "Los Ríos": ("los rios",),
    "Los Lagos": ("los lagos",),
    "Aysén": ("aysen", "aisen"),
    "Magallanes": ("magallanes",),
}

# "verde" es nivel volcánico de SERNAGEOMIN, a veces citado.
_RE_NIVEL = re.compile(r"alerta\s+(temprana\s+preventiva|roja|amarilla|verde)")
# Verbo que establece un nivel nuevo: "se declara Alerta Amarilla", "pasa a Alerta Roja".
_RE_DECLARA = re.compile(
    r"(?:declar|establec|mantien|manten|modific|cambi|pasa|eleva|rebaj|actualiz)\w*\s+"
    r"(?:\w+\s+){0,3}?alerta\s+(temprana\s+preventiva|roja|amarilla|verde)"
)
# Topónimos que contienen el nombre de una región sin serlo.
_FALSOS_REGION = re.compile(
    r"san\s+pedro\s+de\s+atacama|salar\s+de\s+atacama|desierto\s+de\s+atacama|"
    r"(?:villa|lago|parque|campo\s+de\s+hielo|avenida|calle)\s+o'?\s?higgins|"
    r"(?:rio|lago|puerto)\s+aysen|estrecho\s+de\s+magallanes|"
    r"(?:rio|valle|lago)\s+(?:del?\s+)?maule|rio\s+biobio|rio\s+nuble"
)
# La lista termina en fin de oración o de línea, en la región/provincia o en
# la cláusula siguiente ("comuna de Ovalle, se solicita evacuar").
_RE_COMUNAS = re.compile(
    r"comunas?\s+de\s+(.+?)(?:[.;:\n]|,\s*(?:regi[oó]n|provincia)\b|"
    r",?\s+(?:se|donde|con|para|por|ante|debido|en\s+la\s+regi[oó]n|regi[oó]n|provincia)\b|$)",
    re.I,
)


def _nivel_norm(texto: str) -> str:
    return "temprana_preventiva" if texto.startswith("temprana") else texto


def nivel_senapred(*textos: str | None) -> str | None:
    """``roja``, ``amarilla``, ``temprana_preventiva`` (o ``verde``).

    Si el texto declara un nivel nuevo ("Se cancela Alerta Roja y se declara
    Alerta Amarilla") gana el declarado; si no, el primero mencionado.
    """
    t = _plano(" ".join(x for x in textos if x))
    m = _RE_DECLARA.search(t) or _RE_NIVEL.search(t)
    return _nivel_norm(" ".join(m.group(1).split())) if m else None


def tipo_senapred(*textos: str | None) -> TipoAlerta:
    t = _plano(" ".join(x for x in textos if x))
    if "tsunami" in t or "maremoto" in t:
        return TipoAlerta.TSUNAMI
    if "evacua" in t:
        return TipoAlerta.EVACUACION
    return TipoAlerta.EMERGENCIA


# "cancela", "cancelan", "canceló", "cancelada(s)", "cancelación"...; no "se cancele" (futuro).
_RE_CANCELA = re.compile(r"\bcancel(?:a\w*|o)\b|\bdej(?:a|an|o|aron|ad[oa]s?)\s+sin\s+efecto\b")


def es_cancelacion(*textos: str | None) -> bool:
    """El texto cancela sin declarar a la vez otro nivel (una rebaja de Roja
    a Amarilla es una actualización, no una cancelación)."""
    t = _plano(" ".join(x for x in textos if x))
    if not _RE_CANCELA.search(t):
        return False
    return not _RE_DECLARA.search(t)


def es_rebaja(*textos: str | None) -> bool:
    """Cancela un nivel y declara otro a la vez ("Se cancela Alerta Roja y se
    declara Alerta Amarilla"): es una actualización de la alerta anterior."""
    t = _plano(" ".join(x for x in textos if x))
    return bool(_RE_CANCELA.search(t) and _RE_DECLARA.search(t))


def regiones_en(texto: str | None) -> tuple[str, ...]:
    t = _FALSOS_REGION.sub(" ", _plano(texto))
    encontradas = []
    for nombre, variantes in REGIONES.items():
        for v in variantes:
            # "santiago" y "arica" solo cuentan como región si van precedidos de "region".
            if v in ("santiago", "arica"):
                if re.search(rf"region\s+(de\s+|del\s+)?{v}\b", t):
                    encontradas.append(nombre)
                    break
                continue
            if re.search(rf"\b{re.escape(v)}\b", t):
                encontradas.append(nombre)
                break
    return tuple(encontradas)


def comunas_en(texto: str | None) -> tuple[str, ...]:
    """Lista tras "comuna(s) de ...": "comunas de Ercilla, Collipulli y Angol"."""
    if not texto:
        return ()
    comunas: list[str] = []
    for m in _RE_COMUNAS.finditer(texto):
        for c in re.split(r",|\s+y\s+|\s+e\s+", m.group(1), flags=re.I):
            c = c.strip(" .")
            if c and len(c) <= 40 and c not in comunas:
                comunas.append(c)
    return tuple(comunas)


def _geocodigos(area, claves: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(v for (n, v) in area.geocodigos if v and any(k in _plano(n) for k in claves))


def convertir_cap(doc: DocumentoCap, entrada: EntradaFeed | None = None) -> Alerta:
    """CAP de SENAPRED -> ``Alerta``. Público para poder probarlo aislado."""
    info = doc.info()
    textos = [entrada.titulo if entrada else None]
    if info:
        textos += [info.evento, info.titular, info.descripcion]
    nivel = nivel_senapred(*textos)
    tipo = tipo_senapred(*textos)
    titular = info.titular if info else None
    estado = None
    if doc.tipo_mensaje.lower() != "cancel" and es_cancelacion(titular, info.evento if info else None):
        estado = EstadoAlerta.CANCELADA
    elif doc.tipo_mensaje.lower() == "alert" and _RE_CANCELA.search(_plano(titular)) \
            and _RE_DECLARA.search(_plano(titular)):
        # "Se cancela Alerta Roja y se declara Alerta Amarilla" llegando como Alert.
        estado = EstadoAlerta.ACTUALIZACION
    areas = []
    for a in doc.areas():
        regiones = _geocodigos(a, ("region",)) or regiones_en(a.descripcion)
        comunas = _geocodigos(a, ("comuna",)) or comunas_en(a.descripcion)
        areas.append(area_a_modelo(a, regiones=regiones, comunas=comunas))
    if not areas and info:
        # Sin <area> útil: se intenta con el texto.
        texto = " ".join(t for t in (info.titular, info.descripcion) if t)
        regiones, comunas = regiones_en(texto), comunas_en(texto)
        if regiones or comunas:
            areas.append(Area(descripcion=None, regiones=regiones, comunas=comunas))
    return cap_a_alerta(
        doc, FUENTE, tipo, nivel=nivel, areas=tuple(areas), estado=estado,
        url=(info.web if info and info.web else None) or (entrada.enlace_cap if entrada else None),
        extra={"categoria_feed": entrada.categoria if entrada else None},
    )


class FuenteSenapredCap(FuenteFeedCap):
    """Modo CAP (feed RSS/Atom con enlaces CAP), p. ej. el WMO Alert Hub."""

    nombre = FUENTE
    atribucion = ATRIBUCION
    intervalo_s = 120.0
    url_feed = URL_ALERT_HUB
    remitentes = ("senapred", "onemi", "servicio nacional de prevencion", "servicio nacional de prevención")

    def convertir(self, doc: DocumentoCap, entrada: EntradaFeed) -> Alerta | None:
        return convertir_cap(doc, entrada)


# --------------------------------------------------------------------------- AWS SigV4

def _hmac(clave: bytes, texto: str) -> bytes:
    return hmac.new(clave, texto.encode("utf-8"), hashlib.sha256).digest()


def clave_firma_sigv4(secreto: str, fecha: str, region: str, servicio: str) -> bytes:
    """Clave derivada de SigV4 (``fecha`` = ``AAAAMMDD``)."""
    k = _hmac(("AWS4" + secreto).encode("utf-8"), fecha)
    for parte in (region, servicio, "aws4_request"):
        k = _hmac(k, parte)
    return k


def _uri_canonica(ruta: str) -> str:
    return urllib.parse.quote(ruta or "/", safe="/-_.~")


def _query_canonica(query: str) -> str:
    pares = urllib.parse.parse_qsl(query, keep_blank_values=True)
    return "&".join(f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}"
                    for k, v in sorted(pares))


def firmar_sigv4(metodo: str, url: str, cuerpo: bytes, cabeceras: dict[str, str], *,
                 access_key: str, secret_key: str, region: str, servicio: str,
                 ahora: datetime, token: str | None = None) -> dict[str, str]:
    """Firma AWS Signature Version 4. Devuelve las cabeceras a enviar (las
    recibidas, ``host``, ``x-amz-date``, ``x-amz-security-token`` si hay
    ``token`` y ``Authorization``). Todas las cabeceras recibidas se firman."""
    partes = urllib.parse.urlsplit(url)
    amz_fecha = ahora.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    fecha = amz_fecha[:8]
    firmadas = {k.lower(): " ".join(str(v).split()) for k, v in cabeceras.items()}
    firmadas["host"] = partes.netloc
    firmadas["x-amz-date"] = amz_fecha
    if token:
        firmadas["x-amz-security-token"] = token
    nombres = sorted(firmadas)
    lista_firmadas = ";".join(nombres)
    canonica = "\n".join([
        metodo.upper(),
        _uri_canonica(partes.path),
        _query_canonica(partes.query),
        "".join(f"{n}:{firmadas[n]}\n" for n in nombres),
        lista_firmadas,
        hashlib.sha256(cuerpo).hexdigest(),
    ])
    alcance = f"{fecha}/{region}/{servicio}/aws4_request"
    a_firmar = "\n".join(["AWS4-HMAC-SHA256", amz_fecha, alcance,
                          hashlib.sha256(canonica.encode("utf-8")).hexdigest()])
    firma = hmac.new(clave_firma_sigv4(secret_key, fecha, region, servicio),
                     a_firmar.encode("utf-8"), hashlib.sha256).hexdigest()
    salida = {k: v for k, v in firmadas.items() if k != "host"}
    salida["Authorization"] = (f"AWS4-HMAC-SHA256 Credential={access_key}/{alcance}, "
                               f"SignedHeaders={lista_firmadas}, Signature={firma}")
    return salida


# --------------------------------------------------------------------------- Cognito

@dataclass(frozen=True)
class Credenciales:
    access_key: str
    secret_key: str
    token: str
    expira: datetime   # UTC


def _expiracion(valor) -> datetime | None:
    if isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        try:
            return datetime.fromtimestamp(float(valor), timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(valor, str):
        try:
            dt = datetime.fromisoformat(valor.replace("Z", "+00:00"))
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return None


class CredencialesCognito:
    """Identidad anónima de un Identity Pool de Cognito y sus credenciales
    temporales, en memoria hasta ``margen`` antes de expirar."""

    def __init__(self, cliente: Cliente, identity_pool_id: str = IDENTITY_POOL_ID,
                 region: str = REGION_AWS, reloj: Callable[[], datetime] | None = None,
                 margen: timedelta = timedelta(minutes=5)):
        self.cliente = cliente
        self.identity_pool_id = identity_pool_id
        self.region = region
        self.reloj = reloj or (lambda: datetime.now(timezone.utc))
        self.margen = margen
        self._identidad: str | None = None
        self._credenciales: Credenciales | None = None

    @property
    def url(self) -> str:
        return f"https://cognito-identity.{self.region}.amazonaws.com/"

    def invalidar(self) -> None:
        self._credenciales = None

    def _llamar(self, operacion: str, cuerpo: dict) -> dict:
        r = self.cliente.post(self.url, json.dumps(cuerpo).encode("utf-8"), {
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": f"AWSCognitoIdentityService.{operacion}",
        })
        try:
            datos = json.loads(r.cuerpo) if r.cuerpo else {}
        except ValueError:
            datos = {}
        if r.estado != 200:
            tipo = (datos.get("__type") or "") if isinstance(datos, dict) else ""
            mensaje = (datos.get("message") or datos.get("Message") or "") if isinstance(datos, dict) else ""
            raise FuenteNoDisponible(
                f"SENAPRED: Cognito {operacion} respondió {r.estado} {tipo.rsplit('#', 1)[-1]} {mensaje}".strip())
        if not isinstance(datos, dict):
            raise FuenteNoDisponible(f"SENAPRED: Cognito {operacion} devolvió algo ilegible")
        return datos

    def obtener(self) -> Credenciales:
        c = self._credenciales
        if c is not None and c.expira - self.margen > self.reloj():
            return c
        for intento in range(2):
            if self._identidad is None:
                ident = self._llamar("GetId", {"IdentityPoolId": self.identity_pool_id}).get("IdentityId")
                if not isinstance(ident, str) or not ident:
                    raise FuenteNoDisponible("SENAPRED: Cognito GetId sin IdentityId")
                self._identidad = ident
            try:
                datos = self._llamar("GetCredentialsForIdentity", {"IdentityId": self._identidad})
            except FuenteNoDisponible:
                # La identidad pudo caducar o borrarse: se pide otra una vez.
                self._identidad = None
                if intento:
                    raise
                continue
            cred = datos.get("Credentials")
            cred = cred if isinstance(cred, dict) else {}
            ak, sk, tk = cred.get("AccessKeyId"), cred.get("SecretKey"), cred.get("SessionToken")
            expira = _expiracion(cred.get("Expiration"))
            if not all(isinstance(x, str) and x for x in (ak, sk, tk)) or expira is None:
                raise FuenteNoDisponible("SENAPRED: Cognito devolvió credenciales incompletas")
            self._credenciales = Credenciales(ak, sk, tk, expira)
            return self._credenciales
        raise FuenteNoDisponible("SENAPRED: no se obtuvieron credenciales de Cognito")   # pragma: no cover


# --------------------------------------------------------------------------- mapeo

def html_a_texto(contenido: str | None) -> str:
    """HTML del contenido -> texto plano con saltos de línea por párrafo."""
    s = re.sub(r"(?i)</(?:p|tr|div|li|h\d)>|<br\s*/?>", "\n", contenido or "")
    s = re.sub(r"(?i)</t[dh]>", " | ", s)
    s = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", s)
    s = html.unescape(re.sub(r"<[^>]+>", "", s))
    s = re.sub(r"[ \t\xa0]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n", s).strip()


_RE_FECHA = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2})?)(?:\.\d+)?\s*(Z|[+-]\d{2}:?\d{2})?\s*$",
                       re.I)


def fecha_senapred(texto, zona=ZONA_CHILE) -> datetime | None:
    """``fechaHora`` -> UTC. Sin zona o con ``Z`` es hora de Chile (ver
    docstring del módulo); un desfase explícito distinto de cero se respeta."""
    if not isinstance(texto, str):
        return None
    m = _RE_FECHA.match(texto)
    if not m:
        return None
    try:
        local = datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}")
    except ValueError:
        return None
    sufijo = (m.group(3) or "").upper()
    if sufijo and sufijo != "Z" and sufijo.replace(":", "") not in ("+0000", "-0000"):
        d = sufijo.replace(":", "")
        signo = -1 if d[0] == "-" else 1
        desfase = timedelta(hours=int(d[1:3]), minutes=int(d[3:5])) * signo
        return local.replace(tzinfo=timezone(desfase)).astimezone(timezone.utc)
    return local.replace(tzinfo=zona).astimezone(timezone.utc)


_RE_SELLO_URL = re.compile(r"-(\d{4})-(\d{2})-(\d{2})-(\d{2})-(\d{2})-(\d{2})/?$")


def creacion_desde_url(url_access, zona=ZONA_CHILE) -> datetime | None:
    """Sello de creación al final de ``urlAccess`` (hora de Chile) -> UTC."""
    if not isinstance(url_access, str):
        return None
    m = _RE_SELLO_URL.search(url_access)
    if not m:
        return None
    try:
        return datetime(*map(int, m.groups()), tzinfo=zona).astimezone(timezone.utc)
    except ValueError:
        return None


def _metadata(valor) -> dict:
    if isinstance(valor, dict):
        return valor
    if isinstance(valor, str) and valor.strip():
        try:
            datos = json.loads(valor)
        except ValueError:
            return {}
        if isinstance(datos, str):   # doble codificación
            try:
                datos = json.loads(datos)
            except ValueError:
                return {}
        return datos if isinstance(datos, dict) else {}
    return {}


def _nombre_de(x) -> str | None:
    if isinstance(x, str):
        n = x.strip()
    elif isinstance(x, dict):
        claves = ["nombre", "name", "label", "descripcion",
                  *(k for k in x if isinstance(k, str) and "nombre" in k.lower())]
        n = next((x[k].strip() for k in claves if isinstance(x.get(k), str) and x[k].strip()), "")
    else:
        return None
    # Un código (CUT "13101") no es un nombre.
    return n if n and not n.replace("-", "").isdigit() else None


def _nombres(valor) -> list[str]:
    """Nombres desde un texto "A, B", una lista de textos o de objetos
    (``{"nombre": ...}``). El formato de ``metaData`` no está documentado:
    lo que no se entienda se ignora y se usa el texto como respaldo."""
    if isinstance(valor, str):
        valor = valor.split(",")
    elif isinstance(valor, dict):
        valor = [valor]
    if not isinstance(valor, list):
        return []
    return list(dict.fromkeys(n for n in map(_nombre_de, valor) if n))


_METEO = ("calor", "temperatura", "viento", "tormenta", "marejada", "lluvia", "precipitacion",
          "sistema frontal", "frontal", "temporal", "nevada", "helada", "meteorolog")


def tipo_web(amenaza: str | None, titulo: str | None) -> TipoAlerta:
    t = _plano(f"{amenaza or ''} {titulo or ''}")
    if "tsunami" in t or "maremoto" in t:
        return TipoAlerta.TSUNAMI
    if "incendio" in t:
        return TipoAlerta.INCENDIO
    if "evacua" in t:
        return TipoAlerta.EVACUACION
    if any(k in t for k in _METEO):
        return TipoAlerta.METEOROLOGICA
    return TipoAlerta.EMERGENCIA


def areas_web(meta: dict, titulo: str, texto: str | None) -> tuple[tuple[Area, ...], list[str], list[str]]:
    """Área desde las regiones/comunas de ``metaData`` (o, si faltan, del
    título y el texto). Devuelve ``(areas, regiones_crudas, provincias)``."""
    regiones_crudas = _nombres(meta.get("regiones"))
    regiones: list[str] = []
    for r in regiones_crudas:
        for c in regiones_en(r):
            if c not in regiones:
                regiones.append(c)
    if not regiones:
        regiones = list(regiones_en(titulo))
    comunas = _nombres(meta.get("comunas")) or list(comunas_en(titulo)) or list(comunas_en(texto))
    provincias = _nombres(meta.get("provincias"))
    areas: tuple[Area, ...] = ()
    if regiones or comunas:
        desc = ", ".join(regiones_crudas) if regiones_crudas else None
        areas = (Area(descripcion=desc, regiones=tuple(regiones), comunas=tuple(dict.fromkeys(comunas))),)
    return areas, regiones_crudas, provincias


_RE_MODIFICA = re.compile(r"^(?:se\s+)?(?:modific|actualiz|ampli|extiend|reduc|rebaj|eleva|cambi)")
_RE_MANTIENE = re.compile(r"^(?:monitoreo|(?:se\s+)?mant(?:iene|ienen|ener)|continua|(?:se\s+)?prorrog)")


def evento_por_titulo(titulo: str | None) -> str:
    """"nueva" | "mantiene" | "modifica" | "cancela" según el título."""
    t = _plano(titulo)
    if es_cancelacion(titulo):
        return "cancela"
    if es_rebaja(titulo) or _RE_MODIFICA.search(t) or "modifica cobertura" in t:
        return "modifica"
    if _RE_MANTIENE.search(t):
        return "mantiene"
    return "nueva"


@dataclass(frozen=True)
class ItemSenapred:
    """Elemento de ``alertasByDate`` ya validado."""

    alerta: Alerta
    activo: bool
    huella: tuple   # lo que define "cambio relevante"


# Tras esta diferencia entre la fechaHora y el sello de creación, la alerta se
# considera editada después de declararse.
_TOLERANCIA_EDICION = timedelta(minutes=15)


def convertir_item(item, zona=ZONA_CHILE) -> ItemSenapred | None:
    """Elemento crudo de la API -> ``ItemSenapred`` (estado según el título,
    sin memoria). ``None`` si le falta id, título o fecha legibles."""
    if not isinstance(item, dict):
        return None
    ident, titulo = item.get("id"), item.get("titulo")
    if not isinstance(ident, str) or not ident.strip() or not isinstance(titulo, str) or not titulo.strip():
        return None
    titulo = " ".join(titulo.split())
    fecha_cruda = item.get("fechaHora")
    emitida = fecha_senapred(fecha_cruda, zona)
    if emitida is None:
        return None
    meta = _metadata(item.get("metaData"))
    vr = item.get("variableRiesgo")
    amenaza = vr.get("nombre") if isinstance(vr, dict) else None
    if not isinstance(amenaza, str) or not amenaza.strip():
        amenaza = meta.get("nombreVariable") if isinstance(meta.get("nombreVariable"), str) else None
    codigo = meta.get("codigoAlertaEvento")
    codigo = codigo.strip().lower() if isinstance(codigo, str) else None
    nivel = NIVELES_CODIGO.get(codigo or "") or nivel_senapred(titulo)
    contenido = item.get("contenido") if isinstance(item.get("contenido"), str) else None
    texto = html_a_texto(contenido) or None

    areas, regiones_crudas, provincias = areas_web(meta, titulo, texto)
    regiones = areas[0].regiones if areas else ()

    url_access = item.get("urlAccess") if isinstance(item.get("urlAccess"), str) else None
    creada = creacion_desde_url(url_access, zona)
    evento = evento_por_titulo(titulo)
    if evento == "nueva" and creada is not None and emitida > creada + _TOLERANCIA_EDICION:
        evento = "modifica"
    estado = {"cancela": EstadoAlerta.CANCELADA, "nueva": EstadoAlerta.VIGENTE}.get(
        evento, EstadoAlerta.ACTUALIZACION)
    activo = item.get("isActive")
    alerta = Alerta(
        fuente=FUENTE,
        identificador=ident.strip(),
        tipo=tipo_web(amenaza, titulo),
        estado=estado,
        titulo=titulo,
        emitida=emitida,
        nivel=nivel,
        descripcion=texto,
        areas=areas,
        url=URL_ALERTA.format(urllib.parse.quote(url_access.strip(), safe="-_.~/")) if url_access else None,
        extra={
            "amenaza": amenaza,
            "codigo": codigo,
            "fecha_hora_original": fecha_cruda,
            "creada": creada.isoformat() if creada else None,
            "evento": evento,
            "regiones_senapred": regiones_crudas,
            "provincias": provincias,
            "claves_metadata": sorted(str(k) for k in meta),
            "canal": "web",
        },
    )
    huella = (alerta.emitida, alerta.nivel, alerta.titulo, tuple(regiones))
    return ItemSenapred(alerta, activo is not False, huella)


def _con_evento(a: Alerta, estado: EstadoAlerta, evento: str, **extra) -> Alerta:
    return replace(a, estado=estado, extra={**a.extra, "evento": evento, **extra})


# --------------------------------------------------------------------------- fuente

@dataclass
class _Seguida:
    alerta: Alerta        # última versión emitida
    huella: tuple
    faltas: int = 0


class FuenteSenapred(Fuente):
    """Alertas de SENAPRED. Por omisión, la API de la web (ver aviso en el
    docstring del módulo); con ``url_feed``, un feed CAP."""

    nombre = FUENTE
    atribucion = ATRIBUCION
    intervalo_s = 120.0
    consulta = CONSULTA_ALERTAS
    campo_graphql = "alertasByDate"

    def __init__(
        self,
        cliente: Cliente | None = None,
        url_feed: str | None = None,
        ventana: timedelta | None = None,
        incluir_pruebas: bool = False,
        max_cap_por_consulta: int = 30,
        *,
        endpoint: str = ENDPOINT_APPSYNC,
        identity_pool_id: str = IDENTITY_POOL_ID,
        region: str = REGION_AWS,
        intervalo_s: float | None = None,
        ausencias_para_cancelar: int = 2,
        tam_pagina: int = 500,
        max_paginas: int = 10,
        reloj: Callable[[], datetime] | None = None,
    ):
        self.cliente = cliente or ClienteHttp(timeout_s=30.0, max_bytes=MAX_BYTES_API)
        self.reloj = reloj or (lambda: datetime.now(timezone.utc))
        if intervalo_s is not None:
            self.intervalo_s = max(INTERVALO_MINIMO_S, float(intervalo_s))
        self._cap: FuenteSenapredCap | None = None
        if url_feed:
            self._cap = FuenteSenapredCap(cliente=self.cliente, url_feed=url_feed,
                                          ventana=ventana or timedelta(days=3),
                                          incluir_pruebas=incluir_pruebas,
                                          max_cap_por_consulta=max_cap_por_consulta)
        self.ventana = ventana or timedelta(days=7)
        self.endpoint = endpoint
        self.region = region
        self.ausencias = max(1, int(ausencias_para_cancelar))
        self.tam_pagina = max(1, int(tam_pagina))
        self.max_paginas = max(1, int(max_paginas))
        self.credenciales = CredencialesCognito(self.cliente, identity_pool_id, region, self.reloj)
        self._seguidas: dict[str, _Seguida] = {}
        self._modificadas: set[str] = set()
        self._ultimo: tuple[datetime, Resultado] | None = None

    # --- API web -------------------------------------------------------------

    def _graphql(self, variables: dict) -> dict:
        cuerpo = json.dumps({"query": self.consulta, "variables": variables}).encode("utf-8")
        for intento in range(2):
            c = self.credenciales.obtener()
            cabeceras = firmar_sigv4(
                "POST", self.endpoint, cuerpo, {"content-type": "application/json"},
                access_key=c.access_key, secret_key=c.secret_key, region=self.region,
                servicio="appsync", ahora=self.reloj(), token=c.token)
            r = self.cliente.post(self.endpoint, cuerpo, cabeceras)
            if r.estado in (401, 403) and not intento:
                # Credenciales revocadas o reloj desfasado: se piden otras una vez.
                self.credenciales.invalidar()
                continue
            if r.estado != 200:
                raise FuenteNoDisponible(f"SENAPRED: AppSync respondió {r.estado}: {r.texto()[:200]}")
            try:
                datos = json.loads(r.cuerpo)
            except ValueError as e:
                raise FuenteNoDisponible(f"SENAPRED: respuesta GraphQL ilegible: {e}") from e
            if not isinstance(datos, dict):
                raise FuenteNoDisponible("SENAPRED: respuesta GraphQL ilegible")
            errores = datos.get("errors")
            if errores:
                primero = errores[0] if isinstance(errores, list) and errores else errores
                msj = primero.get("message") if isinstance(primero, dict) else primero
                raise FuenteNoDisponible(f"SENAPRED: error GraphQL: {str(msj)[:200]}")
            campo = self.campo_graphql
            pagina = (datos.get("data") or {}).get(campo) if isinstance(datos.get("data"), dict) else None
            if not isinstance(pagina, dict) or not isinstance(pagina.get("items", []), list):
                raise FuenteNoDisponible(f"SENAPRED: respuesta GraphQL sin {campo} (¿cambió la API?)")
            return pagina
        raise FuenteNoDisponible("SENAPRED: AppSync rechazó las credenciales")   # pragma: no cover

    def variables(self, ahora: datetime, token: str | None = None) -> dict:
        local = ahora.astimezone(ZONA_CHILE)
        desde = (local - self.ventana).strftime("%Y-%m-%dT%H:%M:%S")
        hasta = (local + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
        return {
            "type": "Alerta", "sortDirection": "DESC", "limit": self.tam_pagina, "nextToken": token,
            "fechaHora": {"between": [desde, hasta]},
            # Sin filtro isActive: así llegan también las dadas de baja.
            "filter": {"isDeleted": {"eq": False}, "isPrincipal": {"eq": True}},
        }

    def _items(self, ahora: datetime) -> tuple[list, bool]:
        """Elementos crudos y si la lista está completa (sin paginación cortada)."""
        items: list = []
        token = None
        for _ in range(self.max_paginas):
            pagina = self._graphql(self.variables(ahora, token))
            items.extend(pagina.get("items") or [])
            token = pagina.get("nextToken")
            if not isinstance(token, str) or not token:
                return items, True
        logger.warning("SENAPRED: se cortó la paginación en %d páginas", self.max_paginas)
        return items, False

    def consultar(self, desde: datetime | None = None) -> Resultado:
        if self._cap is not None:
            return self._cap.consultar(desde)
        ahora = self.reloj()
        if self._ultimo is not None and (ahora - self._ultimo[0]).total_seconds() < INTERVALO_MINIMO_S:
            return replace(self._ultimo[1], alertas=list(self._ultimo[1].alertas), sin_cambios=True)
        crudos, completa = self._items(ahora)
        resultado = self.procesar(crudos, ahora, completa)
        self._ultimo = (ahora, resultado)
        return resultado

    def procesar(self, crudos: list, ahora: datetime, completa: bool = True) -> Resultado:
        """Aplica ventana y ciclo de vida a una consulta **exitosa**."""
        limite = ahora - self.ventana
        activos: dict[str, ItemSenapred] = {}
        inactivos: dict[str, ItemSenapred] = {}
        descartados = 0
        for crudo in crudos:
            try:
                it = convertir_item(crudo)
            except Exception:   # un elemento raro no tumba la consulta
                logger.exception("SENAPRED: elemento ilegible")
                it = None
            if it is None:
                descartados += 1
                continue
            if it.alerta.emitida < limite:
                continue
            (activos if it.activo else inactivos)[it.alerta.identificador] = it
        if descartados:
            logger.warning("SENAPRED: %d elemento(s) sin id, título o fecha legibles", descartados)

        salida: list[Alerta] = []
        for ident, it in inactivos.items():
            # Dada de baja con título de cancelación: se emite tal cual (sin
            # memoria), así también llega tras un reinicio.
            if it.alerta.estado is EstadoAlerta.CANCELADA:
                salida.append(it.alerta)
                self._olvidar(ident)
        for ident, it in activos.items():
            a = it.alerta
            seguida = self._seguidas.get(ident)
            if seguida is not None and seguida.huella != it.huella:
                self._modificadas.add(ident)
            if a.estado is EstadoAlerta.VIGENTE and ident in self._modificadas:
                a = _con_evento(a, EstadoAlerta.ACTUALIZACION, "modifica")
            if a.estado is EstadoAlerta.CANCELADA:
                self._seguidas.pop(ident, None)
                self._modificadas.discard(ident)
            else:
                self._seguidas[ident] = _Seguida(a, it.huella)
            salida.append(a)

        sospechosa = not crudos and any(s.alerta.emitida >= limite for s in self._seguidas.values())
        if sospechosa:
            logger.warning("SENAPRED: la consulta no trajo ninguna alerta; no se cuentan ausencias")
        for ident in list(self._seguidas):
            if ident in activos:
                self._seguidas[ident].faltas = 0
                continue
            seguida = self._seguidas[ident]
            if ident in inactivos:
                a = inactivos[ident].alerta   # (las de título de cancelación ya se olvidaron)
                salida.append(_con_evento(a, EstadoAlerta.CANCELADA, "cancela", motivo_baja="inactiva"))
                self._olvidar(ident)
            elif seguida.alerta.emitida < limite:
                logger.info("SENAPRED: %s salió de la ventana; se deja de seguir", ident)
                self._olvidar(ident)
            elif completa and not sospechosa:
                seguida.faltas += 1
                if seguida.faltas >= self.ausencias:
                    salida.append(_con_evento(seguida.alerta, EstadoAlerta.CANCELADA, "cancela",
                                              motivo_baja="ausente"))
                    self._olvidar(ident)
        return Resultado(alertas=salida)

    def _olvidar(self, ident: str) -> None:
        self._seguidas.pop(ident, None)
        self._modificadas.discard(ident)
