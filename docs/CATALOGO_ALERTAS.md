# Catálogo de alertas oficiales en Chile

Revisión del 28 y 29 de noviembre de 2026. Reúne todos los organismos chilenos
que emiten alertas o advertencias públicas, qué publican y cómo leerlo por
máquina. Las consultas en vivo se hicieron con GET de solo lectura (salvo donde
se indica POST), User-Agent genérico y pocas peticiones. «Verificado» = se
consultó en vivo; «leído» = solo documentación o prensa.

El detalle de lo ya implementado está en `FUENTES_SISMOS.md`,
`FUENTES_ALERTAS.md` y `FUENTES_INCENDIOS.md`.

## Resumen

| Organismo | Qué alerta | Canal | Formato | Estado en sismos-cl | Recomendación |
|---|---|---|---|---|---|
| SHOA / SNAM | Tsunami (alarma, precaución, informativo) | `snamchile.cl` | HTML | `shoa` (solo responde desde Chile) | Ya implementado |
| PTWC (NOAA) | Tsunami en el Pacífico | Atom + CAP | XML/JSON | `ptwc` | Ya implementado |
| CSN / USGS / EMSC / GFZ | Sismos | APIs propias | JSON/QuakeML | `csn`, `usgs`, `emsc`, `gfz` | Ya implementado |
| SENAPRED | Alerta Temprana Preventiva / Amarilla / Roja, evacuaciones | senapred.cl/alertas (AppSync GraphQL) | JSON | `senapred` | Ya implementado (API no documentada) |
| SENAPRED | Informes de eventos (sismos, incendios estructurales, remociones, inundaciones...) | senapred.cl/eventos (AppSync GraphQL) | JSON | `senapred_eventos` | Ya implementado (API no documentada) |
| SENAPRED | Mensajes operativos | Telegram `t.me/s/SenapredChile` | HTML | `senapred_telegram` | Ya implementado (heurístico) |
| SENAPRED | SAE (mensajes al celular) | Sin registro público | — | — | No hay canal; lo cubren las fuentes anteriores |
| DMC | Aviso / Alerta / Alarma meteorológica (calor, heladas, viento, lluvia, tormentas) | RSS + CAP 1.2 | XML | `dmc` | Ya implementado; no hay otro canal de alertas DMC |
| CONAF | Incendios forestales (estado, superficie) | ArcGIS `incendios_base` | JSON | `conaf` | Ya implementado |
| CONAF | Incendios + cronología de despacho, totales | Power BI público | JSON (API interna) | No | Opcional (§1) |
| CONAF | Pronóstico de riesgo y «Botón Rojo» por comuna | ArcGIS FeatureServer | JSON | No | Implementar como pronóstico (§1.3) |
| NASA FIRMS | Focos de calor satelitales | API / CSV | CSV | `firms` | Ya implementado |
| **DGA (MOP)** | Alerta Azul / Amarilla / Roja por crecida en estaciones fluviométricas | ArcGIS `DGA/ALERTAS` | JSON | No | **Implementar** (§2) |
| **DIRECTEMAR (Armada)** | Aviso especial, mal tiempo, temporal (marino) | Archivos `.txt` | Texto | No | **Implementar** (§3) |
| DIRECTEMAR | Aviso de marejadas | Página HTML | HTML | No | Implementar con cautela (§3) |
| DIRECTEMAR | Estado de puertos (restricciones, cierres) | SITPORT (API no documentada, POST) | JSON | No | Pedir autorización (§3) |
| **MMA (airechile)** | Episodio crítico: Alerta / Preemergencia / Emergencia ambiental | `airechile.mma.gob.cl/api/v1/comunas` | JSON | No | **Implementar** (§4) |
| MMA (SINCA) | Calidad del aire medida por estación | JSON | JSON | No | Solo contexto (§4) |
| **SEC** | Clientes sin luz por comuna y región | `apps.sec.cl/INTONLINEv1` (POST) | JSON | No | **Implementar** con umbral (§5) |
| SERNAGEOMIN | Nivel de actividad volcánica EAV 0–5 | API RNVV (`rnvv-backend.sernageomin.cl`) | JSON | No | **Pedir clave de API** (§6) |
| MOP Vialidad | Emergencias viales, pasos fronterizos | ArcGIS `rest-sit.mop.gob.cl` | JSON | No | Solo documentar: datos desactualizados (§7) |
| Pasos fronterizos | Paso Los Libertadores / Cristo Redentor abierto o cerrado | transporteinforma.cl, argentina.gob.ar | HTML | No | Solo documentar (§7) |
| IOC (mareógrafos del SHOA) | Nivel del mar cada 1 min | `ioc-sealevelmonitoring.org` | JSON | No | Opcional para confirmar tsunami |
| MINSAL, ISP, SISS, INIA, MINAGRI, SUBTEL | Alertas sanitarias, cortes de agua, heladas | Noticias / formularios | HTML/RSS | No | Sin canal estructurado (§8) |

