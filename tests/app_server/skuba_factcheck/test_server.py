from __future__ import annotations

from collections.abc import Callable
import json
from typing import Any

import httpx2
from mcp.client import ClientSession
from mcp.client._memory import InMemoryTransport
import pytest

from vibe.app_server.skuba_factcheck import _server as server_module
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
    DEFAULT_LAYA_URL,
    DEFAULT_NLI_URL,
    FactcheckConfig,
)
from vibe.app_server.skuba_factcheck._contracts import FactcheckError, input_hash
from vibe.app_server.skuba_factcheck._http import ModelHttpClient, ModelKind
from vibe.app_server.skuba_factcheck._server import create_server

TEXT = "  Przykładowe twierdzenie\ndo fixture.  "
FIXTURE_SECRET = "fixture-only-secret"


async def public_resolver(_host: str, _port: int) -> list[str]:
    return ["93.184.216.34"]


async def loopback_resolver(_host: str, _port: int) -> list[str]:
    return ["127.0.0.1"]


def fixture_client(
    kind: ModelKind,
    url: str,
    handler: Callable[[httpx2.Request], httpx2.Response],
    *,
    secret: str | None = None,
) -> ModelHttpClient:
    return ModelHttpClient(
        kind=kind,
        url=url,
        timeout_seconds=2,
        secret=secret,
        resolver=(
            loopback_resolver
            if kind in {"debunker", "nli", "claim_lookup"}
            else public_resolver
        ),
        transport_factory=lambda: httpx2.MockTransport(handler),
    )


def response(body: object, *, status: int = 200) -> httpx2.Response:
    return httpx2.Response(
        status,
        headers={"content-type": "application/json"},
        content=json.dumps(body).encode(),
    )


def score_body(kind: ModelKind, text: str) -> dict[str, Any]:
    laya = kind == "laya"
    score = 0.5 if laya else 0.8
    threshold = 0.063054 if laya else 0.5
    return {
        "task": "post_endorsement",
        "label": "positive",
        "decision_type": "choice",
        "probabilities": {"positive": score, "negative": 1 - score},
        "raw_score": score,
        "calibrated_score": score if laya else None,
        "temperature": 1.0 if laya else None,
        "thresholds": {"positive": threshold, "negative": threshold},
        "abstain_reason": None,
        "model_revision": f"fixture/{kind}@1",
        "adapter_sha256": "" if laya else "a" * 64,
        "head_sha256": "b" * 64,
        "input_hash": input_hash(text),
        "truncated": False,
    }


def fixture_adapters(
    *, debunker_secret: str | None = FIXTURE_SECRET
) -> FactcheckAdapters:
    def disinfo_handler(request: httpx2.Request) -> httpx2.Response:
        payload = json.loads(request.content)
        return response(score_body("disinfo", payload["text"]))

    def laya_handler(request: httpx2.Request) -> httpx2.Response:
        payload = json.loads(request.content)
        return response(score_body("laya", payload["text"]))

    def debunker_handler(request: httpx2.Request) -> httpx2.Response:
        assert request.headers["X-Lustro-Internal-Secret"] == FIXTURE_SECRET
        payload = json.loads(request.content)
        return response({
            "task": "debunk",
            "report": "Nieufny szkic research-preview.",
            "model_revision": "fixture/debunker@500",
            "input_hash": input_hash(payload["text"]),
            "truncated": False,
        })

    def nli_handler(request: httpx2.Request) -> httpx2.Response:
        assert request.headers["X-Lustro-Internal-Secret"] == FIXTURE_SECRET
        payload = json.loads(request.content)
        assert set(payload) == {"text", "claim", "purpose"}
        assert payload["purpose"] == "default"
        return response({
            "entailment": 0.91,
            "neutral": 0.06,
            "contradiction": 0.03,
            "model_sha256": "c" * 64,
        })

    def lookup_handler(request: httpx2.Request) -> httpx2.Response:
        assert request.headers["X-Lustro-Internal-Secret"] == FIXTURE_SECRET
        payload = json.loads(request.content)
        assert set(payload) == {"text", "lang"}
        return response({
            "claims": [
                {
                    "claim": "Fixtures twierdzą, że to sprawdzone.",
                    "matches": [
                        {
                            "claim_id": "claim-1",
                            "claim": "Fixtures twierdzą, że to sprawdzone.",
                            "rating": "Fałsz",
                            "stance": "refutes",
                            "source_name": "Demagog",
                            "url": "https://demagog.org.pl/fixture",
                            "date_published": "2026-01-02",
                            "language": "pl",
                            "score": 0.72,
                            "bm25_score": 5.8,
                            "embedding_score": None,
                        }
                    ],
                }
            ],
            "kb_available": True,
        })

    return FactcheckAdapters(
        disinfo=DisinfoAdapter(
            fixture_client("disinfo", DEFAULT_DISINFO_URL, disinfo_handler)
        ),
        laya=LayaAdapter(fixture_client("laya", DEFAULT_LAYA_URL, laya_handler)),
        debunker=DebunkerAdapter(
            fixture_client(
                "debunker",
                DEFAULT_DEBUNKER_URL,
                debunker_handler,
                secret=debunker_secret,
            )
        ),
        nli=NliAdapter(
            fixture_client("nli", DEFAULT_NLI_URL, nli_handler, secret=debunker_secret)
        ),
        claim_lookup=ClaimLookupAdapter(
            fixture_client(
                "claim_lookup",
                DEFAULT_CLAIM_LOOKUP_URL,
                lookup_handler,
                secret=debunker_secret,
            )
        ),
    )


