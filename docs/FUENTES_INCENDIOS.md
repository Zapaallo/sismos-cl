# Fuentes de incendios forestales en Chile

Revisión en vivo del 22 de noviembre de 2026 (temporada 2026-2027). Las
mediciones se hicieron con GET de solo lectura y un User-Agent genérico.

## Resumen

| Canal | Qué entrega | Actualización medida | Oficial | Implementado |
|---|---|---|---|---|
| CONAF, capa ArcGIS `incendios_base` | Cada incendio de la temporada: nombre, estado, superficie, comuna, región, punto de inicio, horas de inicio, control y extinción | **Cada 5 min** (escritura de la capa medida durante 40 min) | Sí (CONAF) | `sismos_cl/fuentes/conaf.py` |
| CONAF, tablero Power BI de la página oficial | Lo mismo, como tablero | Cada 5 min (refresco del dataset medido durante 35 min) | Sí | No (solo se documenta, ver abajo) |
| NASA FIRMS (VIIRS/MODIS) | Focos de calor satelitales, sin confirmar | Por pasada de satélite; quedan publicados unas **3 h** después de la adquisición | No (es detección satelital) | `sismos_cl/fuentes/firms.py` |
| GOES-19 ABI FDC (NOAA) | Píxeles con fuego cada 10 min, a ~2 km | Archivo disponible ~10 min después del inicio del barrido | No | No (se evaluó, ver abajo) |
| SENAPRED | Alertas Roja/Amarilla/Temprana Preventiva por incendio, evacuaciones (SAE) | Por evento | Sí | Lo cubre `senapred.py` (otro módulo) |
| Copernicus GWIS/EFFIS | Visor global: focos (los mismos de FIRMS), áreas quemadas, peligro meteorológico | Diario (áreas quemadas) | No | No |

**Recomendación**: CONAF como fuente principal del estado oficial (es casi
en tiempo real: 5 minutos) y FIRMS como complemento de detección temprana,
siempre marcado «foco satelital (no confirmado)» y con
`nivel="preliminar"`. Que una alerta de FIRMS no lleve a ninguna acción por sí
sola: sirve para mirar con atención una zona hasta que CONAF o SENAPRED
confirmen.

## 1. CONAF

### Cómo se publica

La página <https://www.conaf.cl/incendios/situacion-actual-y-pronostico-de-incendios/#reporteincendios>
es WordPress (Elementor). La sección «Reporte Incendios Forestales» no tiene
tabla HTML ni PDF: incrusta dos tableros **Power BI publicados en la web**
(`app.powerbi.com/view?r=...`) con el texto «Información actualizada cada 5
minutos»:

- `WEB_SITUACION_ACTUAL_P1`: situación del día y de la temporada (tabla por
  incendio, mapa, totales por estado y región).
- `WEB_COMPARATIVO_P2`: comparación con temporadas anteriores.

La misma página tiene un tablero ArcGIS de «Pronóstico de Riesgo» (se
actualiza lunes, miércoles y viernes, según la página) y un StoryMap de
«Botón Rojo». Esos dos son pronóstico, no incendios en curso.

La organización ArcGIS Online de CONAF (GEPRIF, id `A1ELWse9bRAi2JiV`)
publica, sin clave, la capa de puntos **`incendios_base`**:

```
https://services5.arcgis.com/A1ELWse9bRAi2JiV/arcgis/rest/services/incendios_base/FeatureServer/0
```

Tiene un registro por incendio de la temporada en curso (347 registros desde
el 1 de julio de 2026; el Power BI mostraba 349 un minuto antes, con los
mismos campos). La temporada anterior completa está en
`incendios_totales` (5117 registros, ya sin cambios). La capa no aparece
enlazada en la página: es pública dentro de la organización ArcGIS de CONAF.
Se eligió porque es la API REST estándar de ArcGIS (GET, JSON, filtros SQL,
paginación, ETag/Last-Modified con respuesta 304). El Power BI solo se lee con
POST a una API interna de Microsoft (`/public/reports/querydata`), sin
documentación y con un nombre de tabla que cambia por temporada
(`Incendios T25-26`). Por eso no se implementó.

### Campos

