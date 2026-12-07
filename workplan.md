# Work Plan - Worker para captura y versionado de schema de MusicBrainz

> Borrador para revisión.

## 1. Introducción

Este proyecto implementa un worker ejecutable por línea de comandos (CLI). Su función es consultar la API de un tercero (MusicBrainz), guardar las respuestas que recibe y llevar un historial de versiones del schema (la estructura) de esas respuestas.

El worker funciona como un "cerebro": pide datos, los guarda y no los interpreta. Como MusicBrainz es un servicio externo, no controlamos cuándo cambia el formato de sus respuestas. Por eso, cada vez que el worker detecta que la estructura cambió respecto de la última guardada, registra una nueva versión del schema junto con un snapshot de referencia.

### Qué hace el worker

1. Recibe por CLI un artista o el título de un disco.
2. Busca discos que coincidan en MusicBrainz y obtiene el ID de cada uno.
3. Para cada ID elegido, pide el detalle completo del disco.
4. Guarda la respuesta completa en la base de datos.
5. Calcula la estructura (schema) de la respuesta y la compara con la última versión guardada.
6. Si la estructura cambió, crea una nueva versión del schema y guarda su snapshot.

### Stack tecnológico

| Componente | Elección |
|---|---|
| Lenguaje | Python 3 |
| Cliente HTTP | requests |
| Formato de datos | JSON |
| Base de datos | SQLite3, con el módulo `sqlite3` de Python (se detalla en la sección 5) |
| Hash | `hashlib` (SHA-256) |
| Logs | módulo `logging` |
| Configuración | Variables de entorno o archivo de configuración, sin valores fijos en el código |

### Persistencia

Se guardan tres tipos de información:

- Las respuestas completas de la API (búsquedas y detalles de discos).
- Las versiones de schema detectadas.
- Los snapshots de cada versión.

---

## 2. API externa: MusicBrainz

### Proveedor

MusicBrainz, una base de datos pública y abierta de información musical.

### Base URL

```
https://musicbrainz.org/ws/2/
```

### Reglas de uso

- **Límite de velocidad:** no se debe hacer más de 1 pedido por segundo. El worker debe esperar al menos 1 segundo entre pedidos.
- **Identificación:** cada pedido debe enviar un `User-Agent` con el nombre de la aplicación y un contacto, por ejemplo `RedesII-TP/0.1 (contacto@ejemplo.com)`.
- **Autenticación:** no se necesita API key para consultar datos.
- **Formato:** se agrega `fmt=json` al pedido para recibir la respuesta en JSON.

### Endpoint 1: búsqueda de discos

Devuelve una lista de discos (releases) que coinciden con la búsqueda. De acá se obtiene el ID de cada disco.

```
GET /ws/2/release?query=<QUERY>&limit=<N>&offset=<N>&fmt=json
```

| Parámetro | Tipo | Descripción |
|---|---|---|
| `query` | string | Texto de búsqueda. Permite filtrar por campo, por ejemplo `release:Thriller AND artist:"Michael Jackson"` |
| `limit` | integer | Cantidad máxima de resultados por página |
| `offset` | integer | Desde qué resultado empieza la página (para paginar) |
| `fmt` | string | Formato de la respuesta (`json`) |

Ejemplo:

```
GET https://musicbrainz.org/ws/2/release?query=release:Thriller AND artist:"Michael Jackson"&limit=3&fmt=json
```

Respuesta (resumida):

```json
{
  "created": "2026-10-14T21:17:43.397Z",
  "count": 107,
  "offset": 0,
  "releases": [
    {
      "id": "031c1f26-ab8b-488c-b793-e34a9340d245",
      "score": 100,
      "title": "Thriller",
      "status": "Official",
      "artist-credit": [
        { "name": "Michael Jackson", "artist": { "id": "f27ec8db-...", "name": "Michael Jackson" } }
      ],
      "release-group": { "id": "f32fab67-...", "title": "Thriller", "primary-type": "Album" },
      "date": "1999-11-23",
      "country": "US",
      "barcode": "074643811262",
      "label-info": [ { "catalog-number": "ES 38112", "label": { "name": "Epic" } } ],
      "track-count": 9,
      "media": [ { "format": "SACD (2 channels)", "track-count": 9 } ]
    }
  ]
}
```

