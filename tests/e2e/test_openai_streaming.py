from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

import httpx

from .conftest import RouterHarness, start_mock_openai_upstream

STREAM_REQUEST = {
    "model": "claude-sonnet-4-5",
    "max_tokens": 32,
    "stream": True,
    "system": "secret instructions",
    "messages": [{"role": "user", "content": "hello"}],
}


def base_url(router: RouterHarness) -> str:
    return f"http://127.0.0.1:{router.config.port}"


def auth_headers(router: RouterHarness) -> dict[str, str]:
    return {
        "authorization": f"Bearer {router.token}",
        "anthropic-version": "2023-06-01",
    }


def openai_only(
    router_factory: Callable[..., RouterHarness],
    upstream: Any,
) -> RouterHarness:
    return router_factory(upstream=upstream, openai_base_url=upstream.base_url)


def stream_events(
    router: RouterHarness,
) -> tuple[list[tuple[str | None, dict[str, Any]]], bool | None]:
    events: list[tuple[str | None, dict[str, Any]]] = []
    first_delta_early: bool | None = None
    assert router.upstream is not None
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
    return events, first_delta_early


def wait_for_records(router: RouterHarness) -> list[dict[str, Any]]:
    deadline = time.monotonic() + 5
    lines: list[str] = []
    while time.monotonic() < deadline:
        lines = router.log_path.read_text().splitlines()
        if lines:
            break
        time.sleep(0.05)
    return [json.loads(line) for line in lines]


def test_an_openai_stream_yields_anthropic_events_before_the_upstream_finishes(
    router_factory: Callable[..., RouterHarness],
) -> None:
    upstream = start_mock_openai_upstream()
    router = openai_only(router_factory, upstream)

    events, first_delta_early = stream_events(router)

    assert first_delta_early is True
    assert [name for name, _ in events] == [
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

    [delta_event] = [data for name, data in events if name == "message_delta"]
    assert delta_event["delta"]["stop_reason"] == "end_turn"
    assert delta_event["usage"] == {"input_tokens": 7, "output_tokens": 4}
    assert events[-1][1] == {"type": "message_stop"}

    recorded = upstream.recorder.requests[0]
    assert recorded.body["stream"] is True
    assert recorded.body["stream_options"] == {"include_usage": True}
    assert recorded.body["n"] == 1
    assert upstream.recorder.finished.is_set()


def test_the_openai_stream_logs_metadata_without_bodies_or_secrets(
    router_factory: Callable[..., RouterHarness],
) -> None:
    upstream = start_mock_openai_upstream()
    router = openai_only(router_factory, upstream)

    stream_events(router)

    [record] = wait_for_records(router)
    contents = router.log_path.read_text()
    assert record["status"] == 200
    assert record["protocol"] == "openai"
    assert record["provider"] == "mock"
    assert record["model"] == "claude-sonnet-4-5"
    assert record["upstream_model"] == "upstream-model"
    assert record["stream"] is True
    assert record["input_tokens"] == 7
    assert record["output_tokens"] == 4
    assert record["usage_estimated"] is False
    assert "duration_ms" in record

    assert router.token not in contents
    assert router.api_key not in contents
    assert "secret instructions" not in contents
    assert "hello" not in contents


def test_a_stream_without_usage_is_estimated_and_logged(
    router_factory: Callable[..., RouterHarness],
) -> None:
    upstream = start_mock_openai_upstream(include_usage=False)
    router = openai_only(router_factory, upstream)

    events, _ = stream_events(router)

    [delta_event] = [data for name, data in events if name == "message_delta"]
    usage = delta_event["usage"]
    assert usage["input_tokens"] > 0
    assert usage["output_tokens"] > 0

    [record] = wait_for_records(router)
    assert record["usage_estimated"] is True
    assert record["input_tokens"] == usage["input_tokens"]
    assert record["output_tokens"] == usage["output_tokens"]
