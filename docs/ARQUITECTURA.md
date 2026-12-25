# Arquitectura

```
fuentes/*  ──consultar(desde)──▶  motor  ──una transacción por paso──▶  almacen (SQLite)
 (CSN, USGS,                         │                                     │
  PTWC, ...)                         ├─ correlacion: reportes → eventos    ├─ reportes
                                     ├─ reglas: evento × puntos → decisión ├─ eventos
                                     └─ suscriptores (al_avisar,           ├─ avisos (id creciente, acuse)
                                        al_alertar), fuera de la           ├─ alertas (ciclo CAP)
                                        transacción                        └─ salud_fuentes
```

## Módulos

| Módulo | Qué hace |
|---|---|
| `modelos` | `Reporte` (un sismo según una fuente), `Alerta` (alerta oficial estilo CAP), `Area`. Horas siempre UTC. |
| `fuentes/base` | Contrato `Fuente.consultar(desde) -> Resultado`; `FuenteNoDisponible`. |
| `transporte` | GET con urllib (`ClienteHttp`) y `CacheCondicional` (ETag / Last-Modified → 304). Inyectable. |
| `fuentes/csn`, `fuentes/usgs` | Sismos. CSN: catálogo HTML diario; USGS: feeds GeoJSON. |
| `geo` | Haversine, distancia hipocentral, `Region` (bbox/polígono), intensidad estimada. |
| `correlacion` | Agrupa reportes de fuentes distintas en eventos; ids de evento estables. Funciones puras. |
| `reglas` | `PuntoInteres`, `ConfigReglas`, `evaluar()` y `motivo_actualizacion()`. Funciones puras. |
| `relevancia` | `afectados_de_alerta()`: qué puntos de interés toca una alerta oficial (círculo, polígono o nombre de región/comuna, con margen por tipo). Función pura; el servicio la aplica al difundir cada alerta. |
| `focos` | Enlaza focos satelitales (FIRMS) con incendios oficiales (CONAF) cercanos en tiempo y espacio: `extra.confirmado_por` en el foco y `extra.focos_satelitales` en el incendio; enlaces en la tabla `enlaces_focos`. Ver docs/FUENTES_INCENDIOS.md. |
| `division` | `comuna_de(lat, lng)` y `geometria_comuna(nombre)`: límites comunales (BCN, simplificados, `datos/comunas.geojson`) con punto en polígono propio e índice por grilla; carga perezosa, solo stdlib. Lo usa `relevancia` para alertas que solo nombran comunas o regiones. |
| `almacen` | SQLite: esquema, `Sesion` (escrituras de un paso) y lecturas para consumidores. |
| `motor` | Planifica fuentes (intervalo, backoff, `desde`), orquesta y notifica. |
| `config` | `Config` dataclass + `desde_entorno()` (`SISMOS_*`). |

## Decisiones

**Correlación recalculable.** Cada paso guarda los reportes; solo los que
cambian (hora, posición, magnitud, profundidad, tsunami) son "semillas". Se
toma su vecindario (reportes a ≤ 90 s, más los que compartían evento con
ellos, cerrado transitivamente) y se reagrupa desde cero con un algoritmo
aglomerativo determinista con enlace completo:

- dos reportes de la misma fuente nunca comparten grupo;
- todos los pares del grupo cumplen |Δt| ≤ 90 s, distancia ≤ 150 km y |ΔM| ≤ 1.0;
- los pares más parecidos se unen primero (una réplica a 60 s queda aparte).

Luego `asignar_eventos` conserva los ids: cada evento queda con el grupo que
tiene más de sus reportes (empate: el de mayor prioridad de fuente). Un evento
que pierde todos sus reportes queda con `reemplazado_por`; sus avisos siguen
contando para el evento que lo absorbió, así una fusión no repite avisos.

**Cambios de id (USGS).** Al guardar, un reporte cuyo id o `ids_alternos`
coincide con uno ya guardado de la misma fuente reemplaza esa fila y hereda su
evento.

