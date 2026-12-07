"""Cliente minimo para la API de MusicBrainz: busqueda y detalle de discos (releases)."""

import os
import time
from dataclasses import dataclass

import requests

DEFAULT_BASE_URL = "https://musicbrainz.org/ws/2"
DEFAULT_INC = "artists+recordings+labels"


class MusicBrainzError(Exception):
    """Error al consultar MusicBrainz (red, respuesta con error o JSON invalido)."""

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


@dataclass
class ApiResponse:
    """Respuesta correcta de la API: la URL pedida, el codigo HTTP y el JSON recibido."""

    url: str
    status_code: int
    data: dict


class MusicBrainzClient:
    def __init__(self, user_agent=None, base_url=None, min_interval=1.0, timeout=30, session=None):
        # El User-Agent y la URL base vienen de variables de entorno, sin valores fijos en el codigo
        self.user_agent = user_agent or os.environ.get("MB_USER_AGENT")
        if not self.user_agent:
            raise MusicBrainzError(
                "Falta el User-Agent. Definilo en la variable de entorno MB_USER_AGENT, "
                "por ejemplo: RedesII-TP/0.1 (tu-mail@ejemplo.com)"
            )
        self.base_url = (base_url or os.environ.get("MB_BASE_URL", DEFAULT_BASE_URL)).rstrip("/")
        self.min_interval = min_interval  # segundos minimos entre pedidos
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": self.user_agent, "Accept": "application/json"})
        self._last_request = None

    def _wait_turn(self):
        """Espera lo necesario para no pasar el limite de pedidos por segundo."""
        if self._last_request is not None:
            falta = self.min_interval - (time.monotonic() - self._last_request)
            if falta > 0:
                time.sleep(falta)

    def _get(self, path, params):
        self._wait_turn()
        params = {**params, "fmt": "json"}
        try:
            response = self.session.get(f"{self.base_url}{path}", params=params, timeout=self.timeout)
        except requests.RequestException as error:
            raise MusicBrainzError(f"Error de red: {error}") from error
        finally:
            self._last_request = time.monotonic()

        if response.status_code != 200:
            raise MusicBrainzError(
                f"MusicBrainz respondio HTTP {response.status_code}", status_code=response.status_code
            )
        try:
            data = response.json()
        except ValueError as error:
            raise MusicBrainzError("La respuesta no es un JSON valido") from error
        return ApiResponse(url=response.url, status_code=response.status_code, data=data)

    def search_releases(self, query, limit=10, offset=0):
        """Busca discos. Devuelve la lista de resultados, cada uno con su id."""
        return self._get("/release", {"query": query, "limit": limit, "offset": offset})

    def lookup_release(self, mbid, inc=DEFAULT_INC):
        """Pide el detalle completo de un disco a partir de su id."""
        # En la URL final los datos extra van separados por "+", que equivale a un espacio
        # en el parametro. requests escribe el espacio como "+", asi que se envia con espacios.
        return self._get(f"/release/{mbid}", {"inc": inc.replace("+", " ")})