## 1. CONAF

Página: <https://www.conaf.cl/incendios/situacion-actual-y-pronostico-de-incendios/>.
Tiene cuatro iframes (dos Power BI, un tablero ArcGIS de pronóstico y un
StoryMap de Botón Rojo) y un tercer Power BI en el menú (estadísticas
históricas).

### 1.1 Power BI («publicar en la web»): cómo conectarse

Verificado el 29-nov-2026, sin cookies ni cuenta. Es la API interna del visor
de Microsoft, no documentada.

1. **Clave del informe**: el parámetro `r` del iframe es base64 de
   `{"k": <clave>, "t": <tenant>, "c": 4}`.
   - Situación actual: `k = d6ce11e7-3c00-4399-93c0-83e9944031f9`
   - Comparativo: `k = ddd44d6f-1c91-49f5-af63-b09d30ec9bec`
   - Histórico: `k = fb9d9d00-cdf7-4c55-98da-68ff11858c8a`
2. **Servidor**: `GET https://app.powerbi.com/view?r=...` trae
   `FixedClusterUri` (`https://wabi-south-central-us-c-primary-redirect.analysis.windows.net/`).
   La API es ese host sin `-redirect` y con `-api`:
   `https://wabi-south-central-us-c-primary-api.analysis.windows.net`. Hay que
   resolverlo cada vez desde la página (la ruta
   `api.powerbi.com/public/routing/cluster` responde 403).
3. **Modelo**: `GET {api}/public/reports/{k}/modelsAndExploration?preferReadOnlySession=true`
   con cabecera `X-PowerBI-ResourceKey: {k}` → `models[0].id` (modelId),
   `models[0].dbName` (DatasetId), `exploration.report.objectId` (ReportId),
   `LastRefreshTime`.
4. **Esquema**: `POST {api}/public/reports/conceptualschema` con
   `{"modelIds":[<modelId>],"userPreferredLocale":"es-ES"}`.
5. **Datos**: `POST {api}/public/reports/querydata?synchronous=true` con una
   *SemanticQuery*. Ejemplo que funcionó (incendios no extinguidos):

```json
{"version":"1.0.0","queries":[{"Query":{"Commands":[{"SemanticQueryDataShapeCommand":{"Query":{"Version":2,
 "From":[{"Name":"t","Entity":"Incendios T25-26","Type":0}],
 "Select":[{"Column":{"Expression":{"SourceRef":{"Source":"t"}},"Property":"id"},"Name":"t.id"},
           {"Column":{"Expression":{"SourceRef":{"Source":"t"}},"Property":"nombre"},"Name":"t.nombre"},
           {"Column":{"Expression":{"SourceRef":{"Source":"t"}},"Property":"estado"},"Name":"t.estado"},
           {"Column":{"Expression":{"SourceRef":{"Source":"t"}},"Property":"sup_total"},"Name":"t.sup_total"},
           {"Column":{"Expression":{"SourceRef":{"Source":"t"}},"Property":"f_despacho"},"Name":"t.f_despacho"}],
 "Where":[{"Condition":{"Not":{"Expression":{"In":{"Expressions":[{"Column":{"Expression":{"SourceRef":{"Source":"t"}},"Property":"estado"}}],
          "Values":[[{"Literal":{"Value":"'Extinguido'"}}]]}}}}}]},
 "Binding":{"Primary":{"Groupings":[{"Projections":[0,1,2,3,4]}]},"DataReduction":{"DataVolume":4,"Primary":{"Window":{"Count":30000}}},"Version":1},
 "ExecutionMetricsKind":1}}]},"QueryId":"",
 "ApplicationContext":{"DatasetId":"578431c4-b650-46be-9649-a40b4a8c5a88","Sources":[{"ReportId":"3173e752-3a8d-492b-b680-2ceeb92da548","VisualId":""}]}}],
 "cancelQueries":[],"modelId":2213491}
```