@pytest.mark.asyncio
async def test_mcp_initialize_list_and_call_all_tools_with_fixtures() -> None:
    server = create_server(adapters=fixture_adapters(), enabled=True)
    transport = InMemoryTransport(server, raise_exceptions=True)

    async with transport as (read_stream, write_stream):
        async with ClientSession(
            read_stream, write_stream, read_timeout_seconds=5
        ) as session:
            initialized = await session.initialize()
            listed = await session.list_tools()

            assert initialized.server_info.name == "skuba-factcheck"
            assert {tool.name for tool in listed.tools} == {
                "skuba_disinfo_triage",
                "skuba_laya_triage",
                "skuba_debunker_draft",
                "skuba_claim_lookup",
                "skuba_nli_entailment",
                "skuba_web_search",
                "skuba_http_fetch",
                "skuba_media_forensics",
            }
            for tool in listed.tools:
                request_schema = tool.input_schema["$defs"][
                    next(iter(tool.input_schema["$defs"]))
                ]
                assert request_schema["additionalProperties"] is False
                assert tool.annotations is not None
                assert tool.annotations.open_world_hint is True
                assert tool.annotations.read_only_hint is False
                if tool.name in {
                    "skuba_disinfo_triage",
                    "skuba_laya_triage",
                    "skuba_debunker_draft",
                    "skuba_claim_lookup",
                }:
                    assert request_schema["properties"]["text"]["maxLength"] == 4096
                    assert request_schema["properties"]["lang"]["const"] == "pl"
                if tool.name == "skuba_nli_entailment":
                    assert set(request_schema["properties"]) == {"text", "claim"}
                    assert request_schema["required"] == ["text", "claim"]
                    assert request_schema["properties"]["claim"]["maxLength"] == 4096

            disinfo = await session.call_tool(
                "skuba_disinfo_triage", {"request": {"text": TEXT, "lang": "pl"}}
            )
            laya = await session.call_tool(
                "skuba_laya_triage", {"request": {"text": TEXT, "lang": "pl"}}
            )
            debunker = await session.call_tool(
                "skuba_debunker_draft", {"request": {"text": TEXT, "lang": "pl"}}
            )
            lookup = await session.call_tool(
                "skuba_claim_lookup", {"request": {"text": TEXT, "lang": "pl"}}
            )
            nli = await session.call_tool(
                "skuba_nli_entailment",
                {"request": {"text": "Fragment źródła.", "claim": TEXT}},
            )

    assert disinfo.is_error is False
    assert disinfo.structured_content is not None
    assert disinfo.structured_content["usage"] == "triage_only"
    assert disinfo.structured_content["content_quarantine"] == "untrusted_model_output"
    assert disinfo.structured_content["model"] == "bielik_skuba_disinfo"
    assert disinfo.structured_content["input_hash"] == input_hash(TEXT)
    assert laya.structured_content is not None
    assert laya.structured_content["model"] == "laya_skuba_disinfo"
    assert "never gate replies" in laya.structured_content["warning"]
    assert debunker.structured_content is not None
    assert debunker.structured_content["usage"] == "research_preview_draft_only"
    assert debunker.structured_content["content_quarantine"] == "untrusted_model_output"

    assert lookup.is_error is False
    assert lookup.structured_content is not None
    assert lookup.structured_content["usage"] == "retrieval_leads_only"
    assert lookup.structured_content["content_quarantine"] == "untrusted_retrieval"
    assert lookup.structured_content["kb_available"] is True
    match = lookup.structured_content["claims"][0]["matches"][0]
    assert match["claim_id"] == "claim-1"
    assert match["url"] == "https://demagog.org.pl/fixture"
    assert match["score"] == 0.72
    assert match["embedding_score"] is None
    assert "never a verdict" in lookup.structured_content["warning"]

    assert nli.is_error is False
    assert nli.structured_content is not None
    assert nli.structured_content["usage"] == "independent_entailment_signal"
    assert nli.structured_content["entailment"] == 0.91
    assert nli.structured_content["model_sha256"] == "c" * 64
    assert nli.structured_content["stance_hint"] is None


