# Fuentes de datos sísmicos para Chile: velocidad, precisión y licencias

Investigación del 22-11-2026. Objetivo: detectar sismos en Chile **lo antes posible** y con **buena
precisión**, para notificar a operadores corporativos, en una biblioteca MIT que será pública.

Convención de evidencia usada en todo el documento:

- **[MEDIDO]**: lo medimos nosotros el 21–22-11-2026 con consultas GET de solo lectura.
- **[DOCUMENTADO]**: lo dice el proveedor en su documentación oficial (con enlace).
- **[INCIERTO]**: inferencia razonable que no pudimos confirmar.

---

## 0. Resumen ejecutivo

| Fuente | Tipo | Latencia típica para Chile | Magnitud | Cobertura Chile | Licencia | Uso |
|---|---|---|---|---|---|---|
| EMSC websocket (`wss://www.seismicportal.eu/standing_order/websocket`) | **push** | ≈ CSN − 45 s (mediana 6,8 min) [MEDIDO] | la de CSN (MLv) mientras CSN es autor; luego EMSC/GFZ (mb, Mw) | M≳2,5 (republica casi todo CSN) | CC BY 4.0 [DOCUMENTADO] | **primer aviso** |
| CSN `sismologia.cl` (HTML estático en S3/CloudFront) | pull | mediana ≈ 6–7 min, mín. ≈ 4 min, colas de 20–250 min [MEDIDO] | MLv revisado por analista; Mw en eventos grandes | completa, autoridad oficial | uso libre solo académico/divulgación; otros fines requieren permiso escrito [DOCUMENTADO] | **confirmación oficial** |
| GFZ GEOFON (FDSN + RSS/GeoJSON) | pull (1/min) | el evento se crea internamente a ~1,3 min; publicación pública ver §5 | mb/Mw automáticos, luego manuales | M≳4 | CC BY 4.0 [DOCUMENTADO] | respaldo M4+ independiente de CSN |
| USGS summary feeds / FDSN | pull (1/min) | mediana ≥ 20–30 min, a veces horas [MEDIDO, cota superior] | mb, Mww | M≳4 (M<5 sin garantía de rápido) | dominio público | respaldo, `tsunami` flag, PAGER |
| NOAA PTWC (`tsunami.gov` Atom/CAP) | pull | boletín típico 5–15 min tras sismo grande [DOCUMENTADO/INCIERTO] | preliminar del PTWC | Pacífico, incluye Chile | dominio público (gobierno EE.UU.) | señal de tsunami (no oficial para Chile) |
| ShakeAlert | — | — | — | **no cubre Chile** | licencia restrictiva | **no usar** |
| sismoschile.cl | pull | ≥ CSN (es espejo de CSN) | la de CSN | igual a CSN | sin licencia de datos; API no documentada | **no usar** |
| Raspberry Shake | — | datos ≥ 30 min de retraso por FDSN | sin catálogo propio usable | escasa | prohibida la redistribución | **no usar** |

**Recomendación corta:** EMSC websocket como primer aviso marcado *PRELIMINAR*, CSN como
confirmación con la magnitud oficial chilena, GFZ y USGS como respaldo independiente y para
eventos grandes; PTWC/SHOA para tsunami. Detalle en §7.

---

## 1. CSN – Centro Sismológico Nacional (sismologia.cl)

### 1.1 Qué hay publicado (endpoints máquina-legibles)

El sitio `www.sismologia.cl` es **HTML estático servido desde Amazon S3 detrás de CloudFront**
(cabeceras `Server: AmazonS3`, `X-Cache`, POP `SCL51`), con CSP `script-src 'self'`. No hay API JSON:
el JavaScript del propio sitio (`/js/lib.js`) solo construye la URL del catálogo del día y hace un
`HEAD` para ver si existe [MEDIDO].

| URL | Contenido | Notas |
|---|---|---|
| `https://www.sismologia.cl/index.html` | "Últimos sismos": 15 últimos, hora **local**, lugar, profundidad, magnitud | Se regenera con cada sismo; `Last-Modified` y `ETag` útiles |
| `https://www.sismologia.cl/sismicidad/catalogo/AAAA/MM/AAAAMMDD.html` | Catálogo del día UTC: hora local y UTC, lat/lon, prof., magnitud, enlace al informe | 403 hasta el primer sismo del día; lo que usa hoy `csn.py` |
| `https://www.sismologia.cl/sismicidad/informes/AAAA/MM/<id>.html` | Informe de un sismo: hora UTC, lat/lon, prof., **magnitud con tipo** (`MLv`, `Mw`), "Informe preparado por: Oficina de Análisis" | id numérico creciente; `Last-Modified` permite medir latencia |
| `https://www.sismologia.cl/sismicidad/sismos-por-dia.html` | Página fallback | estática (2025) |
| `/robots.txt`, `/sitemap.xml`, `/fdsnws/...` | **403 AccessDenied** (no existen en el bucket) | [MEDIDO] |
| `https://evtdb.csn.uchile.cl/` y `/feed` (RSS) | Base de registros de **aceleración** de eventos significativos (M≳4), con descarga de trazas | El RSS publica eventos con semanas o años de retraso (ej. sismo de 2024 publicado 2026-11-02). No sirve para detección |
| `https://shakemaps.csn.uchile.cl/` | Atlas de ShakeMaps (`/maps/<id>`) | Solo eventos relevantes, minutos-horas después |
| `https://www.csn.uchile.cl/focalmechanism/` | Tensores de momento (W-phase) | Minutos-horas; útil para Mw definitiva |
| `https://eew.csn.uchile.cl/` y `https://owl.csn.uchile.cl/` | Servidores **SeisComP FDSNWS 1.2.6** (`Server: SeisComP-FDSNWS/1.2.4`, CORS `*`) con `station`, `dataselect`, `availability`, monitor SeedLink | **`fdsnws/event/1/query` responde 204 (vacío) para cualquier ventana**; el enlace "Eventos sísmicos (event)" está comentado en el HTML. Es decir: CSN tiene SeisComP, pero **no expone su catálogo de eventos ni soluciones automáticas** [MEDIDO] |
| `https://owl.csn.uchile.cl/visu/api/catalog/csn/meta` (+ `/events`, `/event/<id>`) | API JSON interna del "visualizador de sismicidad" (catálogo desde 2014, ~100 000 eventos) | Se reconstruye **≈ cada hora** (`source_mtime_utc` 19:00, `built_at_utc` 19:05, último evento 18:23 al consultar a las 20:10). No documentada, no apta para detección |

