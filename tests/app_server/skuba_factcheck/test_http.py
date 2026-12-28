from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import ssl
import threading
from typing import Any

import httpx2
import pytest

from vibe.app_server.skuba_factcheck import _http as http_module
from vibe.app_server.skuba_factcheck._adapters import DebunkerAdapter, DisinfoAdapter
from vibe.app_server.skuba_factcheck._config import DEFAULT_DISINFO_URL
from vibe.app_server.skuba_factcheck._contracts import (
    FactcheckError,
    input_hash,
    parse_claim_request,
)
from vibe.app_server.skuba_factcheck._http import (
    MAX_RESPONSE_BYTES,
    ModelHttpClient,
    ModelKind,
)
from vibe.app_server.web_tools._ssrf import DnsResolver

FIXTURE_SECRET = "fixture-only-secret"
PUBLIC_FIXTURE_IP = "93.184.216.34"

Responders = Callable[[dict[str, Any]], tuple[int, dict[str, str], bytes]]


class FakeModelHttpServer:
    """A real loopback HTTP fixture; it never contacts an external host."""

    def __init__(self, responder: Responders) -> None:
        self.requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []
        self.responder = responder
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("content-length", "0"))
                payload = json.loads(self.rfile.read(length))
                owner.requests.append((self.path, dict(self.headers), payload))
                status, headers, body = owner.responder(payload)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                del format, args

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        host = str(self._server.server_address[0])
        port = int(self._server.server_address[1])
        self.url = f"http://{host}:{port}/v1/disinfo/debunker"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def __enter__(self) -> FakeModelHttpServer:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


async def public_resolver(_host: str, _port: int) -> list[str]:
    return [PUBLIC_FIXTURE_IP]


async def loopback_resolver(_host: str, _port: int) -> list[str]:
    return ["127.0.0.1"]


def remote_client(
    kind: ModelKind,
    handler: Callable[[httpx2.Request], httpx2.Response],
    *,
    url: str = DEFAULT_DISINFO_URL,
    resolver: DnsResolver = public_resolver,
) -> ModelHttpClient:
    return ModelHttpClient(
        kind=kind,
        url=url,
        timeout_seconds=2,
        secret=FIXTURE_SECRET if kind in {"debunker", "nli", "claim_lookup"} else None,
        resolver=resolver,
        transport_factory=lambda: httpx2.MockTransport(handler),
    )


def json_response(
    body: object, *, status: int = 200, headers: dict[str, str] | None = None
) -> httpx2.Response:
    return httpx2.Response(
        status,
        headers={"content-type": "application/json", **(headers or {})},
        content=json.dumps(body).encode(),
    )


def disinfo_body(text: str) -> dict[str, Any]:
    return {
        "task": "post_endorsement",
        "label": "positive",
        "decision_type": "choice",
        "probabilities": {"positive": 0.8, "negative": 0.2},
        "raw_score": 0.8,
        "calibrated_score": None,
        "temperature": None,
        "thresholds": {"positive": 0.5, "negative": 0.5},
        "abstain_reason": None,
        "model_revision": "fixture/disinfo@1",
        "adapter_sha256": "a" * 64,
        "head_sha256": "b" * 64,
        "input_hash": input_hash(text),
        "truncated": False,
    }


@pytest.mark.asyncio
async def test_remote_adapter_uses_only_its_mock_transport() -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        payload = json.loads(request.content)
        return json_response(disinfo_body(payload["text"]))

    client = remote_client("disinfo", handler)
    request = parse_claim_request({"text": "  Dokładny tekst\n", "lang": "pl"})

    signal = await DisinfoAdapter(client).score(request)

    assert signal.usage == "triage_only"
    assert len(requests) == 1
    assert json.loads(requests[0].content) == {
        "text": "  Dokładny tekst\n",
        "lang": "pl",
    }
    assert requests[0].url == httpx2.URL(DEFAULT_DISINFO_URL)
    assert "x-lustro-internal-secret" not in requests[0].headers


