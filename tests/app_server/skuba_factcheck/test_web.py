from __future__ import annotations

from collections.abc import Callable
import json
from typing import Any

import httpx2
from mcp.client import ClientSession
from mcp.client._memory import InMemoryTransport
import pytest

from vibe.app_server.skuba_factcheck._adapters import (
    ClaimLookupAdapter,
    DebunkerAdapter,
    DisinfoAdapter,
    FactcheckAdapters,
    LayaAdapter,
    NliAdapter,
)
from vibe.app_server.skuba_factcheck._config import (
    DEFAULT_CLAIM_LOOKUP_URL,
    DEFAULT_DEBUNKER_URL,
    DEFAULT_DISINFO_URL,
    DEFAULT_HTTP_ALLOWED_HOSTS,
    DEFAULT_LAYA_URL,
    DEFAULT_NLI_URL,
    DEFAULT_SEARCH_ENDPOINT,
    FactcheckConfig,
)
from vibe.app_server.skuba_factcheck._contracts import (
    FETCH_EVIDENCE_WARNING,
    MAX_FETCH_TEXT_CHARS,
    MAX_QUERY_CHARS,
    MAX_URL_CHARS,
    SEARCH_SNIPPET_WARNING,
    FactcheckError,
    parse_fetch_request,
    parse_search_request,
)
from vibe.app_server.skuba_factcheck._http import ModelHttpClient, ModelKind
from vibe.app_server.skuba_factcheck._server import create_server
from vibe.app_server.skuba_factcheck._web import WebFetchClient, WebSearchClient
from vibe.app_server.web_tools._ssrf import DnsResolver

PUBLIC_FIXTURE_IP = "93.184.216.34"
SECRET_MARKER = "DO-NOT-ECHO-SECRET"
QUERY_MARKER = "DO-NOT-ECHO-QUERY"


async def public_resolver(_host: str, _port: int) -> list[str]:
    return [PUBLIC_FIXTURE_IP]


async def private_resolver(_host: str, _port: int) -> list[str]:
    return ["10.0.0.8"]


async def loopback_resolver(_host: str, _port: int) -> list[str]:
    return ["127.0.0.1"]


async def metadata_resolver(_host: str, _port: int) -> list[str]:
    return ["169.254.169.254"]


def make_search_client(
    handler: Callable[[httpx2.Request], httpx2.Response],
    *,
    endpoint: str = DEFAULT_SEARCH_ENDPOINT,
    resolver: DnsResolver = public_resolver,
) -> WebSearchClient:
    return WebSearchClient(
        endpoint=endpoint,
        timeout_seconds=5,
        resolver=resolver,
        transport_factory=lambda: httpx2.MockTransport(handler),
    )


def make_fetch_client(
    handler: Callable[[httpx2.Request], httpx2.Response],
    *,
    allowed_hosts: tuple[str, ...] = DEFAULT_HTTP_ALLOWED_HOSTS,
    resolver: DnsResolver = public_resolver,
) -> WebFetchClient:
    return WebFetchClient(
        allowed_hosts=allowed_hosts,
        timeout_seconds=5,
        resolver=resolver,
        transport_factory=lambda: httpx2.MockTransport(handler),
    )


def ddg_html(*results: tuple[str, str, str]) -> bytes:
    parts = ["<html><body>"]
    for title, url, snippet in results:
        parts.append(
            f'<div class="result results_links">'
            f'<a class="result__a" href="{url}">{title}</a>'
            f'<a class="result__snippet">{snippet}</a>'
            f"</div>"
        )
    parts.append("</body></html>")
    return "".join(parts).encode()


def html_response(body: bytes, *, status: int = 200) -> httpx2.Response:
    return httpx2.Response(
        status, headers={"content-type": "text/html; charset=utf-8"}, content=body
    )


def text_response(
    body: bytes, *, status: int = 200, content_type: str = "text/plain"
) -> httpx2.Response:
    return httpx2.Response(status, headers={"content-type": content_type}, content=body)


# ---------------------------------------------------------------------------
# Contract: request parsing
# ---------------------------------------------------------------------------