No existe FDSN de eventos público, ni QuakeML, ni GeoJSON, ni RSS de sismos recientes en CSN.
Los datos de forma de onda (red `C1`, DOI 10.7914/SN/C1) se distribuyen por IRIS/EarthScope y por
los FDSNWS de arriba, pero eso exigiría correr detección propia (SeisComP) — fuera del alcance.

### 1.2 Latencia medida

Método: para cada informe enlazado en el catálogo del 21 y 22-11-2026 se comparó la hora de origen
(UTC) con la cabecera `Last-Modified` del informe en S3 [MEDIDO]. `Last-Modified` es la **última**
escritura, así que es una **cota superior** de la primera publicación (si el CSN reescribe el
informe al revisar la magnitud, el valor sube).

- 67 sismos (M2,5–5,0). Mínimo **3,8 min**, p25 5,4, mediana **7,1 min**, p75 11,4, p90 20,6 min.
- Colas largas reales: 17–27 min frecuentes; casos de 44, 57, 60, 82 y 250 min.
  Los mismos retrasos aparecen en EMSC (ver §4.3), así que **son retrasos de publicación del CSN**
  (cola de análisis), no del CDN.
- Sismos M≥4 del 21–22-11: 7,4 / 7,6 / 7,1 / 8,9 / 17,5 / 17,9 / 18,3 min.
- La página portada y el catálogo del día se actualizan a los pocos segundos del informe
  (ej. informe 19:52:21, catálogo 19:52:37, portada 19:52:44). CloudFront cachea ~30 s (`Age: 27`).

Esto confirma la latencia de 4–5 min observada en `services/sismos/csn.py` como el **mejor caso**;
la mediana real es ~7 min.

### 1.3 ¿Publica el CSN soluciones automáticas más rápidas?

**No de forma pública y máquina-legible** [MEDIDO + DOCUMENTADO]:

- Todos los informes dicen "Informe preparado por: Oficina de Análisis" y la propia CSN describe
  su catálogo como "preparado por los sismólogos del CSN": lo publicado ya es revisado por un analista.
- El servidor SeisComP que sí tiene soluciones automáticas no expone el servicio `event`.
- Por protocolo (2020, CSN–SHOA–SENAPRED) el CSN informa a SHOA y SENAPRED los sismos M>3,7 en
  ~5 minutos; ese canal es institucional, no público.
- La magnitud del primer informe a veces se corrige (prensa: 4,6→4,8; 5,4→5,3). Para eventos
  grandes la MLv satura y el CSN publica luego Mw/Mww (ej. 21-11 19:03, 4,9 **Mw**, a 18 min).

### 1.4 Términos de uso

Página "Uso de datos" (`https://www.sismologia.cl/accesos/uso-de-datos.html`) [DOCUMENTADO]:

> Se autoriza el uso, reproducción, divulgación o distribución de estos datos y material gráfico con
> **fines académicos y de divulgación** siempre que se cite la fuente [...] **Centro Sismológico
> Nacional de la Universidad de Chile**. El uso de los datos y material gráfico para **cualquier otro
> fin deberá contar con la aprobación expresa, y por escrito, del CSN**.

La "Política de datos" (`https://www.csn.uchile.cl/centro-sismologico-nacional/politica-datos/`, 2019)
dice que los datos "son de uso público" y pide atribución explícita, pero no fija licencia.

Verificación del texto (22-11-2026, `https://www.sismologia.cl/accesos/uso-de-datos.html`,
`Last-Modified` 23-10-2025) [MEDIDO]. La frase completa sigue así: "El uso de los datos y material
gráfico para cualquier otro fin deberá contar con la aprobación expresa, y por escrito, del CSN, **de lo
contrario constituye una violación de la propiedad intelectual y está estrictamente prohibida**, de
acuerdo con la política de datos institucional." Antes dice que "la interpretación y uso de los mismos
corresponderá exclusivamente a quien los realiza".

