"""Fuente SENAPRED vía su canal oficial de Telegram (vista web pública).

Canal (verificado el 23-nov-2026; detalle en docs/FUENTES_ALERTAS.md §2.4):
``https://t.me/s/SenapredChile`` es la vista web pública del canal oficial
de SENAPRED: HTML sin API, sin cuenta y sin clave, con los ~20 mensajes más
recientes. Cada mensaje es un
``<div class="tgme_widget_message ..." data-post="SenapredChile/1696">``
con el texto en ``.tgme_widget_message_text`` (``<br/>``, enlaces y
hashtags ``<a href="?q=%23Ovalle">#Ovalle</a>``) y la hora en
``<time datetime="2026-11-15T00:02:01+00:00">``.

Qué se toma como alerta: solo los mensajes **operativos**, los que empiezan
con "🔴 #SENAPREDInforma" o "¡ATENCIÓN!", o declaran una Alerta
Roja/Amarilla/Temprana Preventiva, y traen una acción reconocible. Se
ignoran las campañas y posts educativos (#YoMePreparo, #SENAPREDPreviene,
"Recuerda que...", videos, balances).

De cada mensaje se extrae:

- ``nivel`` (la acción, de mayor a menor severidad): ``evacuar`` >
  ``roja`` > ``amarilla`` > ``temprana_preventiva`` > ``precaucion``
  ("EVITE acercarse...", "EVITA riberas..."). ``extra["severidad"]`` es
  5..1 en ese orden.
- amenaza (``extra["amenaza"]``): ``tsunami``, ``volcanica``,
  ``incendio_forestal``, ``remocion_en_masa``, ``crecida`` u ``otra``.
- comunas (tras "comuna(s) de", con los hashtags pasados a nombre legible:
  ``#AltodelCarmen`` -> "Alto del Carmen") y regiones ("Región de ...",
  con ``senapred.REGIONES``).
- ``extra["sae"]``: si dice que se activó la mensajería SAE.

``tipo``: ``TSUNAMI`` (tsunami), ``INCENDIO`` (incendio forestal),
``EVACUACION`` (otras amenazas con orden de evacuar) o ``EMERGENCIA``.

**Limitaciones:**

- Telegram no tiene ciclo de vida estructurado: no hay cancelaciones ni
  referencias. Cada mensaje es una alerta (``identificador`` =
  ``data-post``) que vence sola: ``vigente_hasta`` = hora del mensaje +
  ``vigencia`` (12 h por omisión). Pasado ese plazo ya no se devuelve.
- Si un mensaje dice que se cancela una alerta, sale ``CANCELADA`` y
  referencia a los mensajes anteriores de la página con la misma amenaza,
  comuna (o región) y, si lo dice, el mismo nivel ("se cancela Alerta
  Roja"); el almacén los marca cancelados. Es una heurística.
- El texto es libre: la extracción de comunas y amenaza es aproximada. El
  enlace al mensaje (``url``) siempre permite leer el original.
- La vista web solo trae los mensajes más recientes; tras un corte largo se
  pueden perder mensajes intermedios.
"""

from __future__ import annotations

import html
import logging
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.fuentes.cap import a_utc
from sismos_cl.fuentes.senapred import (
    _plano,
    comunas_en,
    es_cancelacion,
    es_rebaja,
    nivel_senapred,
    regiones_en,
)
from sismos_cl.modelos import Alerta, Area, EstadoAlerta, TipoAlerta
from sismos_cl.transporte import CacheCondicional, Cliente, ClienteHttp

logger = logging.getLogger(__name__)

FUENTE = "senapred_telegram"
ATRIBUCION = "SENAPRED (canal oficial de Telegram)"
CANAL = "SenapredChile"
URL_WEB = "https://t.me/s/{canal}"
URL_POST = "https://t.me/{post}"

# Acción -> severidad (mayor = más grave).
SEVERIDAD = {"evacuar": 5, "roja": 4, "amarilla": 3, "temprana_preventiva": 2, "precaucion": 1}
AMENAZAS = ("tsunami", "volcanica", "incendio_forestal", "remocion_en_masa", "crecida", "otra")

