"""Tests de la inferencia, comparacion y hash del schema."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.schema import find_changes, infer_schema, merge_schemas, schema_hash  # noqa: E402


class InferSchemaTests(unittest.TestCase):
    def test_rutas_y_tipos_de_una_respuesta_anidada(self):
        datos = {
            "count": 2,
            "releases": [{"id": "x", "score": 100, "tags": ["a"], "packaging": None, "ok": True}],
        }
        schema = infer_schema(datos)
        self.assertEqual(schema["$"], ["object"])
        self.assertEqual(schema["count"], ["number"])
        self.assertEqual(schema["releases"], ["array"])
        self.assertEqual(schema["releases[]"], ["object"])
        self.assertEqual(schema["releases[].id"], ["string"])
        self.assertEqual(schema["releases[].tags[]"], ["string"])
        self.assertEqual(schema["releases[].packaging"], ["null"])
        self.assertEqual(schema["releases[].ok"], ["boolean"])

    def test_si_un_campo_tiene_varios_tipos_en_la_misma_respuesta_los_guarda_todos(self):
        schema = infer_schema({"items": [{"v": 1}, {"v": "texto"}, {"v": None}]})
        self.assertEqual(schema["items[].v"], ["null", "number", "string"])

    def test_lista_vacia_y_raiz_que_no_es_objeto(self):
        self.assertEqual(infer_schema({"items": []}), {"$": ["object"], "items": ["array"]})
        self.assertEqual(infer_schema([1, 2]), {"$": ["array"], "$[]": ["number"]})


class ChangesTests(unittest.TestCase):
    def test_sin_cambios_cuando_todo_ya_se_conocia(self):
        conocido = infer_schema({"a": 1, "b": "x"})
        self.assertEqual(find_changes(conocido, infer_schema({"a": 5})), ([], []))

    def test_detecta_campos_nuevos_y_tipos_nuevos(self):
        conocido = infer_schema({"a": 1, "b": "x"})
        nuevos, tipos = find_changes(conocido, infer_schema({"a": "uno", "c": True}))
        self.assertEqual(nuevos, ["c"])
        self.assertEqual(tipos, ["a"])

    def test_merge_acumula_sin_perder_nada(self):
        unido = merge_schemas(infer_schema({"a": 1}), infer_schema({"a": "x", "b": None}))
        self.assertEqual(unido["a"], ["number", "string"])
        self.assertEqual(unido["b"], ["null"])


class HashTests(unittest.TestCase):
    def test_el_hash_no_depende_del_orden_ni_de_los_valores(self):
        uno = infer_schema({"a": 1, "b": {"c": "x"}})
        otro = infer_schema({"b": {"c": "otro valor"}, "a": 999})
        self.assertEqual(schema_hash(uno), schema_hash(otro))

    def test_el_hash_cambia_si_cambia_la_estructura(self):
        base = infer_schema({"a": 1})
        self.assertNotEqual(schema_hash(base), schema_hash(infer_schema({"a": 1, "b": 2})))
        self.assertNotEqual(schema_hash(base), schema_hash(infer_schema({"a": "1"})))

    def test_el_hash_tiene_formato_sha256(self):
        self.assertRegex(schema_hash(infer_schema({"a": 1})), r"^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()