from __future__ import annotations

import json
import stat

import httpx

from .conftest import MESSAGE, RouterHarness

REQUEST_BODY = {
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
    "messages": [{"role": "user", "content": "hello"}],
    "tools": [
        {
            "name": "read_file",
            "description": "read a file",
            "input_schema": {"type": "object", "properties": {}},
        }
    ],
}


def base_url(router: RouterHarness) -> str:
    return f"http://127.0.0.1:{router.config.port}"


def test_health_is_public_and_contains_no_secrets(router: RouterHarness) -> None:
    response = httpx.get(f"{base_url(router)}/health")

    assert response.status_code == 200
    body = response.json()
    assert body["version"]
    assert body["listener"] == base_url(router)
    assert body["providers"] == ["mock"]
    assert router.token not in response.text
    assert router.api_key not in response.text


def test_missing_or_wrong_tokens_are_rejected(router: RouterHarness) -> None:
    for headers in (
        {},
        {"authorization": "Bearer wrong"},
        {"x-api-key": "wrong"},
    ):
        response = httpx.post(
            f"{base_url(router)}/v1/messages", headers=headers, json=REQUEST_BODY
        )
        assert response.status_code == 401
        assert response.json()["error"]["type"] == "authentication_error"

    assert not router.upstream.recorder.requests


def test_a_non_streaming_message_round_trips_and_replaces_the_model(
    router: RouterHarness,
) -> None:
    response = httpx.post(
        f"{base_url(router)}/v1/messages",
        headers={
            "authorization": f"Bearer {router.token}",
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "tools-2024-04-04",
            "cookie": "session=client-cookie",
            "x-client-token": "client-secret",
            "x-unrelated": "value",
        },
        json=REQUEST_BODY,
    )

    assert response.status_code == 200
    assert response.json() == MESSAGE

    recorded = router.upstream.recorder.requests[0]
    assert recorded.body["model"] == "upstream-model"
    assert recorded.body["system"] == REQUEST_BODY["system"]
    assert recorded.body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert recorded.body["thinking"] == REQUEST_BODY["thinking"]
    assert recorded.body["tools"] == REQUEST_BODY["tools"]
    assert recorded.body["messages"] == REQUEST_BODY["messages"]
    assert recorded.headers["x-api-key"] == router.api_key
    assert recorded.headers["anthropic-version"] == "2023-06-01"
    assert recorded.headers["anthropic-beta"] == "tools-2024-04-04"
    for forbidden in ("authorization", "cookie", "x-client-token", "x-unrelated"):
        assert forbidden not in recorded.headers


def test_the_x_api_key_header_authenticates_the_client(router: RouterHarness) -> None:
    response = httpx.post(
        f"{base_url(router)}/v1/messages",
        headers={"x-api-key": router.token},
        json=REQUEST_BODY,
    )

    assert response.status_code == 200


def test_request_log_has_metadata_without_bodies_or_secrets(
    router: RouterHarness,
) -> None:
    httpx.post(
        f"{base_url(router)}/v1/messages",
        headers={"authorization": f"Bearer {router.token}"},
        json=REQUEST_BODY,
    )

    contents = router.log_path.read_text()
    records = [json.loads(line) for line in contents.splitlines()]
    assert len(records) == 1
    record = records[0]
    assert record["model"] == "claude-sonnet-4-5"
    assert record["provider"] == "mock"
    assert record["protocol"] == "anthropic"
    assert record["status"] == 200
    assert "duration_ms" in record
    assert "request_id" in record
    assert "time" in record

    assert router.token not in contents
    assert router.api_key not in contents
    assert "secret instructions" not in contents
    assert "read_file" not in contents
    assert "hello" not in contents
    assert stat.S_IMODE(router.log_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(router.log_path.parent.stat().st_mode) == 0o700