@pytest.mark.asyncio
async def test_mcp_errors_are_safe_and_do_not_echo_claim_text() -> None:
    server = create_server(
        adapters=fixture_adapters(debunker_secret=None), enabled=True
    )
    transport = InMemoryTransport(server, raise_exceptions=True)

    async with transport as (read_stream, write_stream):
        async with ClientSession(
            read_stream, write_stream, read_timeout_seconds=5
        ) as session:
            await session.initialize()
            invalid = await session.call_tool(
                "skuba_disinfo_triage",
                {"request": {"text": "DO-NOT-ECHO", "lang": "en"}},
            )
            missing_secret = await session.call_tool(
                "skuba_debunker_draft",
                {"request": {"text": "DO-NOT-ECHO", "lang": "pl"}},
            )
            missing_media = await session.call_tool(
                "skuba_media_forensics", {"request": {"media_id": "DO-NOT-ECHO"}}
            )

    for result in (invalid, missing_secret, missing_media):
        assert result.is_error is True
        assert result.structured_content is None
        text = "\n".join(getattr(block, "text", "") for block in result.content)
        assert "DO-NOT-ECHO" not in text
        assert FIXTURE_SECRET not in text
    assert "lang=pl" in "\n".join(
        getattr(block, "text", "") for block in invalid.content
    )
    assert "no request was sent" in "\n".join(
        getattr(block, "text", "") for block in missing_secret.content
    )
    assert "absent from the code-owned manifest" in "\n".join(
        getattr(block, "text", "") for block in missing_media.content
    )


def test_stdio_main_is_disabled_without_explicit_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SKUBA_FACTCHECK_MCP", raising=False)

    with pytest.raises(SystemExit, match="disabled"):
        server_module.main()


def test_stdio_main_runs_only_after_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    class FakeStdioServer:
        def run(self, transport: str) -> None:
            calls.append(transport)

    monkeypatch.setenv("SKUBA_FACTCHECK_MCP", "1")
    monkeypatch.setattr(
        server_module,
        "create_server",
        lambda _config, *, enabled: FakeStdioServer() if enabled else None,
    )

    server_module.main()

    assert calls == ["stdio"]


def test_config_secret_is_not_in_repr_and_env_urls_are_explicit() -> None:
    config = FactcheckConfig.from_env({
        "SKUBA_DISINFO_URL": " https://disinfo.example/v1/score ",
        "SKUBA_LAYA_URL": "https://laya.example/v1/score",
        "SKUBA_DEBUNKER_URL": "http://127.0.0.1:8122/v1/disinfo/debunker",
        "SKUBA_DEBUNKER_INTERNAL_SECRET": FIXTURE_SECRET,
    })

    assert config.disinfo_url == "https://disinfo.example/v1/score"
    assert FIXTURE_SECRET not in repr(config)


