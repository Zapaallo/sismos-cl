# sismos-cl

Sismos, tsunamis y alertas de emergencia de Chile en un solo flujo: lee las
fuentes públicas (CSN, USGS, PTWC/NOAA, SENAPRED), une los reportes de un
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

Por defecto el motor usa **CSN**, **USGS** y **PTWC**. Las demás (`dmc`,
`senapred`, `conaf`, `firms`, `shoa`) se activan por configuración
(`Config(fuentes=(...))` o `SISMOS_FUENTES=csn,usgs,ptwc,dmc`), o pasando las
instancias:

```python
from sismos_cl.fuentes.csn import FuenteCSN
from sismos_cl.fuentes.usgs import FuenteUSGS
from sismos_cl.fuentes.ptwc import FuentePtwc

motor = Motor(almacen, fuentes=[FuenteCSN(), FuenteUSGS(), FuentePtwc()], puntos=puntos)
```

Cualquier clase que implemente `Fuente.consultar(desde) -> Resultado`
(ver `sismos_cl/fuentes/base.py`) sirve como fuente.

Detalle de cada origen de datos: [docs/FUENTES_SISMOS.md](docs/FUENTES_SISMOS.md)
y [docs/FUENTES_ALERTAS.md](docs/FUENTES_ALERTAS.md).

### Atribución

Todo lo que muestres con datos del CSN debe citar: **Centro Sismológico
Nacional, Universidad de Chile** (`sismos_cl.fuentes.csn.ATRIBUCION`). Los
datos de USGS provienen del U.S. Geological Survey. `motor.salud()` incluye la
atribución de cada fuente.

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
- `motor.actualizar_puntos(puntos)` recalcula los eventos de las últimas 6 h y
  re-avisa solo donde crece el conjunto de afectados.
- La intensidad que acompaña a cada afectado es una **estimación** (ecuación
  de Allen, Wald y Worden 2012, calibrada para corteza activa), útil para
  ordenar, no para decidir. `geo.sigma_intensidad()` da su incertidumbre.

## Configuración

`Config` funciona sin variables de entorno. `Config.desde_entorno()` lee
`SISMOS_<CAMPO>` sobre los valores por defecto, por ejemplo:

```bash
SISMOS_RUTA_DB=/var/lib/sismos/sismos.db
SISMOS_CERCANO_MAGNITUD_MIN=4.5
SISMOS_CERCANO_RADIO_KM=200
SISMOS_REGIONAL_MAGNITUD_MIN=6.5
SISMOS_REGION_BBOX=-57,-17,-80,-66      # lat_min,lat_max,lng_min,lng_max
SISMOS_ANTIGUEDAD_MAX_MIN=60
SISMOS_INTERVALOS_S=csn:60,usgs:60
SISMOS_RETENCION_REPORTES_DIAS=90
SISMOS_RETENCION_AVISOS_MESES=24
SISMOS_FUENTES=csn,usgs,ptwc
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

Las pruebas no usan red: las fuentes reciben un cliente HTTP falso y el motor
un reloj controlado. Arquitectura: [docs/ARQUITECTURA.md](docs/ARQUITECTURA.md).

## Licencia

MIT. Ver [LICENSE](LICENSE).