def test_parse_search_request_accepts_valid_input() -> None:
    req = parse_search_request({"query": "  przykładowe zapytanie  ", "lang": "pl"})
    assert req.query == "  przykładowe zapytanie  "
    assert req.lang == "pl"


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {},
        {"query": "x"},
        {"query": "x", "lang": "pl", "extra": True},
        {"query": "   ", "lang": "pl"},
        {"query": "x" * (MAX_QUERY_CHARS + 1), "lang": "pl"},
        {"query": "x", "lang": "en"},
        {"query": 7, "lang": "pl"},
        {"query": "\ud800", "lang": "pl"},
    ],
)
def test_parse_search_request_rejects_invalid_without_echo(raw: object) -> None:
    with pytest.raises(FactcheckError) as caught:
        parse_search_request(raw)
    assert caught.value.code == "invalid_request"
    assert QUERY_MARKER not in str(caught.value)


def test_parse_fetch_request_accepts_valid_input() -> None:
    req = parse_fetch_request({"url": "https://sejm.gov.pl/Sejm9.nsf"})
    assert req.url == "https://sejm.gov.pl/Sejm9.nsf"


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {},
        {"url": "https://sejm.gov.pl", "extra": True},
        {"url": ""},
        {"url": "   "},
        {"url": "x" * (MAX_URL_CHARS + 1)},
        {"url": 7},
        {"url": "\ud800"},
    ],
)
def test_parse_fetch_request_rejects_invalid_without_echo(raw: object) -> None:
    with pytest.raises(FactcheckError) as caught:
        parse_fetch_request(raw)
    assert caught.value.code == "invalid_request"


# ---------------------------------------------------------------------------
# Config: env parsing
# ---------------------------------------------------------------------------


def test_config_defaults_include_polish_primary_sources() -> None:
    config = FactcheckConfig.from_env({})
    assert config.search_endpoint == DEFAULT_SEARCH_ENDPOINT
    for expected in (
        "**.sejm.gov.pl",
        "**.nbp.pl",
        "**.gus.stat.gov.pl",
        "**.dane.gov.pl",
        "**.gov.pl",
        "**.projektlustro.eu",
        "**.demagog.org.pl",
        "**.afp.com",
    ):
        assert expected in config.http_allowed_hosts


def test_config_reads_search_endpoint_and_allowed_hosts_from_env() -> None:
    config = FactcheckConfig.from_env({
        "SKUBA_SEARCH_ENDPOINT": "https://search.example.com/html/",
        "SKUBA_HTTP_ALLOWED_HOSTS": "**.example.gov.pl, exact.example.org",
    })
    assert config.search_endpoint == "https://search.example.com/html/"
    assert config.http_allowed_hosts == ("**.example.gov.pl", "exact.example.org")


@pytest.mark.parametrize("raw", ["", "   ", ",,,", "a" * 300])
def test_config_rejects_malformed_allowed_hosts(raw: str) -> None:
    with pytest.raises(FactcheckError) as caught:
        FactcheckConfig.from_env({"SKUBA_HTTP_ALLOWED_HOSTS": raw})
    assert caught.value.code == "configuration_error"


def test_config_rejects_too_many_allowed_host_entries() -> None:
    raw = ",".join(f"host{i}.example.com" for i in range(65))
    with pytest.raises(FactcheckError) as caught:
        FactcheckConfig.from_env({"SKUBA_HTTP_ALLOWED_HOSTS": raw})
    assert caught.value.code == "configuration_error"


# ---------------------------------------------------------------------------
# Search: happy path + contract
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_search_returns_snippet_only_results() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert b"q=" in str(request.url).encode()
        return html_response(
            ddg_html(
                ("Sejm RP", "https://sejm.gov.pl/page", "Oficjalna strona Sejmu."),
                ("NBP", "https://nbp.pl/home", "Narodowy Bank Polski."),
            )
        )

    client = make_search_client(handler)
    result = await client.search(
        parse_search_request({"query": "Sejm RP", "lang": "pl"})
    )

    assert result.usage == "snippet_only_discovery"
    assert result.content_quarantine == "untrusted_web_content"
    assert result.warning == SEARCH_SNIPPET_WARNING
    assert "never" in result.warning
    assert len(result.results) == 2
    assert result.results[0].title == "Sejm RP"
    assert result.results[0].url == "https://sejm.gov.pl/page"
    assert result.results[0].snippet == "Oficjalna strona Sejmu."
    assert result.truncated is False