Campos clave:

| Campo | Tipo | Uso |
|---|---|---|
| `count` | integer | Total de resultados, para saber si hay que paginar |
| `offset` | integer | Posición de inicio de la página |
| `releases` | array | Lista de discos encontrados |
| `releases[].id` | string (UUID) | **ID del disco. Se usa para pedir el detalle** |
| `releases[].score` | integer (0 a 100) | Qué tan bien coincide con la búsqueda |
| `releases[].title` | string | Título del disco |
| `releases[].artist-credit[].name` | string | Nombre del artista |
| `releases[].release-group.primary-type` | string | Tipo de disco (`Album`, `Single`, etc.) |
| `releases[].date` / `country` | string | Fecha y país de la edición |
| `releases[].track-count` | integer | Cantidad de temas |
| `releases[].barcode` | string | Código de barras de la edición |

Un mismo disco puede aparecer varias veces, porque cada edición (país, año o formato) es un release distinto. Por ejemplo, la búsqueda de "Thriller" devuelve 107 resultados.

### Endpoint 2: detalle de un disco

Dado el ID de un disco, devuelve toda su información, incluyendo la lista de temas.

```
GET /ws/2/release/<ID>?inc=artists+recordings+labels&fmt=json
```

| Parámetro | Tipo | Descripción |
|---|---|---|
| `<ID>` | string (UUID) | ID del disco, obtenido en la búsqueda |
| `inc` | string | Datos extra a incluir, separados con `+` (acá: artistas, grabaciones y sellos) |
| `fmt` | string | Formato de la respuesta (`json`) |

Ejemplo:

```
GET https://musicbrainz.org/ws/2/release/031c1f26-ab8b-488c-b793-e34a9340d245?inc=artists+recordings+labels&fmt=json
```

Respuesta (resumida):

```json
{
  "title": "Thriller",
  "asin": "B00004I9VE",
  "barcode": "074643811262",
  "quality": "normal",
  "packaging": "Jewel Case",
  "cover-art-archive": { "front": true, "back": true, "count": 7, "artwork": true },
  "label-info": [ { "catalog-number": "ES 38112", "label": { "id": "8f638ddb-...", "name": "Epic" } } ],
  "artist-credit": [ { "name": "Michael Jackson", "artist": { "id": "f27ec8db-...", "name": "Michael Jackson" } } ],
  "media": [
    {
      "id": "2366aa5b-...",
      "track-count": 9,
      "tracks": [
        {
          "id": "f41458f5-...",
          "position": 1,
          "number": "1",
          "title": "Wanna Be Startin' Somethin'",
          "length": 362000,
          "recording": { "id": "2460a241-...", "title": "Wanna Be Startin' Somethin'", "length": 363272, "first-release-date": "1982-11-30" }
        }
      ]
    }
  ]
}
```

Campos clave:

| Campo | Tipo | Uso |
|---|---|---|
| `title` | string | Título del disco |
| `barcode` / `asin` | string | Identificadores comerciales de la edición |
| `quality` | string | Nivel de calidad de los datos cargados en MusicBrainz |
| `packaging` | string | Tipo de envase (ej: `Jewel Case`) |
| `cover-art-archive` | object | Indica si hay carátulas disponibles y cuántas |
| `label-info[]` | array | Sello discográfico y número de catálogo |
| `artist-credit[]` | array | Artistas del disco |
| `media[]` | array | Discos físicos de la edición (un release puede tener más de uno) |
| `media[].tracks[]` | array | Temas del disco |
| `media[].tracks[].position` | integer | Orden del tema |
| `media[].tracks[].title` | string | Título del tema |
| `media[].tracks[].length` | integer | Duración del tema en milisegundos |
| `media[].tracks[].recording` | object | Grabación asociada (ID, título, duración, primera fecha de edición) |

