from __future__ import annotations

import json
from typing import Any

import httpx

from .conftest import RouterHarness


def base_url(router: RouterHarness) -> str:
    return f"http://127.0.0.1:{router.config.port}"


def auth_headers(router: RouterHarness) -> dict[str, str]:
    return {
        "authorization": f"Bearer {router.token}",
        "anthropic-version": "2023-06-01",
    }


STREAM_REQUEST = {
    "model": "claude-sonnet-4-5",
    "max_tokens": 32,
    "stream": True,
    "messages": [{"role": "user", "content": "hello"}],
}


def test_streaming_forwards_events_before_the_upstream_finishes(
    router: RouterHarness,
) -> None:
    assert router.upstream is not None
    events: list[tuple[str | None, dict[str, Any]]] = []
    first_delta_early: bool | None = None

    with (
        httpx.Client(timeout=10) as client,
        client.stream(
            "POST",
            f"{base_url(router)}/v1/messages",
            headers=auth_headers(router),
            json=STREAM_REQUEST,
        ) as response,
    ):
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        event_name: str | None = None
        for line in response.iter_lines():
            if line.startswith("event:"):
                event_name = line.removeprefix("event:").strip()
            elif line.startswith("data:"):
                data = json.loads(line.removeprefix("data:").strip())
                events.append((event_name, data))
                if (
                    data.get("type") == "content_block_delta"
                    and first_delta_early is None
                ):
                    first_delta_early = not router.upstream.recorder.finished.is_set()

    assert first_delta_early is True
    names = [name for name, _ in events]
    assert names == [
        "message_start",
        "content_block_start",
        "content_block_delta",
        "content_block_delta",
        "content_block_stop",
        "message_delta",
        "message_stop",
    ]
    assert [
        data["delta"]["text"] for name, data in events if name == "content_block_delta"
    ] == ["hello ", "world"]
    assert router.upstream.recorder.requests[0].body["stream"] is True
    assert router.upstream.recorder.requests[0].body["model"] == "upstream-model"
    assert router.upstream.recorder.finished.is_set()


def test_a_streaming_request_is_logged_with_tokens_and_no_bodies(
    router: RouterHarness,
) -> None:
    with (
        httpx.Client(timeout=10) as client,
        client.stream(
            "POST",
            f"{base_url(router)}/v1/messages",
            headers=auth_headers(router),
            json=STREAM_REQUEST,
        ) as response,
    ):
        for _ in response.iter_lines():
            pass

    contents = router.log_path.read_text()
    [record] = [json.loads(line) for line in contents.splitlines()]
    assert record["status"] == 200
    assert record["protocol"] == "anthropic"
    assert record["provider"] == "mock"
    assert record["model"] == "claude-sonnet-4-5"
    assert record["upstream_model"] == "upstream-model"
    assert record["stream"] is True
    assert record["input_tokens"] == 3
    assert record["output_tokens"] == 2
    assert record["usage_estimated"] is False
    assert "duration_ms" in record
    assert router.token not in contents
    assert router.api_key not in contents
    assert "hello" not in contents
