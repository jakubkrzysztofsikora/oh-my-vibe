"""SSRF-guarded curated web search and fetch for Skuba fact-check evidence gathering.

Search returns snippet-only discovery hits, never evidence. Fetch returns bounded
readable text from allowlisted primary sources. Both fail closed with safe error
codes and never echo query text, claim text, or credentials in errors or logs.

Search endpoint query parameters are preserved, while `q` and `kl` always come
from the request. DuckDuckGo direct-link mode requires `kd=-1`. Provider errors
and unexpected markup fail closed; production approval requires a successful
probe from the deployed client.
"""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag
import httpx2

from vibe.app_server.skuba_factcheck._contracts import (
    FETCH_EVIDENCE_WARNING,
    MAX_FETCH_TEXT_CHARS,
    MAX_SEARCH_RESULTS,
    MAX_SNIPPET_CHARS,
    MAX_TITLE_CHARS,
    SEARCH_SNIPPET_WARNING,
    FactcheckError,
    FetchRequest,
    FetchResult,
    SearchHit,
    SearchRequest,
    SearchResult,
)
from vibe.app_server.web_tools._html import (
    decode_bytes,
    html_to_markdown,
    is_binary_media_type,
    is_html_media_type,
    parse_media_type,
    sniff_full_body_binary,
    strip_invisible_unicode,
)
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
    host_matches_domain_pattern,
    is_loopback_hostname,
    parse_and_validate_url,
)
from vibe.utils.http import VibeAsyncHTTPClient, build_ssl_context

type TransportFactory = Callable[[], httpx2.AsyncBaseTransport]

_HTTPS_PORT = 443
_HTTP_OK = 200
_MAX_REDIRECTS = 3
_MAX_FETCH_BYTES = 4 * 1024 * 1024
_MAX_SEARCH_BYTES = 1024 * 1024
_MAX_TIMEOUT_SECONDS = 60.0
_CONNECT_TIMEOUT_S = 10.0
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

# Content types accepted by skuba_http_fetch: text/HTML/Markdown/JSON only.
_FETCH_TEXT_MEDIA_TYPES = frozenset({
    "text/plain",
    "text/markdown",
    "text/html",
    "application/xhtml+xml",
    "application/json",
    "text/json",
})

# DuckDuckGo HTML result markup selectors for direct-link mode (`kd=-1`).
# The parser fails closed when the expected structure is absent.
_DDG_RESULT_SELECTOR = "div.result"
_DDG_TITLE_SELECTOR = "a.result__a"
_DDG_SNIPPET_SELECTOR = "a.result__snippet, div.result__snippet"

_USER_AGENT = "SkubaFactcheck/0.1 (curated research; snippet-only search)"


def _safe_error(code: str, message: str) -> FactcheckError:
    """Build a fail-closed error that never echoes user-supplied values."""
    return FactcheckError(code, message)


def _validate_https_url(url: str, *, purpose: str) -> ValidatedUrl:
    """Parse and validate an HTTPS-only, port-443, credential-free URL."""
    try:
        validated = parse_and_validate_url(url)
    except ValueError:
        raise _safe_error("invalid_request", f"Invalid {purpose} URL.") from None
    if validated.scheme != "https":
        raise _safe_error("invalid_request", f"The {purpose} URL must use HTTPS.")
    if validated.port != _HTTPS_PORT:
        raise _safe_error("invalid_request", f"The {purpose} URL must use port 443.")
    return validated


def _check_host_allowlist(host: str, allowed_hosts: tuple[str, ...]) -> None:
    """Enforce the exact host/subdomain allowlist for fetch targets."""
    if not any(host_matches_domain_pattern(host, pattern) for pattern in allowed_hosts):
        raise _safe_error(
            "host_not_allowed",
            "The requested host is not in the Skuba fetch allowlist.",
        )


