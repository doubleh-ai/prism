"""Startup-only model network attachment, separate from public data access.

The owner supplies a fresh transport for each model call. This module receives
only purpose, logical endpoint and model name; it never finds credentials,
chooses another provider or grants model/deployment authority.
"""

from __future__ import annotations

from typing import Protocol

import httpx

from . import public_network

PURPOSES = frozenset({"research", "auxiliary"})
ENDPOINTS = frozenset(
    {
        "https://api.deepseek.com/anthropic/v1/messages",
        "https://api.minimax.io/anthropic/v1/messages",
        "https://api.minimax.cn/anthropic/v1/messages",
        "https://api.minimaxi.com/anthropic/v1/messages",
        "https://api.moonshot.cn/anthropic/v1/messages",
        "https://open.bigmodel.cn/api/anthropic/v1/messages",
        "https://api.anthropic.com/v1/messages",
        "https://generativelanguage.googleapis.com/v1beta",
        "https://api.openai.com/v1/responses",
    }
)
SYNC_ENDPOINTS = frozenset(
    {
        "https://generativelanguage.googleapis.com/v1beta",
        "https://aiplatform.googleapis.com/v1",
        "https://api.openai.com/v1",
        "https://api.deepseek.com",
        "https://www.minimaxi.com/v1",
        "https://www.minimax.io/v1",
        "https://api.moonshot.cn/v1",
        "https://open.bigmodel.cn/api",
        "https://api.anthropic.com/v1",
    }
)


class ModelNetwork(Protocol):
    def async_transport(self, *, purpose: str, endpoint: str, model: str) -> httpx.AsyncBaseTransport: ...


class ModelNetworkError(ValueError):
    """Closed failures; never expose a transport's diagnostic or credential."""


_network: ModelNetwork | None = None


def install(network: ModelNetwork) -> None:
    global _network
    if _network is not None or not callable(getattr(network, "async_transport", None)):
        raise ModelNetworkError("model_network_configuration_invalid")
    sync_factory = getattr(network, "sync_transport", None)
    if sync_factory is not None and not callable(sync_factory):
        raise ModelNetworkError("model_network_configuration_invalid")
    _network = network


def delegated() -> bool:
    return _network is not None


def async_transport(*, purpose: str | None, endpoint: str, model: str) -> httpx.AsyncBaseTransport | None:
    if _network is None:
        return None
    if not (
        type(purpose) is str
        and purpose in PURPOSES
        and type(endpoint) is str
        and endpoint in ENDPOINTS
        and type(model) is str
        and 0 < len(model) <= 128
        and all(32 <= ord(c) < 127 for c in model)
    ):
        raise ModelNetworkError("model_network_route_invalid")
    try:
        transport = _network.async_transport(purpose=purpose, endpoint=endpoint, model=model)
    except Exception:
        raise ModelNetworkError("model_network_unavailable") from None
    if not isinstance(transport, httpx.AsyncBaseTransport):
        raise ModelNetworkError("model_network_transport_invalid")
    return transport


def sync_transport(*, purpose: str | None, endpoint: str, model: str) -> httpx.BaseTransport | None:
    if _network is None:
        return None
    factory = getattr(_network, "sync_transport", None)
    if factory is None:
        return None
    if not (
        type(purpose) is str
        and purpose in PURPOSES
        and type(endpoint) is str
        and endpoint in (ENDPOINTS | SYNC_ENDPOINTS)
        and type(model) is str
        and 0 < len(model) <= 128
        and all(32 <= ord(c) < 127 for c in model)
    ):
        raise ModelNetworkError("model_network_route_invalid")
    try:
        transport = factory(purpose=purpose, endpoint=endpoint, model=model)
    except Exception:
        raise ModelNetworkError("model_network_unavailable") from None
    if not isinstance(transport, httpx.BaseTransport):
        raise ModelNetworkError("model_network_transport_invalid")
    return transport


def sync_client(
    *, purpose: str = "auxiliary", endpoint: str, model: str = "probe", timeout=8, headers=None, limits=None
) -> httpx.Client:
    transport = sync_transport(purpose=purpose, endpoint=endpoint, model=model)
    if transport is None:
        return public_network.sync_client(timeout=timeout, headers=headers, limits=limits)
    return httpx.Client(
        transport=transport,
        timeout=timeout,
        headers=headers,
        limits=limits if limits is not None else httpx.Limits(),
        trust_env=False,
        follow_redirects=False,
    )