| Campo | Contenido |
|---|---|
| `id` | Identificador numérico del incendio (estable; se usa como `conaf-<id>`) |
| `nombre` | Nombre del incendio (en mayúsculas, como lo escribe CONAF) |
| `estado` | `En trayecto`, `Bajo observacion`, `En combate`, `Controlado`, `Extinguido` (vocabulario sacado de la tabla `Orden_estado` del Power BI) |
| `sup_total` | Superficie afectada, en hectáreas |
| `f_inicio`, `f_control`, `f_extincion` | Inicio, control y extinción (`f_extincion` suele venir vacía aunque el estado sea «Extinguido») |
| `lat`, `lon` | Punto de inicio (WGS84). No se publica el perímetro |
| `comuna`, `provincia`, `region` | División administrativa |
| `ambito` | `CONAF` o `Empresa` (empresas forestales con brigada propia) |
| `snaspe`, `comb_inicial` | Área protegida y combustible inicial (casi siempre vacíos) |

**Horas**: la capa declara `dateFieldsTimeReference = UTC`, pero los valores
son **hora oficial de Chile guardada como UTC**. Se comprobó así: la tarjeta
«Hora de corte» del Power BI marcaba 17:11 cuando eran las 20:11 UTC, y los
inicios tienen su máximo a las 15-16 h (lo típico en Chile; leídos como UTC
el máximo caería a las 12 h locales). `conaf.py` los convierte con
`zoneinfo` `America/Santiago`. Si CONAF corrige la capa, habrá que quitar esa
conversión: la prueba `test_conaf_hora_local_a_utc` deja la suposición a la
vista.

### Frecuencia de actualización

- Documentada en la página: «cada 5 minutos».
- Medida: `editingInfo.dataLastEditDate` de la capa cambió cada 5 min ± 20 s
  durante 40 minutos (20:12, 20:17, 20:22, 20:27, 20:32, 20:37, 20:42, 20:47,
  20:52 UTC). El dataset del Power BI se refrescó cada 5 min exactos (20:11,
  20:16, 20:21... 20:46 UTC).
- La capa se reescribe completa aunque no haya incendios nuevos: el ETag
  cambia cada 5 minutos. La caché condicional ahorra transferencia solo entre
  dos escrituras.
- No se pudo medir **cuánto tarda en aparecer un incendio** desde que CONAF
  lo despacha, porque ese día no hubo incendios activos durante la
  medición (13 incendios del día, todos extinguidos). Hay que revisarlo en
  plena temporada (diciembre a marzo).

La afirmación de que el reporte es un «corte consolidado varias veces al día»
**no se confirma**: tanto la capa como el tablero se regeneran cada 5 minutos.

### Mapeo a `Alerta`

- `identificador = "conaf-<id>"`, el mismo durante toda la vida del
  incendio. El almacén guarda por `(fuente, identificador)` y detecta los
  cambios de contenido (superficie, estado). Así un cambio de superficie
  llega como cambio de la misma alerta.
- Estado: `En trayecto` / `Bajo observacion` / `En combate` → `VIGENTE`;
  `Controlado` → `ACTUALIZACION`; `Extinguido` → `CANCELADA`. Un estado
  desconocido se trata como activo y queda en el log. Se decidió que el estado
  se derive solo del dato de CONAF, sin memoria de consultas anteriores: es
  robusto a reinicios y el almacén ya distingue nuevo de cambiado.
- `emitida` = inicio del incendio (UTC); `nivel` = estado normalizado
  (`en combate`...).
- `areas`: un `Area` con comuna, región y un círculo (punto de inicio, radio
  del círculo de igual superficie, mínimo 0,5 km). Es una huella aproximada,
  no el perímetro.
- `extra`: `id_conaf`, `estado_incendio`, `superficie_ha`, `lat`, `lng`,
  `comuna`, `provincia`, `region`, `ambito`, `inicio`, `control`,
  `extincion`, `oficial: True`.
- Qué se pide: los incendios no extinguidos, más los que tuvieron inicio,
  control o extinción en las últimas 48 h (o desde `desde`, si es anterior),
  más los `id` vistos activos en consultas anteriores. Así la extinción llega
  al almacén aunque CONAF no llene `f_extincion`. Al arrancar llegan como
  `CANCELADA` los incendios extinguidos de las últimas 48 h.
- Si cambia la estructura (faltan campos, la capa responde un error, el JSON
  no se puede leer o ningún registro sirve) se lanza `FuenteNoDisponible`.

### Términos