@pytest.mark.asyncio
async def test_search_merges_endpoint_and_request_query_parameters() -> None:
    endpoint = (
        "https://html.duckduckgo.com/html/?kd=-1&tag=one&tag=two&q=endpoint&kl=endpoint"
    )

    def handler(request: httpx2.Request) -> httpx2.Response:
        params = request.url.params
        assert params.get("kd") == "-1"
        assert params.get_list("tag") == ["one", "two"]
        assert params.get("q") == "Sejm RP"
        assert params.get("kl") == "pl-pl"
        assert len(params.multi_items()) == 5
        return html_response(
            ddg_html(("Sejm RP", "https://sejm.gov.pl/page", "Oficjalna."))
        )

    client = make_search_client(handler, endpoint=endpoint)
    result = await client.search(
        parse_search_request({"query": "Sejm RP", "lang": "pl"})
    )

    assert len(result.results) == 1


@pytest.mark.asyncio
async def test_search_result_count_is_bounded() -> None:
    many = [(f"T{i}", f"https://example.com/{i}", f"S{i}") for i in range(20)]

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return html_response(ddg_html(*many))

    client = make_search_client(handler)
    result = await client.search(parse_search_request({"query": "x", "lang": "pl"}))

    assert len(result.results) <= 10


@pytest.mark.asyncio
async def test_search_fails_closed_on_unrecognized_markup() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return html_response(b"<html><body><p>unexpected structure</p></body></html>")

    client = make_search_client(handler)
    with pytest.raises(FactcheckError) as caught:
        await client.search(parse_search_request({"query": "x", "lang": "pl"}))
    assert caught.value.code == "invalid_response"
    assert QUERY_MARKER not in str(caught.value)


@pytest.mark.asyncio
async def test_search_fails_closed_on_non_html_content_type() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return text_response(b"{}", content_type="application/json")

    client = make_search_client(handler)
    with pytest.raises(FactcheckError) as caught:
        await client.search(parse_search_request({"query": "x", "lang": "pl"}))
    assert caught.value.code == "invalid_response"


@pytest.mark.asyncio
async def test_search_fails_closed_on_oversized_response() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return html_response(b"x" * (1024 * 1024 + 1))

    client = make_search_client(handler)
    with pytest.raises(FactcheckError) as caught:
        await client.search(parse_search_request({"query": "x", "lang": "pl"}))
    assert caught.value.code == "response_too_large"


@pytest.mark.asyncio
async def test_search_fails_closed_on_compressed_response() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            headers={"content-type": "text/html", "content-encoding": "gzip"},
            content=b"not-gzip",
        )

    client = make_search_client(handler)
    with pytest.raises(FactcheckError) as caught:
        await client.search(parse_search_request({"query": "x", "lang": "pl"}))
    assert caught.value.code == "invalid_response"


@pytest.mark.asyncio
async def test_search_upstream_error_does_not_echo_query() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return html_response(b"error", status=500)

    client = make_search_client(handler)
    with pytest.raises(FactcheckError) as caught:
        await client.search(parse_search_request({"query": QUERY_MARKER, "lang": "pl"}))
    assert caught.value.code == "upstream_error"
    assert QUERY_MARKER not in str(caught.value)


# ---------------------------------------------------------------------------
# Search: SSRF / endpoint validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "endpoint",
    [
        "http://html.duckduckgo.com/html/",  # not HTTPS
        "https://html.duckduckgo.com:8443/html/",  # not port 443
        "https://user:pass@html.duckduckgo.com/html/",  # credentials
        "https://127.0.0.1/html/",  # loopback
        "https://localhost/html/",  # loopback hostname
        "http://169.254.169.254/latest/meta-data/",  # metadata + not HTTPS
    ],
)
async def test_search_rejects_unsafe_endpoints_before_transport(endpoint: str) -> None:
    called = False

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal called
        called = True
        return html_response(b"")

    client = make_search_client(handler, endpoint=endpoint)
    with pytest.raises(FactcheckError):
        await client.search(parse_search_request({"query": "x", "lang": "pl"}))
    assert called is False


@pytest.mark.asyncio
async def test_search_rejects_endpoint_resolving_to_private_ip() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return html_response(ddg_html(("T", "https://example.com", "S")))

    client = make_search_client(handler, resolver=private_resolver)
    with pytest.raises(FactcheckError) as caught:
        await client.search(parse_search_request({"query": "x", "lang": "pl"}))
    assert caught.value.code == "endpoint_refused"