Matiz importante: la página **no menciona el acceso automatizado, los robots ni el scraping** (no hay
`robots.txt`: responde 403). La restricción depende del **fin** y no de la forma de acceso: el uso es
libre solo con fines académicos y de divulgación, y cualquier otro fin (incluido el corporativo) exige
aprobación expresa y por escrito.

Consecuencias:

- **Biblioteca pública MIT:** un cliente que *consulta* sismologia.cl no redistribuye datos, y la
  licencia MIT cubre solo nuestro código, no los datos del CSN. Es compatible si se cumplen tres
  condiciones:
  - **(a)** El repositorio no empaqueta datos del CSN, salvo fixtures mínimos con atribución. Es
    preferible usar HTML sintético con la misma estructura.
  - **(b)** El README y el módulo CSN avisan que el uso no académico requiere autorización escrita del
    CSN. Esa autorización la obtiene **cada operador del servicio**, no la biblioteca.
  - **(c)** La fuente CSN se puede desactivar por configuración para quien no tenga permiso, de modo
    que queden EMSC, GFZ y USGS (con licencias abiertas).
- **Uso corporativo (notificar a operadores de una empresa):** no es académico ni de divulgación, y sin
  autorización escrita el CSN lo considera una violación de su propiedad intelectual. `csn.py` dice que
  el uso "está autorizado por el CSN": **hay que tener y archivar esa autorización por escrito** (correo
  o carta) con su alcance (uso interno, consultas automáticas, frecuencia). Si no existe, hay que
  pedirla con el borrador de abajo.
- **Datos del CSN que llegan por EMSC (`auth=CSN`):** EMSC los distribuye bajo CC BY 4.0, pero el
  origen es el CSN. Lo prudente es que la autorización del CSN cubra también ese uso y citar a ambos.
- Atribución obligatoria en toda salida: "Centro Sismológico Nacional, Universidad de Chile".

#### Borrador de correo para pedir autorización al CSN

Contacto: el formulario `https://www.csn.uchile.cl/contacto/publico-general`, o el correo institucional
que indique el CSN. Hay que completar los corchetes.

> **Asunto:** Solicitud de autorización para usar datos del catálogo sísmico (uso no académico)
>
> Estimado equipo del Centro Sismológico Nacional:
>
> Les escribo en nombre de [empresa], del rubro [rubro], con operaciones en [regiones]. Según la página
> "Uso de datos" de sismologia.cl, el uso con fines distintos de los académicos y de divulgación
> requiere aprobación expresa y por escrito del CSN, y por eso les pedimos esa autorización.
>
> **Uso previsto:** un servicio interno que lee el catálogo público de sismologia.cl (la portada y el
> catálogo diario) para avisar a nuestros operadores cuando hay un sismo cerca de nuestras
> instalaciones, para que revisen a las personas y la infraestructura. No vendemos esta información
> ni la publicamos fuera de la empresa. Cada aviso cita "Centro Sismológico Nacional, Universidad de
> Chile" y enlaza al informe del CSN.
>
> **Acceso técnico:** consultas automáticas HTTP GET condicionales (ETag), a lo más una cada 30 a 60
> segundos, con un User-Agent identificable. No descargamos formas de onda ni hacemos consultas
> masivas.
>
> **Software:** el cliente es parte de una biblioteca de código abierto (licencia MIT) que no incluye
> datos del CSN. Su documentación indicará que todo uso no académico requiere la autorización de
> ustedes.
>
> ¿Podrían confirmarnos si autorizan este uso y si tiene condiciones (frecuencia de consulta, texto de
> la cita, vigencia)? También nos sería útil saber si existe un canal más adecuado para recibir los
> datos, por ejemplo un servicio FDSN o un feed. Si hace falta, con gusto firmamos un convenio.
>
> Atentamente,
> [nombre], [cargo], [empresa], [teléfono], [correo]
- Por cortesía y estabilidad: un GET condicional (`If-None-Match`) cada 30–60 s es razonable;
  el sitio es S3+CloudFront y no publica límites.

### 1.5 Estabilidad

Formato HTML estable desde hace años pero sin contrato; `csn.py` ya falla con `FormatoCambiado`.
Riesgo: cambios de diseño (el sitio se rediseñó en 2025). Pull obligatorio.

---

## 2. sismoschile.cl

- **Qué es:** sitio informativo independiente, sin fines de lucro, de una persona (ingeniero civil
  informático); "no es sismólogo ni organismo técnico" (aviso legal y metodología del sitio).
- **Datos:** catálogo público del CSN como fuente principal y FDSN del USGS como complemento
  ("si el CSN y el USGS publican el mismo evento, se usa el registro del CSN").
- **API:** `https://sismoschile.cl/api/sismos` (JSON, `Cache-Control: max-age=30`, detrás de
  Cloudflare) usada por su propio JS; también `/api/pulso` y `/api/reporte` (reportes de
  percepción). **No documentada**, sin términos de uso de datos ni SLA [MEDIDO].
- **Latencia:** por construcción ≥ CSN (consulta "en vivo al CSN" + caché 30 s). El JSON incluye
  `csn_consultado` y campos útiles ya normalizados (`lat`, `lon`, `informe_url`), pero nada que el
  CSN no publique.
