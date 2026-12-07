-- Esquema de la base de datos del worker de MusicBrainz (SQLite3)

PRAGMA foreign_keys = ON;

-- Tareas a procesar
CREATE TABLE IF NOT EXISTS task_queue (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    task_type     TEXT NOT NULL CHECK (task_type IN ('SEARCH', 'LOOKUP')),
    endpoint      TEXT NOT NULL,
    params        TEXT NOT NULL,                      -- JSON con los parametros del pedido
    status        TEXT NOT NULL DEFAULT 'PENDING'
                  CHECK (status IN ('PENDING', 'RUNNING', 'DONE', 'ERROR')),
    attempts      INTEGER NOT NULL DEFAULT 0,
    worker_id     TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    started_at    TEXT,
    finished_at   TEXT,
    error_message TEXT
);

-- Versiones del schema, una numeracion por endpoint
CREATE TABLE IF NOT EXISTS schema_versions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    endpoint    TEXT NOT NULL,
    version     INTEGER NOT NULL,
    schema_hash TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (endpoint, version)
);

-- Respuestas completas capturadas de la API
CREATE TABLE IF NOT EXISTS assets (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id           INTEGER NOT NULL REFERENCES task_queue (id),
    endpoint          TEXT NOT NULL,
    external_id       TEXT,                           -- ID del disco (tareas LOOKUP)
    url               TEXT NOT NULL,
    http_status       INTEGER NOT NULL,
    payload           TEXT NOT NULL,                  -- respuesta completa en JSON
    schema_version_id INTEGER REFERENCES schema_versions (id),
    fetched_at        TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Contenido (campos y tipos) de cada version de schema
CREATE TABLE IF NOT EXISTS schema_snapshots (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    schema_version_id INTEGER NOT NULL UNIQUE REFERENCES schema_versions (id),
    schema_definition TEXT NOT NULL,                  -- JSON con rutas y tipos
    source_asset_id   INTEGER NOT NULL REFERENCES assets (id),
    created_at        TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Registro de lo que hace el worker
CREATE TABLE IF NOT EXISTS worker_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER NOT NULL REFERENCES task_queue (id),
    worker_id  TEXT,
    event_type TEXT NOT NULL
               CHECK (event_type IN ('ASSIGNED', 'CAPTURED', 'SCHEMA_UNCHANGED',
                                     'SCHEMA_VERSIONED', 'FINISHED', 'ERROR')),
    message    TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_task_queue_status ON task_queue (status);
CREATE INDEX IF NOT EXISTS idx_assets_task_id ON assets (task_id);
CREATE INDEX IF NOT EXISTS idx_worker_events_task_id ON worker_events (task_id);
