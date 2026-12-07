"""Worker CLI para consumir la API de MusicBrainz y versionar el schema de las respuestas."""

import argparse
import json
import os
import sqlite3
import sys
import uuid
from pathlib import Path

from src.schema import find_changes

BASE_DIR = Path(__file__).resolve().parent
SCHEMA_PATH = BASE_DIR / "db" / "schema.sql"
# La ruta de la base se puede cambiar con la variable de entorno DB_PATH
DB_PATH = Path(os.environ.get("DB_PATH", BASE_DIR / "db" / "musicbrainz_worker.db"))

# Endpoints de MusicBrainz. El de detalle se guarda con {id} para que todos los
# discos compartan el mismo endpoint a la hora de versionar el schema.
ENDPOINT_SEARCH = "/release"
ENDPOINT_LOOKUP = "/release/{id}"
LOOKUP_INC = "artists+recordings+labels"

# Nombre con el que el worker se identifica en la base (se puede cambiar con WORKER_ID)
WORKER_ID = os.environ.get("WORKER_ID", "worker-1")


def connect():
    """Abre la conexion a la base de datos con las claves foraneas activadas."""
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def require_db():
    """Corta con un mensaje claro si todavia no se creo la base."""
    if not DB_PATH.exists():
        sys.exit("La base de datos no existe. Ejecuta primero: python main.py --init-db")


