"""Logica del worker: toma una tarea de la cola, consulta MusicBrainz y guarda el resultado."""

import json
import time
from contextlib import contextmanager

from src.musicbrainz_client import DEFAULT_INC, MusicBrainzError
from src.schema import find_changes, infer_schema, merge_schemas, schema_hash, schema_to_json

MAX_ATTEMPTS = 3
BACKOFF_SECONDS = 2  # espera base entre reintentos: 2 s, luego 4 s


@contextmanager
def transaction(conn):
    """Agrupa varias operaciones en una sola transaccion (todo o nada)."""
    conn.isolation_level = None  # las transacciones se manejan a mano
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def log_event(conn, task_id, worker_id, event_type, message=None):
    """Registra un evento operativo en worker_events."""
    conn.execute(
        "INSERT INTO worker_events (task_id, worker_id, event_type, message) VALUES (?, ?, ?, ?)",
        (task_id, worker_id, event_type, message),
    )


def claim_task(conn, worker_id):
    """Toma la tarea PENDING mas antigua de forma exclusiva.

    La busqueda y el cambio a RUNNING ocurren dentro de una misma transaccion que
    bloquea la base. Si dos workers intentan tomar la misma tarea, solo uno lo logra.
    Devuelve un diccionario con la tarea, o None si no hay tareas pendientes.
    """
    with transaction(conn):
        fila = conn.execute(
            "SELECT id, task_type, endpoint, params FROM task_queue "
            "WHERE status = 'PENDING' ORDER BY id LIMIT 1"
        ).fetchone()
        if fila is None:
            return None
        cambio = conn.execute(
            "UPDATE task_queue SET status = 'RUNNING', worker_id = ?, started_at = datetime('now') "
            "WHERE id = ? AND status = 'PENDING'",
            (worker_id, fila[0]),
        )
        if cambio.rowcount == 0:
            return None
        log_event(conn, fila[0], worker_id, "ASSIGNED", f"Tarea tomada por {worker_id}")
    return {"id": fila[0], "task_type": fila[1], "endpoint": fila[2], "params": fila[3]}


def fetch(client, task):
    """Hace el pedido a MusicBrainz segun el tipo de tarea."""
    params = json.loads(task["params"])
    try:
        if task["task_type"] == "SEARCH":
            return client.search_releases(
                params["query"], limit=params.get("limit", 10), offset=params.get("offset", 0)
            )
        if task["task_type"] == "LOOKUP":
            return client.lookup_release(params["id"], inc=params.get("inc", DEFAULT_INC))
    except KeyError as error:
        raise ValueError(f"Falta el parametro {error} en la tarea") from error
    raise ValueError(f"Tipo de tarea desconocido: {task['task_type']}")


def is_retryable(error):
    """Solo se reintentan los errores temporales: red, limite de pedidos (429) o fallas del servidor (5xx)."""
    if not isinstance(error, MusicBrainzError):
        return False
    status = error.status_code
    return status is None or status == 429 or status >= 500


def update_schema(conn, worker_id, task, asset_id, data):
    """Compara la estructura de la respuesta con el schema acumulado del endpoint.

    Si no hay cambios, la respuesta queda asociada a la version vigente. Si hay cambios
    (o es la primera respuesta del endpoint), crea una version nueva con su snapshot.
    Devuelve un mensaje que describe lo ocurrido.
    """
    observado = infer_schema(data)
    ultima = conn.execute(
        "SELECT v.id, v.version, s.schema_definition "
        "FROM schema_versions v JOIN schema_snapshots s ON s.schema_version_id = v.id "
        "WHERE v.endpoint = ? ORDER BY v.version DESC LIMIT 1",
        (task["endpoint"],),
    ).fetchone()
    conocido = json.loads(ultima[2]) if ultima else {}
    campos_nuevos, tipos_nuevos = find_changes(conocido, observado)

    if ultima and not campos_nuevos and not tipos_nuevos:
        conn.execute("UPDATE assets SET schema_version_id = ? WHERE id = ?", (ultima[0], asset_id))
        mensaje = f"Schema sin cambios (version {ultima[1]})"
        log_event(conn, task["id"], worker_id, "SCHEMA_UNCHANGED", mensaje)
        return mensaje

    acumulado = merge_schemas(conocido, observado)
    hash_nuevo = schema_hash(acumulado)
    version = ultima[1] + 1 if ultima else 1
    cursor = conn.execute(
        "INSERT INTO schema_versions (endpoint, version, schema_hash) VALUES (?, ?, ?)",
        (task["endpoint"], version, hash_nuevo),
    )
    version_id = cursor.lastrowid
    conn.execute(
        "INSERT INTO schema_snapshots (schema_version_id, schema_definition, source_asset_id) "
        "VALUES (?, ?, ?)",
        (version_id, schema_to_json(acumulado), asset_id),
    )
    conn.execute("UPDATE assets SET schema_version_id = ? WHERE id = ?", (version_id, asset_id))
    if ultima:
        mensaje = (f"Version {version} del schema creada: {len(campos_nuevos)} campos nuevos, "
                   f"{len(tipos_nuevos)} tipos nuevos (hash {hash_nuevo[:12]})")
    else:
        mensaje = f"Primera version del schema creada: {len(acumulado)} campos (hash {hash_nuevo[:12]})"
    log_event(conn, task["id"], worker_id, "SCHEMA_VERSIONED", mensaje)
    return mensaje


