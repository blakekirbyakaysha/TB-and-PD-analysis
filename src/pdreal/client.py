"""Minimal NEMPoint / NEOpoint query client.

* The API key comes from the ``NEMPOINT_API_KEY`` environment variable and is sent
  in the POST body, never in the URL, so it cannot leak into logs or error text.
* TLS is verified against the OS trust store (the corporate proxy re-signs traffic);
  ``verify=False`` is never used.
* A bad key returns HTTP 200 with an HTML login page, and an unknown table or bad SQL
  returns HTTP 200 with a body starting ``=``. Both are detected and raised.
* Retries are bounded and only for transient failures.
"""

from __future__ import annotations

import io
import os
import random
import re
import ssl
import time

import pandas as pd
import requests
import requests.adapters

NEMPOINT_URL = "https://www.neopoint.com.au/data/query"
API_KEY_ENV = "NEMPOINT_API_KEY"


class NemPointError(RuntimeError):
    """Base class for client failures."""


class NemPointAuthError(NemPointError):
    """The API returned an HTML page instead of CSV (bad or missing key)."""


class NemPointQueryError(NemPointError):
    """The server rejected the SQL (unknown table, syntax error, ...)."""


class NemPointTransientError(NemPointError):
    """Timeout, connection reset or HTTP 5xx; safe to retry."""


class _OsTrustAdapter(requests.adapters.HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        import truststore

        kwargs["ssl_context"] = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        return super().init_poolmanager(*args, **kwargs)


def _os_trust_session() -> requests.Session:
    session = requests.Session()
    session.mount("https://", _OsTrustAdapter())
    return session


def parse_csv_response(text: str) -> pd.DataFrame:
    """Turn a response body into a DataFrame, raising on the API's in-band errors."""
    head = text.lstrip()[:200]
    if head.lower().startswith(("<!doctype", "<html", "<")):
        raise NemPointAuthError("NEMPoint returned an HTML page (bad or missing API key?)")
    if head.startswith("="):
        raise NemPointQueryError(head.splitlines()[0] if head else "server error")
    frame = pd.read_csv(io.StringIO(text))
    frame.columns = frame.columns.str.strip()
    return frame


class NemPointClient:
    def __init__(
        self,
        api_key: str | None = None,
        url: str = NEMPOINT_URL,
        timeout: float = 180.0,
        max_attempts: int = 4,
        session: requests.Session | None = None,
    ) -> None:
        key = api_key or os.environ.get(API_KEY_ENV)
        if not key:
            raise NemPointAuthError(f"Set the {API_KEY_ENV} environment variable.")
        self._key = key
        self._url = url
        self._timeout = timeout
        self._max_attempts = max_attempts
        self._session = session or _os_trust_session()

    def __repr__(self) -> str:  # never show the key
        return f"NemPointClient(url={self._url!r})"

    def query(self, sql: str) -> pd.DataFrame:
        last: Exception | None = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                return self._query_once(sql)
            except NemPointTransientError as exc:
                last = exc
                if attempt < self._max_attempts:
                    time.sleep(min(30.0, 2.0**attempt) * (0.5 + random.random()))
        raise NemPointTransientError(f"gave up after {self._max_attempts} attempts: {last}")

    def _query_once(self, sql: str) -> pd.DataFrame:
        body = {"query": sql, "key": self._key, "format": "csv"}
        try:
            response = self._session.post(self._url, data=body, timeout=self._timeout)
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
            raise NemPointTransientError(type(exc).__name__) from None
        if response.status_code >= 500:
            raise NemPointTransientError(f"HTTP {response.status_code}")
        if response.status_code in (401, 403):
            raise NemPointAuthError(f"HTTP {response.status_code}")
        if response.status_code >= 400:
            raise NemPointQueryError(f"HTTP {response.status_code}: {response.text[:200]}")
        return parse_csv_response(response.text)


_REGION_RE = re.compile(r"^[A-Z]{3}[0-9]$")


def validate_region(region: str) -> str:
    """Regions are interpolated into SQL, so accept only e.g. NSW1."""
    if not _REGION_RE.match(region):
        raise ValueError(f"invalid region id: {region!r}")
    return region
