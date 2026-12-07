"""Tests del worker. Usan una base temporal y un cliente falso, no hacen pedidos reales."""

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.musicbrainz_client import ApiResponse, MusicBrainzError  # noqa: E402
from src.worker import claim_task, run_one_task  # noqa: E402

SCHEMA = (ROOT / "db" / "schema.sql").read_text(encoding="utf-8")


class FakeClient:
    """Devuelve (o levanta) lo que se le indique, en orden."""

    def __init__(self, resultados):
        self.resultados = list(resultados)
        self.llamadas = []

    def _siguiente(self, nombre, args):
        self.llamadas.append((nombre, args))
        resultado = self.resultados.pop(0)
        if isinstance(resultado, Exception):
            raise resultado
        return resultado

    def search_releases(self, query, limit=10, offset=0):
        return self._siguiente("search", (query, limit, offset))

    def lookup_release(self, mbid, inc=None):
        return self._siguiente("lookup", (mbid, inc))


def ok(data=None, url="https://fake/ws/2/release"):
    return ApiResponse(url=url, status_code=200, data=data if data is not None else {"count": 1})


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.carpeta = tempfile.TemporaryDirectory()
        self.ruta = str(Path(self.carpeta.name) / "test.db")
        self.conn = self.nueva_conexion()
        self.conn.executescript(SCHEMA)
        self.pausas = []

    def tearDown(self):
        self.conn.close()
        self.carpeta.cleanup()

    def nueva_conexion(self):
        conn = sqlite3.connect(self.ruta)
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def encolar(self, task_type, endpoint, params):
        cursor = self.conn.execute(
            "INSERT INTO task_queue (task_type, endpoint, params) VALUES (?, ?, ?)",
            (task_type, endpoint, json.dumps(params)),
        )
        self.conn.commit()
        return cursor.lastrowid

    def correr(self, client):
        return run_one_task(self.conn, client, "worker-test", sleep=self.pausas.append, say=lambda _: None)

    def tarea(self, task_id):
        return self.conn.execute(
            "SELECT status, attempts, worker_id, error_message FROM task_queue WHERE id = ?", (task_id,)
        ).fetchone()

    def eventos(self, task_id):
        filas = self.conn.execute(
            "SELECT event_type FROM worker_events WHERE task_id = ? ORDER BY id", (task_id,)
        ).fetchall()
        return [tipo for (tipo,) in filas]

    def test_sin_tareas_pendientes_devuelve_none(self):
        self.assertIsNone(self.correr(FakeClient([])))

    def test_busqueda_exitosa_guarda_asset_y_eventos(self):
        task_id = self.encolar("SEARCH", "/release", {"query": 'artist:"Queen"', "limit": 5, "offset": 0})
        client = FakeClient([ok({"count": 7, "releases": []})])
        self.assertEqual(self.correr(client), "DONE")

        self.assertEqual(client.llamadas, [("search", ('artist:"Queen"', 5, 0))])
        estado, intentos, worker, error = self.tarea(task_id)
        self.assertEqual((estado, intentos, worker, error), ("DONE", 1, "worker-test", None))
        self.assertEqual(self.eventos(task_id), ["ASSIGNED", "CAPTURED", "SCHEMA_VERSIONED", "FINISHED"])
        asset = self.conn.execute(
            "SELECT endpoint, external_id, http_status, payload FROM assets WHERE task_id = ?", (task_id,)
        ).fetchone()
        self.assertEqual(asset[:3], ("/release", None, 200))
        self.assertEqual(json.loads(asset[3])["count"], 7)

    def test_detalle_guarda_el_id_del_disco(self):
        task_id = self.encolar("LOOKUP", "/release/{id}", {"id": "abc-123", "inc": "artists+recordings"})
        client = FakeClient([ok({"title": "Thriller"})])
        self.assertEqual(self.correr(client), "DONE")
        self.assertEqual(client.llamadas, [("lookup", ("abc-123", "artists+recordings"))])
        externo = self.conn.execute("SELECT external_id FROM assets WHERE task_id = ?", (task_id,)).fetchone()
        self.assertEqual(externo[0], "abc-123")

    def test_toma_primero_la_tarea_mas_antigua(self):
        primera = self.encolar("SEARCH", "/release", {"query": "a"})
        segunda = self.encolar("SEARCH", "/release", {"query": "b"})
        self.correr(FakeClient([ok()]))
        self.assertEqual(self.tarea(primera)[0], "DONE")
        self.assertEqual(self.tarea(segunda)[0], "PENDING")

    def test_una_tarea_solo_la_puede_tomar_un_worker(self):
        task_id = self.encolar("SEARCH", "/release", {"query": "a"})
        otra_conexion = self.nueva_conexion()
        try:
            primero = claim_task(self.conn, "worker-1")
            segundo = claim_task(otra_conexion, "worker-2")
        finally:
            otra_conexion.close()
        self.assertEqual(primero["id"], task_id)
        self.assertIsNone(segundo)
        self.assertEqual(self.tarea(task_id)[2], "worker-1")
        self.assertEqual(self.eventos(task_id), ["ASSIGNED"])

    def test_reintenta_errores_temporales_y_termina_bien(self):
        task_id = self.encolar("SEARCH", "/release", {"query": "a"})
        client = FakeClient([MusicBrainzError("HTTP 503", status_code=503),
                             MusicBrainzError("Error de red"), ok()])
        self.assertEqual(self.correr(client), "DONE")
        self.assertEqual(self.tarea(task_id)[:2], ("DONE", 3))
        self.assertEqual(self.pausas, [2, 4])
        self.assertEqual(self.eventos(task_id),
                         ["ASSIGNED", "ERROR", "ERROR", "CAPTURED", "SCHEMA_VERSIONED", "FINISHED"])

    def test_si_se_agotan_los_intentos_la_tarea_queda_en_error(self):
        task_id = self.encolar("SEARCH", "/release", {"query": "a"})
        client = FakeClient([MusicBrainzError("HTTP 503", status_code=503)] * 3)
        self.assertEqual(self.correr(client), "ERROR")
        estado, intentos, _, error = self.tarea(task_id)
        self.assertEqual((estado, intentos), ("ERROR", 3))
        self.assertIn("503", error)
        self.assertEqual(self.eventos(task_id), ["ASSIGNED", "ERROR", "ERROR", "ERROR"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0], 0)

    def test_error_no_recuperable_no_se_reintenta(self):
        task_id = self.encolar("LOOKUP", "/release/{id}", {"id": "no-existe"})
        client = FakeClient([MusicBrainzError("HTTP 404", status_code=404)])
        self.assertEqual(self.correr(client), "ERROR")
        self.assertEqual(self.tarea(task_id)[:2], ("ERROR", 1))
        self.assertEqual(self.pausas, [])

    def test_tarea_con_parametros_incompletos_queda_en_error(self):
        task_id = self.encolar("SEARCH", "/release", {"limit": 5})
        self.assertEqual(self.correr(FakeClient([])), "ERROR")
        self.assertEqual(self.tarea(task_id)[:2], ("ERROR", 1))
        self.assertIn("query", self.tarea(task_id)[3])

    # --- Versionado de schema ---

    def procesar(self, task_type, endpoint, params, data):
        """Encola una tarea, la procesa con la respuesta indicada y devuelve su id."""
        task_id = self.encolar(task_type, endpoint, params)
        self.assertEqual(self.correr(FakeClient([ok(data)])), "DONE")
        return task_id

    def versiones(self, endpoint="/release"):
        return self.conn.execute(
            "SELECT version, schema_hash FROM schema_versions WHERE endpoint = ? ORDER BY version",
            (endpoint,),
        ).fetchall()

    def definicion(self, version_id):
        fila = self.conn.execute(
            "SELECT schema_definition FROM schema_snapshots WHERE schema_version_id = ?", (version_id,)
        ).fetchone()
        return json.loads(fila[0])

    def test_la_primera_respuesta_crea_la_version_1(self):
        task_id = self.procesar("SEARCH", "/release", {"query": "a"}, {"count": 1, "releases": []})
        self.assertEqual([v for v, _ in self.versiones()], [1])
        version_id, = self.conn.execute("SELECT id FROM schema_versions").fetchone()
        self.assertEqual(self.definicion(version_id)["count"], ["number"])
        asset = self.conn.execute(
            "SELECT schema_version_id FROM assets WHERE task_id = ?", (task_id,)
        ).fetchone()
        self.assertEqual(asset[0], version_id)
        snapshot = self.conn.execute("SELECT source_asset_id FROM schema_snapshots").fetchone()
        self.assertIsNotNone(snapshot[0])

    def test_misma_estructura_con_otros_valores_no_crea_version(self):
        self.procesar("SEARCH", "/release", {"query": "a"}, {"count": 1, "titulo": "Thriller"})
        segunda = self.procesar("SEARCH", "/release", {"query": "b"}, {"count": 99, "titulo": "Bad"})
        self.assertEqual(len(self.versiones()), 1)
        self.assertEqual(self.eventos(segunda), ["ASSIGNED", "CAPTURED", "SCHEMA_UNCHANGED", "FINISHED"])
        versiones_de_assets = {fila[0] for fila in self.conn.execute("SELECT schema_version_id FROM assets")}
        self.assertEqual(len(versiones_de_assets), 1)

    def test_un_campo_nuevo_crea_la_version_2(self):
        self.procesar("SEARCH", "/release", {"query": "a"}, {"count": 1})
        segunda = self.procesar("SEARCH", "/release", {"query": "b"}, {"count": 1, "packaging": "Jewel Case"})
        versiones = self.versiones()
        self.assertEqual([v for v, _ in versiones], [1, 2])
        self.assertNotEqual(versiones[0][1], versiones[1][1])
        version_2, = self.conn.execute("SELECT id FROM schema_versions WHERE version = 2").fetchone()
        self.assertEqual(self.definicion(version_2)["packaging"], ["string"])
        self.assertEqual(self.eventos(segunda)[2], "SCHEMA_VERSIONED")

    def test_que_falte_un_campo_no_es_un_cambio(self):
        self.procesar("SEARCH", "/release", {"query": "a"}, {"count": 1, "packaging": "Jewel Case"})
        self.procesar("SEARCH", "/release", {"query": "b"}, {"count": 2})
        self.assertEqual(len(self.versiones()), 1)

    def test_un_tipo_nuevo_en_un_campo_conocido_crea_version(self):
        self.procesar("SEARCH", "/release", {"query": "a"}, {"valor": 1})
        self.procesar("SEARCH", "/release", {"query": "b"}, {"valor": "1"})
        self.assertEqual(len(self.versiones()), 2)
        version_2, = self.conn.execute("SELECT id FROM schema_versions WHERE version = 2").fetchone()
        self.assertEqual(self.definicion(version_2)["valor"], ["number", "string"])
        # Una vez conocido el tipo, repetirlo ya no es un cambio
        self.procesar("SEARCH", "/release", {"query": "c"}, {"valor": "otra vez"})
        self.assertEqual(len(self.versiones()), 2)

    def test_cada_endpoint_lleva_su_propia_numeracion(self):
        self.procesar("SEARCH", "/release", {"query": "a"}, {"count": 1})
        self.procesar("LOOKUP", "/release/{id}", {"id": "abc"}, {"title": "Thriller"})
        self.assertEqual([v for v, _ in self.versiones("/release")], [1])
        self.assertEqual([v for v, _ in self.versiones("/release/{id}")], [1])

    def test_si_falla_la_tarea_no_se_crea_ninguna_version(self):
        self.encolar("SEARCH", "/release", {"query": "a"})
        self.correr(FakeClient([MusicBrainzError("HTTP 404", status_code=404)]))
        self.assertEqual(self.versiones(), [])


if __name__ == "__main__":
    unittest.main()