# Tope de tamaño de la vista web (unos 100 KB con 20 mensajes).
MAX_BYTES = 2 * 1024 * 1024

_HASHTAGS_EDUCATIVOS = ("#yomepreparo", "#senapredpreviene", "#juntosprevenimos", "#chilepreparado")
_RE_MARCA = re.compile(r"#senapredinforma\b|¡?\s*atencion\s*!")
_NIVELES = r"(?:roja|amarilla|temprana\s+preventiva)"
# "Se declara Alerta Roja comunal para...", "Alerta Roja por incendio forestal para...".
_RE_DECLARACION = re.compile(
    rf"\b(?:declar|cancel|mantien|establec)\w*\s+(?:\w+\s+){{0,2}}?alertas?\s+{_NIVELES}"
    rf"|alerta\s+{_NIVELES}\s+(?:\w+\s+){{0,3}}?(?:para|en)\b"
)
_RE_SIMULACRO = re.compile(r"\bsimulacros?\b")
_RE_NO_SIMULACRO = re.compile(r"\bno\s+es\s+(?:un\s+)?simulacro")
_RE_EVACUAR = re.compile(r"\bevacu(?:ar|en|e|acion)\b")
# Menciones de evacuación que no son una orden ("identifique vías de evacuación").
_RE_EVACUACION_NO_ORDEN = re.compile(
    r"\b(?:vias?|rutas?|zonas?|puntos?|planes?|simulacros?|senaleticas?|mapas?|areas?)\s+(?:de\s+)?evacuacion\b")
_RE_PRECAUCION = re.compile(r"\bevit[ae]n?\b|\bprecaucion\b|\bno\s+(?:se\s+)?acerc|\balejese\b|\balejate\b")
_RE_SAE = re.compile(
    r"\b(?:activ(?:o|a|an|ada|ado|aron|ar|acion)|envi(?:o|a|an|ado|ada|aron|ar))\s+(?:\w+\s+){0,3}?"
    r"(?:\(?#?sae\b|sistema\s+de\s+alerta\s+de\s+emergencia)"
    r"|#?\bsae\b[^.\n]{0,30}?\b(?:activad[oa]s?|activo|enviad[oa]s?|envio)\b"
)
_RE_NEGACION = re.compile(r"\b(?:no|sin|nunca)\s+(?:se\s+)?$")
_RE_VOLCAN_DEBIL = re.compile(r"\bvolcan")
_AMENAZA_CLAVES: tuple[tuple[str, re.Pattern], ...] = (
    # "borde costero" solo no basta: también se cita por marejadas.
    ("tsunami", re.compile(r"tsunami|maremoto")),
    # "volcán" precedido de "el"/"sector" suele ser un topónimo (El Volcán, San José de Maipo);
    # si nada más calza, cuenta igual (ver ``amenaza_de``).
    ("volcanica", re.compile(r"erupcion|volcanic\w*|\blahar\w*|(?<!\bel\s)(?<!sector\s)(?<!localidad\s)"
                             r"\bvolcan(?:es)?\b")),
    ("incendio_forestal", re.compile(r"incendio")),
    ("remocion_en_masa", re.compile(r"remocion\s+en\s+masa|aluvion|deslizamiento|derrumbe|rodado")),
    ("crecida", re.compile(r"crecida|desborde|ribera|caudal|inundacion|anegamiento")),
)
# Partículas que se despegan del final de una palabra intermedia ("Altodel" -> "Alto del").
_PARTICULAS = (("delos", "de los"), ("delas", "de las"), ("dela", "de la"), ("del", "del"), ("de", "de"))
_VOCALES = "aeiouáéíóú"
# Punto de extensión: nombres conocidos (comunas, localidades) en forma ``plano``
# ("cerro grande sur"). Si un hashtag dudoso calza con uno sin despegar
# partículas, se deja así. Vacío por omisión.
NOMBRES_CONOCIDOS: set[str] = set()
_RE_REGION = re.compile(r"regi[oó]n\s+([^.;,\n]+)", re.I)
# Plural: la lista sigue tras comas hasta el motivo ("regiones de Coquimbo, Valparaíso y
# Metropolitana por sistema frontal").
_RE_REGIONES = re.compile(
    r"regiones\s+(.+?)(?=\s+(?:por|ante|debido|producto|a\s+ra[ií]z)\b|[.;\n]|$)", re.I)