@pytest.mark.asyncio
async def test_local_debunker_fixture_receives_exact_text_and_runtime_secret() -> None:
    def responder(payload: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        body = {
            "task": "debunk",
            "report": "Szkic wyłącznie do dalszej weryfikacji.",
            "model_revision": "fixture/debunker@500",
            "input_hash": input_hash(payload["text"]),
            "truncated": False,
        }
        return (
            200,
            {"Content-Type": "application/json; charset=utf-8"},
            json.dumps(body).encode(),
        )

    with FakeModelHttpServer(responder) as server:
        client = ModelHttpClient(
            kind="debunker", url=server.url, timeout_seconds=2, secret=FIXTURE_SECRET
        )
        request = parse_claim_request({
            "text": "  Tekst\tz białymi znakami  ",
            "lang": "pl",
        })

        draft = await DebunkerAdapter(client).draft(request)

        assert draft.usage == "research_preview_draft_only"
        assert len(server.requests) == 1
        path, headers, payload = server.requests[0]
        assert path == "/v1/disinfo/debunker"
        assert headers["X-Lustro-Internal-Secret"] == FIXTURE_SECRET
        assert payload == {"text": "  Tekst\tz białymi znakami  ", "lang": "pl"}


@pytest.mark.asyncio
async def test_debunker_missing_secret_fails_before_any_http_request() -> None:
    def responder(_payload: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        raise AssertionError("the fixture must not be called")

    with FakeModelHttpServer(responder) as server:
        client = ModelHttpClient(kind="debunker", url=server.url, timeout_seconds=2)

        with pytest.raises(FactcheckError) as caught:
            await client.post({"text": "claim", "lang": "pl"})

        assert caught.value.code == "configuration_error"
        assert FIXTURE_SECRET not in str(caught.value)
        assert server.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "url"),
    [
        ("disinfo", "http://127.0.0.1:8122/v1/disinfo/typed-score"),
        ("disinfo", "https://127.0.0.1/v1/disinfo/typed-score"),
        ("laya", "http://projektlustro.eu/v1/disinfo/laya-typed-score"),
        ("debunker", "http://192.168.1.10:8122/v1/disinfo/debunker"),
        ("disinfo", "http://100.116.31.6:8200/v1/disinfo/typed-score"),
        ("nli", "http://100.128.0.1:8200/internal/stance"),
        ("nli", "http://192.168.1.10:8200/internal/stance"),
        ("debunker", "https://169.254.169.254/v1/disinfo/debunker"),
        ("debunker", "http://deb.localhost:8122/v1/disinfo/debunker"),
        ("debunker", "https://localhost:8443/v1/disinfo/debunker"),
        ("debunker", "http://%6cocalhost:8122/v1/disinfo/debunker"),
        ("disinfo", "https://projektlustro.eu:8443/v1/disinfo/typed-score"),
        ("disinfo", "https://projektlustro.eu/v1/disinfo/typed-score?text=secret"),
        ("disinfo", "http://[::1"),
    ],
)
async def test_unsafe_endpoints_are_refused_before_transport(
    kind: ModelKind, url: str
) -> None:
    called = False

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal called
        called = True
        return json_response({})

    client = remote_client(kind, handler, url=url)

    with pytest.raises(FactcheckError) as caught:
        await client.post({"text": "claim", "lang": "pl"})

    assert caught.value.code == "endpoint_refused"
    assert called is False


@pytest.mark.asyncio
async def test_public_hostname_resolving_to_private_address_is_refused() -> None:
    async def private_resolver(_host: str, _port: int) -> list[str]:
        return ["10.0.0.8"]

    client = remote_client(
        "disinfo", lambda _request: json_response({}), resolver=private_resolver
    )

    with pytest.raises(FactcheckError, match="address policy"):
        await client.post({"text": "claim", "lang": "pl"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "code", "retry_after"),
    [(429, "rate_limited", 17), (503, "upstream_unavailable", 30)],
)
async def test_retry_after_is_reported_without_automatic_retries(
    status: int, code: str, retry_after: int
) -> None:
    calls = 0

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return json_response(
            {}, status=status, headers={"Retry-After": str(retry_after)}
        )

    client = remote_client("disinfo", handler)

    with pytest.raises(FactcheckError) as caught:
        await client.post({"text": "claim", "lang": "pl"})

    assert caught.value.code == code
    assert caught.value.retry_after_seconds == retry_after
    assert str(retry_after) in str(caught.value)
    assert calls == 1