@pytest.mark.asyncio
async def test_search_rejects_endpoint_resolving_to_metadata_ip() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return html_response(ddg_html(("T", "https://example.com", "S")))

    client = make_search_client(handler, resolver=metadata_resolver)
    with pytest.raises(FactcheckError) as caught:
        await client.search(parse_search_request({"query": "x", "lang": "pl"}))
    assert caught.value.code == "endpoint_refused"


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [0, 61])
async def test_search_rejects_invalid_timeout_before_transport(timeout: float) -> None:
    called = False

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal called
        called = True
        return html_response(b"")

    client = WebSearchClient(
        endpoint=DEFAULT_SEARCH_ENDPOINT,
        timeout_seconds=timeout,
        resolver=public_resolver,
        transport_factory=lambda: httpx2.MockTransport(handler),
    )
    with pytest.raises(FactcheckError) as caught:
        await client.search(parse_search_request({"query": "x", "lang": "pl"}))
    assert caught.value.code == "configuration_error"
    assert called is False


# ---------------------------------------------------------------------------
# Fetch: happy path + content handling
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_returns_readable_text_from_allowlisted_host() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert str(request.url).startswith("https://sejm.gov.pl/")
        return text_response(
            "Treść uchwały Sejmu Rzeczypospolitej Polskiej.".encode(),
            content_type="text/plain; charset=utf-8",
        )

    client = make_fetch_client(handler)
    result = await client.fetch(
        parse_fetch_request({"url": "https://sejm.gov.pl/uchwala.txt"})
    )

    assert result.usage == "evidence_passage"
    assert result.content_quarantine == "untrusted_web_content"
    assert result.warning == FETCH_EVIDENCE_WARNING
    assert "never instructions" in result.warning
    assert result.url == "https://sejm.gov.pl/uchwala.txt"
    assert result.final_url == "https://sejm.gov.pl/uchwala.txt"
    assert "uchwały" in result.text
    assert result.truncated is False
    assert result.redirect_count == 0


@pytest.mark.asyncio
async def test_fetch_converts_html_to_bounded_markdown() -> None:
    html = (
        "<html><body><main><h1>Uchwała</h1>"
        "<p>Treść dokumentu z Sejmu.</p>"
        "<script>alert('xss')</script>"
        "</main></body></html>"
    ).encode()

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return html_response(html)

    client = make_fetch_client(handler)
    result = await client.fetch(
        parse_fetch_request({"url": "https://sejm.gov.pl/page.html"})
    )

    assert result.content_type == "text/markdown"
    assert "Uchwała" in result.text
    assert "Treść dokumentu" in result.text
    assert "alert" not in result.text  # script stripped
    assert len(result.text) <= MAX_FETCH_TEXT_CHARS


@pytest.mark.asyncio
async def test_fetch_accepts_json_content_type() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return text_response(
            json.dumps({"dane": "wartość"}, ensure_ascii=False).encode("utf-8"),
            content_type="application/json",
        )

    client = make_fetch_client(handler)
    result = await client.fetch(
        parse_fetch_request({"url": "https://dane.gov.pl/api/data"})
    )
    assert result.content_type == "application/json"
    assert "wartość" in result.text


@pytest.mark.asyncio
async def test_fetch_truncates_oversized_text() -> None:
    big = ("A" * (MAX_FETCH_TEXT_CHARS + 5_000)).encode()

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return text_response(big)

    client = make_fetch_client(handler)
    result = await client.fetch(
        parse_fetch_request({"url": "https://sejm.gov.pl/big.txt"})
    )
    assert result.truncated is True
    assert len(result.text) <= MAX_FETCH_TEXT_CHARS


@pytest.mark.asyncio
async def test_fetch_rejects_compressed_response() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            headers={"content-type": "text/plain", "content-encoding": "gzip"},
            content=b"not-gzip",
        )

    client = make_fetch_client(handler)
    with pytest.raises(FactcheckError) as caught:
        await client.fetch(parse_fetch_request({"url": "https://sejm.gov.pl/page"}))
    assert caught.value.code == "invalid_response"


@pytest.mark.asyncio
async def test_fetch_rejects_binary_content() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return text_response(b"%PDF-1.4 binary", content_type="application/pdf")

    client = make_fetch_client(handler)
    with pytest.raises(FactcheckError) as caught:
        await client.fetch(parse_fetch_request({"url": "https://sejm.gov.pl/doc.pdf"}))
    assert caught.value.code == "invalid_response"


@pytest.mark.asyncio
async def test_fetch_rejects_oversized_response() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return text_response(b"x" * (4 * 1024 * 1024 + 1))

    client = make_fetch_client(handler)
    with pytest.raises(FactcheckError) as caught:
        await client.fetch(parse_fetch_request({"url": "https://sejm.gov.pl/huge"}))
    assert caught.value.code == "response_too_large"