def _web_fetch_config(
    host: str, allowed_hosts: tuple[str, ...], *, allow_loopback: bool = False
) -> WebFetchConfig:
    return WebFetchConfig(
        source="local",
        allowed_domains=list(allowed_hosts),
        allowed_ports=[_HTTPS_PORT],
        allow_loopback=allow_loopback,
    )


def _parse_search_html(html: str) -> list[SearchHit]:
    """Parse search-result HTML defensively; fail closed on unexpected markup.

    The expected provider contract is DuckDuckGo HTML with direct HTTP(S)
    result hrefs (`kd=-1`). Redirect or protocol-relative hrefs and missing
    selectors are rejected rather than resolved into a different result schema.
    """
    soup = BeautifulSoup(html, "html.parser")
    containers = soup.select(_DDG_RESULT_SELECTOR)
    if not containers:
        raise _safe_error(
            "invalid_response",
            "Search provider returned unrecognized markup; no results were accepted.",
        )
    hits: list[SearchHit] = []
    for container in containers:
        if len(hits) >= MAX_SEARCH_RESULTS:
            break
        title_el = container.select_one(_DDG_TITLE_SELECTOR)
        if not isinstance(title_el, Tag):
            continue
        raw_url = title_el.attrs.get("href")
        if not isinstance(raw_url, str) or not raw_url.startswith("http"):
            continue
        title = strip_invisible_unicode(title_el.get_text(" ", strip=True))
        if not title:
            continue
        snippet_el = container.select_one(_DDG_SNIPPET_SELECTOR)
        snippet = (
            strip_invisible_unicode(snippet_el.get_text(" ", strip=True))
            if isinstance(snippet_el, Tag)
            else ""
        )
        hits.append(
            SearchHit(
                title=title[:MAX_TITLE_CHARS],
                url=raw_url[:2048],
                snippet=snippet[:MAX_SNIPPET_CHARS],
            )
        )
    if not hits:
        raise _safe_error(
            "invalid_response",
            "Search provider returned no parseable results; no results were accepted.",
        )
    return hits