_RE_NIVEL_CANCELADO = re.compile(rf"\bcancel\w*\s+(?:\w+\s+){{0,2}}?alertas?\s+({_NIVELES})")


# --------------------------------------------------------------------------- texto

def _despegar(palabra: str) -> list[str]:
    """``Altodel`` -> ["Alto", "del"]; ``Pedrodela`` -> ["Pedro", "de la"].

    Conservador, para no partir palabras reales: "dela(s)", "delos" y "del"
    se despegan tras una raíz de 3+ letras (pocas palabras terminan así);
    "de" solo si la raíz termina en vocal ("Josede" sí; "Grande", "Verde" no).
    "las"/"los" sueltas no se despegan ("Hijuelas")."""
    for sufijo, texto in _PARTICULAS:
        raiz = palabra[: -len(sufijo)]
        if palabra.endswith(sufijo) and len(raiz) >= 3 and raiz.isalpha():
            if sufijo == "de" and raiz[-1].lower() not in _VOCALES:
                continue
            return [raiz, texto]
    return [palabra]


def legible(hashtag: str, conocidos: set[str] | None = None) -> str:
    """``AltodelCarmen`` -> "Alto del Carmen"; ``MontePatria`` -> "Monte Patria".

    Separa por mayúsculas (las siglas quedan juntas: ``AlertaSAE`` -> "Alerta
    SAE") y despega las partículas pegadas al final de una palabra intermedia
    (ver ``_despegar``). Un hashtag sin mezcla de minúsculas y mayúsculas
    ("SAE", "Ovalle") se deja igual. ``conocidos`` (por omisión
    ``NOMBRES_CONOCIDOS``), en forma ``plano``, decide los casos dudosos: si
    el nombre sin despegar está y el despegado no, gana el primero."""
    h = hashtag.lstrip("#")
    if not re.search(r"[a-záéíóúñü][A-ZÁÉÍÓÚÑ]|[A-ZÁÉÍÓÚÑ]{2}[a-záéíóúñü]", h):
        return h
    partes = re.findall(r"[A-ZÁÉÍÓÚÑ]{2,}(?![a-záéíóúñü])|[A-ZÁÉÍÓÚÑ][a-záéíóúñü]*|[a-záéíóúñü]+|\d+", h)
    enteras: list[str] = []
    palabras: list[str] = []
    for i, p in enumerate(partes):
        intermedia = i < len(partes) - 1
        if i and intermedia and p.lower() in ("de", "del"):
            p = p.lower()   # "AltoDelCarmen" -> "Alto del Carmen"; "Las"/"Los" se respetan
        enteras.append(p)
        palabras += _despegar(p) if intermedia else [p]
    despegado, entero = " ".join(palabras), " ".join(enteras)
    conocidos = NOMBRES_CONOCIDOS if conocidos is None else conocidos
    if conocidos and despegado != entero and _plano(entero) in conocidos and _plano(despegado) not in conocidos:
        return entero
    return despegado