### Relación entre los dos endpoints

```
Artista o título (CLI)
        |
        v
GET /release?query=...   -> lista de discos, cada uno con su id
        |
        v
Se elige uno o más ids (por ejemplo, tipo Album y mayor score)
        |
        v
GET /release/<id>?inc=... -> información completa del disco
        |
        v
Se guarda la respuesta y se versiona el schema
```

Las dos respuestas tienen estructuras distintas (por ejemplo, el detalle incluye `media[].tracks[]` y la búsqueda no). Por eso el schema se versiona por separado para cada endpoint.

---

## 3. Flujo operativo

Cada pedido a la API se maneja como una tarea guardada en la tabla `task_queue`. Hay dos tipos de tarea:

- `SEARCH`: busca discos por artista o por título (endpoint de búsqueda).
- `LOOKUP`: pide el detalle de un disco a partir de su ID (endpoint de detalle).

Pasos que sigue el worker con cada tarea:

1. **Tomar la tarea.** El worker busca una tarea en estado `PENDING` y la pasa a `RUNNING` en una sola operación de la base de datos. Como la reserva es atómica, si hubiera dos workers corriendo a la vez, solo uno consigue la tarea. Se registra el evento `ASSIGNED`.
2. **Pedir a la API.** Hace el pedido HTTP con su `User-Agent` y espera al menos 1 segundo desde el pedido anterior.
3. **Guardar la respuesta.** Guarda la respuesta completa en `assets`. Se registra el evento `CAPTURED`.
4. **Comparar el schema.** Compara la estructura de la respuesta con el schema conocido de ese endpoint (ver sección 4).
   - Sin cambios: se registra el evento `SCHEMA_UNCHANGED`.
   - Con cambios: se crea una versión nueva, se guarda su snapshot y se registra el evento `SCHEMA_VERSIONED`.
5. **Cerrar la tarea.** Queda en estado `DONE`. Se registra el evento `FINISHED`.

Si algo falla (error de red, respuesta con error de la API, JSON inválido), se registra el evento `ERROR` con el detalle. El worker reintenta la tarea hasta 3 veces, esperando más tiempo entre cada intento (2 y 4 segundos). Solo se reintentan los errores temporales: fallas de red, límite de pedidos (HTTP 429) o fallas del servidor (HTTP 5xx). Un error que no se arregla reintentando, como un ID de disco inexistente (HTTP 404), deja la tarea en `ERROR` de inmediato. Si se agotan los intentos, la tarea también queda en `ERROR`.

Los discos que se quieren detallar salen del resultado de una búsqueda. Por ejemplo, el CLI puede crear tareas `LOOKUP` para los discos de tipo `Album` con mayor `score`.

---

## 4. Versionado de schema

### 4.1 Qué es el schema y cómo se detecta un cambio

El schema es la "forma" de la respuesta: qué campos tiene y de qué tipo es cada uno (texto, número, lista, objeto). No importan los valores. Por ejemplo, estas dos respuestas tienen el mismo schema aunque sean de discos distintos:

```json
{"title": "Thriller", "track-count": 9}
{"title": "Bad", "track-count": 10}
```

Para obtenerlo, el worker recorre el JSON y arma una lista de rutas con su tipo:

```
title                  -> string
track-count            -> number
releases[].id          -> string
releases[].label-info  -> array
```

Una respuesta puede traer menos campos que otra sin que la API haya cambiado. Por ejemplo, en la búsqueda de "Thriller" un disco trae el campo `packaging` y otro no. Si el worker creara una versión nueva cada vez que cambia la lista de campos, generaría versiones falsas todo el tiempo. Por eso el schema de cada endpoint se va **acumulando**:

- El worker guarda el schema acumulado de cada endpoint (todos los campos vistos hasta ahora y su tipo).
- Con cada respuesta nueva compara sus campos contra ese schema.
- **No hay cambio** si todos los campos de la respuesta ya estaban en el schema y con el mismo tipo. Que falte algún campo no cuenta como cambio.
- **Hay cambio** si aparece un campo nuevo o si un campo conocido llega con un tipo que no se había visto (por ejemplo, un campo que era número y ahora llega como texto). El tipo nuevo se suma a los anteriores, así que si después vuelve a aparecer ya no cuenta como cambio. El valor `null` también cuenta como un tipo.

Cuando hay cambio, el schema acumulado se actualiza con lo nuevo y se calcula su hash (SHA-256 de la lista de rutas y tipos, ordenada). Ese hash identifica cada versión y permite compararlas rápido.

El schema se maneja por separado para cada endpoint, porque la búsqueda y el detalle devuelven estructuras distintas.

### 4.2 Versiones y snapshots

Cada vez que hay un cambio se guardan dos cosas:

- **La versión** (tabla `schema_versions`): el número de versión del endpoint, su hash y la fecha en que se detectó.
- **El snapshot** (tabla `schema_snapshots`): la lista completa de campos y tipos de esa versión, y una referencia a la respuesta que provocó el cambio.

La primera respuesta de un endpoint siempre crea la versión 1. Así se puede ver más adelante cómo fue cambiando la API de MusicBrainz.

---

## 5. Modelo de datos (SQLite3)

La base es un único archivo SQLite. Tiene 5 tablas.

### 5.1 `task_queue`: tareas a procesar

| Columna | Descripción |
|---|---|
| `id` | Identificador de la tarea (clave primaria) |
| `task_type` | `SEARCH` o `LOOKUP` |
| `endpoint` | Endpoint que se va a consultar |
| `params` | Parámetros del pedido en JSON (la query y el limit, o el ID del disco) |
| `status` | `PENDING`, `RUNNING`, `DONE` o `ERROR` |
| `attempts` | Cantidad de intentos realizados |
| `worker_id` | Nombre del worker que tomó la tarea |
| `created_at` | Cuándo se creó la tarea |
| `started_at` | Cuándo el worker empezó a procesarla |
| `finished_at` | Cuándo terminó |
| `error_message` | Detalle del último error, si lo hubo |

### 5.2 `assets`: respuestas capturadas

| Columna | Descripción |
|---|---|
| `id` | Identificador (clave primaria) |
| `task_id` | Tarea que generó la respuesta (referencia a `task_queue`) |
| `endpoint` | Endpoint consultado |
| `external_id` | ID del disco, si es una tarea `LOOKUP` |
| `url` | URL completa que se pidió |
| `http_status` | Código de respuesta HTTP |
| `payload` | Respuesta completa en JSON |
| `schema_version_id` | Versión de schema vigente al guardarla (referencia a `schema_versions`) |
| `fetched_at` | Cuándo se obtuvo |

### 5.3 `schema_versions`: versiones del schema

| Columna | Descripción |
|---|---|
| `id` | Identificador (clave primaria) |
| `endpoint` | Endpoint al que pertenece la versión |
| `version` | Número de versión (1, 2, 3...). Único por endpoint |
| `schema_hash` | Hash SHA-256 del schema |
| `created_at` | Cuándo se detectó |

### 5.4 `schema_snapshots`: contenido de cada versión

| Columna | Descripción |
|---|---|
| `id` | Identificador (clave primaria) |
| `schema_version_id` | Versión a la que pertenece (referencia a `schema_versions`) |
| `schema_definition` | Lista de campos y tipos en JSON |
| `source_asset_id` | Respuesta que provocó la versión (referencia a `assets`) |
| `created_at` | Cuándo se guardó |

### 5.5 `worker_events`: registro de lo que hace el worker