Son datos públicos de CONAF publicados sin clave. No hay términos de uso
específicos para la capa, así que se cita la fuente: «CONAF - Corporación
Nacional Forestal». Hay que consultar con moderación (cada 2 min por
omisión; los datos cambian cada 5).

## 2. NASA FIRMS

### Canales

1. **API de áreas** (recomendada, necesita `MAP_KEY` gratuita):
   `https://firms.modaps.eosdis.nasa.gov/api/area/csv/<MAP_KEY>/<SENSOR>/-76,-56.6,-66.3,-17.4/<días 1-5>`
   con `VIIRS_NOAA20_NRT`, `VIIRS_NOAA21_NRT`, `VIIRS_SNPP_NRT` y
   `MODIS_NRT`. Límite: 5000 transacciones cada 10 minutos por clave
   (`firms.py` hace 4 cada 10 minutos). Con una clave inválida responde
   `400 Invalid MAP_KEY.`; la fuente no escribe la clave en los mensajes de
   error.
2. **Archivos regionales sin clave** (modo por omisión si no hay clave):
   `https://firms.modaps.eosdis.nasa.gov/data/active_fire/<sensor>/csv/<PREFIJO>_South_America_{24h,48h,7d}.csv`,
   ~1 MB cada uno, con ETag y Last-Modified. Funcionan hoy. Bajan todo
   Sudamérica y se filtra localmente.

El 22-nov-2026 el archivo de Suomi NPP estaba vacío desde el 12-nov (sin
datos de ese satélite). La fuente sigue con los otros sensores si uno falla.

### Latencia, precisión y falsos positivos

- **Latencia medida**: última adquisición NOAA-20 a las 15:58 UTC, archivo
  publicado a las 19:41 UTC (unas 3,7 h); NOAA-21, unas 3 h. Coincide con lo
  que documenta FIRMS: «tiempo casi real» = hasta 3 h fuera de EE. UU. y
  Canadá. Los productos «Ultra Real-Time» y «Real-Time» solo existen para
  EE. UU. y Canadá. Con 2 a 4 pasadas útiles por día, un incendio que empieza
  a las 15 h puede aparecer en FIRMS recién en la noche.
- **Precisión**: píxel VIIRS de 375 m y MODIS de 1 km; la coordenada es el
  centro del píxel. VIIRS detecta incendios chicos (de pocas hectáreas) si
  están activos al pasar el satélite.
- **Falsos positivos y ruido**: quemas agrícolas autorizadas, fuentes
  industriales y reflejos solares. En la muestra del día, el complejo de
  Chuquicamata (Calama) apareció en todas las pasadas, de día y de noche, con
  VIIRS y MODIS. Se descarta con `FUENTES_FIJAS` (la lista se puede cambiar).
  Los focos de confianza `low` se descartan por omisión.
- **Filtro geográfico**: un rectángulo alrededor de Chile incluye mucho de
  Argentina y Bolivia (Neuquén, Mendoza, salares). Se usa un polígono
  aproximado de Chile continental más Rapa Nui y Juan Fernández, con un error
  de 10 a 20 km en la frontera.

### Mapeo a `Alerta`

- Los focos a menos de 2 km se agrupan (enlace simple); cada grupo es una
  alerta.
- `titulo` empieza con «Foco satelital (no confirmado)»; `nivel="preliminar"`;
  `extra["confirmado"] = False`; `areas` = círculo que cubre el grupo.
- `identificador = firms-<hora UTC>-<lat>-<lng>` del primer foco del grupo:
  no cambia mientras el grupo crece. Si dos grupos se unen, el resultante
  lleva el absorbido en `referencias`, y el almacén lo marca reemplazado.
- Una pasada → `VIGENTE`; más de una → `ACTUALIZACION`. Nunca `CANCELADA`:
  `vigente_hasta` = última detección + 24 h.
- `extra`: `n_focos`, `n_pasadas`, `sensores`, `satelites`,
  `confianza_max`, `frp_max_mw`, `frp_total_mw`, `primera_deteccion`,
  `ultima_deteccion`, `lat`, `lng`.

### Términos

