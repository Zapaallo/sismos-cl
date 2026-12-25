# Fuentes de alertas oficiales (tsunami, evacuación, emergencias)

Revisión en vivo del **22 de noviembre de 2026**, con una segunda revisión el
**23 de noviembre de 2026** desde una conexión en Chile (SHOA/SNAM y el canal
de Telegram de SENAPRED). Cada canal se probó con unas
pocas peticiones GET de solo lectura, identificadas con un User-Agent
genérico (`sismos-cl/0.1`). Este documento separa lo **verificado** de lo
**incierto**. Las fuentes de sismos (CSN, USGS) están en
[FUENTES_SISMOS.md](FUENTES_SISMOS.md).

| Fuente | Módulo | Formato | Estado hoy |
|---|---|---|---|
| PTWC (NOAA) | `sismos_cl/fuentes/ptwc.py` | Atom + CAP 1.2 + JSON | **Funciona** |
| SENAPRED (CAP) | `sismos_cl/fuentes/senapred.py` | CAP vía WMO Alert Hub | Canal registrado, **sin publicar** |
| SENAPRED (Telegram) | `sismos_cl/fuentes/senapred_telegram.py` | HTML de `t.me/s/SenapredChile` (texto libre) | **Funciona** (heurístico) |
| SENAPRED (eventos) | `sismos_cl/fuentes/senapred_eventos.py` | GraphQL `eventosByDate` de senapred.cl/eventos (API no documentada) | **Funciona** (28-nov-2026) |
| DMC (meteorología) | `sismos_cl/fuentes/dmc.py` | RSS + CAP 1.2 | **Funciona** |
| SHOA / SNAM | `sismos_cl/fuentes/shoa.py` | HTML de `snamchile.cl` | **Funciona solo desde Chile** (403 desde el extranjero) |
| DGA (crecidas) | `sismos_cl/fuentes/dga.py` | ArcGIS `DGA/ALERTAS` MapServer | **Funciona** (29-nov-2026) |
| DIRECTEMAR (marino) | `sismos_cl/fuentes/directemar.py` | Avisos `.txt` de la Armada | **Funciona** (29-nov-2026) |
| airechile (calidad del aire) | `sismos_cl/fuentes/airechile.py` | JSON de `airechile.mma.gob.cl` | **Funciona** (29-nov-2026; estacional) |
| SEC (cortes de luz) | `sismos_cl/fuentes/sec.py` | JSON (POST) de `apps.sec.cl` | **Funciona** (29-nov-2026; por umbral) |

El catálogo completo de organismos chilenos que emiten alertas (y los que aún
no tienen canal legible por máquina) está en
[CATALOGO_ALERTAS.md](CATALOGO_ALERTAS.md).

Todas salvo PTWC son **opcionales**: no están en las fuentes por defecto y se
activan con `Config(fuentes=(...))` o `SISMOS_FUENTES`.

Ninguna de estas fuentes reemplaza los canales oficiales. En Chile, el
**SHOA** declara el estado de amenaza de tsunami y **SENAPRED** ordena las
evacuaciones (y las difunde por SAE, el Sistema de Alerta de Emergencias de
los celulares). Lo que publique esta biblioteca es un aviso complementario.

---

## 1. PTWC: Pacific Tsunami Warning Center (NOAA/NWS)

**Verificado.**

- **Feed:** `https://www.tsunami.gov/events/xml/PHEBAtom.xml` (Atom). Trae
  **una sola entrada: el último boletín** emitido por PTWC, de cualquier
  producto. Se regenera con cada boletín.
- **Cada entrada enlaza:**
  - CAP 1.2: `.../events/PHEB/AAAA/MM/DD/<evento>/<n>/<WMOID>/PHEBCAP.xml`
    (`rel="related"`, `type="application/cap+xml"`). Viene firmado (XML-DSig);
    la firma no se valida.
  - Boletín de texto: `.../<WMOID>.txt`.
  - El CAP incluye además un JSON del evento (`.../PHEB.json`) con
    `alerts.areaList`: países/zonas y su categoría (`Potential Threat`,
    `Threat 1-3m`...). Ese JSON no tiene esquema publicado y se lee de forma
    defensiva.
- **Productos (código WMO en la ruta):**
  - `WEPA40`: mensaje de amenaza para el Pacífico (*Tsunami Threat Message*). Es el que importa para Chile.
  - `WEPA42`: declaración informativa para el Pacífico.
  - `WEHW4x`: Hawái.
  - `WECA4x`/`WEGM4x`: Caribe y Golfo de México.

  Por omisión la fuente solo conserva los `WEPA`.
