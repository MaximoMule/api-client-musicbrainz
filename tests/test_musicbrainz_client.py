"""Tests del cliente de MusicBrainz. Usan una sesion falsa, no hacen pedidos reales."""

import os
import sys
import time
import unittest
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.musicbrainz_client import MusicBrainzClient, MusicBrainzError  # noqa: E402


class FakeResponse:
    def __init__(self, status_code=200, data=None, url="https://fake/ws/2/release", invalid_json=False):
        self.status_code = status_code
        self.url = url
        self._data = data if data is not None else {}
        self._invalid_json = invalid_json

    def json(self):
        if self._invalid_json:
            raise ValueError("no es json")
        return self._data


class FakeSession:
    def __init__(self, responses=None, error=None):
        self.headers = {}
        self.calls = []  # (url, params)
        self.responses = list(responses or [FakeResponse()])
        self.error = error

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        if self.error:
            raise self.error
        return self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]


def make_client(session, **kwargs):
    return MusicBrainzClient(user_agent="Test/0.1 (test@example.com)", session=session,
                             min_interval=kwargs.pop("min_interval", 0), **kwargs)


class ClientTests(unittest.TestCase):
    def test_search_envia_parametros_y_user_agent(self):
        session = FakeSession([FakeResponse(data={"count": 1, "releases": []})])
        respuesta = make_client(session).search_releases('release:"Thriller"', limit=3, offset=6)
        url, params = session.calls[0]
        self.assertEqual(url, "https://musicbrainz.org/ws/2/release")
        self.assertEqual(params, {"query": 'release:"Thriller"', "limit": 3, "offset": 6, "fmt": "json"})
        self.assertEqual(session.headers["User-Agent"], "Test/0.1 (test@example.com)")
        self.assertEqual(respuesta.data["count"], 1)
        self.assertEqual(respuesta.status_code, 200)

    def test_lookup_usa_el_id_en_la_ruta_y_separa_inc_con_espacios(self):
        session = FakeSession()
        make_client(session).lookup_release("abc-123", inc="artists+recordings+labels")
        url, params = session.calls[0]
        self.assertEqual(url, "https://musicbrainz.org/ws/2/release/abc-123")
        self.assertEqual(params["inc"], "artists recordings labels")
        # Con requests, los espacios del parametro quedan como "+" en la URL final
        armada = requests.Request("GET", url, params=params).prepare().url
        self.assertIn("inc=artists+recordings+labels", armada)

    def test_respeta_el_intervalo_entre_pedidos(self):
        client = make_client(FakeSession(), min_interval=0.3)
        inicio = time.monotonic()
        client.search_releases("a")
        client.search_releases("b")
        self.assertGreaterEqual(time.monotonic() - inicio, 0.3)

    def test_error_http_levanta_excepcion_con_el_codigo(self):
        client = make_client(FakeSession([FakeResponse(status_code=503)]))
        with self.assertRaises(MusicBrainzError) as contexto:
            client.search_releases("a")
        self.assertEqual(contexto.exception.status_code, 503)

    def test_json_invalido_levanta_excepcion(self):
        client = make_client(FakeSession([FakeResponse(invalid_json=True)]))
        with self.assertRaises(MusicBrainzError):
            client.search_releases("a")

    def test_error_de_red_levanta_excepcion(self):
        client = make_client(FakeSession(error=requests.ConnectionError("sin conexion")))
        with self.assertRaises(MusicBrainzError):
            client.search_releases("a")

    def test_sin_user_agent_levanta_excepcion(self):
        os.environ.pop("MB_USER_AGENT", None)
        with self.assertRaises(MusicBrainzError):
            MusicBrainzClient(session=FakeSession())


if __name__ == "__main__":
    unittest.main()