**Respuesta (formato DSR)**: `results[0].result.data.dsr.DS[0].PH[0].DM0`
son las filas. La primera trae `S` (columnas, tipo `T`: 1 texto, 3 decimal,
4 entero, 7 fecha en ms). En cada fila, `C` trae solo los valores que no se
repiten ni son nulos: el bit *i* de `R` = «igual a la fila anterior», el bit
*i* de `Ø` = nulo. Si la columna tiene `DN`, el entero es índice en
`ValueDicts[DN]`. Paginación: `IC: false` + `RT` → reenviar en
`Window.RestartTokens`. Máximo 30 000 filas por ventana.

### 1.2 Qué trae cada Power BI

| Informe | Tablas | Lo que no está en ArcGIS |
|---|---|---|
| Situación actual (refresco cada 5 min) | `Incendios T25-26` (435 incendios; el nombre quedó de la temporada pasada pero tiene la 2026-27), medidas (`IIFF_Activos`, `E_Combate`, `E_Controlado`, `Sup_vigente`...), `Hora_Corte`, tablas de apoyo (`Division_Adm`, `Orden_estado`...) | **Cronología del combate**: `f_deteccion`, `f_aviso`, `f_despacho`, `f_salida`, `f_arribo`, `f_ataque` (texto en hora de Chile, ~95 % lleno); `Temporada`; totales calculados en el servidor |
| Comparativo | La misma tabla + `BD_GEPRIF` (31 325 incendios de 2021-22 a 2025-26) | Comparación con la temporada anterior y el promedio de 5 años |
| Histórico (refresco 28-oct-2026) | `BD_GEPRIF`: 150 836 incendios 2002-03 a 2025-26 × tipo de vegetación (905 016 filas) | Superficie por tipo de vegetación, histórico completo |

Ninguno trae causas, recursos o brigadas, ni alertas por comuna. Comparación
del 29-nov: ArcGIS tenía 433 incendios y Power BI 435 (dos de Rapa Nui no
estaban en ArcGIS); el estado coincidía en los 433 comunes.

**Riesgos**: es una API interna de Microsoft; la clave y el nombre de la tabla
los mantiene CONAF a mano (elegir la tabla por sus columnas `id, estado,
f_inicio`, no por nombre). Respuesta con `X-PowerBI-Cache-Age: 3600`. Uso
liviano: cada 5 min, solo incendios activos, con `Where`.
**Recomendación**: seguir con ArcGIS como fuente principal; usar Power BI solo
si se necesita la cronología del despacho. Prototipo funcional (solo stdlib,
~175 líneas) en el scratchpad de la revisión (`powerbi_conaf.py`), listo para
convertir en fuente.

### 1.3 Pronóstico de riesgo y Botón Rojo (ArcGIS, sin clave)

- **Pronóstico** (tablero `06a31e138f5c40efbd577c1993154ce5`):
  `https://services5.arcgis.com/A1ELWse9bRAi2JiV/arcgis/rest/services/{PI|TP|HR|VV|HC}/FeatureServer/{0..4}`.
  PI probabilidad de ignición, TP temperatura, HR humedad relativa, VV viento,
  HC humedad del combustible fino. Capas 0–4 = días d0–d4 (el nombre trae la
  fecha: usar el índice). Polígonos de grilla con `date`, `var`, `label`
  (clase). Ejemplo: `{date: "2026-11-28", var: "PI", label: 40}`. Se reescribe
  a diario (~08:15 hora de Chile, una sola observación).
- **Botón Rojo**:
  `https://services5.arcgis.com/A1ELWse9bRAi2JiV/arcgis/rest/services/Boton_Rojo/FeatureServer/0`.
  264 polígonos comuna × `horas`, con `com`, `com_id`, `reg`, `SUM_br_ha`,
  `proportion`. Ejemplo: `{horas: 1, date: "2026-11-28", com: "Colchane",
  SUM_br_ha: 33742.9, proportion: 0.19}`. Diario. Es un **pronóstico** de
  condiciones extremas por comuna, no una alerta de SENAPRED.