def texto_de_html(fragmento: str) -> str:
    """HTML del mensaje -> texto plano con saltos de línea (hashtags intactos)."""
    t = re.sub(r"<br\s*/?>", "\n", fragmento, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    t = html.unescape(t).replace("\xa0", " ")
    lineas = (" ".join(x.split()) for x in t.splitlines())
    return "\n".join(x for x in lineas if x)


def _sin_hashtags(texto: str) -> str:
    return re.sub(r"#(\w+)", lambda m: legible(m.group(1)), texto)


def es_educativo(texto: str) -> bool:
    """Campaña, post educativo o aviso de simulacro (salvo "esto no es un simulacro")."""
    t = _plano(texto)
    if _RE_SIMULACRO.search(t) and not _RE_NO_SIMULACRO.search(t):
        return True
    return any(h in t for h in _HASHTAGS_EDUCATIVOS) or t.startswith(("recuerda", "sabias", "sabes"))


def sae_activado(texto: str) -> bool:
    """El mensaje dice que se activó/envió la mensajería SAE (no "no se activó")."""
    t = _plano(texto)
    return any(not _RE_NEGACION.search(t[max(0, m.start() - 15):m.start()]) for m in _RE_SAE.finditer(t))


def accion_de(texto: str) -> str | None:
    """Acción más grave del mensaje (ver ``SEVERIDAD``)."""
    t = _plano(texto)
    if _RE_EVACUAR.search(_RE_EVACUACION_NO_ORDEN.sub(" ", t)):
        return "evacuar"
    nivel = nivel_senapred(texto)
    if nivel in ("roja", "amarilla", "temprana_preventiva"):
        return nivel
    if _RE_PRECAUCION.search(t):
        return "precaucion"
    return None


def amenaza_de(texto: str) -> str:
    t = _plano(texto)
    for nombre, patron in _AMENAZA_CLAVES:
        if patron.search(t):
            return nombre
    return "volcanica" if _RE_VOLCAN_DEBIL.search(t) else "otra"


def es_operativo(texto: str) -> bool:
    """Mensaje de alerta (no campaña): marca de alerta o declaración de nivel,
    y una acción o cancelación reconocible."""
    if es_educativo(texto):
        return False
    t = _plano(texto)
    if not (_RE_MARCA.search(t) or _RE_DECLARACION.search(t)):
        return False
    return accion_de(texto) is not None or es_cancelacion(texto)


def regiones_de(texto: str) -> tuple[str, ...]:
    """Regiones citadas como "Región de X" o "regiones de X, Y y Z" (evita
    "riberas de los ríos" -> Los Ríos)."""
    frases = ["region " + m.group(1) for m in _RE_REGION.finditer(texto)]
    for m in _RE_REGIONES.finditer(texto):
        for nombre in re.split(r",|\s+y\s+|\s+e\s+", m.group(1)):
            nombre = re.sub(r"^\s*(?:de|del|la|las|los)\s+", "", nombre).strip()
            if nombre:
                frases.append("region de " + nombre)   # "regiones de Tarapacá y Arica" -> "region de arica"
    return regiones_en(" ; ".join(frases)) if frases else ()


def _mismo_lugar(comunas: tuple[str, ...], regiones: tuple[str, ...], previa: Alerta) -> bool:
    """Comunas con comunas si ambas las tienen; si no, regiones con regiones
    (una cancelación regional alcanza a las alertas comunales de la región)."""
    c1, c2 = set(comunas), set(previa.extra.get("comunas") or ())
    if c1 and c2:
        return bool(c1 & c2)
    r1, r2 = set(regiones), set(previa.extra.get("regiones") or ())
    return bool(r1 & r2)


def _titulo(texto: str) -> str:
    t = re.sub(r"#SENAPREDInforma\b", " ", texto, flags=re.I)
    t = re.sub(r"¡?\s*ATENCI[OÓ]N\s*!", " ", t, flags=re.I)
    t = re.sub(r"[🔴🟠🟡🟢⚠️‼️📌🚨]", " ", t)
    t = " ".join(_sin_hashtags(t).split())
    oracion = re.split(r"(?<=[.!?])\s", t, maxsplit=1)[0] if t else ""
    if len(oracion) > 160:
        oracion = oracion[:157].rstrip() + "..."
    return f"SENAPRED: {oracion}" if oracion else "SENAPRED"


# --------------------------------------------------------------------------- página

_RE_DIV = re.compile(r"<div\b[^>]*>", re.I)
_RE_CLASE = re.compile(r'\bclass="([^"]*)"', re.I)
_RE_DATA_POST = re.compile(r'\bdata-post="([^"]+)"', re.I)
_RE_CLASE_MENSAJE = re.compile(r'class="[^"]*\btgme_widget_message\b(?!_)', re.I)
# Texto propio del mensaje; no el citado de una respuesta (``js-message_reply_text``).
_RE_TEXTO = re.compile(
    r'<div[^>]+class="(?=[^"]*\btgme_widget_message_text\b)(?![^"]*\bjs-message_reply_text\b)[^"]*"[^>]*>'
    r"(.*?)</div>", re.S | re.I)
_RE_HORA = re.compile(r'<time[^>]+datetime="([^"]+)"', re.I)


def _posiciones(texto: str) -> list[tuple[int, str]]:
    """(inicio, data-post) de cada ``<div class="tgme_widget_message ..." data-post=...>``,
    con los atributos en cualquier orden."""
    posiciones = []
    for m in _RE_DIV.finditer(texto):
        clase, post = _RE_CLASE.search(m.group(0)), _RE_DATA_POST.search(m.group(0))
        if clase and post and "tgme_widget_message" in clase.group(1).split():
            posiciones.append((m.start(), post.group(1)))
    return posiciones


def leer_pagina(texto: str, canal: str | None = None) -> list[tuple[str, datetime, str]]:
    """HTML de ``t.me/s/<canal>`` -> [(data-post, hora UTC, texto)], en orden de la página.
    Con ``canal``, descarta los ``data-post`` de otro canal.

    Lanza ``FuenteNoDisponible`` si la página no tiene la estructura esperada."""
    posiciones = _posiciones(texto)
    if not posiciones:
        if _RE_CLASE_MENSAJE.search(texto):
            raise FuenteNoDisponible("t.me: hay mensajes pero no se pudieron leer (¿cambió la página?)")
        if "tgme_channel_history" in texto:
            return []
        raise FuenteNoDisponible("t.me: no se encontraron mensajes en la vista web del canal (¿cambió la página?)")
    propio = re.compile(rf"{re.escape(canal)}/\d+", re.I) if canal else None
    mensajes = []
    for i, (inicio, post) in enumerate(posiciones):
        if propio is not None and not propio.fullmatch(post):
            continue
        fin = posiciones[i + 1][0] if i + 1 < len(posiciones) else len(texto)
        bloque = texto[inicio:fin]
        textos = _RE_TEXTO.findall(bloque)
        hora_m = _RE_HORA.search(bloque)
        hora = a_utc(hora_m.group(1), timezone.utc) if hora_m else None
        if not textos or hora is None:
            continue   # foto o video sin texto, o mensaje de servicio
        # Si el mensaje responde a otro, el texto propio es el último.
        mensajes.append((post, hora, texto_de_html(textos[-1])))
    return mensajes


def convertir(post: str, hora: datetime, texto: str, vigencia: timedelta = timedelta(hours=12),
              anteriores: list[Alerta] | None = None) -> Alerta | None:
    """Un mensaje -> ``Alerta`` (``None`` si no es operativo)."""
    if not es_operativo(texto):
        return None
    claro = _sin_hashtags(texto)
    accion = accion_de(claro)
    amenaza = amenaza_de(claro)
    comunas = comunas_en(claro)
    regiones = regiones_de(claro)
    cancelada = es_cancelacion(claro)
    rebaja = not cancelada and es_rebaja(claro)   # "se cancela Alerta Roja y se declara Amarilla"
    if amenaza == "tsunami":
        tipo = TipoAlerta.TSUNAMI
    elif amenaza == "incendio_forestal":
        tipo = TipoAlerta.INCENDIO
    elif accion == "evacuar":
        tipo = TipoAlerta.EVACUACION
    else:
        tipo = TipoAlerta.EMERGENCIA
    referencias: tuple[str, ...] = ()
    if cancelada or rebaja:
        # Telegram no enlaza lo que cancela o actualiza: se buscan mensajes
        # previos de la misma amenaza y lugar en la misma página.
        # Si cancela un nivel ("se cancela Alerta Roja"), solo los de ese nivel.
        m = _RE_NIVEL_CANCELADO.search(_plano(claro))
        if m:
            nivel_cancelado = "temprana_preventiva" if m.group(1).startswith("temprana") else m.group(1)
        else:
            nivel_cancelado = None if rebaja else nivel_senapred(claro)
        referencias = tuple(
            a.identificador for a in anteriores or []
            if a.estado != EstadoAlerta.CANCELADA and a.extra.get("amenaza") == amenaza
            and _mismo_lugar(comunas, regiones, a)
            and (nivel_cancelado is None
                 or nivel_cancelado in (a.extra.get("accion"), a.extra.get("alerta_declarada")))
        )
    if cancelada:
        estado = EstadoAlerta.CANCELADA
    elif rebaja:
        estado = EstadoAlerta.ACTUALIZACION
    else:
        estado = EstadoAlerta.VIGENTE
    areas: tuple[Area, ...] = ()
    if comunas or regiones:
        descripcion = ", ".join(comunas) + (f" ({', '.join(regiones)})" if comunas and regiones else
                                            ", ".join(regiones) if not comunas else "")
        areas = (Area(descripcion=descripcion, regiones=regiones, comunas=comunas),)
    numero = post.rsplit("/", 1)[-1]
    return Alerta(
        fuente=FUENTE,
        identificador=post,
        tipo=tipo,
        estado=estado,
        titulo=_titulo(texto),
        emitida=hora,
        nivel="cancelacion" if cancelada else accion,
        descripcion=texto,
        areas=areas,
        vigente_hasta=hora + vigencia,
        referencias=referencias,
        url=URL_POST.format(post=post),
        extra={
            "autoridad": "SENAPRED",
            "canal": "telegram",
            "post": int(numero) if numero.isdigit() else numero,
            "amenaza": amenaza,
            # Una cancelación no ordena nada: sin acción ni severidad.
            "accion": None if cancelada else accion,
            "severidad": 0 if cancelada else SEVERIDAD.get(accion or "", 0),
            "alerta_declarada": nivel_senapred(claro),
            "sae": sae_activado(texto),
            "comunas": list(comunas),
            "regiones": list(regiones),
        },
    )


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


class FuenteSenapredTelegram(Fuente):
    nombre = FUENTE
    atribucion = ATRIBUCION
    intervalo_s = 120.0

    def __init__(self, cliente: Cliente | None = None, canal: str = CANAL,
                 vigencia: timedelta = timedelta(hours=12),
                 reloj: Callable[[], datetime] = _ahora):
        self.cliente = cliente or ClienteHttp(max_bytes=MAX_BYTES)
        self.canal = canal
        self.url = URL_WEB.format(canal=canal)
        self.vigencia = vigencia
        self.reloj = reloj
        self._cache = CacheCondicional()

    def consultar(self, desde: datetime | None = None) -> Resultado:
        r = self.cliente.get(self.url, self._cache.cabeceras(self.url))
        sin_cambios = False
        if r.estado == 304 and self._cache.tiene(self.url):
            mensajes = self._cache.valor(self.url)
            sin_cambios = True
        elif r.estado != 200:
            raise FuenteNoDisponible(f"t.me respondió {r.estado} para {self.url}")
        else:
            mensajes = leer_pagina(r.texto(), self.canal)
            self._cache.guardar(self.url, r, mensajes)
        ahora = self.reloj()
        todas: list[Alerta] = []
        for post, hora, texto in sorted(mensajes, key=lambda m: m[1]):
            try:
                a = convertir(post, hora, texto, self.vigencia, todas)
            except Exception as e:   # un mensaje raro no debe tumbar la consulta
                logger.warning("SENAPRED Telegram: mensaje %s ignorado: %s", post, e)
                continue
            if a is not None:
                todas.append(a)
        # Lo que cancela un mensaje posterior de la página sale CANCELADO: si
        # volviera VIGENTE en cada consulta, el almacén lo reactivaría.
        canceladas = {r for a in todas if a.estado is EstadoAlerta.CANCELADA for r in a.referencias}
        todas = [replace(a, estado=EstadoAlerta.CANCELADA)
                 if a.identificador in canceladas and a.estado is not EstadoAlerta.CANCELADA else a
                 for a in todas]
        # Solo las vigentes: la alerta vence sola pasada ``vigencia``.
        alertas = [a for a in todas if a.vigente_hasta is None or a.vigente_hasta > ahora]
        return Resultado(alertas=alertas, sin_cambios=sin_cambios)