def test_config_keeps_internal_secrets_separate_and_supports_one_fallback() -> None:
    separate = FactcheckConfig.from_env({
        "SKUBA_NLI_INTERNAL_SECRET": "commons-secret",
        "SKUBA_CLAIM_LOOKUP_INTERNAL_SECRET": "admin-secret",
    })
    assert separate.nli_internal_secret == "commons-secret"
    assert separate.claim_lookup_internal_secret == "admin-secret"
    assert "commons-secret" not in repr(separate)
    assert "admin-secret" not in repr(separate)

    shared = FactcheckConfig.from_env({"SKUBA_LUSTRO_INTERNAL_SECRET": "one-secret"})
    assert shared.nli_internal_secret == "one-secret"
    assert shared.claim_lookup_internal_secret == "one-secret"

    explicit_wins = FactcheckConfig.from_env({
        "SKUBA_LUSTRO_INTERNAL_SECRET": "one-secret",
        "SKUBA_NLI_INTERNAL_SECRET": "commons-secret",
    })
    assert explicit_wins.nli_internal_secret == "commons-secret"
    assert explicit_wins.claim_lookup_internal_secret == "one-secret"

    unset = FactcheckConfig.from_env({})
    assert unset.nli_internal_secret is None
    assert unset.claim_lookup_internal_secret is None


def test_config_rejects_empty_internal_lustro_secret() -> None:
    with pytest.raises(FactcheckError) as caught:
        FactcheckConfig.from_env({"SKUBA_NLI_INTERNAL_SECRET": ""})

    assert caught.value.code == "configuration_error"


def test_config_exposes_the_documented_internal_endpoint_defaults() -> None:
    config = FactcheckConfig.from_env({})

    assert config.nli_url == DEFAULT_NLI_URL
    assert config.claim_lookup_url == DEFAULT_CLAIM_LOOKUP_URL
    assert config.allow_loopback_models is False
    assert FactcheckConfig.from_env({
        "SKUBA_MODEL_ALLOW_LOOPBACK": "1"
    }).allow_loopback_models


def test_create_server_requires_explicit_enablement() -> None:
    with pytest.raises(FactcheckError, match="disabled"):
        create_server()
    with pytest.raises(FactcheckError, match="disabled"):
        create_server(adapters=fixture_adapters())


@pytest.mark.parametrize("value", ["true", "0", ""])
def test_stdio_main_rejects_nonexact_opt_in_values(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("SKUBA_FACTCHECK_MCP", value)

    with pytest.raises(SystemExit, match="disabled"):
        server_module.main()


@pytest.mark.asyncio
async def test_unexpected_adapter_exception_is_quarantined(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapters = fixture_adapters()

    async def fail(_request: Any) -> Any:
        raise RuntimeError(f"DO-NOT-ECHO {FIXTURE_SECRET}")

    monkeypatch.setattr(adapters.disinfo, "score", fail)
    server = create_server(adapters=adapters, enabled=True)
    transport = InMemoryTransport(server, raise_exceptions=True)

    async with transport as (read_stream, write_stream):
        async with ClientSession(
            read_stream, write_stream, read_timeout_seconds=5
        ) as session:
            await session.initialize()
            result = await session.call_tool(
                "skuba_disinfo_triage", {"request": {"text": TEXT, "lang": "pl"}}
            )

    assert result.is_error is True
    text = "\n".join(getattr(block, "text", "") for block in result.content)
    assert "failed unexpectedly" in text
    assert "DO-NOT-ECHO" not in text
    assert FIXTURE_SECRET not in text


@pytest.mark.parametrize("secret", ["", "x" * 2049])
def test_config_rejects_empty_or_overlong_secret(secret: str) -> None:
    with pytest.raises(FactcheckError) as caught:
        FactcheckConfig.from_env({"SKUBA_DEBUNKER_INTERNAL_SECRET": secret})

    assert caught.value.code == "configuration_error"
    if secret:
        assert secret not in str(caught.value)