| Columna | Descripción |
|---|---|
| `id` | Identificador (clave primaria) |
| `task_id` | Tarea relacionada (referencia a `task_queue`) |
| `worker_id` | Worker que generó el evento |
| `event_type` | `ASSIGNED`, `CAPTURED`, `SCHEMA_UNCHANGED`, `SCHEMA_VERSIONED`, `FINISHED` o `ERROR` |
| `message` | Detalle del evento |
| `created_at` | Cuándo ocurrió |

### 5.6 Relaciones

```
task_queue 1 --- N assets
task_queue 1 --- N worker_events
schema_versions 1 --- N assets
schema_versions 1 --- 1 schema_snapshots
assets 1 --- N schema_snapshots (como respuesta de origen)
```

Así queda trazabilidad completa: de cada tarea se puede ver qué respuesta trajo, con qué versión de schema se guardó y qué eventos ocurrieron.

---

## 6. Control de concurrencia

La arquitectura contempla que puedan ejecutarse varios workers al mismo tiempo. Para evitar que dos workers procesen la misma tarea, cada tarea se toma de manera exclusiva antes de empezar:

- El worker pasa la tarea de `PENDING` a `RUNNING` con una sola operación en la base de datos, dentro de una transacción de SQLite. La operación solo cambia la tarea si todavía está en `PENDING`.
- Si dos workers intentan tomar la misma tarea a la vez, solo uno logra el cambio. El otro ve que no se modificó ninguna fila y busca otra tarea.
- Una vez tomada, la tarea queda bloqueada para el resto de los workers hasta que termina.

Este mecanismo garantiza:

- Procesamiento único por tarea.
- Ausencia de trabajo duplicado.
- Consistencia en los `assets` guardados.
- Eventos registrados una sola vez.
- Trazabilidad de qué worker procesó cada tarea (columna `worker_id`).

El límite de 1 pedido por segundo de MusicBrainz se aplica por dirección IP. Por eso, aunque el diseño permite varios workers, en la práctica conviene correr uno solo a la vez para no superar el límite.

---

## 7. Consultas operativas

La información guardada permite consultar el estado de los workers y el historial de procesamiento. Algunos ejemplos:

**Eventos de una tarea**

```sql
SELECT event_type, message, created_at
FROM worker_events
WHERE task_id = ?
ORDER BY id;
```

**Actividad de un worker**

```sql
SELECT id, task_type, status, finished_at
FROM task_queue
WHERE worker_id = ?
ORDER BY id DESC;
```

**Última tarea procesada por un worker**

```sql
SELECT *
FROM task_queue
WHERE worker_id = ? AND status IN ('DONE', 'ERROR')
ORDER BY finished_at DESC
LIMIT 1;
```

**Cantidad de tareas por estado**

```sql
SELECT status, COUNT(*)
FROM task_queue
GROUP BY status;
```

**Historial de versiones de un endpoint**

```sql
SELECT version, schema_hash, created_at
FROM schema_versions
WHERE endpoint = ?
ORDER BY version;
```

Estas consultas facilitan el monitoreo, la auditoría y el diagnóstico de errores.

---

## 8. Buenas prácticas

- Respetar el límite de 1 pedido por segundo de MusicBrainz.
- Identificar la aplicación con un `User-Agent` propio.
- No dejar valores fijos en el código: la URL base, el `User-Agent` y la ruta de la base van en configuración.
- Reintentar con espera creciente ante errores temporales.
- Registrar cada paso importante en `worker_events`.
- Incluir en el repositorio las instrucciones para ejecutar el worker por CLI.

---

## 9. Artefactos esperados

- Código fuente del worker en Python.
- Instrucciones de ejecución por CLI (`readme.txt`).
- Definición del esquema de base de datos (`db/schema.sql`).
- Contrato y workplan del proyecto.
- Evidencia de ejecución y resultados (salida de consola o capturas de una tarea procesada de extremo a extremo).