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
fuente más prioritaria (CSN > USGS > otras). Las reglas evalúan todos los
reportes del evento: basta que una fuente supere un umbral.

**Avisos.** Tipos `nuevo`, `actualizacion` (con `motivo`) y `aviso_omitido`.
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

**Backoff.** Tras `n` fallos seguidos, la fuente espera `intervalo × 2ⁿ`
(tope `backoff_max_s`, 15 min). Un éxito lo reinicia.

**Concurrencia.** El motor es el único escritor; un hilo propio y un candado
por paso. SQLite en WAL deja leer a otros hilos o procesos mientras escribe.
Las conexiones se abren por operación (o por paso) y siempre se cierran.

**Retención.** Reportes 90 días (por hora del sismo); avisos y alertas 24
meses. Los eventos se borran cuando ya no les quedan reportes ni avisos.
