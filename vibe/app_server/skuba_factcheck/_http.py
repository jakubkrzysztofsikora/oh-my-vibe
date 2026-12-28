"""Bounded, SSRF-checked HTTP for explicitly configured Skuba model endpoints."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
import ipaddress
import json
import ssl
from typing import Literal
from urllib.parse import urlsplit

import httpx2

from vibe.app_server.skuba_factcheck._contracts import FactcheckError
from vibe.app_server.web_tools._ssrf import (
    DnsResolver,
    PinnedDNSNetworkBackend,
    PinnedWebFetchTransport,
    SSRFError,
    resolve_and_validate_host,
)
from vibe.core.tools.builtins.web_fetch import (
    ValidatedUrl,
    WebFetchConfig,
    is_loopback_hostname,
    parse_and_validate_url,
    parse_ip_literal,
)
from vibe.utils.http import VibeAsyncHTTPClient, build_ssl_context

type ModelKind = Literal["disinfo", "laya", "debunker", "nli", "claim_lookup"]
type TransportFactory = Callable[[], httpx2.AsyncBaseTransport]

MAX_RESPONSE_BYTES = 128 * 1024
MAX_RETRY_AFTER_SECONDS = 7 * 24 * 60 * 60
MAX_TIMEOUT_SECONDS = 120.0
_HTTPS_PORT = 443
_HTTP_OK = 200
_HTTP_TIMEOUT = 408
_HTTP_TOO_MANY_REQUESTS = 429
_HTTP_SERVICE_UNAVAILABLE = 503
_HTTP_GATEWAY_TIMEOUT = 504
_MODEL_NAMES: dict[ModelKind, str] = {
    "disinfo": "Bielik-Skuba-Disinfo",
    "laya": "Laya-Skuba-Disinfo",
    "debunker": "Bielik-Skuba-Debunker",
    "nli": "Lustro-NLI",
    "claim_lookup": "Lustro-ClaimReview",
}
# Endpoints that carry the operator's internal shared secret.
_SECRET_KINDS: frozenset[ModelKind] = frozenset({"debunker", "nli", "claim_lookup"})
# Public model endpoints must stay public; internal sidecars may be loopback.
_LOOPBACK_KINDS: frozenset[ModelKind] = frozenset({"debunker", "nli", "claim_lookup"})
_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


def _tailscale_literal(host: str) -> ipaddress.IPv4Address | None:
    address = parse_ip_literal(host)
    if isinstance(address, ipaddress.IPv4Address) and address in _TAILSCALE_NET:
        return address
    return None


@dataclass(frozen=True, slots=True)
class _PreparedEndpoint:
    url: ValidatedUrl
    ips: tuple[str, ...]
    loopback: bool
    via_proxy: bool


class _DirectPinnedTransport(PinnedWebFetchTransport):
    """Keep loopback model traffic and its credentials off configured proxies."""

    def uses_proxy_for(self, url: httpx2.URL) -> bool:
        return False


def _endpoint_error(kind: ModelKind, reason: str) -> FactcheckError:
    return FactcheckError(
        "endpoint_refused", f"{_MODEL_NAMES[kind]} endpoint refused: {reason}."
    )


def _retry_after(value: str | None) -> int | None:
    if value is None:
        return None
    raw = value.strip()
    if raw.isdigit():
        seconds = int(raw)
        return seconds if seconds <= MAX_RETRY_AFTER_SECONDS else None
    try:
        target = parsedate_to_datetime(raw)
        if target.tzinfo is None:
            target = target.replace(tzinfo=UTC)
        seconds = int((target - datetime.now(UTC)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None
    return max(0, seconds) if seconds <= MAX_RETRY_AFTER_SECONDS else None


def _status_error(kind: ModelKind, response: httpx2.Response) -> FactcheckError:
    name = _MODEL_NAMES[kind]
    retry_after = _retry_after(response.headers.get("retry-after"))
    if response.status_code == _HTTP_TOO_MANY_REQUESTS:
        code = "rate_limited"
        message = f"{name} rate limit reached"
    elif response.status_code == _HTTP_SERVICE_UNAVAILABLE:
        code = "upstream_unavailable"
        message = f"{name} is unavailable"
    elif response.status_code in {_HTTP_TIMEOUT, _HTTP_GATEWAY_TIMEOUT}:
        code = "upstream_timeout"
        message = f"{name} timed out"
    else:
        code = "upstream_error"
        message = f"{name} returned HTTP {response.status_code}"
    if retry_after is not None:
        message = f"{message}; retry after {retry_after} seconds"
    return FactcheckError(code, message, retry_after_seconds=retry_after)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_json_constant(_value: str) -> object:
    raise ValueError("non-finite JSON number")


def _decode_json(raw: bytes, kind: ModelKind) -> object:
    try:
        return json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise FactcheckError(
            "invalid_response", f"{_MODEL_NAMES[kind]} returned invalid JSON."
        ) from None


async def _read_response(response: httpx2.Response, kind: ModelKind) -> object:
    content_type = (
        response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    )
    if content_type != "application/json":
        raise FactcheckError(
            "invalid_response",
            f"{_MODEL_NAMES[kind]} returned a non-JSON content type.",
        )
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in {"", "identity"}:
        raise FactcheckError(
            "invalid_response",
            f"{_MODEL_NAMES[kind]} returned an unsupported content encoding.",
        )
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError:
            raise FactcheckError(
                "invalid_response",
                f"{_MODEL_NAMES[kind]} returned an invalid content length.",
            ) from None
        if declared < 0 or declared > MAX_RESPONSE_BYTES:
            raise FactcheckError(
                "response_too_large",
                f"{_MODEL_NAMES[kind]} response exceeds the size limit.",
            )
    body = bytearray()

    def append(chunk: bytes) -> None:
        body.extend(chunk)
        if len(body) > MAX_RESPONSE_BYTES:
            raise FactcheckError(
                "response_too_large",
                f"{_MODEL_NAMES[kind]} response exceeds the size limit.",
            )

    if response.is_stream_consumed:
        # Custom transports may return an already-read response.
        append(response.content)
    else:
        async for chunk in response.aiter_raw():
            append(chunk)
    return _decode_json(bytes(body), kind)


class ModelHttpClient:
    """One configured endpoint; no redirects, retries, or unbounded reads."""

    def __init__(
        self,
        *,
        kind: ModelKind,
        url: str,
        timeout_seconds: float,
        secret: str | None = None,
        allow_loopback: bool = False,
        resolver: DnsResolver | None = None,
        transport_factory: TransportFactory | None = None,
    ) -> None:
        self._kind: ModelKind = kind
        self._url: str = url
        self._timeout_seconds: float = timeout_seconds
        self._secret: str | None = secret
        self._allow_loopback: bool = allow_loopback
        self._resolver: DnsResolver | None = resolver
        self._transport_factory: TransportFactory | None = transport_factory

    def _loopback_allowed(self) -> bool:
        return self._kind in _LOOPBACK_KINDS or self._allow_loopback

    async def _prepare(
        self, transport: httpx2.AsyncBaseTransport | None
    ) -> _PreparedEndpoint:
        kind = self._kind
        try:
            split = urlsplit(self._url)
            if split.query or split.fragment:
                raise _endpoint_error(
                    kind, "query strings and fragments are not allowed"
                )
            url = parse_and_validate_url(self._url)
        except FactcheckError:
            raise
        except (ValueError, httpx2.InvalidURL):
            raise _endpoint_error(kind, "invalid URL") from None

        loopback = is_loopback_hostname(url.host)
        tailscale = _tailscale_literal(url.host) if kind in _LOOPBACK_KINDS else None
        direct_internal = loopback or tailscale is not None
        if loopback and not self._loopback_allowed():
            raise _endpoint_error(kind, "a public endpoint is required")
        if direct_internal and url.scheme not in {"http", "https"}:
            raise _endpoint_error(kind, "only HTTP or HTTPS is allowed")
        if not direct_internal and url.scheme != "https":
            raise _endpoint_error(kind, "public endpoints must use HTTPS")
        if not direct_internal and url.port != _HTTPS_PORT:
            raise _endpoint_error(kind, "public endpoints must use port 443")

        config = WebFetchConfig(
            source="local",
            allowed_domains=[url.host],
            allowed_ports=[url.port],
            private_hosts=[str(tailscale)] if tailscale is not None else [],
            allow_loopback=loopback,
        )
        via_proxy = bool(
            not direct_internal
            and isinstance(transport, PinnedWebFetchTransport)
            and transport.uses_proxy_for(httpx2.URL(self._url))
        )
        try:
            ips = await resolve_and_validate_host(
                url.host, url.port, config, resolver=self._resolver, via_proxy=via_proxy
            )
        except (SSRFError, OSError, ValueError):
            raise _endpoint_error(kind, "hostname or address policy") from None
        if loopback and (
            not ips
            or any(
                (address := parse_ip_literal(ip)) is None or not address.is_loopback
                for ip in ips
            )
        ):
            raise _endpoint_error(
                kind, "loopback hostname resolved to a non-loopback address"
            )
        if tailscale is not None and (
            not ips or any(parse_ip_literal(ip) != tailscale for ip in ips)
        ):
            raise _endpoint_error(kind, "tailscale hostname or address policy")
        return _PreparedEndpoint(
            url=url, ips=ips, loopback=loopback, via_proxy=via_proxy
        )

    async def post(self, payload: dict[str, str]) -> object:
        if self._kind in _SECRET_KINDS and not self._secret:
            raise FactcheckError(
                "configuration_error",
                f"{_MODEL_NAMES[self._kind]} requires its runtime internal secret; no request was sent.",
            )
        if not 0 < self._timeout_seconds <= MAX_TIMEOUT_SECONDS:
            raise FactcheckError(
                "configuration_error",
                "Model endpoint timeout is outside the allowed bounds.",
            )

        try:
            # Use the same normalized host for transport selection and policy checks.
            configured_hostname = parse_and_validate_url(self._url).host
        except (ValueError, httpx2.InvalidURL):
            raise _endpoint_error(self._kind, "invalid URL") from None

        # Claim text is untrusted outbound data; never present Vibe's mTLS identity.
        ssl_context: ssl.SSLContext = build_ssl_context(include_client_cert=False)
        network_backend = PinnedDNSNetworkBackend()
        owned_transport: httpx2.AsyncBaseTransport | None = None
        if self._transport_factory is not None:
            transport = self._transport_factory()
        else:
            direct_internal = is_loopback_hostname(configured_hostname) or (
                self._kind in _LOOPBACK_KINDS
                and _tailscale_literal(configured_hostname) is not None
            )
            transport_class = (
                _DirectPinnedTransport if direct_internal else PinnedWebFetchTransport
            )
            owned_transport = transport_class(
                ssl_context=ssl_context, network_backend=network_backend
            )
            transport = owned_transport

        try:
            prepared = await self._prepare(transport)
            if prepared.ips:
                network_backend.pin(prepared.url.host, prepared.url.port, prepared.ips)
            headers = {
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "Content-Type": "application/json",
            }
            if self._kind in _SECRET_KINDS:
                assert self._secret is not None
                headers["X-Lustro-Internal-Secret"] = self._secret
            timeout = httpx2.Timeout(self._timeout_seconds)
            async with VibeAsyncHTTPClient(
                transport=transport, timeout=timeout, follow_redirects=False
            ) as client:
                try:
                    async with client.stream(
                        "POST", self._url, json=payload, headers=headers
                    ) as response:
                        if response.status_code != _HTTP_OK:
                            raise _status_error(self._kind, response)
                        return await _read_response(response, self._kind)
                except FactcheckError:
                    raise
                except (httpx2.HTTPError, httpx2.InvalidURL, OSError):
                    raise FactcheckError(
                        "upstream_unavailable",
                        f"{_MODEL_NAMES[self._kind]} request failed; no response was accepted.",
                    ) from None
        finally:
            if owned_transport is not None:
                await owned_transport.aclose()


__all__ = ["MAX_RESPONSE_BYTES", "ModelHttpClient", "ModelKind", "TransportFactory"]
