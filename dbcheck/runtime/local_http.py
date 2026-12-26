"""Keep local probes off environment proxies, reusing trust roots between trials."""
from functools import lru_cache
import ssl

import httpx


@lru_cache(maxsize=1)
def _ssl_context() -> ssl.SSLContext:
    return httpx.create_ssl_context(trust_env=False)


def local_client(**options) -> httpx.Client:
    return httpx.Client(trust_env=False, verify=_ssl_context(), **options)


def async_local_client(**options) -> httpx.AsyncClient:
    return httpx.AsyncClient(trust_env=False, verify=_ssl_context(), **options)