- **Términos:** su aviso legal reserva la propiedad del código y textos al autor y dice que **no debe
  usarse como sistema de alerta**. Redistribuye datos del CSN, cuya licencia restringe el uso no
  académico.
- **Conclusión:** **no usar**. Añade un intermediario, un punto de falla y ningún ahorro de tiempo.

---

## 3. Alerta temprana (EEW): ShakeAlert y Chile

### 3.1 ShakeAlert (USGS)

- **Cobertura:** solo California, Oregón y Washington [DOCUMENTADO, USGS]. Hay planificación para
  Alaska. No detecta sismos en Sudamérica: sus algoritmos dependen de la red de la costa oeste.
- **Datos:** el feed requiere licencia (Evaluation / Pilot / License to Operate); la licencia de
  evaluación es "for the limited purpose of Licensee's internal evaluation" y prohíbe
  "PUBLICLY RELEASE, DISTRIBUTE, or RESPOND" [DOCUMENTADO].
- **Conclusión:** **inútil para Chile** e incompatible con una biblioteca pública.

### 3.2 ¿Tiene Chile un sistema EEW?

- **SAE (Sistema de Alerta de Emergencias, SENAPRED):** cell broadcast a celulares. Se usa para
  evacuación por tsunami y otras emergencias; no es un EEW sísmico automático en segundos, y no tiene
  un feed público máquina-legible conocido [DOCUMENTADO/INCIERTO].
- **Android Earthquake Alerts (Google):** activo en Chile, complementario al SAE; sin API pública.
- **CSN:** el subdominio `eew.csn.uchile.cl` existe pero solo expone formas de onda y estado de
  estaciones; el servicio `event` está vacío. Proyecto FONDEF IT23I0036 (U. de Chile, IA para
  detección en estaciones del CSN) llegó a TRL 7 con pruebas del CSN por meses; sin producto público.
  Proyectos de alerta de tsunami con IA (U. de Chile, SHOA, SENAPRED) en investigación.
- **ONEMI** (hoy SENAPRED desde 2023) nunca operó un EEW sísmico público.
- **Conclusión:** **no hay EEW chileno consumible**. sismos-cl debe asumir notificación
  *post-evento* (minutos), no alerta antes del sacudimiento.

---

## 4. Fuentes alternativas / más rápidas

### 4.1 EMSC SeismicPortal

- **Push:** `wss://www.seismicportal.eu/standing_order/websocket` (también SockJS en
  `https://www.seismicportal.eu/standing_order`). Envía JSON con `action` (`create` / `update`) y
  `data.properties`: `unid`, `time`, `lat`, `lon`, `depth`, `mag`, `magtype`, `auth`, `flynn_region`,
  `lastupdate`, `source_id` [DOCUMENTADO, `https://www.seismicportal.eu/realtime.html`].
  No hay filtro del lado servidor: llega todo el mundo y se filtra por caja/región en el cliente.
- **Pull:** FDSN `https://www.seismicportal.eu/fdsnws/event/1/query` (`format=json|xml|text`,
  `includeallorigins=true` para ver todas las contribuciones: CSN, GFZ, NEIC, etc.).
- **Para Chile EMSC republica al CSN:** de 39 eventos del 21-11-2026 en la caja de Chile, 31 tenían
  `auth=CSN` (MLv del CSN), 4 EMSC, 3 NSNA, 1 LIM [MEDIDO]. EMSC cubre M≳2,5 como el CSN.
- **Latencia medida (§4.3):** `lastupdate` de EMSC para eventos `auth=CSN` fue **en los 30 de 30
  casos anterior** a la escritura del informe en sismologia.cl, en ~0,7–0,8 min (mediana 6,8 vs
  7,6 min). El CSN envía su solución a EMSC antes de subir su web. Mínimo medido 3,1 min.
- **Precisión:** mientras `auth=CSN`, es exactamente la solución del CSN. Para eventos M4+ EMSC
  después sustituye por su propia solución o la de GFZ (mb/Mw), que puede diferir ±0,3 en magnitud.
  Hay que seguir `update` y mostrar siempre la magnitud del CSN cuando exista.
- **Licencia:** "Datasets and products downloaded from our data services are provided under the
  CC BY 4.0 [...] permits reuse, including commercial use, as long as there is attribution"
  (`https://seismicportal.eu/terms.html`). Atribución: **"Credit: EMSC-CSEM SeismicPortal,
  https://www.seismicportal.eu"**. El sitio y bases de datos como tales no se pueden redistribuir
  en masa. No publican límites; ping del cliente cada 15 s (ejemplo oficial).
- **Ojo:** para eventos `auth=CSN` el dato sigue siendo del CSN; por honestidad, atribuir ambos.

### 4.2 GFZ GEOFON

- **Pull:** FDSN `https://geofon.gfz.de/fdsnws/event/1/query` (text/QuakeML), lista
  `https://geofon.gfz.de/eqinfo/list.php?fmt=geojson|rss` (acepta `latmin/latmax/lonmin/lonmax`,
  `nmax`; RSS con `ttl` 2). GeoJSON trae `status` (`A` automático, `C` confirmado, `M` manual),
  `magType`, `hasMT` [MEDIDO].
