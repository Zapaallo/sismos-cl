# sismos-cl

Sismos, tsunamis y alertas de emergencia de Chile en un solo flujo: lee las
fuentes públicas (CSN, EMSC, GFZ, USGS, PTWC/NOAA, SENAPRED), une los reportes de un
mismo evento, decide qué es relevante para tus puntos de interés y entrega
los avisos.

Estado: en desarrollo (0.1). Python ≥ 3.11, sin dependencias de terceros
(solo `tzdata` en Windows).

> **Importante.** Esta librería no reemplaza los canales oficiales. En Chile
> el SHOA declara la amenaza de tsunami y SENAPRED ordena las evacuaciones.
> Lo que produce sismos-cl es un aviso complementario.

## Instalación

```bash
pip install -e .            # desde el repositorio
pip install -e ".[dev]"     # con pytest y ruff
```

## Uso rápido

```python
from sismos_cl import Almacen, Config, Motor, PuntoInteres

puntos = [
    PuntoInteres("stgo", "Santiago", -33.45, -70.66),
    PuntoInteres("valpo", "Valparaíso", -33.05, -71.62, etiquetas={"costero": True}),
    # Umbral y radio propios para un punto sensible:
    PuntoInteres("lab", "Laboratorio", -36.82, -73.05, magnitud_min=4.0, radio_km=300),
]

config = Config(ruta_db="sismos.db")          # o Config.desde_entorno()
motor = Motor(Almacen(config.ruta_db), puntos=puntos, config=config)

@motor.suscribir_avisos
def al_avisar(aviso: dict) -> None:
    print(aviso["tipo"], aviso["regla"], f"M{aviso['magnitud']}", aviso["lugar"])
    for a in aviso["afectados"]:
        print("  ", a["nombre"], a["distancia_hipocentral_km"], "km")

motor.iniciar()     # hilo en segundo plano; motor.detener() para parar
```

También se puede llamar `motor.paso()` a mano (por ejemplo desde un
planificador propio) y leer lo guardado:

```python
almacen = motor.almacen
almacen.eventos(desde=...)               # eventos con su último aviso
almacen.avisos(despues_de=ultimo_id)     # ponerse al día (Last-Event-ID de SSE)
almacen.acusar_aviso(aviso_id, "operador", ahora)
almacen.alertas(solo_vigentes=True)      # alertas oficiales vigentes
motor.salud()                            # estado de cada fuente
```

### Fuentes

Por defecto el motor usa **EMSC**, **USGS**, **GFZ** y **PTWC**, más el
websocket de EMSC (`emsc_ws`) si está instalada la biblioteca `websockets`
(`pip install "sismos-cl[tiempo-real]"`; se apaga con `emsc_ws_auto=False`).
Las demás (`csn`, `dmc`, `senapred`, `senapred_telegram`, `conaf`, `firms`, `shoa`) se activan por
configuración (`Config(fuentes=(...))` o `SISMOS_FUENTES=csn,emsc,usgs,gfz,ptwc`),
o pasando las instancias:

> **CSN es opcional.** Sus datos son de uso libre solo con fines académicos y
> de divulgación; cualquier otro uso requiere autorización escrita del CSN
> (ver [docs/FUENTES_SISMOS.md](docs/FUENTES_SISMOS.md) §1.4). Al activar
> `csn` por configuración el motor lo recuerda con una advertencia en el log.
> Aun sin la fuente `csn`, las soluciones del CSN llegan vía EMSC
> (`autoridad="CSN"`) y deben citarse al CSN.

```python
from sismos_cl.fuentes.gfz import FuenteGFZ
from sismos_cl.fuentes.usgs import FuenteUSGS
from sismos_cl.fuentes.ptwc import FuentePtwc

motor = Motor(almacen, fuentes=[FuenteUSGS(), FuenteGFZ(), FuentePtwc()], puntos=puntos)
```

Cualquier clase que implemente `Fuente.consultar(desde) -> Resultado`
(ver `sismos_cl/fuentes/base.py`) sirve como fuente.

Detalle de cada origen de datos: [docs/FUENTES_SISMOS.md](docs/FUENTES_SISMOS.md)
y [docs/FUENTES_ALERTAS.md](docs/FUENTES_ALERTAS.md).

### Términos y autorizaciones

**Datos de terceros.** sismos-cl es software MIT: la licencia cubre solo el código. Los datos
sísmicos pertenecen a quien los publica, y quien despliega el servicio debe respetar sus términos:

| Fuente | Términos | Atribución obligatoria | ¿Uso corporativo? |
|---|---|---|---|
| CSN (`csn`) | [Uso de datos](https://www.sismologia.cl/accesos/uso-de-datos.html): libre solo con fines académicos y de divulgación | "Centro Sismológico Nacional, Universidad de Chile" | **Requiere aprobación expresa y por escrito del CSN** (ver borrador de solicitud en [docs/FUENTES_SISMOS.md](docs/FUENTES_SISMOS.md) §1.4). Sin ella, deja `csn` fuera de `fuentes` |
| EMSC (`emsc`, `emsc_ws`) | [CC BY 4.0](https://seismicportal.eu/terms.html) | "EMSC-CSEM SeismicPortal, https://www.seismicportal.eu" | Sí, citando. Los eventos con `autoridad="CSN"` son soluciones del CSN: cita también al CSN |
| GFZ GEOFON (`gfz`) | [CC BY 4.0](https://geofon.gfz.de/eqinfo/faq/) | "GEOFON, GFZ Helmholtz Centre for Geosciences" | Sí, citando. Máximo una consulta por minuto |
| USGS (`usgs`) | Dominio público | "U.S. Geological Survey" (recomendada) | Sí |
| NOAA PTWC (`ptwc`) | Dominio público | "NOAA/NWS Pacific Tsunami Warning Center" (recomendada) | Sí. La autoridad de tsunami en Chile es SHOA/SENAPRED |
| SHOA / SNAM (`shoa`) | Sin términos de uso publicados para snamchile.cl; su `robots.txt` permite todo (no se usa shoa.cl, que lo prohíbe). Solo responde desde Chile | "SHOA - SNAM" (recomendada) | Sin verificar: no hay licencia explícita. Consulta moderada (portada cada 60 s, cada boletín una vez) |
| SENAPRED Telegram (`senapred_telegram`) | Vista web pública del canal oficial (`t.me/s/SenapredChile`); términos de Telegram | "SENAPRED (canal oficial de Telegram)" | Sin verificar. Texto libre: la extracción es heurística y se debe enlazar el mensaje original |

| Límites comunales (`sismos_cl/datos/comunas.geojson`, empaquetado) | [BCN, Mapas vectoriales](https://www.bcn.cl/siit/mapas_vectoriales): "pueden usar libremente esta información, señalando como fuente a la Biblioteca del Congreso Nacional de Chile"; material referencial, sin precisión geodésica | "Biblioteca del Congreso Nacional de Chile (BCN)" | Sí, citando. Versión simplificada (~400 m); detalle en [sismos_cl/datos/ATRIBUCION.md](sismos_cl/datos/ATRIBUCION.md) |

El repositorio no redistribuye catálogos: los fixtures de prueba son unos pocos registros con su
atribución o datos sintéticos. Ninguna fuente de este paquete es un sistema de alerta temprana;
ante un sismo mayor o una alerta de tsunami, sigue las instrucciones de SENAPRED y del SHOA.

`motor.salud()` incluye la atribución de cada fuente.

## Reglas

| Regla | Cuándo | Afectados |
|---|---|---|
| `cercano` | M ≥ 4.5 a ≤ 200 km de algún punto (umbral y radio por punto; distancia hipocentral) | todos los puntos dentro del radio, con distancia |
| `regional` | M ≥ 6.5 con epicentro dentro de la región (por defecto Chile continental; bbox o polígono) | — |
| `tsunami` | la fuente marca posible tsunami (bandera `tsunami` de USGS) | puntos con etiqueta `costero` |

- Basta que **una** fuente supere el umbral.
- Un evento más viejo que 60 min al detectarlo no avisa: queda como
  `aviso_omitido` si alguna fuente ya estaba vigilando cuando ocurrió (típico
  tras un corte), para mostrar "posibles avisos omitidos".
- Se re-avisa como `actualizacion` si aparece una regla nueva, sube el nivel
  (menor < moderado 5 < fuerte 6 < mayor 7 < gran 8), la magnitud sube ≥ 0.5
  o crece el conjunto de puntos afectados. Las actualizaciones siguen hasta
  6 h después del sismo (`max_edad_actualizacion_min`): las revisiones de
  magnitud suelen llegar tarde.
- Si todas las fuentes retiran un evento (no vuelve en 3 consultas seguidas,
  o USGS lo marca `deleted`) se emite un aviso `cancelacion` con
  `referencias` a los avisos que anula (solo dentro de esas 6 h).
- Cada evento lleva un estado de **confirmación**: `preliminar` (solo
  soluciones automáticas), `informado` (solución del CSN vista vía EMSC),
  `confirmado` (reporte del CSN o solución revisada de USGS/GFZ) o
  `descartado`. Un preliminar de una sola fuente que ninguna otra fuente
  sísmica corrobora en 20 min se descarta y, si se había avisado, se cancela
  (motivo `no_confirmado`). Al confirmarse, si la magnitud mostrada cambia
  ≥ 0.3 cruzando un umbral, se emite `actualizacion` (motivo `confirmacion`).
  La prioridad para mostrar es CSN > GFZ > USGS > EMSC; un reporte de EMSC con
  `autoridad="CSN"` cuenta como del CSN si no hay reporte propio del CSN.
- `motor.actualizar_puntos(puntos)` recalcula los eventos de las últimas 6 h y
  re-avisa solo donde crece el conjunto de afectados.
- La intensidad que acompaña a cada afectado es una **estimación** (ecuación
  de Allen, Wald y Worden 2012, calibrada para corteza activa), útil para
  ordenar, no para decidir. `geo.sigma_intensidad()` da su incertidumbre.

## Servicio HTTP

Opcional (`pip install "sismos-cl[servicio]"`): API de lectura, acuse de
avisos, stream en vivo (SSE con `Last-Event-ID`) y webhooks firmados, sobre el
mismo motor y la misma base.

```bash
sismos-cl servir --host 127.0.0.1 --port 8000
```

Detalle de endpoints, autenticación y configuración: [docs/SERVICIO.md](docs/SERVICIO.md).
Desde código, las mismas lecturas están en `Almacen.listar_eventos()` (con
paginación por cursor), `Almacen.avisos_de_evento()`, `Almacen.aviso()`,
`Almacen.avisos(despues_de=...)` y `Motor.puntos`.

## Configuración

`Config` funciona sin variables de entorno. `Config.desde_entorno()` lee
`SISMOS_<CAMPO>` sobre los valores por defecto, por ejemplo:

```bash
SISMOS_RUTA_DB=/var/lib/sismos/sismos.db
SISMOS_CERCANO_MAGNITUD_MIN=4.5
SISMOS_CERCANO_RADIO_KM=200
SISMOS_REGIONAL_MAGNITUD_MIN=6.5
SISMOS_REGION_BBOX=-57,-17,-80,-66      # lat_min,lat_max,lng_min,lng_max
SISMOS_REGION_GUARDADO=-57,-17,-80,-66  # opcional: no guardar sismos fuera (por defecto se guarda todo)
SISMOS_ANTIGUEDAD_MAX_MIN=60
SISMOS_INTERVALOS_S=csn:60,usgs:60
SISMOS_RETENCION_REPORTES_DIAS=90
SISMOS_RETENCION_AVISOS_MESES=24
SISMOS_FUENTES=emsc,usgs,gfz,ptwc        # agrega csn solo con autorización del CSN
SISMOS_EMSC_WS_AUTO=1
SISMOS_DESCARTAR_PRELIMINAR_MIN=20
SISMOS_MAX_EDAD_ACTUALIZACION_MIN=360
```

La lista completa de campos está en `sismos_cl/config.py`.

## Desarrollo

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"      # Windows: .venv\Scripts\pip
.venv/bin/python -m pytest -q
.venv/bin/ruff check .
```

Los límites comunales se regeneran con `pip install -e ".[generar-datos]"` y
`python scripts/generar_comunas.py` (descarga el shapefile oficial de la BCN).

Las pruebas no usan red: las fuentes reciben un cliente HTTP falso y el motor
un reloj controlado. Arquitectura: [docs/ARQUITECTURA.md](docs/ARQUITECTURA.md).

## Licencia

MIT. Ver [LICENSE](LICENSE). Los límites comunales empaquetados
(`sismos_cl/datos/comunas.geojson`) son una obra derivada de los mapas
vectoriales de la Biblioteca del Congreso Nacional de Chile y conservan sus
condiciones de uso (citar la fuente): ver
[sismos_cl/datos/ATRIBUCION.md](sismos_cl/datos/ATRIBUCION.md).
