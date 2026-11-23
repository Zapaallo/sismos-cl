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
`motor.paso()` a mano, útil en pruebas).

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
| `SISMOS_SSE_KEEPALIVE_S` | 20 | Segundos entre comentarios *keepalive*. |
| `SISMOS_SSE_COLA_MAX` | 256 | Eventos pendientes por cliente antes de desconectarlo. |
| `SISMOS_SSE_DURACION_MAX_S` | 0 | Cierra cada conexión SSE tras N segundos (0 = nunca). |
| `SISMOS_SSE_TOKEN_EN_URL` | 1 | Acepta `?token=` en `/stream` (el `EventSource` del navegador no manda cabeceras). |
| `SISMOS_SALUD_CADA_S` | 30 | Cada cuánto se revisa la salud para emitir el evento `salud`. |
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

## Endpoints

Todas las respuestas son JSON; las horas son ISO 8601 UTC
(`2026-10-07T15:46:14.000Z`).

| Método y ruta | Parámetros | Respuesta |
|---|---|---|
| `GET /salud` | — | Estado del servicio y de cada fuente. Siempre abierto y siempre 200 mientras el proceso vive. |
| `GET /eventos` | `horas` (24), `min_magnitud`, `limite` (100, máx. 500), `cursor` | `{"eventos": [...], "siguiente": "<cursor>" \| null}` |
| `GET /eventos/{id}` | — | El evento con `reportes` (uno por fuente) y `avisos`. 404 si no existe. |
| `GET /avisos` | `desde_id`, `limite` (100, máx. 500), `sin_acusar` | `{"avisos": [...], "ultimo_id": N}` |
| `POST /avisos/{id}/acuse` | cuerpo `{"por": "nombre"}` (opcional) | 200 `{"id", "acusado": true, "acusado_por", "acusado_en"}`; 404 no existe; 409 ya acusado (se conserva el primer acuse) |
| `GET /alertas` | `vigentes` (true), `tipo` (`tsunami`, `evacuacion`, `emergencia`, `incendio`, `meteorologica`, `otra`), `limite` | `{"alertas": [...]}` |
| `GET /stream` | `desde` (cursor), `token` | Server-Sent Events (abajo). |

- **`/eventos`**: del más reciente al más antiguo, sin los eventos absorbidos
  por otro al reagrupar. `min_magnitud` compara con la magnitud **máxima**
  entre fuentes. `cursor` es opaco: se pasa el `siguiente` de la página
  anterior (con los mismos `horas` y `min_magnitud`). Cada evento trae su
  último aviso en `aviso` (o `null`).
- **`/avisos`**: sin `desde_id`, los `limite` más recientes (del más nuevo al
  más antiguo); con `desde_id`, los posteriores en orden creciente (para
  ponerse al día).
- **`/salud`**: `estado` es `iniciando` (ninguna fuente respondió aún),
  `ok` o `degradado` (alguna fuente lleva más de 3 intervalos sin éxito).
  Los mensajes de error de las fuentes se muestran sin las *query strings* de
  las URLs (pueden traer claves de API). Nunca incluye tokens ni secretos.

Campos de un aviso: `id`, `evento`, `tipo` (`nuevo`, `actualizacion`,
`aviso_omitido`, más los que agregue la librería), `motivo`, `creado_en`,
`reglas`, `regla` (la principal), `nivel`, `magnitud`, `hora`, `lat`, `lng`,
`profundidad_km`, `lugar`, `fuente`, `fuentes`, `tsunami`, `afectados`
(`[{punto_id, nombre, distancia_km, distancia_hipocentral_km, motivos,
intensidad_estimada}]`), `acusado_por`, `acusado_en`.

