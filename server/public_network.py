"""Startup injection for credential-free public data connections.

The ordinary runtime uses direct HTTPS. An isolated runtime can install its
own transports and TLS connector before serving requests. This module neither
selects a proxy from the environment nor grants network or deployment rights.
Models use their separate provider transports, never this public-data channel.
"""

from __future__ import annotations

import asyncio
import ssl
import threading
import weakref
from typing import Protocol

import httpx


class PublicNetwork(Protocol):
    def sync_transport(self) -> httpx.BaseTransport: ...

    def async_transport(self) -> httpx.AsyncBaseTransport: ...

    def connect_tls(self, host: str, timeout: float) -> ssl.SSLSocket: ...


_network: PublicNetwork | None = None
_DEFAULT_ASYNC_LIMITS = httpx.Limits(max_connections=160, max_keepalive_connections=64, keepalive_expiry=60.0)
_DEFAULT_SYNC_LIMITS = httpx.Limits(max_connections=96, max_keepalive_connections=48, keepalive_expiry=60.0)
_HTTPX_SYNC_CLIENT = httpx.Client
_HTTPX_ASYNC_CLIENT = httpx.AsyncClient
_TRANSPORT_LOCK = threading.Lock()
_SYNC_TRANSPORT: httpx.HTTPTransport | None = None
_ASYNC_TRANSPORTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncHTTPTransport] = (
    weakref.WeakKeyDictionary()
)


class _BorrowedSyncTransport(httpx.BaseTransport):
    def __init__(self, transport: httpx.HTTPTransport):
        self._transport = transport

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return self._transport.handle_request(request)

    def close(self) -> None:
        pass  # The pool outlives this client's connection context and cookie jar.


class _BorrowedAsyncTransport(httpx.AsyncBaseTransport):
    def __init__(self, transport: httpx.AsyncHTTPTransport):
        self._transport = transport

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._transport.handle_async_request(request)

    async def aclose(self) -> None:
        pass  # The event loop owns the pool.


def _borrowed_sync_transport() -> _BorrowedSyncTransport:
    global _SYNC_TRANSPORT
    with _TRANSPORT_LOCK:
        if _SYNC_TRANSPORT is None:
            _SYNC_TRANSPORT = httpx.HTTPTransport(limits=_DEFAULT_SYNC_LIMITS, trust_env=False)
        return _BorrowedSyncTransport(_SYNC_TRANSPORT)


def _borrowed_async_transport() -> httpx.AsyncBaseTransport:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # With no owning loop, the individual client owns and closes its pool.
        return httpx.AsyncHTTPTransport(limits=_DEFAULT_ASYNC_LIMITS, trust_env=False)
    with _TRANSPORT_LOCK:
        transport = _ASYNC_TRANSPORTS.get(loop)
        if transport is None:
            transport = httpx.AsyncHTTPTransport(limits=_DEFAULT_ASYNC_LIMITS, trust_env=False)
            _ASYNC_TRANSPORTS[loop] = transport
        return _BorrowedAsyncTransport(transport)


async def close_shared_transports() -> None:
    """Close the process sync pool and this loop's async pool after clients drain."""
    global _SYNC_TRANSPORT
    with _TRANSPORT_LOCK:
        sync_transport, _SYNC_TRANSPORT = _SYNC_TRANSPORT, None
        async_transport = _ASYNC_TRANSPORTS.pop(asyncio.get_running_loop(), None)
    if sync_transport is not None:
        sync_transport.close()
    if async_transport is not None:
        await async_transport.aclose()


def install(network: PublicNetwork) -> None:
    """Install once at trusted startup; there is no HTTP configuration route."""
    global _network
    if _network is not None or not all(
        callable(getattr(network, name, None))
        for name in ("sync_transport", "async_transport", "connect_tls")
    ):
        raise ValueError("public_network_configuration_invalid")
    _network = network


def delegated() -> bool:
    return _network is not None


def connect_tls(host: str, timeout: float) -> ssl.SSLSocket:
    """A delegated failure stays a failure; it cannot fall back to direct TCP."""
    if _network is None:
        raise ValueError("public_network_not_configured")
    return _network.connect_tls(host, timeout)


def _normalize_timeout(timeout):
    if isinstance(timeout, int | float):
        base = float(timeout)
        return httpx.Timeout(base, pool=max(base, 20.0))
    return timeout


def sync_client(*, timeout=8, headers=None, limits=None) -> httpx.Client:
    normalized_timeout = _normalize_timeout(timeout)
    options = {"limits": limits if limits is not None else httpx.Limits()}
    if _network is not None:
        transport = _network.sync_transport()
        if not isinstance(transport, httpx.BaseTransport):
            raise ValueError("public_network_transport_invalid")
        options["transport"] = transport
    elif limits is None and httpx.Client is _HTTPX_SYNC_CLIENT:
        options = {"transport": _borrowed_sync_transport()}
    return httpx.Client(
        timeout=normalized_timeout,
        headers=headers,
        trust_env=False,
        follow_redirects=False,
        **options,
    )


def async_client(*, timeout=8, headers=None, limits=None) -> httpx.AsyncClient:
    normalized_timeout = _normalize_timeout(timeout)
    options = {"limits": limits if limits is not None else httpx.Limits()}
    if _network is not None:
        transport = _network.async_transport()
        if not isinstance(transport, httpx.AsyncBaseTransport):
            raise ValueError("public_network_transport_invalid")
        options["transport"] = transport
    # A replacement client factory may own its transport (e.g. an offline fixture).
    elif limits is None and httpx.AsyncClient is _HTTPX_ASYNC_CLIENT:
        options = {"transport": _borrowed_async_transport()}
    return httpx.AsyncClient(
        timeout=normalized_timeout,
        headers=headers,
        trust_env=False,
        follow_redirects=False,
        **options,
    )