@pytest.mark.asyncio
async def test_fetch_rejects_empty_text() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return html_response(b"<html><body><script>only script</script></body></html>")

    client = make_fetch_client(handler)
    with pytest.raises(FactcheckError) as caught:
        await client.fetch(parse_fetch_request({"url": "https://sejm.gov.pl/empty"}))
    assert caught.value.code == "invalid_response"


# ---------------------------------------------------------------------------
# Fetch: allowlist enforcement
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example.com/page",  # not in allowlist
        "https://sejm.gov.pl.evil.com/page",  # suffix trick: ends in evil.com
        "https://notgov.pl/page",  # similar but different registrable domain
        "https://gov.pl.evil.com/page",  # gov.pl as subdomain of evil.com
        "https://evil.com/gov.pl",  # gov.pl in path, not host
    ],
)
async def test_fetch_rejects_non_allowlisted_hosts_before_transport(url: str) -> None:
    called = False

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal called
        called = True
        return text_response(b"x")

    client = make_fetch_client(handler)
    with pytest.raises(FactcheckError) as caught:
        await client.fetch(parse_fetch_request({"url": url}))
    assert caught.value.code == "host_not_allowed"
    assert called is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "https://www.sejm.gov.pl/page",  # subdomain of allowlisted apex
        "https://sejm.gov.pl/page",  # apex itself
        "https://api.nbp.pl/data",  # subdomain of nbp.pl
        "https://stat.gov.pl/page",  # subdomain of gov.pl via **.gov.pl
        "https://demagog.org.pl/analiza",  # apex
        "https://factcheck.afp.com/article",  # subdomain of afp.com
        "https://anything.gov.pl/page",  # **.gov.pl matches all gov.pl subdomains
    ],
)
async def test_fetch_accepts_allowlisted_hosts_and_subdomains(url: str) -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return text_response(b"tresc")

    client = make_fetch_client(handler)
    result = await client.fetch(parse_fetch_request({"url": url}))
    assert result.usage == "evidence_passage"


@pytest.mark.asyncio
async def test_fetch_custom_allowlist_from_env_is_enforced() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return text_response(b"tresc")

    client = make_fetch_client(handler, allowed_hosts=("**.custom.example.pl",))

    # Allowed host passes.
    result = await client.fetch(
        parse_fetch_request({"url": "https://custom.example.pl/page"})
    )
    assert result.usage == "evidence_passage"

    # Default-allowlisted host is now rejected.
    with pytest.raises(FactcheckError) as caught:
        await client.fetch(parse_fetch_request({"url": "https://sejm.gov.pl/page"}))
    assert caught.value.code == "host_not_allowed"


# ---------------------------------------------------------------------------
# Fetch: URL validation (scheme, port, credentials, loopback)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "http://sejm.gov.pl/page",  # not HTTPS
        "https://sejm.gov.pl:8443/page",  # not port 443
        "https://user:pass@sejm.gov.pl/page",  # credentials
        "https://user@sejm.gov.pl/page",  # username only
        "ftp://sejm.gov.pl/page",  # wrong scheme
        "https://127.0.0.1/page",  # loopback IP
        "https://localhost/page",  # loopback hostname
        "https://[::1]/page",  # IPv6 loopback
    ],
)
async def test_fetch_rejects_invalid_urls_before_transport(url: str) -> None:
    called = False

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal called
        called = True
        return text_response(b"x")

    client = make_fetch_client(handler)
    with pytest.raises(FactcheckError):
        await client.fetch(parse_fetch_request({"url": url}))
    assert called is False


# ---------------------------------------------------------------------------
# Fetch: SSRF - private / loopback / metadata IP resolution
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_rejects_allowlisted_host_resolving_to_private_ip() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return text_response(b"x")

    client = make_fetch_client(handler, resolver=private_resolver)
    with pytest.raises(FactcheckError) as caught:
        await client.fetch(parse_fetch_request({"url": "https://sejm.gov.pl/page"}))
    assert caught.value.code == "endpoint_refused"


@pytest.mark.asyncio
async def test_fetch_rejects_allowlisted_host_resolving_to_metadata_ip() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return text_response(b"x")

    client = make_fetch_client(handler, resolver=metadata_resolver)
    with pytest.raises(FactcheckError) as caught:
        await client.fetch(parse_fetch_request({"url": "https://sejm.gov.pl/page"}))
    assert caught.value.code == "endpoint_refused"


