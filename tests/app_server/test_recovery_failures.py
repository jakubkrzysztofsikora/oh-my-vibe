from __future__ import annotations

import httpx2
import pytest

pytest.importorskip("mistralai_vibe_local_harness.vibe")

from mistralai_vibe_local_harness.protocol import (
    RustCompletionFailedEvent,
    RustLLMCallAction,
    RustModelInputUpdate,
    RustModelMessageReplace,
    RustModelToolCatalogReplace,
)
from mistralai_vibe_local_harness.vibe import LocalModelRoute, LocalRuntimeAdapterConfig
from mistralai_vibe_local_harness.vibe._completion import execute_completion
from mistralai_vibe_local_harness.vibe._credentials import StaticProviderCredentials
from mistralai_vibe_local_harness.vibe.adapters._provider_failure import (
    IncompleteProviderStream,
)
from vibe.app_server._session_projection import _public_turn_error
from vibe.app_server.models import TurnErrorCode


def _action() -> RustLLMCallAction:
    return RustLLMCallAction(
        action_id="completion-1",
        turn_id="turn-1",
        purpose="agent",
        iteration=0,
        max_iterations=1,
        model_input=RustModelInputUpdate(
            messages=RustModelMessageReplace(messages=[]),
            tool_catalog=RustModelToolCatalogReplace(tools=[]),
        ),
    )


def _config() -> LocalRuntimeAdapterConfig:
    return LocalRuntimeAdapterConfig(
        credentials=StaticProviderCredentials("synthetic-key"),
        active_model=LocalModelRoute(model="synthetic-model"),
        retry_max_elapsed_time_s=0,
        retry_max_time_with_sleep_s=0,
        credential_wait_s=0,
    )


async def _run_http_failure(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    body: str,
    code: str = "synthetic_provider_error",
) -> RustCompletionFailedEvent:
    async def respond(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json={"error": {"message": body, "code": code}})

    monkeypatch.setattr(
        httpx2, "AsyncHTTPTransport", lambda **_: httpx2.MockTransport(respond)
    )
    event = await execute_completion(_action(), [], [], _config())
    assert isinstance(event, RustCompletionFailedEvent)
    return event


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body", "expected_code", "expected_message"),
    [
        pytest.param(
            400,
            "private invalid-input diagnostic",
            TurnErrorCode.BACKEND_ERROR,
            "The model provider rejected the request (HTTP 400). "
            "Review the input, model, and provider settings; change what is invalid "
            "before retrying, since resending it unchanged will fail again.",
            id="invalid-input",
        ),
        pytest.param(
            503,
            "private model-loading diagnostic",
            TurnErrorCode.BACKEND_ERROR,
            "The model provider is unavailable and may still be "
            "starting or warming up. Wait until it is ready, then retry.",
            id="provider-warm-up",
        ),
        pytest.param(
            402,
            "private quota diagnostic",
            "model_billing_denied",
            "The provider account has reached a usage or spending limit. "
            "Check its current quota and limits before retrying.",
            id="quota",
        ),
        pytest.param(
            429,
            "private rate-limit diagnostic",
            TurnErrorCode.RATE_LIMIT,
            "The model provider is rate-limiting requests. "
            "Wait for the limit to clear before retrying.",
            id="rate-limit",
        ),
        pytest.param(
            500,
            "private server diagnostic",
            TurnErrorCode.BACKEND_ERROR,
            "The model provider encountered a temporary service error (HTTP 500). "
            "Wait briefly, then retry.",
            id="transient-server-error",
        ),
        pytest.param(
            400,
            "prompt is too long; private context diagnostic",
            TurnErrorCode.CONTEXT_TOO_LONG,
            "This request exceeds the model's context window. "
            "Reduce the conversation or input, then retry.",
            id="context-overflow",
        ),
    ],
)
async def test_provider_failure_event_shows_safe_recovery_guidance(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    body: str,
    expected_code: TurnErrorCode | str,
    expected_message: str,
) -> None:
    event = await _run_http_failure(monkeypatch, status, body)

    user_error = _public_turn_error(event.error)

    assert user_error is not None
    assert user_error.code == expected_code
    assert user_error.message == expected_message
    assert body not in user_error.message
    if status == 402:
        assert event.error.code == "model_billing_denied"
        assert event.error.details["message"] == body


@pytest.mark.asyncio
async def test_429_quota_failure_does_not_suggest_waiting_for_throttle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    event = await _run_http_failure(
        monkeypatch, 429, "private detail", "insufficient_quota"
    )
    user_error = _public_turn_error(event.error)
    assert user_error is not None
    assert user_error.code == TurnErrorCode.RATE_LIMIT
    assert "insufficient quota" in user_error.message
    assert "private detail" not in user_error.message


@pytest.mark.asyncio
async def test_connect_failure_suggests_startup_wait_without_echoing_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail_to_connect(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("private connection diagnostic", request=request)

    monkeypatch.setattr(
        httpx2, "AsyncHTTPTransport", lambda **_: httpx2.MockTransport(fail_to_connect)
    )
    event = await execute_completion(_action(), [], [], _config())

    assert isinstance(event, RustCompletionFailedEvent)
    user_error = _public_turn_error(event.error)

    assert user_error is not None
    assert user_error.message == (
        "Could not connect to the model provider. It may still be starting; "
        "wait until it is ready, then retry."
    )
    assert "private connection diagnostic" not in user_error.message


@pytest.mark.asyncio
async def test_interrupted_provider_stream_is_actionable_and_keeps_incomplete_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def interrupted(*_args: object, **_kwargs: object) -> object:
        raise IncompleteProviderStream("private stream diagnostic")

    from mistralai_vibe_local_harness.vibe import _completion

    monkeypatch.setattr(_completion, "execute_mistral_completion", interrupted)
    event = await execute_completion(_action(), [], [], _config())

    assert isinstance(event, RustCompletionFailedEvent)
    user_error = _public_turn_error(event.error)

    assert user_error is not None
    assert event.error.code == "model_stream_incomplete"
    assert user_error.code == TurnErrorCode.INCOMPLETE_STREAM
    assert user_error.message == (
        "The model response was interrupted before completion. Retry the request; "
        "if it happens again, check the provider connection or try a shorter request."
    )
    assert "private stream diagnostic" not in user_error.message
