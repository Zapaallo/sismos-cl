# Servicio HTTP

Servicio opcional sobre el motor: API de lectura, acuse de avisos, stream en
vivo (Server-Sent Events) y webhooks firmados. Es un extra: el núcleo de la
librería sigue sin dependencias de terceros.

```bash
pip install "sismos-cl[servicio]"        # fastapi + uvicorn
sismos-cl servir --host 127.0.0.1 --port 8000
# o: python -m sismos_cl servir
```

Desde código:

```python
from sismos_cl import Config
from sismos_cl.servicio import crear_app

app = crear_app(Config.desde_entorno(), puntos_provider=mis_puntos, autenticar=mi_autenticador)
# uvicorn.run(app, host="127.0.0.1", port=8000)
```

`crear_app` arma el `Motor` (fuentes por defecto) y lo arranca y detiene con
la app. También acepta `motor=` ya armado (con `iniciar_motor=False` se llama
`motor.paso()` a mano, útil en pruebas). Otras opciones:

- `documentacion=None|True|False`: `/docs`, `/redoc` y `/openapi.json`. Por
  defecto se publican solo si no hay autenticación (ni `autenticar` ni
  `SISMOS_TOKEN`); con autenticación quedan ocultas (404) salvo `True`.
- `acuse_por_usuario=True`: el acuse queda siempre a nombre del usuario
  autenticado (`str(usuario)`); se ignora `por` del cuerpo.

Las fuentes con hilo propio (el websocket de EMSC, `emsc_ws`) no conectan al
crearse: arrancan con el motor (`Motor.iniciar`, o en su primera consulta) y
se detienen con él.

### Montar dentro de otra app FastAPI

Una sub-app montada con `mount()` no ejecuta su propio *lifespan*: la app
anfitriona debe correr el de sismos-cl con `ciclo_de_vida(app)`, y avisar
el apagado con `cerrar_streams(app)` para que los streams SSE abiertos no
retengan al servidor:

```python
from contextlib import asynccontextmanager
from fastapi import FastAPI
from sismos_cl import Config
from sismos_cl.servicio import cerrar_streams, ciclo_de_vida, crear_app

sismos = crear_app(Config.desde_entorno(), autenticar=mi_autenticador, acuse_por_usuario=True)

@asynccontextmanager
async def lifespan(anfitriona: FastAPI):
    async with ciclo_de_vida(sismos):     # motor, webhooks, SSE y salud
        yield

anfitriona = FastAPI(lifespan=lifespan)
anfitriona.mount("/sismos", sismos)
```

- `ciclo_de_vida(app)` es un *context manager* asíncrono e idempotente (si
  la app ya lo inició, no hace nada).
- `cerrar_streams(app)` es seguro desde cualquier hilo. Con uvicorn,
  llamarlo desde `handle_exit` de una subclase de `uvicorn.Server` (como hace
  `sismos-cl servir`); si no, uvicorn espera a que los streams terminen solos
  hasta agotar `timeout_graceful_shutdown`.
- La autenticación no depende de la ruta de montaje (`root_path`).
- El estado queda en `app.state`: `motor`, `registro`, `webhooks`,
  `difusor`, `puente`, `salud` (función) y `ciclo_de_vida`.

> El servicio no reemplaza los canales oficiales: en Chile el SHOA declara la
> amenaza de tsunami y SENAPRED ordena las evacuaciones.

## Otros comandos

| Comando | Qué hace |
|---|---|
| `sismos-cl consultar [--horas 24] [--min-magnitud M] [--db RUTA] [--puntos ARCHIVO]` | Una pasada del motor (base temporal si no se da `--db`) y lista los eventos, avisos y alertas. |
| `sismos-cl probar-fuentes [csn usgs ptwc ...] [--detalle]` | Consulta cada fuente una vez (peticiones reales) y muestra si responde. |

## Configuración

La librería se configura con `SISMOS_<CAMPO>` (ver `sismos_cl/config.py`;
p. ej. `SISMOS_RUTA_DB`). El servicio agrega:

| Variable | Por defecto | Qué hace |
|---|---|---|
| `SISMOS_TOKEN` | — | Token *bearer* estático (ver [Autenticación](#autenticación)). |
| `SISMOS_PUNTOS` | — | Archivo JSON o CSV con los puntos de interés. Se relee cada `SISMOS_RECARGA_PUNTOS_S`. |
| `SISMOS_WEBHOOKS` | — | URLs separadas por coma. |
| `SISMOS_WEBHOOK_SECRETO` | — | Secreto HMAC. **Obligatorio** si hay webhooks: no se envían sin firma. |
| `SISMOS_WEBHOOK_REDES_PERMITIDAS` | — | CIDR no públicos a los que sí se puede enviar (p. ej. `10.0.0.0/8`); ver [Webhooks](#webhooks). |
| `SISMOS_SSE_KEEPALIVE_S` | 20 | Segundos entre comentarios *keepalive*. |
| `SISMOS_SSE_COLA_MAX` | 256 | Eventos pendientes por cliente antes de desconectarlo. |
| `SISMOS_SSE_DURACION_MAX_S` | 0 | Cierra cada conexión SSE tras N segundos (0 = nunca). |
| `SISMOS_SSE_TOKEN_EN_URL` | 0 | Con `1`, acepta `?token=` en `/stream` (el `EventSource` del navegador no manda cabeceras). |
| `SISMOS_SALUD_CADA_S` | 30 | Cada cuánto se revisa la salud (evento `salud`) y se reconcilia el registro del servicio. |
| `SISMOS_CORS_ORIGENES` | — | Orígenes permitidos por CORS, separados por coma (sin esto no se envían cabeceras CORS). |
| `SISMOS_HOST`, `SISMOS_PORT` | 127.0.0.1, 8000 | Para `servir`. |
| `SISMOS_PROXIES` | 127.0.0.1 | IPs del proxy cuyas `X-Forwarded-*` acepta uvicorn. |

### Puntos de interés

`puntos_provider` (lista o función) manda sobre `SISMOS_PUNTOS`. Formatos:

```json
[{"id": "stgo", "nombre": "Santiago", "lat": -33.45, "lng": -70.66},
 {"id": "valpo", "nombre": "Valparaíso", "lat": -33.05, "lng": -71.62,
  "radio_km": 150, "magnitud_min": 4.0, "etiquetas": {"costero": true}}]
```

```csv
id,nombre,lat,lng,magnitud_min,radio_km,costero
stgo,Santiago,-33.45,-70.66,,,no
valpo,Valparaíso,-33.05,-71.62,4.0,150,si
```

En CSV las columnas extra van a `etiquetas` (`si/no`, `1/0`, `true/false` se
leen como booleanos). Separador `,` o `;`; se acepta el BOM de Excel. Si el
archivo queda inválido, el motor sigue con la última lista buena y `/salud`
marca `puntos_error`.

Etiquetas opcionales `region` y `comuna` (o `regiones`/`comunas`; varias en un
texto separadas por `|`, o una lista en JSON): sirven para marcar el punto
como afectado por alertas que solo nombran la región o comuna (SENAPRED y su
canal de Telegram). Se comparan sin tildes ni mayúsculas y sin "Región de" /
"Comuna de" (`Región del Biobío` = `biobio`). Son opcionales: si faltan, se
deducen de `lat`/`lng` con los límites comunales empaquetados
(`sismos_cl.division`). Póngalas solo si quiere forzar una comuna o región
distinta a la de las coordenadas. Ver "Relevancia de alertas".

## Endpoints

Todas las respuestas son JSON; las horas son ISO 8601 UTC
(`2026-10-07T15:46:14.000Z`).

| Método y ruta | Parámetros | Respuesta |
|---|---|---|
| `GET /salud` | — | Estado del servicio y de cada fuente. Siempre abierto y siempre 200 mientras el proceso vive. |
| `GET /eventos` | `horas` (24), `min_magnitud`, `bbox` (`lat_min,lat_max,lng_min,lng_max`), `limite` (100, máx. 500), `cursor` | `{"eventos": [...], "siguiente": "<cursor>" \| null}` |
| `GET /eventos/{id}` | — | El evento con `reportes` (uno por fuente) y `avisos`. 404 si no existe. |
| `GET /avisos` | `desde_id`, `limite` (100, máx. 500), `sin_acusar` | `{"avisos": [...], "ultimo_id": N}` |
| `POST /avisos/{id}/acuse` | cuerpo `{"por": "nombre"}` (opcional) | 200 `{"id", "acusado": true, "acusado_por", "acusado_en"}`; 404 no existe; 409 ya acusado (se conserva el primer acuse) |
| `GET /alertas` | `vigentes` (true), `tipo` (`tsunami`, `evacuacion`, `emergencia`, `incendio`, `meteorologica`, `otra`), `fuente` (una o varias separadas por coma, p. ej. `senapred,senapred_eventos`), `limite` | `{"alertas": [...]}` |
| `GET /stream` | `desde` (cursor), `token` | Server-Sent Events (abajo). |

- **`/eventos`**: del más reciente al más antiguo, sin los eventos absorbidos
  por otro al reagrupar. `min_magnitud` compara con la magnitud **máxima**
  entre fuentes. `bbox` filtra por el epicentro mostrado (mismo orden que
  `SISMOS_REGION_BBOX`; no cruza el antimeridiano; inválido → 400). `cursor`
  es opaco: se pasa el `siguiente` de la página anterior (con los mismos
  `horas`, `min_magnitud` y `bbox`). Para no guardar siquiera lo de fuera de
  una zona, ver `SISMOS_REGION_GUARDADO` en la configuración de la librería
  (por defecto se guarda todo). Cada evento trae su
  último aviso en `aviso` (o `null`).
- **`/avisos`**: sin `desde_id`, los `limite` más recientes (del más nuevo al
  más antiguo); con `desde_id`, los posteriores en orden creciente (para
  ponerse al día). `ultimo_id` es el último id asignado al momento de la
  consulta (la lista nunca trae avisos posteriores a él); para paginar, usar
  como `desde_id` el id del último aviso recibido, no `ultimo_id`.
- Los ids van de 1 a 2⁶³−1; fuera de ese rango la respuesta es 422.
- **`/alertas?fuente=`**: filtra por fuente. Para reutilizar lo que publica
  SENAPRED: activar las fuentes (`SISMOS_FUENTES=emsc,usgs,gfz,ptwc,senapred,senapred_eventos`)
  y consultar `GET /alertas?fuente=senapred` (alertas de senapred.cl/alertas)
  o `?fuente=senapred_eventos` (informes de senapred.cl/eventos). Para
  recibirlas en vez de consultar: `GET /stream` (evento `alerta`) o webhooks.
- **`/salud`**: `estado` es `iniciando` (ninguna fuente respondió aún),
  `ok` o `degradado` (alguna fuente lleva más de 3 intervalos sin éxito).
  Los mensajes de error de las fuentes se muestran redactados (credenciales
  en la URL, *query strings*, segmentos de ruta con pinta de clave, valores de
  `SISMOS_TOKEN`/`SISMOS_WEBHOOK_SECRETO`/`SISMOS_FIRMS_MAP_KEY`). Nunca
  incluye tokens ni secretos. Cada fuente trae además `frescura`
  (`{"estado": "sin_datos"|"fresca"|"atrasada"|"vieja", "edad_s", ...}`):
  juzga la **antigüedad** del último éxito contra el intervalo esperado de la
  fuente (atrasada > 3×, vieja > 10×), complementando `atrasada`.
  `motor_activo` indica si el hilo del motor vive
  (lo usa el `HEALTHCHECK` de Docker). `atribuciones` lista, sin repetir, el
  texto que se debe citar por cada fuente activa
  (`[{"fuentes": ["emsc", "emsc_ws"], "atribucion": "..."}]`), para el pie de
  una UI; lo mismo da `motor.atribuciones()` o
  `sismos_cl.fuentes.atribuciones(fuentes)`.

Campos de un aviso: `id`, `evento`, `tipo` (`nuevo`, `actualizacion`,
`aviso_omitido`, `cancelacion`, más los que agregue la librería), `motivo`,
`creado_en`, `reglas`, `regla` (la principal), `nivel`, `magnitud`,
`magnitud_mostrada`, `confirmacion`, `hora`, `lat`, `lng`, `profundidad_km`,
`lugar`, `fuente`, `fuentes`, `tsunami`, `afectados` (`[{punto_id, nombre,
distancia_km, distancia_hipocentral_km, motivos, intensidad_estimada}]`),
`referencias` (en una `cancelacion`: los ids de los avisos que retira),
`acusado_por`, `acusado_en`. El significado de cada campo está en
`sismos_cl/almacen.py`; los clientes deben ignorar campos que no conozcan.

Campos de una alerta: `id`, `fuente`, `identificador`, `tipo`, `estado`
(`vigente`, `actualizacion`, `cancelada`), `nivel`, `titulo`, `descripcion`,
`emitida`, `vigente_hasta`, `referencias`, `areas`, `url`, `extra`,
`recibida_en`, `modificada_en`, `cancelada_en`, `reemplazada_por`, más
campos calculados por el servicio (en `GET /alertas`, el evento SSE `alerta`
y los webhooks):

- `afectados`: `[{punto_id, nombre, distancia_km, motivos}]`, los puntos de
  interés a los que la alerta les importa, ordenados por distancia (máximo
  `SISMOS_RELEVANCIA_MAX_AFECTADOS`, 20). Mismos nombres que en un aviso, sin
  los campos sísmicos (`distancia_hipocentral_km`, `intensidad_estimada`).
  `distancia_km` es la distancia al **área** de la alerta (0 = dentro) o
  `null` si coincide solo por nombre de región (o de una comuna que no está
  en los límites comunales). `motivos`: `circulo`, `poligono`,
  `region`, `comuna`. Lista vacía si no afecta a ninguno.
- `relevante`: `afectados` no está vacío. **Siempre `false` en un foco
  satelital (FIRMS)**: un foco nunca es para notificar.
- `confirmada`: `false` en un foco satelital (FIRMS, confirmado o no) y en
  cualquier alerta que la fuente marque no confirmada
  (`extra.confirmado == false`); `true` en el resto. Así un cliente no
  necesita conocer cada fuente: notifica solo lo `confirmada` y `relevante`.
- `preliminar`: `true` en un foco satelital aún no confirmado por un
  incendio oficial; `false` en el resto.
- `confirmado_por` (solo en focos confirmados): el incendio oficial que lo
  confirmó, `{"fuente": "conaf", "identificador": "conaf-123", "titulo":
  "...", "distancia_km": 0.8}` (igual que `extra.confirmado_por`).

Validación del dato (señales **advisory**: marcan, no ocultan la alerta):

- `geografia_valida`: `false` si la alerta nombra una región o comuna que no
  existe en los límites oficiales (señal de que la fuente cambió o se parseó
  mal); entonces trae `geografia` con `regiones_desconocidas` y
  `comunas_desconocidas`. Las zonas marítimas sin región/comuna (DIRECTEMAR)
  son válidas (no hay qué comprobar).
- `sana`: `false` si algún valor es incoherente; entonces `sanidad` lista los
  reparos (hora de emisión en el futuro, `vigente_hasta` anterior a `emitida`,
  coordenada fuera de Chile, nivel desconocido para el tipo, título vacío).
  Los reparos quedan además en el log del servicio.
- `respaldada_por_sismo` y `respaldo_sismico` (solo en `tipo=tsunami`): si hay
  un sismo reciente (≈ M6+ dentro de ±3 h de la emisión del aviso, cruzando el
  catálogo de eventos del propio servicio) que respalde el aviso, con
  `{"evento_id", "magnitud", "distancia_km", "delta_min"}`. No es una condición
  para publicar: un aviso sin sismo correlacionado igual se entrega.

Un cliente que solo quiera lo fiable puede exigir `confirmada`, `relevante`,
`sana` y `geografia_valida`.

Un incendio oficial con focos satelitales enlazados trae además
`extra.focos_satelitales` = `{"ids": [...], "cantidad": n,
"primera_deteccion": "<ISO UTC>", "fuente": "firms"}`: la primera detección
satelital sirve para decir «detectado por satélite a las HH:MM». Cuando se
enlaza un foco, el foco y el incendio se reescriben (nueva `modificada_en`) y
salen otra vez por SSE y webhooks. Criterio y parámetros
(`SISMOS_FOCOS_DISTANCIA_KM` 3, `SISMOS_FOCOS_VENTANA_ANTES_H` 24,
`SISMOS_FOCOS_VENTANA_DESPUES_H` 6) en `docs/FUENTES_INCENDIOS.md`.

En el evento SSE y el webhook, `afectados` se calcula con los puntos vigentes
al registrar esa versión de la alerta (queda fijo en el registro y se repite
igual al ponerse al día); en `GET /alertas`, con los puntos vigentes al
consultar.

```json
{"id": 12, "fuente": "conaf", "identificador": "conaf-123", "tipo": "incendio",
 "estado": "vigente", "nivel": "en combate", "titulo": "Incendio forestal «Ejemplo», Quilpué, Valparaíso",
 "emitida": "2026-01-15T18:20:00Z", "vigente_hasta": null, "referencias": [],
 "areas": [{"descripcion": "Quilpué, Valparaíso", "poligonos": [], "circulos": [[-33.05, -71.48, 0.8]],
            "regiones": ["Valparaíso"], "comunas": ["Quilpué"]}],
 "url": "...", "extra": {"superficie_ha": 200.0, "...": "..."},
 "recibida_en": "2026-01-15T18:25:03Z", "modificada_en": "2026-01-15T18:25:03Z",
 "cancelada_en": null, "reemplazada_por": null,
 "afectados": [{"punto_id": "valpo", "nombre": "Valparaíso", "distancia_km": 12.2, "motivos": ["circulo"]}],
 "relevante": true, "confirmada": true, "preliminar": false}
```

### Relevancia de alertas

`sismos_cl.relevancia.afectados_de_alerta(alerta, puntos, cfg)` (función
pura; acepta un `Alerta` o su dict) decide por cada área:

- **Círculo** (`[lat, lng, radio_km]`): afectado si distancia al centro ≤
  radio + margen.
- **Polígono** (vértices `[lng, lat]`): afectado si está dentro o a ≤ margen
  del borde (proyección plana local; basta para márgenes de decenas de km).
- **Solo nombres** (área sin geometría, p. ej. SENAPRED por Telegram):
  - **Comunas**: cada comuna reconocida se usa como polígono, con su límite
    de `sismos_cl.division` (BCN, simplificado ~400 m) y el margen del tipo.
    `motivos: ["comuna"]` y `distancia_km` real al límite (0 = dentro). Un
    punto con la etiqueta `comuna` de ese nombre también coincide aunque sus
    coordenadas queden fuera (con la distancia real). Si el área trae comunas
    reconocidas, sus regiones solo desambiguan el nombre: no se marca toda la
    región. Nombres sin tildes ni mayúsculas y con alias comunes ("Santiago
    Centro", "Llay-Llay"/"Llaillay", "La Calera", "AltodelCarmen").
  - **Solo regiones** (o comunas que no se reconocen): coincide la etiqueta
    `region`/`comuna` del punto, o la deducida de sus coordenadas.
    `distancia_km: null`.
  - Si el paquete no trae los límites (`division.disponible()` falso), todo
    se decide por etiquetas, como en versiones anteriores.
- **Tsunami**: solo con geometría (un nombre de costa no dice qué puntos están
  junto al mar); sin geometría, `afectados` vacío. Un punto con `costero`
  (`SISMOS_TSUNAMI_ETIQUETA`) en falso nunca queda afectado. El SHOA publica
  solo el epicentro (círculo de radio 0): con el margen por defecto (0 km) no
  marca puntos; súbalo si quiere usar la cercanía al epicentro.

Márgenes por defecto (variables `SISMOS_*`):

| Variable | Defecto | Tipo de alerta | Por qué |
|---|---|---|---|
| `SISMOS_RELEVANCIA_MARGEN_INCENDIO_KM` | 15 | `incendio` confirmado (CONAF) | El frente avanza; el radio se estima desde la superficie. |
| `SISMOS_RELEVANCIA_MARGEN_FOCO_KM` | 5 | foco satelital (FIRMS, confirmado o no) | Del orden del error de ubicación del píxel satelital. |
| `SISMOS_RELEVANCIA_MARGEN_TSUNAMI_KM` | 0 | `tsunami` (solo con geometría) | No se sabe qué tan lejos de la costa llega. |
| `SISMOS_RELEVANCIA_MARGEN_OTRAS_KM` | 0 | `meteorologica`, `emergencia`, `evacuacion`, `otra` | El área oficial es la que cuenta. |
| `SISMOS_RELEVANCIA_MAX_AFECTADOS` | 20 | todas | Tope de la lista. |

Límites comunales (`sismos_cl.division`): `comuna_de(lat, lng)` →
`("Santiago", "Metropolitana")` o `None` (mar, fuera de Chile);
`geometria_comuna(nombre, region=None)` → `Comuna` (con `contiene`,
`distancia_km`, `poligonos()`). Se cargan con `json` la primera vez (~0,2 s)
y quedan en memoria; `division.usar_archivo(ruta)` usa otro GeoJSON con las
mismas propiedades. Limitaciones: la simplificación (~400 m) puede asignar un
punto a pocos cientos de metros de un límite a la comuna vecina; un punto
fuera de todo polígono a menos de 1 km (costa) se asigna a la comuna más
cercana; no están los islotes de menos de 2 km² ni la comuna de Antártica.
Datos: BCN, ver `sismos_cl/datos/ATRIBUCION.md`.

## Stream SSE (`GET /stream`)

Cabeceras: `Content-Type: text/event-stream`, `Cache-Control: no-cache`,
`X-Accel-Buffering: no`. Cada evento es:

```
event: aviso
id: a124.x45
data: {"id":124,"evento":88,"tipo":"nuevo","regla":"cercano","magnitud":5.8,...}

```

`data` es siempre JSON en **una** línea.

### Tipos de evento

| `event:` | `data` | Cuándo |
|---|---|---|
| `salud` | igual que `GET /salud` | Al conectar (siempre el primero; trae `retry: 5000`) y cuando cambia el estado (una fuente se atrasa o se recupera, falla el motor, falla el archivo de puntos). |
| `aviso` | un aviso (campos arriba) | Cada aviso nuevo del motor (`nuevo`, `actualizacion`, `aviso_omitido`, `cancelacion`, ...). |
| `alerta` | una alerta (campos arriba) | Cada versión nueva de una alerta oficial: nueva, cambiada o cancelada (también las que quedan canceladas o reemplazadas por otra que las referencia). |
| `desconectado` | `{"motivo": "cliente_lento" \| "duracion_maxima" \| "apagado"}` | Último evento antes de que el servidor cierre. El cliente debe reconectar. |

Además, cada `SISMOS_SSE_KEEPALIVE_S` segundos sin eventos llega un
comentario `: keepalive` (los clientes SSE lo ignoran).

### Semántica del `id`: cursor `a<aviso>.x<alerta>`

Hay dos secuencias independientes, ambas crecientes y que nunca se reutilizan:

- `a`: id del aviso (`avisos.id`, `AUTOINCREMENT`).
- `x`: id del registro de cambios de alertas (`servicio_alertas.id`). Una
  alerta se actualiza en el lugar en la tabla `alertas`, así que cada cambio
  entregado se anota con su propio número. El `id` de la alerta en sí va en
  `data.id`.

El `id:` de **cada** evento (también `salud` y `desconectado`) es el cursor
con ambas posiciones **después** de ese evento, p. ej. `a124.x45`. Así un
solo `Last-Event-ID` alcanza para retomar las dos secuencias.

Formatos aceptados al reconectar (exactos, dígitos ASCII, hasta 2⁶³−1, a lo
más 60 caracteres): `a124.x45`; `a124` o `x45` (la secuencia que falta empieza
desde "ahora", sin repasar); un número solo (`124`) se toma como id de aviso.
Cualquier otro valor (`a124x45`, `a1,x2`, `.x4`, ...): 400. Una cabecera
`Last-Event-ID` vacía o solo con espacios cuenta como ausente. Un cursor
mayor que lo existente (p. ej. tras restaurar la base) se baja al actual, así
el cliente no se queda esperando ids que no van a llegar.

### Reconexión y puesta al día

1. Al conectar, el servidor toma el cursor de `Last-Event-ID` (cabecera que
   el navegador manda solo al reconectar) o, si no hay, de `?desde=`.
   `Last-Event-ID` manda sobre `?desde=`. Sin ninguno, solo llega lo nuevo.
2. Envía `salud` con el cursor de partida (así hasta un cliente que no recibió
   nada tiene un `Last-Event-ID` válido).
3. Envía desde la base, por lotes, todos los avisos y cambios de alertas
   posteriores al cursor. Cada lote lee ambas secuencias en una misma
   transacción y las intercala por hora de creación; si una secuencia llenó
   su lote, de la otra solo salen los elementos que no son posteriores (el
   resto va en el lote siguiente). Dentro de cada secuencia, siempre en orden
   de id.
4. Sigue en vivo sin huecos ni repetidos: se suscribe y toma el cursor de lo
   ya difundido en el mismo instante (en el *event loop*); lo confirmado y aún
   no difundido sale en la puesta al día y su copia en vivo se descarta.

Lo que se purga por retención (avisos 24 meses; registro de alertas del
servicio 30 días, salvo las versiones que siguen vigentes en `alertas`) ya no
se puede recuperar.

### Registro y reconciliación

Los callbacks del motor no transportan los datos al servicio: solo le avisan
que hay novedades. El servicio **reconcilia** contra la base: toma los avisos
posteriores a su marca de agua (`servicio_meta.aviso_hasta`) y las versiones
de alertas (`alertas.id` + `modificada_en`) que aún no registró y, en una sola
transacción, las anota, encola sus webhooks y avanza la marca. Todo es
idempotente (`UNIQUE` en el registro y en la cola), así:

- si el proceso muere entre la confirmación del motor y el registro, lo
  pendiente se recupera al arrancar (y en la reconciliación periódica, cada
  `SISMOS_SALUD_CADA_S`);
- si dos pasos del motor notifican fuera de orden, se publica igual en orden
  de id.

La **primera vez** que el servicio arranca sobre una base existente no
reenvía la historia: la marca de agua de avisos parte en el último id, y las
alertas existentes se registran como ya vistas (sin webhooks; reciben números
`x` y se pueden pedir explícitamente con `?desde=a<n>.x0`).

```js
const es = new EventSource("/stream?token=" + encodeURIComponent(token));
es.addEventListener("aviso", (e) => mostrar(JSON.parse(e.data)));
es.addEventListener("alerta", (e) => mostrarAlerta(JSON.parse(e.data)));
es.addEventListener("desconectado", () => {});   // EventSource reconecta solo
```

Un cliente que guarda el último `id` (p. ej. en `localStorage`) puede
reconectar desde otra pestaña o tras reiniciar con `?desde=<id>`.

### Clientes lentos

Cada cliente tiene una cola en memoria de `SISMOS_SSE_COLA_MAX` eventos. El
motor nunca espera a los clientes: publica y sigue. Si la cola de un cliente
se llena, se descarta lo pendiente de **ese** cliente, se le envía
`desconectado` con `motivo: "cliente_lento"` y su cursor (el del último evento
que sí se le envió) y se cierra la conexión; al reconectar se pone al día
desde la base. Si el socket está totalmente detenido, la memoria igual queda
acotada; la conexión la cierra el sistema o el proxy por inactividad.

## Webhooks

Con `SISMOS_WEBHOOKS` y `SISMOS_WEBHOOK_SECRETO`, cada aviso y cada cambio de
alerta se envía por `POST` a cada URL.

- **Persistente**: la entrega se guarda en la tabla `servicio_webhooks` (misma
  base SQLite) antes de intentar enviarla; un reinicio retoma lo pendiente.
- **No bloquea al motor**: un hilo aparte (`sismos-webhooks`) hace los envíos
  (timeout 10 s por intento). Dentro de cada URL se respeta el orden; entre
  URLs se intercalan, y una URL que falla deja el resto de sus entregas para
  la próxima ronda: una URL caída no frena a las demás.
- **Sin duplicar al encolar**: `UNIQUE (url, evento, id)`.
- **Reintentos**: si no hay respuesta 2xx, se reintenta a los 5 s, 10 s,
  20 s, ... (tope 1 h) hasta 15 intentos; después queda `fallido`. `/salud`
  muestra el conteo por estado en `webhooks`.
- **Entrega al menos una vez**: puede repetirse (p. ej. si el receptor
  procesó pero respondió tarde). Deduplicar con `X-Sismos-Entrega` o con `id`.
- **Sin redirecciones**: un 3xx cuenta como fallo (no se sigue: evitaría que
  un receptor desvíe el `POST` y sus cabeceras a otro destino).
- **Destinos restringidos** (contra SSRF): por defecto solo IP públicas. Se
  rechazan loopback, redes privadas, *link-local* (incluida la de metadatos
  de nubes, `169.254.169.254`), CGNAT, multicast y reservadas, salvo las
  redes de `SISMOS_WEBHOOK_REDES_PERMITIDAS`. La IP se comprueba al
  conectar, antes de enviar nada (cubre el *DNS rebinding*). No se usan los
  proxies de `HTTP(S)_PROXY`.
- **Logs**: solo el esquema y el host de la URL (la ruta puede llevar el token
  del webhook, como en Slack o Discord); los errores se guardan redactados.

Petición:

```
POST /sismos HTTP/1.1
Content-Type: application/json; charset=utf-8
User-Agent: sismos-cl/0.1.0 (webhook)
X-Sismos-Evento: aviso
X-Sismos-Entrega: 731
X-Sismos-Timestamp: 1791906374
X-Sismos-Firma: sha256=5d41402abc4b2a76b9719d911017c592...

{"evento":"aviso","id":"a124","datos":{...el aviso...}}
```

- `evento`: `aviso` o `alerta`. `id`: `a<aviso.id>` o `x<n.º de cambio de alerta>`.
  `datos`: el mismo objeto que en SSE.
- Firma: `HMAC-SHA256(secreto, "<X-Sismos-Timestamp>.<cuerpo crudo>")` en
  hexadecimal, con prefijo `sha256=`. El timestamp es el del intento (cambia
  en cada reintento; `X-Sismos-Entrega` no).

Verificación en el receptor (Python). `sismos_cl.servicio.webhooks.verificar(secreto,
timestamp, cuerpo, firma, ahora=None, tolerancia_s=300)` hace lo mismo: sin
`ahora` usa `time.time()`, y con cabeceras ausentes devuelve `False`:

```python
import hashlib, hmac, time

def valido(secreto: bytes, cabeceras, cuerpo: bytes) -> bool:
    ts = cabeceras["X-Sismos-Timestamp"]
    if abs(time.time() - int(ts)) > 300:          # rechazar repeticiones viejas
        return False
    esperado = "sha256=" + hmac.new(secreto, ts.encode() + b"." + cuerpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperado, cabeceras["X-Sismos-Firma"])
```

Verificar sobre el **cuerpo crudo**, antes de parsear el JSON.

## Autenticación

| Modo | Lectura (`GET`) | Escritura (`POST`) |
|---|---|---|
| Sin `SISMOS_TOKEN` ni autenticador | abierta | **deshabilitada** (403) |
| `SISMOS_TOKEN=...` | `Authorization: Bearer <token>` (401 si falta o no coincide) | igual; `acusado_por` = `por` del cuerpo, o `"token"` |
| `crear_app(..., autenticar=f)` | `f(request)` devuelve un usuario o `None` (401). Puede ser `async`; si es síncrona se ejecuta en un hilo aparte (puede hacer E/S sin frenar a los demás clientes). | igual; `acusado_por` = `por` del cuerpo, o `str(usuario)` |

`/salud` está siempre abierto (para *healthchecks*) y no expone secretos. Con
`SISMOS_SSE_TOKEN_EN_URL=1`, `/stream` acepta además `?token=` (si no viene
cabecera `Authorization` o viene vacía), porque `EventSource` no permite
cabeceras; funciona igual si la app se monta bajo un prefijo (`root_path`).
El token se compara en tiempo constante (sobre resúmenes SHA-256 de largo
fijo).

## Despliegue

### Docker

```bash
docker compose up -d --build       # ver docker-compose.yml
```

La imagen corre como usuario sin privilegios (uid 10001), guarda la base en el
volumen `/datos` y trae `HEALTHCHECK` contra `/salud` (sano si responde y
`motor_activo` es verdadero). El ejemplo publica el puerto solo en
`127.0.0.1`, con sistema de archivos de solo lectura y sin *capabilities*.

Apagado: al recibir la señal, `sismos-cl servir` cierra primero los streams
(cada cliente recibe `desconectado` con `motivo: "apagado"`), luego uvicorn
espera hasta 5 s las demás respuestas, el motor hasta 10 s y los webhooks
hasta 5 s: `stop_grace_period: 30s` en el compose. Si se sirve la app con
otro servidor, llamar `app.state.difusor.cerrar_desde_hilo()` al recibir la
señal de apagado, o el servidor esperará a que los streams terminen solos.

Un solo proceso: el motor es el único escritor de la base y los clientes SSE
viven en memoria. **No** levantar varios *workers* de uvicorn ni varias
réplicas sobre la misma base.

### Detrás de un proxy inverso

SSE necesita que el proxy no acumule la respuesta y no corte conexiones
largas:

- **nginx**: `X-Accel-Buffering: no` ya desactiva el *buffering* para
  `/stream`. Además:

  ```nginx
  location /stream {
      proxy_pass http://127.0.0.1:8000;
      proxy_http_version 1.1;
      proxy_set_header Connection "";
      proxy_buffering off;
      proxy_cache off;
      proxy_read_timeout 1h;      # > SISMOS_SSE_KEEPALIVE_S, con holgura
  }
  ```

- **Cloudflare** (proxy o túnel): corta una respuesta si pasan unos 100 s
  sin bytes. El *keepalive* de 20 s lo evita; no subir
  `SISMOS_SSE_KEEPALIVE_S` sobre ~60 s. No activar compresión ni
  transformaciones para `text/event-stream`. Para recortar conexiones muy
  largas se puede fijar `SISMOS_SSE_DURACION_MAX_S` (p. ej. 3600): el
  cliente recibe `desconectado` y reconecta sin perder nada.
- **Caddy**: `reverse_proxy` hace *flush* inmediato con `text/event-stream`;
  no requiere ajustes.
- Para que uvicorn confíe en `X-Forwarded-For`/`-Proto`, poner la IP del
  proxy en `SISMOS_PROXIES`.

### Seguridad

- Exponer siempre por HTTPS (en el proxy). El token *bearer* y `?token=` viajan
  en claro sin TLS.
- `?token=` (apagado por defecto) puede quedar en los logs de acceso del
  proxy y en el historial del navegador: preferir la cabecera cuando el
  cliente lo permite, o filtrar la *query* en los logs del proxy. El log de
  acceso de `sismos-cl servir` ya lo redacta.
- Generar `SISMOS_TOKEN` y `SISMOS_WEBHOOK_SECRETO` largos y aleatorios
  (`python -c "import secrets; print(secrets.token_urlsafe(32))"`), en un
  `.env` fuera del repositorio o en el gestor de secretos del orquestador.
- Sin token, la API queda de solo lectura y abierta: aceptable en una red
  interna, no en Internet.
- Los webhooks solo aceptan URLs `http(s)` configuradas por el operador, sin
  redirecciones y a IP públicas salvo permiso explícito; usar `https` y
  verificar la firma y el timestamp en el receptor.
- Los logs del servicio (acceso de `servir`, errores de fuentes y de
  webhooks) se redactan: no incluyen tokens, secretos, credenciales en URLs
  ni la ruta o *query* de las URLs de webhooks. La redacción es heurística;
  no subir el nivel de log a `debug` en producción sin revisar.