Campos de una alerta: `id`, `fuente`, `identificador`, `tipo`, `estado`
(`vigente`, `actualizacion`, `cancelada`), `nivel`, `titulo`, `descripcion`,
`emitida`, `vigente_hasta`, `referencias`, `areas`, `url`, `extra`,
`recibida_en`, `modificada_en`, `cancelada_en`, `reemplazada_por`.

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
| `aviso` | un aviso (campos arriba) | Cada aviso nuevo del motor (`nuevo`, `actualizacion`, `aviso_omitido`, ...). |
| `alerta` | una alerta (campos arriba) | Cada alerta oficial nueva o que cambió (incluida su cancelación). |
| `desconectado` | `{"motivo": "cliente_lento" \| "duracion_maxima"}` | Último evento antes de que el servidor cierre. El cliente debe reconectar. |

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

Formatos aceptados al reconectar: `a124.x45`; `a124` o `x45` (la secuencia
que falta empieza desde "ahora", sin repasar); un número solo (`124`) se toma
como id de aviso. Cualquier otro valor: 400.

### Reconexión y puesta al día

1. Al conectar, el servidor toma el cursor de `Last-Event-ID` (cabecera que
   el navegador manda solo al reconectar) o, si no hay, de `?desde=`.
   `Last-Event-ID` manda sobre `?desde=`. Sin ninguno, solo llega lo nuevo.
2. Envía `salud` con el cursor de partida (así hasta un cliente que no recibió
   nada tiene un `Last-Event-ID` válido).
3. Envía desde la base, por lotes, todos los avisos y cambios de alertas
   posteriores al cursor, intercalados por hora de creación (dentro de cada
   secuencia, en orden de id).
4. Sigue en vivo sin huecos ni repetidos: se suscribe antes de leer la base y
   descarta lo que ya envió.

Lo que se purga por retención (avisos 24 meses; registro de alertas del
servicio 30 días) ya no se puede recuperar.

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
  (timeout 10 s por intento, uno a la vez).
- **Reintentos**: si no hay respuesta 2xx, se reintenta a los 5 s, 10 s,
  20 s, ... (tope 1 h) hasta 15 intentos; después queda `fallido`. `/salud`
  muestra el conteo por estado en `webhooks`.
- **Entrega al menos una vez**: puede repetirse (p. ej. si el receptor
  procesó pero respondió tarde). Deduplicar con `X-Sismos-Entrega` o con `id`.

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

Verificación en el receptor (Python; `sismos_cl.servicio.webhooks.verificar`
hace lo mismo):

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
| `crear_app(..., autenticar=f)` | `f(request)` devuelve un usuario o `None` (401). Puede ser `async`. | igual; `acusado_por` = `por` del cuerpo, o `str(usuario)` |

`/salud` está siempre abierto (para *healthchecks*) y no expone secretos. En
`/stream` se acepta además `?token=` (desactivable con
`SISMOS_SSE_TOKEN_EN_URL=0`), porque `EventSource` no permite cabeceras. El
token se compara en tiempo constante.

## Despliegue

### Docker

```bash
docker compose up -d --build       # ver docker-compose.yml
```

La imagen corre como usuario sin privilegios (uid 10001), guarda la base en el
volumen `/datos` y trae `HEALTHCHECK` contra `/salud`. El ejemplo publica el
puerto solo en `127.0.0.1`, con sistema de archivos de solo lectura y sin
*capabilities*.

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
- `?token=` puede quedar en los logs de acceso del proxy: preferir la
  cabecera cuando el cliente lo permite, o filtrar la *query* en los logs.
- Generar `SISMOS_TOKEN` y `SISMOS_WEBHOOK_SECRETO` largos y aleatorios
  (`python -c "import secrets; print(secrets.token_urlsafe(32))"`), en un
  `.env` fuera del repositorio o en el gestor de secretos del orquestador.
- Sin token, la API queda de solo lectura y abierta: aceptable en una red
  interna, no en Internet.
- Los webhooks solo aceptan URLs `http(s)` configuradas por el operador; usar
  `https` y verificar la firma y el timestamp en el receptor.
- Los logs no incluyen tokens, secretos ni la *query string* de las URLs de
  webhooks.