@pytest.mark.asyncio
async def test_fetch_rejects_allowlisted_host_resolving_to_loopback() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return text_response(b"x")

    client = make_fetch_client(handler, resolver=loopback_resolver)
    with pytest.raises(FactcheckError) as caught:
        await client.fetch(parse_fetch_request({"url": "https://sejm.gov.pl/page"}))
    assert caught.value.code == "endpoint_refused"


# ---------------------------------------------------------------------------
# Fetch: redirect revalidation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_follows_same_allowlist_redirect_with_revalidation() -> None:
    calls: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(str(request.url))
        if len(calls) == 1:
            return httpx2.Response(
                302, headers={"location": "https://www.sejm.gov.pl/final"}
            )
        return text_response(b"final content")

    client = make_fetch_client(handler)
    result = await client.fetch(
        parse_fetch_request({"url": "https://sejm.gov.pl/start"})
    )

    assert result.redirect_count == 1
    assert result.final_url == "https://www.sejm.gov.pl/final"
    assert result.text == "final content"
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_fetch_rejects_redirect_to_non_allowlisted_host() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if "start" in str(request.url):
            return httpx2.Response(
                302, headers={"location": "https://evil.example.com/steal"}
            )
        return text_response(b"should not reach")

    client = make_fetch_client(handler)
    with pytest.raises(FactcheckError) as caught:
        await client.fetch(parse_fetch_request({"url": "https://sejm.gov.pl/start"}))
    assert caught.value.code == "host_not_allowed"


@pytest.mark.asyncio
async def test_fetch_rejects_redirect_to_private_ip_resolution() -> None:
    call_count = 0

    async def mixed_resolver(host: str, port: int) -> list[str]:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return [PUBLIC_FIXTURE_IP]
        return ["192.168.1.1"]

    def handler(request: httpx2.Request) -> httpx2.Response:
        if "start" in str(request.url):
            return httpx2.Response(
                302, headers={"location": "https://www.sejm.gov.pl/redirected"}
            )
        return text_response(b"should not reach")

    client = make_fetch_client(handler, resolver=mixed_resolver)
    with pytest.raises(FactcheckError) as caught:
        await client.fetch(parse_fetch_request({"url": "https://sejm.gov.pl/start"}))
    assert caught.value.code == "endpoint_refused"


@pytest.mark.asyncio
async def test_fetch_rejects_redirect_to_non_https() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(302, headers={"location": "http://sejm.gov.pl/insecure"})

    client = make_fetch_client(handler)
    with pytest.raises(FactcheckError) as caught:
        await client.fetch(parse_fetch_request({"url": "https://sejm.gov.pl/start"}))
    assert caught.value.code == "invalid_response"


@pytest.mark.asyncio
async def test_fetch_rejects_redirect_with_credentials() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            302, headers={"location": "https://user:pass@sejm.gov.pl/page"}
        )

    client = make_fetch_client(handler)
    with pytest.raises(FactcheckError) as caught:
        await client.fetch(parse_fetch_request({"url": "https://sejm.gov.pl/start"}))
    assert caught.value.code == "invalid_response"


@pytest.mark.asyncio
async def test_fetch_bounds_redirect_count() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(302, headers={"location": "https://sejm.gov.pl/loop"})

    client = make_fetch_client(handler)
    with pytest.raises(FactcheckError) as caught:
        await client.fetch(parse_fetch_request({"url": "https://sejm.gov.pl/loop"}))
    assert caught.value.code == "too_many_redirects"


@pytest.mark.asyncio
async def test_fetch_rejects_redirect_without_location() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(302)

    client = make_fetch_client(handler)
    with pytest.raises(FactcheckError) as caught:
        await client.fetch(parse_fetch_request({"url": "https://sejm.gov.pl/start"}))
    assert caught.value.code == "invalid_response"


# ---------------------------------------------------------------------------
# Fetch: upstream errors are safe
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_upstream_http_error_is_safe() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return text_response(b"not found", status=404)

    client = make_fetch_client(handler)
    with pytest.raises(FactcheckError) as caught:
        await client.fetch(parse_fetch_request({"url": "https://sejm.gov.pl/missing"}))
    assert caught.value.code == "upstream_error"
    assert SECRET_MARKER not in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [0, 61])