@pytest.mark.asyncio
async def test_redirect_is_not_followed() -> None:
    calls = 0

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(302, headers={"location": "https://example.invalid/"})

    client = remote_client("disinfo", handler)

    with pytest.raises(FactcheckError) as caught:
        await client.post({"text": "claim", "lang": "pl"})

    assert caught.value.code == "upstream_error"
    assert calls == 1


@pytest.mark.asyncio
async def test_response_size_is_bounded() -> None:
    client = remote_client(
        "disinfo",
        lambda _request: httpx2.Response(
            200,
            headers={"content-type": "application/json"},
            content=b" " * (MAX_RESPONSE_BYTES + 1),
        ),
    )

    with pytest.raises(FactcheckError) as caught:
        await client.post({"text": "claim", "lang": "pl"})

    assert caught.value.code == "response_too_large"


@pytest.mark.asyncio
async def test_duplicate_json_keys_are_rejected() -> None:
    duplicate = remote_client(
        "disinfo",
        lambda _request: httpx2.Response(
            200,
            headers={"content-type": "application/json"},
            content=b'{"task":"post_endorsement","task":"debunk"}',
        ),
    )

    with pytest.raises(FactcheckError, match="invalid JSON"):
        await duplicate.post({"text": "claim", "lang": "pl"})


@pytest.mark.asyncio
async def test_local_debunker_compressed_response_is_rejected() -> None:
    def responder(_payload: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return (
            200,
            {"Content-Type": "application/json", "Content-Encoding": "gzip"},
            b"not-json",
        )

    with FakeModelHttpServer(responder) as server:
        client = ModelHttpClient(
            kind="debunker", url=server.url, timeout_seconds=2, secret=FIXTURE_SECRET
        )

        with pytest.raises(FactcheckError, match="content encoding"):
            await client.post({"text": "claim", "lang": "pl"})


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [0, 121])
async def test_invalid_timeout_fails_before_transport(timeout: float) -> None:
    client = ModelHttpClient(
        kind="disinfo",
        url=DEFAULT_DISINFO_URL,
        timeout_seconds=timeout,
        resolver=public_resolver,
        transport_factory=lambda: httpx2.MockTransport(
            lambda _request: json_response({})
        ),
    )

    with pytest.raises(FactcheckError, match="timeout"):
        await client.post({"text": "claim", "lang": "pl"})


def debunker_handler(request: httpx2.Request) -> httpx2.Response:
    assert request.headers["X-Lustro-Internal-Secret"] == FIXTURE_SECRET
    payload = json.loads(request.content)
    return json_response({
        "task": "debunk",
        "report": "Szkic fixture.",
        "model_revision": "fixture/debunker@500",
        "input_hash": input_hash(payload["text"]),
        "truncated": False,
    })


@pytest.mark.asyncio
async def test_loopback_hostname_must_resolve_to_loopback() -> None:
    client = remote_client(
        "debunker",
        debunker_handler,
        url="http://localhost:8122/v1/disinfo/debunker",
        resolver=loopback_resolver,
    )

    body = await client.post({"text": "claim", "lang": "pl"})

    assert isinstance(body, dict)
    assert body["task"] == "debunk"


@pytest.mark.asyncio
async def test_public_https_debunker_is_explicitly_supported() -> None:
    client = remote_client(
        "debunker", debunker_handler, url="https://debunker.example/v1/disinfo/debunker"
    )

    body = await client.post({"text": "claim", "lang": "pl"})

    assert isinstance(body, dict)
    assert body["task"] == "debunk"