def save_success(conn, worker_id, task, response):
    """Guarda la respuesta en assets, versiona el schema y marca la tarea como DONE.

    Todo ocurre en una sola transaccion. Devuelve (id del asset, mensaje del schema)."""
    payload = json.dumps(response.data, ensure_ascii=False)
    external_id = None
    if task["task_type"] == "LOOKUP":
        external_id = json.loads(task["params"]).get("id")
    with transaction(conn):
        cursor = conn.execute(
            "INSERT INTO assets (task_id, endpoint, external_id, url, http_status, payload) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (task["id"], task["endpoint"], external_id, response.url, response.status_code, payload),
        )
        asset_id = cursor.lastrowid
        log_event(conn, task["id"], worker_id, "CAPTURED",
                  f"Respuesta guardada en assets (id {asset_id}, {len(payload)} caracteres)")
        mensaje_schema = update_schema(conn, worker_id, task, asset_id, response.data)
        conn.execute(
            "UPDATE task_queue SET status = 'DONE', finished_at = datetime('now'), "
            "error_message = NULL WHERE id = ?",
            (task["id"],),
        )
        log_event(conn, task["id"], worker_id, "FINISHED", "Tarea finalizada")
    return asset_id, mensaje_schema


def mark_failed(conn, task_id, message):
    """Deja la tarea en estado ERROR con el detalle del ultimo error."""
    conn.execute(
        "UPDATE task_queue SET status = 'ERROR', finished_at = datetime('now'), error_message = ? "
        "WHERE id = ?",
        (message, task_id),
    )


def run_one_task(conn, client, worker_id, sleep=time.sleep, say=print):
    """Procesa una tarea pendiente. Devuelve 'DONE', 'ERROR' o None si no habia tareas."""
    task = claim_task(conn, worker_id)
    if task is None:
        say("No hay tareas pendientes.")
        return None
    say(f"Tarea {task['id']} ({task['task_type']}) tomada por {worker_id}")

    for attempt in range(1, MAX_ATTEMPTS + 1):
        conn.execute("UPDATE task_queue SET attempts = ? WHERE id = ?", (attempt, task["id"]))
        try:
            response = fetch(client, task)
        except (MusicBrainzError, ValueError) as error:
            reintentar = attempt < MAX_ATTEMPTS and is_retryable(error)
            mensaje = f"Intento {attempt}/{MAX_ATTEMPTS} fallo: {error}"
            if not reintentar:
                mensaje += (" (se agotaron los intentos)" if attempt == MAX_ATTEMPTS
                            else " (error no recuperable, no se reintenta)")
            log_event(conn, task["id"], worker_id, "ERROR", mensaje)
            say(mensaje)
            if reintentar:
                espera = BACKOFF_SECONDS * 2 ** (attempt - 1)
                say(f"Reintentando en {espera} segundos...")
                sleep(espera)
                continue
            mark_failed(conn, task["id"], str(error))
            say(f"Tarea {task['id']} terminada con error.")
            return "ERROR"

        asset_id, mensaje_schema = save_success(conn, worker_id, task, response)
        say(f"Respuesta guardada (asset {asset_id}, HTTP {response.status_code})")
        say(mensaje_schema)
        say(f"Tarea {task['id']} finalizada correctamente.")
        return "DONE"