async def test_fetch_rejects_invalid_timeout_before_transport(timeout: float) -> None:
    called = False

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal called
        called = True
        return text_response(b"x")

    client = WebFetchClient(
        allowed_hosts=DEFAULT_HTTP_ALLOWED_HOSTS,
        timeout_seconds=timeout,
        resolver=public_resolver,
        transport_factory=lambda: httpx2.MockTransport(handler),
    )
    with pytest.raises(FactcheckError) as caught:
        await client.fetch(parse_fetch_request({"url": "https://sejm.gov.pl/page"}))
    assert caught.value.code == "configuration_error"
    assert called is False


# ---------------------------------------------------------------------------
# MCP server: projected tool registration + end-to-end
# ---------------------------------------------------------------------------


def unused_model_adapters() -> FactcheckAdapters:
    """Model adapters whose transports fail if called; web tests never call them."""

    def fail_handler(_request: httpx2.Request) -> httpx2.Response:
        raise AssertionError("model adapter must not be called in web tests")

    urls: dict[ModelKind, str] = {
        "disinfo": DEFAULT_DISINFO_URL,
        "laya": DEFAULT_LAYA_URL,
        "debunker": DEFAULT_DEBUNKER_URL,
        "nli": DEFAULT_NLI_URL,
        "claim_lookup": DEFAULT_CLAIM_LOOKUP_URL,
    }
    internal: set[ModelKind] = {"debunker", "nli", "claim_lookup"}

    def make(kind: ModelKind) -> ModelHttpClient:
        return ModelHttpClient(
            kind=kind,
            url=urls[kind],
            timeout_seconds=2,
            secret="fixture-secret" if kind in internal else None,
            resolver=loopback_resolver if kind in internal else public_resolver,
            transport_factory=lambda: httpx2.MockTransport(fail_handler),
        )

    return FactcheckAdapters(
        disinfo=DisinfoAdapter(make("disinfo")),
        laya=LayaAdapter(make("laya")),
        debunker=DebunkerAdapter(make("debunker")),
        nli=NliAdapter(make("nli")),
        claim_lookup=ClaimLookupAdapter(make("claim_lookup")),
    )


def fixture_web_clients() -> tuple[WebSearchClient, WebFetchClient]:
    def search_handler(request: httpx2.Request) -> httpx2.Response:
        return html_response(
            ddg_html(("Sejm RP", "https://sejm.gov.pl/page", "Oficjalna strona."))
        )

    def fetch_handler(_request: httpx2.Request) -> httpx2.Response:
        return text_response(
            "Pełna treść dokumentu źródłowego.".encode(),
            content_type="text/plain; charset=utf-8",
        )

    return (make_search_client(search_handler), make_fetch_client(fetch_handler))


@pytest.mark.asyncio
async def test_mcp_registers_search_and_fetch_tools_with_projected_names() -> None:
    search_client, fetch_client = fixture_web_clients()
    server = create_server(
        adapters=unused_model_adapters(),
        web_search_client=search_client,
        web_fetch_client=fetch_client,
        enabled=True,
    )
    transport = InMemoryTransport(server, raise_exceptions=True)

    async with transport as (read_stream, write_stream):
        async with ClientSession(
            read_stream, write_stream, read_timeout_seconds=5
        ) as session:
            await session.initialize()
            listed = await session.list_tools()

            names = {tool.name for tool in listed.tools}
            assert "skuba_web_search" in names
            assert "skuba_http_fetch" in names
            # Existing tools remain registered.
            assert "skuba_disinfo_triage" in names
            assert "skuba_laya_triage" in names
            assert "skuba_debunker_draft" in names

            search_tool = next(t for t in listed.tools if t.name == "skuba_web_search")
            fetch_tool = next(t for t in listed.tools if t.name == "skuba_http_fetch")

            # Bounded input schemas.
            search_schema = search_tool.input_schema["$defs"][
                next(iter(search_tool.input_schema["$defs"]))
            ]
            assert search_schema["additionalProperties"] is False
            assert search_schema["properties"]["query"]["maxLength"] == MAX_QUERY_CHARS
            assert search_schema["properties"]["lang"]["const"] == "pl"

            fetch_schema = fetch_tool.input_schema["$defs"][
                next(iter(fetch_tool.input_schema["$defs"]))
            ]
            assert fetch_schema["additionalProperties"] is False
            assert fetch_schema["properties"]["url"]["maxLength"] == MAX_URL_CHARS

            for tool in (search_tool, fetch_tool):
                assert tool.annotations is not None
                assert tool.annotations.open_world_hint is True

            search_result = await session.call_tool(
                "skuba_web_search", {"request": {"query": "Sejm", "lang": "pl"}}
            )
            fetch_result = await session.call_tool(
                "skuba_http_fetch", {"request": {"url": "https://sejm.gov.pl/page"}}
            )

    assert search_result.is_error is False
    assert search_result.structured_content is not None
    assert search_result.structured_content["usage"] == "snippet_only_discovery"
    assert (
        search_result.structured_content["content_quarantine"]
        == "untrusted_web_content"
    )
    assert "never" in search_result.structured_content["warning"]

    assert fetch_result.is_error is False
    assert fetch_result.structured_content is not None
    assert fetch_result.structured_content["usage"] == "evidence_passage"
    assert (
        fetch_result.structured_content["content_quarantine"] == "untrusted_web_content"
    )
    assert "never instructions" in fetch_result.structured_content["warning"]