def _truncate_text(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def _build_timeout(timeout_seconds: float) -> httpx2.Timeout:
    return httpx2.Timeout(
        connect=min(_CONNECT_TIMEOUT_S, timeout_seconds),
        read=timeout_seconds,
        write=timeout_seconds,
        pool=timeout_seconds,
    )


def _check_content_encoding(response: httpx2.Response, *, purpose: str) -> None:
    """Reject unsupported content-encoding before httpx2 auto-decodes the body."""
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in {"", "identity"}:
        raise _safe_error(
            "invalid_response", f"{purpose} returned an unsupported content encoding."
        )


async def _read_bounded_body(
    response: httpx2.Response, limit: int, *, purpose: str
) -> bytes:
    """Read a response body with a hard byte limit; fail closed on overflow."""
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError:
            raise _safe_error(
                "invalid_response", f"{purpose} sent an invalid content length."
            ) from None
        if declared < 0 or declared > limit:
            raise _safe_error(
                "response_too_large", f"{purpose} response exceeds the size limit."
            )
    body = bytearray()
    if response.is_stream_consumed:
        body.extend(response.content)
    else:
        async for chunk in response.aiter_raw():
            body.extend(chunk)
            if len(body) > limit:
                raise _safe_error(
                    "response_too_large", f"{purpose} response exceeds the size limit."
                )
    if len(body) > limit:
        raise _safe_error(
            "response_too_large", f"{purpose} response exceeds the size limit."
        )
    return bytes(body)


class WebSearchClient:
    """One configured search endpoint; SSRF-checked, bounded, fail-closed."""

    def __init__(
        self,
        *,
        endpoint: str,
        timeout_seconds: float,
        resolver: DnsResolver | None = None,
        transport_factory: TransportFactory | None = None,
    ) -> None:
        self._endpoint = endpoint
        self._timeout_seconds = timeout_seconds
        self._resolver = resolver
        self._transport_factory = transport_factory

    async def search(self, request: SearchRequest) -> SearchResult:
        if not 0 < self._timeout_seconds <= _MAX_TIMEOUT_SECONDS:
            raise _safe_error(
                "configuration_error",
                "Search endpoint timeout is outside the allowed bounds.",
            )
        validated = _validate_https_url(self._endpoint, purpose="search endpoint")
        if is_loopback_hostname(validated.host):
            raise _safe_error(
                "configuration_error",
                "Search endpoint must be a public HTTPS host; no request was sent.",
            )

        ssl_context = build_ssl_context(include_client_cert=False)
        network_backend = PinnedDNSNetworkBackend()
        owned_transport: httpx2.AsyncBaseTransport | None = None
        if self._transport_factory is not None:
            transport = self._transport_factory()
        else:
            owned_transport = PinnedWebFetchTransport(
                ssl_context=ssl_context, network_backend=network_backend
            )
            transport = owned_transport

        try:
            await self._pin_endpoint(validated, transport, network_backend)
            body, charset, content_type = await self._execute_search(
                request, transport=transport
            )
        finally:
            if owned_transport is not None:
                await owned_transport.aclose()

        if not is_html_media_type(content_type):
            raise _safe_error(
                "invalid_response", "Search provider returned a non-HTML content type."
            )
        text = decode_bytes(body, declared_charset=charset)
        hits = _parse_search_html(text)
        return SearchResult(
            usage="snippet_only_discovery",
            content_quarantine="untrusted_web_content",
            results=hits,
            truncated=False,
            warning=SEARCH_SNIPPET_WARNING,
        )

    async def _pin_endpoint(
        self,
        validated: ValidatedUrl,
        transport: httpx2.AsyncBaseTransport,
        network_backend: PinnedDNSNetworkBackend,
    ) -> None:
        config = WebFetchConfig(
            source="local",
            allowed_domains=[validated.host],
            allowed_ports=[_HTTPS_PORT],
            allow_loopback=False,
        )
        via_proxy = bool(
            isinstance(transport, PinnedWebFetchTransport)
            and transport.uses_proxy_for(httpx2.URL(self._endpoint))
        )
        try:
            ips = await resolve_and_validate_host(
                validated.host,
                validated.port,
                config,
                resolver=self._resolver,
                via_proxy=via_proxy,
            )
        except (SSRFError, OSError, ValueError):
            raise _safe_error(
                "endpoint_refused",
                "Search endpoint failed host or address policy; no request was sent.",
            ) from None
        if ips:
            network_backend.pin(validated.host, validated.port, ips)

    async def _execute_search(
        self, request: SearchRequest, *, transport: httpx2.AsyncBaseTransport
    ) -> tuple[bytes, str | None, str]:
        endpoint = httpx2.URL(self._endpoint)
        params = [
            (key, value)
            for key, value in endpoint.params.multi_items()
            if key not in {"q", "kl"}
        ]
        params.extend([("q", request.query), ("kl", "pl-pl")])
        url = endpoint.copy_with(params=params)
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Encoding": "identity",
        }
        async with VibeAsyncHTTPClient(
            transport=transport,
            timeout=_build_timeout(self._timeout_seconds),
            follow_redirects=False,
        ) as client:
            try:
                async with client.stream("GET", url, headers=headers) as response:
                    _check_content_encoding(response, purpose="Search provider")
                    if response.status_code != _HTTP_OK:
                        raise _safe_error(
                            "upstream_error",
                            f"Search provider returned HTTP {response.status_code}.",
                        )
                    body = await _read_bounded_body(
                        response, _MAX_SEARCH_BYTES, purpose="Search"
                    )
                    media_type = parse_media_type(
                        response.headers.get("content-type", "text/html")
                    )
                    return body, response.charset_encoding, media_type
            except FactcheckError:
                raise
            except httpx2.DecodingError:
                raise _safe_error(
                    "invalid_response",
                    "Search provider returned an unsupported content encoding.",
                ) from None
            except (httpx2.HTTPError, httpx2.InvalidURL, OSError):
                raise _safe_error(
                    "upstream_unavailable",
                    "Search request failed; no response was accepted.",
                ) from None