## 2. DGA: alertas de crecida por estación

Verificado el 29-nov-2026.

- `https://rest-sit.mop.gob.cl/arcgis/rest/services/DGA/ALERTAS/MapServer/0/query?where=1=1&outFields=*&outSR=4326&f=json`
- 1034 estaciones; `maxRecordCount` 1000 (paginar). Usar `outFields=*`: los
  campos vienen con prefijo `SITMOP_PROD.SDE.V_DGA_GIS_ALERTAS.`.
- Nivel en `mod_indale`: 0 sin alerta, 1 **Azul**, 2 **Amarilla**, 3 **Roja**.
  `mod_valor` = medición, `mod_alerta` = umbral. Hay dos lecturas por estación
  (deduplicar por `CODBNA`).
- Ejemplo: `{"CODBNA": "04511002-8", "NOMBRERED": "rio grande en las ramadas",
  "CODCOMUNA": "04303", "mod_indale": 3, "mod_valor": 3.359, "mod_alerta": 2.43}`
  más el punto.
- Cada ~30 min por estación, ~6 min de retraso. `mod_fechra` parece ser hora de
  Chile guardada como UTC (igual que CONAF): **confirmar**.
- Al momento: 23 filas con nivel ≥ 1 (deshielo en Coquimbo, Valparaíso y Maule).
- **Recomendación: implementar** (`tipo = meteorologica`, área = punto +
  comuna). Sin términos de uso publicados; citar «DGA - Dirección General de
  Aguas, MOP».

Otras capas DGA (red hidrométrica, embalses) no son alertas. Los decretos de
escasez hídrica están desactualizados (el último es de 2023).

## 3. DIRECTEMAR (Armada de Chile)

Verificado el 29-nov-2026.

- **Avisos meteorológicos marinos (implementar)**:
  `http://web.directemar.cl/met/jturno/avisos/{especial,maltiempo,temporal}.txt`
  y por centro zonal
  `.../PRONOSTICOS/Cenmeteo{ique,par,talc,pmo}/{especial,maltiempo,temporal}.txt`.
  Texto latin-1 con secciones A/B/C, vigencia en hora local y UTC
  («VALIDO DESDE NOV 280800 HORA LOCAL (281100 UTC) HASTA DIC 012300...»).
  Sin aviso: «SIN AVISOS VIGENTES / NO CURRENT WARNINGS» (a veces con errores
  de tipeo o BOM: leer con tolerancia). `Last-Modified` es confiable.
- **Marejadas**: `https://www.directemar.cl/aviso-de-marejadas-0`, una página
  que se sobrescribe con cada boletín (costa afectada, dirección, inicio y
  fin por sector, número `MET104SM 49/2026`). El `.txt` de marejadas está
  abandonado (agosto de 2025).
- **Estado de puertos (SITPORT)**: `orion.directemar.cl/sitport/back/users/...`,
  JSON no documentado que exige POST. No se probó: pedir autorización.
- `robots.txt` permite el acceso. Citar «Servicio Meteorológico de la Armada de
  Chile / DIRECTEMAR». `www.shoa.cl` bloquea todo en su `robots.txt`.

## 4. Calidad del aire (Ministerio del Medio Ambiente)

- **airechile (implementar)**: `GET https://airechile.mma.gob.cl/api/v1/comunas`.
  Declaración diaria de episodio crítico por zona saturada (13 zonas, de la
  RM a Coyhaique): `condicion` = `bueno`, `regular`, `alerta`,
  `preemergencia`, `emergencia`; vacío fuera de temporada (abril a septiembre).
  `data.fecha` en texto («22 de junio, 2021»). Sin coordenadas: mapear zona a
  comunas a mano. Verificado en vivo (hoy vacío); valores de invierno vistos en
  una copia de Wayback (2021-06-22, Coyhaique en emergencia).
- **SINCA**: `https://sinca.mma.gob.cl/index.php/json/listadomapa2k19/`
  (1,6 MB, 129 estaciones con coordenadas). Mediciones horarias con `status`
  (bueno a emergencia). Es medición, no declaración: solo como contexto.

## 5. SEC: cortes de luz