- **Publicación:** automática sin revisión si hay ≥ 30 estaciones; con < 25 observaciones, solo tras
  revisión; lista actualizada **una vez por minuto** [DOCUMENTADO, FAQ].
- **Latencia:** el QuakeML trae `creationInfo/creationTime` del evento a **~1,2–1,7 min** del origen
  para 6 eventos chilenos M4–5 [MEDIDO], pero eso es creación interna, no necesariamente publicación;
  la publicación pública para M4–5 en Sudamérica suele ser varios minutos después [INCIERTO, ver §5].
- **Cobertura:** solo M≳4 en Chile; independiente del CSN (usa red global + IPOC/CX).
- **Licencia:** CC BY 4.0; atribución "GEOFON data centre / GFZ Helmholtz Centre for Geosciences".
- **Límites:** "no más de una consulta por minuto"; consultar más seguido provoca bloqueos de IP
  [DOCUMENTADO].

### 4.3 USGS

- **Feeds:** `https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_hour.geojson`,
  `4.5_hour`, `significant_hour`, `2.5_day` (el que usa hoy `usgs.py`). "Updated every minute";
  `Cache-Control: max-age=60` [MEDIDO]. FDSN en `/fdsnws/event/1/query`.
- **Latencia:** USGS documenta ~20 min en promedio fuera de EE.UU. y que para M<5 "may not issue a
  rapid report". Medido sobre 30 sismos M4+ de la caja de Chile (09–21-11-2026): el `updateTime` más
  antiguo de cualquier producto fue mín. **10 min**, p25 **23 min**, mediana **80 min**, con casos de
  horas o días [MEDIDO; cota superior porque `updateTime` es la última versión]. Para Chile, USGS es
  el más lento.
- **Precisión:** mb / Mwr / Mww del NEIC; para M≥6 la Mww es la referencia mundial. Campo `tsunami`
  (1 = el evento está en la región/tamaño en que PTWC/NTWC emiten boletín; **no** es una alerta).
  `alert` de PAGER (verde/amarillo/naranja/rojo) útil para impacto.
- **Licencia:** dominio público (gobierno EE.UU.); atribución recomendada "U.S. Geological Survey".
- **Uso:** respaldo, eventos grandes, PAGER y `tsunami`. Mantener polling de 60 s a un feed resumen.

### 4.4 NOAA PTWC / tsunami

- `https://www.tsunami.gov/events/xml/PHEBAtom.xml` (PTWC Honolulu, Pacífico incluido Chile) y
  `PAAQAtom.xml` (NTWC Alaska); cada entrada enlaza el **CAP 1.2** (`.../PHEBCAP.xml`) y el boletín de
  texto [MEDIDO]. Incluye "Preliminary Magnitude" y categoría (Information / Threat).
- Los boletines del PTWC para Chile salen típicamente en 5–15 min tras un sismo grande; SHOA recibió
  un mensaje PTWC a las 14:45 UTC y emitió su informe a las 14:48 (2-12-2023) [DOCUMENTADO, IOC].
- **Autoridad en Chile = SHOA/SNAM** (no PTWC). SHOA no publica RSS/CAP público conocido; `shoa.cl`
  y `snamchile.cl` respondieron 403 a clientes automáticos [MEDIDO].
- Licencia: dominio público. Polling: 60 s, solo a los Atom (pequeños, con `Last-Modified`).
- Uso: si llega boletín PTWC "Threat" con epicentro en Chile, escalar y remitir a SHOA/SENAPRED.

### 4.5 IRIS / EarthScope

El servicio de eventos `https://service.iris.edu/fdsnws/event/1/query` (y su equivalente en
`service.earthscope.org`) responde **404** [MEDIDO]: IRIS retiró su catálogo de eventos y remite al
USGS (ComCat). EarthScope sirve solo formas de onda (incluida la red C1 del CSN). No mejora la latencia.

### 4.6 Raspberry Shake / redes ciudadanas

FDSN `https://data.raspberryshake.org` (red AM). Los datos se sirven con ≥ 30 min de retraso;
el tiempo real requiere contrato comercial; la licencia **prohíbe redistribuir** los datos.
Pocas estaciones en Chile y sin catálogo de eventos. **No usar.**

---

## 5. Mediciones

### 5.1 CSN vs EMSC por evento (21-11-2026, 34 sismos M2,6–5,0) [MEDIDO]

Para cada informe CSN: `Last-Modified` del informe vs `lastupdate` del evento EMSC con origen a ±3 s.

| Origen UTC | Mag CSN | CSN página (min) | EMSC lastupdate (min) | autor EMSC |
|---|---|---|---|---|
| 00:23:17 | 2.7 MLv | 5.4 | 4.7 | CSN |
| 02:38:36 | 4.0 MLv | 7.4 | 6.7 | CSN |
| 02:52:13 | 3.1 MLv | 4.4 | 3.6 | CSN |
| 02:55:58 | 2.9 MLv | 3.8 | 3.1 | CSN |
| 08:40:11 | 3.9 MLv | 8.9 | 8.1 | CSN |
| 08:54:20 | 3.5 MLv | 4.3 | 3.6 | CSN |
| 10:00:06 | 3.4 MLv | 81.8 | 81.0 | CSN |
| 13:07:23 | 3.4 MLv | 4.9 | 4.8 | CSN |
| 20:41:41 | 2.7 MLv | 57.6 | 56.9 | CSN |
| 01:24:08 | 5.0 MLv | 7.6 | (revisado después por EMSC) | EMSC |
| 19:03:04 | 4.9 Mw | 18.3 | (revisado después por EMSC) | EMSC |