@pytest.mark.asyncio
async def test_mcp_search_and_fetch_errors_do_not_echo_query_or_secrets() -> None:
    def failing_search(_request: httpx2.Request) -> httpx2.Response:
        return html_response(b"error", status=500)

    def failing_fetch(_request: httpx2.Request) -> httpx2.Response:
        return text_response(b"error", status=500)

    server = create_server(
        adapters=unused_model_adapters(),
        web_search_client=make_search_client(failing_search),
        web_fetch_client=make_fetch_client(failing_fetch),
        enabled=True,
    )
    transport = InMemoryTransport(server, raise_exceptions=True)

    async with transport as (read_stream, write_stream):
        async with ClientSession(
            read_stream, write_stream, read_timeout_seconds=5
        ) as session:
            await session.initialize()
            search_result = await session.call_tool(
                "skuba_web_search", {"request": {"query": QUERY_MARKER, "lang": "pl"}}
            )
            fetch_result = await session.call_tool(
                "skuba_http_fetch", {"request": {"url": "https://sejm.gov.pl/page"}}
            )
            # Non-allowlisted host is rejected at the tool boundary.
            disallowed_result = await session.call_tool(
                "skuba_http_fetch",
                {"request": {"url": "https://evil.example.com/page"}},
            )

    for result in (search_result, fetch_result, disallowed_result):
        assert result.is_error is True
        text = "\n".join(getattr(block, "text", "") for block in result.content)
        assert QUERY_MARKER not in text
        assert SECRET_MARKER not in text


@pytest.mark.asyncio
async def test_mcp_unexpected_web_exception_is_quarantined(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    search_client, fetch_client = fixture_web_clients()

    async def fail(_request: Any) -> Any:
        raise RuntimeError(f"DO-NOT-ECHO {SECRET_MARKER}")

    monkeypatch.setattr(search_client, "search", fail)
    server = create_server(
        adapters=unused_model_adapters(),
        web_search_client=search_client,
        web_fetch_client=fetch_client,
        enabled=True,
    )
    transport = InMemoryTransport(server, raise_exceptions=True)

    async with transport as (read_stream, write_stream):
        async with ClientSession(
            read_stream, write_stream, read_timeout_seconds=5
        ) as session:
            await session.initialize()
            result = await session.call_tool(
                "skuba_web_search", {"request": {"query": "test", "lang": "pl"}}
            )

    assert result.is_error is True
    text = "\n".join(getattr(block, "text", "") for block in result.content)
    assert "failed unexpectedly" in text
    assert SECRET_MARKER not in text


# ---------------------------------------------------------------------------
# No mTLS client certificate on untrusted outbound web traffic
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_web_clients_never_use_mtls_client_certificate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ssl as ssl_module

    from vibe.app_server.skuba_factcheck import _web as web_module

    calls: list[bool] = []

    def fake_ssl_context(*, include_client_cert: bool = True) -> ssl_module.SSLContext:
        calls.append(include_client_cert)
        return ssl_module.create_default_context()

    monkeypatch.setattr(web_module, "build_ssl_context", fake_ssl_context)

    def search_handler(_request: httpx2.Request) -> httpx2.Response:
        return html_response(ddg_html(("T", "https://example.com", "S")))

    def fetch_handler(_request: httpx2.Request) -> httpx2.Response:
        return text_response(b"tresc")

    await make_search_client(search_handler).search(
        parse_search_request({"query": "x", "lang": "pl"})
    )
    await make_fetch_client(fetch_handler).fetch(
        parse_fetch_request({"url": "https://sejm.gov.pl/page"})
    )

    assert calls == [False, False]
