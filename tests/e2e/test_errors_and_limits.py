from __future__ import annotations

import json
import socket
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from .conftest import RouterHarness, free_port, start_mock_upstream

MAX_BODY_BYTES = 32 * 1024 * 1024

REQUEST_BODY = {
    "model": "claude-sonnet-4-5",
    "max_tokens": 16,
    "messages": [{"role": "user", "content": "hello"}],
}


def base_url(router: RouterHarness) -> str:
    return f"http://127.0.0.1:{router.config.port}"


def auth_headers(router: RouterHarness) -> dict[str, str]:
    return {"authorization": f"Bearer {router.token}"}


def post_message(router: RouterHarness, body: dict[str, Any]) -> httpx.Response:
    return httpx.post(
        f"{base_url(router)}/v1/messages",
        headers=auth_headers(router),
        json=body,
        timeout=10,
    )


@pytest.mark.parametrize(
    ("status", "error_type"),
    [
        (401, "authentication_error"),
        (403, "permission_error"),
        (404, "not_found_error"),
        (429, "rate_limit_error"),
        (500, "api_error"),
        (503, "api_error"),
    ],
)
def test_upstream_status_maps_to_the_same_status_and_named_type(
    router_factory: Callable[..., RouterHarness],
    status: int,
    error_type: str,
) -> None:
    upstream = start_mock_upstream(status=status)
    router = router_factory(upstream=upstream)

    response = post_message(router, REQUEST_BODY)

    assert response.status_code == status
    assert response.json()["type"] == "error"
    assert response.json()["error"]["type"] == error_type

    contents = router.log_path.read_text()
    [record] = [json.loads(line) for line in contents.splitlines()]
    assert record["status"] == status
    assert record["error"] == error_type
    assert record["protocol"] == "anthropic"
    assert record["provider"] == "mock"
    assert record["upstream_model"] == "upstream-model"
    assert record["stream"] is False
    assert "duration_ms" in record
    assert record["input_tokens"] is None
    assert record["output_tokens"] is None
    assert "upstream-error-body" not in contents
    assert router.token not in contents
    assert router.api_key not in contents


def test_a_connection_failure_is_a_502_naming_the_provider_and_address(
    router_factory: Callable[..., RouterHarness],
) -> None:
    address = f"http://127.0.0.1:{free_port()}"
    router = router_factory(anthropic_base_url=address)

    response = post_message(router, REQUEST_BODY)

    assert response.status_code == 502
    assert response.json()["error"]["type"] == "api_error"
    message = response.json()["error"]["message"]
    assert "mock" in message
    assert address in message
    assert router.api_key not in message
    assert router.token not in message

    [record] = [json.loads(line) for line in router.log_path.read_text().splitlines()]
    assert record["status"] == 502
    assert record["error"] == "api_error"
    assert record["protocol"] == "anthropic"
    assert record["duration_ms"] >= 0
    assert record["input_tokens"] is None
    assert record["output_tokens"] is None


def test_an_upstream_timeout_is_a_504_naming_the_provider_and_address(
    router_factory: Callable[..., RouterHarness],
) -> None:
    upstream = start_mock_upstream(delay=1.0)
    router = router_factory(upstream=upstream, timeout_seconds=0.2)

    response = post_message(router, REQUEST_BODY)

    assert response.status_code == 504
    assert response.json()["error"]["type"] == "api_error"
    message = response.json()["error"]["message"]
    assert "mock" in message
    assert upstream.base_url in message
    assert router.api_key not in message

    [record] = [json.loads(line) for line in router.log_path.read_text().splitlines()]
    assert record["status"] == 504
    assert record["error"] == "api_error"
    assert record["protocol"] == "anthropic"
    assert record["duration_ms"] >= 200
    assert record["input_tokens"] is None
    assert record["output_tokens"] is None


def test_a_body_over_32_mib_is_a_413(router: RouterHarness) -> None:
    request = (
        "POST /v1/messages HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{router.config.port}\r\n"
        f"Authorization: Bearer {router.token}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {MAX_BODY_BYTES + 1}\r\n"
        "Connection: close\r\n"
        "\r\n"
    )
    with socket.create_connection(
        ("127.0.0.1", router.config.port), timeout=10
    ) as sock:
        sock.sendall(request.encode())
        response = b""
        while chunk := sock.recv(4096):
            response += chunk

    assert b" 413 " in response.split(b"\r\n")[0]
    assert b'"type":"error"' in response

    [record] = [json.loads(line) for line in router.log_path.read_text().splitlines()]
    assert record["status"] == 413
    assert record["error"] == "invalid_request_error"
    assert router.upstream is not None
    assert not router.upstream.recorder.requests


def test_invalid_json_is_a_400(router: RouterHarness) -> None:
    response = httpx.post(
        f"{base_url(router)}/v1/messages",
        headers={**auth_headers(router), "content-type": "application/json"},
        content=b"{not json",
        timeout=10,
    )

    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"


def test_an_unknown_path_is_a_404(router: RouterHarness) -> None:
    response = httpx.get(
        f"{base_url(router)}/v1/unknown",
        headers=auth_headers(router),
        timeout=10,
    )

    assert response.status_code == 404
    assert response.json()["type"] == "error"


def test_a_wrong_method_is_a_405(router: RouterHarness) -> None:
    response = httpx.get(
        f"{base_url(router)}/v1/messages/count_tokens",
        headers=auth_headers(router),
        timeout=10,
    )

    assert response.status_code == 405
    assert response.json()["type"] == "error"


def test_route_exact_wildcard_and_default_apply_the_upstream_model(
    router_factory: Callable[..., RouterHarness],
) -> None:
    routes = {
        "claude-sonnet-4-5": "exact-model",
        "claude-*": "wildcard-model",
        "default": "default-model",
    }
    router = router_factory(routes=routes)

    for model in ("claude-sonnet-4-5", "claude-opus-4-6", "gpt-5"):
        response = post_message(router, {**REQUEST_BODY, "model": model})
        assert response.status_code == 200

    assert router.upstream is not None
    recorded_models = [
        request.body["model"] for request in router.upstream.recorder.requests
    ]
    assert recorded_models == ["exact-model", "wildcard-model", "default-model"]


def test_a_route_miss_is_a_400_listing_the_patterns(
    router_factory: Callable[..., RouterHarness],
) -> None:
    router = router_factory(routes={"claude-*": "wildcard-model"})

    response = post_message(router, {**REQUEST_BODY, "model": "gpt-5"})

    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"
    assert "claude-*" in response.json()["error"]["message"]
    assert router.upstream is not None
    assert not router.upstream.recorder.requests
