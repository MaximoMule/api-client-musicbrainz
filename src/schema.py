"""Inferencia, comparacion y hash del schema (la estructura) de una respuesta JSON.

Un schema es un diccionario {ruta: [tipos]}. Por ejemplo:

    {"$": ["object"], "count": ["number"], "releases": ["array"],
     "releases[]": ["object"], "releases[].id": ["string"]}

Solo importa la forma de la respuesta, nunca los valores.
"""

import hashlib
import json


def type_name(value):
    """Nombre del tipo de un valor JSON."""
    if value is None:
        return "null"
    if isinstance(value, bool):  # va antes que number porque bool es un tipo de int en Python
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def infer_schema(data):
    """Recorre el JSON y devuelve {ruta: [tipos encontrados]}."""
    encontrados = {}

    def visitar(valor, ruta):
        encontrados.setdefault(ruta, set()).add(type_name(valor))
        if isinstance(valor, dict):
            for clave, hijo in valor.items():
                visitar(hijo, clave if ruta == "$" else f"{ruta}.{clave}")
        elif isinstance(valor, list):
            for elemento in valor:
                visitar(elemento, f"{ruta}[]")

    visitar(data, "$")
    return {ruta: sorted(tipos) for ruta, tipos in sorted(encontrados.items())}


def find_changes(known, observed):
    """Compara lo observado en una respuesta contra el schema acumulado.

    Devuelve (campos_nuevos, tipos_nuevos):
      - campos_nuevos: rutas que el schema acumulado no conocia.
      - tipos_nuevos: rutas conocidas que ahora aparecen con un tipo que no se habia visto.
    Que a la respuesta le falte un campo conocido NO cuenta como cambio.
    """
    campos_nuevos = sorted(ruta for ruta in observed if ruta not in known)
    tipos_nuevos = sorted(
        ruta for ruta in observed if ruta in known and not set(observed[ruta]) <= set(known[ruta])
    )
    return campos_nuevos, tipos_nuevos


def merge_schemas(known, observed):
    """Une el schema acumulado con lo observado (el schema solo crece)."""
    unido = {ruta: set(tipos) for ruta, tipos in known.items()}
    for ruta, tipos in observed.items():
        unido.setdefault(ruta, set()).update(tipos)
    return {ruta: sorted(tipos) for ruta, tipos in sorted(unido.items())}


def schema_hash(schema):
    """Hash SHA-256 determinista: no depende del orden de los campos ni de los valores."""
    lineas = [f"{ruta}:{'|'.join(sorted(tipos))}" for ruta, tipos in sorted(schema.items())]
    return hashlib.sha256("\n".join(lineas).encode("utf-8")).hexdigest()


def schema_to_json(schema):
    return json.dumps(schema, ensure_ascii=False, sort_keys=True)