Los datos de NASA son abiertos y sin restricciones. NASA pide citar: «We
acknowledge the use of data and/or imagery from NASA's Fire Information for
Resource Management System (FIRMS) (https://www.earthdata.nasa.gov/firms),
part of NASA's Earth Science Data and Information System (ESDIS).» La
constante `firms.ATRIBUCION` lleva una versión corta.

### Qué tiene que hacer el usuario

1. Pedir una MAP_KEY gratuita en <https://firms.modaps.eosdis.nasa.gov/api/>
   («Get MAP_KEY»: solo pide un correo y llega al instante).
2. Definirla en el entorno del servicio, **nunca en el repositorio**:
   `SISMOS_FIRMS_MAP_KEY=<clave>` (PowerShell:
   `$env:SISMOS_FIRMS_MAP_KEY = "<clave>"`; en un servicio de Windows, como
   variable de entorno del servicio).
3. Revisar el uso de la clave en
   `https://firms.modaps.eosdis.nasa.gov/mapserver/mapkey_status/?MAP_KEY=<clave>`.

Sin clave, la fuente funciona con los archivos regionales.

## 3. GOES-19 ABI «Fire Detection and Characterization» (evaluado, no implementado)

- Datos abiertos de NOAA en AWS: `s3://noaa-goes19/ABI-L2-FDCF/<año>/<día>/<hora>/`
  (disco completo; GOES-19 reemplazó a GOES-16 como GOES-Este: el bucket
  `noaa-goes16` ya no recibe archivos de esa hora).
- **Latencia medida**: barrido que empezó a las 20:00:21 UTC y terminó a las
  20:09:52, archivo creado a las 20:09:59 y publicado en S3 a las 20:10:16.
  Hay un archivo cada 10 minutos, de unos 2 MB.
- Contras: píxel de ~2 km en el ecuador (más de 3 km a la latitud de Chile
  central), así que solo ve incendios ya grandes o muy calientes; más falsos
  positivos (bordes de nube, suelo caliente del desierto); formato NetCDF4/HDF5
  en proyección geoestacionaria. Leerlo necesita `h5py` o `netCDF4` y
  `numpy`, dependencias binarias pesadas que el proyecto hoy no tiene. Además
  habría que filtrar por máscara (códigos 10-15 y 30-35) y convertir los
  ángulos de barrido a lat/lng.
- Conclusión: es la única detección que llega en menos de 15 min, así que vale
  la pena como extra opcional (`pip install sismos-cl[goes]`) en una etapa
  posterior. No se implementó ahora porque no se podría probar sin esas
  dependencias. CONAF ya opera una capa `GOES_LAS_TABLAS` en su organización
  ArcGIS, de un incendio de 2024.

## 4. SENAPRED (cómo aparecen los incendios)

La fuente `senapred.py` (otro módulo) cubre SENAPRED en general. Para
incendios hay que saber esto:

- SENAPRED declara **Alerta Temprana Preventiva** (por región o comuna, por
  amenaza meteorológica de incendios), **Alerta Amarilla** y **Alerta Roja**
  «por incendio forestal» en comunas concretas, casi siempre nombrando el
  incendio de CONAF (p. ej. «Alerta Roja para la comuna de X por incendio
  forestal "Y"»). Las órdenes de evacuación salen por el SAE (mensajes de
  difusión celular) y por las cuentas oficiales.
- En las alertas de SENAPRED el nombre del incendio coincide con el `nombre`
  de CONAF. Para cruzar las dos fuentes sirven ese nombre y la comuna.
- Según el estudio del módulo de alertas, hoy no hay un canal público
  legible: el feed CAP del WMO Alert Hub solo trae mensajes de ejemplo, y
  senapred.cl usa una API privada.

## 5. Copernicus GWIS / EFFIS

- GWIS (<https://gwis.jrc.ec.europa.eu>) cubre el mundo; EFFIS es solo Europa
  y alrededores. Para Chile, sus «active fires» son los mismos focos MODIS y
  VIIRS de FIRMS, así que no detectan antes. Aportan **áreas quemadas**
  (perímetros diarios estimados con MODIS/VIIRS) y **peligro de incendio**
  (índice FWI con pronóstico de ECMWF).
- Datos abiertos de Copernicus, con atribución. Los servicios WMS/WFS sirven
  como capa de mapa o para análisis posterior, no para avisos. No se
  implementan.

## Archivos

- `sismos_cl/fuentes/conaf.py`, `sismos_cl/fuentes/firms.py`
- `tests/test_fuentes_incendios.py`, `tests/fixtures/incendios/`
- `scripts/probar_fuentes.py conaf firms`: prueba en vivo (no corre en CI).