Resumen: 30 pares con `auth=CSN`; EMSC antes que la web del CSN en **30/30**; medianas 7,6 min (web
CSN) vs 6,8 min (EMSC). Ambos valores son cotas superiores.

### 5.2 USGS, 30 sismos M4+ (09–21-11-2026) [MEDIDO, cota superior]

`updateTime` más antiguo entre todos los productos del evento: mín. 10,1 min, p25 23,3, mediana 79,5;
ejemplos: M5.1 Mww 19-11 18:09 → 19,2 min; M4.7 Mwr 21-11 01:24 → 10,1 min; M4.4 mb 16-11 → 4 días.

### 5.3 GFZ, creación interna del evento [MEDIDO]

| Origen UTC | Mag GFZ | creationTime evento |
|---|---|---|
| 21-11 19:03:04 | 5.0 Mw | +1,7 min |
| 21-11 01:24:11 | 4.7 Mw | +1,2 min |
| 20-11 23:37:34 | 4.4 ML | +1,5 min |
| 20-11 22:32:14 | 4.2 Mw | +1,3 min |
| 20-11 02:57:18 | 4.8 Mw | +1,3 min |
| 19-11 18:09:49 | 5.1 Mw | +1,3 min |

### 5.4 Monitor en vivo (22-11-2026, ventana de 55 min) [MEDIDO]

Un script propio corrió de 20:09 a 21:04 UTC con el websocket de EMSC (push), la portada del CSN
cada 30 s, el feed `all_hour` de USGS cada 60 s y el FDSN de GFZ cada 60 s, todo filtrado a la caja
de Chile. En esa ventana hubo **un solo sismo nuevo**:

| Origen UTC | Mag | EMSC websocket (`create`, `auth=CSN`) | Portada CSN (poll 30 s) | USGS | GFZ |
|---|---|---|---|---|---|
| 20:51:48 | 3.0 ML (CSN) | **+5,65 min** (`lastupdate` 20:57:25,8; recibido 20:57:27,4, o sea 1,6 s de push) | +6,3 min | no publicado (M<4) | no publicado (M<4) |

La ventaja de 38 s para EMSC concuerda con §5.1 (incluye hasta 30 s de granularidad del poll al
CSN). Es una sola muestra en vivo: confirma el mecanismo, pero no da estadística, que es la de §5.1.
No hubo ningún M4+ en la ventana, así que la publicación de GFZ y USGS no se midió en vivo.

### 5.5 Lo que no pudimos medir

- Primera aparición histórica en EMSC/USGS (solo exponen la última versión). Para tener estadística
  de M4+, un monitor en vivo como el de §5.4 debería correr varios días.
- Publicación pública real de GEOFON para M4–5 chilenos (requiere monitorear un evento M4+ en vivo).
- Comportamiento ante un M7+ (ninguno en la ventana). Documentado: para grandes sismos USGS, GFZ y
  PTWC publican en ~5–20 min y la magnitud inicial puede estar subestimada (saturación).

---

## 6. Precisión: preliminar vs revisado

- **CSN:** publica ya revisado (MLv; Mw para eventos mayores). Las correcciones típicas son ±0,1–0,2;
  para grandes sismos la MLv inicial se sustituye por Mw minutos u horas después.
- **EMSC:** primer mensaje = solución CSN (`auth=CSN`); `update` posteriores pueden cambiar a mb/Mw
  de EMSC/GFZ. Ubicación ±10 km típica.
- **GFZ:** `A` automático (puede tener errores de ubicación/magnitud, más en eventos chicos o
  lejanos), `C` confirmado, `M` manual. Mw W-phase en minutos para M5+.
- **USGS:** mb al principio, Mww después; la magnitud de USGS puede diferir del CSN 0,2–0,5 en
  eventos chilenos (distintas escalas). En Chile, **la magnitud oficial es la del CSN**.

---

## 7. Recomendación

### 7.1 Estrategia de fuentes (ordenada por velocidad)

1. **EMSC websocket (push), primer aviso.** Conexión permanente, filtro local por polígono de Chile
   + zona de interés (−57…−16 lat, −77…−65 lon). Reconectar con backoff (5→60 s); ping 15 s.
   Si el socket cae > 2 min, pasar a polling FDSN de EMSC cada 60 s.
   - Si `auth=CSN`: es la solución oficial del CSN que llegó ~45 s antes que su web → mostrar como
     **"CSN (vía EMSC)"**, estado *Informado*.
   - Si otro autor: estado **PRELIMINAR**.