class WebFetchClient:
    """Allowlist-enforced, SSRF-guarded fetch with redirect revalidation."""

    def __init__(
        self,
        *,
        allowed_hosts: tuple[str, ...],
        timeout_seconds: float,
        resolver: DnsResolver | None = None,
        transport_factory: TransportFactory | None = None,
    ) -> None:
        self._allowed_hosts = allowed_hosts
        self._timeout_seconds = timeout_seconds
        self._resolver = resolver
        self._transport_factory = transport_factory

    async def fetch(self, request: FetchRequest) -> FetchResult:
        if not 0 < self._timeout_seconds <= _MAX_TIMEOUT_SECONDS:
            raise _safe_error(
                "configuration_error", "Fetch timeout is outside the allowed bounds."
            )
        validated = _validate_https_url(request.url, purpose="fetch")
        _check_host_allowlist(validated.host, self._allowed_hosts)
        if is_loopback_hostname(validated.host):
            raise _safe_error(
                "host_not_allowed",
                "Loopback fetch targets are not permitted; no request was sent.",
            )

        ssl_context = build_ssl_context(include_client_cert=False)
        network_backend = PinnedDNSNetworkBackend()
        owned_transport: httpx2.AsyncBaseTransport | None = None
        if self._transport_factory is not None:
            transport = self._transport_factory()
        else:
            owned_transport = PinnedWebFetchTransport(
                ssl_context=ssl_context, network_backend=network_backend
            )
            transport = owned_transport

        try:
            return await self._fetch_with_redirects(
                validated, transport=transport, network_backend=network_backend
            )
        finally:
            if owned_transport is not None:
                await owned_transport.aclose()

    async def _pin_hop(
        self,
        current: ValidatedUrl,
        transport: httpx2.AsyncBaseTransport,
        network_backend: PinnedDNSNetworkBackend,
    ) -> None:
        """Revalidate host allowlist + DNS + IP policy on EVERY redirect hop."""
        _check_host_allowlist(current.host, self._allowed_hosts)
        config = _web_fetch_config(current.host, self._allowed_hosts)
        via_proxy = bool(
            isinstance(transport, PinnedWebFetchTransport)
            and transport.uses_proxy_for(httpx2.URL(current.url))
        )
        try:
            ips = await resolve_and_validate_host(
                current.host,
                current.port,
                config,
                resolver=self._resolver,
                via_proxy=via_proxy,
            )
        except (SSRFError, OSError, ValueError):
            raise _safe_error(
                "endpoint_refused",
                "Fetch target failed host or address policy; no response was accepted.",
            ) from None
        if ips:
            network_backend.pin(current.host, current.port, ips)

    async def _fetch_with_redirects(
        self,
        initial: ValidatedUrl,
        *,
        transport: httpx2.AsyncBaseTransport,
        network_backend: PinnedDNSNetworkBackend,
    ) -> FetchResult:
        current = initial
        redirect_count = 0
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": (
                "text/markdown, text/html;q=0.9, text/plain;q=0.8, "
                "application/json;q=0.7"
            ),
            "Accept-Encoding": "identity",
        }
        async with VibeAsyncHTTPClient(
            transport=transport,
            timeout=_build_timeout(self._timeout_seconds),
            follow_redirects=False,
        ) as client:
            for _hop in range(_MAX_REDIRECTS + 1):
                await self._pin_hop(current, transport, network_backend)
                client.cookies.clear()
                step = await self._fetch_single_hop(client, current, headers=headers)
                if isinstance(step, ValidatedUrl):
                    redirect_count += 1
                    if redirect_count > _MAX_REDIRECTS:
                        raise _safe_error(
                            "too_many_redirects",
                            f"Fetch exceeded the maximum of {_MAX_REDIRECTS} redirects.",
                        )
                    current = step
                    continue
                body, media_type, charset = step
                return self._render_result(
                    body,
                    requested_url=initial.url,
                    final_url=current.url,
                    media_type=media_type,
                    declared_charset=charset,
                    redirect_count=redirect_count,
                )
        raise _safe_error(
            "too_many_redirects",
            f"Fetch exceeded the maximum of {_MAX_REDIRECTS} redirects.",
        )

    async def _fetch_single_hop(
        self,
        client: VibeAsyncHTTPClient,
        current: ValidatedUrl,
        *,
        headers: dict[str, str],
    ) -> ValidatedUrl | tuple[bytes, str, str | None]:
        """Execute one HTTP hop; return next redirect URL or (body, type, charset)."""
        try:
            stream_cm = client.stream("GET", current.url, headers=headers)
            response = await stream_cm.__aenter__()
        except httpx2.DecodingError:
            raise _safe_error(
                "invalid_response",
                "Fetch target returned an unsupported content encoding.",
            ) from None
        except (httpx2.HTTPError, OSError):
            raise _safe_error(
                "upstream_unavailable",
                "Fetch request failed; no response was accepted.",
            ) from None
        try:
            _check_content_encoding(response, purpose="Fetch target")
            if response.status_code in _REDIRECT_STATUSES:
                return self._parse_redirect(current, response)
            if response.status_code != _HTTP_OK:
                raise _safe_error(
                    "upstream_error",
                    f"Fetch target returned HTTP {response.status_code}.",
                )
            media_type = parse_media_type(
                response.headers.get("content-type", "text/plain")
            )
            if is_binary_media_type(media_type) or (
                media_type not in _FETCH_TEXT_MEDIA_TYPES
                and not is_html_media_type(media_type)
            ):
                raise _safe_error(
                    "invalid_response",
                    "Fetch target returned an unsupported content type; "
                    "only text, HTML, Markdown, and JSON are accepted.",
                )
            raw = await _read_bounded_body(response, _MAX_FETCH_BYTES, purpose="Fetch")
            if (
                sniff_full_body_binary(raw, charset=response.charset_encoding)
                is not None
            ):
                raise _safe_error(
                    "invalid_response",
                    "Fetch target returned binary content; only text is accepted.",
                )
            return raw, media_type, response.charset_encoding
        finally:
            await stream_cm.__aexit__(None, None, None)

    def _parse_redirect(
        self, current: ValidatedUrl, response: httpx2.Response
    ) -> ValidatedUrl:
        location = response.headers.get("location")
        if not location:
            raise _safe_error(
                "invalid_response",
                "Fetch received a redirect without a Location header.",
            )
        next_url = urljoin(current.url, location.strip())
        try:
            return _validate_https_url(next_url, purpose="redirect target")
        except FactcheckError:
            raise _safe_error(
                "invalid_response", "Fetch redirect target was rejected."
            ) from None

    def _render_result(
        self,
        raw: bytes,
        *,
        requested_url: str,
        final_url: str,
        media_type: str,
        declared_charset: str | None,
        redirect_count: int,
    ) -> FetchResult:
        text = decode_bytes(raw, declared_charset=declared_charset)
        if is_html_media_type(media_type):
            text = html_to_markdown(text, base_url=final_url)
            output_type = "text/markdown"
        else:
            output_type = media_type
        text = strip_invisible_unicode(text).strip()
        if not text:
            raise _safe_error(
                "invalid_response", "Fetch target returned no readable text content."
            )
        text, truncated = _truncate_text(text, MAX_FETCH_TEXT_CHARS)
        return FetchResult(
            usage="evidence_passage",
            content_quarantine="untrusted_web_content",
            url=requested_url[:2048],
            final_url=final_url[:2048],
            content_type=output_type[:128],
            text=text,
            truncated=truncated,
            redirect_count=redirect_count,
            warning=FETCH_EVIDENCE_WARNING,
        )


__all__ = ["WebFetchClient", "WebSearchClient"]
