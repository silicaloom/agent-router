from __future__ import annotations

import json
import math
from collections.abc import Callable

import httpx
import pytest

from .conftest import (
    RouterHarness,
    start_mock_openai_upstream,
    start_mock_upstream,
)

REQUEST = {
    "model": "claude-sonnet-4-5",
    "max_tokens": 64,
    "system": [
        {
            "type": "text",
            "text": "secret instructions",
            "cache_control": {"type": "ephemeral"},
        }
    ],
    "thinking": {"type": "enabled", "budget_tokens": 1024},
    "metadata": {"user_id": "client-user"},
    "messages": [{"role": "user", "content": "hello"}],
}

EXPECTED_MESSAGE = {
    "id": "chatcmpl-mock",
    "type": "message",
    "role": "assistant",
    "model": "upstream-model",
    "content": [{"type": "text", "text": "hello from the mock"}],
    "stop_reason": "end_turn",
    "stop_sequence": None,
    "usage": {"input_tokens": 7, "output_tokens": 4},
}


def base_url(router: RouterHarness) -> str:
    return f"http://127.0.0.1:{router.config.port}"


def messages(
    router: RouterHarness, body: dict[str, object] = REQUEST
) -> httpx.Response:
    return httpx.post(
        f"{base_url(router)}/v1/messages",
        headers={
            "authorization": f"Bearer {router.token}",
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "tools-2024-04-04",
            "cookie": "session=client-cookie",
            "x-client-token": "client-secret",
        },
        json=body,
        timeout=10,
    )


def openai_only(
    router_factory: Callable[..., RouterHarness],
    **kwargs: object,
) -> RouterHarness:
    upstream = start_mock_openai_upstream()
    return router_factory(
        upstream=upstream, openai_base_url=upstream.base_url, **kwargs
    )


def test_an_openai_only_provider_translates_a_non_streaming_message(
    router_factory: Callable[..., RouterHarness],
) -> None:
    router = openai_only(router_factory)

    response = messages(router)

    assert response.status_code == 200
    assert response.json() == EXPECTED_MESSAGE

    assert router.upstream is not None
    recorded = router.upstream.recorder.requests[0]
    assert recorded.path == "/v1/chat/completions"
    assert recorded.body["model"] == "upstream-model"
    assert recorded.body["messages"] == [
        {"role": "system", "content": "secret instructions"},
        {"role": "user", "content": "hello"},
    ]
    assert recorded.body["max_tokens"] == 64
    assert recorded.body["n"] == 1
    dumped = json.dumps(recorded.body)
    for field in ("cache_control", "thinking", "metadata"):
        assert field not in dumped

    assert recorded.headers["authorization"] == f"Bearer {router.api_key}"
    assert router.token not in recorded.headers["authorization"]
    for forbidden in ("x-api-key", "anthropic-beta", "cookie", "x-client-token"):
        assert forbidden not in recorded.headers


def test_a_both_protocol_provider_takes_the_anthropic_path(
    router_factory: Callable[..., RouterHarness],
) -> None:
    anthropic_mock = start_mock_upstream()
    openai_mock = start_mock_openai_upstream()
    try:
        router = router_factory(
            anthropic_base_url=anthropic_mock.base_url,
            openai_base_url=openai_mock.base_url,
        )
        response = messages(router)

        assert response.status_code == 200
        assert response.json()
        assert len(anthropic_mock.recorder.requests) == 1
        assert openai_mock.recorder.requests == []
        recorded = anthropic_mock.recorder.requests[0]
        assert recorded.path == "/v1/messages"
        assert recorded.body["model"] == "upstream-model"
        assert recorded.body["system"] == REQUEST["system"]
        assert recorded.headers["x-api-key"] == router.api_key

        [record] = [
            json.loads(line) for line in router.log_path.read_text().splitlines()
        ]
        assert record["protocol"] == "anthropic"
    finally:
        anthropic_mock.stop()
        openai_mock.stop()