2. **CSN web: catálogo del día, GET condicional cada 30 s** (`FuenteCSN` con
   `intervalos_s={"csn": 30}`). Confirma y reemplaza magnitud y ubicación con las oficiales. Estado
   **CONFIRMADO (CSN)**. *Corrección a una versión anterior de este documento:* no conviene leer
   también `index.html`. La portada no trae latitud, longitud ni hora UTC (solo hora local, lugar,
   profundidad y magnitud), y se reescribe a la vez que el catálogo: medido, informe 19:52:21,
   catálogo 19:52:37, portada 19:52:44. Leerla duplicaría pedidos sin adelantar nada; basta con
   bajar el intervalo del catálogo a 30 s (con ETag, casi todas las respuestas son un 304 vacío).
3. **GFZ (pull 60 s exactos, GeoJSON con caja de Chile).** Independiente del CSN para M4+; sirve
   si CSN/EMSC fallan o están atrasados (colas de 20–250 min medidas en CSN).
4. **USGS (pull 60 s, `significant_hour` + `4.5_hour` o `all_hour` filtrado).** Respaldo para
   M5+, `tsunami`, PAGER y Mww.
5. **PTWC Atom (pull 60 s)** para tsunami; **SHOA/SENAPRED** siguen siendo la autoridad que el
   operador debe consultar.

Ganancia esperada vs hoy: ~45 s sobre la web del CSN en el caso típico (push, sin esperar el ciclo de
60 s del catálogo: hasta ~1,5 min en total), y robustez frente a las colas del CSN. **No existe hoy
ninguna fuente pública que entregue soluciones chilenas en < 3 min**; acercarse a 1–2 min exigiría
correr SeisComP propio sobre las formas de onda C1 (fuera de alcance) o un convenio con el CSN.

### 7.2 Deduplicación

Asociar eventos de distintas fuentes por |Δt| ≤ 30 s y distancia ≤ 100 km (≤ 150 km para M6+);
usar `unid` de EMSC y el id de informe CSN como claves. Prioridad de valores mostrados:
CSN > GFZ manual > USGS revisado > EMSC > GFZ automático.

### 7.3 Presentación al operador (evitar falsas alarmas)

| Estado | Condición | Texto | Acción |
|---|---|---|---|
| PRELIMINAR | una fuente no oficial (EMSC no-CSN o GFZ `A`) | "Sismo preliminar M≈4,8 (±0,3), sin confirmar por CSN" | Notificación de baja prioridad; no activar protocolos solo por esto salvo M≥6,5 |
| INFORMADO | `auth=CSN` vía EMSC o 2 fuentes independientes coinciden | "Sismo M4,6 MLv (CSN)" | Notificación normal |
| CONFIRMADO | aparece en sismologia.cl | igual + enlace al informe | Registrar como definitivo |
| ACTUALIZADO | cambia la magnitud ≥ 0,3 o pasa a Mw | "Magnitud corregida 5,4 → 5,3" | Re-notificar solo si cruza un umbral de regla |
| DESCARTADO | evento preliminar sin confirmación en 20 min, o borrado | "Evento no confirmado" | Cerrar sin escalar |

Reglas: mostrar siempre fuente, tipo de magnitud y hora de la última actualización; usar "≈" en
preliminares; umbrales de reglas con histéresis (no re-alertar por ±0,1); para M≥7 o costa con
`tsunami`/PTWC, mostrar el aviso fijo "Siga instrucciones de SHOA y SENAPRED".

### 7.4 Intervalos de consulta

| Fuente | Intervalo | Técnica |
|---|---|---|
| EMSC websocket | push | 1 conexión, ping 15 s, backoff de reconexión |
| EMSC FDSN (respaldo) | 60 s | solo si el socket está caído |
| CSN catálogo del día | 30 s | `If-None-Match` (304 vacío); la portada no aporta (ver 7.1) |
| GFZ | 60 s (mínimo documentado) | GeoJSON con caja |
| USGS feeds | 60 s | `If-Modified-Since`; feed se regenera cada minuto |
| PTWC Atom | 60 s | `If-Modified-Since` |

User-Agent identificable genérico (p. ej. `sismos-cl/<versión> (+URL del repo)`), sin datos personales.

### 7.5 Atribución y licencias (a incluir en README y en cada notificación)

- "Centro Sismológico Nacional, Universidad de Chile" — obligatoria; uso no académico requiere
  permiso escrito del CSN (cada despliegue debe obtenerlo).
- "Credit: EMSC-CSEM SeismicPortal, https://www.seismicportal.eu" — CC BY 4.0.
- "GEOFON data centre, GFZ Helmholtz Centre for Geosciences" — CC BY 4.0.
- "U.S. Geological Survey" y "NOAA/NWS Pacific Tsunami Warning Center" — dominio público.
- La biblioteca MIT no debe empaquetar datos descargados (fixtures de tests: usar pocos ejemplos
  con atribución, o datos sintéticos).

### 7.6 Términos y autorizaciones (texto para el README)