Verificado el 29-nov-2026 (POST de consulta, el mismo que hace la página).

- `POST https://apps.sec.cl/INTONLINEv1/ClientesAfectados/Get`: serie horaria
  nacional de 7 días (`{anho, mes, dia, hora, clientes_afectados}`).
- `POST .../GetPorFecha` con `{anho, mes, dia, hora}`:
  `[{NOMBRE_REGION, NOMBRE_COMUNA, CLIENTES_AFECTADOS}]`.
- `POST .../GetClientesNacional`: total nacional (8 156 814 clientes), para
  porcentajes.
- Hora de Chile. Sin id de evento, empresa ni coordenadas.
- **Recomendación: implementar** como alerta con umbral por comuna o región
  (p. ej. más de N % de clientes), con centroides de `sismos_cl.division`.

## 6. SERNAGEOMIN: alerta volcánica

- Desde el 28-oct-2026 la escala técnica es **EAV 0–5** (0 estado base, 1 y 2
  inestabilidad menor y mayor, 3 a 5 erupción menor, moderada y mayor; leído en
  prensa). Reemplaza la técnica verde/amarilla/naranja/roja. La alerta
  territorial sigue siendo de SENAPRED (ya cubierta).
- `https://rnvv-backend.sernageomin.cl:8443/api/volcanes`, `/api/reportes`,
  `/api/reportes/volcan/{id}`: JSON, pero **todo responde 401 sin clave de
  API** (`X-API-Key`). El JavaScript público del sitio trae una clave de
  desarrollo; **no se usó ni se debe usar**: no fue emitida para nosotros.
- **Recomendación: pedir una clave a SERNAGEOMIN/OVDAS.** Campos esperados
  (del frontend): `volcan_nombre`, `fecha_reporte`, `nivel_anterior`,
  `nivel_nuevo`, `cambia_nivel`, `pdf_url`.
- Las noticias de WordPress no son alertas. El servidor ArcGIS de peligros no
  respondió. Las remociones en masa llegan por SENAPRED.

## 7. Rutas y pasos fronterizos

- **MOP ArcGIS** (`rest-sit.mop.gob.cl`): `VIALIDAD/Emergencias_Vialidad`
  (892 puntos; `TRANSITO` operativo, parcial o no operativo; `NIVEL_DE_GRAVEDAD`),
  `EMERGENCIA/EMERGENCIA_MOP`, `VIALIDAD/Pasos_Fronterizos`. Buena estructura,
  pero desactualizados (última edición 12 días antes). **Contienen nombres de
  funcionarios** (`INFORMADO_POR`, `created_user`, `last_edited_user`): no
  guardarlos. Solo documentar.
- **Paso Los Libertadores**: `transporteinforma.cl` (HTML, HABILITADO o
  CERRADO). El estado más fresco del Cristo Redentor lo da Argentina
  (`argentina.gob.ar/seguridad/pasosinternacionales`, HTML). La Unidad de
  Pasos Fronterizos publica por X y WhatsApp. Solo documentar.

## 8. Sin canal estructurado

MINSAL (las alertas sanitarias por calor se publican en el Diario Oficial y se
difunden por SENAPRED y DMC; el RSS es de noticias), ISP (avisos de productos),
SISS (los cortes de agua los publica cada empresa sanitaria), INIA (heladas
mediante un formulario por estación), MINAGRI, SUBTEL y datos.gob.cl
(conjuntos estáticos). También quedan fuera, por no tener canal verificable:
SEREMI de Salud (marea roja, cierres de playas), Delegaciones Presidenciales
(publican resoluciones en PDF y redes sociales), DGAC (NOTAM y SIGMET van por
sistemas aeronáuticos), Coordinador Eléctrico (API con clave) y CCHEN.

## Orden sugerido para implementar

1. DGA `ALERTAS`: JSON limpio, oficial, con nivel y punto.
2. DIRECTEMAR avisos `.txt`: simple y estable.
3. airechile: muy simple; útil desde abril.
4. SEC con umbral.
5. CONAF Botón Rojo y pronóstico, como pronóstico (no alerta).
6. Pedir accesos: clave RNVV a SERNAGEOMIN, SITPORT a DIRECTEMAR y feed CAP a
   SENAPRED.