- **Mapeo:**
  - `nivel` sale del `<event>` del CAP (o de la categoría del Atom):
    - `warning`
    - `threat` (`Tsunami Potential Threat`, `Tsunami 0.3-1 meters`, `1-3 meters`, `>3 meters`)
    - `advisory`
    - `watch`
    - `information`
    - `cancelacion`
  - `estado` sale de `msgType` (`Alert`→vigente, `Update`→actualización, `Cancel`/`Error`→cancelada).
  - Un `...PTWC FINAL TSUNAMI THREAT MESSAGE...` se trata como **cancelada**, con `extra["final"]=True`. Se detecta en el JSON o, si el CAP no trae `<info>` (pasó en el mensaje final del 1-ene-2024), en el texto del boletín.
  - `referencias` sale de `<references>` (cada mensaje cita a los anteriores del mismo evento).
  - `extra["afecta_chile"]` es una heurística: Chile, Rapa Nui o Juan Fernández aparecen en las zonas o el texto, o el epicentro cae en el Pacífico sudeste. Con `solo_chile=True` se filtra.
- **Latencia:** PTWC emite el primer mensaje típicamente entre 5 y 15 minutos después del sismo. Se sugiere consultar cada 60 s. El feed acepta peticiones condicionales; los CAP ya leídos no se vuelven a pedir.
- **Confiabilidad:** alta (servicio operacional 24/7 del gobierno de EE. UU.).
- **Limitación y mitigación:** el feed solo trae el último boletín de *cualquier* producto, así que un `WEPA40` puede quedar tapado por un boletín de Hawái o del Caribe antes de la siguiente consulta.
  - Si llega el boletín *n* de un evento ya visto y faltan intermedios, se reconstruyen sus URL (`.../<evento>/<k>/<WMOID>/PHEBCAP.xml`) y se piden, hasta 3.
  - No se rellenan los boletines de un evento que se ve por primera vez, ni se recupera el último de una serie si nunca llega uno posterior.
  - `desde` no permite ponerse al día.
- **Robustez:**
  - Si el CAP no se puede leer, la alerta se arma desde el Atom con el mismo identificador que tendría el CAP (`PHEB-<n>-<evento>`) y las referencias 1..n-1, para no romper la cadena.
  - Un boletín solo se memoriza cuando se leyeron el CAP y los recursos que necesita (JSON o texto). Si algo falló, se reintenta en la consulta siguiente.
  - Con `solo_chile=True`, una vez que un evento afectó a Chile, sus actualizaciones y su mensaje final siempre pasan el filtro.
- **Uso y atribución:** los productos del NWS son de dominio público (obra del gobierno de EE. UU.). Se atribuye como *"NOAA/NWS Pacific Tsunami Warning Center (tsunami.gov)"*. Los mensajes PTWC dicen expresamente que son **para las autoridades nacionales**, que determinan el nivel de alerta de cada país. Hay que mostrarlos así, nunca como alerta chilena.
- **Otro feed:** `PAAQAtom.xml` (NTWC, Alaska) tiene el mismo formato, pero cubre Norteamérica. Se puede pasar en `feeds=` si interesa.

## 2. SENAPRED

### 2.1 CAP vía WMO Alert Hub: registrado, pero sin contenido real

**Verificado que existe. Verificado que hoy no publica alertas reales.**

- **URL:** `https://cap-sources.s3.amazonaws.com/cl-senapred-es/rss.xml` (RSS 2.0, enlaza CAP).
- **Contenido al 22-nov-2026:** 6 mensajes **de ejemplo ajenos a Chile**: inundación en Ruanda, Monte St. Helens, tormenta geomagnética. Tienen fechas de 2011-2015, `lastBuildDate` de 2018 y `status=Test`. Es la plantilla con que Alert Hub inicializa una autoridad.
- La autoridad **no aparece** en el índice de fuentes `https://alert-hub-sources.s3.amazonaws.com/json`, donde sí figura `cl-meteo-es` (DMC) como `operating`.
- **Implementación:** `FuenteSenapred` lee ese feed. Para no confundir el contenido de ejemplo con alertas:
  1. Solo pide los CAP de entradas recientes (`ventana`, 3 días por omisión).
  2. Descarta los CAP con `status` distinto de `Actual`.
  3. Exige que el remitente sea SENAPRED/ONEMI.

  **Hoy devuelve 0 alertas.** Si SENAPRED empieza a publicar ahí, o en otro feed CAP (que se pasa con `url_feed=`), funcionará sin cambios.
- **Mapeo previsto:**
  - `nivel`:
    - `roja`
    - `amarilla`
    - `temprana_preventiva` (de "Alerta Roja/Amarilla/Temprana Preventiva" en evento, titular o descripción)
  - `tipo`:
    - `TSUNAMI` si el texto habla de tsunami o maremoto
    - `EVACUACION` si habla de evacuación
    - `EMERGENCIA` en cualquier otro caso
  - Regiones y comunas: se toman de los `<geocode>` del área (nombres que contengan "region"/"comuna"). Si no hay, se buscan en `areaDesc` (las 16 regiones y "comuna(s) de A, B y C").
  - Horas: CAP trae la zona horaria en la fecha. Si alguna fecha llegara sin zona, se interpreta en `America/Santiago` vía `zoneinfo`, nunca con un desfase fijo. En Windows hace falta el paquete `tzdata`.
  - Ciclo de vida: `msgType` y `references`. Además, un titular con "se cancela" o "cancelación" pasa a `CANCELADA`.
