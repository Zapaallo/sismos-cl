# Fuentes de alertas oficiales (tsunami, evacuación, emergencias)

Revisión en vivo del **22 de noviembre de 2026**. Cada canal se probó con unas
pocas peticiones GET de solo lectura, identificadas con un User-Agent
genérico (`sismos-cl/0.1`). Este documento separa lo **verificado** de lo
**incierto**. Las fuentes de sismos (CSN, USGS) están en
[FUENTES_SISMOS.md](FUENTES_SISMOS.md).

| Fuente | Módulo | Formato | Estado hoy |
|---|---|---|---|
| PTWC (NOAA) | `sismos_cl/fuentes/ptwc.py` | Atom + CAP 1.2 + JSON | **Funciona** |
| SENAPRED | `sismos_cl/fuentes/senapred.py` | CAP vía WMO Alert Hub | Canal registrado, **sin publicar** |
| DMC (meteorología) | `sismos_cl/fuentes/dmc.py` | RSS + CAP 1.2 | **Funciona** |
| SHOA / SNAM | `sismos_cl/fuentes/shoa.py` | — | **No disponible** (stub) |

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

### 2.2 senapred.cl/alertas: API privada, no se usa

**Verificado.**

- `https://senapred.cl/alertas/` es una aplicación React. El HTML no trae contenido, así que no hay HTML que parsear.
- El código de la página consulta una API **GraphQL de AWS AppSync** (`*.appsync-api.us-east-1.amazonaws.com/graphql`, operaciones `alertasByDate`, `getAlerta`, `regionesByCodigo`...). La autenticación es AWS IAM con identidades anónimas de Cognito, o usuarios Cognito para el personal.
- Técnicamente el navegador accede sin cuenta, pero **no es una API pública documentada**: exige firmar peticiones con credenciales temporales de AWS y puede cambiar sin aviso. **No se consultó** y no se implementa sin autorización expresa de SENAPRED. Sería el canal más completo (alertas con regiones, provincias y comunas), por eso conviene pedir acceso (ver el borrador más abajo).

### 2.3 WordPress de senapred.cl

**Verificado.** `/wp-json/`, `/wp-json/wp/v2/posts`, `?rest_route=`, `/feed/` y `?feed=rss2` devuelven la portada en HTML: la API REST y los feeds están desactivados. La portada no contiene alertas. `robots.txt` apunta a sitemaps de un servidor `qa2`. No sirve como canal.

### 2.4 Otros

- **Redes sociales** (X, Telegram `t.me/SenapredChile`, canal de WhatsApp): SENAPRED difunde las alertas ahí, pero no hay acceso legible por máquina sin las API (de pago o restringidas) de cada plataforma. No se usan.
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

**No disponible.**

- `https://www.shoa.cl` y `https://www.snamchile.cl` responden
  **`403 Forbidden`** (balanceador AWS) a clientes automatizados, incluso para
  `robots.txt`. Probablemente filtran por país de origen o por tipo de cliente.
  **No se intentó eludir el bloqueo**, por ejemplo simulando un navegador.
- No se encontró ningún canal legible por máquina documentado (CAP, RSS o JSON). SHOA tampoco figura en WMO Alert Hub. Los boletines (numerados, con estado por zona del territorio y horas estimadas de arribo) se difunden en la web, en redes sociales y a SENAPRED.
- **Estados oficiales:** Informativo, Precaución, Alerta, Alarma, Cancelación.
  Están en `shoa.ESTADOS` para cuando haya canal.
- `FuenteShoa.consultar()` **siempre lanza `FuenteNoDisponible`** con la explicación.
- **Incierto:** desde una IP chilena el sitio podría responder. Aun así, raspar HTML de una autoridad de alarma sin acuerdo no es recomendable: un cambio de diseño rompería el aviso justo cuando más importa.

---

## Pruebas

- `tests/test_fuentes_alertas.py` y `tests/test_fuentes_alertas_bordes.py`: 50 pruebas, sin red, con un cliente HTTP falso que también simula respuestas 304, cortes de red y secuencias de respuestas.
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
  - `senapred_cap_sintetico_*.xml` son **sintéticos**, y lo dicen.
- `scripts/probar_fuentes.py`: consulta real única a cada fuente e imprime un resumen. **No se ejecuta en CI.** Uso: `python scripts/probar_fuentes.py [ptwc|senapred|dmc|shoa]`. Resultado del 22-nov-2026:
  - PTWC: 1 boletín (WECA42, Caribe).
  - SENAPRED: 0.
  - DMC: 5 avisos.
  - SHOA: no disponible.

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
> consultarlo de forma automatizada y moderada. Actualmente
> www.snamchile.cl y www.shoa.cl rechazan las consultas automatizadas
> (HTTP 403).
>
> Agradezco su tiempo y quedo atento a sus indicaciones sobre condiciones de
> uso y atribución.
>
> Saludos cordiales,
> [Nombre]
> [Contacto]