> **Datos de terceros.** sismos-cl es software MIT: la licencia cubre solo el código. Los datos
> sísmicos pertenecen a quien los publica, y quien despliega el servicio debe respetar sus términos:
>
> | Fuente | Términos | Atribución obligatoria | ¿Uso corporativo? |
> |---|---|---|---|
> | CSN (`csn`) | [Uso de datos](https://www.sismologia.cl/accesos/uso-de-datos.html): libre solo con fines académicos y de divulgación | "Centro Sismológico Nacional, Universidad de Chile" | **Requiere aprobación expresa y por escrito del CSN** (ver borrador de solicitud en docs/FUENTES_SISMOS.md §1.4). Sin ella, deja `csn` fuera de `fuentes` |
> | EMSC (`emsc`, `emsc_ws`) | [CC BY 4.0](https://seismicportal.eu/terms.html) | "EMSC-CSEM SeismicPortal, https://www.seismicportal.eu" | Sí, citando. Los eventos con `autoridad="CSN"` son soluciones del CSN: cita también al CSN |
> | GFZ GEOFON (`gfz`) | [CC BY 4.0](https://geofon.gfz.de/eqinfo/faq/) | "GEOFON, GFZ Helmholtz Centre for Geosciences" | Sí, citando. Máximo una consulta por minuto |
> | USGS (`usgs`) | Dominio público | "U.S. Geological Survey" (recomendada) | Sí |
> | NOAA PTWC (`ptwc`) | Dominio público | "NOAA/NWS Pacific Tsunami Warning Center" (recomendada) | Sí. La autoridad de tsunami en Chile es SHOA/SENAPRED |
>
> El repositorio no redistribuye catálogos: los fixtures de prueba son unos pocos registros con su
> atribución o datos sintéticos. Ninguna fuente de este paquete es un sistema de alerta temprana;
> ante un sismo mayor o una alerta de tsunami, sigue las instrucciones de SENAPRED y del SHOA.

### 7.7 Implementación en sismos-cl (23-11-2026)

- `sismos_cl/fuentes/emsc.py`:
  - `FuenteEMSC` (nombre `emsc`): FDSN GeoJSON cada 60 s con el rectángulo `REGION_CHILE`, ETag, 204 tratado como vacío. Declara
    `ventana_desde` (para que el motor retire los eventos que EMSC borra o fusiona) salvo que se llegue
    al límite de 1000 eventos.
  - `EscuchaEMSC` (nombre `emsc_ws`, intervalo 5 s): websocket en un hilo con ping de 15 s,
    reconexión con espera de 5 a 60 s y filtro de región en el cliente. Su `drenar()`/`consultar()`
    entrega la última versión de cada evento recibido; lanza `FuenteNoDisponible` si lleva más de
    120 s desconectada y no hay nada pendiente.
  - Ambas emiten `fuente="emsc"` y `autoridad=auth`. Requiere `pip install "sismos-cl[tiempo-real]"`.
- `sismos_cl/fuentes/gfz.py`: `FuenteGFZ` (nombre `gfz`), lista GeoJSON de GEOFON, M4+, rectángulo de
  Chile, 60 s. `status` C o M → `revisado=True`; A → `revisado=False`; `autoridad="GFZ"`.
- No se hizo `csn_portada.py`, por lo explicado en 7.1.
- Pruebas: `tests/test_emsc.py` y `tests/test_gfz.py`, sin red. Prueba en vivo:
  `python scripts/probar_fuentes.py emsc gfz`. La escucha se probó en vivo durante 150 s: conectó,
  recibió y se detuvo limpia.

---

## 8. Fuentes consultadas

- CSN: https://www.sismologia.cl/ · https://www.sismologia.cl/accesos/uso-de-datos.html ·
  https://www.csn.uchile.cl/centro-sismologico-nacional/politica-datos/ · https://evtdb.csn.uchile.cl/ ·
  https://eew.csn.uchile.cl/ · https://owl.csn.uchile.cl/ · https://fdsn.org/networks/detail/C1/
- sismoschile.cl: https://sismoschile.cl/metodologia/ · https://sismoschile.cl/aviso-legal/
- EMSC: https://www.seismicportal.eu/realtime.html · https://seismicportal.eu/terms.html ·
  https://seismicportal.eu/fdsn-wsevent.html
- GFZ: https://geofon.gfz.de/eqinfo/faq/ · https://geofon.gfz-potsdam.de/citation
- USGS: https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php ·
  https://www.usgs.gov/faqs/how-quickly-earthquake-information-posted-usgs-website-and-sent-out-earthquake-notification ·
  https://www.usgs.gov/faqs/whywhen-does-usgs-update-magnitude-earthquake
- ShakeAlert: https://www.usgs.gov/news/entire-us-west-coast-now-has-access-shakealert-earthquake-early-warning ·
  https://www.shakealert.org/wp-content/uploads/2023/11/ShakeAlert_ELA_Form_Template_For_Distribution_November_2023.pdf
- Chile EEW: https://uchile.cl/noticias/236607/u-de-chile-lidera-proyecto-fondef-con-ia-para-monitoreo-sismico ·
  https://www.gsma.com/solutions-and-impact/connectivity-for-good/mobile-for-development/wp-content/uploads/2025/09/GSMA_Chile_Emergency-Alert-System_2025_WEB.pdf
- Tsunami: https://www.tsunami.gov/events/xml/PHEBAtom.xml · https://oceanexpert.org/downloadFile/58626 ·
  https://esmeralda.cl/armada/site/docs/20230309/20230309122928/guia_referencia_snam.pdf
- Raspberry Shake: https://manual.raspberryshake.org/fdsn.html · https://raspberryshake.org/license/