- **Incierto:** como no existen CAP reales de SENAPRED, el mapeo se probó con **CAP sintéticos** (`tests/fixtures/alertas/senapred_cap_sintetico_*.xml`). Habrá que ajustarlo cuando haya muestras reales.

### 2.2 senapred.cl/alertas: API no documentada, fuente `senapred` (opcional)

**Verificado el 28-nov-2026.**

- `https://senapred.cl/alertas/` es una aplicación React. El HTML no trae contenido, así que no hay HTML que parsear.
- El código de la página consulta una API **GraphQL de AWS AppSync** (`*.appsync-api.us-east-1.amazonaws.com/graphql`, operaciones `alertasByDate`, `getAlerta`, `regionesByCodigo`...). Los visitantes anónimos usan AWS IAM con identidades de invitado de Cognito; el personal usa usuarios Cognito. No hay clave de API ni suscripciones GraphQL.
- La fuente `senapred` (`sismos_cl/fuentes/senapred.py`) hace lo mismo que el navegador: credenciales de invitado, firma SigV4 y `alertasByDate`. **No es una API pública documentada**: puede cambiar sin aviso y SENAPRED no publica condiciones de uso. Por eso no está entre las fuentes por omisión, y conviene pedir un canal oficial (ver el borrador más abajo). `/eventos` usa la misma API (§2.5).

### 2.3 WordPress de senapred.cl

**Verificado.** `/wp-json/`, `/wp-json/wp/v2/posts`, `?rest_route=`, `/feed/` y `?feed=rss2` devuelven la portada en HTML: la API REST y los feeds están desactivados. La portada no contiene alertas. `robots.txt` apunta a sitemaps de un servidor `qa2`. No sirve como canal.

### 2.4 Canal oficial de Telegram: `senapred_telegram`

**Verificado el 23-nov-2026. Funciona, con extracción heurística.**

