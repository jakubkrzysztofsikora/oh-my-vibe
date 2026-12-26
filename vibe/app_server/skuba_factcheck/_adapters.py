"""Model adapters: triage signals and research-preview drafts, never verdicts."""

from __future__ import annotations

from dataclasses import dataclass

from vibe.app_server.skuba_factcheck._contracts import (
    ClaimLookupResult,
    ClaimRequest,
    DebunkerDraft,
    NliEntailmentRequest,
    NliSignal,
    TriageSignal,
    parse_claim_lookup_response,
    parse_debunker_response,
    parse_disinfo_response,
    parse_laya_response,
    parse_nli_response,
)
from vibe.app_server.skuba_factcheck._http import ModelHttpClient


class DisinfoAdapter:
    def __init__(self, client: ModelHttpClient) -> None:
        self._client = client

    async def score(self, request: ClaimRequest) -> TriageSignal:
        body = await self._client.post({"text": request.text, "lang": request.lang})
        return parse_disinfo_response(body, expected_input_hash=request.input_hash)


class LayaAdapter:
    def __init__(self, client: ModelHttpClient) -> None:
        self._client = client

    async def score(self, request: ClaimRequest) -> TriageSignal:
        body = await self._client.post({"text": request.text, "lang": request.lang})
        return parse_laya_response(body, expected_input_hash=request.input_hash)


class DebunkerAdapter:
    def __init__(self, client: ModelHttpClient) -> None:
        self._client = client

    async def draft(self, request: ClaimRequest) -> DebunkerDraft:
        body = await self._client.post({"text": request.text, "lang": request.lang})
        return parse_debunker_response(body, expected_input_hash=request.input_hash)


class NliAdapter:
    """Independent entailment scoring; the only non-generative gate signal."""

    def __init__(self, client: ModelHttpClient) -> None:
        self._client = client

    async def score(self, request: NliEntailmentRequest) -> NliSignal:
        body = await self._client.post({
            "text": request.text,
            "claim": request.claim,
            "purpose": "default",
        })
        return parse_nli_response(body)


class ClaimLookupAdapter:
    """Already-checked ClaimReview retrieval, ordered before any new research."""

    def __init__(self, client: ModelHttpClient) -> None:
        self._client = client

    async def lookup(self, request: ClaimRequest) -> ClaimLookupResult:
        body = await self._client.post({"text": request.text, "lang": request.lang})
        return parse_claim_lookup_response(body)


@dataclass(frozen=True, slots=True)
class FactcheckAdapters:
    disinfo: DisinfoAdapter
    laya: LayaAdapter
    debunker: DebunkerAdapter
    nli: NliAdapter
    claim_lookup: ClaimLookupAdapter


__all__ = [
    "ClaimLookupAdapter",
    "DebunkerAdapter",
    "DisinfoAdapter",
    "FactcheckAdapters",
    "LayaAdapter",
    "NliAdapter",
]
