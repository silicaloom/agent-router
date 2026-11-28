from __future__ import annotations

import json

import httpx

from .conftest import COUNT_TOKENS, RouterHarness


def base_url(router: RouterHarness) -> str:
    return f"http://127.0.0.1:{router.config.port}"


COUNT_REQUEST = {
    "model": "claude-sonnet-4-5",
    "system": [
        {
            "type": "text",
            "text": "system prompt",
            "cache_control": {"type": "ephemeral"},
        }
    ],
    "thinking": {"type": "enabled", "budget_tokens": 512},
    "messages": [{"role": "user", "content": "hello"}],
    "tools": [
        {
            "name": "read_file",
            "description": "read a file",
            "input_schema": {"type": "object", "properties": {}},
        }
    ],
}


def test_count_tokens_forwards_and_preserves_anthropic_fields(
    router: RouterHarness,
) -> None:
    assert router.upstream is not None
    response = httpx.post(
        f"{base_url(router)}/v1/messages/count_tokens",
        headers={
            "authorization": f"Bearer {router.token}",
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "token-counting-2024-11-01",
        },
        json=COUNT_REQUEST,
        timeout=10,
    )

    assert response.status_code == 200
    assert response.json() == COUNT_TOKENS

    recorded = router.upstream.recorder.requests[0]
    assert recorded.path == "/v1/messages/count_tokens"
    assert recorded.body["model"] == "upstream-model"
    assert recorded.body["system"] == COUNT_REQUEST["system"]
    assert recorded.body["thinking"] == COUNT_REQUEST["thinking"]
    assert recorded.body["tools"] == COUNT_REQUEST["tools"]
    assert recorded.body["messages"] == COUNT_REQUEST["messages"]
    assert recorded.headers["anthropic-version"] == "2023-06-01"
    assert recorded.headers["anthropic-beta"] == "token-counting-2024-11-01"
    assert recorded.headers["x-api-key"] == router.api_key

    contents = router.log_path.read_text()
    [record] = [json.loads(line) for line in contents.splitlines()]
    assert record["status"] == 200
    assert record["provider"] == "mock"
    assert record["protocol"] == "anthropic"
    assert record["upstream_model"] == "upstream-model"
    assert record["input_tokens"] == 42
    assert router.token not in contents
    assert router.api_key not in contents
    assert "system prompt" not in contents
    assert "read_file" not in contents
