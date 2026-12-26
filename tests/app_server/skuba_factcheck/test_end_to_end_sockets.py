"""End-to-end: the real stdio MCP server over real loopback sockets.

Every other Skuba test injects a mock transport. This one starts the five
operator endpoints as a real HTTP server on 127.0.0.1, builds the server from
``FactcheckConfig.from_env``, and drives it through a real MCP client session so
the secret header, the exact request bodies, and the typed responses are
verified where they actually cross the socket.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import Any

from mcp.client import ClientSession
from mcp.client._memory import InMemoryTransport
import pytest

from vibe.app_server.skuba_factcheck._config import FactcheckConfig
from vibe.app_server.skuba_factcheck._contracts import input_hash
from vibe.app_server.skuba_factcheck._server import create_server
from vibe.app_server.skuba_factcheck._web import WebFetchClient, WebSearchClient

DEBUNKER_SECRET = "e2e-debunker-secret"
NLI_SECRET = "e2e-commons-secret"
LOOKUP_SECRET = "e2e-admin-secret"
CLAIM = "  Sejm liczy 460 posłów.  "
SENTENCE = "Sejm liczy 460 posłów. [S1]"

_CALLS: list[tuple[str, str, dict[str, Any]]] = []


def _disinfo_body(text: str) -> dict[str, Any]:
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
        "model_revision": "fixture/bielik-skuba-disinfo@1",
        "adapter_sha256": "a" * 64,
        "head_sha256": "b" * 64,
        "input_hash": input_hash(text),
        "truncated": False,
    }


def _laya_body(text: str) -> dict[str, Any]:
    body = _disinfo_body(text)
    body.update({
        "calibrated_score": 0.5,
        "temperature": 1.0,
        "thresholds": {"positive": 0.063054, "negative": 0.063054},
        "model_revision": "fixture/laya-skuba-disinfo@1",
        "adapter_sha256": "c" * 64,
    })
    return body


def _lookup_body() -> dict[str, Any]:
    return {
        "claims": [
            {
                "claim": "Sejm liczy 460 posłów.",
                "matches": [
                    {
                        "claim_id": "claim-1",
                        "claim": "Sejm liczy 460 posłów.",
                        "rating": "Prawda",
                        "stance": "supports",
                        "source_name": "Demagog",
                        "url": "https://demagog.org.pl/e2e",
                        "date_published": "2026-01-02",
                        "language": "pl",
                        "score": 0.81,
                        "bm25_score": 6.2,
                        "embedding_score": None,
                        "explanation": "internal-only field",
                    }
                ],
            }
        ],
        "kb_available": True,
    }


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        payload = json.loads(self.rfile.read(length))
        secret = self.headers.get("X-Lustro-Internal-Secret", "")
        _CALLS.append((self.path, secret, payload))

        if self.path == "/v1/disinfo/debunker":
            body: object = (
                {
                    "task": "debunk",
                    "report": "Szkic research-preview.",
                    "model_revision": "fixture/debunker@500",
                    "input_hash": input_hash(payload["text"]),
                    "truncated": False,
                }
                if secret == DEBUNKER_SECRET
                else {"error": "unauthorized"}
            )
        elif self.path == "/v1/disinfo/typed-score":
            body = _disinfo_body(payload["text"])
        elif self.path == "/v1/disinfo/laya-typed-score":
            body = _laya_body(payload["text"])
        elif self.path == "/internal/stance":
            body = (
                {
                    "entailment": 0.93,
                    "neutral": 0.05,
                    "contradiction": 0.02,
                    "model_sha256": "d" * 64,
                }
                if secret == NLI_SECRET
                else {"detail": "invalid internal secret"}
            )
        elif self.path == "/internal/match":
            body = (
                _lookup_body()
                if secret == LOOKUP_SECRET
                else {"detail": "invalid internal secret"}
            )
        else:
            self.send_error(404)
            return

        unauthorized = isinstance(body, dict) and ("error" in body or "detail" in body)
        raw = json.dumps(body).encode()
        self.send_response(401 if unauthorized else 200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format: str, *args: Any) -> None:
        del format, args


@contextmanager
def operator_endpoints() -> Iterator[str]:
    """A real loopback HTTP server standing in for the operator services."""
    _CALLS.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def e2e_config(base: str) -> FactcheckConfig:
    return FactcheckConfig.from_env({
        "SKUBA_DISINFO_URL": f"{base}/v1/disinfo/typed-score",
        "SKUBA_LAYA_URL": f"{base}/v1/disinfo/laya-typed-score",
        "SKUBA_DEBUNKER_URL": f"{base}/v1/disinfo/debunker",
        "SKUBA_NLI_URL": f"{base}/internal/stance",
        "SKUBA_CLAIM_LOOKUP_URL": f"{base}/internal/match",
        "SKUBA_DEBUNKER_INTERNAL_SECRET": DEBUNKER_SECRET,
        "SKUBA_NLI_INTERNAL_SECRET": NLI_SECRET,
        "SKUBA_CLAIM_LOOKUP_INTERNAL_SECRET": LOOKUP_SECRET,
        "SKUBA_MODEL_ALLOW_LOOPBACK": "1",
    })


def unused_web_clients() -> tuple[WebSearchClient, WebFetchClient]:
    """Web tools are out of scope here; construction alone makes no request."""
    return (
        WebSearchClient(endpoint="https://search.invalid/", timeout_seconds=2),
        WebFetchClient(allowed_hosts=("sejm.gov.pl",), timeout_seconds=2),
    )


@pytest.mark.asyncio
async def test_every_model_tool_crosses_a_real_socket_with_its_own_secret() -> None:
    with operator_endpoints() as base:
        search, fetch = unused_web_clients()
        server = create_server(
            e2e_config(base),
            web_search_client=search,
            web_fetch_client=fetch,
            enabled=True,
        )
        transport = InMemoryTransport(server, raise_exceptions=True)

        async with transport as (read_stream, write_stream):
            async with ClientSession(
                read_stream, write_stream, read_timeout_seconds=10
            ) as session:
                await session.initialize()
                disinfo = await session.call_tool(
                    "skuba_disinfo_triage", {"request": {"text": CLAIM, "lang": "pl"}}
                )
                laya = await session.call_tool(
                    "skuba_laya_triage", {"request": {"text": CLAIM, "lang": "pl"}}
                )
                debunker = await session.call_tool(
                    "skuba_debunker_draft", {"request": {"text": CLAIM, "lang": "pl"}}
                )
                lookup = await session.call_tool(
                    "skuba_claim_lookup", {"request": {"text": CLAIM, "lang": "pl"}}
                )
                nli = await session.call_tool(
                    "skuba_nli_entailment",
                    {
                        "request": {
                            "text": "Sejm RP liczy 460 posłów.",
                            "claim": SENTENCE,
                        }
                    },
                )

    for result in (disinfo, laya, debunker, lookup, nli):
        assert result.is_error is False, result

    assert disinfo.structured_content is not None
    assert disinfo.structured_content["label"] == "positive"
    assert disinfo.structured_content["input_hash"] == input_hash(CLAIM)
    assert laya.structured_content is not None
    assert laya.structured_content["calibrated_score"] == 0.5
    assert debunker.structured_content is not None
    assert debunker.structured_content["report"] == "Szkic research-preview."
    assert lookup.structured_content is not None
    lookup_match = lookup.structured_content["claims"][0]["matches"][0]
    assert lookup_match["url"] == "https://demagog.org.pl/e2e"
    assert "explanation" not in lookup_match
    assert nli.structured_content is not None
    assert nli.structured_content["entailment"] == 0.93
    assert nli.structured_content["model_sha256"] == "d" * 64

    secrets = {path: secret for path, secret, _payload in _CALLS}
    assert secrets == {
        "/v1/disinfo/typed-score": "",
        "/v1/disinfo/laya-typed-score": "",
        "/v1/disinfo/debunker": DEBUNKER_SECRET,
        "/internal/match": LOOKUP_SECRET,
        "/internal/stance": NLI_SECRET,
    }

    bodies = {path: payload for path, _secret, payload in _CALLS}
    assert bodies["/v1/disinfo/typed-score"] == {"text": CLAIM, "lang": "pl"}
    assert bodies["/v1/disinfo/debunker"] == {"text": CLAIM, "lang": "pl"}
    assert bodies["/internal/match"] == {"text": CLAIM, "lang": "pl"}
    assert bodies["/internal/stance"] == {
        "text": "Sejm RP liczy 460 posłów.",
        "claim": SENTENCE,
        "purpose": "default",
    }


@pytest.mark.asyncio
async def test_a_wrong_internal_secret_is_a_safe_upstream_error() -> None:
    with operator_endpoints() as base:
        config = FactcheckConfig.from_env({
            "SKUBA_DEBUNKER_URL": f"{base}/v1/disinfo/debunker",
            "SKUBA_NLI_URL": f"{base}/internal/stance",
            "SKUBA_CLAIM_LOOKUP_URL": f"{base}/internal/match",
            "SKUBA_DEBUNKER_INTERNAL_SECRET": "wrong",
            "SKUBA_NLI_INTERNAL_SECRET": "wrong",
            "SKUBA_CLAIM_LOOKUP_INTERNAL_SECRET": "wrong",
            "SKUBA_MODEL_ALLOW_LOOPBACK": "1",
        })
        search, fetch = unused_web_clients()
        server = create_server(
            config, web_search_client=search, web_fetch_client=fetch, enabled=True
        )
        transport = InMemoryTransport(server, raise_exceptions=True)

        async with transport as (read_stream, write_stream):
            async with ClientSession(
                read_stream, write_stream, read_timeout_seconds=10
            ) as session:
                await session.initialize()
                results = [
                    await session.call_tool(tool, {"request": payload})
                    for tool, payload in (
                        ("skuba_debunker_draft", {"text": CLAIM, "lang": "pl"}),
                        ("skuba_claim_lookup", {"text": CLAIM, "lang": "pl"}),
                        ("skuba_nli_entailment", {"text": CLAIM, "claim": SENTENCE}),
                    )
                ]

    for result in results:
        assert result.is_error is True
        text = "\n".join(getattr(block, "text", "") for block in result.content)
        assert "HTTP 401" in text
        assert CLAIM.strip() not in text
        assert "wrong" not in text


def test_e2e_config_never_reprs_a_secret() -> None:
    config = e2e_config("http://127.0.0.1:9")

    for secret in (DEBUNKER_SECRET, NLI_SECRET, LOOKUP_SECRET):
        assert secret not in repr(config)
    assert config.nli_internal_secret == NLI_SECRET
    assert config.claim_lookup_internal_secret == LOOKUP_SECRET