@pytest.mark.asyncio
async def test_untrusted_model_http_never_uses_mtls_client_certificate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[bool] = []

    def fake_ssl_context(*, include_client_cert: bool = True) -> ssl.SSLContext:
        calls.append(include_client_cert)
        return ssl.create_default_context()

    monkeypatch.setattr(http_module, "build_ssl_context", fake_ssl_context)
    client = remote_client(
        "disinfo",
        lambda request: json_response(
            disinfo_body(json.loads(request.content)["text"])
        ),
    )

    await client.post({"text": "claim", "lang": "pl"})

    assert calls == [False]


@pytest.mark.asyncio
async def test_loopback_debunker_bypasses_configured_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)

    def responder(payload: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        body = {
            "task": "debunk",
            "report": "Szkic fixture.",
            "model_revision": "fixture/debunker@500",
            "input_hash": input_hash(payload["text"]),
            "truncated": False,
        }
        return 200, {"Content-Type": "application/json"}, json.dumps(body).encode()

    with FakeModelHttpServer(responder) as server:
        client = ModelHttpClient(
            kind="debunker",
            url=server.url.replace("127.0.0.1", "localhost"),
            timeout_seconds=2,
            secret=FIXTURE_SECRET,
        )
        draft = await DebunkerAdapter(client).draft(
            parse_claim_request({"text": "claim", "lang": "pl"})
        )

    assert draft.usage == "research_preview_draft_only"


@pytest.mark.asyncio
async def test_non_json_content_type_is_rejected() -> None:
    client = remote_client(
        "disinfo",
        lambda _request: httpx2.Response(
            200, headers={"content-type": "text/plain"}, content=b"claim"
        ),
    )

    with pytest.raises(FactcheckError, match="non-JSON content type"):
        await client.post({"text": "claim", "lang": "pl"})


@pytest.mark.asyncio
@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
async def test_non_finite_json_numbers_are_rejected(constant: str) -> None:
    client = remote_client(
        "disinfo",
        lambda _request: httpx2.Response(
            200,
            headers={"content-type": "application/json"},
            content=f'{{"raw_score":{constant}}}'.encode(),
        ),
    )

    with pytest.raises(FactcheckError, match="invalid JSON"):
        await client.post({"text": "claim", "lang": "pl"})


@pytest.mark.asyncio
async def test_http_date_retry_after_is_bounded() -> None:
    def client_with_retry(value: str) -> ModelHttpClient:
        return remote_client(
            "disinfo",
            lambda _request: json_response(
                {}, status=429, headers={"Retry-After": value}
            ),
        )

    with pytest.raises(FactcheckError) as past:
        await client_with_retry("Wed, 01 Jan 2020 00:00:00 GMT").post({
            "text": "claim",
            "lang": "pl",
        })
    assert past.value.retry_after_seconds == 0

    soon = format_datetime(datetime.now(UTC) + timedelta(seconds=60), usegmt=True)
    with pytest.raises(FactcheckError) as near:
        await client_with_retry(soon).post({"text": "claim", "lang": "pl"})
    assert near.value.retry_after_seconds is not None
    assert 0 <= near.value.retry_after_seconds <= 60

    later = format_datetime(datetime.now(UTC) + timedelta(days=8), usegmt=True)
    with pytest.raises(FactcheckError) as far:
        await client_with_retry(later).post({"text": "claim", "lang": "pl"})
    assert far.value.retry_after_seconds is None


# ---------------------------------------------------------------------------
# Tailscale-internal NLI / ClaimReview endpoints
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "path"), [("nli", "/internal/stance"), ("claim_lookup", "/internal/match")]
)
async def test_tailscale_internal_endpoint_supports_http_with_secret(
    kind: ModelKind, path: str
) -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return json_response({"ok": True})

    url = f"http://100.116.31.6:8200{path}"
    client = remote_client(kind, handler, url=url)

    body = await client.post({"text": "claim", "lang": "pl"})

    assert body == {"ok": True}
    assert len(requests) == 1
    assert str(requests[0].url) == url
    assert requests[0].headers["X-Lustro-Internal-Secret"] == FIXTURE_SECRET