- **URL:** `https://t.me/s/SenapredChile`, la vista web pública del canal oficial. Es HTML servido sin cuenta, sin API y sin clave; `t.me` no tiene un `robots.txt` restrictivo. Trae los ~20 mensajes más recientes.
- **Estructura:** cada mensaje es `<div class="tgme_widget_message ..." data-post="SenapredChile/1696">`. El texto está en `.tgme_widget_message_text`, con `<br/>`, enlaces y hashtags (`<a href="?q=%23Ovalle">#Ovalle</a>`). La hora viene en `<time datetime="2026-11-15T00:02:01+00:00">` (UTC).
- **Filtro:** solo cuentan los mensajes **operativos**. Deben traer "🔴 #SENAPREDInforma" o "¡ATENCIÓN!", o declarar una Alerta Roja/Amarilla/Temprana Preventiva "para" un lugar. Además deben tener una acción o una cancelación reconocible. Se ignoran las campañas y los posts educativos (#YoMePreparo, #SENAPREDPreviene, #JuntosPrevenimos, "Recuerda que...", "¿Sabes...?"), los videos y los balances. En la muestra real, 14 de 20 mensajes son operativos.
- **Mapeo:**
  - `identificador` = `data-post` (`SenapredChile/1696`); `url` = `https://t.me/SenapredChile/1696`.
  - `nivel` es la acción, de mayor a menor severidad (`extra["severidad"]` 5..1):

    | Texto | `nivel` | severidad |
    |---|---|---|
    | "se solicita EVACUAR", "evacuación" | `evacuar` | 5 |
    | "Alerta Roja" | `roja` | 4 |
    | "Alerta Amarilla" | `amarilla` | 3 |
    | "Alerta Temprana Preventiva" | `temprana_preventiva` | 2 |
    | "EVITE/EVITA...", "precaución", "no acercarse" | `precaucion` | 1 |
    | "se cancela ..." | `cancelacion` (estado `CANCELADA`) | — |

  - `extra["amenaza"]`: `tsunami`, `volcanica`, `incendio_forestal`, `remocion_en_masa` (también aluvión y derrumbe), `crecida` (también desborde y riberas) u `otra`.
  - `tipo`: `TSUNAMI` para tsunami, `INCENDIO` para incendio forestal, `EVACUACION` para otras amenazas con orden de evacuar, y `EMERGENCIA` en el resto. No se crearon tipos nuevos.
  - Comunas: lo que sigue a "comuna(s) de" (`senapred.comunas_en`), con los hashtags pasados a nombre legible (`#AltodelCarmen` → "Alto del Carmen", `#MontePatria` → "Monte Patria"). Es una heurística: separa por mayúsculas y despega "de/del/los/las" pegados.
  - Regiones: solo lo que sigue a "Región de ..." (con `senapred.REGIONES`). Así "riberas de los Ríos" no se toma como la Región de Los Ríos.
  - `extra["sae"]`: el mensaje dice que se activó la mensajería SAE.
  - Sin coordenadas: el `Area` lleva solo regiones y comunas por nombre. Para saber a qué puntos de interés afecta, `relevancia` usa los límites comunales empaquetados (`sismos_cl.division`, datos de la BCN): cada comuna nombrada se trata como su polígono y la comuna/región de cada punto se deduce de su lat/lng si no trae etiquetas. Si el área solo nombra regiones, coincide por región.
  - Atribución: "SENAPRED (canal oficial de Telegram)".
- **Limitaciones:**
  - Telegram no tiene ciclo de vida estructurado (ni `references` ni cancelaciones formales). Cada mensaje es una alerta que **vence sola**: `vigente_hasta` = hora del mensaje + `vigencia` (12 h por omisión, configurable). Pasado ese plazo ya no se devuelve y el almacén deja de contarla como vigente.
  - Un mensaje de cancelación ("Se cancela Alerta Roja para la comuna de X...") sale `CANCELADA`. Además referencia a los mensajes anteriores de la misma página con la misma amenaza y comuna (o región) y, si lo dice, el mismo nivel. Es una heurística.
  - El texto es libre: un cambio de redacción puede dejar un mensaje fuera del filtro o con la amenaza `otra`. La `url` siempre lleva al original.
  - La vista web solo trae los últimos mensajes. Tras un corte largo se pueden perder mensajes intermedios.
- Intervalo sugerido: 120 s.

### 2.5 Eventos de senapred.cl/eventos: `senapred_eventos`

**Verificado en vivo el 28-nov-2026.**

- **Canal:** la misma API GraphQL de AppSync que la web de alertas (identidad anónima de Cognito y firma SigV4, reutilizadas de `senapred.py`), operación `eventosByDate` con el filtro de la web (`isDeleted = false`, `isActive = true`, `isPrincipal = true`). Es una **API no documentada**: puede cambiar sin aviso, por eso la fuente es opcional.
- **Contenido:** informes de emergencias en curso (sismos percibidos, incendios estructurales, accidentes, remociones en masa, inundaciones...). Sin nivel de alerta, sin coordenadas y sin enlace a las alertas.
- **Versiones:** cada actualización inserta un registro nuevo (otro `id`) con el mismo `urlAccess` y `parentId` = `id` anterior; la primera versión trae `parentId = "parent"`. Por eso `identificador` = `urlAccess`, y `extra` guarda `id_senapred` y `version_anterior`.
- **Paginación:** DynamoDB corta cada página a ~1 MB leído **antes** del filtro, así que puede llegar una página vacía con `nextToken`. Se sigue hasta `max_paginas` (10); una paginación cortada no cuenta ausencias.
- **Mapeo:**
  - `tipo` según `variableInformate.nombre` (o `metaData.nombreVariable`) y el título: incendio → `INCENDIO`; inundaciones/anegamientos, nevazón y títulos meteorológicos (lluvia, viento, temporal, calor...) → `METEOROLOGICA`; tsunami → `TSUNAMI`; evacuación → `EVACUACION`; el resto (Sismo, Deslizamientos, Otros, accidentes) → `EMERGENCIA`. El nombre crudo queda en `extra["tipo_evento"]`.
  - `nivel` = `None`.
  - `estado`: `VIGENTE` en la primera versión, `ACTUALIZACION` en las siguientes, `CANCELADA` si el título dice "cierre de evento" (`motivo_baja = "cierre"`) o si un evento seguido falta en 2 consultas completas seguidas dentro de la ventana (`motivo_baja = "ausente"`). Lo que sale de la ventana se olvida sin cancelar.
  - `areas`: regiones y comunas por nombre desde `metaData` (texto separado por comas) o, si faltan, desde el título sin paréntesis ("comuna de Colina").
  - `url` = `https://senapred.cl/evento/{urlAccess}`; `emitida` = `fechaHora` (hora de Chile con desfase y fracción rara, `...25.2525-03:00`) en UTC.
- Ventana: 7 días. Intervalo: 300 s (mínimo 60 s).

### 2.6 Otros

- **Otras redes sociales** (X, canal de WhatsApp): no hay acceso legible por máquina sin las API (de pago o restringidas) de cada plataforma. No se usan.
- **ArcGIS:** no se encontró ningún servicio REST público de SENAPRED con alertas vigentes. **Incierto:** podría existir en visores no indexados.

## 3. DMC: Dirección Meteorológica de Chile

**Verificado. Funciona.**

- **URL:** `https://archivos.meteochile.gob.cl/portaldmc/rss/rss.php` (RSS 2.0). Cada ítem enlaza un CAP 1.2 en español (`meteochile_A642_2026_cap.xml`) con polígonos por zona. Está registrado en WMO Alert Hub como `cl-meteo-es`, `operating`.
- **Contenido:** avisos, alertas y alarmas meteorológicas (viento, precipitación, altas temperaturas...), incluidas las actualizaciones (`msgType=Update`). El 22-nov-2026 había 13 ítems.
- **Mapeo:**
  - `tipo=METEOROLOGICA`, con `extra["categoria"]="meteorologica"`.
  - `nivel` sale de la categoría del RSS: `aviso` < `alerta` < `alarma`.
  - La región sale de `areaDesc` ("Magallanes: Cordillera Austral Sur").
- **Por qué se incluye:** es el único feed CAP oficial chileno operativo, y los eventos meteorológicos severos suelen anteceder alertas de SENAPRED.
- **Latencia:** se publica al emitirse cada aviso (horas o días antes del fenómeno). Basta consultar cada 10 minutos.
- **Uso:** el RSS declara `<copyright>public domain</copyright>`. Se atribuye como *"Dirección Meteorológica de Chile"*.

## 4. SHOA / SNAM (Sistema Nacional de Alarma de Maremotos)

**Verificado el 23-nov-2026 desde una conexión en Chile. Funciona solo desde Chile.**

- **Bloqueo geográfico:** el `403 Forbidden` del 22-nov se debía a que la consulta venía desde fuera de Chile. Desde Chile, `https://www.snamchile.cl/` responde normalmente y su `robots.txt` es `User-agent: * / Allow: /`. Fuera de Chile la fuente lanza `FuenteNoDisponible` con el mensaje "snamchile.cl ... solo responde desde Chile".
- **Incierto: filtro por tipo de cliente.** El mismo 23-nov (18:02 UTC), desde otra IP chilena, `curl` y `urllib` recibieron `403` del balanceador AWS (`awselb/2.0`), incluso para `robots.txt`. Puede que el balanceador filtre también clientes automatizados o ciertos rangos de IP. **No se intentó eludirlo** (por ejemplo simulando un navegador). Si pasa, la fuente queda no disponible y `ptwc` sigue como respaldo.
- **No se usa `www.shoa.cl`**, porque su `robots.txt` prohíbe todo.
- **Portada** `https://www.snamchile.cl/`: tabla HTML generada en el servidor con los últimos eventos (sismos de magnitud 5 o más). Una fila por evento, la más reciente primero y en negrita. Columnas:
  - "Fecha Hora Chile Continental Evento": `dd-mm-AAAA HH:MM`, hora de Chile continental. Se convierte a UTC con `zoneinfo` (`America/Santiago`).
  - "Referencia Geográfica".
  - "Fecha Hora Boletín": la hora del último boletín.
  - "Estado", p. ej. "INFORMATIVO PARA LAS COSTAS DE CHILE". Puede traer una línea por zona.
  - "Ver Boletín": un enlace por boletín, `onclick='modalBol(3540, "...")'`. El número es el id del boletín y el texto del enlace es su número dentro del evento.
  - "Mapa": `onclick="modalMapa(lat, lon, 'referencia', magnitud, 'fecha', 'fuente')"`.
- **Detalle** `https://www.snamchile.cl/boletin.php?idBol=<id>`: HTML breve con el estado, `BOLETIN: 001`, el evento, la magnitud, la evaluación (p. ej. "LAS CARACTERISTICAS DEL SISMO NO REUNEN LAS CONDICIONES NECESARIAS PARA GENERAR UN TSUNAMI EN LAS COSTAS DE CHILE"), la hora local y UTC, la fuente sísmica y lat/lon en grados y minutos.
- **Mapeo (`FuenteShoa`):**
  - `tipo=TSUNAMI`, `extra["autoridad"]="SHOA"`.
  - `identificador` = `snam-<id del primer boletín del evento>`, estable durante todo el evento. Cada boletín nuevo actualiza la misma alerta en el almacén.
  - `nivel` sale del texto de estado. Si hay varias zonas, gana el nivel más alto:

    | Estado SNAM | `nivel` | `estado` | `extra["amenaza"]` |
    |---|---|---|---|
    | Informativo | `informativo` | `VIGENTE` (`ACTUALIZACION` desde el boletín 2) | `False` |
    | Precaución | `precaucion` | igual | `True` |
    | Alerta | `alerta` | igual | `True` |
    | Alarma | `alarma` | igual | `True` |
    | Cancelación | `cancelacion` | `CANCELADA` | `False` |

    Una cancelación parcial ("se cancela la alarma y se mantiene precaución...") queda con el nivel que se mantiene, no como cancelada.
  - `areas`: el epicentro como círculo de radio 0 (`(lat, lng, 0.0)`) con la referencia geográfica como descripción. El SNAM no publica la zona afectada como geometría; `extra["estados_zona"]` lleva las líneas del estado.
  - `extra`: `magnitud`, `epicentro`, `referencia`, `fuente_sismica`, `hora_evento` (UTC), `numero_boletin`, `boletin_id`, `boletines` (ids) y `evaluacion`.
  - `descripcion` es el texto de la evaluación y `url` es el detalle del último boletín.
  - `emitida` es la hora del último boletín. `vigente_hasta` = último boletín + `vigencia` (24 h), porque el estado Informativo no tiene boletín de cierre.
- **Carga sobre el sitio:**
  - La portada se pide cada 60 s.
  - El detalle (`boletin.php`) se pide **una sola vez por boletín**, solo para el último boletín de cada evento dentro de `ventana` (24 h por omisión), con un tope de `max_detalles=3` por consulta.
  - Se guarda en caché en memoria. Si falla, se reintenta en la consulta siguiente.
- **Robustez:** el parser es `html.parser` de la biblioteca estándar más expresiones regulares, y tolera el HTML mal cerrado del sitio. Las columnas se ubican por el texto de la cabecera, con el orden conocido como respaldo. Si la tabla no aparece, o si trae filas y ninguna se puede leer, se lanza `FuenteNoDisponible` ("¿cambió el sitio?"), nunca otra excepción. Un detalle ilegible solo deja la alerta sin evaluación.
- **Incierto:**
  - El formato de los estados de amenaza real (Precaución, Alerta, Alarma, Cancelación, por zona) se probó con una portada **sintética**: en la muestra real solo hay "Informativo".
  - El sitio no publica términos de uso: se consulta con moderación y se cita al SHOA.
  - Raspar HTML es frágil. Hay que mantener `ptwc` como respaldo y pedir al SHOA un canal legible por máquina (ver la solicitud al final).

---

## 5. DGA: alertas de crecida (`dga`)

**Verificado el 29-nov-2026.** Fuente `dga` (`sismos_cl/fuentes/dga.py`).

- Capa ArcGIS pública (solo GET, sin clave):
  `https://rest-sit.mop.gob.cl/arcgis/rest/services/DGA/ALERTAS/MapServer/0/query`.
- ~1034 estaciones fluviométricas. Nivel en `mod_indale`: 0 sin alerta, 1
  **Azul**, 2 **Amarilla**, 3 **Roja**; `mod_valor` es la medición y
  `mod_alerta` el umbral. Solo se emiten las estaciones con nivel ≥ 1.
- Los nombres de campo vienen con prefijo (`SITMOP_PROD.SDE.V_DGA_GIS_ALERTAS.mod_*`,
  `...TG_RED_HIDROMETEO.*`); la fuente compara por el sufijo tras el último
  punto, así resiste un cambio de prefijo.
- Hay dos lecturas por estación: se deduplica por `CODBNA` quedándose con la
  más reciente. `identificador = dga-<CODBNA>`.
- **Paginación**: el servidor ignora `resultOffset`/`resultRecordCount` y no
  admite `orderBy`, así que se piden los `OBJECTID` (`returnIdsOnly=true`) y se
  consultan por ventanas de rango `OBJECTID>=a AND OBJECTID<=b` de ≤1000. Con
  offset se perderían ~24 filas de las 1024.
- **Horas**: `mod_fechra` (epoch ms) se trata como hora de Chile guardada como
  UTC, igual que CONAF (`local_a_utc`). **Sin confirmar** por la DGA; hay un
  comentario en el código.
- `tipo = meteorologica`, `estado = vigente` (el feed no cancela: cuando el río
  normaliza, la estación desaparece y el almacén la cancela por ausencia, como
  CONAF). `areas` = círculo de 5 km en el punto más comuna/región resueltas con
  `division.comuna_de`. Al momento de la prueba: 17 alertas.
- Sin términos de uso publicados. Se cita «DGA - Dirección General de Aguas,
  Ministerio de Obras Públicas». `mod_valor` sin unidad declarada (probablemente
  metros): la descripción muestra el número sin afirmar la unidad.

## 6. DIRECTEMAR: avisos meteorológicos marinos (`directemar`)

**Verificado el 29-nov-2026.** Fuente `directemar`
(`sismos_cl/fuentes/directemar.py`). Servicio Meteorológico de la Armada.

- Tres archivos de texto (codificación latin-1), ámbito nacional:
  `http://web.directemar.cl/met/jturno/avisos/{especial,maltiempo,temporal}.txt`
  (Aviso Especial de Condiciones Meteorológicas, de Mal Tiempo y de Temporal).
- Secciones fijas `A.-`/`B.-`/`C.-`. Se extrae el titular y, de la frase
  «VÁLIDO DESDE … HORA LOCAL (… UTC) HASTA …», la vigencia. Las fechas no
  traen año: se toma del reloj con corrección de ±1 año en el cambio de
  diciembre a enero (`shortcut:` en el código).
- Sin aviso: «SIN AVISOS VIGENTES / NO CURRENT WARNINGS» (se detecta con
  tolerancia a errores de tipeo como «VIGENTEGS», BOM y mayúsculas) → no emite.
- `identificador = directemar-<tipo>` (el archivo), para que el boletín nuevo
  reemplace al anterior en el almacén. El número de boletín y un hash del texto
  van en `extra`. `tipo = meteorologica`.
- Ciclo de vida mínimo en memoria por archivo: `vigente` mientras hay aviso;
  cuando un archivo que estaba activo muestra el centinela, se emite
  `cancelada`. Un fallo de red no cancela. Si fallan los tres archivos:
  `FuenteNoDisponible`; si falla uno, se omite y siguen los otros.
- **Áreas**: los avisos nombran zonas marítimas («ARCHIPIÉLAGO JUAN FERNÁNDEZ»,
  «GOLFO DE PENAS»), no comunas: la zona va en `Area.descripcion` y la
  relevancia por punto **no** las cruza (son mar afuera).
- `robots.txt` permite el acceso. Se cita «Servicio Meteorológico de la Armada
  de Chile / DIRECTEMAR». El archivo `marejadas.txt` por centro zonal está
  abandonado; las marejadas van por la página HTML (ver CATALOGO_ALERTAS.md §3).

## 7. MMA airechile: episodios de calidad del aire (`airechile`)

**Verificado el 29-nov-2026.** Fuente `airechile`
(`sismos_cl/fuentes/airechile.py`). Ministerio del Medio Ambiente, Gestión de
Episodios Críticos.

- `GET https://airechile.mma.gob.cl/api/v1/comunas` (JSON, sin clave). Un
  objeto `data` con `fecha` ("22 de junio, 2021") y `comunas[]` con `comuna`,
  `condicion`, `extra`, `url`.
- `condicion`: "", `bueno`, `regular`, `alerta`, `preemergencia`, `emergencia`.
  **Solo se emiten los episodios ≥ `alerta`**; "bueno"/"regular"/vacío son aire
  normal, no advertencia. Fuera de temporada (abril a septiembre) devuelve todo
  vacío: 0 alertas, no es error.
- `identificador = airechile-<comuna>-<AAAA-MM-DD>`: son declaraciones diarias,
  así que un día nuevo es una alerta nueva (el día anterior se cancela por
  ausencia). `tipo = meteorologica`, `nivel = condicion`.
- `emitida` = `data.fecha` (meses en español) a las 00:00 de Chile en UTC.
- `areas`: la zona es un nombre (sin coordenadas). Se resuelve la región con
  `regiones_en` y, si no, con `geometria_comuna(comuna).region`; las etiquetas
  raras ("Valle Central") quedan sin región, con el nombre crudo en `comunas` y
  `extra.zona`. Así la relevancia por comuna/región funciona.
- Citar «Ministerio del Medio Ambiente - Gestión de Episodios Críticos».

## 8. SEC: cortes de energía (`sec`)

**Verificado el 29-nov-2026.** Fuente `sec` (`sismos_cl/fuentes/sec.py`).
Superintendencia de Electricidad y Combustibles, «Interrupciones en Línea».

- API de la web pública (POST, `apps.sec.cl/INTONLINEv1/ClientesAfectados`):
  `Get` (serie horaria nacional de 7 días), `GetPorFecha` (clientes por
  región/comuna de una hora) y `GetClientesNacional` (total país, para %).
- Flujo: se toma la última hora con datos de `Get` (nunca una hora futura, con
  tolerancia de reloj), se piden sus comunas con `GetPorFecha`, se suman por
  región.
- **Es una alerta agregada por umbral**: una alerta `vigente` por **región**
  cuyo total de clientes sin suministro supera `min_clientes_region` (20 000 por
  omisión, configurable). No una por corte ni por comuna. `nivel` = `mayor`
  (≥ 50 000) o `menor`. `tipo = emergencia`.
- `identificador = sec-<region>`: estable; la alerta se actualiza mientras el
  corte crece o baja y se cancela por ausencia cuando la región baja del umbral.
- `emitida` = la hora del dato (Chile) en UTC. `areas`: región + comunas
  afectadas (por nombre; ordenadas por clientes). `extra` trae el detalle por
  comuna, el total nacional y el porcentaje.
- Hoy ninguna región llegó al umbral (máximo Metropolitana, 14 362): 0 alertas,
  correcto. Citar «SEC - Superintendencia de Electricidad y Combustibles». Sin
  términos de uso publicados; API no documentada.

---

## Pruebas

- `tests/test_fuentes_alertas.py` y `tests/test_fuentes_alertas_bordes.py`: 50 pruebas, sin red, con un cliente HTTP falso que también simula respuestas 304, cortes de red y secuencias de respuestas.
- `tests/test_senapred_eventos.py`: eventos de SENAPRED con una muestra real recortada (`senapred_web_eventos.json`, 28-nov-2026) y un Cognito/AppSync falso: mapeo, tipos, versiones, página vacía con `nextToken`, cancelación por ausencia, ventana y errores GraphQL.
- `tests/test_dga.py`: crecidas de la DGA con una muestra real recortada
  (`dga_alertas.json`): desprefijado de campos, deduplicación por `CODBNA`,
  mapeo de niveles, salto del nivel 0, área con comuna/región, paginación por
  rangos de `OBJECTID` y estructura inválida → `FuenteNoDisponible`.
- `tests/test_directemar.py`: avisos marinos con fixtures latin-1: titular y
  vigencia, centinela «sin avisos» (con la variante mal escrita y BOM),
  cancelación al limpiarse, decodificación de acentos, un archivo caído sin
  tumbar a los otros, y todos caídos → `FuenteNoDisponible`.
- `tests/test_airechile.py`: episodios de calidad del aire con una muestra de
  invierno: umbral (solo ≥ alerta), mapeo de nivel, fecha en español a UTC,
  resolución de región por nombre, etiqueta sin región, y JSON inválido →
  `FuenteNoDisponible`.
- `tests/test_sec.py`: cortes de la SEC con muestras reales (POST): suma por
  región, umbral, elección de la última hora con datos, hora local a UTC,
  `identificador` por región y POST no-200 → `FuenteNoDisponible`.
- `tests/test_fuentes_alertas_chile.py`: SHOA/SNAM y Telegram de SENAPRED. Cubre el parseo de la portada y del detalle, el mapeo de niveles, la caché de detalles, el 403, el HTML cambiado o sin tabla, el filtro de posts educativos, los hashtags de comunas, la cancelación y el ciclo de vida en el almacén.
- Los casos borde cubren:
  - XML con DTD tras relleno o en UTF-16, y XML demasiado grande.
  - Fechas RFC 822 con `-0000`.
  - CAP con varios `<info>`.
  - CAP caídos y recuperados aunque el feed responda 304.
  - Rebaja de nivel en SENAPRED y topónimos que no son regiones.
- **Seguridad XML:** todo XML pasa primero por expat con manejadores que rechazan cualquier DOCTYPE o declaración de entidad, en cualquier posición y codificación. El límite es de 5 MB.
- Muestras en `tests/fixtures/alertas/`:
  - Reales y públicas: PTWC (WECA42 info, WEPA42 de Chile 2026-05-25, WEPA40 de amenaza 1 y 3 de 2026-07-17, final sin `<info>` de 2024-01-01, JSON de zonas, boletín final), el RSS y un CAP del Alert Hub de SENAPRED (con los correos personales anonimizados), y el RSS y un CAP de la DMC.
  - Las firmas XML se quitaron y la DMC quedó con un solo polígono.
  - Reales del 23-nov-2026: `snam_portada.html` (recortada a la tabla), `snam_boletin_3540.html` y `telegram_senapred.html` (solo los mensajes, sin SVG).
  - `senapred_cap_sintetico_*.xml`, `snam_portada_sintetica.html` y `telegram_senapred_sintetico.html` son **sintéticos**, y lo dicen.
- `scripts/probar_fuentes.py`: consulta real única a cada fuente e imprime un resumen. **No se ejecuta en CI.** Uso: `python scripts/probar_fuentes.py [ptwc|senapred|senapred_telegram|dmc|shoa]`. Resultado del 22-nov-2026:
  - PTWC: 1 boletín (WECA42, Caribe).
  - SENAPRED: 0.
  - DMC: 5 avisos.
  - SHOA: no disponible (desde fuera de Chile; el 23-nov, desde Chile, la portada respondió).

## Solicitudes de autorización sugeridas

### A SENAPRED

> **Asunto:** Consulta sobre canal público de datos de alertas (CAP)
>
> Estimados:
>
> Desarrollo una biblioteca de software libre (licencia MIT) que reúne
> información pública de sismos y alertas para Chile, con el fin de ayudar a
> que más personas y organizaciones reciban a tiempo los avisos oficiales,
> siempre remitiendo a SENAPRED como fuente.
>
> Hemos visto que SENAPRED está registrado en el WMO Alert Hub
> (`cl-senapred-es`), pero el feed CAP aún no publica alertas. Quisiera
> consultar:
>
> 1. Si existe o se proyecta un feed CAP (Common Alerting Protocol) público
>    con las alertas vigentes (Roja, Amarilla, Temprana Preventiva) y las
>    evacuaciones.
> 2. En caso contrario, si es posible obtener autorización para consultar
>    de forma automatizada y moderada (una petición cada 1–2 minutos) los
>    datos que publica el sitio senapred.cl/alertas, y bajo qué condiciones
>    de uso y atribución.
>
> Agradezco de antemano su respuesta y quedo disponible para cualquier
> aclaración.
>
> Saludos cordiales,
> [Nombre]
> [Contacto]

### Al SHOA

> **Asunto:** Consulta sobre acceso automatizado a boletines del SNAM
>
> Estimados:
>
> Desarrollo una biblioteca de software libre (licencia MIT) que reúne
> información pública de sismos y tsunamis para Chile y remite siempre a los
> boletines oficiales del SHOA.
>
> Quisiera consultar si el SNAM dispone, o podría disponer, de un canal
> legible por máquina (por ejemplo CAP, RSS o JSON) con el estado de amenaza
> de tsunami vigente por zona (Informativo, Precaución, Alerta, Alarma,
> Cancelación). También quisiera saber si existe autorización para
> consultarlo de forma automatizada y moderada. Actualmente la
> biblioteca lee la tabla pública de boletines de www.snamchile.cl (una
> consulta por minuto), que solo responde desde Chile.
>
> Agradezco su tiempo y quedo atento a sus indicaciones sobre condiciones de
> uso y atribución.
>
> Saludos cordiales,
> [Nombre]
> [Contacto]