**Valores mostrados vs. decisión.** El evento muestra los valores de la
fuente más prioritaria (CSN > GFZ > USGS > EMSC > otras; un reporte con
`autoridad="CSN"` va justo detrás del CSN). Las reglas evalúan todos los
reportes del evento: basta que una fuente supere un umbral.

**Avisos.** Tipos `nuevo`, `actualizacion` (con `motivo`), `aviso_omitido`
y `cancelacion` (con `referencias` a los avisos que anula). Un `nuevo` exige
que el sismo tenga ≤ 60 min; las actualizaciones y cancelaciones valen hasta
6 h (`max_edad_actualizacion_min`).
El id es `AUTOINCREMENT`: nunca retrocede ni se reutiliza tras purgar, así un
cliente SSE se pone al día con `avisos(despues_de=Last-Event-ID)`.

**Ponerse al día.** Cada fuente guarda `cubierto_hasta` (hora del último
éxito). El motor le pide `desde = cubierto_hasta − margen` (tope 7 días). La
CSN lee entonces todos los días desde esa fecha; USGS elige el feed del día,
la semana o el mes. Si algo falla al procesar, la transacción se deshace y
`cubierto_hasta` no avanza.

**Avisos omitidos.** Un evento que supera la antigüedad máxima no avisa. Se
registra `aviso_omitido` (una vez) solo si alguna de sus fuentes ya había
tenido su primer éxito cuando ocurrió el sismo; lo anterior a la instalación
no cuenta como omitido.

**Retiros (falsos positivos).** Una fuente puede declarar
`Resultado.ventana_desde`: su lista está completa desde esa hora (CSN: inicio
del primer día leído; USGS: período del feed menos 10 min). Cada reporte
guardado de esa ventana que no vuelve suma una ausencia; con 3 seguidas (o
`eliminado=True`, p. ej. USGS `status=deleted`) queda retirado y fuera de la
correlación. Si un evento se queda sin reportes vivos se marca
`retractado_en` y, si se había avisado, se emite `cancelacion`. Si el reporte
reaparece, vuelve a la correlación.

**Cambio de puntos.** `Motor.actualizar_puntos()` (o un origen de puntos que
cambia entre recargas) reevalúa los eventos vigentes de las últimas 6 h que ya
tenían aviso y emite `actualizacion` (motivo `afectados`) solo si el conjunto
de afectados crece.

**Confirmación.** `correlacion.confirmacion(grupo)` da `preliminar`,
`informado` o `confirmado`; se guarda en `eventos.confirmacion` y en cada
aviso (con `magnitud_mostrada`). El motor marca `descartado` los eventos
retractados y los preliminares de una sola fuente sin corroborar en
`descartar_preliminar_min`, siempre que otra fuente sísmica haya seguido
funcionando en ese plazo. La salud de las fuentes se lleva por el nombre
configurado (`emsc_ws`), que puede diferir de `Reporte.fuente` (`emsc`).

**Fuentes.** `motor.FUENTES_DISPONIBLES` registra las fuentes por nombre;
`Config.fuentes` elige cuáles crea `fuentes_por_defecto` (EMSC, USGS, GFZ y
PTWC por defecto, más `emsc_ws` si hay `websockets`). La CSN es opcional por
sus términos de uso: activarla emite una advertencia una vez por proceso. Las alertas oficiales pasan por el mismo ciclo: se guardan en
`alertas` con su ciclo CAP y llegan a `al_alertar`.

**Backoff.** Tras `n` fallos seguidos, la fuente espera `intervalo × 2ⁿ`
(tope `backoff_max_s`, 15 min). Un éxito lo reinicia.

**Concurrencia.** El motor es el único escritor; un hilo propio y un candado
por paso. SQLite en WAL deja leer a otros hilos o procesos mientras escribe.
Las conexiones se abren por operación (o por paso) y siempre se cierran.

**Retención.** Reportes 90 días (por hora del sismo); avisos y alertas 24
meses. Los eventos se borran cuando ya no les quedan reportes ni avisos.
