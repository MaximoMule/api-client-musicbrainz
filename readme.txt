API-CLIENT-MUSICBRAINZ
======================

Worker ejecutable por CLI desarrollado en Python para procesar tareas de una
cola, consumir la API de MusicBrainz, persistir respuestas JSON en SQLite y
detectar cambios estructurales mediante versionado de schemas.

Estado: funcional. Estan implementados la base de datos, la cola de tareas, el
cliente de MusicBrainz, el procesamiento de tareas y el versionado de schema.


FUNCIONALIDADES
---------------

- Toma exclusiva de tareas pendientes mediante una operacion atomica en la base.
- Busqueda de discos por artista o por titulo (GET /ws/2/release).
- Detalle de un disco a partir de su ID (GET /ws/2/release/<id>).
- Respeto del limite de 1 pedido por segundo e identificacion con User-Agent.
- Persistencia de la respuesta completa en SQLite.
- Inferencia de schema y calculo de hash SHA-256.
- Creacion de versiones y snapshots cuando cambia la estructura.
- Registro de eventos operativos y trazabilidad por tarea.
- Estados de tarea: PENDING, RUNNING, DONE y ERROR.


REQUISITOS
----------

- Python 3.
- Libreria requests (se instala con: pip install -r requirements.txt).
- MusicBrainz no necesita API key ni cuenta.
- SQLite viene incluido en Python (modulo sqlite3). Instalar SQLite3 aparte es
  opcional, solo sirve para inspeccionar la base a mano.


CONFIGURACION
-------------

La configuracion va en variables de entorno, sin valores fijos en el codigo:

  - MB_USER_AGENT (obligatoria): identifica la aplicacion ante MusicBrainz.
    Debe incluir el nombre de la aplicacion y un contacto, por ejemplo:
    RedesII-TP/0.1 (contacto@ejemplo.com)
  - MB_BASE_URL (opcional): URL base de la API. Por defecto
    https://musicbrainz.org/ws/2
  - DB_PATH (opcional): ruta de la base de datos. Por defecto
    db/musicbrainz_worker.db
  - WORKER_ID (opcional): nombre con el que el worker se identifica en la
    base. Por defecto worker-1

Ejemplo en Windows (PowerShell):

  $env:MB_USER_AGENT = "RedesII-TP/0.1 (contacto@ejemplo.com)"


EJECUCION RAPIDA
----------------

  python main.py --init-db                       Crea las tablas de SQLite.
  python main.py --queue-search --artist "<artista>" --release "<disco>"
                                                 Encola una busqueda (alcanza con
                                                 usar uno de los dos).
  python main.py --queue-lookup <id-del-disco>   Encola el detalle de un disco.
  python main.py --list-tasks                    Lista las tareas y su estado.
  python main.py --check-api                     Prueba la conexion con MusicBrainz.
  python main.py --process-one                   Procesa la tarea pendiente mas
                                                 antigua.
  python main.py --list-events [--task <n>]      Lista los eventos del worker.
  python main.py --show-asset <n>                Muestra una respuesta guardada.
                                                 En una busqueda, lista los discos
                                                 con su ID.
  python main.py --list-schemas                  Lista las versiones de schema.
  python main.py --show-schema <n>               Muestra los campos de una version
                                                 y que cambio respecto de la
                                                 anterior.

Ejemplo de uso completo:

  python main.py --init-db
  python main.py --queue-search --artist "Michael Jackson" --release "Thriller"
  python main.py --process-one
  python main.py --show-asset 1
  python main.py --queue-lookup <ID elegido de la lista>
  python main.py --process-one
  python main.py --show-asset 2
  python main.py --list-events
  python main.py --list-schemas


TESTS
-----

Desde la carpeta del proyecto:

  python -m unittest discover -s tests -v

Los tests usan una base temporal y respuestas simuladas, no hacen pedidos reales
a MusicBrainz. Cubren la toma exclusiva de tareas, los reintentos, el guardado de
respuestas, la inferencia del schema, el hash y la deteccion de cambio y no
cambio.


FLUJO DE PROCESAMIENTO
----------------------

  task_queue (PENDING)
          |
          v
  Toma exclusiva de la tarea (RUNNING)
          |
          v
  Pedido a MusicBrainz (busqueda o detalle)
          |
          v
  Guardar la respuesta en assets
          |
          v
  Comparar el schema con el acumulado del endpoint
          |
          +-- sin cambios ------> continuar
          |
          +-- con cambios ------> crear version y snapshot
          |
          v
  Registrar eventos y cerrar la tarea (DONE)

Si ocurre un error, se registra un evento ERROR. Los errores temporales (red,
limite de pedidos o falla del servidor) se reintentan hasta 3 veces, esperando 2
y 4 segundos. Si sigue fallando, o si el error no se arregla reintentando (por
ejemplo, un ID de disco que no existe), la tarea queda en estado ERROR.


BASE DE DATOS
-------------

SQLite con 5 tablas:

  - task_queue: tareas pendientes y su estado de procesamiento.
  - assets: respuestas completas recibidas de MusicBrainz.
  - schema_versions: historial de versiones y hashes por endpoint.
  - schema_snapshots: contenido de cada schema (campos y tipos).
  - worker_events: registro de lo que hace el worker.

El detalle de columnas esta en workplan.md.


ESTRUCTURA PREVISTA DEL PROYECTO
--------------------------------

  api-client-musicbrainz/
  |-- readme.txt
  |-- contrato-proyecto.md
  |-- workplan.md
  |-- evidencias.txt
  |-- main.py
  |-- requirements.txt
  |-- db/
  |   `-- schema.sql
  |-- src/
  |   |-- musicbrainz_client.py
  |   |-- schema.py
  |   `-- worker.py
  `-- tests/
      |-- test_musicbrainz_client.py
      |-- test_schema.py
      `-- test_worker.py


DOCUMENTACION
-------------

  - contrato-proyecto.md: contrato del proyecto.
  - workplan.md: plan de trabajo detallado (API, versionado y modelo de datos).
  - evidencias.txt: salida real de una ejecucion (tareas, eventos y versiones de
    schema).