@pytest.mark.asyncio
async def test_tailscale_internal_endpoint_bypasses_proxy_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class DirectSelected(Exception):
        pass

    class ProxySelected(Exception):
        pass

    def direct_transport(**_kwargs: object) -> None:
        raise DirectSelected

    def proxy_transport(**_kwargs: object) -> None:
        raise ProxySelected

    monkeypatch.setattr(http_module, "_DirectPinnedTransport", direct_transport)
    monkeypatch.setattr(http_module, "PinnedWebFetchTransport", proxy_transport)
    client = ModelHttpClient(
        kind="nli",
        url="http://100.116.31.6:8200/internal/stance",
        timeout_seconds=2,
        secret=FIXTURE_SECRET,
    )

    with pytest.raises(DirectSelected):
        await client.post({"text": "claim", "lang": "pl"})


@pytest.mark.asyncio
async def test_tailscale_hostname_is_refused_even_when_it_resolves_to_tailscale_ip() -> (
    None
):
    called = False

    async def tailscale_resolver(_host: str, _port: int) -> list[str]:
        return ["100.116.31.6"]

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal called
        called = True
        return json_response({"ok": True})

    client = remote_client(
        "nli",
        handler,
        url="http://operator.tailnet.example:8200/internal/stance",
        resolver=tailscale_resolver,
    )

    with pytest.raises(FactcheckError) as caught:
        await client.post({"text": "claim", "lang": "pl"})

    assert caught.value.code == "endpoint_refused"
    assert called is False


# ---------------------------------------------------------------------------
# Internal NLI / ClaimReview endpoints
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_internal_nli_and_lookup_are_loopback_by_default_with_the_secret() -> (
    None
):
    seen: list[dict[str, Any]] = []

    def responder(payload: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        seen.append(payload)
        if "claim" in payload:
            body: dict[str, Any] = {
                "entailment": 0.9,
                "neutral": 0.07,
                "contradiction": 0.03,
                "model_sha256": "d" * 64,
            }
        else:
            body = {"claims": [], "kb_available": False}
        return (200, {"Content-Type": "application/json"}, json.dumps(body).encode())

    with FakeModelHttpServer(responder) as server:
        for kind in ("nli", "claim_lookup"):
            client = ModelHttpClient(
                kind=kind,  # type: ignore[arg-type]
                url=server.url,
                timeout_seconds=2,
                secret=FIXTURE_SECRET,
            )
            await client.post({"text": "claim", "lang": "pl"})

    assert seen == [{"text": "claim", "lang": "pl"}, {"text": "claim", "lang": "pl"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["nli", "claim_lookup"])
async def test_internal_endpoints_require_their_secret_before_http(
    kind: ModelKind,
) -> None:
    def responder(_payload: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        raise AssertionError("the fixture must not be called")

    with FakeModelHttpServer(responder) as server:
        client = ModelHttpClient(kind=kind, url=server.url, timeout_seconds=2)

        with pytest.raises(FactcheckError) as caught:
            await client.post({"text": "claim", "lang": "pl"})

    assert caught.value.code == "configuration_error"
    assert "internal secret" in str(caught.value)
    assert server.requests == []


@pytest.mark.asyncio
async def test_public_model_endpoints_still_refuse_loopback_without_opt_in() -> None:
    def responder(_payload: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return (200, {"Content-Type": "text/plain"}, b"ok")

    with FakeModelHttpServer(responder) as server:
        strict = ModelHttpClient(kind="disinfo", url=server.url, timeout_seconds=2)
        with pytest.raises(FactcheckError) as caught:
            await strict.post({"text": "claim", "lang": "pl"})
        assert caught.value.code == "endpoint_refused"

        opt_in = ModelHttpClient(
            kind="disinfo", url=server.url, timeout_seconds=2, allow_loopback=True
        )
        with pytest.raises(FactcheckError) as reached:
            await opt_in.post({"text": "claim", "lang": "pl"})
        # The fixture answered with a non-JSON body, so the request reached the
        # transport instead of being refused by the loopback policy.
        assert reached.value.code == "invalid_response"

    assert len(server.requests) == 1