def init_db():
    """Crea las tablas si no existen, usando db/schema.sql."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    with connect() as conn:
        conn.executescript(schema)
        tablas = conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    print(f"Base de datos lista en: {DB_PATH}")
    print("Tablas: " + ", ".join(nombre for (nombre,) in tablas))


def escape_quotes(texto):
    """Escapa comillas y barras para usar el texto dentro de una query de MusicBrainz."""
    return texto.replace("\\", "\\\\").replace('"', '\\"')


def build_query(artist, release):
    """Arma la query de busqueda, por ejemplo: release:"Thriller" AND artist:"Michael Jackson"."""
    partes = []
    if release:
        partes.append(f'release:"{escape_quotes(release)}"')
    if artist:
        partes.append(f'artist:"{escape_quotes(artist)}"')
    return " AND ".join(partes)


def queue_task(task_type, endpoint, params):
    """Inserta una tarea PENDING en task_queue y devuelve su id."""
    require_db()
    with connect() as conn:
        cursor = conn.execute(
            "INSERT INTO task_queue (task_type, endpoint, params) VALUES (?, ?, ?)",
            (task_type, endpoint, json.dumps(params, ensure_ascii=False)),
        )
        return cursor.lastrowid


def queue_search(artist, release, limit):
    """Encola una tarea de busqueda de discos por artista y/o titulo."""
    params = {"query": build_query(artist, release), "limit": limit, "offset": 0}
    task_id = queue_task("SEARCH", ENDPOINT_SEARCH, params)
    print(f"Tarea {task_id} encolada (SEARCH): {params['query']}")


def queue_lookup(mbid):
    """Encola una tarea de detalle para el disco con ese ID."""
    params = {"id": mbid, "inc": LOOKUP_INC}
    task_id = queue_task("LOOKUP", ENDPOINT_LOOKUP, params)
    print(f"Tarea {task_id} encolada (LOOKUP): {mbid}")


def list_tasks():
    """Muestra todas las tareas con su estado."""
    require_db()
    with connect() as conn:
        filas = conn.execute(
            "SELECT id, task_type, status, attempts, created_at, params "
            "FROM task_queue ORDER BY id"
        ).fetchall()
    if not filas:
        print("No hay tareas en la cola.")
        return
    print(f"{'ID':<4} {'TIPO':<7} {'ESTADO':<8} {'INTENTOS':<9} {'CREADA':<19}  PARAMETROS")
    for task_id, tipo, estado, intentos, creada, params in filas:
        datos = json.loads(params)
        resumen = datos.get("query") or datos.get("id")
        print(f"{task_id:<4} {tipo:<7} {estado:<8} {intentos:<9} {creada:<19}  {resumen}")


def process_one():
    """Procesa una tarea pendiente: la toma, consulta MusicBrainz y guarda el resultado."""
    require_db()
    try:
        from src.musicbrainz_client import MusicBrainzClient, MusicBrainzError
        from src.worker import run_one_task
    except ModuleNotFoundError:
        sys.exit("Falta instalar la libreria requests. Ejecuta: pip install -r requirements.txt")

    try:
        client = MusicBrainzClient()
    except MusicBrainzError as error:
        sys.exit(f"Error de configuracion: {error}")

    conn = connect()
    try:
        run_one_task(conn, client, WORKER_ID)
    finally:
        conn.close()


def list_events(task_id=None):
    """Muestra los eventos registrados por el worker, de todas las tareas o de una."""
    require_db()
    consulta = "SELECT id, task_id, worker_id, event_type, created_at, message FROM worker_events"
    parametros = ()
    if task_id is not None:
        consulta += " WHERE task_id = ?"
        parametros = (task_id,)
    with connect() as conn:
        filas = conn.execute(consulta + " ORDER BY id", parametros).fetchall()
    if not filas:
        print("No hay eventos registrados.")
        return
    print(f"{'ID':<4} {'TAREA':<6} {'WORKER':<10} {'EVENTO':<17} {'FECHA':<19}  MENSAJE")
    for evento_id, tarea, worker, tipo, fecha, mensaje in filas:
        print(f"{evento_id:<4} {tarea:<6} {worker or '-':<10} {tipo:<17} {fecha:<19}  {mensaje or ''}")


def format_length(milisegundos):
    """Convierte una duracion en milisegundos a minutos:segundos."""
    if not milisegundos:
        return "-"
    minutos, segundos = divmod(round(milisegundos / 1000), 60)
    return f"{minutos}:{segundos:02d}"


def artist_names(artist_credit):
    return ", ".join(parte.get("name", "?") for parte in (artist_credit or [])) or "-"


def show_asset(asset_id):
    """Muestra un resumen de una respuesta guardada. Para busquedas, lista los discos con su ID."""
    require_db()
    with connect() as conn:
        fila = conn.execute(
            "SELECT task_id, endpoint, url, http_status, payload, fetched_at FROM assets WHERE id = ?",
            (asset_id,),
        ).fetchone()
    if fila is None:
        sys.exit(f"No existe el asset {asset_id}. Revisa los ids con --list-events.")
    task_id, endpoint, url, http_status, payload, fetched_at = fila
    datos = json.loads(payload)
    print(f"Asset {asset_id} | tarea {task_id} | {endpoint} | HTTP {http_status} | {fetched_at}")
    print(f"URL: {url}")
    print()

    if endpoint == ENDPOINT_SEARCH:
        discos = datos.get("releases", [])
        print(f"Resultados: {len(discos)} de {datos.get('count')} en total")
        print(f"{'ID':<36}  {'SCORE':<5} {'TIPO':<8} {'FECHA':<10} {'PAIS':<4}  TITULO - ARTISTA")
        for disco in discos:
            tipo = (disco.get("release-group") or {}).get("primary-type") or "-"
            print(f"{disco.get('id', '?'):<36}  {disco.get('score', '-'):<5} {tipo:<8} "
                  f"{disco.get('date', '-'):<10} {disco.get('country', '-'):<4}  "
                  f"{disco.get('title', '?')} - {artist_names(disco.get('artist-credit'))}")
        print()
        print("Para pedir el detalle de un disco: python main.py --queue-lookup <ID>")
    elif endpoint == ENDPOINT_LOOKUP:
        sellos = ", ".join(info["label"]["name"] for info in datos.get("label-info", [])
                           if info.get("label")) or "-"
        print(f"Disco: {datos.get('title')} - {artist_names(datos.get('artist-credit'))}")
        print(f"Fecha: {datos.get('date', '-')} | Pais: {datos.get('country', '-')} | Sello: {sellos}")
        for medio in datos.get("media", []):
            print()
            print(f"Medio {medio.get('position', '')} ({medio.get('format') or 'sin formato'}), "
                  f"{len(medio.get('tracks', []))} temas:")
            for tema in medio.get("tracks", []):
                print(f"  {tema.get('position', '?'):>2}. {tema.get('title', '?')} "
                      f"({format_length(tema.get('length'))})")
    else:
        print(payload[:500])


def list_schemas():
    """Muestra las versiones de schema detectadas, agrupadas por endpoint."""
    require_db()
    with connect() as conn:
        filas = conn.execute(
            "SELECT v.id, v.endpoint, v.version, v.schema_hash, v.created_at, "
            "s.schema_definition, s.source_asset_id "
            "FROM schema_versions v JOIN schema_snapshots s ON s.schema_version_id = v.id "
            "ORDER BY v.endpoint, v.version"
        ).fetchall()
    if not filas:
        print("Todavia no hay versiones de schema. Procesa alguna tarea con --process-one.")
        return
    print(f"{'ID':<4} {'ENDPOINT':<15} {'VERSION':<8} {'CAMPOS':<7} {'HASH':<14} {'CREADA':<19}  ASSET ORIGEN")
    for version_id, endpoint, version, hash_, creada, definicion, asset in filas:
        campos = len(json.loads(definicion))
        print(f"{version_id:<4} {endpoint:<15} {version:<8} {campos:<7} {hash_[:12]:<14} {creada:<19}  {asset}")
    print()
    print("Para ver el detalle de una version: python main.py --show-schema <ID>")


def show_schema(version_id):
    """Muestra una version de schema: sus campos y, si no es la primera, que cambio."""
    require_db()
    with connect() as conn:
        fila = conn.execute(
            "SELECT v.endpoint, v.version, v.schema_hash, v.created_at, s.schema_definition, "
            "s.source_asset_id FROM schema_versions v "
            "JOIN schema_snapshots s ON s.schema_version_id = v.id WHERE v.id = ?",
            (version_id,),
        ).fetchone()
        if fila is None:
            sys.exit(f"No existe la version {version_id}. Revisa los ids con --list-schemas.")
        endpoint, version, hash_, creada, definicion, asset = fila
        anterior = conn.execute(
            "SELECT s.schema_definition FROM schema_versions v "
            "JOIN schema_snapshots s ON s.schema_version_id = v.id "
            "WHERE v.endpoint = ? AND v.version = ?",
            (endpoint, version - 1),
        ).fetchone()
    schema = json.loads(definicion)
    print(f"Endpoint {endpoint} | version {version} | {len(schema)} campos | {creada}")
    print(f"Hash: {hash_}")
    print(f"Detectada en el asset {asset}")
    print()
    if anterior:
        nuevos, tipos = find_changes(json.loads(anterior[0]), schema)
        print(f"Cambios respecto de la version {version - 1}:")
        for ruta in nuevos:
            print(f"  + campo nuevo: {ruta} ({', '.join(schema[ruta])})")
        for ruta in tipos:
            print(f"  ~ tipo nuevo:  {ruta} (ahora: {', '.join(schema[ruta])})")
    else:
        print("Campos de la primera version:")
        for ruta, tipos in schema.items():
            print(f"  {ruta}: {', '.join(tipos)}")


def check_api():
    """Prueba el cliente contra MusicBrainz (una busqueda y un detalle) sin tocar la base."""
    try:
        from src.musicbrainz_client import MusicBrainzClient, MusicBrainzError
    except ModuleNotFoundError:
        sys.exit("Falta instalar la libreria requests. Ejecuta: pip install -r requirements.txt")

    try:
        client = MusicBrainzClient()
        busqueda = client.search_releases('release:"Thriller" AND artist:"Michael Jackson"', limit=1)
        discos = busqueda.data.get("releases", [])
        print(f"Busqueda OK (HTTP {busqueda.status_code}): {busqueda.data.get('count')} resultados en total")
        if not discos:
            sys.exit("La busqueda no devolvio discos.")
        primero = discos[0]
        print(f"Primer disco: {primero.get('title')} ({primero.get('id')})")

        detalle = client.lookup_release(primero["id"])
        temas = sum(len(medio.get("tracks", [])) for medio in detalle.data.get("media", []))
        print(f"Detalle OK (HTTP {detalle.status_code}): '{detalle.data.get('title')}' con {temas} temas")
    except MusicBrainzError as error:
        sys.exit(f"Error al consultar MusicBrainz: {error}")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # titulos con caracteres que la consola no soporte
    parser = argparse.ArgumentParser(description="Worker de MusicBrainz")
    parser.add_argument("--init-db", action="store_true", help="Crea las tablas de SQLite")
    parser.add_argument("--queue-search", action="store_true",
                        help="Encola una busqueda (usar con --artist y/o --release)")
    parser.add_argument("--artist", help="Nombre del artista a buscar")
    parser.add_argument("--release", help="Titulo del disco a buscar")
    parser.add_argument("--limit", type=int, default=10,
                        help="Cantidad maxima de resultados de la busqueda (por defecto 10)")
    parser.add_argument("--queue-lookup", metavar="ID",
                        help="Encola el detalle del disco con ese ID")
    parser.add_argument("--list-tasks", action="store_true", help="Lista las tareas y su estado")
    parser.add_argument("--process-one", action="store_true",
                        help="Procesa la tarea pendiente mas antigua")
    parser.add_argument("--list-events", action="store_true",
                        help="Lista los eventos del worker (usar --task para filtrar por tarea)")
    parser.add_argument("--task", type=int, metavar="ID", help="Numero de tarea para --list-events")
    parser.add_argument("--show-asset", type=int, metavar="ID",
                        help="Muestra el contenido de una respuesta guardada")
    parser.add_argument("--list-schemas", action="store_true",
                        help="Lista las versiones de schema detectadas")
    parser.add_argument("--show-schema", type=int, metavar="ID",
                        help="Muestra los campos de una version de schema y sus cambios")
    parser.add_argument("--check-api", action="store_true",
                        help="Prueba la conexion con MusicBrainz (no usa la base de datos)")
    args = parser.parse_args()

    if (args.artist or args.release) and not args.queue_search:
        parser.error("--artist y --release se usan junto con --queue-search")
    if args.task is not None and not args.list_events:
        parser.error("--task se usa junto con --list-events")

    if args.init_db:
        init_db()
    elif args.queue_search:
        if not (args.artist or args.release):
            parser.error("--queue-search necesita --artist y/o --release")
        if args.limit < 1:
            parser.error("--limit tiene que ser un numero mayor a 0")
        queue_search(args.artist, args.release, args.limit)
    elif args.queue_lookup:
        try:
            uuid.UUID(args.queue_lookup)
        except ValueError:
            parser.error("el ID del disco no tiene formato valido (ejemplo: 031c1f26-ab8b-488c-b793-e34a9340d245)")
        queue_lookup(args.queue_lookup)
    elif args.list_tasks:
        list_tasks()
    elif args.process_one:
        process_one()
    elif args.list_events:
        list_events(args.task)
    elif args.show_asset is not None:
        show_asset(args.show_asset)
    elif args.list_schemas:
        list_schemas()
    elif args.show_schema is not None:
        show_schema(args.show_schema)
    elif args.check_api:
        check_api()
    else:
        parser.print_help()


if __name__ == "__main__":
    main()