def test_models_exact_wildcard_and_default_on_the_openai_path(
    router_factory: Callable[..., RouterHarness],
) -> None:
    routes = {
        "claude-sonnet-4-5": "exact-model",
        "claude-3-5-*": "wildcard-model",
        "default": "default-model",
    }
    router = openai_only(router_factory, models=routes)

    for model in ("claude-sonnet-4-5", "claude-3-5-haiku", "another-model"):
        assert messages(router, {**REQUEST, "model": model}).status_code == 200

    assert router.upstream is not None
    assert [
        recorded.body["model"] for recorded in router.upstream.recorder.requests
    ] == ["exact-model", "wildcard-model", "default-model"]


def test_a_model_miss_on_the_openai_path_lists_the_patterns(
    router_factory: Callable[..., RouterHarness],
) -> None:
    router = openai_only(router_factory, models={"claude-sonnet-4-5": "upstream-model"})

    response = messages(router, {**REQUEST, "model": "unknown-model"})

    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"
    assert "claude-sonnet-4-5" in response.json()["error"]["message"]
    assert router.upstream is not None
    assert router.upstream.recorder.requests == []


@pytest.mark.parametrize("block_type", ["image", "document", "audio"])
def test_unsupported_blocks_return_400_naming_the_type(
    router_factory: Callable[..., RouterHarness], block_type: str
) -> None:
    router = openai_only(router_factory)
    block = {"type": block_type, "source": {"type": "base64", "data": "AAAA"}}
    body = {
        **REQUEST,
        "messages": [{"role": "user", "content": [block]}],
    }

    response = messages(router, body)

    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"
    assert block_type in response.json()["error"]["message"]
    assert router.upstream is not None
    assert router.upstream.recorder.requests == []


def test_count_tokens_is_a_local_estimate_without_an_upstream_call(
    router_factory: Callable[..., RouterHarness],
) -> None:
    router = openai_only(router_factory)
    body = {
        "model": "claude-sonnet-4-5",
        "max_tokens": 8,
        "system": "abcd",
        "messages": [{"role": "user", "content": "hello"}],
    }
    expected = math.ceil((len("abcd") + len("hello")) / 4)

    response = httpx.post(
        f"{base_url(router)}/v1/messages/count_tokens",
        headers={"authorization": f"Bearer {router.token}"},
        json=body,
        timeout=10,
    )

    assert response.status_code == 200
    assert response.json() == {"input_tokens": expected}
    assert router.upstream is not None
    assert router.upstream.recorder.requests == []

    [record] = [json.loads(line) for line in router.log_path.read_text().splitlines()]
    assert record["protocol"] == "openai"
    assert record["input_tokens"] == expected


def test_the_openai_path_logs_metadata_without_bodies_or_secrets(
    router_factory: Callable[..., RouterHarness],
) -> None:
    router = openai_only(router_factory)

    assert messages(router).status_code == 200

    contents = router.log_path.read_text()
    [record] = [json.loads(line) for line in contents.splitlines()]
    assert record["provider"] == "mock"
    assert record["protocol"] == "openai"
    assert record["upstream_model"] == "upstream-model"
    assert record["status"] == 200
    assert "duration_ms" in record
    assert record["input_tokens"] == 7
    assert record["output_tokens"] == 4
    assert record["usage_estimated"] is False

    assert router.token not in contents
    assert router.api_key not in contents
    assert "secret instructions" not in contents
    assert "hello" not in contents


def test_missing_upstream_usage_is_estimated_and_logged(
    router_factory: Callable[..., RouterHarness],
) -> None:
    response_body = {
        "id": "chatcmpl-2",
        "choices": [
            {
                "message": {"role": "assistant", "content": "abcd"},
                "finish_reason": "length",
            }
        ],
    }
    upstream = start_mock_openai_upstream(response_body)
    router = router_factory(upstream=upstream, openai_base_url=upstream.base_url)

    response = messages(router)

    assert response.status_code == 200
    usage = response.json()["usage"]
    assert usage["input_tokens"] > 0
    assert usage["output_tokens"] == 1
    assert response.json()["stop_reason"] == "max_tokens"

    [record] = [json.loads(line) for line in router.log_path.read_text().splitlines()]
    assert record["usage_estimated"] is True
    assert record["input_tokens"] == usage["input_tokens"]
    assert record["output_tokens"] == 1
